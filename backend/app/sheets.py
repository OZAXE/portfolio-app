"""
Lecture de ton Google Sheet "Investissement".

Pour que ça marche, il faut un compte de service Google (fichier JSON de
credentials) partagé en lecture sur ta feuille. C'est la méthode standard
pour qu'un script accède à un Google Sheet sans passer par ton compte perso.
Doc rapide pour le créer : console.cloud.google.com > IAM & Admin >
Service Accounts > créer une clé JSON, puis partager le Sheet avec l'email
du compte de service (ça ressemble à un email, genre xxx@xxx.iam.gserviceaccount.com).

Onglets lus :
- Portefeuille : TICKER (format Yahoo) / QUANTITE / ENVELOPPE, pour les analyses
- Courbe : une ligne par position (valeur, investi, plus-value, secteur), enveloppe en colonne A
- Historique : un relevé par colonne (date, perf et valeur PEA / CTO / total)
- Épargne (ou l'ancien onglet Livret) : livrets, assurance-vie, PER saisis à la main, facultatif
"""

import os
import re
import threading
from contextlib import contextmanager
import time
from dataclasses import dataclass, field
from datetime import date, timedelta

import gspread
from google.oauth2.service_account import Credentials
from gspread.exceptions import APIError
from gspread.http_client import HTTPClient

SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
WRITE_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

# Origine des dates en valeur brute dans Google Sheets (comme Excel)
SHEETS_EPOCH = date(1899, 12, 30)

# Ligne de chaque série dans l'onglet Historique (index 0), chaque bloc occupant 2 lignes fusionnées
HISTORY_ROWS = {
    "date": 0,
    "pea_pct": 2,
    "pea_value": 4,
    "cto_pct": 6,
    "cto_value": 8,
    "total_pct": 10,
    "total_value": 12,
}

# Préfixes de place GOOGLEFINANCE -> suffixes Yahoo
GOOGLE_TO_YAHOO_SUFFIX = {
    "EPA": ".PA",
    "AMS": ".AS",
    "EBR": ".BR",
    "ETR": ".DE",
    "XETRA": ".DE",
    "FRA": ".F",
    "BIT": ".MI",
    "BME": ".MC",
    "SWX": ".SW",
    "LON": ".L",
    "NASDAQ": "",
    "NYSE": "",
    "NYSEARCA": "",
}

UNFORMATTED = gspread.utils.ValueRenderOption.unformatted


class SheetNotConfiguredError(RuntimeError):
    """Identifiants du compte de service absents : l'API renvoie une 503 plutôt qu'une 500."""


@dataclass
class Position:
    ticker: str
    quantity: float
    envelope: str | None = None  # PEA / CTO


@dataclass
class HoldingLine:
    ticker: str  # format GOOGLEFINANCE, tel qu'écrit dans le Sheet
    yahoo_ticker: str | None
    envelope: str | None
    value: float | None
    invested: float | None
    gain: float | None
    gain_pct: float | None
    sector: str | None
    name: str | None = None
    zone: str | None = None
    currency: str | None = None
    kind: str | None = None  # Action / ETF
    pocket: str | None = None  # poche d'allocation (colonne Poche de l'onglet Titres)
    quote_source: str | None = None  # "Yahoo" : cours GOOGLEFINANCE en erreur, valeur sur le cours de secours
    quantity: float | None = None  # onglet Positions du modèle seulement


@dataclass
class HistoryPoint:
    date: str  # ISO
    pea_value: float | None = None
    pea_pct: float | None = None
    cto_value: float | None = None
    cto_pct: float | None = None
    total_value: float | None = None
    total_pct: float | None = None
    pea_invested: float | None = None  # montants investis : format v2 seulement
    cto_invested: float | None = None
    total_invested: float | None = None


@dataclass
class Overview:
    holdings: list[HoldingLine] = field(default_factory=list)
    history: list[HistoryPoint] = field(default_factory=list)
    savings: list[dict] = field(default_factory=list)
    targets: list[dict] = field(default_factory=list)  # [{"pocket": ..., "target": 0.6}]


def google_credentials(scopes: list[str]) -> Credentials:
    """Identifiants du compte de service, partagés par le Sheet et le dossier Drive des briefs."""
    creds_path = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not creds_path:
        raise SheetNotConfiguredError(
            "Variable d'environnement GOOGLE_SERVICE_ACCOUNT_JSON manquante "
            "(chemin vers le fichier de credentials du compte de service)."
        )
    return Credentials.from_service_account_file(creds_path, scopes=scopes)


# --- Quota Google : 60 lectures par minute pour tout le compte de service (donc tous les utilisateurs) ---
# Un chargement de page lance une dizaine d'appels en parallèle, qui rouvrent chacun le Sheet et relisent
# les mêmes onglets. Les lectures identiques sont donc partagées pendant CACHE_SECONDS, une seule part
# quand plusieurs arrivent en même temps, et toute écriture vide le cache (données toujours à jour).
# Par Sheet depuis décembre 2026 (audit, budget ouvert aux amis) : avant, une opération saisie par un ami vidait les
# lectures de tout le monde et faisait recalculer la Perf. de chacun (5 ans de cours Yahoo), alors que le quota est commun.
# Une écriture qui ne vise pas un Sheet précis (Drive : copie, partage) vide encore tout, par prudence.
CACHE_SECONDS = 30
RETRY_WAITS = (5, 10, 20)  # quota dépassé : la limite est par minute, on patiente plutôt qu'échouer
SHEET_IN_URL = re.compile(r"/spreadsheets/([A-Za-z0-9_-]+)")
_cache: dict = {}  # (adresse, paramètres) -> (instant, réponse) ; le Sheet se lit dans l'adresse
_key_locks: dict = {}
_cache_lock = threading.Lock()
_epoch = [0]  # écritures qui vident tout
_generations: dict[str, int] = {}  # écritures par Sheet
_neutral = threading.local()


def sheet_of(endpoint: str) -> str | None:
    """Identifiant du Sheet visé par une adresse de l'API Sheets, None pour une autre API (Drive)."""
    match = SHEET_IN_URL.search(str(endpoint))
    return match.group(1) if match else None


def clear_sheet_cache(bump: bool = True, sheet_id: str | None = None) -> None:
    """Oublie les lectures gardées : celles d'un seul Sheet, ou toutes sans `sheet_id`."""
    with _cache_lock:
        if sheet_id is None:
            _cache.clear()
            if bump:
                _epoch[0] += 1
            return
        for key in [k for k in _cache if sheet_of(k[0]) == sheet_id]:
            del _cache[key]
        if bump:
            _generations[sheet_id] = _generations.get(sheet_id, 0) + 1


@contextmanager
def neutral_writes():
    """Écritures qui ne changent rien aux calculs (Perf. gardée dans Réglages, stats_store.py) : le cache
    des lectures est vidé, mais la génération ne bouge pas, sinon garder un calcul l'invaliderait aussitôt."""
    _neutral.on = True
    try:
        yield
    finally:
        _neutral.on = False


def cache_generation(sheet_id: str | None = None):
    """Change à chaque écriture : clé des résultats calculés à partir des lectures en cache. Avec `sheet_id`, ne change
    qu'aux écritures dans ce Sheet (ou à une écriture qui vide tout) ; sans, à toute écriture."""
    with _cache_lock:
        if sheet_id is None:
            return _epoch[0] + sum(_generations.values())
        return (_epoch[0], _generations.get(sheet_id, 0))


class CachedHTTPClient(HTTPClient):
    def _send(self, *args, **kwargs):
        for wait in RETRY_WAITS + (None,):
            try:
                return super().request(*args, **kwargs)
            except APIError as e:
                if e.code != 429 or wait is None:
                    raise
                time.sleep(wait)

    def request(self, method, endpoint, params=None, data=None, json=None, files=None, headers=None):
        kwargs = dict(params=params, data=data, json=json, files=files, headers=headers)
        if method.lower() != "get":
            bump, target = not getattr(_neutral, "on", False), sheet_of(endpoint)
            clear_sheet_cache(bump, target)
            response = self._send(method, endpoint, **kwargs)
            clear_sheet_cache(bump, target)
            return response
        key = (endpoint, repr(sorted(params.items()) if isinstance(params, dict) else params))
        with _cache_lock:
            lock = _key_locks.setdefault(key, threading.Lock())
        with lock:
            with _cache_lock:
                hit = _cache.get(key)
            if hit and time.time() - hit[0] < CACHE_SECONDS:
                return hit[1]
            response = self._send(method, endpoint, **kwargs)
            with _cache_lock:
                now = time.time()
                for k in [k for k, (at, _) in _cache.items() if now - at >= CACHE_SECONDS]:
                    del _cache[k]
                _cache[key] = (now, response)
            return response


_clients: dict = {}


def sheets_client(write: bool = False) -> gspread.Client:
    if write not in _clients:
        _clients[write] = gspread.authorize(google_credentials(WRITE_SCOPES if write else SCOPES), http_client=CachedHTTPClient)
    return _clients[write]


def _open_sheet(sheet_id: str, write: bool = False) -> gspread.Spreadsheet:
    return sheets_client(write).open_by_key(sheet_id)


def is_v2(sheet: gspread.Spreadsheet) -> bool:
    """Format v2 (modèle de l'appli, voir workbook.py) : reconnu à son onglet Opérations."""
    return _find_worksheet(sheet, "Opérations") is not None


def _find_worksheet(sheet: gspread.Spreadsheet, name: str) -> gspread.Worksheet | None:
    """Tolère les espaces et la casse autour du nom d'onglet (" Livret" au lieu de "Livret")."""
    wanted = name.strip().lower()
    return next((ws for ws in sheet.worksheets() if ws.title.strip().lower() == wanted), None)


def _worksheet(sheet: gspread.Spreadsheet, name: str) -> gspread.Worksheet:
    ws = _find_worksheet(sheet, name)
    if ws is None:
        raise SheetNotConfiguredError(f"onglet \"{name}\" introuvable dans le Google Sheet")
    return ws


def _upgrade_positions(sheet_id: str) -> None:
    from .workbook import ensure_position_formulas

    ensure_position_formulas(sheet_id)


def get_portfolio_positions(sheet_id: str) -> list[Position]:
    sheet = _open_sheet(sheet_id)
    if is_v2(sheet):
        _upgrade_positions(sheet_id)
        rows = _worksheet(sheet, "Positions").get_values(value_render_option=UNFORMATTED)
        return [Position(ticker=h.yahoo_ticker, quantity=q, envelope=h.envelope)
                for h, q in parse_positions_v2(rows) if h.yahoo_ticker and q]
    ws = _worksheet(sheet, "Portefeuille")
    # Valeurs brutes : en formaté, un Sheet en français renvoie "0,97" que float() refuse
    rows = ws.get_all_records(value_render_option=UNFORMATTED)

    positions = []
    for row in rows:
        ticker = row.get("TICKER") or row.get("Ticker")
        quantity = row.get("QUANTITE") or row.get("Quantité")
        envelope = row.get("ENVELOPPE") or row.get("Enveloppe")
        if ticker and quantity:
            positions.append(
                Position(ticker=str(ticker).strip(), quantity=float(quantity), envelope=envelope)
            )
    return positions


def google_to_yahoo(ticker: str) -> str | None:
    """EPA:AI -> AI.PA, NASDAQ:NVDA -> NVDA. None si la place n'est pas connue."""
    if ":" not in ticker:
        return ticker
    exchange, symbol = ticker.split(":", 1)
    suffix = GOOGLE_TO_YAHOO_SUFFIX.get(exchange.upper())
    return None if suffix is None else symbol + suffix


def _cell(rows: list[list], r: int, c: int):
    if r >= len(rows) or c >= len(rows[r]):
        return None
    value = rows[r][c]
    return None if value == "" else value


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _serial_to_iso(value) -> str | None:
    if isinstance(value, (int, float)):
        return (SHEETS_EPOCH + timedelta(days=int(value))).isoformat()
    return None


def parse_holdings(rows: list[list]) -> list[HoldingLine]:
    """Onglet Courbe : en-tête ligne 1, puis une position par ligne jusqu'à la première
    ligne sans ticker en colonne B. L'enveloppe (colonne A) est fusionnée sur plusieurs
    lignes, donc seule la première porte la valeur : on la propage vers le bas. La
    fusion "PEA" démarre sur la ligne d'en-tête (A1), d'où l'initialisation."""
    holdings = []
    envelope = _cell(rows, 0, 0)
    for r in range(1, len(rows)):
        ticker = _cell(rows, r, 1)
        if not ticker:
            break
        envelope = _cell(rows, r, 0) or envelope
        ticker = str(ticker).strip()
        holdings.append(
            HoldingLine(
                ticker=ticker,
                yahoo_ticker=google_to_yahoo(ticker),
                envelope=envelope,
                value=_number(_cell(rows, r, 2)),
                invested=_number(_cell(rows, r, 3)),
                gain=_number(_cell(rows, r, 4)),
                gain_pct=_number(_cell(rows, r, 5)),
                sector=_cell(rows, r, 6),
            )
        )
    return holdings


def parse_history(rows: list[list]) -> list[HistoryPoint]:
    """Onglet Historique : un relevé par colonne à partir de B, séries aux lignes de HISTORY_ROWS."""
    if str(_cell(rows, 0, 0) or "").strip().lower() != "date":
        raise ValueError("onglet Historique : \"Date\" attendu en A1, structure inconnue")
    width = max((len(row) for row in rows), default=0)
    points = []
    for c in range(1, width):
        iso = _serial_to_iso(_cell(rows, HISTORY_ROWS["date"], c))
        if iso is None:
            continue
        point = HistoryPoint(date=iso)
        for name, r in HISTORY_ROWS.items():
            if name != "date":
                setattr(point, name, _number(_cell(rows, r, c)))
        points.append(point)
    return sorted(points, key=lambda p: p.date)


SAVINGS_TYPES = ("Livret", "Assurance-vie", "PER", "Autre")


def parse_savings(rows: list[list], extended: bool = True) -> list[dict]:
    """Onglet Épargne : nom (A), montant (B), puis type (C), montant versé (D) et date de mise à jour (E),
    facultatifs. Ancien onglet Livret (extended=False) : nom et montant seulement, rangés en livrets ; ses
    autres colonnes (anciens Sheets, cellules fusionnées) ne sont pas lues. Lignes sans montant ignorées."""
    savings = []
    for r in range(len(rows)):
        name, amount = _cell(rows, r, 0), _number(_cell(rows, r, 1))
        if not name or amount is None:
            continue
        kind = str(_cell(rows, r, 2) or "").strip() if extended else ""
        savings.append({"name": str(name).strip(), "amount": amount,
                        "type": kind if kind in SAVINGS_TYPES else "Livret",
                        "invested": _number(_cell(rows, r, 3)) if extended else None,
                        "updated": _date_cell(_cell(rows, r, 4)) if extended else None})
    return savings


def _date_cell(value) -> str | None:
    """Date en numéro de série (cellule au format date) ou écrite en texte AAAA-MM-JJ."""
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        return value.strip()
    return _serial_to_iso(value)


def savings_worksheet(sheet: gspread.Spreadsheet) -> tuple[gspread.Worksheet | None, bool]:
    """(onglet, format étendu) : Épargne, sinon l'ancien Livret."""
    ws = _find_worksheet(sheet, "Épargne")
    if ws is not None:
        return ws, True
    return _find_worksheet(sheet, "Livret"), False


QUANTITY_EPSILON = 1e-9


def parse_positions_v2(rows: list[list]) -> list[tuple[HoldingLine, float]]:
    """Onglet Positions du modèle : une ligne par titre et par compte (colonnes de workbook.POSITIONS_HEADERS).
    Les titres entièrement vendus (quantité nulle) sont écartés."""
    lines = []
    for r in range(1, len(rows)):
        ticker = _cell(rows, r, 0)
        quantity = _number(_cell(rows, r, 4))
        # Titre entièrement vendu : les quantités décimales laissent parfois une miette (Bitcoin à -1e-10,
        # affiché « -0,00 € ») ; en dessous d'un milliardième, la ligne est vide
        if not ticker or quantity is None or abs(quantity) < QUANTITY_EPSILON:
            continue
        ticker = str(ticker).strip()
        lines.append((HoldingLine(
            ticker=ticker, yahoo_ticker=ticker, envelope=_cell(rows, r, 3),
            value=_number(_cell(rows, r, 10)), invested=_number(_cell(rows, r, 6)),
            gain=_number(_cell(rows, r, 11)), gain_pct=_number(_cell(rows, r, 12)),
            sector=_cell(rows, r, 13), name=_cell(rows, r, 1),
            zone=_cell(rows, r, 14), currency=_cell(rows, r, 8), quantity=quantity,
        ), quantity))
    return lines


def parse_history_v2(rows: list[list]) -> list[HistoryPoint]:
    """Onglet Historique du modèle : un relevé par ligne (date, valeur et investi par enveloppe)."""
    points = []
    for r in range(1, len(rows)):
        iso = _serial_to_iso(_cell(rows, r, 0))
        pea, pea_in, cto, cto_in = (_number(_cell(rows, r, c)) for c in (1, 2, 3, 4))
        if iso is None or None in (pea, cto):
            continue
        ratio = lambda v, i: v / i - 1 if v is not None and i else None
        total, total_in = pea + cto, (pea_in or 0) + (cto_in or 0)
        points.append(HistoryPoint(date=iso, pea_value=pea, pea_pct=ratio(pea, pea_in), cto_value=cto,
                                   cto_pct=ratio(cto, cto_in), total_value=total, total_pct=ratio(total, total_in),
                                   pea_invested=pea_in, cto_invested=cto_in, total_invested=total_in))
    return sorted(points, key=lambda p: p.date)


def apply_titres(holdings: list[HoldingLine], titres: list[list]) -> None:
    """Type (Action / ETF) et poche d'allocation de chaque position, lus dans l'onglet Titres.
    Sans poche renseignée, la position est rangée par type ("Actions" ou "ETF")."""
    by_ticker = {str(r[0]).strip().upper(): r for r in titres[1:] if r and r[0]}
    for h in holdings:
        row = by_ticker.get((h.yahoo_ticker or "").upper(), [])
        h.kind = _cell([row], 0, 6) or h.kind
        pocket = _cell([row], 0, 7)
        h.pocket = str(pocket).strip() if pocket else {"ETF": "ETF", "Crypto": "Crypto"}.get(h.kind, "Actions")


def parse_targets(rows: list[list]) -> list[dict]:
    """Onglet Allocation : poche et cible (accepte 0,6 comme 60 %, ou 60 pour 60 %)."""
    targets = []
    for r in range(1, len(rows)):
        pocket, target = _cell(rows, r, 0), _number(_cell(rows, r, 1))
        if pocket and target is not None:
            targets.append({"pocket": str(pocket).strip(), "target": target / 100 if target > 1 else target})
    return targets


def get_overview(sheet_id: str) -> Overview:
    sheet = _open_sheet(sheet_id)
    historique = _worksheet(sheet, "Historique").get_values(value_render_option=UNFORMATTED)
    if is_v2(sheet):
        _upgrade_positions(sheet_id)
        positions = _worksheet(sheet, "Positions").get_values(value_render_option=UNFORMATTED)
        from .prices import fill_missing_values

        lines = parse_positions_v2(positions)
        fill_missing_values(lines)
        overview = Overview(holdings=[h for h, _ in lines], history=parse_history_v2(historique))
        titres = _worksheet(sheet, "Titres").get_values(value_render_option=UNFORMATTED)
        apply_titres(overview.holdings, titres)
        allocation = _find_worksheet(sheet, "Allocation")
        if allocation is not None:
            overview.targets = parse_targets(allocation.get_values(value_render_option=UNFORMATTED))
    else:
        courbe = _worksheet(sheet, "Courbe").get_values(value_render_option=UNFORMATTED)
        overview = Overview(holdings=parse_holdings(courbe), history=parse_history(historique))
    livret, extended = savings_worksheet(sheet)  # onglet facultatif
    if livret is not None:
        overview.savings = parse_savings(livret.get_values(value_render_option=UNFORMATTED), extended)
    return overview


# --- Watchlist : onglet "Watchlist" (TICKER au format Yahoo, date d'ajout), géré depuis l'appli ---
WATCHLIST_TAB = "Watchlist"


def _watchlist_worksheet(sheet_id: str, create: bool) -> gspread.Worksheet | None:
    sheet = _open_sheet(sheet_id, write=True)
    ws = _find_worksheet(sheet, WATCHLIST_TAB)
    if ws is None:
        if not create:
            return None
        ws = sheet.add_worksheet(WATCHLIST_TAB, rows=200, cols=2)
        ws.update(range_name="A1:B1", values=[["TICKER", "AJOUTÉ LE"]])
    return ws


def get_watchlist(sheet_id: str) -> list[str]:
    ws = _watchlist_worksheet(sheet_id, create=False)
    if ws is None:
        return []
    tickers = ws.col_values(1)[1:]
    return [t.strip().upper() for t in tickers if t.strip()]


def add_to_watchlist(sheet_id: str, ticker: str) -> list[str]:
    """Nécessite que le compte de service soit Éditeur du Sheet (pas seulement Lecteur)."""
    ticker = ticker.strip().upper()
    ws = _watchlist_worksheet(sheet_id, create=True)
    current = [t.strip().upper() for t in ws.col_values(1)[1:]]
    if ticker not in current:
        ws.append_row([ticker, date.today().isoformat()], value_input_option="USER_ENTERED")
        current.append(ticker)
    return [t for t in current if t]


def remove_from_watchlist(sheet_id: str, ticker: str) -> list[str]:
    ticker = ticker.strip().upper()
    ws = _watchlist_worksheet(sheet_id, create=False)
    if ws is None:
        return []
    column = ws.col_values(1)
    # De bas en haut, pour que la suppression d'une ligne ne décale pas les suivantes
    for row in range(len(column), 1, -1):
        if column[row - 1].strip().upper() == ticker:
            ws.delete_rows(row)
    return [t.strip().upper() for t in ws.col_values(1)[1:] if t.strip()]
