"""
Fonds d'investissement cotés (décembre 2026). Les « investment trusts » de Londres (Scottish Mortgage, City of London...)
sont cotés comme des actions, mais leur « bénéfice » est la variation de valeur de leur portefeuille : un PER de 5 y veut
dire que la bourse a monté, pas que le fonds est bon marché. Ils ressortaient à 20/20, notés sur ce seul PER, et avec un
prix juste. Ni note ni prix juste pour eux, comme pour un ETF.

Yahoo les annonce « EQUITY », souvent sans industrie : on les reconnaît à leur présentation, à leur nom (« ... Ord »), et
pour ceux qui ne disent rien de tel, à une liste vérifiée à la main. Les gérants de fonds (BlackRock, Amundi, Man Group),
eux, sont de vraies entreprises.
"""

import re

# « closed-ended equity mutual fund », « is an investment trust », « is a fund of... »
_SUMMARY = re.compile(r"closed[- ]end|investment trust|\bis a fund\b|specializing in .{0,80}fund of funds", re.I)
_NAME = re.compile(r"\bOrd$|\b(investment trust|smaller companies trust|private equity trust|income fund|opportunity fund|"
                   r"investment company)\b|\bfund (limited|ltd)", re.I)
# Présentation absente ou qui ne dit pas « fonds » (fonds d'infrastructures, de capital-investissement...)
FUND_TICKERS = {"3IN.L", "BHMG.L", "CORD.L", "FEML.L", "FGEN.L", "GRP.IR", "HFEL.L", "HVPE.L", "INPP.L", "MNTN.L", "NBPE.L",
                "OCI.L", "PEY.L", "RTW.L", "SEQI.L", "SYNC.L", "TEM.L"}
# Foncières et gérants que ces règles prendraient pour des fonds
NOT_FUNDS = {"BBOX.L", "THRL.L", "PGHN.SW"}


def is_fund(ticker: str, name: str | None, industry: str | None, summary: str | None) -> bool:
    ticker = (ticker or "").upper()
    if ticker in FUND_TICKERS:
        return True
    # Une industrie précise (banque, foncière...) : une entreprise, même si sa présentation cite un « investment trust »
    if ticker in NOT_FUNDS or (industry and "asset management" not in industry.lower()):
        return False
    return bool(_NAME.search(name or "") or _SUMMARY.search((summary or "")[:600]))
