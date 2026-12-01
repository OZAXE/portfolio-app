"""Soldes des livrets et du compte courant lus dans l'export du Crédit Agricole (bank_balances.py).
Montants, titulaire et numéros inventés : le dépôt est public, aucun vrai relevé ici."""

import io
import json

import openpyxl

from app import balances
from app import bank_balances as bb
from app import budget_import as bi

# Même disposition que le vrai export du 30/11/2026 : compte de dépôt avec ses opérations, puis un livret sans
# opération, puis un livret avec opérations. Le solde est dans la 2e colonne de la ligne sous l'intitulé du compte,
# le montant dans la 3e, en texte avec espace fine insécable.
EXPORT = [["Téléchargement du 30/11/2026"], ["M.       DUPONT JEAN"], ["Compte de Dépôt n° 00000000001"],
          [None, "Solde au 30/11/2026", " 412,50 €"], ["Liste des opérations du compte entre le 01/11/2026 et le 30/11/2026"],
          ["Date d'opération", "Libellé", "Débit euros", "Crédit euros"],
          ["27/11/2026", "Paiement par carte - X9900 BOULANGERIE DU PORT", "4.2", None],
          ["M.       DUPONT JEAN"], ["Livret Jeune Mozaic carte n° 00000000002"],
          [None, "Solde au 30/11/2026", " 1 250,00 €"], ["Aucune opération effectuée sur ce compte"],
          ["M.       DUPONT JEAN"], ["Livret A carte n° 00000000003"],
          [None, "Solde au 29/11/2026", " 2 004,10 €"],
          ["Date d'opération", "Libellé", "Débit euros", "Crédit euros"],
          ["28/11/2026", "Virement en votre faveur - DE MON COMPTE", None, "100.0"]]


def xlsx(rows) -> bytes:
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_soldes_de_chaque_compte_sans_numero():
    assert bb.read_balances(EXPORT) == [
        {"name": "Compte courant", "type": "Compte courant", "amount": 412.5, "date": "2026-11-30"},
        {"name": "Livret Jeune", "type": "Livret", "amount": 1250.0, "date": "2026-11-30"},
        {"name": "Livret A", "type": "Livret", "amount": 2004.1, "date": "2026-11-29"}]
    assert "0000" not in json.dumps(bb.read_balances(EXPORT))  # numéros de compte jamais gardés


def test_intitule_inconnu_et_titulaire_pris_pour_un_compte():
    # Un compte inconnu garde son nom coupé avant le numéro ; « Marcel » ne doit pas passer pour un CEL
    assert bb.account_name("Livret Sociétaire carte n° 000") == ("Livret Sociétaire", "Livret")
    assert bb.account_name("Livret de Développement Durable n° 000") == ("LDDS", "Livret")
    rows = [["Livret A n° 1"], ["M. MARCEL MARTIN"], [None, "Solde au 01/12/2026", "10,00 €"]]
    assert bb.read_balances(rows)[0]["name"] == "Livret A"
    assert bb.read_balances([[None, "Solde au 01/12/2026", "10,00 €"]]) == []  # solde sans compte au-dessus


def test_relu_seulement_quand_le_dernier_releve_change(monkeypatch):
    settings, downloads = {}, []
    files = {"a": xlsx(EXPORT), "b": xlsx([["Livret A n° 3"], [None, "Solde au 15/11/2026", "1 900,00 €"]])}

    def download(f):
        downloads.append(f["id"])
        return files[f["id"]]
    monkeypatch.setattr(bb, "get_setting", lambda s, k: settings.get(k))
    monkeypatch.setattr(bb, "set_setting", lambda s, k, v: settings.__setitem__(k, v))
    monkeypatch.setattr(balances, "add_statement", lambda s, accounts: len(accounts))  # historique : test_balances.py
    listing = [{"id": "b", "name": "CA20261115.xlsx", "modifiedTime": "2026-11-15T10:00:00Z"},
               {"id": "a", "name": "CA20261130.xlsx", "modifiedTime": "2026-11-30T14:00:00Z"}]
    assert bb.refresh("s", listing, download)["date"] == "2026-11-30"  # le plus récent seulement
    assert downloads == ["a"]
    assert bb.refresh("s", listing, download) is None and downloads == ["a"]  # inchangé : pas retéléchargé
    # Le vieux relevé remplacé sur Drive devient « le plus récent modifié » : il ne remplace pas des soldes plus récents
    listing[0]["modifiedTime"] = "2026-12-01T08:00:00Z"
    assert bb.refresh("s", listing, download) is None
    assert bb.public(bb.stored("s")) == {"date": "2026-11-30", "accounts": bb.read_balances(EXPORT)}


def test_synchronisation_du_budget_garde_les_soldes(monkeypatch):
    settings = {"budget_folder": "dossier", "budget_files": json.dumps({"a": "2026-11-30T14:00:00Z"})}
    monkeypatch.setattr(balances, "add_statement", lambda s, accounts: len(accounts))
    for module in (bi, bb):
        monkeypatch.setattr(module, "get_setting", lambda s, k: settings.get(k))
        monkeypatch.setattr(module, "set_setting", lambda s, k, v: settings.__setitem__(k, v))
    monkeypatch.setattr(bi, "drive_files", lambda folder: [
        {"id": "a", "name": "CA20261130.xlsx", "mimeType": bi.XLSX, "modifiedTime": "2026-11-30T14:00:00Z"}])
    monkeypatch.setattr(bi, "download", lambda f: xlsx(EXPORT))
    # Relevé déjà rangé dans le budget avant cette fonction : ses soldes sont quand même lus
    result = bi.sync("s")
    assert result["balances"] is True and result["added"] == 0
    assert [a["amount"] for a in json.loads(settings["bank_balances"])["accounts"]] == [412.5, 1250.0, 2004.1]
