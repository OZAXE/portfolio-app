"""Soldes des comptes (Plus > Soldes) : relevés du CA et saisie manuelle dans l'onglet Soldes, le plus récent gagne.
Montants inventés (dépôt public)."""

from datetime import date

import pytest

from app import balances, bank_balances
from app.operations import OperationError


class FakeTab:
    def __init__(self, rows=None):
        self.rows = [list(balances.BALANCES_HEADERS)] + [list(r) for r in rows or []]

    def get_values(self):
        return [list(r) for r in self.rows]

    def append_rows(self, rows, value_input_option=None):
        assert value_input_option == "RAW"  # un nom de compte « =... » ne doit jamais devenir une formule
        self.rows += [list(r) for r in rows]


@pytest.fixture
def sheet(monkeypatch):
    """Faux Sheet : onglet Soldes et onglet Réglages en mémoire."""
    state = {"tab": None, "settings": {}}

    def tab(sheet_id, name, headers, create, write=False):
        if state["tab"] is None and create:
            state["tab"] = FakeTab()
        return state["tab"]
    for module in (balances, bank_balances):
        monkeypatch.setattr(module, "get_setting", lambda s, k: state["settings"].get(k))
        monkeypatch.setattr(module, "set_setting", lambda s, k, v: state["settings"].__setitem__(k, v))
    monkeypatch.setattr(balances, "_tab", tab)
    return state


TODAY = date(2026, 12, 5)


def test_le_plus_recent_gagne_quelle_que_soit_la_source(sheet):
    # Relevé du 30/11 à 1 426,70 €, puis 1 876,70 € tapés le 03/12 après un virement de 450 € : c'est le manuel qui compte,
    # et la variation se lit face au relevé : +450,00 €
    balances.add_statement("s", [{"name": "Livret A", "type": "Livret", "amount": 1426.70, "date": "2026-11-30"}], today=TODAY)
    view = balances.add_manual("s", {"name": "livret a", "amount": "1 876,70", "date": "2026-12-03"}, today=TODAY)
    livret = next(a for a in view["accounts"] if a["name"] == "Livret A")
    assert (livret["amount"], livret["date"], livret["source"]) == (1876.70, "2026-12-03", "manuel")
    assert livret["previous"] == {"amount": 1426.70, "date": "2026-11-30", "source": "relevé"}
    assert round(livret["amount"] - livret["previous"]["amount"], 2) == 450.00
    assert livret["role"] == "matelas"
    # Relevé suivant du 31/12, plus récent : il reprend la main
    balances.add_statement("s", [{"name": "Livret A", "type": "Livret", "amount": 1900.00, "date": "2026-12-31"}], today=TODAY)
    livret = next(a for a in balances.view("s")["accounts"] if a["name"] == "Livret A")
    assert (livret["amount"], livret["source"]) == (1900.00, "relevé")
    assert [h["date"] for h in livret["history"]] == ["2026-12-31", "2026-12-03", "2026-11-30"]


def test_releve_relu_sans_doublon_et_ancien_releve_ne_remplace_pas_un_solde_recent(sheet):
    point = {"name": "Livret Jeune", "type": "Livret", "amount": 1597.06, "date": "2026-11-30"}
    assert balances.add_statement("s", [point], today=TODAY) == 1
    assert balances.add_statement("s", [point], today=TODAY) == 0  # synchronisation refaite : rien d'ajouté
    balances.add_statement("s", [{**point, "amount": 1500.0, "date": "2026-10-31"}], today=TODAY)  # relevé d'octobre relu
    jeune = next(a for a in balances.view("s")["accounts"] if a["name"] == "Livret Jeune")
    assert (jeune["amount"], jeune["date"]) == (1597.06, "2026-11-30")
    assert jeune["previous"]["amount"] == 1500.0


def test_comptes_par_defaut_et_carte_ticket_resto(sheet):
    view = balances.build_view([], balances.read_accounts("s"), today=TODAY)
    assert [(a["name"], a["role"]) for a in view["accounts"]] == [
        ("Livret A", "matelas"), ("Livret Jeune", "matelas"), ("Compte courant", "courant"), ("Carte ticket resto", "info")]
    assert all(a["amount"] is None for a in view["accounts"])  # pas encore de solde : pas de faux 0 €
    balances.add_manual("s", {"name": "Carte ticket resto", "amount": "120"}, today=date(2026, 11, 2))
    view = balances.add_manual("s", {"name": "Carte ticket resto", "amount": "84,20"}, today=date(2026, 11, 20))
    carte = next(a for a in view["accounts"] if a["name"] == "Carte ticket resto")
    # Ancienneté comptée au jour de la lecture (aujourd'hui réel) ; variation 84,20 - 120 = -35,80
    assert carte["type"] == "Info" and carte["date"] == "2026-11-20"
    assert round(carte["amount"] - carte["previous"]["amount"], 2) == -35.80


def test_compte_nouveau_du_releve_ajoute_a_la_liste(sheet):
    balances.add_statement("s", [{"name": "LDDS", "type": "Livret", "amount": 50.0, "date": "2026-11-30"}], today=TODAY)
    roles = {a["name"]: a["role"] for a in balances.read_accounts("s")}
    assert roles["LDDS"] == "matelas" and len(roles) == 5


@pytest.mark.parametrize("payload, message", [
    ({"name": "Compte inventé", "amount": 10}, "Compte inconnu"),
    ({"name": "Livret A", "amount": "abc"}, "Solde invalide"),
    ({"name": "Livret A", "amount": 10, "date": "2026-12-06"}, "pas dans le futur"),
])
def test_saisie_refusee(sheet, payload, message):
    with pytest.raises(OperationError, match=message):
        balances.add_manual("s", payload, today=TODAY)


def test_liste_des_comptes_validee(sheet):
    with pytest.raises(OperationError, match="Deux comptes"):
        balances.save_accounts("s", [{"name": "Livret A", "role": "matelas"}, {"name": "livret a", "role": "info"}])
    with pytest.raises(OperationError, match="rôle invalide"):
        balances.save_accounts("s", [{"name": "PEL", "role": "coffre"}])
    saved = balances.save_accounts("s", [{"name": " Livret  A ", "role": "matelas"}, {"name": "PEL"}])
    assert saved == [{"name": "Livret A", "role": "matelas"}, {"name": "PEL", "role": "epargne"}]


def test_anciens_soldes_de_la_cle_bank_balances_toujours_lus(sheet):
    import json

    sheet["settings"]["bank_balances"] = json.dumps({"date": "2026-11-30", "accounts": [
        {"name": "Livret A", "type": "Livret", "amount": 1426.7, "date": "2026-11-30"},
        {"name": "Compte courant", "type": "Compte courant", "amount": 589.33, "date": "2026-11-30"}]})
    view = balances.view("s")
    assert view["date"] == "2026-11-30"
    assert {a["name"]: a["amount"] for a in view["accounts"]}["Compte courant"] == 589.33
    # Le même relevé recopié dans l'onglet ne compte pas deux fois dans l'historique
    balances.add_statement("s", [{"name": "Livret A", "type": "Livret", "amount": 1426.7, "date": "2026-11-30"}], today=TODAY)
    livret = next(a for a in balances.view("s")["accounts"] if a["name"] == "Livret A")
    assert len(livret["history"]) == 1


def test_historique_rempli_une_fois_depuis_les_anciens_releves(sheet):
    files = {"a": [{"name": "Livret A", "type": "Livret", "amount": 1000.0, "date": "2026-09-30"}],
             "b": [{"name": "Livret A", "type": "Livret", "amount": 1200.0, "date": "2026-10-31"}]}
    reads = []

    def download(f):
        reads.append(f["id"])
        return f["id"]
    original = bank_balances.read_balances_file
    bank_balances.read_balances_file = lambda content: files[content]
    try:
        exports = [{"id": "b", "modifiedTime": "2026-11-01"}, {"id": "a", "modifiedTime": "2026-10-01"}]
        assert bank_balances.backfill("s", exports, download) == 2
        assert bank_balances.backfill("s", exports, download) is None and reads == ["a", "b"]  # une seule fois
    finally:
        bank_balances.read_balances_file = original
    livret = next(a for a in balances.view("s")["accounts"] if a["name"] == "Livret A")
    assert [h["amount"] for h in livret["history"]] == [1200.0, 1000.0]
