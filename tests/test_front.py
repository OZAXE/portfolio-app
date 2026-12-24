"""Test de fumée du front (frontend/index.html) : l'appli s'ouvre sur un faux portefeuille, on parcourt les cinq
onglets et les écrans principaux, et aucune erreur JavaScript ni erreur 500 de l'API ne doit apparaître.

Sans ce test, une faute de frappe dans index.html (6 000 lignes) passait la CI : seul le backend était testé.
Lancé par la CI avec Chromium (FRONT_TESTS_REQUIRED=1 : échec si le navigateur manque, au lieu d'être ignoré).
En local : pip install playwright, puis python -m playwright install chromium (ou CHROMIUM_PATH=chemin du binaire).
Chart.js est téléchargé depuis jsDelivr ; sans accès (conteneur de dev), CHART_JS_PATH=.../chart.umd.js, sinon
le test est ignoré en local."""

import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

import front_bench

REQUIRED = os.environ.get("FRONT_TESTS_REQUIRED") == "1"


def launch_browser(pw):
    """Chromium de Playwright, sinon celui indiqué par CHROMIUM_PATH ou préinstallé dans le conteneur de dev."""
    candidates = [None, os.environ.get("CHROMIUM_PATH"), "/opt/pw-browsers/chromium"]
    last = None
    for path in candidates:
        if path is not None and not Path(path).exists():
            continue
        try:
            return pw.chromium.launch(executable_path=path) if path else pw.chromium.launch()
        except Exception as e:  # navigateur absent ou d'une autre version
            last = e
    if REQUIRED:
        raise RuntimeError(f"Chromium introuvable : {last}")
    pytest.skip("Chromium introuvable pour le test du front")


@pytest.fixture
def app_page(monkeypatch):
    """Page de l'appli ouverte sur le faux portefeuille ; renvoie (page, erreurs JS, appels à l'API).
    CSP de la page ignorée ici : les page.wait_for_function("...") du parcours évaluent un texte dans la page, ce que
    la CSP interdit (pas de 'unsafe-eval'). Elle est vérifiée à part par test_csp_respectee (strict_page)."""
    yield from _open_app(monkeypatch, bypass_csp=True)


@pytest.fixture
def strict_page(monkeypatch):
    """Même page, CSP appliquée comme sur le téléphone."""
    yield from _open_app(monkeypatch, bypass_csp=False)


def _open_app(monkeypatch, bypass_csp):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if REQUIRED:
            raise
        pytest.skip("playwright non installé")
    chart = front_bench.chart_js()
    if chart is None:
        if REQUIRED:
            raise RuntimeError("Chart.js injoignable (jsDelivr)")
        pytest.skip("Chart.js injoignable : donner CHART_JS_PATH")
    client, _ = front_bench.make_client(monkeypatch)
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8")
    url, server = front_bench.serve_front()
    with sync_playwright() as pw:
        browser = launch_browser(pw)
        # Service worker bloqué : sinon il sert screener.json avant l'aiguillage du test
        context = browser.new_context(service_workers="block", bypass_csp=bypass_csp, viewport={"width": 390, "height": 844}, locale="fr-FR")
        page = context.new_page()
        page.set_default_timeout(20000)
        errors, api_calls = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        # Requête ou script refusé par la CSP de la page (Chromium l'écrit dans la console) : compté comme une erreur
        page.on("console", lambda m: errors.append(m.text) if "Content Security Policy" in m.text else None)
        front_bench.route_all(page, client, api_calls, chart)
        page.goto(url)
        page.wait_for_selector("#home-content:not([hidden])")
        yield page, errors, api_calls
        browser.close()
    server.shutdown()


def test_csp_respectee(strict_page):
    page, errors, api_calls = strict_page
    # Chaque onglet charge ses données (API, screener, Chart.js) : une adresse oubliée dans la CSP serait refusée
    # par le navigateur et écrite dans la console, que la fixture compte comme une erreur
    page.wait_for_selector("#total-value")
    for view in ["portfolio", "market", "suivi", "settings", "home"]:
        page.click(f"#tabbar [data-view={view}]")
        page.wait_for_timeout(400)
    page.click("#tabbar [data-view=portfolio]")
    page.wait_for_selector("canvas")
    assert page.evaluate("typeof Chart") == "function"  # Chart.js chargé malgré la CSP
    assert api_calls and not errors, errors


def visible_count(page, selector):
    return page.locator(selector).evaluate_all("(els) => els.filter((e) => e.offsetParent !== null).length")


def test_parcours_des_cinq_onglets_sans_erreur(app_page):
    page, errors, api_calls = app_page

    # Accueil : valeur (22 Air Liquide à 180 + 2 LVMH à 600 + 6 Apple à 230 $ x 0,86 = 6 346,80 €), puis
    # « À regarder » (Air Liquide pèse 62 %, thèse dont la revue est passée) et les deux tuiles des dividendes
    page.wait_for_function("document.getElementById('total-value').textContent.includes('346,80')")
    page.wait_for_selector("#alerts .watch-row")
    assert "Relire ta thèse" in page.inner_text("#alerts")
    page.wait_for_function("document.getElementById('alerts').textContent.includes('à catégoriser dans ton budget')")
    page.wait_for_selector("#home-tiles .tile")
    assert "Revenu sur 12 mois" in page.inner_text("#home-tiles")
    page.wait_for_function("document.getElementById('alerts').textContent.includes('Nouveau brief à lire')")
    # Patrimoine total : placements + livrets (1 500 + 1 000, le Livret A saisi à la main à 900 € est remplacé par le
    # relevé) + compte courant 400 € ; espaces fines dans les montants, d'où les morceaux de chiffres
    page.wait_for_selector("#home-patrimony:not([hidden])")
    home_patrimony = page.inner_text("#home-patrimony")
    assert "Livrets" in home_patrimony and "500,00" in home_patrimony and "Compte courant" in home_patrimony
    assert "246,80" in home_patrimony  # 6 346,80 + 2 500 + 400 = 9 246,80 €

    # Mini-courbe : 1 an par défaut, mais l'historique simulé n'a que 40 jours -> « depuis le … » ; sur 1 semaine,
    # le gain en euros est la valeur en direct moins le relevé de départ (aucune opération dans la semaine)
    page.wait_for_function("document.getElementById('spark-change').textContent.includes('depuis le')")
    page.click("#spark-periods [data-period='1S']")
    assert "sur 1 semaine" in page.inner_text("#spark-change")
    assert page.is_visible("#home-spark")
    page.click("#spark-periods [data-period='1A']")

    # Masquer une ligne de « À regarder », puis tout réafficher
    before = page.locator("#alerts .watch-row").count()
    page.click("#alerts .watch-hide >> nth=0")
    assert page.locator("#alerts .watch-row").count() == before - 1
    page.click("[data-watch-unhide]")
    assert page.locator("#alerts .watch-row").count() == before

    # Portefeuille : trois lignes, puis les sous-onglets Perf. et Répartition
    page.click("#tabbar [data-view=portfolio]")
    page.wait_for_function("document.querySelectorAll('#positions [data-position]').length === 3")
    # Période de la courbe : historique des 40 derniers jours (jours ouvrés, jusqu'à la veille) + point en direct.
    # « Tout » les garde tous ; « 1S » ne garde que la dernière semaine, plus le relevé d'avant comme départ (6 à 7 points)
    total_points = "chart.data.datasets[0].data.length"
    page.click("#history-periods [data-period=Tout]")
    full = page.evaluate(total_points)
    assert full >= 25
    page.click("#history-periods [data-period='1S']")
    assert 5 <= page.evaluate(total_points) <= 8
    page.click("#history-periods [data-period=Tout]")
    assert page.evaluate(total_points) == full
    # Mode Performance sur 1 mois : indice pondéré par le temps de /portfolio/index, qui repart de 0 % au début
    # de la période. Pas d'opération dans le mois (historique simulé de 4 400 € + 5 € par jour) : simple évolution
    page.click("#history-periods [data-period='1M']")
    # Variation de la période en euros au-dessus de la courbe : pas d'opération dans le mois, donc gain = valeur en
    # direct (6 346,80 €) - valeur au départ. Relevé n° i simulé : PEA 4 400 + 5i, CTO 1 300 + 3i, total 5 700 + 8i,
    # i de 0 à 27 (28 jours ouvrés) : le départ d'il y a un mois est entre 5 700 et 5 700 + 8 x 27
    page.wait_for_function("document.getElementById('history-change').textContent.includes('sur 1 mois')")
    change = page.inner_text("#history-change").replace("\u202f", " ").replace("\xa0", " ")
    gain = float(re.search(r"\+([\d ]+,\d\d) €", change).group(1).replace(" ", "").replace(",", "."))
    assert 6346.80 - 5700 - 8 * 27 <= gain <= 6346.80 - 5700 and "dividendes compris" in change
    page.click("#chart-mode [data-mode=pct]")
    page.wait_for_function("chart && chart.data.datasets[0].data.length > 5")
    assert page.evaluate("chart.data.datasets[0].data[0].y") == 0
    assert "depuis le début de la période" in page.inner_text("#bench-summary")
    # Comparaison à un indice, même règle : les deux courbes partent de 0 %
    page.select_option("#bench-select", "world")
    page.wait_for_function("document.getElementById('bench-summary').textContent.includes('achats et ventes neutralisés')")
    assert page.evaluate("chart.data.datasets.map((d) => d.data[0].y)") == [0, 0]
    assert "avec le même argent" in page.inner_text("#history-change")
    page.select_option("#bench-select", "")
    page.click("#chart-mode [data-mode=value]")
    page.click("#history-periods [data-period=Tout]")
    page.click("#portfolio-tabs [data-ptab=performance]")
    page.wait_for_function("!/Chargement|Ouvre cet onglet/.test(document.getElementById('stats-periods').textContent)")
    page.click("#portfolio-tabs [data-ptab=repartition]")
    assert page.is_visible("#concentration")

    # PRU d'Air Liquide (première ligne, la plus grosse) : 20 × 150 € + 1,50 € de frais = 3 001,50 €, puis 2 actions
    # gratuites (coût inchangé) -> 22 actions, PRU = 3 001,50 / 22 = 136,43 €. Dans la ligne et dans la carte « Ta position »
    page.click("#portfolio-tabs [data-ptab=positions]")
    assert "PRU 136,43" in page.inner_text("#positions [data-position] >> nth=0").replace("\u202f", " ")
    # Fiche d'une position, puis retour
    page.click("#positions [data-position] >> nth=0")
    page.wait_for_selector("#view-stock:not([hidden])")
    card = page.locator(".poscard", has_text="Ta position").inner_text().replace("\u202f", " ")
    assert "136,43" in card and "Cours actuel" in card and "$" not in card  # action en euros : pas de seconde devise
    # Périodes de la courbe de cours (cours simulés sur 2 ans) : 1 semaine, depuis le 1er janvier, tout l'historique,
    # et le gain de la ligne en euros. Air Liquide achetée en janvier 2025 (3 001,50 €), vaut 22 x 180 = 3 960 € :
    # sur « Tout », depuis le premier achat, 3 960 - 3 001,50 = +958,50 € (pas de dividende saisi)
    page.wait_for_selector("#price-periods [data-period=YTD]")
    page.click("#price-periods [data-period='1S']")
    page.wait_for_function("document.getElementById('price-change').textContent.includes('sur 1 semaine')")
    page.click("#price-periods [data-period=YTD]")
    page.wait_for_function("document.getElementById('price-change').textContent.includes('depuis le 1er janvier')")
    page.click("#price-periods [data-period=Tout]")
    page.wait_for_function("document.getElementById('price-line-gain').textContent.includes('premier achat')")
    assert "+958,50" in page.inner_text("#price-line-gain").replace("\u202f", " ").replace("\xa0", " ")
    page.click("#price-periods [data-period='1A']")
    page.go_back()
    page.wait_for_selector("#view-portfolio:not([hidden])")

    # Apple, cotée en dollars : PRU aussi en devise. 10 actions à 200 $ au taux de 0,92 € + 1 € de frais = 1 841 €, soit
    # 184,10 € et ~200,1 $ (taux Yahoo simulé du jour d'achat, proche de 0,92). Cours : 230 $ (230 × 0,86 € ÷ 0,86)
    apple = '#positions [data-position="AAPL"]'
    page.wait_for_function(f"/\\$/.test(document.querySelector('{apple}').textContent)")
    pru_usd = float(re.search(r"PRU [\d\s,]+€ · ([\d,]+)\s\$", page.inner_text(apple).replace("\u202f", " ")).group(1).replace(",", "."))
    assert 199 < pru_usd < 202
    page.click(apple)
    page.wait_for_selector("#view-stock:not([hidden])")
    card = page.locator(".poscard", has_text="Ta position").inner_text().replace("\u202f", " ").replace("\xa0", " ")
    assert "184,1" in card and "230,00 $" in card
    page.go_back()
    page.wait_for_selector("#view-portfolio:not([hidden])")

    # Marché : lignes du screener
    page.click("#tabbar [data-view=market]")
    page.wait_for_function("document.querySelectorAll('#view-market [data-open-stock], #view-market .mrow').length > 0")

    # Recherche : sans accents ni apostrophe, la plus pertinente en tête, ETF de la watchlist hors screener
    def search(text):
        page.fill("#market-search", text)
        page.wait_for_function("(t) => document.getElementById('market-count').textContent && marketFilters.query === t", arg=text)
        return page.locator("#market-list .mrow")

    assert search("loreal").first.get_attribute("data-open-stock") == "OR.PA"  # L'Oréal S.A.
    assert search("societe").first.get_attribute("data-open-stock") == "MC.PA"  # LVMH ... Société Européenne
    # « ai » est aussi dans « L'Air Liquide » et « Johnson » n'en a pas : AI.PA (12/20) passe avant les mieux notées
    assert search("ai").first.get_attribute("data-open-stock") == "AI.PA"
    assert not page.locator("#market-live-btn").count()
    rows = search("ese")
    assert rows.first.get_attribute("data-open-off") == "ESE.PA" and "Tes autres titres" in page.inner_text("#market-list")
    assert not page.locator("#market-live-btn").count()  # le ticker est déjà trouvé
    search("societe generale")
    assert not page.locator("#market-live-btn").count()  # pas la forme d'un ticker : pas d'analyse en direct
    search("XYZQ")
    assert page.locator("#market-live-btn").count() == 1
    search("")

    # PEA (screener/pea.py) : filtre, section de l'accueil du Marché et mention sous le nom de la fiche
    assert page.evaluate("filteredStocks({ ...marketFilters, ...NO_FILTERS, query: '', preset: '', pea: true }).length") == 7  # les 7 françaises de l'échantillon
    assert "Solides et éligibles au PEA" in page.inner_text("#market-sections")
    # Notes séparées (quality.py) : section Championnes, détail des critères et rentabilité année par année dans la fiche
    assert "Championnes" in page.inner_text("#market-sections")
    page.evaluate("openStockByTicker('AAPL')")
    page.wait_for_selector("#view-stock:not([hidden]) .pea-line")
    assert "Hors PEA · siège aux États-Unis" in page.inner_text(".pea-line")
    fiche = page.evaluate("document.getElementById('stock-body').textContent")
    for text in ["Rentabilité du capital", "Note de prix", "ROIC année par année", "Le prix n'y entre pas"]:
        assert text in fiche, text
    page.go_back()
    page.wait_for_selector("#view-market:not([hidden])")

    # Suivi : les quatre rubriques
    page.click("#tabbar [data-view=suivi]")
    page.wait_for_function("document.querySelectorAll('#tx-list [data-tx]').length > 0 || /Achat/.test(document.getElementById('tx-list').textContent)")
    for tab in ["journal", "revenus", "fiscalite"]:
        page.click(f"#suivi-tabs [data-stab={tab}]")
        assert visible_count(page, f'#view-suivi .stab[data-spane="{tab}"]') == 1
    assert "Air Liquide" in page.inner_text("#journal-list") or "AI.PA" in page.inner_text("#journal-list")

    # Plus : les pages du patrimoine s'ouvrent et se referment avec le retour du téléphone
    page.click("#tabbar [data-view=settings]")
    for name in ["patrimoine", "projection", "goals", "accounts", "appearance", "track"]:
        page.click(f'#settings-home [data-spage="{name}"]')
        page.wait_for_selector(f'.spage[data-page="{name}"]:not([hidden])')
        if name == "track":
            page.wait_for_function("!document.getElementById('track-record').textContent.includes('Chargement')")
        if name == "patrimoine":
            savings = page.inner_text("#savings")
            assert "Livret Jeune" in savings and "remplacé par ce solde" in savings and "Patrimoine total" in savings
            assert "mis à jour il y a 2 jours" in savings
        page.go_back()
        page.wait_for_selector("#settings-home:not([hidden])")

    # Plus > Soldes : comptes du relevé du CA et comptes par défaut ; un solde tapé remplace le relevé (plus récent),
    # la variation se lit face au relevé ; la carte ticket resto n'entre pas dans le patrimoine
    page.click('#settings-home [data-spage="soldes"]')
    page.wait_for_selector("#balances .bal-row")
    balances_text = page.inner_text("#balances")
    assert "relevé CA" in balances_text and "Carte ticket resto" in balances_text and "pas encore de solde" in balances_text
    page.fill('#balances [data-bal="Livret A"] [data-bal-input]', "1200")
    # La réponse de GET /bank peut arriver pendant la saisie et redessiner la liste : le champ doit rester rempli
    page.evaluate("renderBalances()")
    assert page.input_value('#balances [data-bal="Livret A"] [data-bal-input]') == "1200"
    page.click('#balances [data-bal="Livret A"] [data-bal-save]')
    page.wait_for_function("document.querySelector('#balances [data-bal=\"Livret A\"]').textContent.includes('mis à jour aujourd')")
    assert page.input_value('#balances [data-bal="Livret A"] [data-bal-input]') == ""  # vidé une fois enregistré
    livret_a = page.inner_text('#balances [data-bal="Livret A"]')
    assert "1 200,00" in livret_a.replace("\u202f", " ") and "+200,00" in livret_a and "saisi" in livret_a
    page.fill('#balances [data-bal="Carte ticket resto"] [data-bal-input]', "84,20")
    page.press('#balances [data-bal="Carte ticket resto"] [data-bal-input]', "Enter")
    page.wait_for_function("document.querySelector('#balances [data-bal=\"Carte ticket resto\"]').textContent.includes('84,20')")
    page.go_back()
    page.wait_for_selector("#settings-home:not([hidden])")
    # Patrimoine : 6 346,80 + 1 200 + 1 500 + 400 = 9 446,80 € (la carte ticket resto n'y est pas)
    assert "9 446,80" in page.inner_text("#home-patrimony").replace("\u202f", " ")

    # Plus > Notifications : le bouton d'activation apparaît quand le serveur a sa clé VAPID (Chromium a PushManager)
    # Chromium sans écran répond toujours « denied » : on simule un téléphone qui n'a pas encore été interrogé
    page.evaluate("() => { Object.defineProperty(Notification, 'permission', { get: () => 'default' }); }")
    page.click('#settings-home [data-spage="notifications"]')
    page.wait_for_function("/activées sur ce téléphone/.test(document.getElementById('push-state').textContent)")
    assert page.is_visible("#push-enable") and not page.is_visible("#push-disable")
    page.go_back()
    page.wait_for_selector("#settings-home:not([hidden])")

    # Plus > Budget (administrateur) : s'ouvre sur le dernier mois complet (1 500 - 780 = +720 €, 48 % mis de côté),
    # une catégorie se déplie jusqu'aux opérations, le mois suivant est marqué incomplet
    page.click('#settings-home [data-spage="budget"]')
    page.wait_for_selector("#budget .bud-big")
    assert "720" in page.inner_text("#budget .bud-big") and "48 %" in page.inner_text("#budget .bud-kpis")
    assert "mois complet" in page.inner_text("#budget .bud-nav")
    # Vue d'ensemble (objectifs du budget) : besoins = loyer 540 + courses 180 = 720 sur 1 500 € (48 %), envies = resto 60
    # (4 %), épargne = solde 720 (48 %). L'éditeur rappelle ces moyennes et « Partir de mes dépenses » les reprend.
    assert "Vue d'ensemble" in page.inner_text("#budget .bud-goals") and "48 %" in page.inner_text("#budget .bud-goals")
    # Bloc déplié : ses catégories (pas les opérations), avec leur part des revenus (loyer 540 / 1 500 = 36 %)
    page.click('#budget [data-bud-block="needs"] summary')
    needs = page.inner_text('#budget [data-bud-block="needs"] .bud-goal-body')
    assert "Logement" in needs and "36 %" in needs and "Courses" in needs and "Agence Immo" not in needs
    page.click("#budget [data-bud-goals-edit]")
    assert page.is_visible('#budget [data-bud-block="needs"] .bud-goal-body')  # reste déplié après le rendu
    assert "toi : 48 %" in page.inner_text("#budget .bud-goals-edit")
    page.click("#budget [data-bud-suggest]")
    assert page.input_value('#budget [data-f="needs"]') == "48" and page.input_value('#budget [data-f="wants"]') == "4"
    # Objectif 40 / 10 / 50 et plafond de 150 € par mois sur les courses (180 € dépensés) : dépassement de 30 €, et il
    # manque 30 € d'épargne (50 % de 1 500 = 750 € face à 720)
    page.fill('#budget [data-f="needs"]', "40")
    page.fill('#budget [data-f="wants"]', "10")
    page.fill('#budget [data-f="save"]', "50")
    page.click("#budget [data-bud-cap-add]")
    page.fill('#budget [data-c="label"]', "Bouffe")
    page.fill('#budget [data-c="value"]', "150")
    page.check('#budget [data-c-cat="Courses"]')
    assert "180" in page.inner_text("#budget .bud-capedit")  # dépense du mois en courses rappelée sous le plafond
    page.click("#budget [data-bud-goals-save]")
    page.wait_for_function("!document.querySelector('#budget .bud-goals-edit')")
    goals = page.inner_text("#budget .bud-goals")
    assert "1 dépassé" in page.inner_text('#budget [data-bud-block="caps"] summary')  # plafond replié, dépassement visible
    page.click('#budget [data-bud-block="caps"] summary')
    caps = page.inner_text('#budget [data-bud-block="caps"]')
    assert "Bouffe" in caps and "180 € / 150 €" in caps.replace("\u202f", " ").replace("\xa0", " ")
    assert "Il manque" in page.text_content("#budget .bud-tips") and "Modifier mes objectifs" in goals
    # En haut du mois : besoins 720 € pour 600 visés, plafond 180 / 150, épargne 720 pour 750 -> 3 objectifs manqués ;
    # le plafond d'une seule catégorie apparaît aussi sur sa ligne dans le détail des besoins
    status = page.inner_text("#budget .bud-status")
    assert "3 objectifs manqués" in status and "Bouffe" in status and "120 %" in status  # 180 / 150
    assert "180 € / 150 €" in page.inner_text('#budget [data-bud-block="needs"] .bud-goal-body').replace("\u202f", " ").replace("\xa0", " ")
    # Bloc Épargne : répartition visée livret / investissement et versements réels
    page.click('#budget [data-bud-block="save"] summary')
    save_block = page.inner_text('#budget [data-bud-block="save"] .bud-goal-body')
    assert "Visé : livret" in save_block and "Visé : investissement" in save_block and "Versé : investissement" in save_block
    # Tickets resto (plafond Bouffe qui contient Courses) : informatif, 180 € carte + 120 € tickets = 300 €
    # Plafonds repliés sous les trois blocs (retour d'Enzo : « gros pavé »), le résumé dit s'ils sont respectés
    assert page.evaluate("""document.querySelector('#budget [data-bud-block="caps"]').open""")  # reste ouvert
    page.fill("#budget [data-plan-voucher]", "120")
    page.locator("#budget [data-plan-voucher]").blur()
    page.wait_for_function("/Alimentation totale/.test(document.querySelector('#budget .bud-voucher').textContent)")
    assert "= 300" in page.inner_text("#budget .bud-voucher")
    assert "48 %" in page.inner_text('#budget [data-bud-block="needs"]')  # besoins inchangés
    # Matelas : Livret A 1 200 + Livret Jeune 1 500 = 2 700 €. Changement daté par défaut retiré (dépend du jour),
    # besoins 720 + 380 de test = 1 100 €/mois -> 2 700 / 1 100 = 2,45 mois, cible 3 mois = 3 300 €.
    # Objectif 50 % de 1 500 € x 70 % = 525 €/mois : 3 225 puis 3 750 -> 2 mois. Réel : (720 - 380) x 70 % = 238 €/mois
    # : 2 938, 3 176, 3 414 -> 3 mois.
    # Au départ, sans test de résistance : 720 x 3 = 2 160 € < 2 700 € -> matelas plein, une seule ligne (demande
    # d'Enzo), le détail replié dessous
    assert "Plein" in page.inner_text("#budget .bud-cushion-full summary >> nth=0")
    assert not page.is_visible("#budget .bud-cushion-full .bud-cushion-kpis")
    page.click("#budget .bud-cushion-full summary >> nth=0")
    assert page.is_visible("#budget .bud-cushion-full .bud-cushion-kpis")
    page.click('#budget [data-bud-block="stress"] summary')
    page.click("#budget [data-plan-change-del]")
    page.wait_for_function("!document.querySelector('#budget [data-plan-change]')")
    stress_text = page.inner_text('#budget [data-bud-block="stress"]')
    assert "Perdre un revenu" in stress_text and "aide de tes parents" in stress_text  # chaque champ expliqué
    page.fill('#budget [data-plan="extra_needs"]', "380")
    page.locator('#budget [data-plan="extra_needs"]').blur()
    page.wait_for_function("document.querySelector('#budget .bud-cushion-big')?.textContent.includes('2,5')")
    assert "de besoins couverts" in page.inner_text("#budget .bud-cushion")
    page.click('#budget [data-bud-block="calc"] summary')
    cushion = page.inner_text("#budget .bud-cushion")
    goal_month, real_month = page.evaluate("[2, 3].map((n) => budgetMonthLabel(addMonths(localISO(new Date()).slice(0, 7), n)))")
    assert "test de résistance" in cushion and goal_month.capitalize() in cushion and f"plein en {real_month}" in cushion
    assert ".." not in cushion  # « moyenne de août, sept., oct. » sans double point
    assert "Revenus retenus" in cushion  # mois de revenus de la date estimée, avec leur montant
    # Besoins fixés à la main : 1 500 + 380 de test = 1 880 €/mois -> 2 700 / 1 880 = 1,4 mois. Le bloc ouvert reste
    # ouvert si la page se redessine aussitôt (enregistrement en cours), avant l'événement « toggle »
    assert page.evaluate("""() => { document.querySelector('#budget [data-bud-block="plan"] summary').click(); renderBudget();
      return document.querySelector('#budget [data-bud-block="plan"]').open; }""")
    page.fill('#budget [data-plan="needs_override"]', "1500")
    page.locator('#budget [data-plan="needs_override"]').blur()
    page.wait_for_function("document.querySelector('#budget .bud-cushion-big').textContent.includes('1,4')")
    assert "fixés à la main" in page.inner_text("#budget .bud-cushion")
    # Mois où les besoins ont été fixés, gardé avec le plan : les changements prévus après ce mois s'y ajoutent
    assert page.evaluate("budget.plan.needs_override_from") == page.evaluate("localISO(new Date()).slice(0, 7)")
    # Les mois de référence restent réglables : ils servent encore aux revenus
    assert "pour tes revenus" in page.inner_text("#budget .bud-cushion")
    page.fill('#budget [data-plan="needs_override"]', "")
    page.locator('#budget [data-plan="needs_override"]').blur()
    page.wait_for_function("document.querySelector('#budget .bud-cushion-big').textContent.includes('2,5')")
    # Lien « fixe tes besoins à la main » du détail du calcul : réglages ouverts, curseur dans le champ
    page.click('#budget .bud-cushion [data-plan-needs-edit]')
    assert page.evaluate("""() => document.querySelector('#budget [data-bud-block="plan"]').open
      && document.activeElement === document.querySelector('#budget [data-plan="needs_override"]')""")
    # Investissement : 750 x 30 % = 225 €/mois, sous un minimum de 300 € par ordre -> cumuler 2 mois
    page.fill('#budget [data-plan="order_min"]', "300")
    page.locator('#budget [data-plan="order_min"]').blur()
    page.wait_for_function("document.querySelector('#budget .bud-cushion-kpis').textContent.includes('/ 2 mois')")
    # Mois de référence : un mois exclu sort de la moyenne (le plan est gardé côté serveur)
    page.click("#budget [data-plan-exclude] >> nth=-1")
    page.wait_for_selector("#budget .bud-chip.off")
    # Calculs purs (valeurs d'Enzo, à la main) : 3 023,76 € de livrets, 1 600 € de besoins, 20 % de 2 517 € épargnés
    # dont 70 % pour le livret = 352,38 €/mois. Cible 3 mois = 4 800 €, 3 930 € dès avril (−290 €) : 3 376,14 ;
    # 3 728,52 ; 4 080,90 ; 4 433,28 ; 4 785,66 en avril >= 3 930 -> avril, 5 mois. Sans la baisse : 5 138,04 en mai.
    calc = page.evaluate("""() => {
      const base = { ...PLAN_DEFAULT, changes: [{ from: "2027-04", target: "needs", amount: -290 }] };
      const save = () => 2517 * 0.20;
      return {
        april: projectCushion({ balance: 3023.76, start: "2026-12", needs: 1600, plan: base, refEnd: "2026-11", monthlySave: save }),
        may: projectCushion({ balance: 3023.76, start: "2026-12", needs: 1600, plan: { ...base, changes: [] }, refEnd: "2026-11", monthlySave: save }),
        full: projectCushion({ balance: 5000, start: "2026-12", needs: 1600, plan: base, refEnd: "2026-11", monthlySave: save }),
        never: projectCushion({ balance: 0, start: "2026-12", needs: 1600, plan: base, refEnd: "2026-11", monthlySave: () => 0 }),
        covered: cushionCovered(3023.76, 1600),
        order: etfOrderPlan(2517 * 0.20 * 0.30, 200), noOrder: etfOrderPlan(279, 200),
        shift: planShift({ ...base, stress: { extra_needs: 138, drop_income: true, income_amount: 380 } }, "2027-04", "2026-11"),
        fixed: planShift(base, "2027-06", "2026-12"),
        before: planShift({ ...base, changes: [{ from: "2026-10", target: "needs", amount: -290 }] }, "2026-12", "2026-11"),
        shares: [livretShare({ ...base, phases: [{ from: "2000-01", livret: 70 }, { from: "2027-04", livret: 50 }] }, "2027-05", false),
                 livretShare(base, "2027-05", true), livretShare({ ...base, after_cushion: null }, "2027-05", true)],
      };
    }""")
    assert calc["april"] == {"already": False, "key": "2027-04", "months": 5}
    assert calc["may"] == {"already": False, "key": "2027-05", "months": 6}
    assert calc["full"]["already"] is True and calc["never"]["key"] is None
    assert round(calc["covered"], 2) == 1.89  # 3 023,76 / 1 600
    assert calc["order"]["every"] == 2 and round(calc["order"]["amount"], 2) == 302.04 and calc["noOrder"] is None  # 151,02 x 2
    assert calc["shift"] == {"needs": -152, "revenue": -380}  # +138 − 290 de besoins, −380 de revenus
    assert calc["before"] == {"needs": 0, "revenue": 0}  # baisse d'octobre déjà dans les moyennes
    assert calc["fixed"] == {"needs": -290, "revenue": 0}  # besoins fixés en décembre : la fin du loyer compte encore en juin
    assert calc["shares"] == [50, 0, 70]
    page.click("#budget details.bud-cat >> nth=0")
    page.click("#budget [data-bud-ops] >> nth=0")
    assert "Agence Immo" in page.inner_text("#budget .bud-ops >> nth=0")
    # « Masquer les opérations » cache vraiment la liste (display: grid l'emportait sur hidden)
    page.click("#budget [data-bud-ops] >> nth=0")
    assert not page.is_visible("#budget .bud-ops >> nth=0")
    page.click("#budget [data-bud-ops] >> nth=0")
    assert page.is_visible("#budget .bud-ops >> nth=0")
    # Revenus détaillés (demande d'Enzo) : Salaire se déplie jusqu'à ses opérations, et un revenu mal rangé se corrige
    # sur place (VIR Famille, « Virement reçu » -> Remboursement) sans changer le total des revenus du mois
    rev = page.locator("#budget details.bud-rev", has_text="Salaire")
    rev.locator("summary").click()
    assert "VIR Gratification de stage" in rev.inner_text()
    fam = page.locator("#budget details.bud-rev", has_text="Virement reçu")
    fam.locator("summary").click()
    fam.locator("[data-bud-fix]").click()
    fam.locator("[data-bud-cat]").select_option("Revenus")
    fam.locator("[data-bud-sub]").fill("Remboursement")
    fam.locator("[data-bud-save]").click()
    page.wait_for_selector("#budget details.bud-rev:has-text('Remboursement')")
    assert "Virement reçu" not in page.inner_text("#budget") and "720" in page.inner_text("#budget .bud-big")
    page.click('#budget [data-bud-month="1"]')
    assert "Mois incomplet" in page.inner_text("#budget")
    assert "CB NOUVEAU COMMERCE" in page.inner_text("#budget")
    # Relevés depuis Drive : dossier pas encore configuré, adresse du compte de service inconnue sur le banc
    assert "Enregistrer le dossier" in page.inner_text("#budget .bud-drive")
    # À catégoriser : rangée dans Courses (catégories déjà utilisées proposées), « Toujours ainsi » crée la règle
    # dans l'onglet « Règles budget » ; elle reste une dépense, le total de la vue Année ci-dessous ne change pas
    page.select_option("#budget [data-bud-todo] [data-bud-cat]", "Courses")
    page.fill("#budget [data-bud-todo] [data-bud-sub]", "Épicerie")
    page.click("#budget [data-bud-save]")
    page.wait_for_function("!document.querySelector('#budget [data-bud-todo]')")
    assert "CB NOUVEAU COMMERCE" not in page.inner_text("#budget")
    # Vue Année (année civile du mois affiché) : mois complets du banc dans cette année (+720 € chacun) et le mois en
    # cours (loyer 540 + 23,40 à catégoriser, sans revenu). En octobre : 2 x 720 - 563,40 = +876,60, affiché +877 €.
    today = date.today()
    first = today.replace(day=1)
    previous = (first - timedelta(days=1)).replace(day=1)
    before = (previous - timedelta(days=1)).replace(day=1)
    full_months = sum(m.year == today.year for m in (before, previous))
    page.click('#budget [data-bud-view="annee"]')
    page.wait_for_selector('#budget [data-bud-view="annee"].active')
    assert str(today.year) in page.inner_text("#budget .bud-nav")
    assert re.sub(r"\D", "", page.inner_text("#budget .bud-big")) == str(abs(round(720 * full_months - 563.4)))
    assert "Dépenses moyennes" in page.inner_text("#budget .bud-chart") or full_months == 0
    page.click("#budget details.bud-cat >> nth=0")
    page.click("#budget [data-bud-ops] >> nth=0")
    assert page.inner_text("#budget .bud-ops >> nth=0").count("Agence Immo") == full_months + 1
    # Un mois touché sur le graphique repasse en vue Mois sur ce mois
    page.click(f'#budget [data-bud-pick="{first:%Y-%m}"]')
    page.wait_for_selector('#budget [data-bud-view="mois"].active')
    assert "Mois incomplet" in page.inner_text("#budget")
    page.go_back()
    page.wait_for_selector("#settings-home:not([hidden])")

    # Briefs : la ligne « Nouveau brief à lire » de l'Accueil ouvre la liste ; case « Lu » dans la liste et dans le
    # lecteur, le compte « à lire » de Plus suit, et la ligne de l'Accueil disparaît une fois le brief lu
    assert "2 à lire" in page.inner_text("#briefs-entry")
    page.click("#tabbar [data-view=home]")
    page.click("#alerts .watch-main:has-text('Nouveau brief')")
    page.wait_for_selector("#view-briefs:not([hidden]) #briefs-list .brief-item")
    assert visible_count(page, "#briefs-list .new") == 1
    page.check('#briefs-list [data-read="b1"]')
    assert visible_count(page, "#briefs-list .new") == 0  # lu : plus « Nouveau »
    assert "1 à lire" in page.inner_text("#briefs-entry-sub")
    assert "Nouveau brief" not in page.inner_text("#alerts")
    page.click('#briefs-list .brief-open[data-id="b2"]')
    page.wait_for_selector("#briefs-reader:not([hidden])")
    assert not page.is_checked("#brief-read-box")
    page.check("#brief-read-box")
    page.click("#briefs-back-bottom")  # bouton sous le brief, le même que celui du haut
    page.wait_for_selector("#briefs-list-view:not([hidden])")
    assert page.is_checked('#briefs-list [data-read="b2"]') and "tout est lu" in page.inner_text("#briefs-entry-sub")
    page.uncheck('#briefs-list [data-read="b1"]')
    page.wait_for_function("document.getElementById('briefs-entry-sub').textContent.includes('1 à lire')")
    # Rangé dans le Sheet : sans la copie de l'appareil, la page rechargée retrouve b2 lu et b1 à lire
    for _ in range(100):  # trois cases enregistrées (b1 coché, b2 coché, b1 décoché) avant de recharger
        if sum(1 for c in api_calls if c[:2] == ("POST", "/briefs/read") and c[2] == 200) == 3:
            break
        page.wait_for_timeout(100)
    page.evaluate("""() => { const k = 'portfolio-insights-settings'; const s = JSON.parse(localStorage.getItem(k));
                             delete s.readBriefs; localStorage.setItem(k, JSON.stringify(s)); }""")
    page.reload()
    page.wait_for_selector("#view-briefs:not([hidden]) #briefs-list .brief-item")
    page.wait_for_function("document.querySelector('#briefs-list [data-read=\"b2\"]').checked")
    assert not page.is_checked('#briefs-list [data-read="b1"]')
    page.click("#tabbar [data-view=settings]")

    # Essentiel masque l'onglet Perf., Complet le remet
    page.click("#detail-mode [data-detail=essentiel]")
    page.click("#tabbar [data-view=portfolio]")
    assert not page.is_visible("#portfolio-tabs [data-ptab=performance]")
    page.click("#tabbar [data-view=settings]")
    page.click("#detail-mode [data-detail=complet]")

    # Lien direct vers un onglet (rechargement : changer seulement le # ne relance pas la page)
    page.goto(page.url.split("#")[0] + "#suivi")
    page.reload()
    page.wait_for_selector("#view-suivi:not([hidden])")
    assert page.inner_text("#tabbar button.active").strip() == "Suivi"

    assert errors == [], f"erreurs JavaScript : {errors}"
    server_errors = [c for c in api_calls if c[2] >= 500]
    assert server_errors == [], f"erreurs 500 de l'API : {server_errors}"
    called = {re.sub(r"\?.*", "", path) for _, path, _ in api_calls}
    assert {"/portfolio/overview", "/portfolio/dividends", "/transactions", "/journal", "/budget", "/briefs"} <= called


def test_serveur_endormi_copie_affichee(app_page):
    """Deuxième ouverture pendant que Render se réveille (30 à 60 s sur le plan gratuit) : tout ce qui a été vu la fois
    d'avant s'affiche depuis la copie de l'appareil, sans attendre l'API (signalé par Enzo en novembre 2026)."""
    page, errors, _ = app_page
    # Première visite, serveur réveillé : chaque rubrique est chargée une fois (donc copiée)
    page.wait_for_selector("#home-tiles .tile")
    page.wait_for_function("document.getElementById('alerts').textContent.includes('Relire ta thèse')")
    page.click("#tabbar [data-view=portfolio]")
    page.click("#portfolio-tabs [data-ptab=performance]")
    page.wait_for_function("!/Chargement|Ouvre cet onglet|Calcul en cours/.test(document.getElementById('stats-periods').textContent)")
    page.click("#tabbar [data-view=suivi]")
    page.wait_for_selector("#tx-list .tx-row, #tx-list [data-tx]")
    page.click("[data-stab=fiscalite]")
    page.wait_for_function("!document.getElementById('realized-body').textContent.includes('Chargement')")
    realized = page.inner_text("#realized-body")
    page.click("#tabbar [data-view=home]")

    # Serveur endormi : les requêtes vers l'API restent sans réponse (la route posée en dernier passe en premier)
    pending = []
    page.route(lambda url: front_bench.API_HOST in url, lambda route: pending.append(route))
    page.reload()
    page.wait_for_selector("#home-content:not([hidden])")
    page.wait_for_function("document.getElementById('total-value').textContent.includes('346,80')")
    assert "mise à jour" in page.inner_text("#portfolio-stale")
    # Rubriques chargées après les positions : tuiles des dividendes, thèse à relire (journal), sans le serveur
    page.wait_for_selector("#home-tiles .tile")
    assert "Relire ta thèse" in page.inner_text("#alerts")
    # Au bout de 5 s, on dit que le serveur se réveille
    page.wait_for_function("document.getElementById('portfolio-stale').textContent.includes('réveil du serveur')", timeout=8000)
    page.click("#tabbar [data-view=portfolio]")
    page.click("#portfolio-tabs [data-ptab=performance]")
    page.wait_for_function("document.getElementById('stats-periods').querySelector('.stat, table, div') !== null"
                           " || !/Calcul en cours/.test(document.getElementById('stats-periods').textContent)", timeout=3000)
    page.click("#tabbar [data-view=suivi]")
    page.wait_for_selector("#tx-list .tx-row, #tx-list [data-tx]", timeout=3000)
    assert "Mise à jour" in page.inner_text("#tx-status")
    page.click("[data-stab=fiscalite]")
    assert page.inner_text("#realized-body") == realized
    assert pending, "l'appli aurait dû interroger l'API endormie"
    assert errors == [], f"erreurs JavaScript : {errors}"


def test_se_deconnecter_de_cet_appareil(app_page):
    """Appareil prêté : le bouton retire le code, la copie du portefeuille et les réglages qui disent ce que l'on
    détient, mais garde l'apparence (thème, taille du texte)."""
    page, errors, _ = app_page
    page.wait_for_selector("#home-tiles .tile")  # copie du portefeuille enregistrée sur l'appareil
    page.click("#tabbar [data-view=settings]")
    page.click('#settings-home [data-spage="token"]')
    assert page.is_hidden("#logout-card")  # pas de code mémorisé : rien à déconnecter
    page.fill("#settings-token", "code-de-test")
    page.click("#settings-token-save")
    page.wait_for_selector("#logout-card:not([hidden])")
    page.evaluate("Object.assign(settings, { theme: 'light', compare: ['AI.PA'], projection: { monthly: 300 } })")
    old_tag = page.evaluate("tokenTag()")
    page.click("#logout-device")
    assert "confirmer" in page.inner_text("#logout-device")  # premier toucher : demande de confirmation
    # Après la déconnexion, l'API refuse (comme en ligne sans code) : rien ne peut recréer les copies
    page.route("https://portfolio-app-blvx.onrender.com/**", lambda route: route.fulfill(status=401, json={"detail": "Code d'accès manquant"}))
    with page.expect_navigation():
        page.click("#logout-device")
    page.wait_for_selector("#tabbar")
    stored = page.evaluate("""() => ({ s: JSON.parse(localStorage.getItem('portfolio-insights-settings')),
        snap: localStorage.getItem('portfolio-insights-snapshot'), cache: localStorage.getItem('portfolio-insights-api-cache') })""")
    # Seuls l'apparence et l'affichage survivent (hypothèses du DCF à null sur ce banc, réécrites par la page)
    assert stored["s"]["theme"] == "light" and not stored["s"].get("token")
    assert not {"compare", "projection", "readBriefs", "hiddenWatch"} & set(stored["s"])
    assert stored["snap"] is None and (stored["cache"] is None or json.loads(stored["cache"])["tag"] != old_tag)
    assert not errors, errors


def test_pourquoi_ca_bouge(app_page):
    """Explications sous les chiffres (décembre 2026) : séance du jour, période, cours, prix juste, budget, patrimoine."""
    page, errors, api_calls = app_page
    clean = lambda s: s.replace("\u202f", " ").replace("\xa0", " ")  # noqa: E731
    page.wait_for_function("document.getElementById('day-why').textContent.includes('Air Liquide')")
    # Rendement depuis l'achat replié : deux pourcentages visibles dans la carte (jour et période), le reste au toucher
    assert not page.is_visible("#total-returns") and page.is_visible("#total-gain-short")
    page.click(".home-more summary")
    assert page.is_visible("#total-returns")

    page.wait_for_selector("#spark-why [data-why]")
    page.click("#spark-why [data-why]")
    page.wait_for_function("document.querySelectorAll('#spark-why .why-row').length === 3")
    why = clean(page.inner_text("#spark-why"))
    assert "Air Liquide" in why and "MSCI World" in why and "achats et ventes retirés" in why
    page.click("#spark-why [data-why]")
    assert not page.locator("#spark-why .why-box").count()
    page.click("[data-why-day]")
    page.wait_for_selector("#view-portfolio:not([hidden]) #positions-sort [data-sort=day].active")
    page.click("#history-why [data-why]")
    page.wait_for_selector("#history-why .why-row")
    # Opérations sur la courbe : celles du faux Sheet datent d'avant l'historique simulé, un achat y est ajouté
    page.wait_for_function("transactions !== null")
    page.evaluate("""() => { const d = overview.history.at(-5).date; transactions = [{ type: "Achat", ticker: "AI.PA", name: "Air Liquide", date: d, quantity: 1, price: 170, currency: "EUR", net: 170 }]; renderChart(); }""")
    assert page.evaluate("chart.data.datasets.find((x) => x.label === 'Achat').data[0].ops.length") == 1
    page.click("#chart-legend [data-line=p-trades]")
    assert not page.evaluate("chart.data.datasets.some((x) => x.label === 'Achat')")
    page.click("#chart-legend [data-line=p-trades]")
    # Courbe des baisses : 10 % sous le sommet au 2e relevé, dessinée face à l'indice
    page.click("#portfolio-tabs [data-ptab=performance]")
    page.wait_for_function("stats && !stats.storedAt")
    page.evaluate("""renderStatsRisk({ daily_returns: 5, volatility: null, drawdown: null, drawdown_curve: [["2026-12-01", 0, 0], ["2026-12-02", -0.1, -0.05], ["2026-12-03", -0.05, -0.02], ["2026-12-04", 0, 0], ["2026-12-07", 0, null]] })""")
    assert page.evaluate("drawdownChart.data.datasets.length") == 2 and "50 % du temps" in clean(page.inner_text("#stats-risk"))
    page.evaluate("transactions = null")
    page.click("#portfolio-tabs [data-ptab=positions]")

    # Fiche ouverte depuis une position, Yahoo coupé : celle du screener (cours, note), pas l'analyse en direct vide
    page.evaluate("loadMarket()")
    page.wait_for_function("market?.stocks?.length > 0")
    page.click('#positions [data-position="AI.PA"]')
    page.wait_for_selector("#view-stock:not([hidden]) .bigprice")
    assert "N/A" not in page.inner_text(".bigprice") and "/20" in page.inner_text("#view-stock .pillars")
    page.click("#price-periods [data-period=Tout]")
    page.wait_for_function("priceChart?.data.datasets.some((x) => x.label === 'Achat')")
    page.go_back()

    calc = page.evaluate("""() => {
      // Cours moyen de 100 € en 2021 au PER 20 (5 € de bénéfice) ; 180 € aujourd'hui pour 6 € -> bénéfice +20 %, PER 30 (+50 %)
      const days = Array.from({ length: 12 }, (_, i) => [`2021-${String(i + 1).padStart(2, "0")}-15`, 100]);
      const split = priceSplits(days, { eps: 6, eps_year: 2025, years: [{ year: 2021, pe: 20 }] }, 180)[0];
      // Prix juste de 100 à 120 € : le PER historique (140) s'ajoute au PER du secteur (100) ; cours stable
      const fair = fairWhyHtml(["2026-12-20", "2026-12-26"], [[110, null, null, 12, 0, 100, "f", 100], [110, null, null, 12, 0, 120, "f", 100, 140]]);
      const old = fairWhyHtml(["2026-10-20", "2026-10-26"], [[110, null, null, 12, 0, 100, "f"], [110, null, null, 12, 0, 120, "f"]]);
      // Trois mois à 1 000 € de loyer et 100 € de courses, puis 1 000 + 100 + 400 € de garage jamais vu : +400 €
      const month = (key, extra) => { const ops = [["Loyer", "Logement", 1000], ["Super", "Courses", 100], ...extra].map(([label, category, amount]) => ({ date: key + "-05", label, category, amount, kind: "depense" }));
        const cats = {}; ops.forEach((o) => (cats[o.category] = (cats[o.category] || 0) + o.amount)); return { key, ops, cats, dep: ops.reduce((a, o) => a + o.amount, 0) }; };
      const months = [month("2026-08", []), month("2026-09", []), month("2026-10", []), month("2026-11", [["GARAGE 12/11", "Voiture", 400]])];
      const gap = budgetGap(months, months[3]);
      // Livret 1 000 € puis 1 500 €, titres 2 000 € puis 2 300 € dont 200 € achetés : +800 € = 700 épargnés + 100 de marché
      const h = patrimonyHistory([{ date: "2026-11-01", total_value: 2000 }, { date: "2026-12-01", total_value: 2300 }],
        [{ history: [{ date: "2026-12-01", amount: 1500 }, { date: "2026-11-01", amount: 1000 }] }, { history: [{ date: "2026-12-01", amount: 50 }] }]);
      const part = patrimonySplit(h.points, [{ date: "2026-11-01", value: 2000, flow: 1900 }, { date: "2026-12-01", value: 2300, flow: 2100 }], []);
      return { split, fair, old, gap: { gap: gap.gap, cat: gap.rows[0].cat, unusual: gap.rows[0].ops[0].unusual }, why: budgetWhyHtml(months, months[3]), h, part };
    }""")
    assert round(calc["split"]["epsGrowth"], 4) == 0.2 and round(calc["split"]["peGrowth"], 4) == 0.5 and round(calc["split"]["price"], 4) == 0.8
    assert "PER historique" in calc["fair"] and "s'ajoute (140)" in calc["fair"] and "pas encore enregistré" in calc["old"]
    assert calc["gap"] == {"gap": 400, "cat": "Voiture", "unusual": True} and "coup unique" in calc["why"]
    assert [p["bank"] for p in calc["h"]["points"]] == [1050, 1550] and calc["h"]["assumed"] is True
    assert calc["part"] == {"total": 800, "market": 100, "saved": 700}

    page.click("#tabbar [data-view=settings]")
    page.click('#settings-home [data-spage="patrimoine"]')
    page.wait_for_selector("#patri-curve canvas")
    assert "depuis le" in page.inner_text("#patri-curve")
    page.wait_for_function("patriChart !== null")
    assert not errors, errors
    assert not [c for c in api_calls if c[2] >= 500], api_calls


def test_infobulle_de_la_courbe_donne_chaque_enveloppe_a_la_meme_date(app_page):
    """Bug signalé par Enzo (26/11/2026) : en mode Performance, le PEA disparaissait de l'infobulle sur les dates
    récentes. Le mode « index » de Chart.js prend le n-ième point de chaque courbe ; le PEA commençant plus tard que le
    Total, son n-ième point est à une autre date (ou n'existe pas). Ici : Total du 1er au 10 du mois, PEA du 5 au 10.
    Au 10, l'index 9 du Total n'existe pas côté PEA (6 points) : avant, PEA absent ; au 7, avant, le PEA de l'index 6
    n'existait pas non plus, et au 3 on lisait le PEA du 7 (index 2). Attendu : au 10, Total 9 et PEA 5 ; au 7, Total 6
    et PEA 2 ; au 3, Total seul (pas de PEA ce jour-là)."""
    page, errors, _ = app_page
    page.click("#tabbar [data-view=portfolio]")
    page.wait_for_function("chart && chart.options.interaction.mode === 'sameDate'")
    found = page.evaluate("""() => {
      const day = (d) => Date.UTC(2026, 10, d);
      const canvas = document.createElement("canvas");
      canvas.width = 400; canvas.height = 200;
      document.body.appendChild(canvas);
      const c = new Chart(canvas, {
        type: "line",
        data: { datasets: [
          { label: "Total", data: [...Array(10)].map((_, i) => ({ x: day(i + 1), y: i })) },
          { label: "PEA", data: [...Array(6)].map((_, i) => ({ x: day(i + 5), y: i })) },
        ] },
        options: { animation: false, responsive: false, scales: { x: { type: "linear" } } },
      });
      const at = (d) => c.getElementsAtEventForMode({ native: null, x: c.scales.x.getPixelForValue(day(d)), y: 50 },
        "sameDate", { intersect: false }, false).map((it) => [c.data.datasets[it.datasetIndex].label, c.data.datasets[it.datasetIndex].data[it.index].y]);
      return { d10: at(10), d7: at(7), d3: at(3) };
    }""")
    assert found == {"d10": [["Total", 9], ["PEA", 5]], "d7": [["Total", 6], ["PEA", 2]], "d3": [["Total", 2]]}
    assert not errors
