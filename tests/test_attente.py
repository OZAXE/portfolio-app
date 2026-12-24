"""Heure d'envoi des notifications (screener/attente.py), cours en pence et récap de la semaine (notify.py)."""

import sys
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd

import attente
import notify


def left(passage, *utc):
    seconds = attente.seconds_to_send(passage, datetime(*utc, tzinfo=timezone.utc))
    return None if seconds is None else seconds / 60


def test_attente_du_matin():
    assert left("matin", 2026, 12, 25, 3, 7) == 240  # calcul fini à 4 h 07 à Paris : 4 h avant 8 h 07
    assert left("matin", 2026, 7, 10, 3, 7) == 180  # l'été, 3 h 07 UTC = 5 h 07 à Paris
    assert left("matin", 2026, 12, 25, 14, 0) == 0  # calcul fini à 15 h : envoi tout de suite
    assert left("matin", 2026, 12, 24, 22, 7) == 540  # calcul fini à 23 h 07 : 8 h 07 le lendemain
    assert left("matin", 2027, 3, 28, 0, 7) == 360  # nuit du passage à l'heure d'été : 1 h 07 -> 8 h 07 = 6 h réelles


def test_attente_du_soir():
    assert left("soir", 2026, 12, 25, 15, 7) == 120
    assert left("soir", 2026, 12, 25, 18, 0) == 0
    assert left("soir", 2026, 12, 25, 23, 30) is None  # 0 h 30 à Paris : trop tard


def test_relais_quand_l_heure_est_loin(monkeypatch, tmp_path):
    out, slept, relayed = tmp_path / "out", [], []
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(attente.time, "sleep", slept.append)
    monkeypatch.setattr(attente, "relay", relayed.append)
    monkeypatch.setattr(attente, "seconds_to_send", lambda p, now: 5 * 3600)
    attente.main("matin")
    assert slept == [attente.WAIT_MAX] and relayed == ["matin"] and out.read_text() == "relais=1\n"
    monkeypatch.setattr(attente, "seconds_to_send", lambda p, now: 600)
    attente.main("matin")
    assert slept[-1] == 600 and relayed == ["matin"]  # c'est l'heure : pas de relais


def test_alerte_de_prix_a_londres_en_livres(monkeypatch):
    # Shell à 2 800 pence = 28 £ : « au-dessus de 30 £ » ne se déclenche pas, « sous 29 £ » oui
    class Ticker:
        def __init__(self, ticker):
            self.history_metadata = {"currency": "GBp" if ticker.endswith(".L") else "EUR"}

        def history(self, period):
            return pd.DataFrame({"Close": [2790.0, 2800.0]})

    monkeypatch.setitem(sys.modules, "yfinance", SimpleNamespace(Ticker=Ticker))
    prices = notify.closing_prices(["SHEL.L", "AI.PA"])
    assert prices == {"SHEL.L": 28.0, "AI.PA": 2800.0}
    alerts = [{"id": "1", "ticker": "SHEL.L", "direction": "Au-dessus", "price": 30},
              {"id": "2", "ticker": "SHEL.L", "direction": "Sous", "price": 29}]
    assert [e["id"] for e in notify.price_alert_events(alerts, prices)] == ["2"]


def test_recap_du_samedi_rattrape_le_dimanche():
    assert notify.weekly_day(date(2026, 12, 26)) == date(2026, 12, 25)
    assert notify.weekly_day(date(2026, 12, 27)) is None  # déjà parti samedi
    assert notify.weekly_day(date(2026, 12, 27), missed=True) == date(2026, 12, 25)
    assert notify.weekly_day(date(2026, 12, 28), missed=True) is None
