"""Voorraadvragen voor JARVIS in de Home-Hub-app: "Is X op?" als een product volgens de duur op zou moeten zijn.

Frequentielimiet, zodat het niet gaat zeuren:
- hoogstens MAX_PER_DAG vragen per dag;
- per regel hoogstens één vraag per COOLDOWN_DAGEN dagen;
- alleen producten waarvan de duur in de afgelopen VENSTER_DAGEN dagen is afgelopen (oudere zijn al vergeten);
- geen maaltijden, geen regels die uit staan en geen regels waarvan je de duur al zelf hebt vastgezet.
"""
import json
from datetime import date, datetime, timedelta
from typing import Any, Dict, List

from .db import get_instelling, set_instelling
from .duur import _laad_regels_met_bon, _parse_datum

MAX_PER_DAG = 2
COOLDOWN_DAGEN = 3
VENSTER_DAGEN = 7
NOG_NIET_EXTRA_DAGEN = 3


def _gesteld() -> Dict[str, str]:
    try:
        return json.loads(get_instelling("voorraadvragen_gesteld", "{}") or "{}")
    except Exception:
        return {}


def nieuwe_vragen(vandaag: date) -> List[Dict[str, Any]]:
    """Geeft de vragen die nu gesteld mogen worden en onthoudt dat ze gesteld zijn."""
    gesteld = _gesteld()
    vandaag_s = vandaag.isoformat()
    al_vandaag = sum(1 for d in gesteld.values() if d == vandaag_s)
    ruimte = MAX_PER_DAG - al_vandaag
    if ruimte <= 0:
        return []
    rijen, duren, _ = _laad_regels_met_bon()
    kandidaten = []
    for r in rijen:
        if r.get("uit") or r.get("hand_toegevoegd") or r.get("dagen_vast"):
            continue
        start = _parse_datum(r.get("_start") or r["datum"])
        dagen = duren.get(r["id"], 7)
        if not start or dagen <= 0:
            continue
        eind = start + timedelta(days=dagen)
        if not (vandaag - timedelta(days=VENSTER_DAGEN) <= eind <= vandaag):
            continue
        laatst = _parse_datum(gesteld.get(str(r["id"]), ""))
        if laatst and (vandaag - laatst).days < COOLDOWN_DAGEN:
            continue
        kcal = (r.get("kcal") or 0) * (r.get("gewicht_g") or 0) / 100.0
        kandidaten.append((kcal, r, start, dagen))
    # grootste producten eerst: daar maakt een verkeerde duur het meeste uit
    kandidaten.sort(key=lambda k: -k[0])
    uit = []
    for _, r, start, dagen in kandidaten[:ruimte]:
        gesteld[str(r["id"])] = vandaag_s
        uit.append({
            "regel_id": r["id"],
            "naam": r["naam"],
            "gekocht": r["datum"],
            "winkel": r.get("winkel") or "",
            "dagen_verwacht": dagen,
            "dagen_sinds_start": (vandaag - start).days,
        })
    # oude meldingen opruimen
    grens = (vandaag - timedelta(days=60)).isoformat()
    gesteld = {k: v for k, v in gesteld.items() if v >= grens}
    set_instelling("voorraadvragen_gesteld", json.dumps(gesteld))
    return uit


def antwoord_dagen(r: Dict[str, Any], op: bool, vandaag: date) -> int:
    """Nieuwe vaste duur voor een regel na het antwoord: op = tot vandaag, nog niet = een paar dagen extra."""
    start = _parse_datum(r.get("_start") or r.get("datum") or "") or vandaag
    sinds = max(1, (vandaag - start).days)
    return sinds if op else sinds + NOG_NIET_EXTRA_DAGEN
