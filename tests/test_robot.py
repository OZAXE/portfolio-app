"""Code des tâches de nuit (ROBOT_TOKEN, audit de décembre 2026) : il remplace le code administrateur dans GitHub Actions
et n'ouvre que les routes du job nocturne. S'il fuitait dans un journal public, ni le portefeuille, ni le budget, ni les
soldes d'Enzo ne seraient lisibles, et rien ne pourrait être saisi dans un Sheet."""

import pytest
from fastapi.testclient import TestClient

from app import main, users

ROBOT_CODE = "r" * 32
ADMIN = users.User(name="Enzo", token="code-admin", sheet_id="sheetEnzo", admin=True)
FRIEND = users.User(name="Paul", token="code-paul", sheet_id="sheetPaul")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ROBOT_TOKEN", ROBOT_CODE)
    monkeypatch.setattr(users, "USERS", [ADMIN])
    monkeypatch.setattr(users, "members", lambda refresh=False: [])
    monkeypatch.setattr(main, "_bad_codes", main.defaultdict(list))
    monkeypatch.setattr(main.users_config, "all_users", lambda: [])  # job nocturne sur une liste vide : pas de Google
    return TestClient(main.app)


def get(client, path, code):
    return client.get(path, headers={"X-Access-Token": code})


def test_le_code_robot_est_reconnu(client):
    assert users.resolve(ROBOT_CODE).robot
    assert get(client, "/me", ROBOT_CODE).json() == {"name": "Robot", "admin": False, "briefs": False}  # check-token.yml


def test_le_robot_ouvre_les_routes_du_job_nocturne(client):
    assert get(client, "/notifications/users", ROBOT_CODE).status_code == 200
    assert client.post("/budget/sync-all", headers={"X-Access-Token": ROBOT_CODE}).json() == {"users": []}


@pytest.mark.parametrize("path", ["/portfolio/overview", "/budget", "/bank", "/transactions", "/settings"])
def test_le_robot_ne_lit_aucun_sheet(client, path):
    assert get(client, path, ROBOT_CODE).status_code == 403


def test_le_robot_ne_saisit_rien_ni_ne_construit_de_sheet(client):
    headers = {"X-Access-Token": ROBOT_CODE}
    assert client.post("/operations", json={}, headers=headers).status_code == 403
    assert client.post("/admin/sheet/setup?target=x", headers=headers).status_code == 403  # migration = lecture d'un Sheet


def test_l_administrateur_garde_les_routes_du_robot(client):
    assert get(client, "/notifications/users", "code-admin").status_code == 200


def test_un_ami_n_a_pas_les_routes_du_robot(client, monkeypatch):
    monkeypatch.setattr(main, "resolve", lambda token: FRIEND)
    assert get(client, "/notifications/users", "code-paul").status_code == 403


def test_code_robot_trop_court_ignore(monkeypatch):
    # « robot2026 » se devinerait : en dessous de 24 caractères, le code robot n'existe pas
    monkeypatch.setenv("ROBOT_TOKEN", "robot2026")
    monkeypatch.setattr(users, "USERS", [ADMIN])
    monkeypatch.setattr(users, "members", lambda refresh=False: [])
    assert users.robot() is None and users.resolve("robot2026") is None


def test_les_taches_de_nuit_preferent_le_code_robot(monkeypatch):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "screener"))
    import notify

    monkeypatch.setenv("APP_ACCESS_TOKEN", "code-admin")
    monkeypatch.delenv("ROBOT_ACCESS_TOKEN", raising=False)
    assert notify.robot_token() == "code-admin"  # secours tant que le secret n'est pas créé
    monkeypatch.setenv("ROBOT_ACCESS_TOKEN", ROBOT_CODE)
    assert notify.robot_token() == ROBOT_CODE


def test_espace_colle_avec_le_code_robot_ignore(monkeypatch):
    # Code collé dans Render avec un retour à la ligne (copié depuis un message) : reconnu quand même
    monkeypatch.setenv("ROBOT_TOKEN", ROBOT_CODE + " \n")
    monkeypatch.setattr(users, "USERS", [ADMIN])
    monkeypatch.setattr(users, "members", lambda refresh=False: [])
    assert users.resolve(ROBOT_CODE).robot
