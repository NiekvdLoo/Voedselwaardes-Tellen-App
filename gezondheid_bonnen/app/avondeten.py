"""0.5.36: avondeten verplaatsen als je op een dag iets anders at (uit eten, kant-en-klaar, met terugwerkende kracht).

Geen weekmenu: de boodschappen staan al verdeeld over hun duur (duur.py). Voeg je een maaltijd toe op een dag waarop
een Vlees-, Vis- of Maaltijd-regel van een bon verdeeld staat, dan kies je per regel met één tik:

- door:      schuif 1 dag door;
- lege_dag:  naar de eerstvolgende lege dag (vanaf datum + 1, zonder ander avondeten, ook over de weekgrens);
- pauze:     nog te plannen; telt in geen enkele week mee tot je hem weer een dag geeft;
- laat:      laat staan (doet niets).

Opslag (kolommen op regels, zie duur.py): een regel die op die dag nog moet beginnen krijgt start_vast; een al
begonnen meerdaagse regel slaat alleen de geblokkeerde dag(en) over (overslaan), zodat eerdere dagen gelijk blijven.
Pauze zet pauze_op op de geblokkeerde dag; weer inplannen maakt daar start_vast of overslaan van.
"""
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from .db import get_conn
from .duur import (
    VERSE_MAX, _laad_regels_met_bon, _parse_datum, bedekte_dagen, dag_index, effectief_deel, in_vriezer, overslaan_set,
    is_parallel, parallel_vanaf, pauze_vanaf, plan_start,
)

AVOND_CATS = ("Vlees", "Vis", "Maaltijd")
KEUZES = ("door", "lege_dag", "pauze", "laat")
ZOEK_DAGEN = 60  # zo ver vooruit zoeken we een lege dag
HOUDBAAR_MAALTIJD = 3  # kant-en-klaar zonder bekende houdbaarheid
WAARSCHUW_DAGEN = 1  # melding als een gepauzeerd product binnen zoveel dagen over de datum gaat


def _avond(r: Dict[str, Any]) -> bool:
    return (r.get("categorie") or "") in AVOND_CATS and not r.get("uit")


def _bezet(datum: date, rijen: List[Dict[str, Any]], duren: Dict[int, int], behalve: int) -> bool:
    """Staat er op [datum] al avondeten: een verdeelde regel of een gegeten maaltijd (Vlees, Vis of Maaltijd)?"""
    return any(_avond(r) and r["id"] != behalve and dag_index(r, datum, duren.get(r["id"], 7)) is not None
               for r in rijen)


def lege_dag(vanaf: date, rijen: List[Dict[str, Any]], duren: Dict[int, int], behalve: int) -> date:
    """Eerste dag vanaf [vanaf] zonder ander avondeten (hoogstens ZOEK_DAGEN vooruit)."""
    for i in range(ZOEK_DAGEN):
        d = vanaf + timedelta(days=i)
        if not _bezet(d, rijen, duren, behalve):
            return d
    return vanaf + timedelta(days=ZOEK_DAGEN)


def overlap(datum: date, zonder_bon: Optional[int] = None) -> List[Dict[str, Any]]:
    """Verdeelde avondeten-regels van bonnen die op [datum] meetellen (de nieuwe maaltijd zelf niet)."""
    rijen, duren, standaard_deel = _laad_regels_met_bon()
    uit = []
    for r in rijen:
        if not _avond(r) or r.get("hand_toegevoegd") or r["bon_id"] == zonder_bon:
            continue
        if effectief_deel(r, standaard_deel) <= 0:
            continue  # niet voor jou
        dagen = duren.get(r["id"], 7)
        i = dag_index(r, datum, dagen)
        if i is None:
            continue
        deel = effectief_deel(r, standaard_deel) / 100.0
        uit.append({
            "regel_id": r["id"], "naam": r["naam"], "winkel": r.get("winkel") or "", "categorie": r["categorie"],
            "bon_datum": r["datum"], "dagen": dagen, "dag_nr": i + 1, "gestart": i > 0,
            "kcal_dag": round((r.get("kcal") or 0.0) * (r["gewicht_g"] / 100.0) * deel / dagen),
            "lege_dag": lege_dag(datum + timedelta(days=1), rijen, duren, r["id"]).isoformat(),
        })
    uit.sort(key=lambda x: -x["kcal_dag"])
    return uit


def _schrijf(regel_id: int, **velden: str) -> None:
    with get_conn() as conn:
        conn.execute(f"UPDATE regels SET {', '.join(f'{k} = ?' for k in velden)} WHERE id = ?",
                     (*velden.values(), regel_id))


def _bevries(rijen: List[Dict[str, Any]], r: Dict[str, Any], voor: date) -> None:
    """Latere aankopen van dezelfde productgroep wachten via _start op deze regel. Wie vóór [voor] al begonnen
    is, krijgt zijn huidige begin als start_vast, zodat hij niet met terugwerkende kracht opschuift.
    Wie nog niet begonnen is, schuift gewoon mee achter deze regel aan (geen overlap)."""
    groep = str(r.get("productgroep") or "").strip().lower()
    if not groep:
        return
    pv = parallel_vanaf()
    for x in rijen:
        if x["id"] == r["id"] or x.get("start_vast") or str(x.get("productgroep") or "").strip().lower() != groep:
            continue
        if is_parallel(x, pv):
            continue  # 0.5.44: parallelle aankopen wachten niet op deze regel; niets vast te zetten
        begin, gekocht = plan_start(x), _parse_datum(x.get("datum") or "")
        if begin and gekocht and begin < voor and gekocht >= (_parse_datum(r.get("datum") or "") or gekocht):
            _schrijf(x["id"], start_vast=begin.isoformat())


def _dagen_tussen(van: date, tot: date) -> List[date]:
    return [van + timedelta(days=i) for i in range((tot - van).days)]


def _verplaats_naar(r: Dict[str, Any], blok: date, doel: date, dagen: int) -> None:
    """Het deel vanaf [blok] begint op [doel]: start_vast als de regel op [blok] pas begint, anders overslaan."""
    if dag_index(r, blok, dagen) == 0 or plan_start(r) == blok:
        _schrijf(r["id"], start_vast=doel.isoformat())
    else:
        skip = overslaan_set(r) | set(_dagen_tussen(blok, doel))
        _schrijf(r["id"], overslaan=",".join(sorted(d.isoformat() for d in skip)))


def verplaats(datum: date, keuzes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pas de tik-keuzes toe, één regel tegelijk (zo landen twee regels met "lege dag" niet op dezelfde dag).
    Idempotent: een regel die op [datum] al niet meer meetelt, wordt overgeslagen."""
    resultaat = []
    for k in keuzes:
        rid, keuze = int(k.get("regel_id") or 0), str(k.get("keuze") or "")
        if keuze not in KEUZES:
            resultaat.append({"regel_id": rid, "keuze": keuze, "ok": False, "tekst": "onbekende keuze"})
            continue
        rijen, duren, _ = _laad_regels_met_bon()
        r = next((x for x in rijen if x["id"] == rid), None)
        dagen = duren.get(rid, 7) if r else 0
        if not r or not _avond(r) or dag_index(r, datum, dagen) is None:
            resultaat.append({"regel_id": rid, "keuze": keuze, "ok": True, "tekst": "telt die dag al niet meer mee"})
            continue
        if keuze == "laat":
            tekst = "blijft staan"
        elif keuze == "pauze":
            _bevries(rijen, r, datum)
            _schrijf(rid, pauze_op=datum.isoformat())
            tekst = "staat bij nog te plannen"
        else:
            doel = datum + timedelta(days=1) if keuze == "door" else lege_dag(datum + timedelta(days=1), rijen, duren, rid)
            _bevries(rijen, r, datum)
            _verplaats_naar(r, datum, doel, dagen)
            tekst = f"verder op {doel.strftime('%d-%m')}"
        resultaat.append({"regel_id": rid, "keuze": keuze, "ok": True, "tekst": tekst})
    return resultaat


def houdbaar_tot(r: Dict[str, Any]) -> Optional[date]:
    """Tot wanneer een gepauzeerd product goed blijft (None als het in de vriezer ligt of onbekend is)."""
    if in_vriezer(r):
        return None
    gekocht = _parse_datum(r.get("datum") or "")
    if not gekocht:
        return None
    dagen = int(r.get("houdbaar_dagen") or 0) or VERSE_MAX.get(r.get("categorie") or "") or HOUDBAAR_MAALTIJD
    return gekocht + timedelta(days=dagen - 1)


def gepauzeerd(vandaag: Optional[date] = None) -> List[Dict[str, Any]]:
    """Het lijstje "nog te plannen" voor de week-kaart, met een melding vlak voor (of na) de houdbaarheid."""
    vandaag = vandaag or date.today()
    rijen, duren, standaard_deel = _laad_regels_met_bon()
    uit = []
    for r in rijen:
        if not r.get("pauze_op") or r.get("uit"):
            continue
        dagen = duren.get(r["id"], 7)
        over = dagen - len(bedekte_dagen(r, dagen))
        tot = houdbaar_tot(r)
        melding = ""
        if tot and tot < vandaag:
            melding = f"over de datum sinds {tot.strftime('%d-%m')}"
        elif tot and (tot - vandaag).days <= WAARSCHUW_DAGEN:
            melding = "vandaag de laatste dag" if tot == vandaag else f"nog goed t/m {tot.strftime('%d-%m')}"
        deel = effectief_deel(r, standaard_deel) / 100.0
        uit.append({
            "regel_id": r["id"], "naam": r["naam"], "winkel": r.get("winkel") or "", "categorie": r.get("categorie") or "",
            "sinds": r["pauze_op"], "dagen_over": over, "houdbaar_tot": tot.isoformat() if tot else None,
            "ingevroren": in_vriezer(r, vandaag), "melding": melding,
            "kcal": round((r.get("kcal") or 0.0) * (r["gewicht_g"] / 100.0) * deel * over / max(1, dagen)),
            "lege_dag": lege_dag(vandaag, rijen, duren, r["id"]).isoformat(),
        })
    uit.sort(key=lambda x: (x["houdbaar_tot"] or "9999", x["regel_id"]))
    return uit


def inplannen(regel_id: int, doel: Optional[date], vandaag: Optional[date] = None) -> Dict[str, Any]:
    """Gepauzeerde regel weer een dag geven ([doel] None = eerstvolgende lege dag vanaf vandaag).
    Al gegeten dagen (voor de pauze) blijven staan; het resterende deel gaat verder op [doel]."""
    vandaag = vandaag or date.today()
    rijen, duren, _ = _laad_regels_met_bon()
    r = next((x for x in rijen if x["id"] == regel_id), None)
    if not r or not r.get("pauze_op"):
        return {"ok": False, "tekst": "staat niet op pauze"}
    dagen = duren.get(regel_id, 7)
    pauze = pauze_vanaf(r)
    if doel is None:
        doel = lege_dag(max(vandaag, pauze), rijen, duren, regel_id)
    doel = max(doel, pauze)  # niet vóór de pauze: dan zou het opnieuw met andere dagen overlappen
    _bevries(rijen, r, vandaag + timedelta(days=1))  # wat vandaag al meetelt, blijft staan
    al_gegeten = bedekte_dagen(r, dagen)
    if al_gegeten:
        skip = overslaan_set(r) | set(_dagen_tussen(pauze, doel))
        _schrijf(regel_id, pauze_op="", overslaan=",".join(sorted(d.isoformat() for d in skip)))
    else:
        _schrijf(regel_id, pauze_op="", start_vast=doel.isoformat())
    return {"ok": True, "tekst": f"ingepland vanaf {doel.strftime('%d-%m')}", "datum": doel.isoformat()}
