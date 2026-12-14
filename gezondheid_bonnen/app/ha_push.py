"""Push voedingssensoren naar Home Assistant via de Supervisor-proxy."""
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from typing import Optional, Any, Dict, List

from .duur import VOORRAAD_MACROS, _inname_voor_dag, _laad_regels_met_bon, _parse_datum, voorraad

log = logging.getLogger("ha_push")

SUPERVISOR_STATES_URL = "http://supervisor/core/api/states"
PUSH_INTERVAL_SEC = 120

_wake_event = threading.Event()
_push_lock = threading.Lock()
_loop_started = False


def _post_state(entity_id: str, state: Any, attributes: Dict[str, Any], token: str) -> None:
    url = f"{SUPERVISOR_STATES_URL}/{entity_id}"
    payload = json.dumps({"state": state, "attributes": attributes}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        resp.read()


def _get_supervisor_token() -> str:
    token = os.environ.get("SUPERVISOR_TOKEN", "").strip()
    if token:
        return token
    s6_path = "/run/s6/container_environment/SUPERVISOR_TOKEN"
    if os.path.isfile(s6_path):
        try:
            with open(s6_path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            pass
    return ""


def lees_state(entity_id: str) -> Optional[str]:
    """Lees de status van één entiteit via de Supervisor (bijv. de nachtmodus van het dashboard)."""
    token = _get_supervisor_token()
    if not token:
        return None
    req = urllib.request.Request(f"{SUPERVISOR_STATES_URL}/{entity_id}", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return str(json.loads(resp.read().decode("utf-8")).get("state"))
    except Exception:
        return None


def push_naar_ha() -> bool:
    """Bereken actuele voedingssensoren en push ze naar Home Assistant."""
    token = _get_supervisor_token()
    if not token:
        log.warning("HA push overgeslagen: SUPERVISOR_TOKEN ontbreekt")
        return False

    with _push_lock:
        try:
            rijen, duren, standaard_deel = _laad_regels_met_bon()
            vandaag = date.today()
            dag_nu = _inname_voor_dag(vandaag, rijen, duren, standaard_deel)

            actieve_bonnen = set()
            aantal_nakijken = 0
            for r in rijen:
                if r["uit"]:
                    continue
                if r.get("status") == "gok":
                    aantal_nakijken += 1
                start = _parse_datum(r.get("_start") or r["datum"])
                if not start:
                    continue
                dagen = duren.get(r["id"], 7)
                if dagen > 0 and start <= vandaag < start + timedelta(days=dagen):
                    actieve_bonnen.add(r["bon_id"])

            per_dag: List[Dict[str, Any]] = []
            for offset in range(28, 0, -1):
                d = vandaag - timedelta(days=offset)
                vals = _inname_voor_dag(d, rijen, duren, standaard_deel)
                per_dag.append({"datum": d.isoformat(), **vals})

            gem_7d = round(sum(d["kcal"] for d in per_dag[-7:]) / 7.0, 1)

            vr = voorraad(vandaag, rijen, duren, standaard_deel)
            rest = vr["resterend"]
            gem_14d = {k: sum(d[k] for d in per_dag[-14:]) / 14.0 for k in VOORRAAD_MACROS}
            dagen_genoeg = {
                k: (round(rest[k] / gem_14d[k], 1) if gem_14d[k] > 0 else None)
                for k in VOORRAAD_MACROS
            }
            bijgewerkt = datetime.now().astimezone().isoformat(timespec="seconds")

            sensoren = [
                (
                    "sensor.voeding_kcal_vandaag",
                    dag_nu["kcal"],
                    {
                        "unit_of_measurement": "kcal",
                        "state_class": "measurement",
                        "friendly_name": "Voeding kcal vandaag",
                        "icon": "mdi:food-apple",
                        "eiwit": dag_nu["eiwit"],
                        "kh": dag_nu["kh"],
                        "suiker": dag_nu["suiker"],
                        "vet": dag_nu["vet"],
                        "verzadigd": dag_nu.get("verzadigd", 0.0),
                        "vezel": dag_nu["vezel"],
                        "zout": dag_nu["zout"],
                        "aantal_bonnen_actief": len(actieve_bonnen),
                        "aantal_nakijken": aantal_nakijken,
                        "bijgewerkt": bijgewerkt,
                    },
                ),
                (
                    "sensor.voeding_eiwit_vandaag",
                    dag_nu["eiwit"],
                    {
                        "unit_of_measurement": "g",
                        "state_class": "measurement",
                        "friendly_name": "Voeding eiwit vandaag",
                        "icon": "mdi:food-apple",
                    },
                ),
                (
                    "sensor.voeding_koolhydraten_vandaag",
                    dag_nu["kh"],
                    {
                        "unit_of_measurement": "g",
                        "state_class": "measurement",
                        "friendly_name": "Voeding koolhydraten vandaag",
                        "icon": "mdi:food-apple",
                    },
                ),
                (
                    "sensor.voeding_suiker_vandaag",
                    dag_nu["suiker"],
                    {
                        "unit_of_measurement": "g",
                        "state_class": "measurement",
                        "friendly_name": "Voeding suiker vandaag",
                        "icon": "mdi:food-apple",
                    },
                ),
                (
                    "sensor.voeding_vet_vandaag",
                    dag_nu["vet"],
                    {
                        "unit_of_measurement": "g",
                        "state_class": "measurement",
                        "friendly_name": "Voeding vet vandaag",
                        "icon": "mdi:food-apple",
                    },
                ),
                (
                    "sensor.voeding_vezel_vandaag",
                    dag_nu["vezel"],
                    {
                        "unit_of_measurement": "g",
                        "state_class": "measurement",
                        "friendly_name": "Voeding vezel vandaag",
                        "icon": "mdi:food-apple",
                    },
                ),
                (
                    "sensor.voeding_zout_vandaag",
                    dag_nu["zout"],
                    {
                        "unit_of_measurement": "g",
                        "state_class": "measurement",
                        "friendly_name": "Voeding zout vandaag",
                        "icon": "mdi:food-apple",
                    },
                ),
                (
                    "sensor.voeding_kcal_gem_7d",
                    gem_7d,
                    {
                        "unit_of_measurement": "kcal",
                        "state_class": "measurement",
                        "friendly_name": "Voeding kcal gem. 7 dagen",
                        "icon": "mdi:food-apple",
                        "per_dag": per_dag,
                        "bijgewerkt": bijgewerkt,
                    },
                ),
                (
                    "sensor.voeding_voorraad_kcal",
                    round(rest["kcal"]),
                    {
                        "unit_of_measurement": "kcal",
                        "state_class": "measurement",
                        "friendly_name": "Voeding voorraad in huis",
                        "icon": "mdi:fridge-outline",
                        "resterend": rest,
                        "dagen_genoeg": dagen_genoeg,
                        "gem_inname_14d": {k: round(v, 1) for k, v in gem_14d.items()},
                        "op_datum": (
                            (vandaag + timedelta(days=round(dagen_genoeg["kcal"]))).isoformat()
                            if dagen_genoeg["kcal"] is not None
                            else None
                        ),
                        "aantal_producten": len(vr["producten"]),
                        "producten": vr["producten"][:15],
                        "bijgewerkt": bijgewerkt,
                    },
                ),
            ]

            for entity_id, state, attrs in sensoren:
                _post_state(entity_id, state, attrs, token)
            return True
        except urllib.error.HTTPError as e:
            log.warning("HA push mislukt (HTTP %s)", e.code)
        except Exception as e:
            log.warning("HA push mislukt: %s", type(e).__name__)
        return False


def trigger_push() -> None:
    """Plan direct een asynchrone push naar Home Assistant."""
    _wake_event.set()


def _push_loop() -> None:
    while True:
        _wake_event.clear()
        push_naar_ha()
        _wake_event.wait(timeout=PUSH_INTERVAL_SEC)


def start_ha_push_loop() -> None:
    """Start de achtergrondlus voor HA-pushes (bij opstarten, wijziging en elke 2 min)."""
    global _loop_started
    if _loop_started:
        return
    _loop_started = True
    t = threading.Thread(target=_push_loop, name="ha-push-loop", daemon=True)
    t.start()
