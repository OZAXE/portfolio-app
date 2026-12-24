# Mémoire Claude du projet Portfolio Insights

Lue automatiquement par Claude Code au début de chaque session (sur le PC ou sur le web).
C'est la mémoire partagée du projet : les sessions web ne voient pas la mémoire locale du PC,
donc tout ce qui doit survivre d'une session à l'autre va ici. À mettre à jour quand on apprend
quelque chose d'utile ou qu'on prend une décision de conception.

## Le projet

Appli perso de suivi de portefeuille et d'analyse d'actions (esprit Baggr / Mungr), installable sur
téléphone, utilisée par Enzo (propriétaire, étudiant ingénieur énergie, investisseur actions en direct)
et quelques amis (un code d'accès = un utilisateur = un Google Sheet). Tout est en **français** :
interface (tutoiement), commentaires, messages de commit, docs. Le README décrit fonctionnalités,
architecture, configuration Render / GitHub / Google : le lire avant un gros changement.

- `backend/app/` : API FastAPI sur Render (plan gratuit, s'endort après 15 min).
  `data.py` (Yahoo via yfinance), `valuation.py` (DCF, prix juste, score), `sectors.py` (familles de
  secteurs, paliers du score, PER normal), `sheets.py` / `workbook.py` (Google Sheet), `main.py` (routes).
- `frontend/index.html` : **toute** l'appli dans un seul fichier (HTML, CSS, JS, Chart.js), site statique.
- `screener/run.py` : calcul nocturne (GitHub Actions, `.github/workflows/screener.yml`) qui publie
  `screener.json` et `history.json` sur la branche `screener-data`, lue directement par l'appli.
  Ne jamais committer à la main sur `screener-data`.
- `tests/` : pytest, lancé par la CI à chaque push sur `main` et sur les PR.

## Commandes

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q                                    # doit rester vert avant tout push
# test du front : Chromium de Playwright ; dans le conteneur web, Chart.js local (jsDelivr bloqué), sinon ignoré :
CHART_JS_PATH=/chemin/chart.umd.js FRONT_TESTS_REQUIRED=1 python -m pytest tests/test_front.py -q
cd backend && ALLOW_OPEN_API=1 uvicorn app.main:app --reload  # API locale sans code d'accès
python screener/run.py --data-dir data --max-fundamentals 20 # mini screener local
```

Pour voir le front sans backend : servir `frontend/` (`python -m http.server`) et intercepter
`SCREENER_URL` avec un `screener.json` (Playwright `page.route`). Le vrai fichier se récupère sur
`https://raw.githubusercontent.com/OZAXE/portfolio-app/screener-data/screener.json`.

## Workflow Git (consigne d'Enzo, permanente)

- Travailler sur une branche, pousser, ouvrir une pull request vers `main` avec une description en
  français (pourquoi, ce que fait la PR, vérification).
- **Enzo autorise Claude à fusionner lui-même ses pull requests sur `main`, à chaque fois, sans
  redemander confirmation** (consigne donnée le 29/09/2026). Conditions : tests locaux verts, check
  `pytest` de la PR vert, PR sans conflit. Fusion en « merge » (pas de squash) pour garder les commits.
- La fusion met en ligne : Render redéploie l'appli depuis `main`, et le screener de la nuit tourne
  sur `main`. Le dire à Enzo après la fusion, avec ce qui change pour lui.
- Ne jamais pousser directement sur `main` sans PR, ni toucher à la branche `screener-data`.

## Règles à respecter

- **Calculs en double Python / JavaScript.** Le front refait certains calculs pour appliquer les
  hypothèses DCF personnelles de l'utilisateur sans appeler l'API. Toute modification d'un côté doit
  être reportée de l'autre, constantes comprises :
  - `compute_dcf` (valuation.py) ↔ `dcfValue` (index.html) ;
  - `blend_fair_value` / `fair_value_verdict` ↔ `fairValueOf` ;
  - `RELIABLE_RATIO_MIN/MAX` (0,4 / 2,5) ↔ `RELIABLE_MIN/MAX`, `VERDICT_BAND`, `DIVERGENCE_MAX`.
- **Fondamentaux et cours n'ont pas le même rythme.** Chaque nuit, le cours de toutes les actions est
  rafraîchi (`refresh_with_price`), mais les fondamentaux seulement pour ~600 actions (les plus
  anciennes) : une fiche est réanalysée tous les 3-4 jours. Donc :
  - stocker des valeurs **par action** (valeur intrinsèque, `fair_value_pe`...) et recalculer ce qui
    dépend du cours (marge, verdict) dans `refresh_with_price` et dans le front ;
  - un nouveau champ n'existe sur une fiche qu'après sa prochaine analyse : le code doit tolérer
    son absence (anciennes fiches) sans planter ni afficher de faux chiffre.
- **Données Yahoo non fiables.** Gratuites et non officielles : ratios parfois aberrants (PER de 0,0007,
  cours / valeur comptable de 0,001), PER prévisionnel en pence à Londres, devises des comptes
  différentes de la cotation (Shell, Novartis). Toujours borner, filtrer, et préférer « N/A » à un
  chiffre faux. Sur Render, `quoteSummary` est souvent bloqué : `data.py` recalcule alors les ratios
  depuis les états financiers (`STATEMENTS_SOURCE`, pas de PER prévisionnel ni de devise des comptes).
- **Aide contextuelle.** Un libellé de ligne `.analysis .row > span:first-child` égal à une clé du
  `GLOSSARY` ouvre son explication : ajouter l'entrée du lexique avec chaque nouvel indicateur.
- **CSS des fiches.** `.analysis .row span:last-child` impose la couleur du texte : utiliser les
  classes `span.positive` / `span.negative` / `span.muted` (règles dédiées) pour colorer une valeur.
- **Pas un conseil en investissement** : garder ce ton prudent dans les textes (« paraît », « indicatif »).
- Style : commentaires qui expliquent le *pourquoi* avec un exemple réel (ticker), fonctions courtes,
  tests nommés en français avec des valeurs calculées à la main dans le commentaire.

## Décisions de conception

- **Prix juste (septembre 2026).** Moyenne simple des méthodes disponibles, chacune écartée si elle
  donne moins de 0,4 ou plus de 2,5 fois le cours (même règle que la fiabilité du DCF, élimine les
  données Yahoo aberrantes) :
  1. DCF (valeur intrinsèque existante) ;
  2. bénéfice par action × PER normal du secteur (`ScoreProfile.fair_pe`, ex. 25 techno, 19 industrie,
     11 banques). BPA = moyenne des BPA passé et prévisionnel retrouvés via cours / PER ; si les deux
     diffèrent de plus d'un facteur 3, seul le passé est gardé ;
  3. banques / assurances seulement : valeur comptable × P/B justifié `(ROE − 2 %) / (r − 2 %)`,
     r = coût des fonds propres MEDAF, borné entre 0,3 et 3 ;
  4. (septembre 2026) BPA du dernier exercice × **PER historique de l'action** (médiane de ses 10 dernières
     années au plus, au moins 3 exercices bénéficiaires, PER > 100 écartés) : `historical_pe` dans
     `screener/financials.py`, archivé chaque semaine dans `financials/<ticker>.json` (`pe_history`), lu par le
     screener (`load_pe_history`) et par l'API pour les analyses en direct (`_pe_history`). PER d'une année = cours
     moyen de l'année civile (clôtures mensuelles Yahoo corrigées des divisions, pence ramenés en livres) ÷
     bénéfice net par action. Nombre d'actions ramené à la base actuelle (`adjusted_shares` : produit des
     divisions le plus proche du nombre d'actions actuel du screener), car les vieux 10-K ne sont pas retraités
     (Apple 2015-2017 à 5,8 milliards d'actions, 2018 et après à 20). BPA actuel = bénéfice du dernier exercice ÷
     nombre d'actions actuel du screener (l'exercice 2025 d'Air Liquide est sur l'ancienne base, 579 M d'actions,
     alors que les cours sont corrigés de l'attribution gratuite de juin 2025 : 638 M aujourd'hui) ; une division
     pendant l'exercice compte aussi dans `adjusted_shares`. Pas de
     PER historique si comptes et cotation sont dans deux devises (Shell), comme le DCF. Vérifié sur les vrais
     comptes : Apple médiane 25 ; Air Liquide autour de 29-31 selon les cours moyens retenus.
     Rachats d'actions (`shares_trend`, même base) : évolution annuelle du nombre d'actions sur 5 exercices,
     `shares_cagr` dans la fiche (Apple −3,1 %/an).
  Verdict : cours < 85 % du prix juste → sous-évaluée, > 115 % → surévaluée, sinon correcte.
  « Divergent » quand la méthode la plus haute dépasse le double de la plus basse (affiché en italique).
  **Incertaine** (novembre 2026, audit validé par Enzo) : une seule méthode retenue, ou deux divergentes -> verdict
  `VERDICT_UNSURE` (« incertaine », `unsure` dans le front, `lean` garde le sens du chiffre pour la phrase de la fiche).
  Avant, 36 % du screener ressortait sous-évalué (659 / 1 818), souvent sur une méthode seule (NVIDIA : PER historique
  seul à 1,98 x le cours). Après : 412 sous-évaluées, 394 surévaluées, 510 incertaines. Médiane et bande resserrée
  (0,5-2) simulées et écartées : la médiane écrase le PER historique qui corrige le biais des valeurs de qualité (Hermès
  passait surévaluée), la bande resserrée ne fait que basculer des actions vers « une seule méthode ».
  Bilan (Plus > Bilan du prix juste, `renderTrackRecord`, front seul) : verdicts de chaque relevé de `history.json`
  (7e valeur `VERDICT_CODES` depuis novembre 2026, sinon déduit cours / prix juste) face au cours du dernier relevé,
  médianes par verdict et part qui bat la médiane de l'univers, horizons 1 / 3 / 6 / 12 mois et depuis le début ;
  écarts > x4 ou < -75 % écartés (divisions non corrigées dans l'historique). 48 jours de recul au 22/11/2026 :
  sous-évaluées +0,2 pt face à l'ensemble, rien à conclure avant un an.
  Choix validés par Enzo : mix de méthodes, seuil ±15 %, affichage fiche + liste + positions.
  Limites signalées à l'utilisateur (demande d'Enzo) : avertissements ciblés dans la fiche
  (`fairCaveats` : méthodes divergentes, méthode unique, qualité ≥ 14 jugée surévaluée, cyclique ou
  score < 8 jugés sous-évalués) et entrée « Limites du prix juste » du lexique, liée sous chaque prix
  juste. Toute nouvelle limite identifiée doit y être ajoutée.
  Limite principale : les entreprises de qualité durablement chères (Air Liquide, Hermès) ressortent
  surévaluées face au PER moyen de leur secteur ; la méthode 4 (PER historique) corrige en partie ce biais,
  au prix d'une autre hypothèse (le marché payait l'action au bon prix en moyenne sur 10 ans). Les fiches ne
  l'ont qu'après le passage de `financials.py` (400 actions par nuit) puis la réanalyse suivante.
- **DCF** : deux phases, croissance qui décroît vers 2 %, FCF moyenné sur 3 ans, actualisation MEDAF
  bornée 7-11 %, non calculé pour banques / assurances / ETF.

- **Import Trade Republic (septembre 2026).** L'export CSV donne l'enveloppe dans `account_type`
  (`PEA`, ou `DEFAULT` = CTO) : chaque opération reçoit son enveloppe et `route_accounts` la range dans
  un compte de cette enveloppe (de préférence même courtier), comme pour le relevé PDF. Sans compte de
  cette enveloppe, statut `no_account` et import bloqué. Opérations sur titres (`CORPORATE_ACTION`, ex.
  actions gratuites Air Liquide) signalées, à saisir à la main. Dividende : `amount` = brut converti en
  euros (vérifié sur Meta : 0,528 $ par action), `tax` = toutes les retenues (pays d'origine + France).
- **Impôt estimé du CTO** (`realized.py`, `dividend_tax`) = impôt **restant à payer** (négatif :
  à récupérer, affiché comme tel) : plus-values positives × flat tax + somme, dividende par dividende, de
  (dû − prélevé en France). La colonne Taxes (un seul total, comme l'export Trade Republic) est séparée
  ainsi : un établissement français prélève soit rien, soit les prélèvements sociaux seuls (dispense
  d'acompte), soit en plus l'acompte de 12,8 % ; on garde le plus grand de ces montants qui laisse au
  pays d'origine au moins le taux de la convention, le reste est la retenue étrangère. Dû = prélèvements
  sociaux + max(0, 12,8 % − min(retenue étrangère, taux de la convention)). Taux de la convention par
  place de cotation (`treaty_credit`) : 15 % par défaut, 10 % Japon / Taïwan, 0 France / Royaume-Uni /
  Hong Kong et ETF cotés en Europe (irlandais ou luxembourgeois). Choix d'Enzo : calcul « carré » sans
  toucher au Sheet (pas de colonne retenue étrangère : ni l'export ni les amis ne l'auraient).
  Conséquence : chez Trade Republic, l'acompte de 12,8 % prélevé sur un dividende américain est en trop
  et ressort « à récupérer ». Limites : un ADR (TSMC) est compté américain, et sur quelques centimes
  l'arrondi peut faire hésiter entre deux cas.

- **Onglet Positions : une ligne par titre et par compte** (septembre 2026). Avant, une ligne par ticker :
  une action sur le PEA et le CTO était additionnée et rangée dans l'enveloppe du premier compte. Les
  formules (`POSITION_FORMULAS`) trient les couples « ticker|compte » et les coupent en A et C ; quantité
  et PRU filtrent aussi sur le compte. Les anciens Sheets sont mis à niveau à la première lecture
  (`ensure_position_formulas`, une vérification par Sheet et par démarrage). Côté appli, un même ticker
  peut donc avoir deux lignes : rendement par ligne dans `returns.positions_by_envelope`, dédoublonner
  ce qui est rangé par titre (poche de l'Allocation, frais courants des ETF).
  PRU (octobre 2026, bug signalé par Enzo sur Alphabet C) : la colonne F rejoue les opérations dans l'ordre
  (`REDUCE` sur quantité / coût, comme `history.reconstruct` et `realized.py`) ; avant, elle moyennait tous les
  achats, donc une ligne vendue puis rachetée gardait l'ancien PRU (+52 % affichés au lieu de +2 %). Anciens
  Sheets mis à niveau par `ensure_position_formulas` (`is_old_pru_formula`). Pas de nombre décimal dans les
  formules (séparateur selon la région du Sheet).

  PRU affiché (octobre 2026, demande d'Enzo) : `pruOf` (front) = investi ÷ quantité de la ligne, en euros frais inclus,
  dans le sous-titre de chaque position (« PEA · PRU 136,43 € · secteur ») et dans la carte « Ta position » avec le cours
  actuel en euros (vert / rouge face au PRU). Absent sur un ancien Sheet sans quantité. Aussi en devise de cotation
  (choix d'Enzo : les deux) pour une ligne hors euro : `pruLocalOf` = PRU en euros ÷ `rate_paid` de `/portfolio/daily`
  (taux Yahoo du jour de chaque achat, donc indicatif), cours = valeur ÷ quantité ÷ `rate_now` ; symbole court
  (`localMoney` : « 200,29 $ ») et, dans la ligne, à la place du secteur (sinon coupé à 390 px). Absent tant que daily
  n'est pas chargé.

- **Simulateur « si je vends » (novembre 2026, audit)** : carte « Ta position » d'une ligne PEA / CTO (`sellSimBlock`,
  `sellSimHtml`, front seul) : quantité, cours, frais -> produit, plus-value au PRU, impôt et net. CTO : flat tax sur ce
  que la vente ajoute aux plus-values déjà réalisées dans l'année (`realized.years[].envelopes.CTO.realized_gain`) ;
  moins-values reportables non comptées. PEA : rien à la vente.

- **Perf. gardée dans le Sheet (novembre 2026, audit)** : `stats_store.py`, clé `stats:<indice>` de l'onglet Réglages
  (JSON RAW, < 49 000 caractères sinon pas gardé), écrite en arrière-plan après chaque calcul de `/portfolio/stats`
  dans `sheets.neutral_writes()` (vide le cache des lectures sans changer `cache_generation`, sinon garder le calcul
  l'invaliderait). `/portfolio/stats?stored=1` le relit sans Yahoo ; le front l'affiche (« Calcul du <date>, mise à
  jour en cours… ») pendant le calcul frais. Raison : Render ne peut pas rester éveillé (750 h partagées avec un autre
  projet d'Enzo qui en prend 360) et chaque réveil retéléchargeait 5 ans de cours.

- **Démarrage pendant le réveil de Render (novembre 2026, signalé par Enzo).** Hors des plages du réveil, Render met 30
  à 60 s à répondre. Avant, seuls valeur, positions et rendement avaient une copie sur l'appareil (instantané
  `SNAPSHOT_KEY`) ; le reste attendait l'API. Désormais `cachedLoad(path, apply, onError, mode)` garde la dernière réponse
  de chaque rubrique (`API_CACHE_KEY`, par code d'accès) : `loadExtras("cache")` les dessine dès l'instantané affiché,
  `loadExtras("fresh")` les remplace quand `/portfolio/overview` répond (copie remise si l'appel échoue). Couvre variation
  du jour, journal, espèces, dividendes, alertes de prix, frais, watchlist, alertes, réalisé, `/me` et `/briefs` (mode
  `both`), Perf. (`stats:<indice>`, avant même la copie du Sheet) et Opérations (seulement avant la première réponse du
  serveur, `serverAwake`). Screener et contenu des ETF (GitHub) partent sans attendre l'API. Après 5 s : « réveil du
  serveur (jusqu'à 1 min)… ». Toute nouvelle rubrique chargée depuis l'API passe par `cachedLoad`. Test :
  `test_serveur_endormi_copie_affichee` (API qui ne répond plus après une première visite).

- **Courbe du portefeuille** : l'onglet Historique s'arrête à la veille (relevé nocturne après chaque
  jour de bourse, « Reconstituer l'historique » jusqu'à hier). Le front ajoute un point « en direct »
  pris sur les positions actuelles (`withLivePoint`), sinon une vente du jour (Evan, 29/09) laissait la
  courbe au-dessus de la valeur affichée en haut jusqu'au relevé de la nuit.
  Puces sous le graphique (Total, PEA, CTO, Investi ; en comparaison à un indice : portefeuille, indice,
  montant investi), même mécanisme que la fiche (`lineChip`, `settings.hiddenLines`). « Investi » (demande
  d'Enzo) = colonnes investi de l'onglet Historique (prix payé pour les titres détenus ce jour-là, frais
  compris, pas les versements en espèces que l'appli ne suit pas) : une courbe en pointillés par enveloppe
  affichée, de sa couleur ; grisée en mode Performance et sur un historique à l'ancien format.
  Période (octobre 2026, demande d'Enzo) : boutons 1S / 1M / 6M / 1A / Tout sous la courbe (`HISTORY_PERIODS`,
  `inPeriod`, `settings.historyPeriod`, « Tout » par défaut), aussi en comparaison à un indice ; le dernier relevé
  d'avant la période sert de point de départ. Pas de « 1 jour » : un relevé par jour de bourse (2 points) ; la variation
  du jour est la ligne « Aujourd'hui » de l'Accueil.
  Mode Performance (octobre 2026, demande d'Enzo) : repart de 0 % au début de la période, sur toutes les périodes.
  Indice pondéré par le temps de l'onglet Perf. (`stats.envelope_indexes`, route légère `/portfolio/index` sans Yahoo,
  gardée 10 min, `perfIndex` relu à chaque `loadPortfolio`) divisé par sa valeur au départ (`rebased`). Les flux viennent
  de l'onglet Opérations : l'écart d'investi de l'Historique compterait une vente au prix d'achat. Indice indisponible
  (ancien Sheet, erreur) : ancienne courbe valeur / investi - 1, signalée. En comparaison à un indice, `chainedIndex`
  enchaîne côté front avec flux = écart du montant investi de `/portfolio/performance` (achats moins ventes au prix de
  vente) : la courbe de l'indice devient sa simple évolution ; dividendes non comptés dans cette comparaison.
  Variation de la période en euros (octobre 2026, demande d'Enzo) au-dessus de la courbe, en Valeur et en Performance
  (`renderHistoryChange`, `periodGain`) : gain = écart de valeur - écart des flux cumulés (`/portfolio/index` renvoie
  [date, indice, valeur, flux cumulés] : achats - ventes - dividendes), donc dividendes compris comme le « Gain » de
  Perf. ; % = indice pondéré par le temps de la période ; PEA et CTO en dessous quand leurs puces sont allumées.
  « depuis le <date> » si l'historique commence après le début de la période. En comparaison : portefeuille et
  indice « avec le même argent », flux = écart du montant investi de `/portfolio/performance`.
  Mini-courbe de l'Accueil (octobre 2026, demande d'Enzo) : mêmes boutons de période (`#spark-periods`,
  `settings.sparkPeriod`, 1 an par défaut, indépendante du Portefeuille) et gain de la période en euros dessous ;
  couleur d'après ce gain (achats retirés). `inPeriod` / `periodGain` / `periodWhen` prennent la période en paramètre.
  Bug corrigé au passage : `el.hidden = false` ne fait rien sur un SVG (pas de propriété `hidden`), la mini-courbe
  n'était jamais affichée ; utiliser `toggleAttribute("hidden", ...)` sur un élément SVG.
  Infobulle (novembre 2026, bug signalé par Enzo) : mode d'interaction `sameDate` (`sameDateItems`) sur la courbe
  d'Évolution et la comparaison à un indice, jamais `index` : le n-ième point du PEA (qui commence après le Total) n'est
  pas à la même date, donc le PEA disparaissait de l'infobulle sur les dates récentes, ou affichait la valeur d'un autre jour.

- **Secteur et zone des titres** : pris dans le screener (`sector`, `country`) à la saisie manuelle et à
  l'import (`write_import(profiles=...)`). Les titres importés avant (secteur vide, « Non classé ») sont
  complétés à l'affichage par `fill_sectors` sans écrire dans le Sheet ; un ETF hors screener est rangé
  « ETF (plusieurs secteurs) ». Un titre absent du screener (ADR comme TSMC) reste à compléter à la main
  dans l'onglet Titres.

- **DA « Relevé » (novembre 2026, choix d'Enzo parmi 3 maquettes).** L'ancien look (fond quasi noir, cartes grises
  arrondies, accent violet, police système) faisait « appli générique ». Esprit relevé de banque privée : papier crème
  (clair, #f5f3ee) ou presque noir chaud (sombre, #151513), **filets fins à la place des cartes**, titres et grands chiffres
  en Newsreader (serif, Google Fonts), texte en Inter, commandes en contour d'encre (rayon 2 px, bouton actif inversé),
  sous-onglets `.seg` en texte serif souligné, barre du bas en texte seul avec trait au-dessus de l'onglet actif (icônes
  SVG masquées par CSS), accents désaturés (vert sapin par défaut). Thème par défaut **Auto** (suit le téléphone), réglage
  Plus > Apparence (Auto / Clair / Sombre / Noir) inchangé. Tout est dans le bloc CSS « DA « Relevé » » placé après les
  styles du Budget : il surcharge les anciennes règles sans les supprimer. Toute nouvelle carte, commande ou liste suit ce
  bloc (pas de fond `--card` plein ni de grand rayon). Budget : solde présenté en relevé (`budgetKpis` : Revenus, Dépenses,
  Solde sous double filet, Mis de côté), classes `.bud-kpis` / `.bud-big` gardées pour le test du front. Couleurs des
  catégories du budget (`BUDGET_COLORS`) passées en tons sourds.
  Retour d'Enzo le jour même : sombre trop sombre, clair trop éblouissant, et sans fond de bloc « on ne voit plus la
  structure ». Fonds adoucis (sombre #1f1e1b, clair #e9e5dc) et chaque bloc (`.card`, `.mlist`, `.group`, `.tiles`,
  `.envelopes`, `.pillars`...) redevient un panneau discret : fond `--card` à peine décollé, filet autour, rayon 6 px ;
  un bloc imbriqué dans une carte reste sans cadre (pas de double encadré). Règles à la fin du `<style>`.
- **Interface (septembre 2026, maquette validée par Enzo).** Inspirée des applis bancaires et d'analyse :
  - Marché : accueil en sections (`MARKET_PRESETS` : Tes actions, Ta watchlist, Solides et sous-évaluées, Les
    plus solides, Dividendes réguliers), recherche + panneau de filtres (`renderFilterSheet`, puces supprimables),
    lignes `marketRow` (logo, cours, verdict en mots via `verdictPill`, qualité en mots) ;
  - recherche (octobre 2026, titres des briefs « introuvables » signalés par Enzo) : sans accents ni ponctuation
    (`searchWords` : « hermes », « loreal », « orsted »), classée par pertinence (`searchRank` : ticker ou sa base
    « AI » -> AI.PA, début du ticker, début du nom, début d'un mot, contenu), le tri choisi départage. Avant, « AI » mettait
    Air Liquide 75e sur 115 (tri par qualité) et « hermes » ne trouvait rien. « Tes autres titres » (`offScreenerMatches`) :
    positions et watchlist hors screener (ETF, crypto, ADR), recherche seule sans filtre ; une position ouvre sa fiche
    (`openPosition`), un titre de la watchlist l'analyse en direct, fiche réduite si Yahoo dit ETF (`quote_type`).
    « Analyser en direct » seulement pour un texte à la forme d'un ticker que rien de trouvé n'explique ;
  - titres suivis hors univers (octobre 2026, demande d'Enzo) : `screener/followed.py` ajoute chaque nuit à la liste de
    `run.py` les actions des watchlists de tous les utilisateurs (`/notifications/users`, code administrateur) absentes de
    `universe.csv`, au plus `MAX_FOLLOWED` = 200 ; cryptos, indices et devises écartés d'après le ticker, région et pays
    d'après le suffixe (`place`). Fiche marquée `followed` ; un ETF ou autre non-action est mis en erreur (`pas une action
    (ETF)`), donc absent du Marché mais trouvable dans « Tes autres titres ». Sortie de la liste quand plus personne ne la
    suit ; API injoignable -> titres suivis la veille gardés (`previous_entries`). `financials.py` les prend aussi (PER
    historique, ROIC). Journaux publics : « titre suivi » à la place du ticker ; screener.json étant public, un titre
    suivi y est visible (sans dire par qui). Message sous « Surveiller » dans la fiche (`watch-note`) ;
  - mode Simple / Détaillé (`settings.marketDensity`) : Détaillé ajoute les chiffres aux lignes et ouvre toutes
    les rubriques des fiches, Simple ajoute une phrase d'explication sous chaque ratio ;
  - fiche action plein écran (`openStock`, vue `view-stock`, retour du téléphone géré par `history.pushState`) :
    verdict en une phrase + jauge (`fairSummary`), puis 5 rubriques colorées (`pillar` : Valorisation, Qualité,
    Rentabilité, Santé financière, Dividende ; seuils dans le lexique). Depuis une position, carte « Ta position »
    en tête (`positionCard`) ; ETF et crypto ont une fiche réduite (`minimal`) ;
  - Portefeuille : voir « Navigation en 5 onglets » (octobre 2026) plus bas, qui remplace l'ancienne organisation ;
  - Réglages (onglet Plus) : rubriques groupées ouvrant chacune leur page (`openSettingsPage`) ; outils rares (doublons,
    repartir de zéro, reconstituer l'historique) dans « Opérations avancées » ;
  - logos (`logoUrls`) : dépôt nvstly/icons via jsDelivr pour les tickers américains, les cryptos et les ADR
    vérifiés (`ADR_LOGOS`), puis Financial Modeling Prep (couvre aussi Paris : Air Liquide, LVMH vérifiés
    par Enzo), puis initiales (`logoFallback`). Jamais de correspondance devinée (« AI » = C3.ai, pas Air
    Liquide). Affichés en entier (`object-fit: contain`, marge plus large si pas carrés) ; un logo blanc sur
    fond transparent (Apple, Amazon, Visa) reçoit un fond sombre (`isLightLogo` lit ses pixels, possible
    seulement avec CORS : `crossorigin` pour jsDelivr, retiré pour l'autre source) ;
  - Super investisseurs : mêmes lignes que le Marché (`investorRow`), fonds en cartes dépliables ;
  - mode discret : des points (« •••• € ») à la place du flou, préférés par Enzo. Tout montant affiché doit
    passer par `eur.format` ou `hideable(texte, masque)` pour être masqué ;
  - l'appli installée sert sa dernière copie si le réseau met plus de 1,5 s (`service-worker.js`) : juste après
    une mise en ligne, fermer et rouvrir l'appli pour voir la nouvelle version.
  Pour tester le front : servir `frontend/`, intercepter l'API (réponses générées avec les fonctions du backend)
  et le screener avec Playwright, comme décrit dans « Commandes ».

- **Courbe de cours et présentation de la fiche (septembre 2026, demande d'Enzo).**
  - Courbe en tête de fiche (`priceChartBlock`, `drawPriceChart`) : 10 ans de clôtures quotidiennes via
    l'API `/prices/{ticker}` (`prices.py`, API chart de Yahoo, qui répond sur Render ; gardées 6 h). Cours non
    ajustés des dividendes (comme un courtier), divisions corrigées, pence de Londres ramenés en livres
    (`MINOR_CURRENCIES`). Périodes mémorisées (`settings.pricePeriod`) : 1S, 1M, 6M, YTD (depuis la clôture du
    31/12), 1A, 5A, 10A, Tout (octobre 2026, demande d'Enzo : 1S, YTD, Tout ; `priceStart`, départ = dernière clôture à
    la date de départ ou avant). « Tout » : `/prices` ajoute une clôture par mois avant les 10 ans quotidiens
    (`with_monthly_past`, `daily_from` = nombre de points mensuels) ; moyennes mobiles et analyse technique calculées sur
    la seule partie quotidienne. Fiche ouverte depuis une position (`openPosition` -> `nextLine` / `openedLine`) : « Ta
    ligne PEA : +x € sur la période, dividendes compris » sous la variation (`renderLineGain`, route `/portfolio/line`,
    `stats.line_gains` = `compute_attribution` sur la seule ligne, cours réels en euros comme Perf., gardée 10 min ;
    période commencée avant le premier achat -> « depuis ton premier achat » ; période sans cours de départ omise).
    Variation colorée sur la période, moyenne 200 jours et phrase de tendance (±2 % autour de la moyenne = « sans tendance
    nette »), prix juste actuel en pointillés seulement s'il reste entre 0,8 × le plus bas et 1,25 × le plus
    haut de la période (sinon il écraserait la courbe : cité dans la légende).
  - Puces sous les graphiques de la fiche (`lineChip`, choix d'Enzo) pour afficher / masquer chaque courbe :
    moyenne 200 j (allumable sur toutes les périodes) et prix juste sur la courbe de cours ; cours, prix juste
    et valeur intrinsèque sur l'historique du screener (remplacent la légende Chart.js). Une courbe éteinte
    le reste sur toutes les fiches (`settings.hiddenLines`). Puce grisée quand la courbe ne peut pas être
    tracée (prix juste trop loin de la courbe, pas encore relevé dans l'historique). Aussi sur la fiche réduite
    (ETF, crypto) avec le ticker Yahoo.
  - Présentation (`loadProfile`) : `longBusinessSummary` de Yahoo, en anglais, avec site et effectif, lien
    « Traduire en français » (Google Traduction). Seulement via quoteSummary, donc archivée par le screener
    dans `profiles/<ticker>.json` (un fichier par action : dans screener.json elle triplerait sa taille) ; un
    fichier n'est remplacé que par une présentation non vide. Une analyse en direct l'apporte directement.
    Les fiches se remplissent au fil des réanalyses (3-4 jours pour tout l'univers).
    En français (octobre 2026, demande d'Enzo) : `screener/translate_profiles.py`, étape du workflow de nuit (800
    par nuit, 20 min), traduit par l'API publique de Google Traduction (`translate_a/single`, client gtx, gratuite
    et sans clé, morceaux de 1 500 caractères coupés entre deux phrases) et range `summary_fr` + `summary_fr_of`
    (empreinte du texte anglais traduit) dans le même fichier. `save_profile` garde la traduction tant que le texte
    anglais ne change pas (`keep_translation`), sinon chaque réanalyse l'effacerait. La fiche lit d'abord le
    fichier archivé (seul à avoir le français), original anglais repliable ; sans traduction, anglais + lien.
    Service injoignable depuis le conteneur de dev : vérifier le premier passage de nuit.

- **Prix juste dans l'historique hebdomadaire (septembre 2026).** 6e valeur des relevés de `history.json`
  (`update_history`), calculée avec les hypothèses standard ; les relevés plus anciens restent à 5 valeurs et
  le front lit `p[5] ?? null`. Graphique « Historique du screener » : cours, prix juste (bleu, tirets) et
  valeur intrinsèque (orange, pointillés).

- **Performance et risque (septembre 2026, demande d'Enzo, sous-onglet « Perf. » du Portefeuille).** `stats.py`,
  route `/portfolio/stats?benchmark=` (gardée 6 h, recalculée après chaque écriture dans le Sheet), chargée à la
  première ouverture de l'onglet (cours Yahoo de chaque titre sur 5 ans).
  - Périodes (1 mois, depuis le 1er janvier = depuis la clôture du 31/12, 1, 3, 5 ans, début) en performance
    **pondérée par le temps** (TWR) : rendement du jour = (valeur − flux du jour) / valeur de la veille − 1, flux =
    achats (+), ventes et dividendes (−). Le dividende est donc un gain, comme dans un indice dividendes réinvestis.
    Base = onglet Historique + point du jour tiré des positions (comme `withLivePoint`). Période indisponible si
    l'historique commence après sa date de départ. Gain en euros = valeur fin − valeur début − flux.
    Le TRI (`returns.py`) reste affiché en haut : il répond à « combien a rapporté mon argent ».
  - Risque sur 12 mois : volatilité (écart-type quotidien × √252, seulement les écarts ≤ 5 jours entre relevés,
    au moins 40), Sharpe (taux sans risque 2 %, au moins 6 mois d'historique), bêta face à l'indice choisi ; pire
    baisse et baisse actuelle depuis le début, les mêmes pour l'indice.
  - Contribution par ligne (enveloppe, titre) : gain = valeur actuelle − quantité au départ × clôture Yahoo en euros
    − flux ; en points = gain / capital moyen de Dietz modifié du portefeuille (la somme des lignes = total). Cours de
    départ manquant : ligne signalée (`missing`), comptée comme achetée pendant la période.

- **Analyse d'actions (septembre 2026, demande d'Enzo).**
  - Consensus des analystes et date des résultats (`_fill_consensus` dans `data.py`, quoteSummary seulement, donc
    surtout via le screener) : objectif moyen / bas / haut ramenés en unité principale (pence -> livres), ignorés
    hors de 0,2 à 5 fois le cours ou sous 3 analystes ; recommandation moyenne 1 à 5. Champs du screener
    `target_price`, `target_low`, `target_high`, `recommendation`, `analyst_count`, `earnings_date`. Potentiel vs
    cours recalculé dans le front (le cours change chaque nuit). Lignes de la Valorisation (`consensusRows`) et
    carte « Résultats à venir » (Suivi > Revenus : positions + watchlist, 45 jours devant, 7 derrière).
  - Comparaison côte à côte (`renderCompare`, vue `view-compare`) : bouton « ⇄ Comparer » en haut de la fiche,
    4 actions au plus (`settings.compare`, la plus ancienne sort), meilleure valeur de chaque ligne en couleur
    d'accent (pas en vert : « −21 % » n'est pas une bonne nouvelle parce que c'est le moins pire), noms courts
    (`shortName` retire les formes juridiques). Raccourci « Comparer (n) » dans le Marché.

- **Espèces (septembre 2026, choix d'Enzo : versements dans Opérations).** Types `Versement`, `Retrait`,
  `Intérêts` dans l'onglet Opérations (`CASH_TYPES`, `cash_row` : sans ticker, quantité 1, montant en prix
  unitaire, formules des montants gardées). Liste stricte de la colonne Type complétée à la première écriture
  (`ensure_operation_types`). Lus à part (`Ledger.cash`, `read_cash`) : `Ledger.operations` ne contient que
  achats / ventes / dividendes, sinon le TRI et la performance prendraient un versement pour un dividende.
  Solde (`cash.py`) = versements − retraits + intérêts − achats + ventes + dividendes, pour les comptes ayant
  au moins un versement ; le plus bas solde négatif = versements manquants (compte « incomplet », non compté).
  Plafond PEA sur les versements réels quand il y en a (`pea_deposits`), sinon estimé d'après les achats.
  Import CSV Trade Republic : catégorie CASH (hors dividendes) regroupée par jour, enveloppe et sens (le compte
  titres TR est aussi un compte courant : cartes, virements) ; doublon d'espèces = même jour et même montant au
  centime. Les espèces ne sont pas dans l'onglet Historique ni dans la performance (titres seulement).
  Intérêts (octobre 2026, demande d'Enzo) : montant **brut** en prix unitaire et prélèvements du courtier en
  Taxes (net = brut − taxes) ; `CashMovement.gross` / `taxes`. Impôt du CTO (`compute_realized(cash=...)`) :
  + brut × flat tax de l'année − prélevé (`interest_tax_remaining`), intérêts du PEA ignorés. Les intérêts
  importés avant étaient nets : doublon reconnu sur le brut ou le net (`Entry.net`).

- **Patrimoine et projection (septembre 2026, choix d'Enzo : assurance-vie et PER en valeur saisie à la main).**
  Onglet `Épargne` (`SAVINGS_HEADERS` : nom, montant, type Livret / Assurance-vie / PER / Autre, versé, mis à
  jour) ; l'ancien onglet `Livret` reste lu (nom et montant seulement, autres colonnes ignorées) et est renommé
  et complété à la première sauvegarde depuis l'appli (`save_savings`, route `/savings`). Éditeur dans
  Répartition > Épargne et patrimoine : la date de la valeur passe à aujourd'hui quand la valeur change, rappel
  après 90 jours. Patrimoine financier = titres + espèces + épargne.
  Projection (front seul, `projectValues`) : capital de départ + versement mensuel, rendement constant
  capitalisé chaque mois, en euros d'aujourd'hui par défaut ((1 + r) / 1,02 − 1), scénarios à ±2 points (ordre
  de grandeur, pas une probabilité), objectif facultatif, revenu possible par la règle des 4 %. Réglages dans
  `settings.projection`. Montants arrondis à l'euro.
  Hausse du versement (octobre 2026, demande d'Enzo) : `settings.projection.raise`, % par an appliqué chaque
  année (`monthlyAt` : 200 € à +3 % -> 269 € la 11e année), diminué de l'inflation en euros d'aujourd'hui comme
  le rendement ; total versé par année dans `paidValues`. Choisi plutôt que des paliers (saisie plus lourde).

- **Actualités de la fiche (octobre 2026, demande d'Enzo).** `news.py`, route `/news/{ticker}?name=` (gardée
  1 h, échecs non gardés) : flux RSS de Google Actualités en français (`"<nom>" when:30d`), sinon recherche Yahoo
  (anglais). Nom d'usage sans forme juridique (`company_name`) ; un titre n'est gardé que s'il cite l'entreprise
  (`mentions` : premier mot du nom s'il est distinctif, sinon les deux premiers : « Air Liquide », « Société
  Générale »), liens https seulement, doublons de titres retirés, 8 au plus. Rubrique repliée sous « À propos »
  (`loadNews`). Google et Yahoo étant bloqués depuis le conteneur de dev, lecteurs testés sur des extraits au
  format des flux : vérifier sur l'appli en ligne après une mise en ligne.

- **Cours de secours (octobre 2026).** GOOGLEFINANCE ne connaît pas tous les ETF européens (Amundi MSCI
  World IT, LU0533033667, offert par Trade Republic) : la ligne restait à « N/A », hors du total, et le relevé de
  nuit (`snapshot_totals`) refusait tout le relevé, donc la courbe n'avançait plus. `fill_missing_values`
  (`prices.py`) valorise une ligne sans cours sur la dernière clôture Yahoo en euros (`yahoo_price_eur`, gardée
  1 h) dans l'aperçu, le rendement et le relevé ; `quote_source = "Yahoo"` affiché « cours Yahoo » sur la
  ligne. Sans cours Yahoo non plus, pas de relevé (jour manquant plutôt que total faux). Quantités sous 1e-9
  ignorées (`QUANTITY_EPSILON` : Bitcoin vendu en totalité à « -0,00 € »).

- **Divisions et actions gratuites (octobre 2026, compte-rendu « ce qui manque » validé par Enzo).** Types
  `Division` et `Actions gratuites` (`workbook.SHARE_TYPES`) : colonne Quantité = actions reçues (négative pour un
  regroupement), prix 0, montant net 0. Formules Positions : E2 les ajoute, F2 les passe dans la branche achat
  (quantité en plus, coût inchangé) ; anciens Sheets mis à niveau par `ensure_position_formulas`
  (`is_old_quantity_formula`). Côté Python, **deux listes** dans le `Ledger` :
  - `operations` = `apply_splits(raw)` : sans divisions, quantités d'avant chaque division ramenées sur la base
    d'aujourd'hui (rapport = (détenu + reçu) / détenu, par compte). Pour les montants (PRU, plus-values, TRI,
    espèces, dividendes à venir) et les calculs sur cours **corrigés** des divisions (`download_closes` : comparaison
    à un indice, graphique des achats) ;
  - `raw` = telles que saisies, divisions comprises : pour les calculs sur cours **réels** (`eur_closes` remet les
    cours non corrigés via `unsplit` : `history.reconstruct`, contributions de `stats.py`) et pour les doublons à
    l'import (`read_operations(raw=True)`). Ne pas mélanger : quantités ramenées x cours réels = faux avant la division.
  Saisie (`_add_shares`) : titre détenu dans ce compte à cette date ; le formulaire calcule les actions reçues depuis
  la parité et la quantité actuelle (`/settings` renvoie `holdings`). Import CSV Trade Republic : `BONUS_ISSUE`
  -> Actions gratuites (`shares` = actions reçues) ; autres `CORPORATE_ACTION` (format inconnu) toujours signalées.
- **Transactions (octobre 2026), aujourd'hui Suivi > Opérations.** (`transactions.py`, routes
  `/transactions`, `/transactions/update`, `/transactions/delete`). Une ligne = son numéro dans l'onglet + son
  empreinte (`fingerprint` : date, type, titre, quantité, prix) ; le serveur refuse si la ligne ne correspond plus
  (Sheet modifié à la main entre-temps). Correction = `add_operation(row=...)`, mêmes contrôles que la saisie, la
  ligne corrigée exclue du calcul de la quantité détenue. Après écriture : courbe reconstituée depuis la plus
  ancienne des deux dates. Liste dessinée au premier passage dans Suivi (`txListReady`) : `transactions` seul ne
  suffit pas, la carte « Ton journal » d'une fiche la charge aussi pour ses motifs sans la dessiner.
- **Variation du jour et effet du change (octobre 2026).** `daily.py`, route `/portfolio/daily` (10 min). Variation
  = valeur de l'onglet Positions x variation Yahoo des deux dernières clôtures (titre et taux de change), corrigée
  des achats / ventes de la séance (`line_day_change`). Effet du change = valeur x (1 - taux payé / taux actuel),
  taux payé = coût en euros / coût en devise, chaque achat converti au taux Yahoo de son jour (les imports TR sont en
  euros sans taux). Seule la devise de **cotation** compte (un ETF en euros n'en a pas). `HoldingLine.quantity`
  ajouté (onglet Positions). Front : ligne « Aujourd'hui » (`renderDaily`), tri « Jour » des positions (`dailyKey` =
  enveloppe|ticker), cases de la carte « Ta position », carte « Effet du change » de l'onglet Perf.
  Limite : une ligne vendue en totalité dans la séance n'est plus dans Positions, donc pas comptée.
- **Journal de trading et analyse technique (octobre 2026).** `journal.py`, onglet « Journal » créé au premier
  enregistrement, une ligne par titre (thèse, objectif, stop dans la devise de cotation, horizon, date de revue,
  bilan) ; routes `/journal`. Carte « Ton journal » dans la fiche (`renderJournalCard`, écarts au cours, motifs
  Pourquoi / Terme des opérations), alertes de prix proposées sur l'objectif et le stop (`journalAlerts`, sans
  doublon), Suivi > Journal (`renderJournalList`). Analyse technique calculée dans le front
  sur les clôtures de `/prices` (`technicals` : RSI de Wilder 14 j, moyennes 50 / 200 j et dernier croisement sur
  un an, plus haut / bas sur 252 séances, momentum 1 / 3 / 6 / 12 mois), rubrique `pillar` sous la courbe, puce
  « Moyenne 50 j ». Ton prudent : jamais un signal d'achat ou de vente.

- **Ratios complémentaires du screener (octobre 2026, demande d'Enzo).** `metrics.py` (fonctions pures, bornées :
  hors bornes -> None). Depuis les comptes archivés par `financials.py` (`archive_metrics(years)`) : **ROIC** = résultat
  opérationnel x (1 - impôt effectif, 25 % par défaut, borné 0-50 %) / (fonds propres + dettes long et court terme -
  trésorerie), dette absente = 0, pas de ROIC si capital investi <= 0 ; médiane sur 5 exercices (au moins 3) ;
  **couverture des intérêts** ; **croissance du chiffre d'affaires** (`cagr` : 5 ans, sinon 3 au moins, départ et fin
  positifs). **Croissance du BPA** dans `historical_pe` (`eps_cagr`, BPA de chaque exercice sur la base d'actions
  actuelle via `adjusted_shares`). Depuis Yahoo du jour : **dette nette / EBITDA** (`CompanyFinancials.ebitda`, converti
  avec la dette) et **rendement du cash-flow libre** : on garde `fcf_per_share` (cash-flow libre / (capitalisation /
  cours), devise de cotation seulement) et le rendement est recalculé avec le cours (`refresh_with_price`,
  `fcfYieldOf` dans le front). Banques / assurances : seulement la croissance. Nouvelles lignes archivées
  (`short_term_debt`, `cash`, `pretax_income`, `income_tax`, `interest_expense`) : le ROIC et la couverture n'existent
  qu'après le prochain passage hebdomadaire de l'action dans `financials.py` puis sa réanalyse. `evaluate_company(cf,
  pe_history, years)` ; l'API lit l'archive entière (`_archive`). Front : rubrique **Croissance**, ROIC prioritaire sur
  le ROE pour la couleur de Rentabilité, dette nette / EBITDA prioritaire sur dette / fonds propres pour la Santé
  financière (seuils 1,5 / 3 : `NET_DEBT_LOW/HIGH`), filtres et tris du screener, lignes de la comparaison, lexique.

- **Concentration et rééquilibrage (octobre 2026, demande d'Enzo).** Tout dans le front, sans toucher au Sheet.
  Concentration (`concentrationOf`, carte de l'onglet Répartition, `renderConcentration`) : poids par titre, PEA et
  CTO additionnés (`holdingsByTitle`) ; plafonds sur l'appareil (`settings.concentration`, 15 % par action, 40 % par
  secteur) ; un ETF n'est jamais une ligne concentrée ; secteurs avec le contenu des ETF quand il est chargé
  (`lookthroughRows`) ; entreprise trop lourde en direct + via les ETF (`companyExposure`, extrait de `renderExposure`) ;
  nombre effectif de lignes = 1 / somme des poids² sur les actions en direct ; `trimSuggestion` (vendre l'excédent
  réinvesti ailleurs, ou investir ailleurs sans vendre) ; phrase quand le plafond est inatteignable faute de lignes.
  Alertes dans « À regarder » de l'Accueil (`concentrationAlerts`, regroupées au-delà de 2 lignes) fusionnées avec celles du serveur
  (`renderAlertsList`, `serverAlerts`). Rééquilibrage (`rebalancePlan`, mode « Rééquilibrer » de l'allocation,
  `settings.allocMode`) : écart = cible x (valeur des poches ciblées + versement) - valeur ; ventes d'une poche dans
  l'ordre PEA, CTO en moins-value, CTO du plus petit au plus grand % de plus-value (`sellOrder`) ; impôt = plus-values
  nettes des ventes du CTO x PFU ; avertissement quand une poche à acheter n'a de lignes que dans une autre enveloppe
  que les ventes. Poches sans cible exclues. Écart sous 1 % du portefeuille marqué facultatif.

- **Rendement sur PRU et revenu annuel (octobre 2026, demande d'Enzo).** `compute_calendar` renvoie `lines` (revenu
  projeté sur 12 mois par enveloppe et titre, dividende par action en devise de cotation). Front, onglet Revenus :
  carte « Rendement de tes lignes » (`renderYieldCard` : revenu / investi = sur PRU, revenu / valeur = au cours, par
  ligne via `holdingOf` ; revenu dans 5 ans = somme des revenus x (1 + croissance du dividende sur 5 ans du screener,
  bornée à ±20 %, 0 si inconnue)^5) et « Revenu annuel » (`renderIncomeCard` : dividendes et intérêts bruts perçus par
  année d'après `/portfolio/realized`, 8 ans au plus, plus la projection des 12 mois ; croissance de la dernière année
  complète sur la précédente).

- **Export CSV et récap fiscal (octobre 2026, demande d'Enzo).** CSV créés dans le front (`downloadCsv` : point-virgule,
  virgule décimale, dates JJ/MM/AAAA, UTF-8 avec BOM pour Excel) : opérations affichées dans l'écran Transactions
  (`exportTransactions`) et récap fiscal d'une année (`exportTaxRecap` : cases, ventes, dividendes). `dividend_tax`
  renvoie aussi `ir_withheld` (acompte de 12,8 % prélevé en France), `social_withheld` et `credit` (retenue étrangère
  dans la limite de la convention) ; `declaration_boxes` (CTO seulement) : 2074 cessions / acquisitions, 3VG / 3VH,
  2DC, 2AB, 2CK, 2TR. Carte « Pour ta déclaration N+1 » sous l'année (`taxRecap`). Cases indicatives : l'IFU fait foi ;
  prélèvements retenus sur les intérêts non ventilés (pas dans 2CK) ; moins-values antérieures non déduites ;
  mention prudente du formulaire 3916 (compte à l'étranger) sans affirmer le cas de chaque courtier.

- **Navigation en 5 onglets (octobre 2026, maquette validée par Enzo).** Barre du bas : Accueil (`view-home`, s'ouvre
  en premier, URL sans `#`), Portefeuille (`#portfolio`), Marché, Suivi (`#suivi`), Plus (`view-settings`, `#settings`).
  `showView` accepte aussi `briefs` (sans bouton : Plus reste allumé) et `transactions` (ancien lien -> Suivi) ; les
  raccourcis entre onglets passent par `data-goto="vue:sous-onglet"`. Blocs déplacés en gardant leurs IDs (le rendu par
  ID continue de marcher) :
  - Accueil : `#privacy-toggle`, carte valeur (`#total-value`, `#day-change`, mini-courbe `renderSpark` sur un an,
    `#total-gain`, `#total-returns`), « À regarder » (`renderAlertsList` / `watchItems` : concentration, alertes du
    serveur, thèses dont la revue est passée, résultats à 7 jours de titres détenus ; remplace la cloche et
    `updateAlertsDot`) ; bouton ✕ « Masquer » par ligne (`settings.hiddenWatch`, clé -> date, sur l'appareil : clé sans les
    chiffres du jour, `conc:<titre>`, `secteur:<label>`, `revue:<ticker>:<date>`, `resultats:<ticker>:<date>` ; réapparaît après
    90 jours ou si la date change ; « Tout réafficher »), tuiles `renderHomeTiles` (prochain dividende estimé, revenu 12 mois et % sur PRU), alertes de prix.
    Salutation Bonjour / Bonsoir + nom de `/me` (`loadMe`). Accueil et Portefeuille chargent ensemble (`setPortfolioStatus`).
  - Portefeuille : enveloppes, espèces, « + Opération », courbe, sous-onglets Positions / Perf. / Répartition. Revenus et
    Fiscalité -> Suivi ; épargne, projection et allocation -> pages de Plus (`patrimoine`, `projection`, `goals`, message
    `needs-portfolio` sans portefeuille chargé). La courbe est redessinée à l'ouverture de l'onglet (dessinée cachée).
  - Suivi : bouton Importer (`#imp-panel`), sous-onglets Opérations (`#tx-ops`, chargées à la première visite, relues après
    un `loadPortfolio`), Journal, Revenus, Fiscalité (`showSuiviTab`). L'écran Transactions plein écran n'existe plus.
  - Plus : carte Affichage (`settings.detail` Essentiel / Complet -> `html[data-detail]`, les éléments `.adv` sont masqués
    en Essentiel : onglet Perf., `#exposure-block`, `#stock-tech` ; Essentiel met aussi le Marché en Simple ; Complet par
    défaut) et A− / A+ qui parcourent `textSize`. Groupes Mon patrimoine, À lire (Briefs, `#briefs-entry` affiché s'il y
    a des briefs), Réglages, Compte, Aide. Le titre « Plus » est masqué sur une page.
  - Accessibilité : texte courant d'au moins 13 px (petites étiquettes 12 px), zones à toucher de 44 px (onglets, en-têtes,
    retour), `aria-current` sur l'onglet actif. `nav.tabbar` en `z-index: 20` : les sous-onglets collants (`.seg`,
    z-index 5) passaient par-dessus la barre du bas quand ils arrivaient en bas de l'écran.
  Tout texte qui renvoie à un réglage dit « Plus > … » (plus « Réglages », qui désigne aussi l'onglet du Sheet).

- **Test du front et alerte de nuit (octobre 2026, demande d'Enzo).**
  - `tests/test_front.py` + `tests/front_bench.py` : vraie API (TestClient) sur un faux Sheet (Air Liquide, Apple, LVMH,
    journal à relire, historique jusqu'à la veille), `tests/fixtures/screener_sample.json` (12 actions figées, aussi
    servi à l'API via `main._screener_data`), yfinance et requests coupés (`cut_network`, même sur la CI qui a
    internet : test identique partout), cours simulés. Parcours : Accueil (valeur 6 346,80 €, À regarder, masquer,
    tuiles), Portefeuille (3 lignes, Perf., Répartition, fiche puis retour), Marché, Suivi (4 rubriques), pages de
    Plus, Essentiel / Complet, lien direct `#suivi`. Échoue sur toute `pageerror` ou réponse 5xx de l'API. CI :
    `playwright install --with-deps chromium` et `FRONT_TESTS_REQUIRED=1` (échec au lieu d'ignorer). Chart.js
    téléchargé par Python avant la coupure, ou `CHART_JS_PATH`. A trouvé dès sa première exécution la liste
    Suivi > Opérations vide après l'ouverture d'une fiche (`txListReady`). À enrichir avec chaque nouvel écran.
  - Nuit : chaque étape de `screener.yml` a un `id` ; dernière étape `if: always()` qui passe `OUTCOMES`
    (« nom=outcome; ... ») à `screener/night_report.py` (bibliothèque standard seulement) : ntfy au sujet `NTFY_TOPIC`
    si une étape est `failure` / `cancelled` (les `continue-on-error` gardaient le workflow vert, donc aucun mail
    GitHub), avec les étapes pas lancées et le lien du run. Détails privés (noms, tickers) par `add_detail` dans le
    fichier `NIGHT_REPORT` (journaux GitHub publics). `snapshot.py` y écrit chaque relevé impossible et termine en
    échec (`sys.exit`) après avoir traité tous les utilisateurs.

- **Budget (octobre 2026, demande d'Enzo, administrateur seulement).** Comptes du mois tirés du relevé de son compte
  courant Crédit Agricole. La catégorisation reste sur son PC (tâche planifiée « maj-suivi-bancaire » : `update_suivi.py`,
  règles apprises, validation des « À catégoriser » avec Claude, `outputs.xlsx` jamais recréé) ; `scripts/envoyer_budget.py`
  (bibliothèque standard + openpyxl) lit ensuite `outputs.xlsx` (un onglet par catégorie, en-têtes ligne 2, colonnes A à D ;
  Résumé ignoré ; Revenus -> `revenu` avec la colonne D en catégorie ; Investissement, Virements internes à part ;
  « À categoriser » -> `a_categoriser`, compté dans les dépenses) et POST `/budget/import` avec le code administrateur
  (`PORTFOLIO_CODE` ou `code_acces.txt` à côté du fichier). `budget.py` **remplace** l'onglet « Budget » du Sheet à chaque
  envoi (opération reclassée suivie, renvoi sans doublon) ; pas de dédoublonnage (deux virements identiques le même jour
  sont réels) ; envoi de moins de la moitié des lignes rangées refusé sans `--force`. Écrit en RAW. `GET /budget` ajoute
  les versements saisis par mois (`deposits_by_month`) pour signaler un virement « Investissement » sans versement.
  Front (Plus > Budget, `#budget-entry` affiché si `/me` dit admin, `renderBudget`) : mois civils faits d'après la date
  (le fichier n'est pas trié), ouverture sur le **dernier mois complet** (choix d'Enzo : un mois relevé à moitié a son
  loyer sans ses revenus), dernier mois complet seulement si le relevé atteint ses 3 derniers jours et a été envoyé après
  sa fin ; moyennes sur les 12 derniers mois complets ; graphique SVG maison (pas Chart.js) ; ligne « À regarder » tant
  qu'il reste des opérations à catégoriser (clé `budget:<date d'envoi>`).
  Vue Année (octobre 2026, demande d'Enzo) : bouton Mois / Année (`settings.budgetView`), année civile du mois affiché
  (`budgetYearHtml`, `budgetSum`). Totaux de l'année en cours mois incomplet compris ; moyennes par mois (phrase, « €/mois »
  des catégories, pointillés du graphique) sur les mois complets seulement ; comparaison à l'année précédente sur les mois
  complets **des deux années** (2025 commencée en mars : mars à septembre face à mars à septembre), pastilles « vs 2025 »
  au-delà de ±25 % et 30 €/mois. Graphique de janvier à décembre (mois touché -> vue Mois), tableau « Année par année »
  dès 2 années, investissement vérifié mois par mois. Vrais relevés jamais dans le dépôt (public) :
  tests et banc avec des libellés inventés. Vérifié sur le vrai fichier (local) : 865 opérations, totaux par catégorie
  identiques au Résumé (20 965,32 € de dépenses ; la seconde ligne « TOTAL DÉPENSES » à 19 219,88 € du Résumé est fausse).
  Envoi automatique (octobre 2026) : la tâche planifiée Claude ne peut **pas** envoyer (son bac à sable bloque Render :
  `Tunnel connection failed: 403`, et les « Sites autorisés » de Claude ne concernent que le navigateur). L'envoi est
  fait par le Planificateur de tâches Windows du PC d'Enzo, tâche « Envoi budget appli » chaque soir à 21 h, qui lance
  `envoyer_budget.bat` (`cd /d "%~dp0"` puis `python envoyer_budget.py outputs.xlsx >> envoi_budget.log`) ; renvoyer
  chaque soir est sans effet quand rien n'a changé (l'onglet est remplacé). La tâche Claude lit seulement la fin de
  `envoi_budget.log` pour signaler un échec. Premier envoi réussi le 02/10/2026 : 892 opérations.

- **Budget sans le PC (novembre 2026, demande d'Enzo).** Le budget n'avançait que si son PC tournait (rien du 06/10 au
  05/11/2026). Désormais : Enzo dépose l'export Excel du CA dans un dossier Drive (depuis son téléphone), partagé en
  lecture avec le compte de service ; lien saisi dans Plus > Budget (clé `budget_folder` de Réglages). `budget_import.sync`
  (bouton « Chercher les nouveaux relevés », et `notify.py` matin et soir via `/budget/sync`) lit les fichiers pas encore
  traités (clé `budget_files` : id -> date de modification, lecture seule sur Drive, rien n'est déplacé ; un Google Sheet
  converti à l'envoi est exporté en xlsx), catégorise et **ajoute** à l'onglet Budget, qui devient la référence.
  `budget_rules.py` = portage de `update_suivi.py` : clé du libellé (`extract_key`) **sans la date de fin** (avant, une règle
  apprise « <commerce> 23/12 » ne reconnaissait que le paiement de ce jour-là), règles exactes puis motifs (regex) dans l'ordre de
  l'onglet « Règles budget » (le premier gagne), virement perso reçu -> Revenus / Remboursement. Règles jamais dans le dépôt
  (noms de proches) : onglet créé une fois depuis `regles_budget.json` du dossier (225 exactes + 75 motifs migrés le
  06/11/2026, 905 des 909 opérations retrouvées dans la même catégorie ; les 4 autres, un même libellé rangé
  différemment selon les fois, déjà ambiguës avant). Dédoublonnage par **nombre d'occurrences** de (date, libellé sans retours à la ligne, montant) :
  deux virements identiques le même jour restent deux, deux exports qui se chevauchent ne doublent rien. Colonne H « Clé »
  de l'onglet Budget pour une opération à catégoriser (le libellé de la colonne B a perdu ses retours à la ligne, dont
  dépend la clé). Validation dans l'appli (`/budget/categorize`, ligne vérifiée par date / libellé / montant) :
  catégories déjà utilisées proposées, « Toujours ainsi » ajoute une règle exacte et range les autres opérations de même clé.
  Estimation donnée à Enzo : 5 à 15 % des opérations d'un mois à ranger à la main (nouveaux commerces), davantage en voyage.
  `/budget/import` (ancien envoi d'`outputs.xlsx`) refusé une fois le dossier configuré, sauf `force` : la tâche Windows de
  21 h aurait remplacé l'onglet. L'ancienne section ci-dessus (PC, `envoyer_budget.py`) reste pour l'historique.
  Numéros de référence retirés de la clé (novembre 2026, bug signalé par Enzo : son salaire redemandé chaque mois, le
  virement porte un numéro qui change) : `strip_references` dans `clean_key`, appliqué aussi aux règles exactes déjà
  apprises (une règle « <employeur> 26340004 » reconnaît le mois suivant). Un mot d'au moins 3 chiffres perd ses chiffres
  et n'est gardé que s'il lui reste 3 lettres ; une clé qui deviendrait vide reste telle quelle.
  Revenus détaillés (même demande) : chaque type de revenu (Salaire, Remboursement...) se déplie sur ses opérations
  (`budgetRevHtml`, `details.bud-rev`), avec « Corriger » qui ouvre le formulaire de « À catégoriser » (`budgetFormFields`,
  « Toujours ainsi » décoché) ; listes de sous-catégories écrites une fois dans la page (`budgetSubLists`).
  Carte Drive en haut de la page tant que le dossier n'est pas configuré, puis en bas, sous le budget (demande d'Enzo).
  Export du CA du 06/11/2026 (téléchargé depuis le téléphone) : en-tête « Date d'opération » au lieu de « Date »,
  montants en texte « 1,638.26 » (virgule des milliers), livrets à la suite du compte de dépôt (lus comme avant :
  virements internes des deux côtés). D'abord refusé ; `is_header` / `parse_amount` acceptent les deux formats, et un
  fichier illisible n'est plus retenu dans `budget_files` (relu tout seul après une correction). Vérifié sur le vrai
  fichier : 86 lignes, 75 nouvelles, 9 à catégoriser (12 %).
  Puis en ligne : « No module named 'openpyxl' » (il n'était que dans requirements-dev.txt, que Render n'installe pas ;
  tests et CI passaient). Ajouté à `backend/requirements.txt` ; `tests/test_dependances.py` vérifie que chaque import du
  serveur est dans cette liste.

- **Objectifs du budget (novembre 2026, demande d'Enzo : « je veux me les fixer moi-même dans l'appli »).** Carte « Vue
  d'ensemble » de Plus > Budget (`budgetGoalsHtml`, sous la carte du mois, aussi en vue Année sans objectifs) : besoins,
  envies, épargne (= solde, les virements vers le Livret A étant internes) en € et en % des revenus, face aux objectifs.
  Besoins par défaut = Logement, Courses, Transport, Voiture, Santé (`BUDGET_NEEDS`, exceptions `BUDGET_KIND_DEFAULTS` :
  frais bancaires besoin, salle de sport envie), modifiable par catégorie. Objectifs dans Réglages (clé `budget_goals`,
  `budget_goals.py`, route `POST /budget/goals`, renvoyés par `GET /budget`) : **paliers datés** (65 / 15 / 20 tant qu'il paie
  deux loyers, 55 / 15 / 30 après), somme 100 imposée, **plafonds** sur une ou plusieurs catégories en € par mois ou en %
  des revenus (Enzo : courses à 300 €, restos et bars comptés comme envies). Mois incomplet : % convertis en euros sur le
  plus grand des revenus déjà relevés et de la moyenne des 3 derniers mois complets. Chaque bloc se déplie sur ses catégories (pas les opérations,
  demande d'Enzo), l'épargne sur son calcul. Éditeur : repère = le **mois affiché** (`budgetRecent` ; une moyenne sur 3
  mois mêlait caution et frais d'agence d'octobre et un mois sans salaire : « toi : 152 % »), « toi : 48 % » sous chaque
  case, dépense du mois sous chaque plafond, bouton « Partir de mes dépenses » (`budgetSuggested`). Pistes (`budgetTips`, mois complets, 3 au plus, ton prudent) : épargne manquante (virement
  automatique le lendemain du salaire), besoins au-dessus (poids du logement), envie la plus chère, petites dépenses
  < 15 €, abonnements. Dépassement du dernier mois relevé dans « À regarder » (clé `budget-objectif:<mois>:<blocs>`).
  En haut du mois (`budgetStatusHtml`, demande d'Enzo) : « Objectifs atteints » / « n objectifs manqués », ou en cours de
  mois la part du mois écoulé, et une barre par bloc et par plafond (part du budget utilisée, part de l'épargne visée ;
  épargne négative avant le salaire -> « à venir »). Un plafond d'une seule catégorie s'affiche aussi sur sa ligne dans le
  détail du bloc (« Courses 339 € / 300 € ») et un plafond dépassé marque son bloc : Enzo trouvait les plafonds « sans
  lien avec l'objectif final ».
  Retour d'Enzo du 01/12/2026 (« gros pavé ») : la carte ne montre plus que les trois blocs (montant, barre, « 65 % / ≤ 60 % »
  et l'écart à droite) ; plafonds (`data-bud-block="caps"`, résumé « 1 dépassé ») et tickets resto, puis explications et
  pistes (`goalsmore`) sont repliés dessous.

- **Plan d'épargne : livret et investissement (décembre 2026, demande d'Enzo).** L'objectif Épargne du budget (un reste :
  revenus − dépenses) est scindé en une part livret (matelas de sécurité) et une part investissement. Réglages dans
  `savings_plan.py` (clé `savings_plan` de Réglages, `POST /budget/plan`, renvoyé par `GET /budget` dans `plan`, admin) :
  périodes datées de part du livret (70 % par défaut), part après le matelas (`after_cushion`, 0 = tout en investissement,
  None = garder), cible en mois de besoins (3), mois exclus de la moyenne, test de résistance (besoins en plus, revenu retiré
  de 380 €), changements datés (−290 € de besoins dès avril 2027), minimum par ordre d'ETF (200 €, règle Boursorama donnée
  par Enzo, non vérifiée), tickets resto par mois. Calculs dans le front, fonctions pures testées dans `test_front.py`
  (`page.evaluate`) : `cushionRefMonths` (3 derniers mois complets non exclus), `planShift` (un changement commencé avant les
  mois de référence est ignoré : déjà dans les moyennes), `cushionCovered`, `projectCushion` (mois par mois, cible = mois de
  besoins du mois, donc plus basse après la fin d'un loyer), `etfOrderPlan` (sous le minimum : un ordre tous les n mois),
  `livretShare`. Carte « Matelas de sécurité » sous la vue d'ensemble (`budgetCushionHtml`) : date estimée **d'après
  l'objectif d'épargne** du palier (choix d'Enzo ; les besoins en plus se prennent alors sur les envies), et en petit au
  rythme réel des 3 mois (rev − dep, ajusté du test). Bloc Épargne : visé livret / investissement, versé = virements
  « Investissement » du relevé + variation des soldes des livrets (`livretSavedIn` : un virement interne n'a pas de sens
  dans l'onglet Budget, montant toujours positif). Tickets resto (`budgetVoucherHtml`) : informatifs, à côté du plafond
  qui contient Courses (sinon dans le détail des besoins), jamais dans revenus / besoins / épargne.
  Retour d'Enzo le jour même (« ce gros pavé n'est pas agréable à voir ») : carte réduite à l'essentiel (mois couverts,
  barre, trois chiffres « Plein vers / Vers le livret / Ordre d'ETF »), explications et mois de référence repliés dans
  « Détail du calcul ». Ses 3 derniers mois (août à octobre, emménagement à Paris) donnaient 3 087 €/mois de besoins pour
  ~1 600 € réels : `needs_override` (besoins par mois fixés à la main, vide = moyenne) dans les réglages du matelas.
  « Plein vers » qui ne bougeait pas (02/12/2026, signalé par Enzo) : pas un bug de recalcul, la fin d'un loyer en avril 2027
  (−290 €) fait tomber la cible à 3 x 1 310 = 3 930 € ce mois-là, atteinte en avril dès ~45 % de part du livret. « Détail du
  calcul » dit maintenant la cible du mois atteint, la date sans ce changement (`byGoalPlain`) quand elle diffère, et les
  revenus retenus mois par mois (moyenne des mêmes mois de référence, puces affichées même avec besoins fixés à la main).
  Besoins fixés à la main : `needs_override_from` (mois de la saisie, mis à jour par le front quand le montant change) sert
  de fin du « déjà compté » à la place des mois de référence ; avant, le −290 € d'avril disparaissait dès qu'avril entrait dans
  les mois de référence alors que les 1 600 € fixés comptaient encore les deux loyers (réglage sans date : décembre 2026).
  Matelas plein (demande d'Enzo) : carte réduite à une ligne repliable (`bud-cushion-full`, « Plein · 3,8 mois couverts · 2 700 € »).
  Test de résistance expliqué (02/12/2026, Enzo ne comprenait ni le 380 € ni « besoins en plus ») : phrase d'intro, champs
  renommés « Dépenses obligatoires en plus, par mois » et « Perdre un revenu de … € / mois », une aide sous chacun.
- **Soldes des comptes (décembre 2026, demande d'Enzo).** `balances.py`, onglet « Soldes » (date, compte, solde, source
  relevé / manuel, ajouté le), une ligne par relevé ; **le plus récent gagne**, quelle que soit la source. Les relevés du CA
  y écrivent (`bank_balances.refresh` -> `add_statement`, sans doublon) ; les anciens relevés du dossier sont relus une fois
  (`backfill`, clé `bank_balances_backfill`) ; la clé `bank_balances` reste lue comme un point « relevé ». Rôles (clé
  `balance_accounts`, défaut : Livret A et Livret Jeune matelas, Compte courant courant, Carte ticket resto info) :
  matelas et epargne dans le patrimoine (livrets), courant dans le patrimoine, info compté nulle part (ni patrimoine), masque.
  Routes `GET /bank` (tous), `POST /bank/balance`, `POST /bank/accounts`. Page Plus > Soldes (`renderBalances`, en tête de
  « Mon patrimoine ») : nouveau solde par compte (champ texte, virgule acceptée), variation depuis le relevé précédent,
  historique. **Pas de rappel ni de notification** (choix d'Enzo) : seulement « mis à jour il y a n jours » (`daysAgo`),
  aussi sur l'Accueil et Épargne et patrimoine (l'ancien « dépose un relevé plus récent » en rouge a disparu).

- **Budget ouvert aux amis (décembre 2026, demande d'Enzo).** Toutes les routes `/budget*` passent de `require_admin` à
  `require_access` (chacune ne touche que le Sheet du code d'accès) ; restent administrateur `/budget/import` (ancien envoi
  d'`outputs.xlsx`) et `/budget/sync-all` (passage matin et soir de `notify.py` sur chaque utilisateur qui a un dossier,
  journal numéroté sans nom). Entrée Plus > Budget affichée pour tous. Garde-fous :
  - **dossier vérifié** (`budget_import.check_owner`) : le dossier doit avoir un propriétaire commun avec le Sheet (Drive
    `owners.permissionId`), sinon le lien du dossier d'Enzo suffirait à un ami pour importer ses relevés. Drive partagé
    (sans propriétaire) refusé. Vérifié seulement à l'enregistrement du lien (le dossier d'Enzo, déjà réglé, n'est pas revérifié) ;
  - **toutes les banques** (`budget_rules.read_generic`) : CSV (UTF-8 ou Windows-1252, séparateur deviné) ou Excel autre que
    le CA ; ligne d'en-tête cherchée dans les 40 premières, colonnes reconnues par nom normalisé (`DATE_COLUMNS`,
    `LABEL_COLUMNS`, `AMOUNT_COLUMNS`, ou Débit / Crédit ; State de Revolut, Fee ajouté). L'export Excel du CA passe
    toujours d'abord par `read_export`. Clé des libellés des autres banques par `generic_key` (sans préfixe CARTE / PRLV
    SEPA, dates ni numéros de carte : « CARTE 03/11/26 CARREFOUR CB*1234 » -> « carrefour »), `Line.generic`, `line_key` ;
    formats testés sur des extraits au format BoursoBank, Société Générale, Fortuneo, Revolut, à confirmer sur de vrais fichiers ;
  - **règles de départ** (`DEFAULT_RULES`, enseignes courantes) écrites dans l'onglet « Règles budget » d'un nouvel
    utilisateur sans `regles_budget.json` ; Enzo a déjà son onglet, inchangé ;
  - **plan d'épargne neutre** : `savings_plan.OWNER_DEFAULTS` (fin de loyer en avril 2027, revenu de 380 €) seulement pour
    l'administrateur (`owner=user.admin`) ; les autres partent sans ajustement ;
  - soldes des comptes (`bank_balances`) lus seulement dans les fichiers Excel (le CSV n'en a pas).
  Point de confiance dit à Enzo : la clé du compte de service peut techniquement lire les relevés des amis (comme leur
  portefeuille). Briefs perso et outils de maintenance restent administrateur.

- **Alertes de la nuit (décembre 2026, audit).** Elles comparent `prev_*` (veille) à la fiche du jour. `run.py` crée une
  fiche neuve à chaque réanalyse (2 000 par nuit, donc presque toutes) : `keep_previous` y reporte les `prev_*`, sinon
  aucune alerte ne part (cas d'octobre à décembre 2026). Toute nouvelle valeur comparée va dans `TRACKED_FIELDS`. Une
  chute de plus de 40 % est annoncée avec « division d'actions possible ».

- **Audit des bugs (décembre 2026).** Alertes de prix : `notify.closing_prices` ramène les pence en livres. Import des
  relevés : un verrou par Sheet (`budget_import.sync`). « Aujourd'hui » : seulement les titres de la dernière séance, les
  autres dans `total.waiting` (avant 15 h 30, Apple n'a que sa variation d'hier). Date de résultats de plus de 100 jours :
  ignorée (`earnings_day`).

- **Briefs hebdo (octobre 2026).** `briefs.py` lit le dossier Drive de l'utilisateur (`briefs_folder` de
  `USERS_JSON`, `PUBLIC_BRIEFS_FOLDER` pour les amis et inscrits), compte de service en `drive.readonly`. Brief = `.html`
  / `.htm` dont le nom contient une date valide ; nom = **date de publication** (samedi), le front en déduit « Semaine
  du <lundi> » et le badge « Nouveau » (8 jours). **Un seul brief par date** : le dernier modifié (deux copies de
  `2026-09-26.html` s'affichaient en double), le doublon écarté n'est pas servi non plus. Dépôt : la tâche planifiée
  Claude écrit elle-même dans « Briefs » (version complète) et « Briefs publics » (version anonyme) par le **connecteur
  Google Drive** du compte propriétaire, `disableConversionToGoogleType: true` (sinon Google Doc ignoré) ; pas besoin
  de Render ni d'écriture par le compte de service. Version publique soumise à une liste de contrôle d'anonymat
  (`docs/ajouter-un-ami.md`), relue par Enzo les premières semaines. Tests : `tests/test_briefs.py`.
  Case « Lu » (octobre 2026, demande d'Enzo) : sur chaque ligne de la liste et sous le brief dans le lecteur, cochée
  à la main (ouvrir ne marque pas lu). Rangée dans le Sheet (choix d'Enzo : la même sur téléphone et PC) : onglet
  « Briefs lus » créé au premier brief coché (`brief_reads.py`, une ligne par brief lu, décocher la supprime), routes
  `GET` / `POST /briefs/read` ; le serveur ne garde que les identifiants présents dans la liste Drive (rien d'inventé
  écrit dans le Sheet). Le front affiche d'abord sa copie (`settings.readBriefs`), puis celle du Sheet ; les cases
  cochées sur l'appareil avant (première version, locale) passent une fois dans le Sheet (`readBriefsSynced`). Un brief
  lu perd « Nouveau » ; l'entrée de Plus dit « n à lire » (`renderBriefs`) ; « Nouveau brief à lire » dans À regarder
  tant que le brief de moins de 8 jours n'est pas coché (`freshBrief`, clé `brief:<id>`).
  Sous le brief, à côté de la case, un second bouton « ← Tous les briefs » (classe `briefs-back`, demande d'Enzo) :
  plus besoin de remonter un long brief pour revenir à la liste, ramenée en haut de page.
  Section « Fiscalité : ce qui bouge » (octobre 2026, choix d'Enzo) : consigne de la tâche planifiée dans
  `docs/consigne-fiscalite-briefs.md` (rien dans l'appli ; la consigne complète de la tâche contient des identifiants
  Drive, jamais dans le dépôt). Section 7, juste avant « À surveiller », perso et publique à l'identique (au « on ») ;
  3 nouveautés au plus (épargne, ménages, entreprises cotées, énergie), votées ou en débat avec leur stade, reprises les
  semaines calmes ; « Comprendre » sur la nouveauté principale, sinon programme en rotation ; mémoire = journal local
  de la tâche et son « JOURNAL DE L'ÉDITION » ; 300 à 400 mots (brief limité à 5-7 min de lecture, 40 Ko).

- **Livrets et compte courant dans le patrimoine (novembre 2026, demande d'Enzo).** L'export du CA déposé pour le budget
  contient le solde de chaque compte (« Compte de Dépôt n° ... », « Livret Jeune Mozaic carte n° ... », « Livret A ... »,
  puis une ligne `Solde au JJ/MM/AAAA | 1 597,06 €`). `bank_balances.py` les relève (numéro jamais gardé, nom ramené à
  Compte courant / Livret A / Livret Jeune / LDDS / LEP) ; `budget_import.sync` relit le relevé **le plus récent** du dossier
  quand il change (même déjà rangé dans le budget) et range ses soldes dans la clé `bank_balances` de Réglages ; un relevé
  plus ancien remplacé sur Drive n'écrase pas des soldes plus récents. Route `GET /bank` (tous les utilisateurs, vide sans
  relevé), chargée par `loadBank` (`cachedLoad`). Front : `patrimony()` = placements + espèces + épargne saisie + livrets +
  compte courant ; une ligne Épargne de type Livret au même nom (« Mon livret A ») est remplacée par le relevé
  (`fromStatement`, « Livret A » en mot entier) ; carte « Patrimoine total » de l'Accueil (`renderHomePatrimony`, affichée
  seulement s'il y a autre chose que les placements, barre de répartition, bouton `data-open-spage` vers Plus > Épargne et
  patrimoine) et rubrique « Comptes bancaires » de cette page ; relevé de plus de 35 jours signalé. Projection : livrets
  comptés dans le capital de départ, pas le compte courant (argent du quotidien). Courbe, rendement et Perf. inchangés
  (titres seulement).

- **« Pourquoi ça bouge » (décembre 2026, demande d'Enzo : « comprendre pourquoi il y a un phénomène »).** Une phrase sous le
  chiffre, le détail au toucher ; chaque explication est calculée, jamais devinée (sinon dire que le détail manque).
  - Séance (`renderDayWhy`, lignes de `/portfolio/daily`) et période (« Pourquoi ? » sous la mini-courbe et la courbe,
    `GET /portfolio/why?since=`, `stats.why_summary`, à la demande car il relit les cours Yahoo) : gain par ligne
    (`compute_attribution`), dividendes, part du change (`currency_gain`), MSCI World. Ligne sans cours de départ retirée et signalée.
  - Fiche, « Pourquoi le cours a bougé » (`priceSplits`, front seul) : cours = bénéfice par action x PER, depuis l'année moyenne
    d'il y a 3, 5 ou 10 ans (`pe_history` de `financials/<ticker>.json`, bénéfice passé = cours moyen / PER).
  - « Pourquoi a-t-il changé ? » sous le prix juste (`fairWhyHtml`) : `history.json` a depuis fin décembre 2026 les valeurs 8 à 10
    (PER du secteur, PER historique, valeur comptable ; absentes en fin de liste si vides).
  - Budget, « Pourquoi ce mois » (`budgetGap`) : écart de chaque catégorie à la moyenne des autres mois complets, opérations
    « inhabituelles » = libellé (sans chiffres) jamais vu les autres mois.
  - Courbe du patrimoine (`patrimonyHistory`, page Épargne et patrimoine) : titres + comptes bancaires, part épargnée et part
    des marchés. Opérations sur les courbes (`TRADE_MARKS`, `marksOn`) : fiche et courbe Total. Courbe des baisses
    (`stats.drawdown_curve`, 120 points au plus à cause de la cellule de `stats_store.py`).
  - Accueil : jour et période visibles, rendement depuis l'achat replié. Perf. « Depuis le début » : % et euros partent tous deux du
    premier relevé si l'historique commence plus de 7 jours après le premier achat (`late_history`). Fiche ouverte d'une position :
    celle du screener si l'analyse en direct revient sans cours ou sans note. Longs textes de Fiscalité repliés (`details.fold`).

- **Notifications de l'appli (novembre 2026, demande d'Enzo : ntfy « pas pratique », amis sur iPhone et Android,
  appli installée sur l'écran d'accueil).** Web Push natif, ntfy gardé en option (repliée en bas de Plus >
  Notifications) et pour le rapport d'échec de la nuit (`night_report.py`, canal indépendant de ce qu'il surveille).
  - `backend/app/push.py` : chiffrement RFC 8291 (aes128gcm) et jeton VAPID RFC 8292 codés avec `cryptography`
    (pywebpush ne s'installe pas dans le conteneur de dev : http-ece sans wheel, cryptography de Debian
    impossible à remplacer, d'où `cryptography>=41.0` non épinglée). Test sur le vecteur de l'annexe A de la RFC.
    Clés `VAPID_PRIVATE_KEY` / `VAPID_PUBLIC_KEY` sur **Render seulement** (`python -m app.push` les génère) : le job
    de nuit envoie par la route admin `/notifications/send`, la clé privée ne va pas sur GitHub.
  - Abonnements dans l'onglet Réglages, clé `push`, une ligne JSON par appareil (RAW), 10 au plus, adresse limitée
    aux services de push connus (`PUSH_HOSTS` : sinon Render ferait un POST vers n'importe quelle adresse) ; 404 / 410
    du service = abonnement retiré. TTL 2 jours.
  - Récap du vendredi (`stats.weekly_summary_of`, renvoyé par `/history/snapshot` dans `summary`) : semaine et depuis
    le 1er janvier sur les lignes d'`index_series`, comme la variation au-dessus de la courbe (gain = écart de valeur -
    écart des flux, % = indice pondéré par le temps) ; l'ancien `weekly_gain` (valeur - investi, qui perdait la
    plus-value d'une vente) ne sert plus que de secours. Brief : `brief_to_announce` (le plus récent, moins de 8 jours,
    ni annoncé ni lu), clé `brief_notified` du Réglages, annoncé par `notify.py` la nuit qui suit le dépôt.
  - `screener/notify.py` `deliver` : téléphones puis ntfy, un canal en panne n'arrête pas l'autre. `NTFY_TOPIC`
    ne sert au propriétaire que sans sujet ni téléphone abonné (sinon tout en double).
  - Front : `renderPushState` (iPhone dans Safari : pas de `PushManager`, message dédié), permission demandée au
    toucher du bouton ; service worker : `push` (toujours une notification affichée, sinon Chrome / Safari retirent
    l'abonnement) et `notificationclick` (appli ouverte : `postMessage({open: "#briefs"})`, sinon `openWindow`).
    Envoi réel vérifié par Enzo sur son téléphone le 02/11/2026 (« Envoyer un test »).
  - Horaires (novembre 2026, demande d'Enzo) : calcul et envoi séparés. Le calcul de nuit était planifié à 1 h UTC, une
    heure très demandée que GitHub lançait 4 à 6 h en retard (fin entre 8 h 40 et 10 h à Paris). Désormais :
    - `screener.yml` à 21 h 47 UTC (22 h 47 Paris l'hiver, 23 h 47 l'été), après la clôture de New York ; il ne notifie plus
      rien (sauf `night_report.py` en cas d'échec, donc parfois vers minuit) ;
    - relevé daté par `market_day` (`notify.py`, réexporté par `snapshot.py`) en heure de **New York** : dernière séance dont
      la clôture (16 h 30 avec le délai GOOGLEFINANCE) est passée. Un calcul lancé après minuit à Paris reste daté du jour
      de bourse, et le matin donne la veille comme avant ;
    - `notifications.yml` à 7 h 07 et 17 h 07 UTC. Matin (`notify.py --morning`) : brief, récap du samedi (route admin
      `/notifications/weekly?day=<vendredi>`, `weekly_summary_of`), puis alertes sur `screener.json` relu sur la branche
      `screener-data` (`fresh_data` : `generated_at` après le dernier 21 h 47 UTC, `last_screener_start`, sinon nouvel essai toutes les 10 min pendant 3 h puis
      échec visible, car des données de la veille renverraient les mêmes alertes). Soir (`--briefs-only`) : le brief déposé
      le samedi est annoncé le soir même. `announce_brief` vide `user["brief"]` après envoi (pas deux fois par passage).
    - Heures fixes en UTC : +1 h à Paris l'été. Minutes non rondes : GitHub décale moins les heures peu demandées.
    - Mesuré le 22/11/2026 : ça ne suffisait pas. Calcul lancé 3,5 à 6,5 h en retard (sans gravité, fini avant le
      matin), notifications 6 à 9 h en retard (« matin » vers 17 h, « soir » vers minuit). Désormais cron-job.org
      déclenche `notifications.yml` par `workflow_dispatch` à 8 h 07 et 18 h 07 heure de Paris (procédure et jeton
      GitHub limité dans `docs/notifications-heure-fixe.md`). Les horaires planifiés restent en secours : étape
      « Déjà envoyé ? » qui ne fait rien si un passage déclenché du même nom (titre `Notifications (<passage>, ...)`,
      `run-name`) a réussi ou tourne depuis moins de 14 h.
    - **24/12/2026 : à l'heure sans cron-job.org.** `screener/attente.py` attend 8 h 07 / 18 h 07 à Paris : le matin est lancé
      par `screener.yml` une fois le calcul publié (`inputs.attendre`), le soir est planifié à 11 h 37 UTC. Tâche GitHub
      limitée à 6 h : attente de 170 min au plus, puis relais (le workflow se relance). « Déjà envoyé ? » cherche une marque
      (artefact `envoye-<passage>-<date>`) laissée quand `notify.py` écrit `complet=1` ; un matin sans données fraîches n'en
      laisse pas, et le calcul relance le passage. Récap après les données de la nuit, rattrapé le dimanche
      (`weekly_day`). Les descriptions plus haut du « Déjà envoyé ? » par lancement et du secours sont remplacées.
    - **08/12/2026 : Enzo n'utilise plus cron-job.org pour les notifications** (tâches jamais vraiment en service) : seuls
      les horaires planifiés de GitHub tournent, avec 2 à 22 h de retard (matin vers 17 h à 21 h UTC, soir vers minuit à
      6 h). Le passage du matin n'attend 3 h que si un calcul tourne (`screener_running`), sinon simple avertissement ;
      la fraîcheur se juge par rapport au dernier lancement planifié du calcul, pas par un âge (un matin parti à 20 h 42
      jugeait périmées les données de 3 h 49). Le mécanisme « Déjà envoyé ? » reste, sans effet.

- **Éligibilité au PEA et moyennes valeurs (décembre 2026, demande d'Enzo).** `screener/pea.py` : champs `pea`, `seat`,
  `pea_note` posés **chaque nuit sur toutes les fiches** (`mark_pea` dans `run.py`, aussi après chaque analyse), d'après
  le **siège** et non la place de cotation : pays du préfixe ISIN (`isin_tickers.json`, conversions du STOXX 600), sinon
  `SEATS` (vérifiés à la main : Unilever et RELX cotées à Amsterdam = Royaume-Uni, ABB.ST = Suisse, ArcelorMittal =
  Luxembourg...), sinon pays de cotation. Éligible = UE + Norvège, Islande, Liechtenstein ; foncières (industrie Yahoo
  « REIT - ... » : SIIC, SOCIMI, SIR) exclues car exonérées d'IS. Pièges trouvés : Aegon (Bermudes depuis 2023), CVC,
  Glencore, WPP, Wise (Jersey), DSM-Firmenich (Suisse). Front : filtre « Éligible au PEA » (panneau, rubrique Enveloppe),
  section « Solides et éligibles au PEA » (qualité ≥ 12), ligne sous le nom de la fiche (`peaLine`, absente d'une analyse
  en direct), avertissement dans « Ta position » d'une ligne PEA jugée hors PEA (`peaWarning`), entrée « Éligibilité au
  PEA » du lexique. Indicatif (le courtier a le dernier mot) ; PEA-PME non distingué.
  Univers : retouches dans `build_universe.py` (`curate`, appliquées après chaque reconstruction, ou seules par
  `--curate` sans réseau) : `EXTRA` (~100 moyennes valeurs, dont 67 françaises : France passée de 76 à 141 actions,
  index « Moyennes valeurs (PEA) »), `DUPLICATES` (même action sur deux places, cotation principale gardée, indices
  réunis), `REMOVED`, `RENAMED`. Tickers des ajouts non vérifiables depuis le conteneur (Yahoo bloqué) : un ticker faux
  sort en erreur dans screener.json, à corriger après la première nuit.

- **Notes de qualité et de prix séparées (décembre 2026, revue validée par Enzo).** `quality.py`, `SCORE_VERSION = 2`. Avant, la note
  contenait le PER (Visa 13,5, Société Générale 16) et ignorait les critères sans donnée (82 « très solides » sur 690 notées sur
  1 ou 2 critères). Qualité (`quality_score`) : ROIC médian (sinon ROE), marge, croissance (moyenne ventes / BPA), dette nette /
  EBITDA (sinon dette / fonds propres) ; banques : ROE, ROE médian, croissance. Prix (`price_score`, haute = bon marché) : PER face au
  secteur, PER face à `hist_pe_median`, rendement du cash-flow libre, cours / valeur comptable pour une banque. Points
  interpolés entre les paliers de `sectors.py` ; minimum 3 critères sur 4 dont la rentabilité du capital (banque 2 sur 3), prix 2.
  Paliers relevés après simulation sur les 2 049 actions (623 à 15 et plus, 60 à 20/20). Détail dans `quality_points` /
  `price_points` (rubriques Qualité et Valorisation), 10 ans au plus dans `quality_years` (`regularityBlock`). Prix juste inchangé.
  Calculées côté Python seulement (pas de double en JS). Changer la formule = augmenter `SCORE_VERSION` (les alertes ne comparent
  pas deux versions) ; `history.score_v2_from` sépare les deux notes dans le bilan (Plus > Bilan, `scoreTrackHtml`).
  - Fonds cotés (`funds.py`, `fund`, 93) : ni note ni prix juste. Reconnus au nom, à la présentation ou à une liste à la main.
  - `stale_since` (`mark_stale`) : même cours sur 3 relevés hebdomadaires = action rachetée ; signalée dans la fiche. Fonds et cours
    figés restent trouvables mais hors des sections du Marché.
  - PER coréen (Yahoo n'en donne aucun) : cours / BPA du dernier exercice archivé (`pe_from_year`), affichage et note de prix seulement.
  - Cash-flow libre : dernier exercice des comptes avant le `freeCashflow` de Yahoo (Air Liquide 0,24 Md contre 2,8 Md) ;
    `fcf_unusual` quand il s'écarte du simple au double de la moyenne sur 3 ans.
  - Championnes (`is_champion`) : ROIC médian >= 15 %, ventes et BPA >= 5 %/an, dette nette < 2 ans d'EBITDA. `good_moment` : PER sous 95 %
    du PER habituel (sortie à 100 %) ; alerte « bon moment » sur positions et watchlist.
  - Codes changés dans `build_universe.MOVED` (FRVIA.PA, LUMO.HE, APAM.AS), à vérifier après la première nuit.

## Tester le front (banc Playwright)

Le banc réutilisable est dans le dépôt (`tests/front_bench.py`) : partir de lui pour vérifier un écran à la main
(captures) et ajouter l'écran au parcours de `tests/test_front.py`.
Le conteneur de dev n'atteint ni Yahoo ni jsDelivr : Chart.js se récupère par `npm pack chart.js@4.4.4`, le
`screener.json` par raw.githubusercontent. Le plus fiable : vraie API (`TestClient(main.app)`) sur un faux Sheet en
mémoire (patcher `sheets.sheets_client` et `workbook.sheets_client`, `main.resolve`), `performance.download_closes` et
`prices.fetch_price_history` remplacés par des cours synthétiques, requêtes vers l'API Render redirigées vers le
TestClient par `page.route`. Créer le contexte avec `service_workers="block"`, sinon le service worker intercepte
`screener.json` avant Playwright (« Screener pas encore disponible »).

- **Codes d'accès faux limités (novembre 2026)** : 30 par heure et par adresse (`BAD_CODE_LIMIT`, `client_ip` = dernière
  adresse de X-Forwarded-For, comme l'inscription), puis 429 même avec le bon code pendant une heure ; une requête sans
  code n'est pas comptée. Python 3.12 imposé à Render par `.python-version` (racine et `backend/`) : pandas 2.2.2 n'a pas
  de version prête pour 3.13. Dates « du jour » du front en heure locale (`localISO`), jamais `toISOString().slice(0, 10)`
  (UTC : entre minuit et 1 h, une opération prenait la date de la veille).

- **Sécurité (octobre 2026, audit demandé par Enzo).** Points solides : le Sheet vient toujours du code d'accès
  (`require_access`), jamais d'un paramètre ; codes des inscrits aléatoires (144 bits), empreinte SHA-256 seulement,
  comparaison à temps constant ; textes externes du front passés par `escapeHtml` (le code d'accès est dans le
  `localStorage` : une XSS le volerait), liens http(s) seulement, briefs en iframe `sandbox` sans scripts ; aucun secret
  dans `tests.yml` (PR externes). Corrigé : sans code configuré, l'API refuse tout (avant : accès administrateur pour
  tous), sauf `ALLOW_OPEN_API=1` (`open_api_allowed`) ; sujet ntfy de 20 caractères au moins (public sur ntfy.sh) ;
  python-dotenv 1.2.2 ; FastAPI 0.142.2 et Starlette 1.7.0 épinglée (la 0.38.6 avait des failles connues), `pip-audit -r
  backend/requirements.txt` sans alerte ; requêtes de plus de 30 Mo refusées (413) avant d'être gardées en
  mémoire (`BodySizeLimit`, placé à l'intérieur de CORS pour garder ses en-têtes), ticker de `/analysis` validé
  (`_checked_ticker`). Configuration Render vérifiée avec Enzo (octobre 2026) : codes changés, `USERS_JSON` seul
  (`APP_ACCESS_TOKEN` ignoré quand il existe), `PUBLIC_BRIEFS_FOLDER`, inscription laissée ouverte (choix d'Enzo, `SIGNUP_OPEN=1`) mais limitée à
  `MAX_SIGNUPS=10` comptes (amis de `USERS_JSON` compris, administrateur non compté), en-têtes du front `X-Frame-Options: DENY` et
  `X-Content-Type-Options: nosniff`. Deux identifiants de Sheets d'Enzo restent dans l'historique Git public
  (retirés du code en septembre) : l'ancien Sheet v1 (« Portefeuille », 11yHfADl…) a été mis à la corbeille le
  02/10/2026 à la demande d'Enzo ; l'autre est sans danger tant que son partage reste « Restreint ». Historique Git
  non réécrit (choix assumé : force-push sur `main` pour un identifiant qui ne donne accès à rien). Deuxième passage (octobre 2026) : les
  textes libres d'une opération (note, motif, terme, devise, compte, ticker) étaient écrits en USER_ENTERED, donc
  « =IMPORTRANGE(...) » devenait une formule exécutée par le compte de service, qui a accès à tous les Sheets
  (inscription libre) : `workbook.as_text` ajoute l'apostrophe (texte forcé) dès qu'un texte commence par = + - @, et
  la restauration d'une sauvegarde (`reset._restore`) passe par un `copyPaste` de Google au lieu de relire et réécrire
  les formules. `admin.yml` lit ses identifiants dans le fichier d'événement, les masque et n'affiche plus la réponse
  (journaux publics). Toute nouvelle écriture USER_ENTERED d'un texte saisi passe par `as_text`. Restent : limite
  d'inscription par IP sur le dernier `X-Forwarded-For` (placement de Render non vérifié), messages d'erreur avec
  le texte des exceptions. Toute nouvelle insertion dans `innerHTML` d'un texte venu de Yahoo, Google ou du Sheet passe par
  `escapeHtml`.
  Troisième passage (décembre 2026, budget ouvert aux amis) : aucune fuite entre utilisateurs trouvée (Sheet toujours
  tiré du code, caches des lectures Google rangés par adresse donc par Sheet, briefs servis seulement depuis le dossier de
  l'utilisateur, dossier du budget vérifié par propriétaire). Corrigé : un seul serveur de 512 Mo sert tout le monde, donc
  relevés Drive de plus de 5 Mo refusés avant téléchargement (`MAX_EXPORT_BYTES`), archives Excel de plus de 50 Mo une
  fois décompressées refusées (`open_workbook`, bombe zip), 20 000 lignes au plus (`MAX_ROWS`) ; caches en mémoire des
  courbes et fondamentaux plafonnés (`_remember`) ; ticker de `/news` validé ; Chart.js chargé avec son empreinte SRI
  (`chart.umd.js` du paquet npm : `chart.umd.min.js` est fabriqué par jsDelivr et pourrait changer), tout nouveau script
  externe doit en avoir une (`tests/test_garde_fous.py`) ; pypdf 6.21.4 (18 failles connues en 6.19.0).
  Suite validée par Enzo le jour même : **cache des lectures et génération par Sheet** (`sheets.sheet_of`, lu dans l'adresse
  de l'API ; `cache_generation(sheet_id)` dans les clés de Perf., indice, ligne, variation du jour et `read_ledger`) : avant,
  une saisie d'un ami vidait les lectures de tous et relançait la Perf. de chacun ; une écriture Drive (sans Sheet) vide
  encore tout. **Code robot** (`ROBOT_TOKEN` sur Render, secret `ROBOT_ACCESS_TOKEN` sur GitHub, au moins 24 caractères,
  procédure `docs/code-robot.md`) : routes du job nocturne en `require_robot` (robot ou admin), `require_access` le refuse
  partout ailleurs, `/me` l'accepte (check-token.yml) ; scripts par `notify.robot_token()` avec repli sur
  `APP_ACCESS_TOKEN`. `/admin/sheet/setup` reste admin (une migration lit un autre Sheet). Toute nouvelle route appelée par
  un job de nuit passe en `require_robot`.
  Fin de l'audit (décembre 2026, validé par Enzo) : **CSP** en `<meta>` dans `index.html` (scripts : la page et jsDelivr ;
  requêtes : API, raw.githubusercontent, jsDelivr ; images, styles et polices ouverts en https car le brief en `srcdoc` en
  hérite ; `'unsafe-inline'` obligé par le script unique). Tout nouvel hôte appelé par `fetch` s'y ajoute :
  `test_csp_couvre_chaque_hote_appele_par_le_front` (constantes `*_URL`) et `test_csp_respectee` (page avec CSP, toute
  violation dans la console = échec ; le reste du parcours tourne en `bypass_csp`, car `wait_for_function("...")` évalue un
  texte). **Erreurs Google** : `internal_error` renvoie « message (réf. a1b2c3) » et écrit le détail avec la même référence
  dans les journaux de Render (avant, le texte de l'exception, avec identifiants de Sheet, partait au téléphone).
  **Ouverture** : Chart.js chargé en fin de `<body>` (ne bloque plus l'affichage), polices Google gardées par le service
  worker (`FONTS_CACHE`, `crossorigin` sur la feuille de style), copie de la page servie après 1,5 s au lieu de 4 s.
  **Se déconnecter de cet appareil** (Plus > Code d'accès, visible avec un code mémorisé, deux touchers) : `logoutDevice`
  retire l'abonnement push du téléphone, les copies (`SNAPSHOT_KEY`, `API_CACHE_KEY`) et tous les réglages sauf ceux de
  `LOGOUT_KEEP` (apparence et affichage). Tout nouveau réglage qui dit ce que l'on détient reste hors de cette liste ;
  test `test_se_deconnecter_de_cet_appareil`.

## Pistes non faites

- (Fait en novembre 2026) Alerte « passe sous-évaluée » d'après le verdict du prix juste (`alerts.py`,
  `prev_fair_value_verdict` dans `TRACKED_FIELDS`) ; une fiche sans prix juste garde l'ancienne règle du DCF.
- Suite du compte-rendu d'octobre 2026 (points non retenus pour l'instant) : moins-values reportables dans l'impôt
  du CTO (Enzo n'en a pas encore), notification ntfy de
  concentration (aujourd'hui seulement dans « À regarder »), rééquilibrage par enveloppe, momentum
  comme filtre du screener, import des divisions Trade Republic (format du CSV à observer sur un vrai cas).
- Tracer le prix juste hebdomadaire sur la courbe de cours de la fiche (aujourd'hui seulement le prix juste
  actuel, en ligne horizontale), une fois l'historique assez long pour être utile.
