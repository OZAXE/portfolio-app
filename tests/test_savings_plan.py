"""Plan d'épargne du budget : répartition livret / investissement, matelas, test de résistance, tickets resto."""

import json

import pytest

from app import savings_plan
from app.operations import OperationError


def test_plan_par_defaut_70_30_puis_tout_en_investissement():
    plan = savings_plan.clean_plan({}, owner=True)
    assert plan["phases"] == [{"from": "2000-01", "livret": 70}]
    assert plan["after_cushion"] == 0 and plan["cushion_months"] == 3 and plan["order_min"] == 200
    assert plan["stress"] == {"extra_needs": 0, "drop_income": False, "income_amount": 380}
    assert plan["changes"] == [{"from": "2027-04", "target": "needs", "amount": -290, "label": "Fin d'un loyer"}]


def test_plan_par_defaut_d_un_ami_sans_les_loyers_d_enzo():
    # Budget ouvert aux amis : ni la fin du loyer de Poitiers (avril 2027) ni le revenu de 380 € qui peut disparaître
    plan = savings_plan.clean_plan({})
    assert plan["changes"] == [] and plan["stress"]["income_amount"] == 0
    assert plan["phases"] == [{"from": "2000-01", "livret": 70}]


def test_plan_complet_nettoye():
    plan = savings_plan.clean_plan(owner=True, payload={
        "phases": [{"from": "2027-04", "livret": "50"}, {"from": "2026-12", "livret": 70}],
        "after_cushion": None, "cushion_months": "2", "excluded": ["2026-10", "2026-10"],
        "stress": {"extra_needs": "138", "drop_income": 1},
        "changes": [{"from": "2027-04", "amount": "-290"}, {"from": "2026-12", "target": "revenue", "amount": 351, "label": "APL"}],
        "meal_vouchers": {"2026-11": "120,5", "2026-12": "", "2026-10": 0},
    })
    assert [p["from"] for p in plan["phases"]] == ["2026-12", "2027-04"]  # paliers triés
    assert plan["after_cushion"] is None and plan["cushion_months"] == 2
    assert plan["excluded"] == ["2026-10"]
    assert plan["stress"] == {"extra_needs": 138, "drop_income": True, "income_amount": 380}
    assert [c["from"] for c in plan["changes"]] == ["2026-12", "2027-04"]
    assert plan["meal_vouchers"] == {"2026-11": 120.5}  # case vide et 0 : pas de montant
    assert plan["needs_override"] is None
    assert savings_plan.clean_plan({"needs_override": "1 600"})["needs_override"] == 1600
    assert savings_plan.clean_plan({"needs_override": ""})["needs_override"] is None  # case vidée : moyenne auto
    # Mois où les besoins ont été fixés : gardé avec un montant, effacé quand la case est vidée
    fixed = savings_plan.clean_plan({"needs_override": 1600, "needs_override_from": "2026-12"})
    assert fixed["needs_override_from"] == "2026-12"
    assert savings_plan.clean_plan({"needs_override": "", "needs_override_from": "2026-12"})["needs_override_from"] is None


@pytest.mark.parametrize("payload, message", [
    ({"phases": [{"from": "2026-12", "livret": 120}]}, "entre 0 et 100"),
    ({"phases": []}, "de 1 à"),
    ({"phases": [{"from": "2026-12", "livret": 70}, {"from": "2026-12", "livret": 50}]}, "Deux paliers"),
    ({"cushion_months": 0}, "entre 1 et 12"),
    ({"excluded": ["octobre"]}, "mois invalide"),
    ({"needs_override": 1600, "needs_override_from": "décembre"}, "mois invalide"),
    ({"changes": [{"from": "2027-04", "target": "envies", "amount": 10}]}, "besoins ou sur les revenus"),
    ({"stress": {"extra_needs": -50}}, "entre 0"),
])
def test_plan_refuse(payload, message):
    with pytest.raises(OperationError, match=message):
        savings_plan.clean_plan(payload)


def test_enregistrement_par_dessus_le_plan_garde(monkeypatch):
    settings = {}
    monkeypatch.setattr(savings_plan, "get_setting", lambda s, k: settings.get(k))
    monkeypatch.setattr(savings_plan, "set_setting", lambda s, k, v: settings.__setitem__(k, v))
    assert savings_plan.read_plan("s")["saved"] is False
    savings_plan.save_plan("s", {"cushion_months": 2, "excluded": ["2026-10"]})
    # Les tickets resto d'un mois s'ajoutent sans effacer le reste du plan ni les autres mois
    savings_plan.save_plan("s", {"meal_vouchers": {"2026-11": 120}, "merge_vouchers": True})
    plan = savings_plan.save_plan("s", {"meal_vouchers": {"2026-12": 95}, "merge_vouchers": True})
    assert plan["cushion_months"] == 2 and plan["excluded"] == ["2026-10"]
    assert plan["meal_vouchers"] == {"2026-11": 120, "2026-12": 95}
    assert "saved" not in json.loads(settings["savings_plan"])
    settings["savings_plan"] = "{abîmé"
    assert savings_plan.read_plan("s")["cushion_months"] == 3  # valeur abîmée à la main : plan par défaut
