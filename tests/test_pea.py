"""Éligibilité au PEA des actions du screener (screener/pea.py) et retouches de l'univers (build_universe.curate)."""

import json

import build_universe
import pea


def _isins(tmp_path, mapping):
    path = tmp_path / "isin_tickers.json"
    path.write_text(json.dumps(mapping), encoding="utf-8")
    return pea.load_isins(path)


def test_siege_lu_dans_l_isin_et_pas_dans_la_place_de_cotation(tmp_path):
    # Aegon est cotée à Amsterdam mais son ISIN commence par BM (Bermudes depuis 2023) : hors PEA.
    # ArcelorMittal, cotée à Amsterdam, est luxembourgeoise (LU) : éligible.
    isins = _isins(tmp_path, {"BMG0112X1056": ["AGN", ".AS", "Pays-Bas"], "LU1598757687": ["MT", ".AS", "Pays-Bas"]})
    assert pea.pea_fields("AGN.AS", "Pays-Bas", "Insurance - Diversified", isins) == {
        "pea": False, "seat": "Bermudes", "pea_note": "siège aux Bermudes"}
    assert pea.pea_fields("MT.AS", "Pays-Bas", "Steel", isins) == {"pea": True, "seat": "Luxembourg"}


def test_actions_nordiques_retrouvees_sous_les_deux_ecritures(tmp_path):
    # Bloomberg écrit « VOLVB », Yahoo « VOLV-B »
    isins = _isins(tmp_path, {"SE0000115446": ["VOLVB", ".ST", "Suède"]})
    assert isins["VOLV-B.ST"] == "SE0000115446"


def test_sans_isin_liste_a_la_main_puis_pays_de_cotation():
    # Unilever cotée à Amsterdam : plc britannique (SEATS) ; Kering sans ISIN connu : France, éligible
    assert pea.pea_fields("UNA.AS", "Pays-Bas", None, {})["pea_note"] == "siège au Royaume-Uni"
    assert pea.pea_fields("KER.PA", "France", "Luxury Goods", {}) == {"pea": True, "seat": "France"}
    assert pea.pea_fields("AAPL", "États-Unis", None, {})["pea_note"] == "siège aux États-Unis"
    assert pea.pea_fields("NESN.SW", "Suisse", None, {})["pea_note"] == "siège en Suisse"
    assert pea.pea_fields("X.TO", "", None, {})["pea_note"] == "siège hors de l'Union européenne"


def test_fonciere_siic_hors_pea():
    # Gecina : siège en France mais exonérée d'impôt sur les sociétés (SIIC)
    assert pea.pea_fields("GFC.PA", "France", "REIT - Office", {}) == {
        "pea": False, "seat": "France", "pea_note": "foncière exonérée d'impôt sur les sociétés (SIIC, REIT)"}
    assert pea.pea_fields("VNA.DE", "Allemagne", "Real Estate Services", {})["pea"] is True  # Vonovia : pas une SIIC


def test_marque_chaque_nuit_et_remplace_l_ancienne_valeur():
    # Une fiche gardée de la veille avec une ancienne raison : recalculée d'après l'univers
    record = {"ticker": "KER.PA", "pea": False, "pea_note": "ancienne", "industry": "Luxury Goods"}
    pea.mark_pea(record, {"ticker": "KER.PA", "country": "France"}, {})
    assert record == {"ticker": "KER.PA", "industry": "Luxury Goods", "pea": True, "seat": "France"}


def test_retouches_doublons_lignes_mortes_et_moyennes_valeurs():
    universe = {
        "STLAP.PA": {"ticker": "STLAP.PA", "name": "Stellantis", "indices": ["CAC 40"]},
        "STLAM.MI": {"ticker": "STLAM.MI", "name": "Stellantis", "indices": ["FTSE MIB"]},
        "nan.SW": {"ticker": "nan.SW", "name": "", "indices": ["SMI"]},
        "EO.PA": {"ticker": "EO.PA", "name": "Faurecia", "indices": ["CAC Next 20"]},
    }
    out = build_universe.curate(universe)
    assert "STLAM.MI" not in out and out["STLAP.PA"]["indices"] == ["CAC 40", "FTSE MIB"]
    assert "nan.SW" not in out
    # Forvia : l'ancien code (EO.PA) ne répond plus chez Yahoo, l'action continue sous le nouveau
    assert "EO.PA" not in out and out["FRVIA.PA"]["name"] == "Forvia" and out["FRVIA.PA"]["indices"] == ["CAC Next 20"]
    assert out["LSS.PA"] == {"ticker": "LSS.PA", "name": "Lectra", "sector": None, "region": "Europe",
                             "country": "France", "indices": [build_universe.EXTRA_LABEL]}


def test_univers_sans_doublon_et_toutes_les_moyennes_valeurs_presentes():
    rows = build_universe.curate_existing()
    tickers = [r["ticker"] for r in rows]
    assert len(tickers) == len(set(tickers))
    assert not (set(build_universe.DUPLICATES) | set(build_universe.MOVED) | build_universe.REMOVED) & set(tickers)
    assert {t for rows_ in build_universe.EXTRA.values() for t, _ in rows_} <= set(tickers)
