"""
Catégorisation des relevés du compte courant (novembre 2026, demande d'Enzo : ne plus passer par son PC).

Portage de update_suivi.py (son script Windows) : lecture d'un export Excel du Crédit Agricole, clé tirée du
libellé, règles exactes apprises puis motifs (expressions régulières), dédoublonnage. Fonctions pures : la lecture
de Drive et l'écriture dans le Sheet sont dans budget_import.py.

Les règles ne sont jamais dans le dépôt (public) : elles citent ses commerçants et les noms de ses proches. Elles
vivent dans l'onglet « Règles budget » de son Sheet, une ligne par règle :
- exacte : la clé du libellé (extract_key) doit être identique au motif (« boulangerie du port ») ;
- motif : expression régulière cherchée dans le libellé brut, sans tenir compte des majuscules (« SUPERMARCHE »).
Les règles exactes passent d'abord, puis les motifs dans l'ordre de l'onglet (le premier qui correspond gagne :
« AIRE DU LAC » est avant la règle des péages, sinon un café sur l'aire serait compté comme un péage).

Différence voulue avec update_suivi.py : la clé ne garde plus la date de fin de libellé. Avant, la règle apprise
« boulangerie du port 23/12 » ne reconnaissait que le paiement du 23 décembre ; « boulangerie du port » reconnaît
tous les mois.
"""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from itertools import islice

# Préfixes de type d'opération du CA, du plus long au plus court (« Prélèvement carte » avant « Prélèvement »)
TYPES = sorted(["Virement en votre faveur", "Virement émis", "Annul. opé. débitrices", "Prélèvement carte",
                "Prélèvement", "Paiement par carte", "Cotisation", "Remboursement emprunt", "Intérêts créditeurs",
                "Avoir", "Remise de chèque", "Retrait", "Paiement de coupons"], key=len, reverse=True)
DATE_RE = re.compile(r"\d{1,2}[-/]\d{1,2}([-/]\d{2,4})?")
TRAILING_DATE = re.compile(r"\s+\d{1,2}/\d{1,2}$")  # « boulangerie du port 23/12 » -> « boulangerie du port »
DATE_FORMATS = ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y/%m/%d")

# Onglets d'outputs.xlsx -> catégorie affichée dans l'appli (envoyer_budget.py faisait la même conversion)
DISPLAY = {"Restaurant-Bar": "Restaurant/Bar", "Sante": "Santé"}
UNCATEGORIZED = "À catégoriser"
RULES_TAB = "Règles budget"
RULES_HEADERS = ["Type", "Motif", "Catégorie", "Sous-catégorie", "Ajoutée le"]
RULE_KINDS = ("exacte", "motif")


@dataclass(frozen=True)
class Rule:
    kind: str  # exacte ou motif
    pattern: str
    category: str  # nom affiché : « Restaurant/Bar », « Revenus », « Virements internes »...
    subcategory: str


@dataclass(frozen=True)
class Line:
    """Une opération lue dans l'export du CA."""
    day: date
    label: str  # libellé brut, retours à la ligne compris (la clé ne lit que la première ligne)
    amount: float
    credit: bool
    generic: bool = False  # lu par read_generic (autre banque que le CA) : clé du libellé par generic_key


# --- Clé du libellé (reprise de update_suivi.py) ---

def strip_prefix(label: str) -> tuple[str | None, str]:
    label = label.strip()
    for t in TYPES:
        m = re.match(r"^\[" + re.escape(t) + r"\]\s*", label) or re.match(r"^" + re.escape(t) + r"\s*-\s*", label)
        if m:
            return t, label[m.end():]
    return None, label


def cut_junk(s: str) -> str:
    low = s.lower()
    for marker in ("numero de client", "numero de compte", "n° client", "réf "):
        idx = low.find(marker)
        if idx != -1:
            s, low = s[:idx], low[:idx]
    return s.strip()


def looks_bad(seg: str) -> bool:
    """Morceau de libellé sans nom exploitable : vide, une date, surtout des chiffres, une référence."""
    s = cut_junk(seg.strip())
    if len(s) < 2 or len(DATE_RE.sub("", s).strip()) < 2:
        return True
    if sum(c.isdigit() for c in s) >= max(3, len(s) // 2):
        return True
    return s.lower().startswith(("numero", "n°", "réf", "ref", "client", "compte"))


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def extract_key(label: str) -> str:
    """Clé stable d'un libellé : le bénéficiaire d'un virement, sinon le dernier morceau qui ressemble à un nom.
    « Paiement par carte - X9900 BOULANGERIE DU PORT 23/12 - Le Fournil » -> « le fournil »."""
    ttype, rest = strip_prefix(label)
    rest = rest.split("\n")[0].strip()
    if rest.upper().startswith("X9900 "):
        rest = rest[6:].strip()
    if ttype in ("Virement émis", "Virement en votre faveur", "Annul. opé. débitrices"):
        for pattern, prefix in ((r"\bvers\s+([A-Za-zÀ-ÿ .'\-]+)", "virement vers "),
                                (r"\bWEB\s+([A-Za-zÀ-ÿ .'\-]+)", "web "),
                                (r"\bde\s+([A-Za-zÀ-ÿ .'\-]+)", "virement de ")):
            m = re.search(pattern, rest, 0 if prefix == "virement vers " else re.IGNORECASE)
            if m:
                return prefix + _squash(m.group(1))
    for seg in reversed([cut_junk(s.strip()) for s in rest.split(" - ")]):
        if not looks_bad(seg):
            return clean_key(seg)
    return clean_key(re.sub(r"\s+", " ", DATE_RE.sub("", rest)).strip()[:30])


def clean_key(key: str) -> str:
    return strip_references(TRAILING_DATE.sub("", _squash(key)))


def strip_references(key: str) -> str:
    """Retire les numéros qui changent d'une fois à l'autre (novembre 2026, bug signalé par Enzo) : le salaire d'octobre
    « ACME ETUDES 26340004 » et celui de novembre « ACME ETUDES 26351702 » donnaient deux clés, donc la règle
    apprise en octobre ne reconnaissait pas novembre. Un mot d'au moins 3 chiffres perd ses chiffres, puis n'est gardé
    que s'il lui reste au moins 3 lettres : « acme etudes 26340004 » -> « acme etudes »,
    « dupont jean/refab-26104358 » -> « dupont jean/refab », « boulogne-bil 03/11 12h37 » -> « boulogne-bil ».
    Une clé qui ne garderait presque rien (« 1812457 ») reste telle quelle."""
    words = []
    for word in key.split():
        if sum(c.isdigit() for c in word) >= 3:
            word = re.sub(r"\d+", "", word).strip("-/.,:;*()#%+_'")
            if sum(c.isalpha() for c in word) < 3:
                continue
        words.append(word)
    stripped = " ".join(words)
    return stripped if sum(c.isalpha() for c in stripped) >= 2 else key


# Préfixes et morceaux sans nom des libellés des autres banques (BoursoBank « CARTE 03/11/26 CARREFOUR CB*1234 »,
# Société Générale « PRLV SEPA FREE MOBILE », « VIR INST RE ... »)
GENERIC_PREFIX = re.compile(r"^(paiement par carte|achat cb|carte|cb|prlv sepa|prlv|prelevement|vir sepa inst|vir inst|"
                            r"vir sepa|virement sepa|virement|vir|retrait dab|retrait|avoir)\b[\s:.-]*", re.IGNORECASE)
GENERIC_JUNK = re.compile(r"\bcb\*?\s?\d+|\bx\d{3,}|\*\d{3,}|\d{4,}|\b\d{1,2}[/.-]\d{1,2}([/.-]\d{2,4})?\b", re.IGNORECASE)


def generic_key(label: str) -> str:
    """Clé d'un libellé d'une autre banque : sans le type d'opération, les dates ni les numéros de carte, pour qu'une
    règle « Toujours ainsi » reconnaisse le même commerçant tous les mois.
    « CARTE 03/11/26 CARREFOUR CB*1234 » -> « carrefour » ; « PRLV SEPA FREE MOBILE » -> « free mobile »."""
    text = label.split("\n")[0].strip()
    for _ in range(2):  # « VIR SEPA » puis « CARTE » derrière un premier préfixe
        text = GENERIC_PREFIX.sub("", text).strip()
    text = _squash(GENERIC_JUNK.sub(" ", text)).strip(" -:.*")
    return text[:40].strip() or extract_key(label)


def line_key(line: "Line") -> str:
    # clean_key des deux côtés : compile_rules nettoie aussi les règles, « super u 123 » doit donner « super u » partout
    return clean_key(generic_key(line.label)) if line.generic else extract_key(line.label)


# --- Catégorie ---

def categorize(line: Line, exact: dict[str, Rule], patterns: list[tuple[re.Pattern, Rule]]) -> tuple[str, str] | None:
    """(catégorie, sous-catégorie), ou None si aucune règle ne reconnaît l'opération."""
    rule = exact.get(line_key(line))
    if rule is None:
        rule = next((r for regex, r in patterns if regex.search(line.label)), None)
    if rule is None:
        return None
    # Un virement perso reçu (un ami rembourse sa part) est un remboursement, pas une dépense négative
    if rule.category == "Autre" and rule.subcategory == "Virement perso" and line.credit:
        return "Revenus", "Remboursement"
    return rule.category, rule.subcategory


def compile_rules(rules: list[Rule]) -> tuple[dict[str, Rule], list[tuple[re.Pattern, Rule]]]:
    exact = {}
    patterns = []
    for rule in rules:
        if rule.kind == "exacte":
            exact.setdefault(clean_key(rule.pattern), rule)
        else:
            try:
                patterns.append((re.compile(rule.pattern, re.IGNORECASE), rule))
            except re.error:
                continue  # motif abîmé à la main dans le Sheet : ignoré plutôt que tout bloquer
    return exact, patterns


def budget_kind(category: str) -> str:
    """Type d'une ligne de l'onglet Budget (budget.KINDS) d'après sa catégorie."""
    return {"Revenus": "revenu", "Investissement": "investissement", "Virements internes": "interne",
            UNCATEGORIZED: "a_categoriser"}.get(category, "depense")


def budget_operation(line: Line, found: tuple[str, str] | None) -> dict:
    """Opération au format de /budget/import (envoyer_budget.py) : un revenu a sa sous-catégorie comme catégorie
    (Salaire, Remboursement...), comme l'onglet Revenus d'outputs.xlsx."""
    category, sub = found or (UNCATEGORIZED, "")
    kind = budget_kind(category)
    if kind == "revenu":
        category, sub = sub or "Autre", ""
    return {"date": line.day.isoformat(), "label": line.label, "amount": round(line.amount, 2),
            "category": category, "subcategory": sub, "kind": kind}


# --- Lecture de l'export Excel du CA ---

def parse_date(value) -> date | None:
    """Vraie date Excel jusqu'en août 2026, texte « 08/09/2026 » depuis."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(value) -> float | None:
    """Nombre, ou texte dans l'un des formats vus : « 1 024,50 € » (français) ou « 1,638.26 » (export du CA du
    06/11/2026 : virgule des milliers, point décimal). Le dernier séparateur est le décimal."""
    if isinstance(value, str):
        text = value.replace("\u202f", "").replace("\xa0", "").replace("€", "").replace(" ", "")
        if "," in text and "." in text:
            text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
        value = text.replace(",", ".")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_header(row) -> bool:
    """« Date / Libellé / ... » (anciens exports) ou « Date d'opération / Libellé / ... » (novembre 2026)."""
    return bool(row) and str(row[0] or "").strip().lower().startswith("date") and any(str(v or "").strip().startswith("Libell") for v in row)


def read_export(rows) -> list[Line]:
    """Opérations d'un export CA : lignes sous l'en-tête « Date / Libellé / Débit euros / Crédit euros ». L'export
    contient aussi les livrets à la suite (Livret A...) : leurs lignes sont lues comme avant (update_suivi.py), un
    virement entre ses comptes y apparaît des deux côtés et reste dans « Virements internes », hors du solde."""
    rows = list(rows)
    start = next((i for i, row in enumerate(rows) if is_header(row)), None)
    if start is None:
        raise ValueError("en-tête « Date / Libellé » introuvable : est-ce bien un export du Crédit Agricole ?")
    lines = []
    for row in rows[start + 1:]:
        day, label, debit, credit = (tuple(row) + (None,) * 4)[:4]
        if day is None or label is None or str(label).strip() in ("", "Libellé"):
            continue
        amount = parse_amount(debit if debit is not None else credit)
        day = parse_date(day)
        if amount is None or day is None:
            continue
        lines.append(Line(day, str(label), amount, credit is not None))
    return lines


# Garde-fous de lecture (décembre 2026, budget ouvert aux amis) : le serveur gratuit de Render n'a que 512 Mo pour tout le
# monde. Un .xlsx est une archive zip : 2 Mo compressés peuvent cacher des centaines de Mo de XML (« bombe zip »), et un
# relevé démesuré ferait tomber l'appli pour tous les utilisateurs. Un vrai relevé du CA sur un an : ~900 lignes, 60 Ko.
MAX_ROWS = 20_000
MAX_XLSX_UNPACKED = 50_000_000
TOO_LONG = f"fichier trop long (plus de {MAX_ROWS} lignes) : exporte une période plus courte"


def open_workbook(content: bytes):
    """Classeur openpyxl en lecture seule, refusé si l'archive décompressée dépasse MAX_XLSX_UNPACKED (taille déclarée
    de chaque fichier de l'archive, que zipfile ne laisse pas dépasser à la lecture)."""
    import io
    import zipfile

    import openpyxl

    try:
        unpacked = sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(content)).infolist())
    except zipfile.BadZipFile:
        raise ValueError("fichier Excel illisible")
    if unpacked > MAX_XLSX_UNPACKED:
        raise ValueError("fichier Excel trop volumineux une fois décompressé")
    return openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)


def read_export_file(content: bytes) -> list[Line]:
    """Export Excel (CA d'abord, sinon colonnes reconnues par read_generic) ou fichier CSV de n'importe quelle banque."""
    import io

    if not content.startswith(b"PK"):  # un .xlsx est une archive zip ; le reste est lu comme du texte CSV
        return read_generic(csv_rows(content))
    book = open_workbook(content)
    try:
        rows = list(islice(book.worksheets[0].iter_rows(values_only=True), MAX_ROWS + 1))
    finally:
        book.close()
    if len(rows) > MAX_ROWS:
        raise ValueError(TOO_LONG)
    try:
        return read_export(rows)
    except ValueError:
        return read_generic(rows)


# --- Lecture d'un relevé d'une autre banque (décembre 2026 : budget ouvert aux amis) ---

def csv_rows(content: bytes) -> list[list[str]]:
    """Lignes d'un CSV : UTF-8 (avec ou sans BOM) sinon Windows-1252 (exports français à accents), séparateur deviné
    parmi ; , et tabulation (le plus fréquent sur les premières lignes)."""
    import csv
    import io

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")
    head = text.splitlines()[:30]
    delimiter = max(";,\t", key=lambda d: sum(line.count(d) for line in head))
    rows = list(islice(csv.reader(io.StringIO(text), delimiter=delimiter), MAX_ROWS + 1))
    if len(rows) > MAX_ROWS:
        raise ValueError(TOO_LONG)
    return rows


def _norm(value) -> str:
    """« Date de l'opération » -> « datedeloperation », « Montant (EUR) » -> « montanteur »."""
    import unicodedata

    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", text)


# Noms de colonnes vus dans les exports (BoursoBank, Société Générale, BNP, Fortuneo, Revolut, N26...), par priorité
DATE_COLUMNS = ("dateoperation", "datedeloperation", "dateop", "date", "bookingdate", "completeddate", "starteddate",
                "datecomptable", "datedecomptabilisation", "datevaleur", "datedevaleur", "valuedate")
LABEL_COLUMNS = ("libelle", "libelleoperation", "libelledeloperation", "label", "description", "intitule", "payee",
                 "beneficiaire", "merchant", "partnername", "nomdutiers", "detaildelecriture", "detail", "operation",
                 "communication", "motif")
AMOUNT_COLUMNS = ("montant", "montantoperation", "montantdeloperation", "montanteur", "montanteuros", "amount",
                  "amounteur", "somme", "valeur")
SKIPPED_STATES = ("reverted", "pending", "declined", "failed", "annule", "enattente", "refuse")


def _column(names: list[str], choices: tuple[str, ...], contains: tuple[str, ...] = ()) -> int | None:
    for choice in choices:
        if choice in names:
            return names.index(choice)
    return next((i for i, n in enumerate(names) if n and any(c in n for c in contains)), None)


def generic_columns(row) -> dict | None:
    """Rôle des colonnes d'une ligne d'en-tête, ou None si ce n'en est pas une (date, libellé et montant, ou débit
    et crédit séparés, sont obligatoires)."""
    names = [_norm(v) for v in row]
    cols = {"date": _column(names, DATE_COLUMNS, ("date",)),
            "label": _column(names, LABEL_COLUMNS, ("libell", "descri")),
            "amount": _column(names, AMOUNT_COLUMNS, ("montant", "amount")),
            "debit": _column(names, ("debit", "debiteuros", "debiteur"), ("debit",)),
            "credit": _column(names, ("credit", "crediteuros", "crediteur"), ("credit",)),
            "fee": _column(names, ("fee", "fees", "frais")),
            "state": _column(names, ("state", "statut", "etat", "status"))}
    if cols["date"] is None or cols["label"] is None or cols["date"] == cols["label"]:
        return None
    if cols["amount"] is None and (cols["debit"] is None or cols["credit"] is None):
        return None
    return cols


def read_generic(rows) -> list[Line]:
    """Opérations d'un relevé d'une banque quelconque : une ligne d'en-tête (cherchée dans les 40 premières) avec une
    date, un libellé et un montant signé (« -12,50 ») ou des colonnes Débit / Crédit. Les lignes annulées ou en attente
    (colonne State de Revolut) et les montants nuls sont ignorés ; les frais d'une colonne Fee sont ajoutés."""
    rows = [list(r) for r in rows]
    found = next(((i, c) for i, row in enumerate(rows[:40]) if (c := generic_columns(row))), None)
    if found is None:
        raise ValueError("colonnes Date / Libellé / Montant introuvables : exporte le relevé en CSV ou en Excel depuis ta banque")
    start, cols = found

    def cell(row, role):
        i = cols[role]
        return row[i] if i is not None and i < len(row) else None
    lines = []
    for row in rows[start + 1:]:
        day, label = parse_date(cell(row, "date")), " ".join(str(cell(row, "label") or "").split())
        if day is None or not label:
            continue
        if cols["state"] is not None and _norm(cell(row, "state")) in SKIPPED_STATES:
            continue
        if cols["amount"] is not None:
            signed = parse_amount(cell(row, "amount"))
        else:
            debit, credit = parse_amount(cell(row, "debit")), parse_amount(cell(row, "credit"))
            signed = credit if credit else (-abs(debit) if debit else None)
        if signed is None or signed == 0:
            continue
        signed -= abs(parse_amount(cell(row, "fee")) or 0)
        lines.append(Line(day, label, round(abs(signed), 2), signed > 0, generic=True))
    return lines


# Règles de départ d'un nouvel utilisateur (aucune règle à lui) : les enseignes les plus courantes, pour que le premier
# mois ne soit pas entièrement « À catégoriser ». Modifiables dans l'onglet « Règles budget » de son Sheet ; ses règles
# « Toujours ainsi » (exactes) passent avant ces motifs.
DEFAULT_RULES = [
    Rule("motif", r"\b(salaire|paie|remuneration)\b", "Revenus", "Salaire"),
    Rule("motif", r"\b(caf|apl)\b", "Revenus", "Aides"),
    Rule("motif", r"\b(carrefour|leclerc|auchan|lidl|aldi|intermarche|monoprix|franprix|super u|hyper u|casino|picard|"
                  r"biocoop|naturalia|grand frais|netto|cora)\b", "Courses", ""),
    Rule("motif", r"\b(uber ?eats|deliveroo|just ?eat|mcdo|mc donald|mcdonald|burger king|kfc|starbucks|restaurant|"
                  r"brasserie|pizz)", "Restaurant/Bar", ""),
    Rule("motif", r"\b(sncf|ouigo|trainline|ratp|navigo|uber|bolt|blablacar|tcl|tisseo|transdev|keolis|lime)\b", "Transport", ""),
    Rule("motif", r"\b(esso|shell|avia|station|carburant|peage|vinci autoroutes|sanef|aprr|indigo|parking)\b", "Voiture", ""),
    Rule("motif", r"\b(loyer|edf|engie|eau de|veolia|assurance habitation)\b", "Logement", ""),
    Rule("motif", r"\b(pharmacie|doctolib|medecin|dentiste|mutuelle|ameli|cpam)\b", "Santé", ""),
    Rule("motif", r"\b(netflix|spotify|deezer|disney|prime video|amazon prime|canal\+?|youtube|apple\.com|icloud|"
                  r"free mobile|sfr|bouygues|sosh|orange)\b", "Abonnements", ""),
    Rule("motif", r"\b(amazon|fnac|darty|decathlon|zara|h ?& ?m|ikea|leroy merlin|vinted|shein)\b", "Shopping", ""),
]


# --- Dédoublonnage ---

def op_key(day: str, label: str, amount: float) -> tuple[str, str, float]:
    """Même opération = même date, même libellé (espaces et retours à la ligne ramenés à un espace, comme dans
    l'onglet Budget) et même montant au centime."""
    return day, " ".join(str(label).split()), round(float(amount), 2)


def new_lines(lines: list[Line], known: Counter) -> list[Line]:
    """Opérations pas encore rangées. Compte les occurrences au lieu d'un simple « déjà vu » : deux virements de
    100 € vers Boursorama le même jour (08/08/2026) sont deux opérations réelles, mais deux exports qui se
    chevauchent ne doivent pas les ajouter deux fois. `known` est mis à jour (appeler fichier par fichier)."""
    in_file = Counter(op_key(l.day.isoformat(), l.label, l.amount) for l in lines)
    fresh, taken = [], Counter()
    for line in lines:
        key = op_key(line.day.isoformat(), line.label, line.amount)
        if taken[key] < in_file[key] - known[key]:
            fresh.append(line)
            taken[key] += 1
    for key, n in taken.items():
        known[key] += n
    return fresh
