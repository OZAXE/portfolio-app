from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.prices import with_monthly_past
from app.realized import Operation
from app.sheets import HistoryPoint
from app.daily import RateHistory
from app.stats import (Flow, _Lookup, compute_attribution, compute_periods, compute_risk, currency_gain, drawdown, drawdown_curve,
                       index_series, line_gains, operation_flows, period_base, portfolio_stats,
                       twr_index)

ENVELOPES = {"PEA Boursorama": "PEA", "CTO Trade Republic": "CTO"}


def op(day, account, kind, ticker, qty, net):
    return Operation(date.fromisoformat(day), account, kind, ticker, qty, net, 0.0, 0.0, net)


def d(iso):
    return date.fromisoformat(iso)


def test_twr_neutralise_un_apport():
    # 1 000 € achetés le 1er, +10 % le 2 (1 100 €) ; le 3, 1 100 € de plus investis et le titre perd 10 % :
    # 1 100 x 0,9 + 1 100 = 2 090 €. Rendements : +10 % puis -10 % -> TWR = 1,1 x 0,9 - 1 = -1 %,
    # alors que valeur / investi donnerait -0,5 % (2 090 / 2 100)
    series = [(d("2026-03-02"), 1000.0), (d("2026-03-03"), 1100.0), (d("2026-03-04"), 2090.0)]
    flows = [Flow(d("2026-03-04"), 1100.0, "PEA", "AAA")]
    points = twr_index(series, flows)
    assert points[1]["return"] == pytest.approx(0.10)
    assert points[2]["return"] == pytest.approx(-0.10)
    assert points[2]["index"] == pytest.approx(0.99)


def test_twr_dividende_compte_comme_gain():
    # Valeur inchangée à 1 000 € mais 20 € de dividende sortis du portefeuille : +2 %
    series = [(d("2026-03-02"), 1000.0), (d("2026-03-03"), 1000.0)]
    points = twr_index(series, [Flow(d("2026-03-03"), -20.0, "CTO", "AAA")])
    assert points[1]["return"] == pytest.approx(0.02)


def test_twr_ignore_le_jour_qui_suit_une_valeur_nulle():
    # Tout vendu (valeur 0), puis rachat de 500 € : pas de rendement infini ce jour-là
    series = [(d("2026-03-02"), 1000.0), (d("2026-03-03"), 0.0), (d("2026-03-04"), 500.0)]
    flows = [Flow(d("2026-03-03"), -1000.0, "PEA", "AAA"), Flow(d("2026-03-04"), 500.0, "PEA", "AAA")]
    points = twr_index(series, flows)
    assert points[1]["return"] == pytest.approx(0.0)
    assert points[2]["return"] is None and points[2]["index"] == pytest.approx(1.0)


def test_dates_de_reference_des_periodes():
    today = d("2026-03-31")
    assert period_base("1m", today) == d("2026-02-28")  # pas de 31 février
    assert period_base("ytd", today) == d("2025-12-31")
    assert period_base("1y", d("2028-02-29")) == d("2027-02-28")
    assert period_base("all", today) is None


def test_periodes_gain_en_euros_et_indice():
    # 31/12 : 1 000 € ; 15/01 : achat de 500 € ; 30/01 : 1 650 €. Depuis le 1er janvier :
    # gain = 1 650 - 1 000 - 500 = 150 € ; indice de 100 à 104 -> +4 %
    series = [(d("2025-12-31"), 1000.0), (d("2026-01-15"), 1600.0), (d("2026-01-30"), 1650.0)]
    flows = [Flow(d("2025-12-01"), 1000.0, "PEA", "AAA"), Flow(d("2026-01-15"), 500.0, "PEA", "AAA")]
    points = twr_index(series, [f for f in flows if f.day > series[0][0]])
    bench = _Lookup([(d("2025-12-31"), 100.0), (d("2026-01-29"), 104.0)])  # pas de cotation le 30
    periods = {p["key"]: p for p in compute_periods(points, flows, d("2026-01-30"), bench)}
    ytd = periods["ytd"]
    # Rendements : (1 600 - 500) / 1 000 - 1 = +10 %, puis 1 650 / 1 600 - 1 = +3,125 % -> +13,4375 %
    assert ytd["twr"] == pytest.approx(1.1 * 1.03125 - 1)
    assert ytd["gain"] == pytest.approx(150.0)
    assert ytd["benchmark"] == pytest.approx(0.04)
    assert ytd["annualized"] is None  # moins d'un an : pas d'annualisation
    assert periods["1y"]["available"] is False  # l'historique commence après le 30/01/2025
    # Depuis le début : tout l'argent versé compte, 1 650 - 1 500 = 150 €
    assert periods["all"]["gain"] == pytest.approx(150.0)


def test_pire_baisse_et_retour_au_sommet():
    # 100 -> 120 -> 90 -> 130 : pire baisse 90 / 120 - 1 = -25 %, sommet regagné le 4e jour
    series = [(d("2026-01-01"), 100.0), (d("2026-01-02"), 120.0), (d("2026-01-03"), 90.0), (d("2026-01-04"), 130.0)]
    dd = drawdown(series)
    assert dd["max"] == pytest.approx(-0.25)
    assert (dd["peak"], dd["trough"], dd["recovered"]) == ("2026-01-02", "2026-01-03", "2026-01-04")
    assert dd["current"] == 0.0


def _alternating(n, start=d("2026-01-01")):
    """n rendements quotidiens de +1 % et -1 % en alternance, un par jour calendaire."""
    series, value = [(start, 100.0)], 100.0
    for i in range(n):
        value *= 1.01 if i % 2 == 0 else 0.99
        series.append((start + timedelta(days=i + 1), value))
    return series


def test_volatilite_et_beta():
    # 60 rendements de ±1 % : écart-type = 0,01 x racine(60 / 59), annualisé x racine(252) = 16,01 %
    series = _alternating(60)
    points = twr_index(series, [])
    today = series[-1][0]
    # Indice qui fait la moitié des mouvements du portefeuille : bêta de 2
    bench_series, value = [(series[0][0], 100.0)], 100.0
    for i in range(60):
        value *= 1.005 if i % 2 == 0 else 0.995
        bench_series.append((series[i + 1][0], value))
    risk = compute_risk(points, today, _Lookup(bench_series))
    assert risk["volatility"] == pytest.approx(0.01 * (60 / 59) ** 0.5 * 252 ** 0.5, rel=1e-4)
    assert risk["beta"] == pytest.approx(2.0, rel=1e-3)
    assert risk["sharpe"] is None  # 60 jours d'historique : moins de 6 mois


def test_risque_non_calcule_sur_trop_peu_de_jours():
    points = twr_index(_alternating(20), [])
    risk = compute_risk(points, d("2026-01-21"), None)
    assert risk["volatility"] is None and risk["daily_returns"] == 20


def test_contribution_par_ligne():
    # Au 31/12/2025 : 10 AAA à 100 € (1 000 €). 2026 : dividende AAA de 20 € le 01/06, achat de BBB pour
    # 500 € le 02/07. Au 31/12/2026 : AAA vaut 1 100 €, BBB 450 €.
    # Gains : AAA = 1 100 - 1 000 + 20 = 120 € ; BBB = 450 - 500 = -50 €.
    # Capital moyen (Dietz) : 1 000 - 20 x 213/365 + 500 x 182/365 = 1 237,64 € -> AAA +9,70 points
    ops = [op("2025-03-01", "PEA Boursorama", "Achat", "AAA", 10, 800.0),
           op("2026-06-01", "PEA Boursorama", "Dividende", "AAA", 10, 20.0),
           op("2026-07-02", "CTO Trade Republic", "Achat", "BBB", 5, 500.0)]
    closes = {"AAA": _Lookup([(d("2025-12-30"), 100.0)])}
    current = {("PEA", "AAA"): 1100.0, ("CTO", "BBB"): 450.0}
    result = compute_attribution(ops, ENVELOPES, current, closes, d("2025-12-31"), d("2026-12-31"), {"AAA": "Alpha"})
    lines = {r["ticker"]: r for r in result["lines"]}
    assert lines["AAA"]["gain"] == pytest.approx(120.0) and lines["AAA"]["name"] == "Alpha"
    assert lines["BBB"]["gain"] == pytest.approx(-50.0)
    capital = 1000 - 20 * 213 / 365 + 500 * 182 / 365
    assert result["capital"] == pytest.approx(capital, abs=0.01)
    assert lines["AAA"]["points"] == pytest.approx(120 / capital, rel=1e-4)
    assert result["total"] == pytest.approx(70.0)
    assert result["missing"] == []


def test_contribution_signale_un_cours_manquant():
    ops = [op("2025-03-01", "PEA Boursorama", "Achat", "AAA", 10, 800.0)]
    result = compute_attribution(ops, ENVELOPES, {("PEA", "AAA"): 1100.0}, {}, d("2025-12-31"), d("2026-06-30"), {})
    assert result["missing"] == ["AAA"]


def test_flux_des_operations():
    ops = [op("2026-01-02", "PEA Boursorama", "Achat", "aaa", 1, 100.0),
           op("2026-01-03", "PEA Boursorama", "Vente", "AAA", 1, 110.0),
           op("2026-01-04", "CTO Trade Republic", "Dividende", "BBB", 1, 5.0)]
    flows = operation_flows(ops, ENVELOPES)
    assert [(f.amount, f.envelope, f.ticker) for f in flows] == [(100.0, "PEA", "AAA"), (-110.0, "PEA", "AAA"),
                                                                 (-5.0, "CTO", "BBB")]


def test_statistiques_completes_avec_point_du_jour():
    # Historique jusqu'à la veille, point du jour pris sur les positions actuelles (1 050 €)
    history = [HistoryPoint(date="2026-01-05", pea_value=1000.0, cto_value=0.0, total_value=1000.0),
               HistoryPoint(date="2026-01-06", pea_value=1020.0, cto_value=0.0, total_value=1020.0)]
    ops = [op("2026-01-05", "PEA Boursorama", "Achat", "AAA", 10, 1000.0)]
    holdings = [SimpleNamespace(envelope="PEA", value=1050.0, yahoo_ticker="AAA", ticker="AAA")]
    result = portfolio_stats(history, ops, ENVELOPES, holdings, {}, d("2026-01-07"), None, None)
    total = {p["key"]: p for p in result["envelopes"]["Total"]["periods"]}
    assert total["all"]["twr"] == pytest.approx(0.05)
    assert total["all"]["gain"] == pytest.approx(50.0)
    assert "CTO" not in result["envelopes"]  # jamais ouvert : que des zéros
    # Sans cours Yahoo, seule la contribution depuis le début reste calculable
    assert list(result["attribution"]) == ["all"]
    assert result["attribution"]["all"]["lines"][0]["gain"] == pytest.approx(50.0)


def test_indice_de_la_courbe_en_mode_performance():
    # 1 000 € le 5, 2 100 € le 6 dont 1 000 € achetés ce jour-là, 2 200 € le 7 :
    # indice 1 ; (2 100 - 1 000) / 1 000 = 1,1 ; 1,1 x 2 200 / 2 100 = 1,152381. Sans positions : pas de point du jour
    history = [HistoryPoint(date="2026-01-05", pea_value=1000.0, cto_value=0.0, total_value=1000.0),
               HistoryPoint(date="2026-01-06", pea_value=2100.0, cto_value=0.0, total_value=2100.0),
               HistoryPoint(date="2026-01-07", pea_value=2200.0, cto_value=0.0, total_value=2200.0)]
    ops = [op("2026-01-05", "PEA Boursorama", "Achat", "AAA", 10, 1000.0),
           op("2026-01-06", "PEA Boursorama", "Achat", "AAA", 10, 1000.0)]
    result = index_series(history, ops, ENVELOPES, [], d("2026-01-08"))
    # Flux cumulés 1 000 puis 2 000 : gain du 5 au 7 = (2 200 - 1 000) - (2 000 - 1 000) = 200 €
    assert result["Total"] == [["2026-01-05", 1.0, 1000.0, 1000.0], ["2026-01-06", 1.1, 2100.0, 2000.0],
                               ["2026-01-07", 1.152381, 2200.0, 2000.0]]
    assert result["PEA"] == result["Total"]
    assert "CTO" not in result  # jamais ouvert


def test_gain_d_une_ligne_sur_les_periodes_de_la_fiche():
    # 10 AAA achetées 1 000 € le 05/01/2026, dividende net de 5 € le 05/03, valeur actuelle 1 200 €, le 10/03.
    # 1S : départ le 03/03 à 110 € -> 1 200 - 10 x 110 + 5 (dividende, argent sorti) = 105 €.
    # YTD et Tout commencent avant l'achat -> depuis le premier achat : 1 200 - 1 000 + 5 = 205 €
    ops = [op("2026-01-05", "PEA Boursorama", "Achat", "AAA", 10, 1000.0),
           op("2026-03-05", "PEA Boursorama", "Dividende", "AAA", 10, 5.0),
           op("2026-02-02", "CTO Trade Republic", "Achat", "AAA", 1, 100.0)]  # autre enveloppe : ignorée
    holdings = [SimpleNamespace(envelope="PEA", value=1200.0, yahoo_ticker="AAA", ticker="AAA"),
                SimpleNamespace(envelope="CTO", value=120.0, yahoo_ticker="AAA", ticker="AAA")]
    closes = {"AAA": _Lookup([(d("2026-01-05"), 100.0), (d("2026-03-03"), 110.0)])}
    result = line_gains(ops, ENVELOPES, holdings, closes, "aaa", "PEA", d("2026-03-10"))["periods"]
    assert result["1S"] == {"gain": 105.0, "from": "2026-03-03", "since_first": False}
    assert result["YTD"] == result["Tout"] == {"gain": 205.0, "from": "2026-01-05", "since_first": True}
    assert set(result) == {"1S", "1M", "6M", "YTD", "1A", "5A", "10A", "Tout"}


def test_points_mensuels_avant_les_quotidiens():
    # Le mois du premier cours quotidien (mars 2016) est déjà couvert : seuls janvier et février restent
    monthly = [["2016-01-01", 10.0], ["2016-02-01", 11.0], ["2016-03-01", 12.0]]
    daily = [["2016-03-14", 12.5], ["2016-03-15", 12.6]]
    assert with_monthly_past(monthly, daily) == ([["2016-01-01", 10.0], ["2016-02-01", 11.0]] + daily, 2)


def test_depuis_le_debut_meme_depart_pour_le_pourcentage_et_les_euros():
    # Achat de 1 000 € en janvier 2025, historique commencé le 1er novembre 2026 à 1 400 €, 1 540 € le 2 : le % (+10 %)
    # part du premier relevé, donc le gain aussi (+140 €), pas depuis l'achat (+540 €)
    points = twr_index([(d("2026-11-01"), 1400.0), (d("2026-11-02"), 1540.0)], [])
    flows = [Flow(d("2025-01-10"), 1000.0, "PEA", "AAA")]
    row = {p["key"]: p for p in compute_periods(points, flows, d("2026-11-02"), None)}["all"]
    assert row["twr"] == pytest.approx(0.10) and row["gain"] == pytest.approx(140.0)
    assert row["late_history"] == "2025-01-10" and row["from"] == "2026-11-01"
    # Historique commencé avec l'achat : tout l'argent versé compte, frais du premier jour compris
    flows = [Flow(d("2026-11-01"), 1405.0, "PEA", "AAA")]
    row = {p["key"]: p for p in compute_periods(points, flows, d("2026-11-02"), None)}["all"]
    assert row["gain"] == pytest.approx(135.0) and "late_history" not in row


def test_part_du_change_dans_le_gain_d_une_periode():
    # Apple : 1 000 € au départ, dollar de 0,90 à 0,81 € -> 1 000 x (0,81 / 0,90 - 1) = -100 € ; 500 € achetés quand il
    # valait 0,75 € -> 500 x (0,81 / 0,75 - 1) = +40 € ; ligne en euros : rien
    import pandas as pd
    rates = {"USD": RateHistory(pd.Series([0.90, 0.75, 0.81], index=pd.to_datetime(["2026-01-02", "2026-02-02", "2026-03-02"])))}
    operations = [op("2025-06-01", "CTO Trade Republic", "Achat", "AAPL", 5, 900), op("2026-02-02", "CTO Trade Republic", "Achat", "AAPL", 2, 500)]
    attribution = {"from": "2026-01-02", "based": True, "lines": [
        {"ticker": "AAPL", "envelope": "CTO", "start": 1000.0}, {"ticker": "AI.PA", "envelope": "PEA", "start": 2000.0}]}
    result = currency_gain(operations, ENVELOPES, attribution, {"AAPL": "USD"}, rates, d("2026-03-02"))
    assert result == {"USD": pytest.approx(-60.0)}


def test_courbe_des_baisses_garde_la_pire():
    # 100 -> 120 (sommet) -> 90 : 90 / 120 - 1 = -25 % ; indice 50 -> 60 -> 57 : -5 %. Sur 300 jours, 120 points environ,
    # et un creux d'un seul jour (-50 %) y est toujours
    days = [d("2026-03-02") + timedelta(days=n) for n in range(300)]
    points = [{"date": x, "index": v} for x, v in zip(days, [1.0, 1.2, 0.9])]
    bench = _Lookup(list(zip(days, [50.0, 60.0, 57.0])))
    assert drawdown_curve(points, bench) == [["2026-03-02", 0.0, 0.0], ["2026-03-03", 0.0, 0.0], ["2026-03-04", -0.25, -0.05]]
    long = [{"date": x, "index": 0.5 if i == 151 else 1.0} for i, x in enumerate(days)]
    curve = drawdown_curve(long, None)
    assert len(curve) <= 121 and min(r[1] for r in curve) == -0.5 and curve[-1][0] == days[-1].isoformat()
