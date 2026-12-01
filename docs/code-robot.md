# Code des tâches de nuit (code robot)

Depuis décembre 2026, les tâches GitHub Actions (relevé du soir, notifications, frais des ETF, titres suivis, budget des
amis) peuvent utiliser leur propre code d'accès au lieu du code administrateur d'Enzo. Ce code n'ouvre que leurs routes :
pas de portefeuille, pas de budget, pas de soldes, aucune saisie. S'il fuitait dans un journal GitHub (public), les dégâts
seraient limités à ce que ces tâches lisent déjà (tickers suivis, alertes de prix, récap de la semaine).

## Mise en place (5 minutes)

1. **Render** (service de l'API) > Environment > Add Environment Variable : nom `ROBOT_TOKEN`, puis le bouton
   **Generate** pour la valeur (ou une suite d'au moins 24 caractères au hasard). Enregistrer : Render redéploie.
2. Copier cette valeur.
3. **GitHub** > dépôt > Settings > Secrets and variables > Actions > New repository secret : nom `ROBOT_ACCESS_TOKEN`,
   valeur collée.
4. Actions > « Vérifie le code d'accès » > Run workflow : doit afficher « utilisateur : Robot ».
5. Une fois une nuit passée sans alerte, supprimer le secret `APP_ACCESS_TOKEN` de GitHub (gardé en secours jusque-là).
   Seul `admin.yml` (construction manuelle d'un Sheet, devenue rare avec l'inscription libre) en a besoin : le recréer le
   temps de l'utiliser.

Un code de moins de 24 caractères est ignoré par l'API (il serait devinable).
