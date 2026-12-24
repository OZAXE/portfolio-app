"""Note de qualité sans le prix, note de prix, fonds cotés, cours figés et « bon moment » (décembre 2026)."""

import json

import pytest

import run
from app.alerts import compute_alerts
from app.data import CompanyFinancials
from app.funds import is_fund
from app.quality import is_champion, is_good_moment, points, price_score, quality_score
from app.sectors import BALANCE_SHEET_PROFILE, DEFAULT_PROFILE
from app.valuation import evaluate_company


def company(**kw):
    base = dict(ticker="TEST", name="Test SA", quote_type="EQUITY", currency="EUR", financial_currency="EUR", current_price=100.0,
                market_cap=1e9, sector="Industrials", industry="Specialty Industrial Machinery", return_on_equity=0.2,
                operating_margin=0.15, debt_to_equity=40.0, trailing_pe=20.0, price_to_book=3.0)
    return CompanyFinancials(**{**base, **kw})


def test_points_entre_les_paliers():
    tiers = (0.25, 0.14, 0.07)
    assert points(0.30, tiers) == 5 and points(0.14, tiers) == 3.5 and points(0.07, tiers) == 2
    assert points(0.195, tiers) == 4.2  # à mi-chemin de 14 et 25 % : 4,25 arrondi
    assert points(0.035, tiers) == 1 and points(0.0, tiers) == 0  # sous 7 %, zéro à 0 %
    assert points(10, (15, 25, 40), False) == 5 and points(20, (15, 25, 40), False) == pytest.approx(4.2, abs=0.1)


def test_le_prix_n_entre_plus_dans_la_qualite():
    cheap, dear = (evaluate_company(company(trailing_pe=pe, fcf_history=[4e7, 4e7, 4e7])) for pe in (10, 60))
    assert cheap.quality_score == dear.quality_score is not None
    assert cheap.price_score > dear.price_score


def test_pas_de_note_sans_assez_de_donnees():
    # Michelin chez Yahoo certains jours : ni ROE ni marge. Avant : 20/20 sur le seul PER
    result = evaluate_company(company(return_on_equity=None, operating_margin=None, debt_to_equity=None))
    assert result.quality_score is None and "roic" in result.quality_missing
    assert any("données insuffisantes" in n for n in result.notes)
    # Marge, croissance et dette connues, mais pas la rentabilité du capital : pas de note non plus
    assert quality_score({"operating_margin": 0.3, "revenue_cagr": 0.1, "net_debt_ebitda": 0.5}, DEFAULT_PROFILE, False)[0] is None


def test_note_detaillee_calculee_a_la_main():
    # ROIC 14 % -> 3,5 ; marge 25 % -> 5 ; ventes +6 % (3,5) et BPA +15 % (5) -> 4,2 ; dette 3 ans -> 2 : 14,7 / 20
    m = {"roic_median": 0.14, "roe": 0.9, "operating_margin": 0.25, "revenue_cagr": 0.06, "eps_cagr": 0.15, "net_debt_ebitda": 3.0}
    score, criteria, missing = quality_score(m, DEFAULT_PROFILE, False)
    assert [(c["key"], c["points"]) for c in criteria] == [("roic", 3.5), ("margin", 5), ("growth", 4.2), ("net_debt", 2)]
    assert score == 14.7 and missing == []


def test_banque_notee_sur_son_roe_dans_la_duree():
    # Une seule bonne année (ROE 17 % mais 7 % en médiane) ne vaut pas la note maximale : (5 + 2) / 10 x 20 = 14
    score, criteria, missing = quality_score({"roe": 0.17, "roe_median": 0.07, "operating_margin": 0.4}, BALANCE_SHEET_PROFILE, True)
    assert score == 14 and missing == ["growth"]


def test_note_de_prix_et_valeur_comptable_aberrante():
    assert price_score({"pe": 15}, DEFAULT_PROFILE, False)[0] is None  # un seul critère
    # PER 25 : 3,5 ; à son niveau habituel : 3,5 ; cash-flow libre 5 % : 3,5 -> 14
    assert price_score({"pe": 25, "hist_pe_median": 25, "fcf_yield": 0.05}, DEFAULT_PROFILE, False)[0] == 14
    # Berkshire B : cours / valeur comptable de 0,001 chez Yahoo, ignoré
    assert [c["key"] for c in price_score({"pe": 10, "hist_pe_median": 10, "pb": 0.001}, BALANCE_SHEET_PROFILE, True)[1]] == ["pe", "pe_past"]


@pytest.mark.parametrize("ticker,name,industry,summary,expected", [
    ("SMT.L", "Scottish Mortgage Ord", None, "", True),
    ("BNKR.L", "Bankers Ord", "Asset Management", "The Bankers Investment Trust PLC is a closed ended equity mutual fund", True),
    ("PSH.L", "Pershing Square Holdings, Ltd.", "Asset Management", "a closed-ended fund launched by", True),
    ("INPP.L", "International Public Partnerships Limited", "Asset Management", "", True),
    ("BLK", "BlackRock, Inc.", "Asset Management", "a publicly owned investment manager. It manages mutual funds", False),
    ("SPG", "Simon Property Group", "REIT - Retail", "a real estate investment trust", False),
    ("BBOX.L", "Tritax Big Box Ord", None, "", False),
    ("AI.PA", "L'Air Liquide S.A.", "Specialty Chemicals", None, False),
])
def test_fonds_reconnus(ticker, name, industry, summary, expected):
    assert is_fund(ticker, name, industry, summary) is expected


def test_fonds_sans_note_ni_prix_juste():
    result = evaluate_company(company(ticker="SMT.L", name="Scottish Mortgage Ord", industry=None, trailing_pe=4), {"median": 9, "eps": 25})
    assert result.is_fund and result.quality_score is None and result.fair_value is None and result.price_score is None


def test_per_des_actions_coreennes_sur_le_benefice_archive():
    history = {"eps": 5.0, "eps_year": 2025, "median": 12.0, "years": [1, 2, 3]}
    result = evaluate_company(company(trailing_pe=None), history)
    assert result.pe == 20 and result.pe_from_year == 2025
    # Passée en perte depuis : le PER manque pour une bonne raison
    assert evaluate_company(company(trailing_pe=None, return_on_equity=-0.1), history).pe is None


def test_cash_flow_libre_des_comptes_plutot_que_celui_de_yahoo():
    # Air Liquide : 0,24 Md chez Yahoo sur 12 mois, 2,8 Md dans les comptes. 10 M d'actions, 30 M de cash : 3 par action
    result = evaluate_company(company(free_cash_flow=1e6, fcf_history=[28e6, 29e6, 30e6]))
    assert result.fcf_yield == 0.03 and result.fcf_unusual is None
    low = evaluate_company(company(fcf_history=[30e6, 30e6, 3e6]))  # moyenne 21 M, dernier exercice 3 M
    assert low.fcf_unusual == "bas" and low.fcf_per_share_avg == 2.1


def test_cours_fige_signale(tmp_path):
    path = tmp_path / "history.json"
    path.write_text(json.dumps({"dates": ["2026-12-01", "2026-12-07", "2026-12-13", "2026-12-19"], "series": {
        "KVUE": [[19.3], [19.31], [19.31], [19.31]], "WBD": [[30.95], [30.95], [30.95], None], "AI.PA": [[180], [181], [184.88], [184.88]]}}))
    stocks = {"KVUE": {"price": 19.31}, "WBD": {"price": 30.95}, "AI.PA": {"price": 184.88}, "NEW": {"price": 5.0}}
    run.mark_stale(stocks, path)
    assert {t: s["stale_since"] for t, s in stocks.items()} == {"KVUE": "2026-12-07", "WBD": "2026-12-01", "AI.PA": None, "NEW": None}


CHAMPION = {"ticker": "V", "name": "Visa", "quality_score": 19.0, "roic_median": 0.4, "revenue_cagr": 0.1, "eps_cagr": 0.12,
            "net_debt_ebitda": 0.3, "pe": 28.0, "hist_pe_median": 30.0}


def test_championne_et_bon_moment():
    assert is_champion(CHAMPION) and not is_champion({**CHAMPION, "eps_cagr": None}) and not is_champion({**CHAMPION, "fund": True})
    assert is_good_moment(CHAMPION, None)  # 28 / 30 = 0,93, sous 0,95
    assert not is_good_moment({**CHAMPION, "pe": 29.4}, False)  # 0,98 : pas encore...
    assert is_good_moment({**CHAMPION, "pe": 29.4}, True)  # ... mais elle y reste si elle y était
    assert not is_good_moment({**CHAMPION, "pe": 31}, True)


def test_alerte_bon_moment_une_seule_fois():
    def events(**kw):
        return [e["type"] for e in compute_alerts(set(), {"V"}, {"stocks": [{**CHAMPION, **kw}]}, None)["events"]]
    assert events(good_moment=True, prev_good_moment=False) == ["bon moment"]
    assert events(good_moment=True, prev_good_moment=True) == []
    assert events(good_moment=True) == []  # première nuit : pas de rafale
    assert events(good_moment=True, prev_good_moment=False, stale_since="2026-11-01") == []


def test_changement_de_formule_sans_fausse_alerte():
    def events(**kw):
        return compute_alerts({"AI.PA"}, set(), {"stocks": [{"ticker": "AI.PA", "quality_score": 9, "prev_quality_score": 16, **kw}]}, None)["events"]
    assert events(score_version=2) == []
    assert len(events(score_version=2, prev_score_version=2)) == 1


def test_date_de_la_nouvelle_note_dans_l_historique(tmp_path):
    path = tmp_path / "history.json"
    run.update_history(path, {"AI.PA": {"price": 1.0, "quality_score": 12.5, "score_version": 2}})
    history = json.loads(path.read_text())
    assert history["score_v2_from"] == history["dates"][0]
