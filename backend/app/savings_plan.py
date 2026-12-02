"""
Plan d'épargne du budget (décembre 2026, demande d'Enzo) : l'objectif Épargne du budget est scindé en deux, une part
pour le livret (matelas de sécurité) et une part pour l'investissement, avec un test de résistance.

Gardé dans l'onglet Réglages (clé `savings_plan`, JSON écrit en RAW), comme les objectifs du budget (budget_goals.py) :
le même sur le téléphone et le PC. Séparé des objectifs parce qu'il mélange ce qu'Enzo vise (répartition, cible du
matelas) et ce qu'il simule (test de résistance) ; les calculs (mois couverts, date d'atteinte) sont faits par le front.

- `phases` : part du livret à partir d'un mois (70 % par défaut, le reste en investissement), comme les paliers des
  objectifs ; `after_cushion` : part du livret une fois le matelas atteint (0 = tout en investissement, None = garder
  la part du palier). Exemple d'Enzo : 70/30 jusqu'au matelas, puis 0/100.
- `cushion_months` : cible du matelas en mois de besoins (2 ou 3 pour Enzo, de 1 à 12 acceptés).
- `excluded` : mois écartés de la moyenne des besoins (octobre 2026 : caution et frais d'agence).
- `needs_override` : besoins mensuels fixés à la main (None = moyenne des mois de référence). Ajouté le 01/12/2026 :
  les 3 derniers mois d'Enzo (août à octobre, emménagement à Paris) donnaient 3 087 € de besoins pour ~1 600 € réels.
- `needs_override_from` : mois où ces besoins ont été fixés (le front le met à jour quand le montant change). Un changement
  daté qui commence après ce mois s'applique toujours ; avant ou ce mois-là, il est censé être déjà dans le montant. Sans
  ça, le −290 € d'avril 2027 disparaissait dès qu'avril entrait dans les mois de référence, alors que les 1 600 € fixés à
  la main comptaient encore les deux loyers (02/12/2026).
- `stress` : besoins ajoutés chaque mois (fin de la prise en charge par les parents : ~138 €), interrupteur qui retire
  un revenu (380 € de virement des parents) ; `changes` : ajustements datés des besoins ou des revenus (−290 € de besoins
  dès avril 2027, fin d'un des deux loyers).
- `order_min` : minimum par ordre d'ETF chez le courtier (200 € d'après Enzo) : sous ce montant par mois, le front
  propose de cumuler plusieurs mois.
- `meal_vouchers` : dépenses alimentaires payées en tickets resto, par mois, purement informatives (affichées à côté
  du plafond Courses, jamais dans les revenus, les besoins ou l'épargne).
"""

import json
import math
import re

from .notifications import get_setting, set_setting
from .operations import OperationError

PLAN_KEY = "savings_plan"
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
MAX_PHASES = 12
MAX_CHANGES = 20
MAX_EXCLUDED = 60
MAX_VOUCHER_MONTHS = 120
MAX_AMOUNT = 100_000
MAX_LABEL = 80
CHANGE_TARGETS = ("needs", "revenue")

DEFAULT_PLAN = {
    "phases": [{"from": "2000-01", "livret": 70}],
    "after_cushion": 0,
    "cushion_months": 3,
    "excluded": [],
    "stress": {"extra_needs": 0, "drop_income": False, "income_amount": 0},
    "changes": [],
    "order_min": 200,
    "meal_vouchers": {},
    "needs_override": None,
    "needs_override_from": None,
}


# Valeurs de départ propres à Enzo (administrateur) : un revenu de 380 € qui peut disparaître, la fin d'un des deux loyers
# en avril 2027. Depuis que le budget est ouvert aux amis (décembre 2026), les autres partent d'un plan neutre.
OWNER_DEFAULTS = {
    "stress": {"extra_needs": 0, "drop_income": False, "income_amount": 380},
    "changes": [{"from": "2027-04", "target": "needs", "amount": -290, "label": "Fin d'un loyer"}],
}


def default_plan(owner: bool = False) -> dict:
    return json.loads(json.dumps({**DEFAULT_PLAN, **(OWNER_DEFAULTS if owner else {})}))


def _number(value, label: str, low: float, high: float) -> float:
    try:
        number = float(str(value).replace(",", ".").replace(" ", "").replace(" ", "").replace("\xa0", ""))
    except ValueError:
        raise OperationError(f"{label} : nombre invalide ({value!r})")
    if not math.isfinite(number) or not low <= number <= high:
        raise OperationError(f"{label} : doit être entre {low:g} et {high:g}")
    return round(number, 2)


def _month(value, label: str) -> str:
    text = str(value or "")
    if not MONTH.match(text):
        raise OperationError(f"{label} : mois invalide {text!r} (format AAAA-MM)")
    return text


def _pct(value, label: str) -> int:
    return round(_number(value, label, 0, 100))


def _phases(raw) -> list[dict]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_PHASES:
        raise OperationError(f"Répartition livret / investissement : de 1 à {MAX_PHASES} paliers")
    by_month = {}
    for phase in raw:
        if not isinstance(phase, dict):
            raise OperationError("Palier de répartition invalide")
        start = _month(phase.get("from"), "Palier de répartition")
        if start in by_month:
            raise OperationError(f"Deux paliers de répartition commencent en {start}")
        by_month[start] = {"from": start, "livret": _pct(phase.get("livret"), f"Part du livret ({start})")}
    return [by_month[m] for m in sorted(by_month)]


def _change(raw) -> dict:
    if not isinstance(raw, dict):
        raise OperationError("Ajustement invalide")
    start = _month(raw.get("from"), "Ajustement")
    target = raw.get("target") or "needs"
    if target not in CHANGE_TARGETS:
        raise OperationError("Ajustement : sur les besoins ou sur les revenus")
    amount = _number(raw.get("amount"), f"Ajustement de {start}", -MAX_AMOUNT, MAX_AMOUNT)
    label = " ".join(str(raw.get("label") or "").split())[:MAX_LABEL]
    return {"from": start, "target": target, "amount": amount, "label": label}


def _vouchers(raw) -> dict:
    if not isinstance(raw, dict) or len(raw) > MAX_VOUCHER_MONTHS:
        raise OperationError("Tickets resto : saisie invalide")
    out = {}
    for month, amount in raw.items():
        month = _month(month, "Tickets resto")
        if amount in (None, ""):
            continue  # case vidée : le mois n'a plus de montant
        value = _number(amount, f"Tickets resto de {month}", 0, MAX_AMOUNT)
        if value > 0:
            out[month] = value
    return dict(sorted(out.items()))


def clean_plan(payload: dict, owner: bool = False) -> dict:
    """Plan validé et complété par les valeurs par défaut (un champ absent garde sa valeur par défaut)."""
    if not isinstance(payload, dict):
        raise OperationError("Plan d'épargne invalide")
    plan = default_plan(owner)
    if "phases" in payload:
        plan["phases"] = _phases(payload["phases"])
    if "after_cushion" in payload:
        after = payload["after_cushion"]
        plan["after_cushion"] = None if after in (None, "") else _pct(after, "Part du livret après le matelas")
    if "cushion_months" in payload:
        plan["cushion_months"] = _number(payload["cushion_months"], "Cible du matelas (mois)", 1, 12)
    if "excluded" in payload:
        excluded = payload["excluded"] or []
        if not isinstance(excluded, list) or len(excluded) > MAX_EXCLUDED:
            raise OperationError("Mois exclus invalides")
        plan["excluded"] = sorted({_month(m, "Mois exclu") for m in excluded})
    if "stress" in payload:
        stress = payload["stress"] or {}
        if not isinstance(stress, dict):
            raise OperationError("Test de résistance invalide")
        plan["stress"] = {
            "extra_needs": _number(stress.get("extra_needs") or 0, "Besoins en plus", 0, MAX_AMOUNT),
            "drop_income": bool(stress.get("drop_income")),
            "income_amount": _number(stress.get("income_amount", plan["stress"]["income_amount"]) or 0, "Revenu retiré", 0, MAX_AMOUNT),
        }
    if "changes" in payload:
        changes = payload["changes"] or []
        if not isinstance(changes, list) or len(changes) > MAX_CHANGES:
            raise OperationError(f"{MAX_CHANGES} ajustements au plus")
        plan["changes"] = sorted((_change(c) for c in changes), key=lambda c: c["from"])
    if "order_min" in payload:
        plan["order_min"] = _number(payload["order_min"] or 0, "Minimum par ordre", 0, MAX_AMOUNT)
    if "meal_vouchers" in payload:
        plan["meal_vouchers"] = _vouchers(payload["meal_vouchers"] or {})
    if "needs_override" in payload:
        value = payload["needs_override"]
        plan["needs_override"] = None if value in (None, "", 0) else _number(value, "Besoins mensuels", 1, MAX_AMOUNT)
    if "needs_override_from" in payload:
        start = payload["needs_override_from"]
        plan["needs_override_from"] = None if start in (None, "") else _month(start, "Besoins fixés à la main")
    if plan["needs_override"] is None:
        plan["needs_override_from"] = None
    return plan


def read_plan(sheet_id: str, owner: bool = False) -> dict:
    """Plan gardé, ou le plan par défaut (jamais réglé, ou valeur abîmée à la main dans le Sheet)."""
    text = get_setting(sheet_id, PLAN_KEY)
    if text:
        try:
            return {**clean_plan(json.loads(text), owner), "saved": True}
        except (ValueError, OperationError, AttributeError, TypeError):
            pass
    return {**clean_plan({}, owner), "saved": False}


def save_plan(sheet_id: str, payload: dict, owner: bool = False) -> dict:
    """Enregistre les champs envoyés par-dessus le plan gardé (le front peut n'envoyer que les tickets resto du mois)."""
    current = read_plan(sheet_id, owner)
    current.pop("saved", None)
    patch = {k: v for k, v in (payload or {}).items() if k in DEFAULT_PLAN}
    if "meal_vouchers" in patch and isinstance(patch["meal_vouchers"], dict) and payload.get("merge_vouchers"):
        patch["meal_vouchers"] = {**current["meal_vouchers"], **patch["meal_vouchers"]}
    plan = clean_plan({**current, **patch}, owner)
    set_setting(sheet_id, PLAN_KEY, json.dumps(plan, ensure_ascii=False, separators=(",", ":")))
    return {**plan, "saved": True}
