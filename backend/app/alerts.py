"""
Alertes sur tes positions et ta watchlist, calculées à partir des résultats du
screener nocturne (screener.json) et des super investisseurs (superinvestors.json).

Deux familles :
- les événements, qui comparent le calcul de la nuit à celui de la veille
  (champs prev_* du screener) : ils ne se déclenchent qu'une fois, et ce sont
  eux qui partent en notification ;
- les opportunités, un état permanent (action surveillée actuellement sous-évaluée),
  affichées dans l'appli sans notification.

« Sous-évaluée » (novembre 2026) = verdict du prix juste (plusieurs méthodes recoupées, voir
valuation.blend_fair_value) ; avant, la seule marge de sécurité du DCF. Une fiche du screener sans
fair_value_verdict (aucune méthode exploitable) garde l'ancienne règle du DCF.

Fonctions pures : utilisées par l'API (/alerts) et par screener/notify.py.
"""

from .valuation import VERDICT_UNDER

UNDERVALUED_MARGIN = 20.0  # % de marge de sécurité à partir duquel une action est jugée sous-évaluée
BIG_DROP = -0.07  # baisse sur une séance
SPLIT_DROP = -0.4  # au-delà, le plus souvent une division d'actions (2 pour 1 = -50 %), que le cours brut ne corrige pas
SCORE_DROP = 3.0  # points de score qualité perdus

SUPERINVESTOR_MOVES = {
    "nouvelle": "a pris une nouvelle position dans",
    "renforcée": "a renforcé",
    "allégée": "a allégé",
    "vendue": "a vendu toute sa position dans",
}


def _undervalued(margin, reliable) -> bool:
    return bool(reliable) and margin is not None and margin >= UNDERVALUED_MARGIN


def _fair_under(verdict) -> bool:
    return verdict == VERDICT_UNDER


def compute_alerts(positions: set[str], watchlist: set[str], screener: dict, investors: dict | None) -> dict:
    """positions / watchlist : tickers au format Yahoo. Renvoie {"events": [...], "opportunities": [...]}."""
    followed = positions | watchlist
    stocks = {s["ticker"]: s for s in screener.get("stocks", []) if s["ticker"] in followed and not s.get("error")}
    events, opportunities = [], []

    def origin(ticker):
        return "position" if ticker in positions else "watchlist"

    for ticker, s in stocks.items():
        name = s.get("name") or ticker
        base = {"ticker": ticker, "name": name, "origin": origin(ticker)}

        if s.get("fair_value_verdict"):
            if _fair_under(s["fair_value_verdict"]):
                upside = s.get("fair_value_upside_pct") or 0
                opportunities.append({**base, "upside": upside, "margin": upside, "quality_score": s.get("quality_score")})
                # prev_fair_value_verdict absent la première nuit : pas d'alerte en rafale
                if "prev_fair_value_verdict" in s and not _fair_under(s["prev_fair_value_verdict"]):
                    events.append({**base, "type": "sous-évaluée",
                                   "message": f"{name} passe sous son prix juste (potentiel {upside:+.0f} %)"})
        elif _undervalued(s.get("margin_of_safety"), s.get("dcf_reliable")):
            opportunities.append({**base, "margin": s["margin_of_safety"], "quality_score": s.get("quality_score")})
            if "prev_margin_of_safety" in s and not _undervalued(s.get("prev_margin_of_safety"), s.get("prev_dcf_reliable")):
                events.append({**base, "type": "sous-évaluée",
                               "message": f"{name} passe sous sa valeur intrinsèque (marge de sécurité {s['margin_of_safety']:.0f} %)"})

        # Championne (quality.py) payée sous son PER habituel. Absent la veille : première nuit, pas de rafale
        if s.get("good_moment") and s.get("prev_good_moment") is False and not s.get("stale_since"):
            events.append({**base, "type": "bon moment",
                           "message": f"{name}, une championne, passe sous son PER habituel "
                                      f"({s['pe']:.0f} contre {s['hist_pe_median']:.0f})"})

        price, prev_price = s.get("price"), s.get("prev_price")
        if price and prev_price:
            move = price / prev_price - 1
            if move <= BIG_DROP:
                doubt = " (division d'actions possible, à vérifier)" if move <= SPLIT_DROP else ""
                events.append({**base, "type": "baisse",
                               "message": f"{name} recule de {abs(move) * 100:.1f} % sur la dernière séance{doubt}"})

        score, prev_score = s.get("quality_score"), s.get("prev_quality_score")
        # Formule de la note changée dans la nuit (score_version) : l'écart ne dit rien de l'entreprise
        same_formula = s.get("score_version") == s.get("prev_score_version")
        if same_formula and score is not None and prev_score is not None and prev_score - score >= SCORE_DROP:
            events.append({**base, "type": "score",
                           "message": f"Score qualité de {name} en baisse : {prev_score:.1f} → {score:.1f} / 20"})

        # prev_dividend_cut absent la première nuit : pas d'alerte en rafale sur l'historique existant
        if s.get("dividend_cut") and "prev_dividend_cut" in s and not s["prev_dividend_cut"]:
            events.append({**base, "type": "dividende",
                           "message": f"{name} a baissé son dividende de plus de 10 % sur la dernière année"})

    for fund in (investors or {}).get("funds", []):
        if not fund.get("new_filing"):
            continue
        moves = [(p["ticker"], p["name"], p["change"], p.get("change_pct")) for p in fund["positions"]]
        moves += [(p["ticker"], p["name"], "vendue", None) for p in fund.get("sold", [])]
        for ticker, name, change, pct in moves:
            if ticker not in followed or change not in SUPERINVESTOR_MOVES:
                continue
            detail = f" ({pct * 100:+.0f} % d'actions)" if pct is not None and change in ("renforcée", "allégée") else ""
            events.append({"ticker": ticker, "name": name, "origin": origin(ticker), "type": "super investisseur",
                           "message": f"{fund['manager']} {SUPERINVESTOR_MOVES[change]} {name}{detail}"})

    opportunities.sort(key=lambda o: -o["margin"])
    return {"events": events, "opportunities": opportunities}
