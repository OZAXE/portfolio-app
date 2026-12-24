"""
Note de qualité et note de prix, chacune sur 20 (décembre 2026, demande d'Enzo).

Avant, une seule note mélangeait les deux : le PER en faisait partie, donc une excellente entreprise chère (Visa 13,5)
passait derrière une moyenne bon marché (Société Générale 16). Désormais :
- la qualité ne regarde que l'entreprise : rentabilité du capital, marge, croissance, dette ;
- le prix ne regarde que ce qu'on la paie : PER face au secteur, PER face à son propre passé, cash-flow libre, et
  cours / valeur comptable pour une banque.

Chaque critère vaut 0 à 5 points, interpolés entre les paliers de sa famille de secteurs (sectors.py) : avant, un ROE qui
passait de 12,1 à 11,9 % faisait perdre 1,5 point d'un coup, et 134 actions étaient ex æquo à 20/20.
Un critère sans donnée n'est plus ignoré en silence : sous le minimum de critères, pas de note.
"""

from statistics import median

from .sectors import ScoreProfile, is_balance_sheet_business

# Change quand la formule change : les alertes ne comparent pas deux notes de versions différentes
SCORE_VERSION = 2
LEVELS = (5.0, 3.5, 2.0)
MIN_PRICE_CRITERIA = 2
MIN_PB = 0.1  # Berkshire B à 0,001 chez Yahoo : donnée fausse, pas une affaire

REVENUE_GROWTH = (0.12, 0.06, 0.01)
EPS_GROWTH = (0.15, 0.08, 0.01)
BANK_MEDIAN_ROE_YEARS = 3
# PER actuel / PER médian de l'action : 0,75 = 25 % moins chère que d'habitude
PE_VS_PAST = (0.75, 1.0, 1.3)
FCF_YIELD = (0.08, 0.05, 0.025)


def points(value: float, tiers: tuple[float, float, float], higher_is_better: bool = True) -> float:
    """5 points au premier palier, 3,5 au deuxième, 2 au troisième, en ligne droite entre deux ; sous le troisième,
    de 2 à 0 sur la même largeur que l'écart entre les deux derniers. Ex. ROIC à 17,3 % avec (25, 14, 7) : 3,5 +
    1,5 x (17,3 - 14) / (25 - 14) = 3,95, arrondi à 4."""
    if not higher_is_better:
        value, tiers = -value, tuple(-t for t in tiers)
    top, middle, low = tiers
    if value >= top:
        return LEVELS[0]
    if value >= middle:
        result = 3.5 + 1.5 * (value - middle) / (top - middle)
    elif value >= low:
        result = 2 + 1.5 * (value - low) / (middle - low)
    else:
        result = max(0.0, 2 * (1 - (low - value) / (middle - low)))
    return round(result, 1)


def _criterion(key: str, value: float | None, tiers, higher: bool = True) -> dict | None:
    if value is None or tiers is None:
        return None
    return {"key": key, "points": points(value, tiers, higher), "value": round(value, 4), "tiers": list(tiers)}


def _growth(revenue_cagr: float | None, eps_cagr: float | None) -> dict | None:
    """Moyenne des points du chiffre d'affaires et du bénéfice par action (un seul connu : celui-là). Le chiffre
    d'affaires seul trompe : celui d'Air Liquide recule depuis 2022 (prix de l'énergie refacturés), pas son bénéfice."""
    parts = [points(v, tiers) for v, tiers in ((revenue_cagr, REVENUE_GROWTH), (eps_cagr, EPS_GROWTH)) if v is not None]
    if not parts:
        return None
    return {"key": "growth", "points": round(sum(parts) / len(parts), 1), "value": None, "tiers": None,
            "revenue": revenue_cagr, "eps": eps_cagr}


def quality_criteria(m: dict, profile: ScoreProfile, bank: bool) -> tuple[list[dict], list[str]]:
    """Critères notés et critères attendus mais sans donnée. m : roe, roe_median, roic, roic_median, operating_margin,
    revenue_cagr, eps_cagr, net_debt_ebitda, debt_to_equity (fractions, dette / fonds propres en %)."""
    growth = _growth(m.get("revenue_cagr"), m.get("eps_cagr"))
    if bank:
        expected = {"roe": _criterion("roe", m.get("roe"), profile.roe),
                    "roe_median": _criterion("roe_median", m.get("roe_median"), profile.roe), "growth": growth}
    else:
        # ROIC sur la durée d'abord ; ROE seulement sans comptes archivés (la dette le gonfle)
        roic = m.get("roic_median") if m.get("roic_median") is not None else m.get("roic")
        capital = _criterion("roic", roic, profile.roic) or _criterion("roe", m.get("roe"), profile.roe)
        debt = (_criterion("net_debt", m.get("net_debt_ebitda"), profile.net_debt, False)
                or _criterion("debt_equity", m.get("debt_to_equity"), profile.debt_to_equity, False))
        expected = {"roic": capital, "margin": _criterion("margin", m.get("operating_margin"), profile.operating_margin),
                    "growth": growth, "net_debt": debt}
    return [c for c in expected.values() if c], [k for k, c in expected.items() if not c]


def score_of(criteria: list[dict]) -> float:
    return round(sum(c["points"] for c in criteria) / (len(criteria) * 5) * 20, 1)


def quality_score(m: dict, profile: ScoreProfile, bank: bool) -> tuple[float | None, list[dict], list[str]]:
    """(note, critères, critères manquants). Pas de note sans la rentabilité du capital, ni sous 3 critères sur 4
    (2 sur 3 pour une banque)."""
    criteria, missing = quality_criteria(m, profile, bank)
    enough = len(criteria) >= (2 if bank else 3) and any(c["key"] in ("roic", "roe") for c in criteria)
    return (score_of(criteria) if enough else None), criteria, missing


def price_score(m: dict, profile: ScoreProfile, bank: bool) -> tuple[float | None, list[dict]]:
    """Note de prix : haute = bon marché. m : pe, hist_pe_median, fcf_yield, pb. Pas de note sous 2 critères."""
    pe, past, pb = m.get("pe"), m.get("hist_pe_median"), m.get("pb")
    pe = pe if pe and pe > 0 else None
    criteria = [
        _criterion("pe", pe, profile.pe, False),
        _criterion("pe_past", pe / past if pe and past else None, PE_VS_PAST, False),
        _criterion("pb", pb if pb and pb >= MIN_PB else None, profile.price_to_book, False) if bank
        else _criterion("fcf", m.get("fcf_yield"), FCF_YIELD),
    ]
    criteria = [c for c in criteria if c]
    return (score_of(criteria) if len(criteria) >= MIN_PRICE_CRITERIA else None), criteria


def median_roe(years: list[dict] | None) -> float | None:
    """ROE médian des 5 derniers exercices (au moins 3) : une banque qui gagne beaucoup une seule année ne passe pas."""
    values = [y["roe"] for y in sorted(years or [], key=lambda y: y["year"]) if y.get("roe") is not None][-5:]
    return round(median(values), 4) if len(values) >= BANK_MEDIAN_ROE_YEARS else None


def yearly_quality(years: list[dict] | None, industry: str | None) -> list[list]:
    """[année, marge opérationnelle, ROIC, ROE] des 10 derniers exercices, pour montrer dans la fiche si la qualité
    tient dans le temps (4 exercices seulement hors États-Unis pour l'instant : Yahoo n'en donne pas plus)."""
    from .metrics import roic

    bank = is_balance_sheet_business(industry)
    short = lambda x: round(x, 3) if x is not None and abs(x) < 5 else None
    rows = [[y["year"], None if bank else short(y.get("operating_margin")), None if bank else short(roic(y)), short(y.get("roe"))]
            for y in sorted(years or [], key=lambda y: y["year"])]
    return [r for r in rows if any(v is not None for v in r[1:])][-10:]


# « Championnes » : ce qui fait la valeur d'une action gardée 10 ans. Seuils volontairement exigeants (moins d'une action sur 10)
CHAMPION_ROIC, CHAMPION_GROWTH, CHAMPION_NET_DEBT = 0.15, 0.05, 2.0
GOOD_MOMENT_ENTRY = 0.95  # 5 % sous son PER habituel pour entrer, retour au-dessus pour sortir : pas d'alerte à chaque aller-retour


def is_champion(r: dict) -> bool:
    """Fiche du screener : capital très rentable sur la durée, ventes et bénéfice par action en hausse, peu de dette."""
    at_least = lambda key, floor: r.get(key) is not None and r[key] >= floor
    return (not r.get("fund") and r.get("quality_score") is not None and at_least("roic_median", CHAMPION_ROIC)
            and at_least("revenue_cagr", CHAMPION_GROWTH) and at_least("eps_cagr", CHAMPION_GROWTH)
            and r.get("net_debt_ebitda") is not None and r["net_debt_ebitda"] < CHAMPION_NET_DEBT)


def is_good_moment(r: dict, before: bool | None) -> bool:
    """Championne payée moins cher que d'habitude : PER sous son PER médian. before : réponse de la veille."""
    pe, past = r.get("pe"), r.get("hist_pe_median")
    if not is_champion(r) or not pe or pe <= 0 or not past:
        return False
    return pe / past <= (1.0 if before else GOOD_MOMENT_ENTRY)
