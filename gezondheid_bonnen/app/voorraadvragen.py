"""Voorraadvragen voor JARVIS in de Home-Hub-app: "Is X op?", alleen bij echte twijfel.

Sinds 0.5.31 komen de vragen uit de dagelijkse analyse (zie dag_analyse.py). Sinds 0.5.32 wordt alleen gevraagd als
BEIDE gelden, anders blijft de lijst leeg:
- onzeker: de productgroep heeft nog geen stabiel ritme (minder dan STABIEL_METINGEN gemeten duren) of de gemeten
  duren lopen sterk uiteen (spreiding > ONZEKER_SPREIDING). Een stabiel ritme (3+ metingen, spreiding <=
  STABIEL_SPREIDING) wordt nooit gevraagd, ook niet via de kcal-trend;
- impact: jouw deel van de aankoop is minstens MIN_KCAL kcal.
Twee aanleidingen:
1. einddatum: de verwachte einddatum ligt tussen VENSTER_VOOR dagen geleden en VENSTER_NA dag vooruit;
2. kcal-trend: met minstens TREND_HISTORIE_DAGEN dagen historie en een 7-daags gemiddelde dat meer dan
   TREND_STIJGING hoger ligt dan de 7 dagen ervoor, mag ook een onzekere grote kcal-drager uit de actieve voorraad
   gevraagd worden die nog niet bij zijn einddatum is.
Eerst de einddatum-vragen (dichtst bij de einddatum, dan meeste kcal), dan de trend-vragen (meeste kcal).
Geen maaltijden, geen regels die uit staan, geen regels waarvan je de duur zelf hebt vastgezet, en niet als de regel
al beantwoord is (op), overgeslagen is, of nog gesnoozed is (nog niet).

Antwoorden (per aankoopregel, nooit per product):
- op: deze aankoop krijgt zijn werkelijke duur (tot vandaag); het leren van verbruik telt dat als één meetpunt;
- nog_niet: SNOOZE_DAGEN dagen niet vragen; de duur blijft ongewijzigd, zodat later alsnog de echte einddatum komt;
- overslaan: deze regel nooit meer vragen; de duur blijft ongewijzigd.
"""
import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .db import get_instelling, set_instelling
from .duur import _inname_voor_dag, _laad_regels_met_bon, _parse_datum, effectief_deel

MAX_VRAGEN = 2
VENSTER_VOOR = 3   # einddatum hoogstens zoveel dagen geleden
VENSTER_NA = 1     # einddatum hoogstens zoveel dagen vooruit
SNOOZE_DAGEN = 4
BEWAAR_DAGEN = 90  # antwoorden zo lang onthouden

# 0.5.32: alleen echte twijfel
MIN_KCAL = 1000            # jouw deel van één aankoop
STABIEL_METINGEN = 3
STABIEL_SPREIDING = 0.25   # standaardafwijking / gemiddelde van de gemeten duren
ONZEKER_SPREIDING = 0.40
TREND_HISTORIE_DAGEN = 14
TREND_STIJGING = 0.15      # 7-daags gemiddelde meer dan 15 % hoger dan de 7 dagen ervoor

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


def zekerheid(r: Dict[str, Any]) -> str:
    """'stabiel', 'onzeker' of 'redelijk' op basis van het geleerde ritme van de productgroep."""
    n = int(r.get("_metingen") or 0)
    sp = r.get("_spreiding")
    if n >= STABIEL_METINGEN and sp is not None and sp <= STABIEL_SPREIDING:
        return "stabiel"
    if n < STABIEL_METINGEN or (sp is not None and sp > ONZEKER_SPREIDING):
        return "onzeker"
    return "redelijk"


def kcal_mijn_deel(r: Dict[str, Any], standaard_deel: float) -> float:
    return float(r.get("kcal") or 0) * float(r.get("gewicht_g") or 0) / 100.0 * effectief_deel(r, standaard_deel) / 100.0


def kcal_trend(vandaag: date, rijen: List[Dict[str, Any]], duren: Dict[int, int],
               standaard_deel: float) -> Optional[Tuple[float, float]]:
    """(gemiddelde 7 dagen daarvoor, gemiddelde laatste 7 dagen) als je kcal duidelijk oploopt, anders None.
    Alleen met minstens TREND_HISTORIE_DAGEN dagen historie."""
    data = [d for d in (_parse_datum(r.get("datum") or "") for r in rijen) if d]
    if not data or (vandaag - min(data)).days < TREND_HISTORIE_DAGEN:
        return None
    dag = lambda i: _inname_voor_dag(vandaag - timedelta(days=i), rijen, duren, standaard_deel)["kcal"]  # noqa: E731
    recent = sum(dag(i) for i in range(1, 8)) / 7.0
    ervoor = sum(dag(i) for i in range(8, 15)) / 7.0
    if ervoor > 0 and recent > ervoor * (1 + TREND_STIJGING):
        return ervoor, recent
    return None


def _datum_kort(r: Dict[str, Any]) -> str:
    gekocht = _parse_datum(r.get("datum") or "")
    return gekocht.strftime("%d-%m") if gekocht else str(r.get("datum") or "")


def kandidaten(
    vandaag: date, rijen: List[Dict[str, Any]], duren: Dict[int, int],
    alle: Optional[Dict[str, Dict[str, str]]] = None, standaard_deel: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Alle regels die nu gevraagd mogen worden, beste eerst. Leeg als er geen echte twijfel is."""
    alle = alle if alle is not None else antwoorden()
    if standaard_deel is None:
        standaard_deel = float(get_instelling("standaard_deel_pct", "50") or 50)
    trend = kcal_trend(vandaag, rijen, duren, standaard_deel)
    einddatum: List[Tuple[Tuple[int, float, int], Dict[str, Any]]] = []
    via_trend: List[Tuple[Tuple[float, int], Dict[str, Any]]] = []
    for r in rijen:
        if r.get("uit") or r.get("hand_toegevoegd") or r.get("dagen_vast"):
            continue
        if geblokkeerd(r["id"], vandaag, alle):
            continue
        if zekerheid(r) != "onzeker":
            continue
        kcal = kcal_mijn_deel(r, standaard_deel)
        if kcal < MIN_KCAL:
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
        vraag = {
            "regel_id": r["id"],
            "naam": r["naam"],
            "gekocht": r.get("datum") or "",
            "winkel": r.get("winkel") or "",
            "reden": "",
            "dagen_verwacht": dagen,
            "dagen_sinds_start": (vandaag - start).days,
            "kcal": round(kcal),
            "aanleiding": "einddatum",
        }
        if vandaag - timedelta(days=VENSTER_VOOR) <= eind <= vandaag + timedelta(days=VENSTER_NA):
            if snooze_tot:
                vraag["reden"] = f"vorige keer nog niet op; gekocht op {_datum_kort(r)}"
            else:
                vraag["reden"] = f"verwacht na ~{dagen} dagen op, gekocht op {_datum_kort(r)}; ritme nog onzeker"
            einddatum.append(((abs((eind - vandaag).days), -kcal, r["id"]), vraag))
        elif trend and vandaag < eind:
            ervoor, recent = trend
            vraag["aanleiding"] = "kcal_trend"
            vraag["reden"] = (f"je kcal per dag loopt op (van ~{round(ervoor)} naar ~{round(recent)}); dit telt zwaar "
                              f"mee en het ritme is nog onzeker; gekocht op {_datum_kort(r)}")
            via_trend.append(((-kcal, r["id"]), vraag))
    einddatum.sort(key=lambda k: k[0])
    via_trend.sort(key=lambda k: k[0])
    return [v for _, v in einddatum] + [v for _, v in via_trend]


def kies(vandaag: date, rijen: List[Dict[str, Any]], duren: Dict[int, int], aantal: int = MAX_VRAGEN,
         standaard_deel: Optional[float] = None) -> List[Dict[str, Any]]:
    return kandidaten(vandaag, rijen, duren, standaard_deel=standaard_deel)[:aantal]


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
    rijen, duren, standaard_deel = _laad_regels_met_bon()
    uit = []
    for v in kandidaten(vandaag, rijen, duren, standaard_deel=standaard_deel):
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
