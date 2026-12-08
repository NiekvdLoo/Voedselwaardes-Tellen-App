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


LEREN_VANAF_STANDAARD = "2026-12-06"  # vanaf deze datum staan (volgens Niek) alle boodschappenbonnen in de app
LEREN_MAX_VERS = 14
LEREN_MAX_HOUDBAAR = 180


def _leren_vanaf() -> Optional[date]:
    try:
        return _parse_datum(get_instelling("leren_vanaf", LEREN_VANAF_STANDAARD) or LEREN_VANAF_STANDAARD)
    except Exception:
        return _parse_datum(LEREN_VANAF_STANDAARD)


def _dag_tekst(n: int) -> str:
    return f"{n} dag" if n == 1 else f"{n} dagen"


def geleerde_duren(rijen: List[Dict[str, Any]], vanaf: Optional[date] = None) -> Dict[int, Dict[str, Any]]:
    """Verbruik per productgroep leren uit het aankoopritme.

    Per productgroep (vanaf de startdatum, alleen boodschappen, niet 'niet voor mij'):
    - een aankoop met een latere aankoop erna gaat precies mee tot die volgende aankoop ('gemeten');
    - de laatste aankoop krijgt gram / gemiddeld verbruik per dag ('geleerd').
    Meerdere producten van één groep op dezelfde dag (3 smaken eiwitpoeder, 3 pakjes kokosmelk)
    tellen als één voorraad. Pas vanaf 2 aankoopdagen; anders geeft deze functie niets voor die groep.
    Geeft {regel_id: {"dagen", "bron", "uitleg"}}.
    """
    vanaf = vanaf if vanaf is not None else _leren_vanaf()
    groepen: Dict[str, List[Tuple[date, Dict[str, Any]]]] = {}
    for r in rijen:
        pg = str(r.get("productgroep") or "").strip()
        if not pg or r.get("hand_toegevoegd") or r.get("uit") or r.get("status_bon", "klaar") != "klaar":
            continue
        dt = _parse_datum(r.get("datum") or "")
        if not dt or (vanaf and dt < vanaf) or not (r.get("gewicht_g") or 0) > 0:
            continue
        groepen.setdefault(pg.lower(), []).append((dt, r))

    uitkomst: Dict[int, Dict[str, Any]] = {}
    for items in groepen.values():
        per_dag: Dict[date, List[Dict[str, Any]]] = {}
        for dt, r in items:
            per_dag.setdefault(dt, []).append(r)
        data = sorted(per_dag)
        if len(data) < 2:
            continue
        naam = str(items[0][1].get("productgroep")).strip()
        mx = LEREN_MAX_VERS if any(r.get("categorie") in VERSE_MAX for _, r in items) else LEREN_MAX_HOUDBAAR
        gram = {d: sum(float(r.get("gewicht_g") or 0) for r in per_dag[d]) for d in data}
        vast = {d: max(int(r.get("dagen") or 0) for r in per_dag[d] if r.get("dagen_vast"))
                for d in data if any(r.get("dagen_vast") and r.get("dagen") for r in per_dag[d])}
        # een aankoop die je zelf vastzette (bijv. alvast gekocht) telt met jouw duur, niet tot de volgende aankoop
        intervallen = [vast.get(data[i]) or max(1, min((data[i + 1] - data[i]).days, mx)) for i in range(len(data) - 1)]
        per_dag_gram = sum(gram[d] for d in data[:-1]) / sum(intervallen)
        for i, d in enumerate(data[:-1]):
            for r in per_dag[d]:
                if r.get("dagen_vast"):
                    continue
                uitkomst[r["id"]] = {"dagen": intervallen[i], "bron": "gemeten" if d not in vast else "eigen",
                                     "uitleg": f"gemeten: na {_dag_tekst(intervallen[i])} kocht je weer {naam}"
                                     if d not in vast else "jouw duur voor deze aankoop"}
        laatste = data[-1]
        dagen = int(max(1, min(round(gram[laatste] / per_dag_gram), mx))) if per_dag_gram > 0 else 7
        # voorraad: was de vorige aankoop (door jou vastgezet) nog niet op, dan begint deze pas daarna
        vorige_eind = data[-2] + timedelta(days=intervallen[-1])
        start = max(laatste, vorige_eind) if data[-2] in vast else laatste
        for r in per_dag[laatste]:
            if r.get("dagen_vast"):
                continue
            uitleg = (f"geleerd uit {len(data)} aankopen van {naam}: je gebruikt ongeveer {round(per_dag_gram)} g per dag")
            if start > laatste:
                uitleg += f"; begint op {start.strftime('%d-%m')}, als de vorige op is"
            uitkomst[r["id"]] = {"dagen": dagen, "bron": "geleerd", "uitleg": uitleg,
                                 "start": start.isoformat() if start > laatste else None}
    return uitkomst


def dagen_uitleg(rijen: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """Per regel: hoeveel dagen, waar dat vandaan komt en een korte uitleg voor in de app."""
    vanaf = _leren_vanaf()
    geleerd = geleerde_duren(rijen, vanaf)
    duren = effectieve_dagen_map(rijen, geleerd)
    uit: Dict[int, Dict[str, Any]] = {}
    for r in rijen:
        rid = r["id"]
        g = geleerd.get(rid)
        dt = _parse_datum(r.get("datum") or "")
        meetbaar = bool(r.get("productgroep")) and bool(dt) and (not vanaf or dt >= vanaf)
        if g:
            tekst = g["uitleg"]
            if r.get("dagen") and int(r["dagen"]) != g["dagen"]:
                tekst += f" (jouw schatting was {_dag_tekst(int(r['dagen']))})"
            uit[rid] = {"bron": g["bron"], "uitleg": tekst}
        elif r.get("hand_toegevoegd"):
            uit[rid] = {"bron": "maaltijd", "uitleg": ""}
        elif r.get("dagen") and r.get("dagen_vast"):
            uit[rid] = {"bron": "eigen", "uitleg": "door jou vastgezet; gaat voor op de gemeten duur"}
        elif r.get("dagen"):
            uit[rid] = {"bron": "eigen", "uitleg": "jouw schatting; wordt gemeten zodra je deze productgroep opnieuw koopt"
                        if meetbaar else "jouw schatting"}
        else:
            uit[rid] = {"bron": "standaard", "uitleg": f"standaard voor {r.get('categorie') or 'deze categorie'}; "
                        "wordt gemeten zodra je deze productgroep opnieuw koopt" if meetbaar
                        else f"standaard voor {r.get('categorie') or 'deze categorie'}"}
        uit[rid]["dagen"] = duren.get(rid, 7)
    return uit


def effectieve_dagen_map(rijen: List[Dict[str, Any]], geleerd: Optional[Dict[int, Dict[str, Any]]] = None) -> Dict[int, int]:
    verse = _bereken_verse_duren(rijen)
    if geleerd is None:
        geleerd = geleerde_duren(rijen)
    result: Dict[int, int] = {}
    for r in rijen:
        rid = r["id"]
        if rid in geleerd:
            result[rid] = int(geleerd[rid]["dagen"])
        elif r["dagen"] is not None and r["dagen"] > 0:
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
                SELECT r.*, b.datum, b.aangemaakt, b.winkel, b.status AS status_bon,
                       COALESCE(NULLIF(p.subcategorie, ''), pb.subcategorie, '') AS productgroep
                FROM regels r
                JOIN bonnen b ON b.id = r.bon_id
                LEFT JOIN producten p ON p.id = r.product_id
                LEFT JOIN producten pb ON pb.id = p.basis_id
                WHERE b.status = 'klaar'
                """
            ).fetchall()
        ]
    geleerd = geleerde_duren(rijen)
    duren = effectieve_dagen_map(rijen, geleerd)
    for r in rijen:
        r["_start"] = (geleerd.get(r["id"]) or {}).get("start")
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
        start = _parse_datum(r.get("_start") or r["datum"])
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
        start = _parse_datum(r.get("_start") or r["datum"])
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
