"""
API principale. Lance en local avec :
    ALLOW_OPEN_API=1 uvicorn app.main:app --reload

Endpoints prévus pour le MVP :
- GET /portfolio            -> positions lues depuis le Google Sheet
- GET /analysis/{ticker}    -> fondamentaux + score qualité + DCF pour un ticker
- GET /portfolio/analysis   -> l'analyse complète pour toutes les positions du portefeuille
- GET /portfolio/overview   -> valeurs, historique et répartition lus dans le Sheet (rapide, sans Yahoo)
- GET /watchlist            -> actions surveillées (onglet Watchlist du Sheet) ; POST / DELETE /watchlist/{ticker}
- GET /alerts               -> alertes du jour et opportunités sur les positions et la watchlist
- GET /portfolio/returns    -> rendement annualisé (TRI) et gain total, dividendes compris
- GET /portfolio/stats      -> performance par période (TWR), risque, contribution de chaque ligne
- GET /portfolio/index      -> indice de performance (TWR) jour par jour, courbe en mode Performance
- GET /portfolio/line       -> gain en euros d'une ligne sur chaque période de la courbe de sa fiche
- GET /portfolio/cash       -> espèces de chaque compte (versements, retraits, intérêts, opérations)
- GET /news/{ticker}        -> actualités récentes (Google Actualités en français, sinon Yahoo)
- GET /portfolio/dividends  -> dividendes à venir et revenus projetés sur 12 mois
- POST /operations/import/preview, /operations/import -> import des relevés Trade Republic et Boursorama
- GET / POST /price-alerts, DELETE /price-alerts/{id} -> alertes de prix (onglet Alertes prix du Sheet)
- GET / POST /notifications/settings, POST /notifications/test -> sujet ntfy, notifications de l'appli
- POST /notifications/push/subscribe, /notifications/push/unsubscribe -> notifications de l'appli (push.py)
- GET /portfolio/costs      -> plafond du PEA, frais par année, frais courants des ETF
- POST /settings/accounts, /settings/fees, /allocation -> comptes, frais et allocation cible
- GET /portfolio/chart/{t}  -> cours d'une ligne avec ses achats, ventes et PRU
- GET /prices/{ticker}      -> courbe de cours sur 10 ans affichée en tête de la fiche action
- POST /history/snapshot    -> relevé quotidien de l'onglet Historique (job nocturne, admin)
- GET /signup/info, POST /signup/start, /signup/finish -> inscription libre (signup.py)
- GET /budget, POST /budget/goals (objectifs en % des revenus), POST /budget/plan (livret / investissement, matelas), POST /budget/import -> comptes du mois envoyés par scripts/envoyer_budget.py (admin)
- GET /bank, POST /bank/balance, /bank/accounts -> soldes des comptes (relevés du CA + saisie manuelle, balances.py)
- GET /briefs               -> liste des briefs hebdo (dossier Drive "Briefs")
- GET /briefs/{id}          -> contenu HTML d'un brief
- GET /briefs/read          -> briefs cochés « Lu » (onglet « Briefs lus » du Sheet)
- POST /briefs/read         -> coche ou décoche un brief ({id, read})
"""

import copy
import logging
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
import requests

from .data import INVALID_TICKER_ERROR, SOURCE_UNAVAILABLE_ERROR, fetch_company_financials
from .valuation import evaluate_company
from .briefs import BriefNotFoundError, DriveAccessError, get_brief_html, list_briefs
from .alerts import compute_alerts
from .sheets import add_to_watchlist, get_watchlist, remove_from_watchlist
from .sheets import HoldingLine, SheetNotConfiguredError, get_overview, get_portfolio_positions
from . import users as users_config
from .users import User, access_protected, resolve
from .operations import OperationError, add_operation, read_settings

# uvicorn ne configure que ses propres loggers : sans ça, les logs de app.data n'apparaissent pas
logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s - %(message)s")

app = FastAPI(title="Portfolio Insights API")


log = logging.getLogger("app.main")


def internal_error(status: int, message: str, error: Exception) -> HTTPException:
    """Erreur inattendue : le détail (texte de Google ou de Yahoo, qui peut contenir des identifiants de Sheet ou des
    adresses internes) va dans les journaux de Render, la personne voit une phrase simple et une référence courte pour
    retrouver la ligne (audit de décembre 2026). Exemple : « Erreur de lecture du Google Sheet (réf. 3f9a1c) »."""
    import secrets as _secrets

    ref = _secrets.token_hex(3)
    log.error("réf. %s : %s : %s", ref, message, error, exc_info=error)
    return HTTPException(status_code=status, detail=f"{message} (réf. {ref})")

# Taille maximale d'une requête. imports.py limite à 60 fichiers de 2 Mo, mais seulement une fois la requête
# lue : 120 Mo en base64 font 160 Mo de JSON, de quoi faire tomber l'instance gratuite de Render (512 Mo) pour
# tout le monde. 30 Mo laissent passer un vrai import (un relevé Boursorama en PDF : ~100 Ko, un export CSV
# Trade Republic de plusieurs années : ~1 Mo)
MAX_BODY_BYTES = 30_000_000
TOO_LARGE = "Requête trop volumineuse (30 Mo au plus) : importe tes relevés en plusieurs fois."


class BodySizeLimit:
    """Refuse (413) une requête trop grosse avant de la garder en mémoire : d'après Content-Length quand il est
    annoncé, sinon en comptant les morceaux reçus (envoi par blocs, sans taille annoncée)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = MAX_BODY_BYTES  # lu à chaque requête : les tests l'abaissent
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            return await self.reject(scope, receive, send)
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] != "http.request":  # client parti : la route le verra comme d'habitude
                return await self.app(scope, _replay([message], receive), send)
            size += len(message.get("body", b""))
            if size > limit:
                return await self.reject(scope, receive, send)
            chunks.append(message)
            if not message.get("more_body"):
                break
        await self.app(scope, _replay(chunks, receive), send)

    @staticmethod
    async def reject(scope, receive, send):
        from fastapi.responses import JSONResponse

        await JSONResponse({"detail": TOO_LARGE}, status_code=413)(scope, receive, send)


def _replay(messages: list, receive):
    """Rejoue à la route les morceaux déjà lus par BodySizeLimit, puis repasse au vrai flux."""
    pending = list(messages)

    async def replayed():
        return pending.pop(0) if pending else await receive()
    return replayed


# Ajouté avant CORSMiddleware, donc placé à l'intérieur : le refus 413 garde les en-têtes CORS et le front
# peut afficher le message au lieu d'une erreur réseau muette
app.add_middleware(BodySizeLimit)

# Seul le frontend peut appeler l'API depuis un navigateur. Ce n'est pas une protection
# des données (un script n'envoie pas d'Origin) : c'est le rôle du code d'accès ci-dessous
FRONTEND_ORIGINS = ["https://portfolio-front-8t6m.onrender.com"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_ORIGINS,
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",  # tests en local
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["X-Access-Token"],
)

def client_ip(request: Request) -> str:
    # Render ajoute l'adresse réelle en dernier dans X-Forwarded-For (les premières peuvent être inventées)
    return (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")).split(",")[-1].strip()


def _hit(hits: dict[str, list[float]], ip: str, window: float = 3600) -> int:
    """Note une tentative de cette adresse et renvoie le nombre de tentatives dans la fenêtre."""
    now = time.time()
    if len(hits) > 5000:  # sinon chaque adresse vue resterait en mémoire jusqu'au redémarrage
        for old in [k for k, seen in hits.items() if not seen or now - seen[-1] >= window]:
            del hits[old]
    hits[ip] = [t for t in hits[ip] if now - t < window] + [now]
    return len(hits[ip])


# Codes faux par adresse et par heure : au-delà, même le bon code est refusé une heure. Sans limite, un code
# court d'ami (« paul2024 ») se devinerait en essayant des listes de mots ; 30 laisse de la marge à une faute
# de frappe répétée ou à plusieurs appareils derrière la même box avec un ancien code.
_bad_codes: dict[str, list[float]] = defaultdict(list)
BAD_CODE_LIMIT = 30


def _recent(hits: dict[str, list[float]], ip: str, window: float = 3600) -> int:
    now = time.time()
    return sum(1 for t in hits.get(ip, ()) if now - t < window)


# Chaque code d'accès correspond à un utilisateur et à son propre Google Sheet (voir users.py)
def authenticate(request: Request, x_access_token: str | None = Header(default=None)) -> User:
    ip = client_ip(request)
    if _recent(_bad_codes, ip) >= BAD_CODE_LIMIT:
        raise HTTPException(status_code=429, detail="Trop de codes faux : réessaie dans une heure.")
    user = resolve(x_access_token)
    if user is None:
        if x_access_token:  # sans code (premier lancement), rien à compter
            _hit(_bad_codes, ip)
        raise HTTPException(status_code=401, detail="Code d'accès manquant ou invalide")
    return user


def require_access(user: User = Depends(authenticate)) -> User:
    """Un utilisateur et son Sheet. Le code robot n'en a pas : refusé partout sauf sur les routes du job nocturne."""
    if user.robot:
        raise HTTPException(status_code=403, detail="Code des tâches de nuit : réservé à leurs routes")
    return user


def require_admin(user: User = Depends(require_access)) -> User:
    if not user.admin:
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur de l'appli")
    return user


def require_robot(user: User = Depends(authenticate)) -> User:
    """Routes du job nocturne (screener/notify.py, snapshot.py, etf_fees.py, followed.py) : code robot ou administrateur."""
    if not (user.robot or user.admin):
        raise HTTPException(status_code=403, detail="Réservé aux tâches de nuit de l'appli")
    return user


@app.get("/health")
def health():
    # Indique seulement si le code d'accès est configuré, jamais sa valeur
    return {"status": "ok", "access_protected": access_protected()}


@app.get("/me")
def me(user: User = Depends(authenticate)):  # aussi le code robot : check-token.yml vérifie qu'il est reconnu
    return {"name": user.name, "admin": user.admin, "briefs": bool(user.briefs_folder)}


def _load_positions(user: User):
    try:
        return get_portfolio_positions(user.sheet_id)
    except SheetNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=f"Google Sheet non configuré : {e}")
    except Exception as e:
        raise internal_error(500, "Erreur de lecture du Google Sheet", e)


@app.get("/portfolio")
def get_portfolio(user: User = Depends(require_access)):
    return [p.__dict__ for p in _load_positions(user)]


# Fondamentaux Yahoo gardés quelques heures : ils ne changent qu'aux publications trimestrielles,
# et chaque ouverture de l'appli interrogeait Yahoo pour chaque ligne. Les échecs ne sont pas gardés.
FINANCIALS_CACHE_SECONDS = 3 * 3600
ANALYSIS_WORKERS = 4  # requêtes Yahoo en parallèle (davantage déclenche leur limite de débit)
_financials_cache: dict[str, tuple[float, object]] = {}
FINANCIALS_CACHE_MAX = 500  # fondamentaux d'une action : quelques Ko, plafond contre un remplissage de la mémoire


def cached_financials(ticker: str):
    key = ticker.strip().upper()
    cached = _financials_cache.get(key)
    if cached and time.monotonic() - cached[0] < FINANCIALS_CACHE_SECONDS:
        return copy.deepcopy(cached[1])
    cf = fetch_company_financials(ticker)
    if not cf.raw_error:
        _remember(_financials_cache, key, (time.monotonic(), copy.deepcopy(cf)), FINANCIALS_CACHE_MAX)
    return cf


@app.get("/analysis/{ticker}", dependencies=[Depends(require_access)])
def get_analysis(ticker: str):
    # Comme /prices et /portfolio/chart : sans ça, n'importe quelle chaîne partait chez Yahoo
    ticker = _checked_ticker(ticker)
    cf = cached_financials(ticker)
    if cf.raw_error == INVALID_TICKER_ERROR:
        raise HTTPException(status_code=404, detail=f"{INVALID_TICKER_ERROR} : {ticker}")
    if cf.raw_error == SOURCE_UNAVAILABLE_ERROR:
        raise HTTPException(status_code=503, detail=SOURCE_UNAVAILABLE_ERROR)
    if cf.raw_error:
        raise HTTPException(status_code=502, detail=f"Erreur de récupération des données : {cf.raw_error}")
    archive = _archive(ticker)
    result = evaluate_company(cf, archive.get("pe_history"), archive.get("years"))
    return {
        "financials": cf.__dict__,
        "valuation": result.__dict__,
    }


@app.get("/portfolio/analysis")
def get_portfolio_analysis(user: User = Depends(require_access)):
    # Une crypto n'a ni comptes ni cash-flows : pas de valeur intrinsèque ni de score
    positions = [p for p in _load_positions(user) if not re.fullmatch(r"[A-Z0-9]{2,10}-(EUR|USD)", p.ticker.upper())]
    with ThreadPoolExecutor(max_workers=ANALYSIS_WORKERS) as pool:
        financials = list(pool.map(cached_financials, [pos.ticker for pos in positions]))
        archives = list(pool.map(_archive, [pos.ticker for pos in positions]))
    output = []
    for pos, cf, archive in zip(positions, financials, archives):
        result = evaluate_company(cf, archive.get("pe_history"), archive.get("years"))
        output.append(
            {
                "ticker": pos.ticker,
                "quantity": pos.quantity,
                "envelope": pos.envelope,
                "financials": cf.__dict__,
                "valuation": result.__dict__,
            }
        )
    return output


def _totals(lines: list[HoldingLine]) -> dict:
    value = sum(h.value or 0 for h in lines)
    invested = sum(h.invested or 0 for h in lines)
    gain = value - invested
    return {
        "value": round(value, 2),
        "invested": round(invested, 2),
        "gain": round(gain, 2),
        "gain_pct": gain / invested if invested else None,
    }


def _screener_profiles() -> dict[str, dict]:
    """Secteur et pays de chaque action du screener, par ticker Yahoo."""
    return {st["ticker"]: {"sector": st.get("sector") or "", "country": st.get("country") or ""}
            for st in (_screener_data("screener.json") or {}).get("stocks", [])}


def fill_sectors(holdings: list[HoldingLine], profiles: dict[str, dict]) -> None:
    """Secteur et zone laissés vides dans l'onglet Titres (titres importés avant qu'on les remplisse) :
    repris du screener, sans écrire dans le Sheet (une saisie à la main y reste prioritaire).
    Un ETF absent du screener est rangé à part plutôt que « Non classé »."""
    for h in holdings:
        profile = profiles.get((h.yahoo_ticker or h.ticker or "").upper(), {})
        h.sector = h.sector or profile.get("sector") or ("ETF (plusieurs secteurs)" if h.kind == "ETF" else h.sector)
        h.zone = h.zone or profile.get("country") or h.zone


@app.get("/portfolio/overview")
def get_portfolio_overview(user: User = Depends(require_access)):
    try:
        overview = get_overview(user.sheet_id)
    except SheetNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=f"Google Sheet non configuré : {e}")
    except Exception as e:
        raise internal_error(500, "Erreur de lecture du Google Sheet", e)
    fill_sectors(overview.holdings, _screener_profiles())

    by_envelope = defaultdict(list)
    for h in overview.holdings:
        by_envelope[h.envelope or "Autre"].append(h)
    total = _totals(overview.holdings)

    def breakdown(key) -> list[dict]:
        groups = defaultdict(float)
        for h in overview.holdings:
            groups[key(h) or "Non classé"] += h.value or 0
        return [{"label": label, "value": round(v, 2), "weight": v / total["value"] if total["value"] else None}
                for label, v in sorted(groups.items(), key=lambda kv: -kv[1])]

    # "États-Unis (indice S&P 500)" et "États-Unis" dans le même groupe
    zone_group = lambda h: str(h.zone).split("(")[0].strip() if h.zone else None
    sectors = [{"sector": b["label"], **b} for b in breakdown(lambda h: h.sector)]
    return {
        "total": total,
        "envelopes": {name: _totals(lines) for name, lines in by_envelope.items()},
        "holdings": [asdict(h) for h in overview.holdings],
        "sectors": sectors,
        "breakdowns": {
            "sector": breakdown(lambda h: h.sector),
            "zone": breakdown(zone_group),
            "currency": breakdown(lambda h: h.currency),
            "pocket": breakdown(lambda h: h.pocket),
        },
        "targets": overview.targets,
        "history": [asdict(p) for p in overview.history],
        "savings": overview.savings,
    }


def _briefs_errors(call):
    try:
        return call()
    except SheetNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=f"Compte de service non configuré : {e}")
    except DriveAccessError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except BriefNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise internal_error(502, "Erreur de lecture du dossier Briefs", e)


# Les briefs parlent de ton portefeuille : même code d'accès que les positions
@app.get("/briefs")
def get_briefs(user: User = Depends(require_access)):
    if not user.briefs_folder:
        return []
    return _briefs_errors(lambda: list_briefs(user.briefs_folder))


# Case « Lu » de chaque brief, rangée dans le Sheet (brief_reads.py) : la même sur tous les appareils
@app.get("/briefs/read")
def get_brief_reads(user: User = Depends(require_access)):
    from .brief_reads import list_reads

    return _sheet_call(lambda: list_reads(user.sheet_id))


@app.post("/briefs/read")
def post_brief_read(payload: dict = Body(...), user: User = Depends(require_access)):
    from .brief_reads import set_read

    if not user.briefs_folder:
        raise HTTPException(status_code=404, detail="Pas de dossier de briefs pour cet utilisateur")
    brief_id = str(payload.get("id") or "")
    brief = next((b for b in _briefs_errors(lambda: list_briefs(user.briefs_folder)) if b["id"] == brief_id), None)
    if brief is None:
        raise HTTPException(status_code=404, detail="Brief introuvable")
    return _sheet_call(lambda: set_read(user.sheet_id, brief, bool(payload.get("read"))))


@app.get("/briefs/{brief_id}", response_class=HTMLResponse)
def get_brief(brief_id: str, user: User = Depends(require_access)):
    if not user.briefs_folder:
        raise HTTPException(status_code=404, detail="Pas de dossier de briefs pour cet utilisateur")
    return HTMLResponse(_briefs_errors(lambda: get_brief_html(user.briefs_folder, brief_id)))


# --- Watchlist et alertes ---
TICKER_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.\-=^]{0,19}$")


def _sheet_call(call):
    try:
        return call()
    except HTTPException:
        raise
    except SheetNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=f"Google Sheet non configuré : {e}")
    except PermissionError:
        raise HTTPException(status_code=403, detail="Le compte de service doit être Éditeur du Google Sheet")
    except Exception as e:
        if "PERMISSION_DENIED" in str(e) or "403" in str(e):
            raise HTTPException(status_code=403, detail="Le compte de service doit être Éditeur du Google Sheet pour modifier la watchlist")
        raise internal_error(500, "Erreur Google Sheet", e)


def _checked_ticker(ticker: str) -> str:
    ticker = ticker.strip().upper()
    if not TICKER_PATTERN.match(ticker):
        raise HTTPException(status_code=400, detail="Ticker invalide")
    return ticker


@app.get("/watchlist")
def read_watchlist(user: User = Depends(require_access)):
    return _sheet_call(lambda: get_watchlist(user.sheet_id))


@app.post("/watchlist/{ticker}")
def watch(ticker: str, user: User = Depends(require_access)):
    ticker = _checked_ticker(ticker)
    return _sheet_call(lambda: add_to_watchlist(user.sheet_id, ticker))


@app.delete("/watchlist/{ticker}")
def unwatch(ticker: str, user: User = Depends(require_access)):
    ticker = _checked_ticker(ticker)
    return _sheet_call(lambda: remove_from_watchlist(user.sheet_id, ticker))


# Résultats du screener nocturne, publiés sur la branche screener-data du repo
SCREENER_DATA_URL = "https://raw.githubusercontent.com/OZAXE/portfolio-app/screener-data/{}"
DATA_CACHE_SECONDS = 1800
_data_cache: dict[str, tuple[float, dict]] = {}


def _screener_data(name: str) -> dict | None:
    cached = _data_cache.get(name)
    if cached and time.monotonic() - cached[0] < DATA_CACHE_SECONDS:
        return cached[1]
    try:
        response = requests.get(SCREENER_DATA_URL.format(name), timeout=30)
        response.raise_for_status()
        data = response.json()
    except Exception:
        return cached[1] if cached else None
    _data_cache[name] = (time.monotonic(), data)
    return data


def _archive(ticker: str) -> dict:
    """Comptes annuels et PER historique archivés chaque semaine par screener/financials.py (actions du screener
    seulement) : PER historique, ROIC, croissance et couverture des intérêts des analyses en direct."""
    return _screener_data(f"financials/{ticker.strip().upper()}.json") or {}


@app.get("/alerts")
def get_alerts(user: User = Depends(require_access)):
    positions = {p.ticker.upper() for p in _load_positions(user)}
    watchlist = set(_sheet_call(lambda: get_watchlist(user.sheet_id)))
    screener = _screener_data("screener.json")
    if screener is None:
        raise HTTPException(status_code=503, detail="Résultats du screener indisponibles")
    result = compute_alerts(positions, watchlist, screener, _screener_data("superinvestors.json"))
    return {**result, "screener_date": screener.get("generated_at")}


# --- Administration : construction du Sheet modèle (format v2) et migration de l'ancien ---
SHEET_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{20,80}$")


def _describe_ticker(ticker: str) -> tuple[str | None, str]:
    """Nom lisible et type (Action / ETF) d'un titre, via l'API chart de Yahoo (répond même sur Render)."""
    import yfinance as yf
    try:
        t = yf.Ticker(ticker)
        t.history(period="5d")
        meta = t.history_metadata or {}
        return meta.get("longName") or meta.get("shortName"), "ETF" if meta.get("instrumentType") == "ETF" else "Action"
    except Exception:
        return None, "Action"


@app.post("/admin/sheet/setup", dependencies=[Depends(require_admin)])
def setup_sheet(target: str, migrate_from: str | None = None):
    """Construit les onglets du modèle dans le Sheet `target` (vide, partagé en Éditeur avec le compte
    de service), puis y recopie les données de l'ancien Sheet `migrate_from` s'il est donné."""
    from .workbook import build_template, migrate_from_v1, open_for_write

    for sheet_id in filter(None, (target, migrate_from)):
        if not SHEET_ID_PATTERN.match(sheet_id):
            raise HTTPException(status_code=400, detail=f"Identifiant de Sheet invalide : {sheet_id}")
    try:
        new = open_for_write(target)
        build_template(new)
        result = {"template": "ok", "url": f"https://docs.google.com/spreadsheets/d/{target}"}
        if migrate_from:
            result["migration"] = migrate_from_v1(open_for_write(migrate_from), new, _describe_ticker)
        return result
    except SheetNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"{type(e).__name__} : {e}")


# --- Saisie d'opérations (Sheet modèle v2) ---
def _operation_call(call):
    """Erreur de saisie -> 400 avec le message ; problème d'accès au Sheet -> comme la watchlist."""
    def guarded():
        try:
            return call()
        except OperationError as e:
            raise HTTPException(status_code=400, detail=str(e))
    return _sheet_call(guarded)


@app.get("/settings")
def get_settings(user: User = Depends(require_access)):
    """Comptes, barèmes de frais et titres du Sheet, pour pré-remplir le formulaire d'opération."""
    return _operation_call(lambda: read_settings(user.sheet_id))


# Comptes, grilles de frais et allocation cible modifiables depuis l'appli (voir setup_edit.py)
@app.post("/settings/accounts")
def post_accounts(payload: dict = Body(...), user: User = Depends(require_access)):
    from .setup_edit import save_accounts

    return _operation_call(lambda: save_accounts(user.sheet_id, list(payload.get("accounts") or [])))


@app.post("/settings/fees")
def post_fees(payload: dict = Body(...), user: User = Depends(require_access)):
    from .setup_edit import save_fees

    return _operation_call(lambda: save_fees(user.sheet_id, list(payload.get("fees") or [])))


@app.post("/allocation")
def post_allocation(payload: dict = Body(...), user: User = Depends(require_access)):
    from .setup_edit import save_allocation

    return _operation_call(lambda: save_allocation(user.sheet_id, list(payload.get("targets") or []), dict(payload.get("pockets") or {})))


@app.post("/savings")
def post_savings(payload: dict = Body(...), user: User = Depends(require_access)):
    from .setup_edit import save_savings

    return _operation_call(lambda: save_savings(user.sheet_id, list(payload.get("lines") or [])))


@app.post("/operations")
def post_operation(payload: dict = Body(...), user: User = Depends(require_access)):
    ticker = str(payload.get("ticker") or "").strip().upper()
    stock = next((s for s in (_screener_data("screener.json") or {}).get("stocks", []) if s["ticker"] == ticker), {})
    result = _operation_call(lambda: add_operation(user.sheet_id, payload, stock.get("sector", ""), stock.get("country", "")))
    _forget_operations(user.sheet_id)
    return result


def _forget_operations(sheet_id: str):
    """Caches calculés à partir des opérations, à refaire après une saisie ou un import."""
    for key in [k for k in _performance_cache if k[0] == sheet_id]:
        _performance_cache.pop(key)  # la courbe comparée doit intégrer la nouvelle opération
    _dividends_cache.pop(sheet_id, None)


@app.get("/fx/{currency}", dependencies=[Depends(require_access)])
def get_fx(currency: str):
    """Taux de conversion vers l'euro (1 USD = x EUR), pour une opération en devise étrangère."""
    import yfinance as yf

    currency = currency.strip()
    if currency == "EUR":
        return {"currency": "EUR", "rate": 1.0}
    divisor = 100 if currency == "GBp" else 1
    base = "GBP" if currency == "GBp" else currency.upper()
    if not re.fullmatch(r"[A-Z]{3}", base):
        raise HTTPException(status_code=400, detail="Devise invalide")
    history = yf.Ticker(f"{base}EUR=X").history(period="5d")
    if history.empty:
        raise HTTPException(status_code=404, detail=f"Taux {base}/EUR indisponible")
    return {"currency": currency, "rate": float(history["Close"].iloc[-1]) / divisor}


# --- Performance comparée à un indice (reconstituée à partir des opérations datées) ---
PERFORMANCE_CACHE_SECONDS = 6 * 3600
_performance_cache: dict[tuple[str, str], tuple[float, dict]] = {}


@app.get("/portfolio/performance")
def get_performance(benchmark: str = "world", user: User = Depends(require_access)):
    from .performance import BENCHMARKS, portfolio_performance

    if benchmark not in BENCHMARKS:
        raise HTTPException(status_code=400, detail=f"Indice inconnu (choix : {', '.join(BENCHMARKS)})")
    key = (user.sheet_id, benchmark)
    cached = _performance_cache.get(key)
    if cached and time.monotonic() - cached[0] < PERFORMANCE_CACHE_SECONDS:
        return cached[1]
    result = _sheet_call(lambda: portfolio_performance(user.sheet_id, benchmark))
    _performance_cache[key] = (time.monotonic(), result)
    return result


# --- Performance par période, risque et contribution de chaque ligne ---
_stats_cache: dict[tuple, tuple[float, dict | None]] = {}


@app.get("/portfolio/stats")
def get_stats(benchmark: str = "world", stored: bool = False, user: User = Depends(require_access)):
    from datetime import date

    from . import sheets
    from .performance import BENCHMARKS
    from .stats import stats_summary
    from .stats_store import load_stats, save_stats

    if benchmark not in BENCHMARKS:
        raise HTTPException(status_code=400, detail=f"Indice inconnu (choix : {', '.join(BENCHMARKS)})")
    if stored:
        # Dernier calcul gardé dans le Sheet (stats_store.py), sans Yahoo : affiché pendant le calcul frais.
        # Inutile quand le calcul est déjà en mémoire : le front le redemande aussitôt sans stored.
        return load_stats(user.sheet_id, benchmark) or {"stored_at": None, "result": None}
    # Recalculé après chaque opération saisie (génération du cache des Sheets) et chaque jour
    key = (user.sheet_id, benchmark, sheets.cache_generation(user.sheet_id), date.today())
    cached = _stats_cache.get(key)
    if cached and time.monotonic() - cached[0] < PERFORMANCE_CACHE_SECONDS:
        return cached[1]
    result = _sheet_call(lambda: stats_summary(user.sheet_id, benchmark))
    if len(_stats_cache) > 200:  # anciennes clés (générations, jours passés)
        _stats_cache.clear()
    _stats_cache[key] = (time.monotonic(), result)
    # Gardé dans le Sheet à côté, sans retarder la réponse (une écriture Google prend 1 à 2 s)
    threading.Thread(target=save_stats, args=(user.sheet_id, benchmark, result), daemon=True).start()
    return result


_index_cache: dict[tuple, tuple[float, dict | None]] = {}


@app.get("/portfolio/index")
def get_index(user: User = Depends(require_access)):
    """Indice de performance jour par jour (TWR) de chaque enveloppe, pour la courbe en mode Performance."""
    from datetime import date

    from . import sheets
    from .stats import index_summary

    key = (user.sheet_id, sheets.cache_generation(user.sheet_id), date.today())
    cached = _index_cache.get(key)
    # Gardé 10 min comme la variation du jour : le dernier point suit les cours de l'onglet Positions
    if cached and time.monotonic() - cached[0] < DAILY_CACHE_SECONDS:
        return cached[1]
    result = _sheet_call(lambda: index_summary(user.sheet_id))
    if len(_index_cache) > 200:
        _index_cache.clear()
    _index_cache[key] = (time.monotonic(), result)
    return result


_why_cache: dict[tuple, tuple[float, dict]] = {}


@app.get("/portfolio/why")
def get_why(since: str, user: User = Depends(require_access)):
    """Ce qui explique la variation du portefeuille depuis `since` (AAAA-MM-JJ, relevé de départ de la période)."""
    from datetime import date

    from . import sheets
    from .stats import why_summary

    try:
        start = date.fromisoformat(since)
    except ValueError:
        raise HTTPException(status_code=400, detail="Date invalide")
    if not date(2000, 1, 1) <= start <= date.today():
        raise HTTPException(status_code=400, detail="Date invalide")
    key = (user.sheet_id, start, sheets.cache_generation(user.sheet_id), date.today())
    cached = _why_cache.get(key)
    if cached and time.monotonic() - cached[0] < DAILY_CACHE_SECONDS:
        return cached[1]
    result = _sheet_call(lambda: why_summary(user.sheet_id, start))
    if len(_why_cache) > 200:
        _why_cache.clear()
    if not result["missing"]:  # cours introuvables : redemandés au prochain toucher
        _why_cache[key] = (time.monotonic(), result)
    return result


_line_cache: dict[tuple, tuple[float, dict]] = {}


@app.get("/portfolio/line")
def get_line(ticker: str, envelope: str, user: User = Depends(require_access)):
    """Gain en euros d'une ligne (titre, enveloppe) sur chaque période de la courbe de cours de sa fiche."""
    from datetime import date

    from . import sheets
    from .stats import line_summary

    ticker = _checked_ticker(ticker)
    if envelope.upper() not in ("PEA", "CTO"):
        raise HTTPException(status_code=400, detail="Enveloppe inconnue (PEA ou CTO)")
    # Gardé 10 min comme la variation du jour : la valeur actuelle suit les cours de l'onglet Positions
    key = (user.sheet_id, ticker, envelope.upper(), sheets.cache_generation(user.sheet_id), date.today())
    cached = _line_cache.get(key)
    if cached and time.monotonic() - cached[0] < DAILY_CACHE_SECONDS:
        return cached[1]
    result = _sheet_call(lambda: line_summary(user.sheet_id, ticker, envelope))
    if len(_line_cache) > 500:
        _line_cache.clear()
    _line_cache[key] = (time.monotonic(), result)
    return result


# --- Espèces de chaque compte (versements, retraits, intérêts saisis dans l'onglet Opérations) ---
@app.get("/portfolio/cash")
def get_cash(user: User = Depends(require_access)):
    from .cash import cash_summary
    from .realized import read_ledger

    def compute():
        ledger = read_ledger(user.sheet_id)
        return cash_summary(ledger.operations, ledger.cash, ledger.envelopes)

    return _sheet_call(compute)


# --- Plus-values réalisées et dividendes perçus (onglet Opérations) ---
@app.get("/portfolio/realized")
def get_realized(user: User = Depends(require_access)):
    from .realized import realized_summary

    return _sheet_call(lambda: realized_summary(user.sheet_id))


# --- Rendement annualisé (TRI) : tient compte de la date de chaque apport ---
@app.get("/portfolio/returns")
def get_returns(user: User = Depends(require_access)):
    from .returns import returns_summary

    return _sheet_call(lambda: returns_summary(user.sheet_id))


# --- Variation du jour et effet de change (daily.py) : cours Yahoo gardés 10 min, recalculés après une écriture ---
DAILY_CACHE_SECONDS = 600
_daily_cache: dict[tuple, tuple[float, dict]] = {}


@app.get("/portfolio/daily")
def get_daily(user: User = Depends(require_access)):
    from .daily import portfolio_daily
    from .sheets import cache_generation

    key = (user.sheet_id, cache_generation(user.sheet_id))
    cached = _daily_cache.get(key)
    if cached and time.monotonic() - cached[0] < DAILY_CACHE_SECONDS:
        return cached[1]
    result = _sheet_call(lambda: portfolio_daily(user.sheet_id))
    if len(_daily_cache) > 200:
        _daily_cache.clear()
    _daily_cache[key] = (time.monotonic(), result)
    return result


# --- Dividendes à venir (historique Yahoo de chaque titre : une requête par titre, gardé 12 h) ---
DIVIDENDS_CACHE_SECONDS = 12 * 3600
_dividends_cache: dict[str, tuple[float, dict | None]] = {}


@app.get("/portfolio/dividends")
def get_dividend_calendar(user: User = Depends(require_access)):
    from .dividend_calendar import dividend_calendar

    cached = _dividends_cache.get(user.sheet_id)
    if cached and time.monotonic() - cached[0] < DIVIDENDS_CACHE_SECONDS:
        return cached[1]
    result = _sheet_call(lambda: dividend_calendar(user.sheet_id))
    _dividends_cache[user.sheet_id] = (time.monotonic(), result)
    return result


# --- Import des relevés de courtier : aperçu (rien n'est écrit), puis écriture des lignes validées ---
ISIN_TICKERS_URL = "https://raw.githubusercontent.com/OZAXE/portfolio-app/main/screener/isin_tickers.json"
_isin_cache: dict[str, str] = {}


def yahoo_symbol(bloomberg: str, suffix: str) -> str:
    """Code Bloomberg du fichier ISIN -> ticker Yahoo, comme screener/build_universe.py :
    « RR/ » (Rolls-Royce) -> RR.L, « BT/A » -> BT-A.L."""
    return bloomberg.rstrip("/").replace("/", "-").replace(" ", "-") + suffix


def _known_isins() -> dict[str, str]:
    """ISIN -> ticker Yahoo des actions européennes du screener (évite une recherche Yahoo par titre)."""
    if not _isin_cache:
        try:
            data = requests.get(ISIN_TICKERS_URL, timeout=30).json()
            _isin_cache.update({isin: yahoo_symbol(v[0], v[1]) for isin, v in data.items()})
        except Exception:
            pass
    return _isin_cache


@app.post("/operations/import/preview")
def preview_operations_import(payload: dict = Body(...), user: User = Depends(require_access)):
    from .imports import preview_import

    return _operation_call(lambda: preview_import(user.sheet_id, payload.get("account"), payload.get("files") or [], _known_isins()))


# Doublons déjà présents dans l'onglet Opérations (voir duplicates.py)
@app.get("/operations/duplicates")
def get_duplicates(user: User = Depends(require_access)):
    from .duplicates import list_duplicates

    return _operation_call(lambda: list_duplicates(user.sheet_id))


@app.post("/operations/delete")
def post_delete_operations(payload: dict = Body(...), user: User = Depends(require_access)):
    from .duplicates import delete_operations

    result = _operation_call(lambda: delete_operations(user.sheet_id, list(payload.get("rows") or [])))
    _forget_operations(user.sheet_id)
    return result


# Écran Transactions : liste, modification et suppression d'une ligne de l'onglet Opérations (transactions.py)
@app.get("/transactions")
def get_transactions(user: User = Depends(require_access)):
    from .transactions import list_transactions

    return _operation_call(lambda: list_transactions(user.sheet_id))


@app.post("/transactions/update")
def post_update_transaction(payload: dict = Body(...), user: User = Depends(require_access)):
    from .transactions import update_transaction

    operation = payload.get("operation") or {}
    ticker = str(operation.get("ticker") or "").strip().upper()
    stock = next((s for s in (_screener_data("screener.json") or {}).get("stocks", []) if s["ticker"] == ticker), {})
    result = _operation_call(lambda: update_transaction(user.sheet_id, int(payload.get("row") or 0), str(payload.get("key") or ""),
                                                        operation, stock.get("sector", ""), stock.get("country", "")))
    _forget_operations(user.sheet_id)
    return result


@app.post("/transactions/delete")
def post_delete_transaction(payload: dict = Body(...), user: User = Depends(require_access)):
    from .transactions import delete_transaction

    result = _operation_call(lambda: delete_transaction(user.sheet_id, int(payload.get("row") or 0), str(payload.get("key") or "")))
    _forget_operations(user.sheet_id)
    return result


# Repartir de zéro (avec sauvegarde dans le Sheet) et annulation, voir reset.py
@app.post("/operations/reset")
def post_reset_operations(payload: dict = Body(...), user: User = Depends(require_access)):
    from .reset import reset_operations

    result = _operation_call(lambda: reset_operations(user.sheet_id, payload.get("account") or None,
                                                      bool(payload.get("imported_only")), bool(payload.get("dry_run"))))
    if not payload.get("dry_run"):
        _forget_operations(user.sheet_id)
    return result


@app.post("/operations/restore")
def post_restore_operations(payload: dict = Body(...), user: User = Depends(require_access)):
    from .reset import restore_backup

    result = _operation_call(lambda: restore_backup(user.sheet_id, payload.get("backup"), payload.get("history_backup")))
    _forget_operations(user.sheet_id)
    return result


@app.post("/operations/import")
def write_operations_import(payload: dict = Body(...), user: User = Depends(require_access)):
    from .imports import write_import

    result = _operation_call(lambda: write_import(user.sheet_id, payload.get("account"), payload.get("operations") or [],
                                                  profiles=_screener_profiles()))
    _forget_operations(user.sheet_id)
    return result


# --- Journal de trading : thèse, objectif, stop et bilan de chaque titre (onglet Journal, journal.py) ---
@app.get("/journal")
def get_journal(user: User = Depends(require_access)):
    from .journal import list_journal

    return _sheet_call(lambda: list_journal(user.sheet_id))


@app.post("/journal")
def post_journal(payload: dict = Body(...), user: User = Depends(require_access)):
    from .journal import save_entry

    _checked_ticker(str(payload.get("ticker") or ""))
    return _operation_call(lambda: save_entry(user.sheet_id, payload))


@app.delete("/journal/{ticker}")
def delete_journal(ticker: str, user: User = Depends(require_access)):
    from .journal import delete_entry

    return _operation_call(lambda: delete_entry(user.sheet_id, _checked_ticker(ticker)))


# --- Budget : relevés du compte courant (onglet Budget de chaque Sheet, budget.py). Réservé à Enzo jusqu'en décembre 2026,
# ouvert depuis à tous : chaque route ne lit et n'écrit que le Sheet du code d'accès, le dossier Drive est vérifié
# (budget_import.check_owner). Seul l'ancien envoi d'outputs.xlsx depuis le PC d'Enzo reste administrateur. ---
@app.get("/budget")
def get_budget(user: User = Depends(require_access)):
    from .budget import read_budget
    from .budget_goals import read_goals
    from .budget_import import FOLDER_KEY, service_account_email
    from .savings_plan import read_plan
    from .notifications import get_setting
    from .realized import read_cash

    def build():
        try:
            cash = read_cash(user.sheet_id)
        except Exception:  # pas d'onglet Opérations lisible : le budget s'affiche sans la comparaison des versements
            cash = []
        result = read_budget(user.sheet_id, cash)
        result["drive"] = {"folder": get_setting(user.sheet_id, FOLDER_KEY), "email": service_account_email()}
        result["goals"] = read_goals(user.sheet_id)
        result["plan"] = read_plan(user.sheet_id, owner=user.admin)
        return result
    return _sheet_call(build)


@app.post("/budget/goals")
def set_budget_goals(payload: dict = Body(...), user: User = Depends(require_access)):
    """Objectifs du budget en % des revenus (paliers datés, plafonds par catégorie, classement besoins / envies)."""
    from .budget_goals import save_goals

    return _operation_call(lambda: {"goals": save_goals(user.sheet_id, payload)})


@app.post("/budget/folder")
def set_budget_folder(payload: dict = Body(...), user: User = Depends(require_access)):
    """Dossier Drive où Enzo dépose les exports du Crédit Agricole (lien ou identifiant, vide pour l'oublier)."""
    from .budget_import import set_folder

    return _operation_call(lambda: {"folder": set_folder(user.sheet_id, str(payload.get("folder") or ""))})


@app.get("/bank")
def get_bank(user: User = Depends(require_access)):
    """Soldes des comptes bancaires (livrets, compte courant) relevés dans le dernier export du CA (bank_balances.py).
    Vide tant qu'aucun relevé n'a été lu : le patrimoine reste alors placements + espèces + épargne saisie."""
    from . import balances

    return _operation_call(lambda: balances.view(user.sheet_id))


@app.post("/bank/balance")
def post_bank_balance(payload: dict = Body(...), user: User = Depends(require_access)):
    """Nouveau solde tapé à la main dans Plus > Soldes (balances.py) : {name, amount, date?}."""
    from . import balances

    return _operation_call(lambda: balances.add_manual(user.sheet_id, payload))


@app.post("/bank/accounts")
def post_bank_accounts(payload: dict = Body(...), user: User = Depends(require_access)):
    """Liste des comptes suivis et rôle de chacun (matelas, épargne, courant, info, masque)."""
    from . import balances

    def run():
        balances.save_accounts(user.sheet_id, payload.get("accounts"))
        return balances.view(user.sheet_id)
    return _operation_call(run)


@app.post("/budget/plan")
def set_budget_plan(payload: dict = Body(...), user: User = Depends(require_access)):
    """Plan d'épargne : répartition livret / investissement, matelas, test de résistance, tickets resto (savings_plan.py)."""
    from .savings_plan import save_plan

    return _operation_call(lambda: {"plan": save_plan(user.sheet_id, payload, owner=user.admin)})


@app.post("/budget/sync")
def sync_budget(user: User = Depends(require_access)):
    """Lit les nouveaux relevés du dossier Drive (bouton de Plus > Budget, et notify.py matin et soir)."""
    from .briefs import DriveAccessError
    from .budget_import import sync

    def run():
        try:
            return sync(user.sheet_id)
        except DriveAccessError as e:
            raise OperationError(str(e))
    return _operation_call(run)


@app.post("/budget/sync-all", dependencies=[Depends(require_robot)])
def sync_all_budgets():
    """Passage du matin et du soir (notify.py) : relevés de chaque utilisateur qui a configuré un dossier Drive. Réponse
    sans nom ni montant (journaux GitHub publics) : un compte par utilisateur, numéroté."""
    from .budget_import import FOLDER_KEY, sync
    from .notifications import get_setting

    result = []
    for u in users_config.all_users():
        try:
            if not get_setting(u.sheet_id, FOLDER_KEY):
                continue
            r = sync(u.sheet_id)
            result.append({"files": len(r["files"]), "added": r["added"], "to_categorize": r["to_categorize"],
                           "errors": len(r["errors"])})
        except Exception:
            result.append({"failed": True})
    return {"users": result}


@app.post("/budget/categorize")
def categorize_budget(payload: dict = Body(...), user: User = Depends(require_access)):
    from .budget_import import categorize_operation

    return _operation_call(lambda: categorize_operation(user.sheet_id, payload))


@app.post("/budget/import")
def import_budget(payload: dict = Body(...), user: User = Depends(require_admin)):
    from .budget import replace_budget
    from .budget_import import FOLDER_KEY
    from .notifications import get_setting

    def run():
        # Depuis le passage à Drive (novembre 2026), l'onglet Budget est la référence : un envoi d'outputs.xlsx (ancienne
        # tâche Windows de 21 h restée active) effacerait les opérations importées depuis Drive
        if get_setting(user.sheet_id, FOLDER_KEY) and not payload.get("force"):
            raise OperationError("Les relevés sont maintenant lus depuis Drive : l'envoi d'outputs.xlsx remplacerait l'onglet Budget. "
                                 "Désactive la tâche Windows « Envoi budget appli » (ou renvoie avec --force si c'est voulu).")
        return replace_budget(user.sheet_id, payload)
    return _operation_call(run)


# --- Alertes de prix et notifications (onglets Alertes prix et Réglages du Sheet de chaque utilisateur) ---
APP_ORIGIN = "https://portfolio-front-8t6m.onrender.com"
APP_URL = f"{APP_ORIGIN}/#portfolio"


@app.get("/price-alerts")
def get_price_alerts(user: User = Depends(require_access)):
    from .notifications import list_price_alerts

    return _sheet_call(lambda: list_price_alerts(user.sheet_id))


@app.post("/price-alerts")
def create_price_alert(payload: dict = Body(...), user: User = Depends(require_access)):
    from .notifications import add_price_alert

    ticker = _checked_ticker(str(payload.get("ticker") or ""))
    return _operation_call(lambda: add_price_alert(user.sheet_id, ticker, payload.get("direction"), payload.get("price"), payload.get("note", "")))


@app.delete("/price-alerts/{alert_id}")
def remove_price_alert(alert_id: str, user: User = Depends(require_access)):
    from .notifications import delete_price_alert

    return _operation_call(lambda: delete_price_alert(user.sheet_id, alert_id))


@app.post("/price-alerts/{alert_id}/rearm")
def rearm_price_alert(alert_id: str, user: User = Depends(require_access)):
    from .notifications import set_alert_triggered

    return _operation_call(lambda: set_alert_triggered(user.sheet_id, [alert_id], None))


@app.get("/notifications/settings")
def get_notification_settings(user: User = Depends(require_access)):
    from .notifications import get_topic
    from .push import list_subscriptions, vapid_public_key

    # push_key : clé publique VAPID dont le téléphone a besoin pour s'abonner (None : pas configuré sur Render)
    return {"topic": _sheet_call(lambda: get_topic(user.sheet_id)), "admin": user.admin, "push_key": vapid_public_key(),
            "push_endpoints": [s["endpoint"] for s in _sheet_call(lambda: list_subscriptions(user.sheet_id))]}


@app.post("/notifications/settings")
def save_notification_settings(payload: dict = Body(...), user: User = Depends(require_access)):
    from .notifications import set_topic

    return {"topic": _operation_call(lambda: set_topic(user.sheet_id, payload.get("topic")))}


@app.post("/notifications/push/subscribe")
def push_subscribe(payload: dict = Body(...), user: User = Depends(require_access)):
    from .push import add_subscription

    return {"devices": _operation_call(lambda: add_subscription(user.sheet_id, payload.get("subscription")))}


@app.post("/notifications/push/unsubscribe")
def push_unsubscribe(payload: dict = Body(...), user: User = Depends(require_access)):
    from .push import remove_subscriptions

    return {"removed": _operation_call(lambda: remove_subscriptions(user.sheet_id, {str(payload.get("endpoint") or "")}))}


def _push_or_error(call) -> dict:
    """Envoi d'une notification de l'appli : clés absentes -> 503 (configuration), service injoignable -> 502."""
    from .operations import OperationError

    def guarded():
        try:
            return call()
        except OperationError as e:
            raise HTTPException(status_code=503, detail=str(e))
    return _sheet_call(guarded)


@app.post("/notifications/test")
def test_notification(user: User = Depends(require_access)):
    from .notifications import get_topic, send_ntfy
    from .push import list_subscriptions, send_push

    title = "Portfolio Insights"
    text = f"Notifications activées pour {user.name}. Tu recevras ici ton récap de la semaine et tes alertes."
    channels, push_failed = [], False
    if _sheet_call(lambda: list_subscriptions(user.sheet_id)):
        result = _push_or_error(lambda: send_push(user.sheet_id, title, text, APP_URL, "test"))
        channels += ["appli"] if result["sent"] else []
        push_failed = not result["sent"]
    topic = _sheet_call(lambda: get_topic(user.sheet_id))
    if topic:
        send_ntfy(topic, title, text, "white_check_mark", APP_URL)
        channels.append("ntfy")
    if push_failed and not channels:
        raise HTTPException(status_code=502, detail="Notification refusée par le service du téléphone : désactive puis réactive les notifications")
    if not channels:
        raise HTTPException(status_code=400, detail="Active d'abord les notifications sur ce téléphone (ou enregistre un sujet ntfy)")
    return {"sent": True, "channels": channels}


def _target_user(name) -> User:
    target = next((u for u in users_config.all_users() if u.name == name), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Utilisateur inconnu")
    return target


# Réservé au job nocturne : notification de l'appli à un utilisateur (screener/notify.py, snapshot.py).
# Envoyée d'ici et pas du job : la clé privée VAPID ne vit que sur Render
@app.post("/notifications/send", dependencies=[Depends(require_robot)])
def send_notification(payload: dict = Body(...)):
    from .push import send_push

    target = _target_user(payload.get("user"))
    title, message = str(payload.get("title") or "")[:200], str(payload.get("message") or "")[:1500]
    if not title:
        raise HTTPException(status_code=400, detail="Titre manquant")
    url = payload.get("url") if str(payload.get("url") or "").startswith(APP_ORIGIN) else APP_URL
    return _push_or_error(lambda: send_push(target.sheet_id, title, message, url, payload.get("tag")))


@app.post("/notifications/brief-sent", dependencies=[Depends(require_robot)])
def brief_announced(payload: dict = Body(...)):
    from .notifications import set_setting

    target = _target_user(payload.get("user"))
    _operation_call(lambda: set_setting(target.sheet_id, "brief_notified", str(payload.get("id") or "")))
    return {"ok": True}


def _push_devices(sheet_id: str) -> int:
    """Nombre de téléphones abonnés ; 0 si l'onglet Réglages est illisible (le relevé ne doit pas échouer pour ça)."""
    from .push import list_subscriptions

    try:
        return len(list_subscriptions(sheet_id))
    except Exception:
        return 0


def _new_brief(u: User) -> dict | None:
    """Brief de la semaine à annoncer à cet utilisateur (None : pas de dossier, déjà annoncé ou lu, Drive en panne)."""
    from datetime import date

    from .brief_reads import list_reads
    from .notifications import brief_to_announce, get_setting

    if not u.briefs_folder:
        return None
    try:
        return brief_to_announce(list_briefs(u.briefs_folder), get_setting(u.sheet_id, "brief_notified"),
                                 list_reads(u.sheet_id), date.today())
    except Exception:  # Drive injoignable : les autres notifications partent quand même
        return None


# Réservé au job nocturne (code du propriétaire) : de quoi calculer les alertes de chaque utilisateur
@app.get("/notifications/users", dependencies=[Depends(require_robot)])
def notification_users():
    from .notifications import get_topic, list_price_alerts

    result = []
    for u in users_config.all_users():
        try:
            result.append({
                "name": u.name, "admin": u.admin, "topic": get_topic(u.sheet_id),
                "push": _push_devices(u.sheet_id),
                "positions": sorted({p.ticker.upper() for p in get_portfolio_positions(u.sheet_id)}),
                "watchlist": get_watchlist(u.sheet_id),
                "price_alerts": [a for a in list_price_alerts(u.sheet_id) if not a["triggered"]],
                "brief": _new_brief(u),
            })
        except Exception as e:  # un Sheet inaccessible ne bloque pas les autres
            result.append({"name": u.name, "admin": u.admin, "error": str(e)})
    return result


# --- Inscription libre (voir signup.py) : sans code d'accès, limitée par adresse IP ---
_signup_hits: dict[str, list[float]] = defaultdict(list)
SIGNUP_LIMIT = 20  # tentatives par heure et par adresse


def _signup_call(request: Request, call):
    from .signup import SignupError

    if _hit(_signup_hits, client_ip(request)) > SIGNUP_LIMIT:
        raise HTTPException(status_code=429, detail="Trop de tentatives : réessaie dans une heure.")
    try:
        return call()
    except SignupError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except SheetNotConfiguredError as e:
        raise HTTPException(status_code=503, detail=f"Compte de service non configuré : {e}")
    except Exception as e:
        raise internal_error(502, "Écriture dans le Sheet impossible (partagé en Éditeur ?)", e)


@app.get("/signup/info")
def signup_info():
    from .signup import TEMPLATE_SHEET_ID, service_account_email, signup_open

    return {"open": signup_open(), "service_account": service_account_email(),
            "template_copy_url": f"https://docs.google.com/spreadsheets/d/{TEMPLATE_SHEET_ID}/copy"}


@app.post("/signup/start")
def signup_start(request: Request, payload: dict = Body(...)):
    from .signup import start

    return _signup_call(request, lambda: start(str(payload.get("sheet") or "")))


@app.post("/signup/finish")
def signup_finish(request: Request, payload: dict = Body(...)):
    from .signup import finish

    return _signup_call(request, lambda: finish(str(payload.get("sheet") or ""), str(payload.get("name") or "")))


# Frais courants des ETF détenus : état privé du job nocturne (screener/etf_fees.py), jamais publié
@app.get("/admin/etf-fees", dependencies=[Depends(require_robot)])
def get_etf_fees():
    from .etf_fees_store import read_fee_state

    return _sheet_call(read_fee_state)


@app.post("/admin/etf-fees", dependencies=[Depends(require_robot)])
def save_etf_fees(payload: dict = Body(...)):
    from .etf_fees_store import write_fee_state

    return _sheet_call(lambda: write_fee_state(payload))


# Historique reconstitué à partir des opérations (après un import ou une opération passée)
@app.post("/history/rebuild")
def post_history_rebuild(payload: dict = Body(default={}), user: User = Depends(require_access)):
    from datetime import date

    from .history import rebuild_history

    since = payload.get("since")
    try:
        since = date.fromisoformat(since) if since else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Date attendue au format AAAA-MM-JJ")
    return _operation_call(lambda: rebuild_history(user.sheet_id, since))


# Relevé quotidien de l'onglet Historique de chaque utilisateur (job nocturne, code du propriétaire)
@app.post("/history/snapshot", dependencies=[Depends(require_robot)])
def history_snapshot(day: str):
    from datetime import date

    from .history import record_snapshot
    from .notifications import get_topic

    try:
        when = date.fromisoformat(day)
    except ValueError:
        raise HTTPException(status_code=400, detail="Date attendue au format AAAA-MM-JJ")
    result = []
    for u in users_config.all_users():
        try:
            entry = {"name": u.name, "admin": u.admin, "topic": get_topic(u.sheet_id), **record_snapshot(u.sheet_id, when)}
        except Exception as e:  # un Sheet illisible ou un cours en erreur ne bloque pas les autres
            result.append({"name": u.name, "admin": u.admin, "error": str(e)})
            continue
        result.append(entry)
    return result


# Récap du samedi matin (screener/notify.py --morning) : semaine et année jusqu'au relevé du vendredi `day`
@app.get("/notifications/weekly", dependencies=[Depends(require_robot)])
def notification_weekly(day: str):
    from datetime import date

    from .notifications import get_topic
    from .stats import weekly_summary_of

    try:
        when = date.fromisoformat(day)
    except ValueError:
        raise HTTPException(status_code=400, detail="Date attendue au format AAAA-MM-JJ")
    result = []
    for u in users_config.all_users():
        try:
            result.append({"name": u.name, "admin": u.admin, "topic": get_topic(u.sheet_id),
                           "push": _push_devices(u.sheet_id), "summary": weekly_summary_of(u.sheet_id, when)})
        except Exception as e:  # un Sheet illisible ne prive pas les autres de leur récap
            result.append({"name": u.name, "admin": u.admin, "error": str(e)})
    return result


@app.post("/notifications/triggered", dependencies=[Depends(require_robot)])
def mark_alerts_triggered(payload: dict = Body(...)):
    from datetime import date

    from .notifications import set_alert_triggered

    target = next((u for u in users_config.all_users() if u.name == payload.get("user")), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Utilisateur inconnu")
    return _operation_call(lambda: set_alert_triggered(target.sheet_id, payload.get("ids") or [], payload.get("date") or date.today().isoformat()))


# --- Plafond du PEA, frais payés et frais courants des ETF ---
@app.get("/portfolio/costs")
def get_costs(user: User = Depends(require_access)):
    from datetime import date

    from .costs import ensure_fee_column, etf_costs, fees_by_year, manual_fees, pea_ceiling
    from .sheets import UNFORMATTED, _open_sheet, _worksheet

    def compute():
        from .cash import pea_deposits
        from .realized import read_ledger

        ledger = read_ledger(user.sheet_id)
        operations, envelopes = list(ledger.operations), dict(ledger.envelopes)
        titres_ws = _worksheet(_open_sheet(user.sheet_id, write=True), "Titres")
        try:
            ensure_fee_column(titres_ws)
        except Exception:
            pass  # compte de service en lecture seule : la colonne reste à ajouter à la main
        manual = manual_fees(titres_ws.get_values(value_render_option=UNFORMATTED))
        # Frais courants récupérés chaque nuit par screener/etf_fees.py (Yahoo est souvent bloqué ici)
        # et rangés dans le Sheet du propriétaire (onglet Frais ETF),
        # remplacés par ceux saisis dans l'onglet Titres
        from .etf_fees_store import read_fee_state

        fees_file = read_fee_state()
        ter = {t: v.get("ter") for t, v in fees_file.get("etfs", {}).items()} | manual
        # Un même ETF sur le PEA et le CTO : une seule ligne de frais courants, valeurs additionnées
        etfs: dict[str, dict] = {}
        for h in get_overview(user.sheet_id).holdings:
            if h.kind == "ETF":
                line = etfs.setdefault(h.ticker.upper(), {"ticker": h.ticker.upper(), "name": h.name, "value": 0.0,
                                                          "manual": h.ticker.upper() in manual})
                line["value"] += h.value or 0
        holdings = list(etfs.values())
        return {"pea": pea_ceiling(operations, envelopes, date.today(), pea_deposits(ledger.cash, envelopes)),
                "years": fees_by_year(operations, envelopes), "etf": etf_costs(holdings, ter)}

    return _sheet_call(compute)


@app.get("/portfolio/chart/{ticker}")
def get_position_chart(ticker: str, user: User = Depends(require_access)):
    from .performance import position_chart

    ticker = _checked_ticker(ticker)
    def build():
        try:
            return position_chart(user.sheet_id, ticker)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
    return _sheet_call(build)


# Courbe de cours de la fiche : une clôture de plus par jour, inutile de réinterroger Yahoo à chaque
# ouverture de la fiche. Gardée 6 h ; les échecs (ticker inconnu, Yahoo muet) ne sont pas gardés
PRICES_CACHE_SECONDS = 6 * 3600
_prices_cache: dict[str, tuple[float, dict]] = {}
# Une courbe de 10 ans (plus le mensuel d'avant) pèse plusieurs centaines de Ko en mémoire : sans plafond, quelqu'un qui
# ouvrirait des centaines de fiches (ou un script avec un code d'accès) remplirait les 512 Mo du serveur gratuit, partagés
# par tous les utilisateurs. 150 courbes couvrent largement les positions et watchlists de tout le monde.
PRICES_CACHE_MAX = 150


def _remember(cache: dict, key, value, limit: int) -> None:
    """Range une entrée dans un cache en mémoire en retirant d'abord les plus anciennes au-delà de `limit`."""
    cache.pop(key, None)  # remise en dernière position (la plus récente)
    while len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = value


# --- Actualités d'une action (Google Actualités, sinon Yahoo), gardées 1 h ---
NEWS_CACHE_SECONDS = 3600
_news_cache: dict[tuple[str, str], tuple[float, dict]] = {}


@app.get("/news/{ticker}", dependencies=[Depends(require_access)])
def get_news(ticker: str, name: str = ""):
    from .news import fetch_news

    key = (_checked_ticker(ticker), name.strip()[:100])  # comme /prices : pas n'importe quelle chaîne vers Google
    cached = _news_cache.get(key)
    if cached and time.monotonic() - cached[0] < NEWS_CACHE_SECONDS:
        return cached[1]
    result = fetch_news(key[0], key[1] or key[0])
    if result["articles"]:  # un échec n'est pas gardé : retenté à la prochaine ouverture de la fiche
        if len(_news_cache) > 500:
            _news_cache.clear()
        _news_cache[key] = (time.monotonic(), result)
    return result


@app.get("/prices/{ticker}", dependencies=[Depends(require_access)])
def get_prices(ticker: str):
    from .prices import fetch_price_history

    ticker = _checked_ticker(ticker)
    cached = _prices_cache.get(ticker)
    if cached and time.monotonic() - cached[0] < PRICES_CACHE_SECONDS:
        return cached[1]
    try:
        result = fetch_price_history(ticker)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:  # Yahoo injoignable ou réponse inattendue : la fiche reste utilisable sans courbe
        raise internal_error(502, "Cours indisponibles", e)
    _remember(_prices_cache, ticker, (time.monotonic(), result), PRICES_CACHE_MAX)
    return result
