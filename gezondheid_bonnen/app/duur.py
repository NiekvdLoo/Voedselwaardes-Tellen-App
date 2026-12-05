"""Gaat-mee-logica, stukgewichten en dag-/weekinname berekening."""
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .db import get_conn, get_instelling

STUK_GEWICHT: Dict[str, int] = {
    "ei": 60,
    "banaan": 120,
    "appel": 150,
    "broodje": 60,
    "komkommer": 350,
    "paprika": 160,
    "avocado": 170,
    "ui": 100,
    "citroen": 100,
}

VERSE_MAX: Dict[str, int] = {
    "Vlees": 7,
    "Vis": 7,
    "Groente/fruit": 7,
    "Zuivel": 7,
    "Brood": 4,
}

VASTE_STANDAARDEN: Dict[str, int] = {
    "Eieren": 10,
    "Beleg": 21,
    "Droog": 30,
    "Suiker/meel/olie": 120,
    "Kruiden": 90,
    "Kruidenmix": 1,
    "Sauzen": 21,
    "Snack": 3,
    "Drinken": 7,
    "Maaltijd": 1,
}


MACROS = ("kcal", "eiwit", "kh", "suiker", "vet", "verzadigd", "vezel", "zout")


def _parse_datum(s: str) -> Optional[date]:
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s.strip()[:10], fmt).date()
        except ValueError:
            continue
    return None


def _bereken_verse_duren(rijen: List[Dict[str, Any]]) -> Dict[int, int]:
    """Bereken effectieve dagen voor alle regels op basis van datum en categorie."""
    per_cat: Dict[str, List[Tuple[date, int]]] = {}
    for r in rijen:
        if r.get("hand_toegevoegd"):
            continue
        cat = r["categorie"]
        if cat not in VERSE_MAX:
            continue
        dt = _parse_datum(r["datum"]) or _parse_datum(r["aangemaakt"][:10]) or date.today()
        per_cat.setdefault(cat, []).append((dt, r["id"]))

    uitkomst: Dict[int, int] = {}
    for cat, items in per_cat.items():
        mx = VERSE_MAX[cat]
        unieke_data = sorted({dt for dt, _ in items})
        intervallen: List[int] = []
        volgende_dag: Dict[date, int] = {}
        for i in range(len(unieke_data) - 1):
            gap = max(1, (unieke_data[i + 1] - unieke_data[i]).days)
            intervallen.append(min(gap, mx))
            volgende_dag[unieke_data[i]] = min(gap, mx)
        gem_interval = round(sum(intervallen) / len(intervallen)) if intervallen else 7
        laatste_duur = max(1, min(gem_interval, mx))
        if unieke_data:
            volgende_dag[unieke_data[-1]] = laatste_duur
        for dt, rid in items:
            uitkomst[rid] = volgende_dag.get(dt, min(7, mx))
    return uitkomst


def effectieve_dagen_map(rijen: List[Dict[str, Any]]) -> Dict[int, int]:
    verse = _bereken_verse_duren(rijen)
    result: Dict[int, int] = {}
    for r in rijen:
        rid = r["id"]
        if r["dagen"] is not None and r["dagen"] > 0:
            result[rid] = int(r["dagen"])
        elif r.get("hand_toegevoegd"):
            result[rid] = 1
        elif r["categorie"] in VERSE_MAX:
            result[rid] = verse.get(rid, VERSE_MAX[r["categorie"]])
        else:
            result[rid] = VASTE_STANDAARDEN.get(r["categorie"], 7)
    return result


def effectief_deel(r: Dict[str, Any], standaard_deel: float) -> float:
    if r.get("hand_toegevoegd"):
        return float(r["deel_pct"] if r["deel_pct"] is not None else 100.0)
    return float(r["deel_pct"] if r["deel_pct"] is not None else standaard_deel)


def _laad_regels_met_bon() -> Tuple[List[Dict[str, Any]], Dict[int, int], float]:
    standaard_deel = float(get_instelling("standaard_deel_pct", "50") or 50)
    with get_conn() as conn:
        rijen = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, b.datum, b.aangemaakt, b.winkel
                FROM regels r
                JOIN bonnen b ON b.id = r.bon_id
                WHERE b.status = 'klaar'
                """
            ).fetchall()
        ]
    duren = effectieve_dagen_map(rijen)
    return rijen, duren, standaard_deel


def inname(dag: date) -> Dict[str, float]:
    """Som over regels van macro_totaal * deel * (1 / dagen) voor een gegeven dag."""
    rijen, duren, standaard_deel = _laad_regels_met_bon()
    return _inname_voor_dag(dag, rijen, duren, standaard_deel)


def _inname_voor_dag(
    dag: date,
    rijen: List[Dict[str, Any]],
    duren: Dict[int, int],
    standaard_deel: float,
) -> Dict[str, float]:
    som = {k: 0.0 for k in MACROS}
    for r in rijen:
        if r["uit"]:
            continue
        start = _parse_datum(r["datum"])
        if not start:
            continue
        dagen = duren.get(r["id"], 7)
        if dagen <= 0:
            continue
        eind = start + timedelta(days=dagen)
        if start <= dag < eind:
            deel = effectief_deel(r, standaard_deel) / 100.0
            factor = (r["gewicht_g"] / 100.0) * deel / dagen
            for k in som:
                som[k] += (r.get(k) or 0.0) * factor
    return {k: round(v, 1) for k, v in som.items()}


def weekoverzicht(van: date) -> Dict[str, Any]:
    rijen, duren, standaard_deel = _laad_regels_met_bon()
    dagen_lijst = []
    totaal = {k: 0.0 for k in MACROS}
    for i in range(7):
        d = van + timedelta(days=i)
        dag_inname = _inname_voor_dag(d, rijen, duren, standaard_deel)
        dagen_lijst.append({"datum": d.isoformat(), **dag_inname})
        for k in totaal:
            totaal[k] += dag_inname[k]
    totaal = {k: round(v, 1) for k, v in totaal.items()}
    return {
        "van": van.isoformat(),
        "tot": (van + timedelta(days=6)).isoformat(),
        "standaard_deel_pct": standaard_deel,
        "totaal": totaal,
        "per_dag": dagen_lijst,
    }


def dag_detail(dag: date) -> Dict[str, Any]:
    """Wat telt er mee op één dag: per regel de bijdrage, gesorteerd op kcal (voor het dagfilter)."""
    rijen, duren, standaard_deel = _laad_regels_met_bon()
    posten: List[Dict[str, Any]] = []
    som = {k: 0.0 for k in MACROS}
    for r in rijen:
        if r["uit"]:
            continue
        start = _parse_datum(r["datum"])
        dagen = duren.get(r["id"], 7)
        if not start or dagen <= 0 or not (start <= dag < start + timedelta(days=dagen)):
            continue
        deel = effectief_deel(r, standaard_deel) / 100.0
        factor = (r["gewicht_g"] / 100.0) * deel / dagen
        bijdrage = {k: round((r.get(k) or 0.0) * factor, 1) for k in MACROS}
        for k in som:
            som[k] += (r.get(k) or 0.0) * factor
        posten.append({
            "regel_id": r["id"], "bon_id": r["bon_id"], "naam": r["naam"], "winkel": r["winkel"],
            "bon_datum": r["datum"], "maaltijd": bool(r.get("hand_toegevoegd")), "dag_nr": (dag - start).days + 1,
            "dagen": dagen, "deel_pct": round(deel * 100), "status": r["status"], **bijdrage,
        })
    posten.sort(key=lambda x: -x["kcal"])
    return {"datum": dag.isoformat(), "totaal": {k: round(v, 1) for k, v in som.items()}, "posten": posten}
