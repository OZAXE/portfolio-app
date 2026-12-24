"""
Attend l'heure d'envoi des notifications : 8 h 07 pour le passage du matin, 18 h 07 pour celui du soir (Paris, été compris).

GitHub lance ses tâches planifiées avec 3 à 10 h de retard (décembre 2026 : « matin » reçu entre 14 h et 18 h, « soir »
entre 21 h et 0 h 30). On ne peut pas l'accélérer, mais on peut partir plus tôt et attendre l'heure :
- le matin est lancé par le calcul de la nuit dès qu'il a fini (vers 3 h du matin), puis attend 8 h 07 ;
- le soir est planifié à 11 h 37 UTC et attend 18 h 07.
Une tâche GitHub est limitée à 6 h, et l'envoi du matin peut lui-même attendre 3 h la fin d'un calcul : on attend donc
WAIT_MAX au plus, puis on lance la suite (relais) si l'heure est encore loin.

    python screener/attente.py matin     # écrit relais=1 ou trop_tard=1 dans GITHUB_OUTPUT, rien quand c'est l'heure
"""

import logging
import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

PARIS = ZoneInfo("Europe/Paris")
SEND_HOUR = {"matin": 8, "soir": 18}
SEND_MINUTE = 7
WAIT_MAX = 170 * 60  # secondes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("attente")


def seconds_to_send(passage: str, now: datetime) -> float | None:
    """Secondes avant l'heure d'envoi (0 : elle est passée, envoyer tout de suite). None : un passage du soir démarré
    après minuit est trop tard, personne ne veut une notification à 2 h ; celui du matin annoncera le brief.
    Un passage du matin démarré après 20 h (calcul déjà fini) vise le lendemain."""
    now = now.astimezone(PARIS)
    if passage == "soir" and now.hour < 8:
        return None
    target = now.replace(hour=SEND_HOUR[passage], minute=SEND_MINUTE, second=0, microsecond=0)
    if passage == "matin" and now.hour >= 20:
        target += timedelta(days=1)
    # En secondes réelles : deux dates du même fuseau se soustraient à l'horloge, donc 1 h d'écart au changement d'heure
    return max(target.timestamp() - now.timestamp(), 0.0)


def relay(passage: str) -> None:
    """Relance le workflow (jeton du workflow, permission actions: write) pour attendre la suite."""
    response = requests.post(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/notifications.yml/dispatches",
        json={"ref": "main", "inputs": {"passage": passage, "attendre": "true"}}, timeout=30,
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json"})
    response.raise_for_status()


def output(line: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def main(passage: str) -> None:
    left = seconds_to_send(passage, datetime.now(PARIS))
    if left is None:
        log.info("passage du soir démarré après minuit : rien à envoyer")
        return output("trop_tard=1")
    log.info("passage du %s : %.0f min avant l'heure d'envoi", passage, left / 60)
    time.sleep(min(left, WAIT_MAX))
    if left > WAIT_MAX:
        relay(passage)
        log.info("suite de l'attente confiée à un nouveau lancement")
        output("relais=1")


if __name__ == "__main__":
    main(sys.argv[1])
