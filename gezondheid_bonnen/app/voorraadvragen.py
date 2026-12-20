"""Voorraadvragen voor JARVIS in de Home-Hub-app: "Is X op?" als een product rond zijn verwachte einddatum zit.

Sinds 0.5.31 komen de vragen uit de dagelijkse analyse (zie dag_analyse.py). Selectie:
- alleen regels waarvan de verwachte einddatum tussen VENSTER_VOOR dagen geleden en VENSTER_NA dag vooruit ligt;
- eerst wat het dichtst bij de einddatum zit, dan wat vaker gekocht is, dan verse producten;
- geen maaltijden, geen regels die uit staan, geen regels waarvan je de duur zelf hebt vastgezet;
- niet als de regel al beantwoord is (op), overgeslagen is, of nog gesnoozed is (nog niet).

Antwoorden (per aankoopregel, nooit per product):
- op: deze aankoop krijgt zijn werkelijke duur (tot vandaag); het leren van verbruik telt dat als één meetpunt;
- nog_niet: SNOOZE_DAGEN dagen niet vragen; de duur blijft ongewijzigd, zodat later alsnog de echte einddatum komt;
- overslaan: deze regel nooit meer vragen; de duur blijft ongewijzigd.
"""
import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .db import get_instelling, set_instelling
from .duur import VERSE_MAX, _laad_regels_met_bon, _parse_datum

MAX_VRAGEN = 2
VENSTER_VOOR = 3   # einddatum hoogstens zoveel dagen geleden
VENSTER_NA = 1     # einddatum hoogstens zoveel dagen vooruit
SNOOZE_DAGEN = 4
BEWAAR_DAGEN = 90  # antwoorden zo lang onthouden

OP = "op"
NOG_NIET = "nog_niet"
OVERSLAAN = "overslaan"
STATUSSEN = (OP, NOG_NIET, OVERSLAAN)

# oude /deel/vragen (Home-Hub-versies zonder dag-analyse)
COOLDOWN_DAGEN = 3


def _lees(sleutel: str) -> Dict[str, Any]:
    try:
        return json.loads(get_instelling(sleutel, "{}") or "{}")
    except Exception:
        return {}


def antwoorden() -> Dict[str, Dict[str, str]]:
    """{regel_id: {"status", "datum", "snooze_tot"?}}"""
    return _lees("voorraadvragen_status")


def registreer_antwoord(regel_id: int, status: str, vandaag: date) -> None:
    alle = antwoorden()
    item: Dict[str, str] = {"status": status, "datum": vandaag.isoformat()}
    if status == NOG_NIET:
        item["snooze_tot"] = (vandaag + timedelta(days=SNOOZE_DAGEN)).isoformat()
    alle[str(regel_id)] = item
    grens = (vandaag - timedelta(days=BEWAAR_DAGEN)).isoformat()
    alle = {k: v for k, v in alle.items() if v.get("datum", "") >= grens}
    set_instelling("voorraadvragen_status", json.dumps(alle))


def geblokkeerd(regel_id: int, vandaag: date, alle: Optional[Dict[str, Dict[str, str]]] = None) -> bool:
    """True als deze regel nu niet gevraagd mag worden: beantwoord (op), overgeslagen of nog gesnoozed."""
    a = (alle if alle is not None else antwoorden()).get(str(regel_id))
    if not a:
        return False
    if a.get("status") in (OP, OVERSLAAN):
        return True
    tot = _parse_datum(a.get("snooze_tot", ""))
    return bool(tot and vandaag < tot)


def _groep(r: Dict[str, Any]) -> str:
    return str(r.get("productgroep") or r.get("naam") or "").strip().lower()


def kandidaten(
    vandaag: date, rijen: List[Dict[str, Any]], duren: Dict[int, int],
    alle: Optional[Dict[str, Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Alle regels die nu gevraagd mogen worden, beste eerst."""
    alle = alle if alle is not None else antwoorden()
    aankoopdagen: Dict[str, set] = {}
    for r in rijen:
        if not r.get("hand_toegevoegd"):
            aankoopdagen.setdefault(_groep(r), set()).add(r.get("datum"))
    gevonden: List[Tuple[Tuple[int, int, int], Dict[str, Any]]] = []
    for r in rijen:
        if r.get("uit") or r.get("hand_toegevoegd") or r.get("dagen_vast"):
            continue
        if geblokkeerd(r["id"], vandaag, alle):
            continue
        start = _parse_datum(r.get("_start") or r.get("datum") or "")
        dagen = duren.get(r["id"], 7)
        if not start or dagen <= 0 or start > vandaag:
            continue
        eind = start + timedelta(days=dagen)
        a = alle.get(str(r["id"])) or {}
        snooze_tot = _parse_datum(a.get("snooze_tot", "")) if a.get("status") == NOG_NIET else None
        if snooze_tot and snooze_tot > eind:
            eind = snooze_tot  # na "nog niet" telt het einde van de snooze als nieuwe verwachte einddatum
        if not (vandaag - timedelta(days=VENSTER_VOOR) <= eind <= vandaag + timedelta(days=VENSTER_NA)):
            continue
        keer = len(aankoopdagen.get(_groep(r), ()))
        vers = r.get("categorie") in VERSE_MAX
        sinds = (vandaag - start).days
        gekocht = _parse_datum(r.get("datum") or "")
        if snooze_tot:
            reden = f"vorige keer nog niet op; gekocht op {gekocht.strftime('%d-%m') if gekocht else r.get('datum')}"
        else:
            reden = f"meestal na ~{dagen} dagen op, gekocht op {gekocht.strftime('%d-%m') if gekocht else r.get('datum')}"
        vraag = {
            "regel_id": r["id"],
            "naam": r["naam"],
            "gekocht": r.get("datum") or "",
            "winkel": r.get("winkel") or "",
            "reden": reden,
            "dagen_verwacht": dagen,
            "dagen_sinds_start": sinds,
        }
        gevonden.append(((abs((eind - vandaag).days), -keer, 0 if vers else 1), vraag))
    gevonden.sort(key=lambda k: (k[0], k[1]["regel_id"]))
    return [v for _, v in gevonden]


def kies(vandaag: date, rijen: List[Dict[str, Any]], duren: Dict[int, int], aantal: int = MAX_VRAGEN) -> List[Dict[str, Any]]:
    return kandidaten(vandaag, rijen, duren)[:aantal]


def werkelijke_dagen(r: Dict[str, Any], vandaag: date) -> int:
    """Duur van deze aankoop als hij vandaag op is."""
    start = _parse_datum(r.get("_start") or r.get("datum") or "") or vandaag
    return max(1, (vandaag - start).days)


def nieuwe_vragen(vandaag: date) -> List[Dict[str, Any]]:
    """Oude /deel/vragen: hoogstens MAX_VRAGEN per dag en per regel één keer per COOLDOWN_DAGEN dagen."""
    gesteld = _lees("voorraadvragen_gesteld")
    vandaag_s = vandaag.isoformat()
    ruimte = MAX_VRAGEN - sum(1 for d in gesteld.values() if d == vandaag_s)
    if ruimte <= 0:
        return []
    rijen, duren, _ = _laad_regels_met_bon()
    uit = []
    for v in kandidaten(vandaag, rijen, duren):
        laatst = _parse_datum(gesteld.get(str(v["regel_id"]), ""))
        if laatst and (vandaag - laatst).days < COOLDOWN_DAGEN:
            continue
        gesteld[str(v["regel_id"])] = vandaag_s
        uit.append(v)
        if len(uit) >= ruimte:
            break
    grens = (vandaag - timedelta(days=60)).isoformat()
    set_instelling("voorraadvragen_gesteld", json.dumps({k: d for k, d in gesteld.items() if d >= grens}))
    return uit
