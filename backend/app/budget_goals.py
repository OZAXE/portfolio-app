"""
Objectifs du budget (novembre 2026, demande d'Enzo) : une part des revenus du mois pour les besoins, les envies et
l'épargne, plus des plafonds sur une ou plusieurs catégories, en % des revenus ou en euros (« Bouffe » : 300 € par mois pour les
courses et les restos).

Gardés dans l'onglet Réglages (clé `budget_goals`, JSON écrit en RAW), pour être les mêmes sur le téléphone et le PC,
comme les briefs lus. Plusieurs paliers datés : un palier vaut à partir de son mois et jusqu'au suivant. Exemple :
65 / 15 / 20 de décembre à mars (deux loyers à payer), puis 55 / 15 / 30 dès avril, une fois un des baux terminé. Les calculs (part réelle, dépassements) sont faits par le front d'après les opérations.

`kinds` range une catégorie, ou une sous-catégorie « Catégorie|Sous-catégorie », en besoin ou en envie ; ce qui n'y
est pas suit le classement par défaut du front (Logement, Courses, Transport, Voiture, Santé = besoins).
"""

import json
import re

from .notifications import get_setting, set_setting
from .operations import OperationError

GOALS_KEY = "budget_goals"
BLOCKS = ("needs", "wants", "save")
KIND_VALUES = ("besoin", "envie")
MAX_PHASES = 12
MAX_CAPS = 20
CAP_UNITS = ("pct", "eur")
MAX_CAP_EUR = 1_000_000
MAX_KINDS = 200
MAX_NAME = 120
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _pct(value, label: str) -> int:
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        raise OperationError(f"{label} : pourcentage invalide ({value!r})")
    if not 0 <= number <= 100:
        raise OperationError(f"{label} : le pourcentage doit être entre 0 et 100")
    return round(number)


def _name(value) -> str:
    name = " ".join(str(value or "").split())[:MAX_NAME]
    if not name:
        raise OperationError("Catégorie manquante")
    return name


def _cap(raw, start: str) -> dict:
    """Plafond d'une ou plusieurs catégories, en % des revenus ou en euros par mois. Exemple d'Enzo : « Bouffe »,
    300 € par mois pour Courses et Restaurant/Bar ensemble."""
    if not isinstance(raw, dict):
        raise OperationError(f"Palier de {start} : plafond invalide")
    cats = raw.get("cats") or []
    if not isinstance(cats, list) or not cats or len(cats) > MAX_CAPS:
        raise OperationError(f"Palier de {start} : choisis au moins une catégorie pour chaque plafond")
    cats = list(dict.fromkeys(_name(c) for c in cats))
    unit = raw.get("unit") or "pct"
    if unit not in CAP_UNITS:
        raise OperationError("Unité de plafond invalide (% ou €)")
    if unit == "pct":
        value = _pct(raw.get("value"), f"Plafond {cats[0]}")
    else:
        try:
            value = round(float(str(raw.get("value")).replace(",", ".").replace(" ", "")), 2)
        except ValueError:
            raise OperationError(f"Plafond {cats[0]} : montant invalide ({raw.get('value')!r})")
        if not 0 <= value <= MAX_CAP_EUR:
            raise OperationError(f"Plafond {cats[0]} : montant entre 0 et {MAX_CAP_EUR} €")
    label = " ".join(str(raw.get("label") or "").split())[:MAX_NAME] or " + ".join(cats)
    return {"label": label, "cats": cats, "value": value, "unit": unit}


def _phase(raw: dict) -> dict:
    start = str(raw.get("from") or "")
    if not MONTH.match(start):
        raise OperationError(f"Mois de départ invalide : {start!r} (format AAAA-MM)")
    phase = {"from": start, **{b: _pct(raw.get(b), b) for b in BLOCKS}}
    # 65 / 15 / 20 : la somme fait 100, sinon une part des revenus ne serait rangée nulle part
    if sum(phase[b] for b in BLOCKS) != 100:
        raise OperationError(f"Palier de {start} : besoins + envies + épargne doivent faire 100 %")
    caps = raw.get("caps") or []
    if not isinstance(caps, list) or len(caps) > MAX_CAPS:
        raise OperationError(f"Palier de {start} : {MAX_CAPS} plafonds au plus")
    phase["caps"] = [_cap(c, start) for c in caps]
    return phase


def clean_goals(payload: dict) -> dict:
    """Objectifs validés : paliers triés par mois (un seul par mois), plafonds et classement bornés."""
    phases = payload.get("phases") or []
    if not isinstance(phases, list) or len(phases) > MAX_PHASES:
        raise OperationError(f"{MAX_PHASES} paliers au plus")
    by_month = {}
    for raw in phases:
        if not isinstance(raw, dict):
            raise OperationError("Palier invalide")
        phase = _phase(raw)
        if phase["from"] in by_month:
            raise OperationError(f"Deux paliers commencent en {phase['from']}")
        by_month[phase["from"]] = phase
    kinds = payload.get("kinds") or {}
    if not isinstance(kinds, dict) or len(kinds) > MAX_KINDS:
        raise OperationError("Classement besoins / envies invalide")
    clean_kinds = {}
    for key, kind in kinds.items():
        if kind not in KIND_VALUES:
            raise OperationError(f"{key} : « besoin » ou « envie » attendu")
        clean_kinds[_name(key)] = kind
    return {"phases": [by_month[m] for m in sorted(by_month)], "kinds": clean_kinds}


def read_goals(sheet_id: str) -> dict | None:
    """Objectifs gardés, ou None (jamais fixés, ou valeur abîmée à la main dans le Sheet)."""
    text = get_setting(sheet_id, GOALS_KEY)
    if not text:
        return None
    try:
        return clean_goals(json.loads(text))
    except (ValueError, OperationError, AttributeError):
        return None


def save_goals(sheet_id: str, payload: dict) -> dict:
    goals = clean_goals(payload)
    set_setting(sheet_id, GOALS_KEY, json.dumps(goals, ensure_ascii=False, separators=(",", ":")) if goals["phases"] or goals["kinds"] else None)
    return goals
