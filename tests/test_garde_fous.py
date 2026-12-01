"""Garde-fous de l'audit de sécurité de décembre 2026 (budget ouvert aux amis) : un seul serveur gratuit de 512 Mo sert
tout le monde, donc un fichier ou une série de requêtes démesurés ne doit pas pouvoir le faire tomber ; et le seul script
venu d'un autre site (Chart.js) est vérifié par empreinte, puisque le code d'accès est gardé dans le navigateur."""

import io
import re
import zipfile
from pathlib import Path

import pytest

from app import budget_import as bi
from app import budget_rules as br
from app import main

ROOT = Path(__file__).resolve().parent.parent


# --- Relevés lus sur Drive ---

def test_fichier_drive_trop_gros_refuse_sans_le_telecharger(monkeypatch):
    calls = []
    monkeypatch.setattr(bi, "_get", lambda *a, **k: calls.append(a))
    # 6 Mo annoncés par Drive (un relevé du CA sur un an : ~60 Ko) : refusé avant tout téléchargement
    with pytest.raises(ValueError, match="trop volumineux"):
        bi.download({"id": "f", "name": "gros.csv", "mimeType": "text/csv", "size": "6000000"})
    assert calls == []


def test_google_sheet_trop_gros_refuse_apres_l_export(monkeypatch):
    class Response:
        content = b"x" * (bi.MAX_EXPORT_BYTES + 1)
    # Un Google Sheet natif n'a pas de taille dans Drive : contrôlé une fois exporté
    monkeypatch.setattr(bi, "_get", lambda *a, **k: Response())
    with pytest.raises(ValueError, match="trop volumineux"):
        bi.download({"id": "f", "name": "releve", "mimeType": bi.GOOGLE_SHEET})


def test_csv_trop_long_refuse(monkeypatch):
    monkeypatch.setattr(br, "MAX_ROWS", 3)
    content = "Date;Libellé;Montant\n" + "".join(f"0{d}/11/2026;CAFE;-2,50\n" for d in range(1, 6))
    with pytest.raises(ValueError, match="trop long"):
        br.read_export_file(content.encode())
    assert len(br.read_export_file("Date;Libellé;Montant\n01/11/2026;CAFE;-2,50\n".encode())) == 1


def test_bombe_zip_refusee_avant_openpyxl():
    # 60 Mo de zéros se compressent en ~60 Ko : l'archive annonce plus que MAX_XLSX_UNPACKED (50 Mo) une fois décompressée
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"0" * 60_000_000)
    content = buffer.getvalue()
    assert len(content) < 200_000
    with pytest.raises(ValueError, match="trop volumineux"):
        br.read_export_file(content)


def test_xlsx_casse_message_clair():
    with pytest.raises(ValueError, match="illisible"):
        br.open_workbook(b"PK pas une vraie archive")


# --- Caches en mémoire plafonnés ---

def test_cache_plafonne_retire_les_plus_anciennes():
    cache = {}
    for ticker in ["AI.PA", "MC.PA", "AAPL", "OR.PA"]:
        main._remember(cache, ticker, 1, limit=3)
    assert list(cache) == ["MC.PA", "AAPL", "OR.PA"]
    main._remember(cache, "MC.PA", 2, limit=3)  # relue : redevient la plus récente
    main._remember(cache, "SU.PA", 1, limit=3)
    assert list(cache) == ["OR.PA", "MC.PA", "SU.PA"]


def test_actualites_refusent_un_ticker_invalide(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(main, "resolve", lambda token: main.users_config.User("Test", "t", "sheet"))
    response = TestClient(main.app).get("/news/AI.PA%20OR%201=1", headers={"X-Access-Token": "t"})
    assert response.status_code == 400


# --- Chart.js vérifié par empreinte ---

def test_chart_js_charge_avec_une_empreinte():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    tags = re.findall(r"<script\s[^>]*src=\"https?://[^\"]+\"[^>]*>", html)
    assert tags, "aucun script externe trouvé"
    for tag in tags:  # tout script venu d'un autre site doit avoir son empreinte
        assert re.search(r'integrity="sha384-[A-Za-z0-9+/=]{64}"', tag) and 'crossorigin="anonymous"' in tag, tag
    url = re.search(r'src="([^"]+chart[^"]+)"', html).group(1)
    worker = (ROOT / "frontend" / "service-worker.js").read_text(encoding="utf-8")
    assert f'const CHART_JS = "{url}"' in worker  # le service worker garde la même copie que la page
