"""
Éligibilité au PEA de chaque action du screener (décembre 2026, demande d'Enzo).

Ce qui compte pour le PEA, c'est le **siège** de la société (Union européenne, plus Norvège, Islande et Liechtenstein,
pays de l'EEE liés à la France par une convention d'assistance fiscale) et le fait qu'elle paie l'impôt sur les sociétés
au taux normal. La place de cotation ne dit rien : Aegon est cotée à Amsterdam mais a déménagé aux Bermudes en 2023
(plus éligible), Unilever et RELX y sont cotées mais sont britanniques, ArcelorMittal est luxembourgeoise.

Le siège est lu dans les deux premières lettres du code ISIN (pays d'émission, qui suit le siège : BMG0112X1056 pour
Aegon, JE00B4T3BW64 pour Glencore), retrouvé dans isin_tickers.json (conversions du STOXX 600 par build_universe.py).
Sans ISIN connu : liste SEATS vérifiée à la main, sinon le pays de cotation.

Foncières cotées (SIIC françaises comme Gecina ou Klépierre, et leurs équivalents REIT, SOCIMI, SIR) : exonérées d'impôt
sur les sociétés sur l'essentiel de leurs revenus, donc hors PEA, reconnues à l'industrie Yahoo « REIT - ... ».

Indicatif : le courtier a le dernier mot (il peut aussi refuser une valeur éligible qu'il ne sait pas coter).
"""

import json
import re
from pathlib import Path

ISIN_FILE = Path(__file__).with_name("isin_tickers.json")
NORDIC_SUFFIXES = (".ST", ".CO", ".HE", ".OL")

# Pays où le siège permet le PEA (libellés de l'appli)
PEA_COUNTRIES = {
    "France", "Allemagne", "Autriche", "Belgique", "Bulgarie", "Chypre", "Croatie", "Danemark", "Espagne", "Estonie",
    "Finlande", "Grèce", "Hongrie", "Irlande", "Italie", "Lettonie", "Lituanie", "Luxembourg", "Malte", "Pays-Bas",
    "Pologne", "Portugal", "Roumanie", "Slovaquie", "Slovénie", "Suède", "Tchéquie",
    "Norvège", "Islande", "Liechtenstein",
}

# Préfixe ISIN -> pays du siège
ISIN_COUNTRY = {
    "FR": "France", "DE": "Allemagne", "AT": "Autriche", "BE": "Belgique", "BG": "Bulgarie", "CY": "Chypre",
    "HR": "Croatie", "DK": "Danemark", "ES": "Espagne", "EE": "Estonie", "FI": "Finlande", "GR": "Grèce",
    "HU": "Hongrie", "IE": "Irlande", "IT": "Italie", "LV": "Lettonie", "LT": "Lituanie", "LU": "Luxembourg",
    "MT": "Malte", "NL": "Pays-Bas", "PL": "Pologne", "PT": "Portugal", "RO": "Roumanie", "SK": "Slovaquie",
    "SI": "Slovénie", "SE": "Suède", "CZ": "Tchéquie", "NO": "Norvège", "IS": "Islande", "LI": "Liechtenstein",
    "GB": "Royaume-Uni", "CH": "Suisse", "JE": "Jersey", "GG": "Guernesey", "IM": "île de Man", "BM": "Bermudes",
    "KY": "îles Caïmans", "IL": "Israël", "US": "États-Unis", "CA": "Canada", "SG": "Singapour",
}

# « siège au Royaume-Uni », « siège à Jersey » (en par défaut : en Suisse, en Israël)
SEAT_PREPOSITION = {
    "Royaume-Uni": "au ", "Canada": "au ", "Japon": "au ", "Jersey": "à ", "Guernesey": "à ", "Singapour": "à ",
    "Hong Kong": "à ", "Taïwan": "à ", "île de Man": "sur l'", "Bermudes": "aux ", "îles Caïmans": "aux ",
    "États-Unis": "aux ",
}

# Sièges vérifiés à la main pour les actions sans ISIN connu dont le siège n'est pas le pays de cotation
SEATS = {
    "ABB.ST": "Suisse",          # ABB Ltd, Zurich
    "AZN.ST": "Royaume-Uni",     # AstraZeneca plc
    "REN.AS": "Royaume-Uni",     # RELX plc
    "UNA.AS": "Royaume-Uni",     # Unilever plc depuis 2020
    "HMSO.IR": "Royaume-Uni",    # Hammerson plc
    "DSFIR.AS": "Suisse",        # DSM-Firmenich AG (ISIN CH1216478797)
    "HAFNI.OL": "Bermudes",      # Hafnia Limited
    "BWLPG.OL": "Singapour",     # BW LPG, redomiciliée en 2023
    "MTS.MC": "Luxembourg",      # ArcelorMittal
    "TEN.MI": "Luxembourg",      # Tenaris
    "APAM.BR": "Luxembourg",     # Aperam
    "IAG.MC": "Espagne",         # International Airlines Group, S.A. (Madrid)
    "ARGX.BR": "Pays-Bas",       # argenx SE
    "FER.MC": "Pays-Bas",        # Ferrovial SE depuis 2023
    "IVG.MI": "Pays-Bas",        # Iveco Group N.V.
    "ENX.PA": "Pays-Bas",        # Euronext N.V.
    "ERF.PA": "Luxembourg",      # Eurofins Scientific SE (ISIN en FR, siège au Luxembourg)
    "SESG.PA": "Luxembourg",     # SES S.A.
}


def _yahoo(bloomberg: str, suffix: str) -> str:
    return bloomberg.rstrip("/").replace("/", "-").replace(" ", "-") + suffix


def load_isins(path: Path = ISIN_FILE) -> dict[str, str]:
    """ticker Yahoo -> ISIN. Les actions nordiques ont deux écritures (« VOLVB » chez Bloomberg, « VOLV-B » chez
    Yahoo) : les deux sont rangées."""
    if not path.exists():
        return {}
    by_ticker = {}
    for isin, (ticker, suffix, _country) in json.loads(path.read_text(encoding="utf-8")).items():
        symbol = _yahoo(ticker, suffix)
        by_ticker[symbol] = isin
        if suffix in NORDIC_SUFFIXES and "-" not in ticker and len(ticker) > 1:
            by_ticker[f"{ticker[:-1]}-{ticker[-1]}{suffix}"] = isin
    return by_ticker


def seat_of(ticker: str, listing_country: str | None, isins: dict[str, str]) -> str | None:
    if ticker in SEATS:
        return SEATS[ticker]
    isin = isins.get(ticker)
    if isin and isin[:2] in ISIN_COUNTRY:
        return ISIN_COUNTRY[isin[:2]]
    return listing_country or None


def is_property_trust(industry: str | None) -> bool:
    """« REIT - Diversified », « REIT—Retail » : foncière au régime SIIC / REIT."""
    return bool(industry) and re.match(r"REIT\b", industry.strip(), re.I) is not None


def pea_fields(ticker: str, listing_country: str | None, industry: str | None, isins: dict[str, str]) -> dict:
    """{"pea": True / False, "seat": pays du siège, "pea_note": raison d'un refus qui ne se voit pas}."""
    seat = seat_of(ticker, listing_country, isins)
    if seat not in PEA_COUNTRIES:
        note = f"siège {SEAT_PREPOSITION.get(seat, 'en ')}{seat}" if seat else "siège hors de l'Union européenne"
        return {"pea": False, "seat": seat, "pea_note": note}
    if is_property_trust(industry):
        return {"pea": False, "seat": seat, "pea_note": "foncière exonérée d'impôt sur les sociétés (SIIC, REIT)"}
    return {"pea": True, "seat": seat}


def mark_pea(record: dict, entry: dict, isins: dict[str, str]) -> None:
    """Range l'éligibilité dans la fiche du screener, chaque nuit pour toutes les actions (y compris celles qui ne
    sont pas réanalysées cette nuit) : une correction de SEATS s'applique dès le lendemain."""
    for key in ("pea", "seat", "pea_note"):
        record.pop(key, None)
    record.update(pea_fields(entry["ticker"], entry.get("country") or record.get("country"),
                             record.get("industry"), isins))
