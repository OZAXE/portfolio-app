import json
from datetime import datetime, timedelta, timezone

import pytest

import financials
import run


def test_price_scale_inferred_for_pence():
    record = {"price": 46.645}
    run.infer_price_scale(record, 4664.5)
    assert record["price_scale"] == 0.01
    run.infer_price_scale(record := {"price": 100.0}, 100.0)
    assert record["price_scale"] == 1.0


def test_margin_recomputed_with_new_price():
    record = {"intrinsic_value": 100.0, "price_scale": 1.0}
    run.refresh_with_price(record, 80.0)
    assert record["margin_of_safety"] == 20.0 and record["dcf_reliable"] is True
    run.refresh_with_price(record, 300.0)
    assert record["dcf_reliable"] is False


def test_fair_value_follows_daily_price():
    # Ingrédients gardés (DCF 100, PER du secteur 80) : seul le cours change d'une nuit sur l'autre
    record = {"intrinsic_value": 100.0, "fair_value_pe": 80.0, "fair_value_pb": None, "price_scale": 1.0}
    run.refresh_with_price(record, 70.0)
    assert record["fair_value"] == 90 and record["fair_value_verdict"] == "sous-évaluée"
    run.refresh_with_price(record, 90.0)
    assert record["fair_value_verdict"] == "correcte"
    # Cours à 38 : le DCF (2,6 fois le cours) n'est plus fiable, il sort de la moyenne ; reste une seule
    # méthode, donc pas de verdict franc
    run.refresh_with_price(record, 38.0)
    assert record["fair_value"] == 80 and record["fair_value_verdict"] == "incertaine"


def test_old_record_without_fair_value_is_left_alone():
    record = {"intrinsic_value": 100.0, "price_scale": 1.0}
    run.refresh_with_price(record, 80.0)
    assert "fair_value" not in record


def test_weekly_history_appends_once_per_week(tmp_path):
    path = tmp_path / "history.json"
    stocks = {"AAA": {"price": 10.0, "intrinsic_value": 12.0, "margin_of_safety": 16.7, "quality_score": 14.0, "dcf_reliable": True},
              "BBB": {"error": "x"}}
    run.update_history(path, stocks)
    run.update_history(path, stocks)  # même semaine : pas de second relevé
    history = json.loads(path.read_text())
    assert len(history["dates"]) == 1
    assert history["series"]["AAA"] == [[10.0, 12.0, 16.7, 14.0, 1, None, None]]  # fiche sans prix juste : None
    assert history["series"]["BBB"] == [None]


def test_prix_juste_ajoute_au_releve_hebdomadaire(tmp_path):
    # Relevé de la semaine dernière à 5 valeurs (avant le prix juste) : il reste tel quel, le nouveau en a 6
    path = tmp_path / "history.json"
    old = (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat()
    path.write_text(json.dumps({"dates": [old], "series": {"AI.PA": [[168.2, 66.57, -152.7, 12.0, 0]]}}))
    run.update_history(path, {"AI.PA": {"price": 170.0, "intrinsic_value": 66.57, "fair_value": 193.456, "quality_score": 12.0,
                                        "fair_value_verdict": "incertaine"}})
    assert json.loads(path.read_text())["series"]["AI.PA"] == [[168.2, 66.57, -152.7, 12.0, 0], [170.0, 66.57, None, 12.0, 0, 193.46, "i"]]


def test_releve_garde_chaque_methode_du_prix_juste(tmp_path):
    # PER du secteur, PER historique, valeur comptable : absente (hors banques), elle n'est pas écrite
    path = tmp_path / "history.json"
    run.update_history(path, {"AI.PA": {"price": 170.0, "fair_value": 121.8, "fair_value_pe": 88.1, "fair_value_hist_pe": 155.52, "fair_value_pb": None},
                              "BNP.PA": {"price": 80.0, "fair_value": 90.0, "fair_value_pb": 90.0}})
    series = json.loads(path.read_text())["series"]
    assert series["AI.PA"][0][7:] == [88.1, 155.52]
    assert series["BNP.PA"][0][7:] == [None, None, 90.0]


def test_new_ticker_history_is_aligned(tmp_path):
    path = tmp_path / "history.json"
    old = (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat()
    path.write_text(json.dumps({"dates": [old], "series": {"AAA": [[1, 1, 0, 10, 1]]}}))
    run.update_history(path, {"AAA": {"price": 2.0}, "NEW": {"price": 5.0}})
    series = json.loads(path.read_text())["series"]
    assert len(series["NEW"]) == 2 and series["NEW"][0] is None


def test_sec_annual_facts_keep_full_years_and_latest_filing():
    facts = [
        {"form": "10-K", "start": "2024-01-01", "end": "2024-12-31", "val": 100, "filed": "2025-02-01"},
        {"form": "10-K", "start": "2024-01-01", "end": "2024-12-31", "val": 105, "filed": "2026-02-01"},  # retraité
        {"form": "10-K", "start": "2024-10-01", "end": "2024-12-31", "val": 30, "filed": "2025-02-01"},  # trimestre
        {"form": "10-Q", "start": "2024-01-01", "end": "2024-12-31", "val": 1, "filed": "2025-02-01"},
    ]
    assert financials._annual_facts(facts, instant=False) == {2024: 105}


def test_financial_history_merge_keeps_archived_years():
    existing = {"currency": "EUR", "years": [{"year": 2020, "revenue": 10.0}, {"year": 2021, "revenue": 11.0}]}
    fresh = {"currency": "EUR", "source": "Yahoo", "years": {2021: {"revenue": 11.5}, 2022: {"revenue": 12.0, "net_income": 1.2}}}
    merged = financials.merge(existing, fresh)
    assert [(y["year"], y["revenue"]) for y in merged["years"]] == [(2020, 10.0), (2021, 11.5), (2022, 12.0)]
    assert merged["years"][-1]["net_margin"] == pytest.approx(0.1)


def test_fiche_reanalysee_garde_les_valeurs_de_la_veille(tmp_path, monkeypatch):
    """Bug trouvé le 24/12/2026 : la fiche réanalysée perdait ses prev_*, donc plus aucune alerte de la nuit. Air Liquide à
    180 € et « correcte » hier, réanalysée à 144 € (-20 %) et « sous-évaluée » : deux alertes."""
    from app.alerts import compute_alerts

    entry = {"ticker": "AI.PA", "name": "Air Liquide", "region": "Europe", "country": "France", "indices": "", "sector": "Matériaux"}
    old = {"ticker": "AI.PA", "name": "Air Liquide", "price": 180.0, "fair_value_verdict": "correcte", "quality_score": 12.0,
           "prev_price": 90.0, "prev_margin_of_safety": 5.0, "fundamentals_updated": "2026-12-23T03:00:00+00:00"}
    fresh = {"ticker": "AI.PA", "name": "Air Liquide", "error": None, "price": 144.0, "fair_value_verdict": "sous-évaluée",
             "fair_value_upside_pct": 25.0, "quality_score": 12.0, "fundamentals_updated": "2026-12-24T03:00:00+00:00"}
    (tmp_path / "screener.json").write_text(json.dumps({"stocks": [old]}))
    monkeypatch.setattr(run, "load_universe", lambda: [entry])
    monkeypatch.setattr(run, "load_followed", lambda *a: [])
    monkeypatch.setattr(run, "fetch_prices", lambda tickers: {"AI.PA": 144.0})
    monkeypatch.setattr(run, "analyze", lambda e, d=None: dict(fresh))
    monkeypatch.setattr(run, "add_market_cap_eur", lambda s: None)
    monkeypatch.setattr(run, "DELAY_BETWEEN_TICKERS", 0)
    monkeypatch.setattr("sys.argv", ["run.py", "--data-dir", str(tmp_path)])
    run.main()
    data = json.loads((tmp_path / "screener.json").read_text())
    stock = data["stocks"][0]
    # Veille = hier (180), pas l'avant-veille (90) ; une valeur absente hier n'a pas de veille
    assert stock["price"] == 144 and stock["prev_price"] == 180 and "prev_margin_of_safety" not in stock
    messages = [e["message"] for e in compute_alerts({"AI.PA"}, set(), data, None)["events"]]
    assert messages == ["Air Liquide passe sous son prix juste (potentiel +25 %)", "Air Liquide recule de 20.0 % sur la dernière séance"]


def test_chute_enorme_signalee_comme_une_possible_division():
    from app.alerts import compute_alerts

    stock = {"ticker": "AAPL", "name": "Apple", "price": 100.0, "prev_price": 400.0}  # division 4 pour 1 : -75 %
    event = compute_alerts({"AAPL"}, set(), {"stocks": [stock]}, None)["events"][0]
    assert "75.0 %" in event["message"] and "division d'actions possible" in event["message"]
