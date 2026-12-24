"""
Soldes des comptes (décembre 2026, demande d'Enzo) : une liste de comptes dont on suit le solde, avec la date de chaque
relevé et son historique, alimentée de deux façons :
- automatiquement par les exports du Crédit Agricole déposés pour le budget (bank_balances.py) : Livret A, Livret Jeune,
  compte courant, source « relevé » ;
- à la main dans Plus > Soldes (« nouveau solde »), source « manuel » : entre deux relevés, ou pour un compte qui n'est
  dans aucun relevé (carte ticket resto).

Le solde affiché est toujours le **plus récent**, quelle que soit sa source. Exemple : relevé du 30/11 à 1 426,70 €,
solde tapé le 03/12 à 1 876,70 € après un virement : 1 876,70 €. Le relevé suivant, plus récent, reprend la main.

Onglet « Soldes » du Sheet (créé au premier solde écrit), une ligne par relevé, lisible et corrigeable à la main. Les
soldes gardés avant cet onglet (clé bank_balances de Réglages, un seul relevé) restent lus comme des points « relevé ».

Rôle de chaque compte (clé balance_accounts de Réglages) :
- matelas : livret de sécurité, compté dans le matelas du budget et dans le patrimoine (Livret A, Livret Jeune) ;
- epargne : autre épargne, dans le patrimoine mais pas dans le matelas ;
- courant : argent du quotidien, dans le patrimoine seulement (compte courant) ;
- info : affiché seul, compté nulle part (carte ticket resto : argent fléché vers les repas, pas de l'épargne) ;
- masque : plus affiché (un compte du relevé dont on ne veut plus).
"""

import json
from datetime import date

from .budget_rules import parse_amount
from .notifications import _tab, get_setting, set_setting
from .operations import OperationError

BALANCES_TAB = "Soldes"
BALANCES_HEADERS = ["Date", "Compte", "Solde", "Source", "Ajouté le"]
ACCOUNTS_KEY = "balance_accounts"
SOURCES = ("relevé", "manuel")
ROLES = ("matelas", "epargne", "courant", "info", "masque")
DEFAULT_ACCOUNTS = [{"name": "Livret A", "role": "matelas"}, {"name": "Livret Jeune", "role": "matelas"},
                    {"name": "Compte courant", "role": "courant"}, {"name": "Carte ticket resto", "role": "info"}]
MAX_ACCOUNTS = 20
MAX_NAME = 60
MAX_AMOUNT = 10_000_000
HISTORY = 200  # relevés renvoyés par compte (la courbe du patrimoine les relit tous, la page Soldes en montre 24)
# Type attendu par l'ancien front (patrimoine) : livret ou compte courant
TYPE_OF_ROLE = {"matelas": "Livret", "epargne": "Livret", "courant": "Compte courant", "info": "Info", "masque": "Info"}


def _day(value) -> str | None:
    try:
        return date.fromisoformat(str(value).strip()[:10]).isoformat()
    except ValueError:
        return None


def parse_points(rows: list[list]) -> list[dict]:
    """Lignes de l'onglet (sans l'en-tête) -> points {date, name, amount, source, order}. Ligne illisible ignorée
    (modifiée à la main) ; `order` garde l'ordre d'écriture pour départager deux relevés du même jour."""
    points = []
    for i, row in enumerate(rows):
        row = (list(row) + [""] * 4)[:4]
        day, name, amount = _day(row[0]), " ".join(str(row[1]).split()), parse_amount(row[2])
        source = str(row[3]).strip() if str(row[3]).strip() in SOURCES else "manuel"
        if day and name and amount is not None:
            points.append({"date": day, "name": name, "amount": round(amount, 2), "source": source, "order": i})
    return points


def legacy_points(stored: dict) -> list[dict]:
    """Soldes du dernier relevé gardés avant l'onglet Soldes (clé bank_balances), comme des points « relevé »."""
    out = []
    for a in (stored or {}).get("accounts") or []:
        if isinstance(a, dict) and isinstance(a.get("amount"), (int, float)) and _day(a.get("date")) and a.get("name"):
            out.append({"date": _day(a["date"]), "name": str(a["name"]), "amount": round(float(a["amount"]), 2),
                        "source": "relevé", "order": -1, "type": a.get("type")})
    return out


def default_role(statement_type: str | None) -> str:
    """Rôle d'un compte vu pour la première fois dans un relevé : un livret va dans le matelas (épargne de précaution
    disponible tout de suite), le compte de dépôt est de l'argent courant, le reste de l'épargne."""
    return {"Livret": "matelas", "Compte courant": "courant"}.get(statement_type or "", "epargne")


def clean_accounts(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > MAX_ACCOUNTS:
        raise OperationError(f"De 0 à {MAX_ACCOUNTS} comptes")
    out, seen = [], set()
    for a in raw:
        if not isinstance(a, dict):
            raise OperationError("Compte invalide")
        name = " ".join(str(a.get("name") or "").split())[:MAX_NAME]
        if not name:
            raise OperationError("Nom de compte manquant")
        if name.lower() in seen:
            raise OperationError(f"Deux comptes s'appellent « {name} »")
        role = a.get("role") or "epargne"
        if role not in ROLES:
            raise OperationError(f"{name} : rôle invalide")
        seen.add(name.lower())
        out.append({"name": name, "role": role})
    return out


def read_accounts(sheet_id: str) -> list[dict]:
    text = get_setting(sheet_id, ACCOUNTS_KEY)
    if text:
        try:
            return clean_accounts(json.loads(text))
        except (ValueError, OperationError):
            pass
    return [dict(a) for a in DEFAULT_ACCOUNTS]


def save_accounts(sheet_id: str, raw) -> list[dict]:
    accounts = clean_accounts(raw)
    set_setting(sheet_id, ACCOUNTS_KEY, json.dumps(accounts, ensure_ascii=False, separators=(",", ":")))
    return accounts


def build_view(points: list[dict], accounts: list[dict], today: date | None = None) -> dict:
    """Réponse de GET /bank : chaque compte avec son solde le plus récent, sa date, sa source, le relevé d'avant (pour la
    variation) et son historique. Un compte vu dans un relevé mais absent de la liste y est ajouté avec un rôle par défaut."""
    today = today or date.today()
    accounts = [dict(a) for a in accounts]
    known = {a["name"].lower() for a in accounts}
    for p in sorted(points, key=lambda p: (p["date"], p["order"])):
        if p["name"].lower() not in known:
            known.add(p["name"].lower())
            accounts.append({"name": p["name"], "role": default_role(p.get("type")), "auto": True})
    unique = {}
    for p in points:  # même compte, même jour, même source, même montant : un seul point (relevé relu)
        unique.setdefault((p["name"].lower(), p["date"], p["source"], p["amount"]), p)
    out = []
    for a in accounts:
        mine = sorted((p for p in unique.values() if p["name"].lower() == a["name"].lower()), key=lambda p: (p["date"], p["order"]))
        last = mine[-1] if mine else None
        before = [p for p in mine if last and p["date"] < last["date"]]
        prev = before[-1] if before else None
        out.append({
            "name": a["name"], "role": a["role"], "type": TYPE_OF_ROLE[a["role"]], "auto": bool(a.get("auto")),
            "amount": last["amount"] if last else None,
            "date": last["date"] if last else None,
            "source": last["source"] if last else None,
            "age": (today - date.fromisoformat(last["date"])).days if last else None,
            "previous": {"amount": prev["amount"], "date": prev["date"], "source": prev["source"]} if prev else None,
            "history": [{"date": p["date"], "amount": p["amount"], "source": p["source"]} for p in reversed(mine[-HISTORY:])],
        })
    statements = [p["date"] for p in points if p["source"] == "relevé"]
    return {"date": max(statements) if statements else None, "accounts": out}


def read_points(sheet_id: str) -> list[dict]:
    from . import bank_balances

    ws = _tab(sheet_id, BALANCES_TAB, BALANCES_HEADERS, create=False)
    points = parse_points(ws.get_values()[1:]) if ws is not None else []
    legacy = legacy_points(bank_balances.stored(sheet_id))
    types = {p["name"].lower(): p.get("type") for p in legacy}
    for p in points:
        p["type"] = types.get(p["name"].lower())
    return points + legacy


def view(sheet_id: str) -> dict:
    return build_view(read_points(sheet_id), read_accounts(sheet_id))


def append_points(sheet_id: str, rows: list[list]) -> None:
    if not rows:
        return
    ws = _tab(sheet_id, BALANCES_TAB, BALANCES_HEADERS, create=True)
    # RAW : le nom du compte reste du texte (jamais une formule), les dates aussi
    ws.append_rows(rows, value_input_option="RAW")


def add_statement(sheet_id: str, accounts: list[dict], today: date | None = None) -> int:
    """Soldes d'un relevé du CA (bank_balances.read_balances) ajoutés à l'onglet, sans doublon : un relevé relu (fichier
    remplacé, synchronisation refaite) n'ajoute rien. Renvoie le nombre de points ajoutés."""
    added = (today or date.today()).isoformat()
    ws = _tab(sheet_id, BALANCES_TAB, BALANCES_HEADERS, create=False)
    have = {(p["name"].lower(), p["date"], p["amount"]) for p in parse_points(ws.get_values()[1:])} if ws is not None else set()
    rows = []
    for a in accounts:
        key = (str(a["name"]).lower(), a["date"], round(float(a["amount"]), 2))
        if key not in have:
            have.add(key)
            rows.append([a["date"], a["name"], round(float(a["amount"]), 2), "relevé", added])
    append_points(sheet_id, rows)
    # Compte jamais vu (un LDDS ouvert plus tard) : ajouté à la liste avec le rôle de sa famille
    listed = read_accounts(sheet_id)
    names = {a["name"].lower() for a in listed}
    new = [{"name": a["name"], "role": default_role(a.get("type"))} for a in accounts if str(a["name"]).lower() not in names]
    if new and len(listed) + len(new) <= MAX_ACCOUNTS:
        save_accounts(sheet_id, listed + new)
    return len(rows)


def add_manual(sheet_id: str, payload: dict, today: date | None = None) -> dict:
    """Nouveau solde tapé dans Plus > Soldes pour un compte de la liste (ou vu dans un relevé). Date du jour par défaut ;
    une date passée est acceptée (solde lu sur l'appli de la banque hier), pas une date future."""
    today = today or date.today()
    name = " ".join(str(payload.get("name") or "").split())
    current = view(sheet_id)
    match = next((a for a in current["accounts"] if a["name"].lower() == name.lower()), None)
    if match is None:
        raise OperationError(f"Compte inconnu : « {name[:MAX_NAME]} » (ajoute-le d'abord à la liste)")
    amount = parse_amount(payload.get("amount"))
    if amount is None or abs(amount) > MAX_AMOUNT:
        raise OperationError(f"Solde invalide : {payload.get('amount')!r}")
    day = _day(payload.get("date") or today.isoformat())
    if day is None or day > today.isoformat() or day < "2000-01-01":
        raise OperationError("Date invalide (pas dans le futur)")
    append_points(sheet_id, [[day, match["name"], round(amount, 2), "manuel", today.isoformat()]])
    return view(sheet_id)
