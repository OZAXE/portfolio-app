"""
Soldes des comptes bancaires tirés des relevés du Crédit Agricole (novembre 2026, demande d'Enzo : voir son Livret A
et son Livret Jeune dans son patrimoine sans les saisir à la main).

L'export Excel que lit déjà le budget (budget_import.py) contient, pour chaque compte, un bloc de ce genre :

    M.       <TITULAIRE>
    Livret Jeune Mozaic carte n° 0000000
    (vide) | Solde au 30/11/2026 | 1 597,06 €
    Aucune opération effectuée sur ce compte

d'abord le compte de dépôt, puis les livrets. read_balances() relève ces soldes ; le numéro de compte n'est jamais gardé
(on coupe le nom avant « carte » / « n° »). Seul le relevé le plus récent du dossier compte : à chaque synchronisation,
s'il a changé, ses soldes remplacent ceux de la clé bank_balances de l'onglet Réglages (JSON RAW). Un relevé plus ancien
relu (fichier remplacé) ne remplace jamais un solde plus récent.

Côté appli (Plus > Épargne et patrimoine, carte « Patrimoine total » de l'Accueil) : ces soldes s'ajoutent aux
placements, aux espèces et à l'épargne saisie à la main ; une ligne saisie à la main du même livret (« Livret A ») est
alors remplacée par le relevé pour ne pas la compter deux fois.
"""

import json
import re
from .budget_rules import parse_amount, parse_date
from .notifications import get_setting, set_setting

BALANCES_KEY = "bank_balances"
BACKFILL_KEY = "bank_balances_backfill"
SOLDE = re.compile(r"^\s*Solde au\s+(\d{2}/\d{2}/\d{4})", re.IGNORECASE)
# Mots entiers : un titulaire « Marcel » ne doit pas passer pour un CEL
ACCOUNT_WORDS = re.compile(r"\b(compte|livret|ldds?|lep|pel|cel|plan d'[ée]pargne)\b", re.IGNORECASE)
CUT = re.compile(r"\s+(carte\b|n°|no\b|numéro).*$", re.IGNORECASE)

# Nom affiché et famille : un livret compte dans l'épargne, le compte de dépôt est de l'argent courant.
KINDS = [
    (re.compile(r"\blivret a\b", re.IGNORECASE), "Livret A", "Livret"),
    (re.compile(r"livret jeune", re.IGNORECASE), "Livret Jeune", "Livret"),
    (re.compile(r"\bldds?\b|d[ée]veloppement durable", re.IGNORECASE), "LDDS", "Livret"),
    (re.compile(r"\blep\b|[ée]pargne populaire", re.IGNORECASE), "LEP", "Livret"),
    (re.compile(r"compte de d[ée]p[ôo]t|compte courant|compte ch[èe]que", re.IGNORECASE), "Compte courant", "Compte courant"),
]


def account_name(cell: str) -> tuple[str, str]:
    """(nom affiché, famille) d'une ligne de compte, sans le numéro : « Livret A carte n° 000 » -> (Livret A, Livret).
    Un compte inconnu garde son intitulé coupé avant le numéro, rangé en livret s'il en a le mot."""
    for pattern, name, family in KINDS:
        if pattern.search(cell):
            return name, family
    name = CUT.sub("", " ".join(cell.split())).strip()
    return name, "Livret" if "livret" in name.lower() else "Autre"


def read_balances(rows) -> list[dict]:
    """Soldes d'un export CA : chaque ligne « Solde au JJ/MM/AAAA » prend le dernier intitulé de compte rencontré au-dessus
    et le premier montant lisible à sa droite. Deux soldes du même compte (cas jamais vu) : le premier est gardé."""
    accounts, current, seen = [], None, set()
    for row in rows:
        cells = list(row or [])
        first = str(cells[0]).strip() if cells and cells[0] is not None else ""
        if first and ACCOUNT_WORDS.search(first) and not SOLDE.match(first) and not first.lower().startswith(("liste", "date")):
            current = first
        for i, cell in enumerate(cells):
            found = SOLDE.match(str(cell)) if cell is not None else None
            if not found or current is None:
                continue
            amount = next((a for a in (parse_amount(v) for v in cells[i + 1:] if v not in (None, "")) if a is not None), None)
            day = parse_date(found.group(1))
            name, family = account_name(current)
            if amount is not None and day is not None and name not in seen:
                seen.add(name)
                accounts.append({"name": name, "type": family, "amount": round(amount, 2), "date": day.isoformat()})
            break
    return accounts


def read_balances_file(content: bytes) -> list[dict]:
    from itertools import islice

    from .budget_rules import MAX_ROWS, open_workbook

    book = open_workbook(content)  # mêmes garde-fous que la lecture des opérations (bombe zip)
    try:
        return read_balances(islice(book.worksheets[0].iter_rows(values_only=True), MAX_ROWS))
    finally:
        book.close()


def stored(sheet_id: str) -> dict:
    try:
        data = json.loads(get_setting(sheet_id, BALANCES_KEY) or "{}")
    except ValueError:  # cellule modifiée à la main
        return {}
    return data if isinstance(data, dict) else {}


def refresh(sheet_id: str, exports: list[dict], download) -> dict | None:
    """Relit les soldes du relevé le plus récent (date de modification Drive) s'il a changé depuis la dernière fois.
    Renvoie les soldes gardés, ou None si rien n'a changé. `download(f)` -> contenu du fichier."""
    if not exports:
        return None
    newest = max(exports, key=lambda f: f.get("modifiedTime") or "")
    source = f"{newest['id']}:{newest.get('modifiedTime')}"
    old = stored(sheet_id)
    if old.get("source") == source:
        return None
    accounts = read_balances_file(download(newest))
    if not accounts:
        return None
    day = max(a["date"] for a in accounts)
    if old.get("date") and old["date"] > day:  # relevé plus ancien remplacé sur Drive : on garde le plus récent
        return None
    data = {"date": day, "source": source, "file": newest.get("name", ""), "accounts": accounts}
    set_setting(sheet_id, BALANCES_KEY, json.dumps(data, ensure_ascii=False))
    from . import balances

    balances.add_statement(sheet_id, accounts)  # historique (onglet Soldes, décembre 2026)
    return data


def backfill(sheet_id: str, exports: list[dict], download, limit: int = 40) -> int | None:
    """Une seule fois : relit les soldes de tous les relevés déjà déposés pour remplir l'historique de l'onglet Soldes
    (demande d'Enzo, décembre 2026 : voir tout de suite l'évolution de ses livrets). Renvoie le nombre de points ajoutés,
    ou None si c'est déjà fait. Un fichier illisible est passé (il n'a peut-être pas de soldes : anciens exports)."""
    from . import balances

    if get_setting(sheet_id, BACKFILL_KEY) or not exports:
        return None
    found = []
    for f in sorted(exports, key=lambda f: f.get("modifiedTime") or "")[-limit:]:
        try:
            found += read_balances_file(download(f))
        except Exception:
            continue
    added = balances.add_statement(sheet_id, found) if found else 0
    set_setting(sheet_id, BACKFILL_KEY, "1")
    return added


def public(data: dict) -> dict:
    """Réponse de GET /bank : soldes et date du relevé, sans l'identifiant du fichier Drive."""
    accounts = [a for a in data.get("accounts") or [] if isinstance(a, dict) and isinstance(a.get("amount"), (int, float))]
    return {"date": data.get("date"), "accounts": accounts}
