"""Objectifs du budget (Plus > Budget) : paliers en % des revenus, gardés dans l'onglet Réglages."""

import json

import pytest

from app import budget_goals
from app.operations import OperationError

# Exemple d'Enzo : deux loyers jusqu'en mars, puis un seul
DEUX_PALIERS = {"phases": [
    {"from": "2027-04", "needs": 55, "wants": 15, "save": 30},
    {"from": "2026-12", "needs": "65", "wants": 15, "save": 20, "caps": [
        {"label": "Bouffe", "cats": ["Courses", "Restaurant/Bar", "Courses"], "value": "300", "unit": "eur"},
        {"cats": ["Shopping"], "value": "5"}]},
], "kinds": {"Abonnements": "envie", "Santé|Sport/Fitness": "envie"}}


def test_paliers_tries_et_plafonds_vides_ignores():
    goals = budget_goals.clean_goals(DEUX_PALIERS)
    assert [p["from"] for p in goals["phases"]] == ["2026-12", "2027-04"]
    # « 65 » en texte lu comme un nombre ; catégorie en double retirée ; sans nom, le plafond prend celui de ses
    # catégories ; sans unité, en % des revenus
    assert goals["phases"][0] == {"from": "2026-12", "needs": 65, "wants": 15, "save": 20, "caps": [
        {"label": "Bouffe", "cats": ["Courses", "Restaurant/Bar"], "value": 300.0, "unit": "eur"},
        {"label": "Shopping", "cats": ["Shopping"], "value": 5, "unit": "pct"}]}
    assert goals["kinds"] == {"Abonnements": "envie", "Santé|Sport/Fitness": "envie"}


@pytest.mark.parametrize("phase, message", [
    ({"from": "2026-12", "needs": 60, "wants": 30, "save": 20}, "doivent faire 100"),  # 110 %
    ({"from": "12/2026", "needs": 50, "wants": 30, "save": 20}, "Mois de départ invalide"),
    ({"from": "2026-13", "needs": 50, "wants": 30, "save": 20}, "Mois de départ invalide"),
    ({"from": "2026-12", "needs": 150, "wants": -30, "save": -20}, "entre 0 et 100"),
    ({"from": "2026-12", "needs": "abc", "wants": 30, "save": 20}, "pourcentage invalide"),
    ({"from": "2026-12", "needs": 50, "wants": 30, "save": 20, "caps": [{"cats": ["Courses"], "value": 120}]}, "entre 0 et 100"),
    ({"from": "2026-12", "needs": 50, "wants": 30, "save": 20, "caps": [{"cats": ["Courses"], "value": -300, "unit": "eur"}]}, "montant entre"),
    ({"from": "2026-12", "needs": 50, "wants": 30, "save": 20, "caps": [{"cats": [], "value": 300, "unit": "eur"}]}, "au moins une catégorie"),
    ({"from": "2026-12", "needs": 50, "wants": 30, "save": 20, "caps": [{"cats": ["Courses"], "value": 300, "unit": "$"}]}, "Unité"),
])
def test_palier_refuse(phase, message):
    with pytest.raises(OperationError, match=message):
        budget_goals.clean_goals({"phases": [phase]})


def test_deux_paliers_le_meme_mois_refuses():
    phase = {"from": "2026-12", "needs": 50, "wants": 30, "save": 20}
    with pytest.raises(OperationError, match="Deux paliers"):
        budget_goals.clean_goals({"phases": [phase, dict(phase)]})


def test_classement_refuse():
    with pytest.raises(OperationError, match="besoin"):
        budget_goals.clean_goals({"kinds": {"Courses": "luxe"}})


def test_enregistre_puis_relu(monkeypatch):
    store = {}
    monkeypatch.setattr(budget_goals, "set_setting", lambda sheet, key, value: store.__setitem__(key, value))
    monkeypatch.setattr(budget_goals, "get_setting", lambda sheet, key: store.get(key))
    assert budget_goals.read_goals("s") is None
    saved = budget_goals.save_goals("s", DEUX_PALIERS)
    assert json.loads(store["budget_goals"]) == saved
    assert budget_goals.read_goals("s") == saved
    # Tout effacé : la clé est vidée, pas d'objectif
    budget_goals.save_goals("s", {"phases": [], "kinds": {}})
    assert store["budget_goals"] is None and budget_goals.read_goals("s") is None


def test_valeur_abimee_a_la_main_ignoree(monkeypatch):
    monkeypatch.setattr(budget_goals, "get_setting", lambda sheet, key: "{pas du json")
    assert budget_goals.read_goals("s") is None
    monkeypatch.setattr(budget_goals, "get_setting", lambda sheet, key: '{"phases": [{"from": "2026-12", "needs": 90, "wants": 30, "save": 20}]}')
    assert budget_goals.read_goals("s") is None
