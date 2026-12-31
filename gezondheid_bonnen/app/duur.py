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
    "Maaltijd": 7,  # 0.5.42: bonregels (kant-en-klaar, diepvries); was 1. Maaltijden die je zelf invoert blijven 1 dag
}

MAALTIJD_HAND_DAGEN = 1  # 0.5.42: handmatig ingevoerde maaltijden/snacks (hand_toegevoegd), los van VASTE_STANDAARDEN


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


# 0.5.36: avondeten verplaatsen (zie avondeten.py). Drie kolommen op regels:
# - start_vast: vaste begindatum (gaat voor op de bondatum en op _start van de doorschuivende voorraad);
# - overslaan: komma-lijst van ISO-datums die deze regel overslaat; het resterende deel schuift door;
# - pauze_op: vanaf deze datum staat de regel op pauze ("nog te plannen"); dagen daarvoor blijven staan.
# Elke dag die de regel bedekt krijgt 1/dagen; het totaal blijft dus gelijk.

def overslaan_set(r: Dict[str, Any]) -> set:
    return {d for d in (_parse_datum(x) for x in str(r.get("overslaan") or "").split(",")) if d}


def plan_start(r: Dict[str, Any]) -> Optional[date]:
    """Eerste mogelijke dag: start_vast, anders _start (doorschuivende voorraad), anders de bondatum."""
    return _parse_datum(str(r.get("start_vast") or "")) or _parse_datum(r.get("_start") or r.get("datum") or "")


def pauze_vanaf(r: Dict[str, Any]) -> Optional[date]:
    return _parse_datum(str(r.get("pauze_op") or ""))


def dag_index(r: Dict[str, Any], dag: date, dagen: int) -> Optional[int]:
    """Welke dag (0 = eerste) van de regel [dag] is, of None als de regel die dag niet bedekt."""
    start = plan_start(r)
    if not start or dagen <= 0 or dag < start:
        return None
    pauze = pauze_vanaf(r)
    if pauze and dag >= pauze:
        return None
    if not r.get("overslaan"):
        i = (dag - start).days
        return i if i < dagen else None
    skip = overslaan_set(r)
    if dag in skip:
        return None
    i = (dag - start).days - sum(1 for x in skip if start <= x < dag)
    return i if i < dagen else None


def bedekte_dagen(r: Dict[str, Any], dagen: int) -> List[date]:
    """Alle dagen waarop de regel meetelt (leeg als hij helemaal op pauze staat)."""
    start = plan_start(r)
    if not start or dagen <= 0:
        return []
    skip, pauze, uit, d = overslaan_set(r), pauze_vanaf(r), [], start
    while len(uit) < dagen:  # stopt altijd: overslaan is eindig
        if pauze and d >= pauze:
            break
        if d not in skip:
            uit.append(d)
        d += timedelta(days=1)
    return uit


def werkelijk_einde(r: Dict[str, Any], dagen: int) -> Optional[date]:
    """Dag na de laatste dag die de regel bedekt; bij een pauze hoogstens de dag na de geblokkeerde dag."""
    if not (r.get("start_vast") or r.get("overslaan") or r.get("pauze_op")):
        return None  # niets verplaatst: het gewone einde
    gedekt = bedekte_dagen(r, dagen)
    pauze = pauze_vanaf(r)
    eind = gedekt[-1] + timedelta(days=1) if gedekt else None
    if pauze:
        eind = max(eind or pauze, pauze + timedelta(days=1))
    return eind


def gegeten_dagen(r: Dict[str, Any], dagen: int, vandaag: date) -> int:
    """Hoeveel dagen van de regel tot en met [vandaag] al meetelden (voor de voorraad)."""
    return sum(1 for d in bedekte_dagen(r, dagen) if d <= vandaag)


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

# 0.5.33: bewaren. Een product kan een houdbaarheid hebben (dagen); die begrenst de duur van een aankoop.
# Ingevroren (regels.ingevroren_op) vervalt die grens en staat de klok stil: elke dag in de vriezer schuift de
# einddatum een dag op, hoogstens VRIEZER_MAX dagen. Een door jou vastgezette duur blijft altijd staan.
VRIEZER_MAX = 90


def dagen_in_vriezer(r: Dict[str, Any], vandaag: Optional[date] = None) -> int:
    """Hoeveel dagen deze aankoop tot nu toe in de vriezer telt (0 als hij niet is ingevroren), hoogstens VRIEZER_MAX."""
    op = _parse_datum(str(r.get("ingevroren_op") or ""))
    if not op:
        return 0
    return max(0, min(VRIEZER_MAX, ((vandaag or date.today()) - op).days))


def in_vriezer(r: Dict[str, Any], vandaag: Optional[date] = None) -> bool:
    """Ligt deze aankoop nog in de (gepauzeerde) vriezer? Na VRIEZER_MAX dagen loopt de klok weer."""
    op = _parse_datum(str(r.get("ingevroren_op") or ""))
    return bool(op) and ((vandaag or date.today()) - op).days < VRIEZER_MAX


def pas_bewaren_toe(r: Dict[str, Any], dagen: int, vandaag: Optional[date] = None) -> int:
    """Houdbaarheid en vriezer op een duur toepassen (niet bij een vastgezette duur of een maaltijd)."""
    if r.get("dagen_vast") or r.get("hand_toegevoegd"):
        return dagen
    if r.get("ingevroren_op"):
        return dagen + dagen_in_vriezer(r, vandaag)
    houdbaar = int(r.get("houdbaar_dagen") or 0)
    if houdbaar > 0:
        return max(1, min(dagen, houdbaar))
    return dagen


# 0.5.44: parallel vanaf de bondatum. Aankopen vanaf deze datum wachten niet meer op elkaar binnen een productgroep:
# - eigen (vastgezette) en standaardduren lopen volledig parallel vanaf de bondatum en duwen niets op;
# - een geleerde duur begint ook op de bondatum, maar loopt er in de groep nog geleerde voorraad, dan rekt hij uit
#   tot het einde dat de wachtrij zou geven (hooguit MAX_DOORSCHUIVEN dagen extra), zodat hamsteren geen piek geeft.
# Aankopen van vóór deze datum houden de oude wachtrij, zodat oudere weken en snapshots niet verschuiven.
PARALLEL_VANAF_STANDAARD = "2026-12-14"


def parallel_vanaf() -> Optional[date]:
    try:
        return _parse_datum(get_instelling("parallel_vanaf", PARALLEL_VANAF_STANDAARD) or PARALLEL_VANAF_STANDAARD)
    except Exception:
        return _parse_datum(PARALLEL_VANAF_STANDAARD)


def is_parallel(r: Dict[str, Any], vanaf: Optional[date] = None) -> bool:
    """0.5.44: loopt deze aankoop parallel (bondatum op of na parallel_vanaf)?"""
    dt = _parse_datum(r.get("datum") or "")
    pv = vanaf if vanaf is not None else parallel_vanaf()
    return bool(dt and pv and dt >= pv)


def _leren_vanaf() -> Optional[date]:
    try:
        return _parse_datum(get_instelling("leren_vanaf", LEREN_VANAF_STANDAARD) or LEREN_VANAF_STANDAARD)
    except Exception:
        return _parse_datum(LEREN_VANAF_STANDAARD)


def _dag_tekst(n: int) -> str:
    return f"{n} dag" if n == 1 else f"{n} dagen"


LEER_GEWICHT = 0.30        # hoe zwaar een nieuw meetpunt telt (recente aankopen wegen zwaarder)
LEER_GEWICHT_UITSCHIETER = 0.15  # meetpunt dat meer dan 2x afwijkt (bijv. alvast gekocht)
MAX_DOORSCHUIVEN = 60      # een voorraad schuift hooguit zoveel dagen door


MAX_PAUZE_FACTOR = 3       # een pauze langer dan 3x de verwachte duur is geen meetpunt (0.5.32)

# 0.5.32: bij welk gewicht hoort de standaardduur van een categorie (een gewone verpakking voor één huishouden)?
# 150 g kaas gaat dan korter mee dan 1 kg kaas. Aannames; bijstellen mag.
STANDAARD_GRAM: Dict[str, float] = {
    "Vlees": 500, "Vis": 300, "Groente/fruit": 1000, "Zuivel": 1000, "Brood": 800,
    "Eieren": 600, "Beleg": 300, "Droog": 500, "Suiker/meel/olie": 1000, "Kruiden": 50,
    "Kruidenmix": 40, "Sauzen": 400, "Snack": 200, "Drinken": 1500, "Maaltijd": 450,
}
SCHAAL_MIN, SCHAAL_MAX = 0.25, 4.0  # nooit meer dan 4x korter of langer dan de standaard


def standaardduur(categorie: str, gram: float) -> int:
    """Standaardduur van een categorie, meegeschaald met het gewicht ten opzichte van een gewone verpakking."""
    basis = VERSE_MAX.get(categorie) or VASTE_STANDAARDEN.get(categorie, 7)
    ref = STANDAARD_GRAM.get(categorie)
    if not ref or not gram or gram <= 0:
        return basis
    factor = max(SCHAAL_MIN, min(SCHAAL_MAX, float(gram) / ref))
    mx = LEREN_MAX_VERS if categorie in VERSE_MAX else LEREN_MAX_HOUDBAAR
    return int(max(1, min(round(basis * factor), mx)))


def _startduur(regels: List[Dict[str, Any]]) -> int:
    """Duur van de eerste aankoop als startwaarde: jouw duur, anders de standaard van de categorie naar gewicht."""
    eigen = [int(r["dagen"]) for r in regels if r.get("dagen")]
    if eigen:
        return max(eigen)
    cat = regels[0].get("categorie") or ""
    return standaardduur(cat, sum(float(r.get("gewicht_g") or 0) for r in regels))


def _spreiding(waarden: List[float]) -> Optional[float]:
    """Spreiding van gemeten duren: standaardafwijking gedeeld door het gemiddelde (None bij minder dan 2)."""
    if len(waarden) < 2:
        return None
    gem = sum(waarden) / len(waarden)
    if gem <= 0:
        return None
    var = sum((w - gem) ** 2 for w in waarden) / len(waarden)
    return round(var ** 0.5 / gem, 3)


# 0.5.43: bewijslast voor korte geleerde duren. Een kort aankoopinterval (dubbele aankoop, een kleine bijkoop naast
# een grote verpakking) liet "geleerd" soms naar 2 dagen schieten. Daarom een onderbouwde ondergrens:
# - Maaltijd: geen grens; een vastgezette (eigen) duur gaat altijd voor;
# - houdbare categorieën: nooit korter dan VLOER_HOUDBAAR (een kort interval is daar vrijwel altijd voorraadvorming),
#   of de standaard van de categorie als die korter is (Snack 3, Kruidenmix 1);
# - verse categorieën: zachte vloer VLOER_VERS; korter (tot VLOER_VERS_BEWEZEN) alleen bij een herhaald patroon:
#   minstens BEWIJS_MIN_METINGEN gemeten duren (van de laatste BEWIJS_VENSTER) met een mediaan van hoogstens
#   BEWIJS_MAX_MEDIAAN dagen, en de aankoop zelf is geen afwijkend kleine bijkoop (minder dan BIJKOOP_FACTOR x
#   de mediane hoeveelheid van de groep).
VLOER_HOUDBAAR = 5
VLOER_VERS = 4
VLOER_VERS_BEWEZEN = 2
BEWIJS_MIN_METINGEN = 3
BEWIJS_VENSTER = 6
BEWIJS_MAX_MEDIAAN = 3
BIJKOOP_FACTOR = 0.5


def _mediaan(waarden: List[float]) -> float:
    w = sorted(waarden)
    n = len(w)
    return float(w[n // 2]) if n % 2 else (w[n // 2 - 1] + w[n // 2]) / 2.0


def ondergrens_geleerd(categorieen: List[str], gemeten: List[float], gram: float, gram_groep: List[float]) -> int:
    """0.5.43: kortste geleerde duur die deze aankoop mag krijgen (1 = geen grens).

    [categorieen] van de productgroep, [gemeten] de gemeten duren van de groep (oudste eerst), [gram] de hoeveelheid
    van deze aankoop(dag) en [gram_groep] die van alle aankoopdagen van de groep."""
    if not categorieen or all(c == "Maaltijd" for c in categorieen):
        return 1
    if not any(c in VERSE_MAX for c in categorieen):
        # nooit hoger dan de eigen standaard van de categorie: chips (Snack, 3 dagen) en een zakje kruidenmix (1 dag)
        # mogen hun standaard houden
        return min(VLOER_HOUDBAAR, max(VASTE_STANDAARDEN.get(c, VLOER_HOUDBAAR) for c in categorieen))
    recent = gemeten[-BEWIJS_VENSTER:]
    bewezen = (len(recent) >= BEWIJS_MIN_METINGEN and _mediaan(recent) <= BEWIJS_MAX_MEDIAAN
               and gram >= BIJKOOP_FACTOR * _mediaan(gram_groep))
    return VLOER_VERS_BEWEZEN if bewezen else VLOER_VERS


def _is_vast(r: Dict[str, Any]) -> bool:
    """0.5.43: heeft deze regel een door jou vastgezette duur (geldt alleen voor deze regel)?"""
    return bool(r.get("dagen_vast")) and int(r.get("dagen") or 0) > 0


def geleerde_duren(rijen: List[Dict[str, Any]], vanaf: Optional[date] = None,
                   parallel: Optional[date] = None) -> Dict[int, Dict[str, Any]]:
    """Verbruik per productgroep leren uit het aankoopritme, als lopend gemiddelde (0.5.25).

    Per productgroep (vanaf de startdatum, alleen boodschappen, niet 'niet voor mij'):
    - startwaarde: gram / duur van de eerste aankoop (jouw duur of de standaard);
    - elke volgende aankoop is een meetpunt (gram van de vorige aankoop / dagen ertussen) dat voor 30 % meetelt,
      of 15 % als het meer dan 2x afwijkt (bijv. alvast gekocht); een door jou vastgezette duur telt als meetpunt
      (sinds 0.5.31 ook met 15 % als hij meer dan 2x afwijkt);
    - elke aankoop gaat mee: gram / huidig verbruik per dag; jouw vastgezette duur gaat altijd voor;
    - voorraad: is de vorige aankoop nog niet op, dan begint de volgende pas als die op is (tot parallel_vanaf);
      vanaf parallel_vanaf begint elke aankoop op de bondatum en rekt een geleerde duur uit tot het wachtrij-einde,
      en duwen vastgezette regels niets meer op (0.5.44);
    - een pauze langer dan 3x de verwachte duur telt niet als meetpunt (0.5.32);
    - de eerste aankoop begint met de standaardduur meegeschaald naar het gewicht (0.5.32).
    - een geleerde duur zakt niet onder ondergrens_geleerd: houdbaar 5 dagen (of de kortere standaard), vers 4 dagen, vers korter
      (tot 2 dagen) alleen bij een herhaald kort patroon; Maaltijd zonder grens (0.5.43).
    Meerdere producten van één groep op dezelfde dag tellen als één voorraad. Pas vanaf 2 aankoopdagen.
    Geeft ook het aantal metingen en de spreiding van de gemeten duren (voor de voorraadvragen).
    Geeft {regel_id: {"dagen", "bron", "uitleg", "start"}}.
    """
    vanaf = vanaf if vanaf is not None else _leren_vanaf()
    pv = parallel if parallel is not None else parallel_vanaf()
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
        # 0.5.43: een vastgezette duur geldt per regel. Alleen een aankoopdag waarop álle regels van de groep een
        # vaste duur hebben, is een meetpunt "van jou"; een dag met ook gewone regels wordt gewoon gemeten.
        vast = {d: max(int(r["dagen"]) for r in per_dag[d]) for d in data if all(_is_vast(r) for r in per_dag[d])}

        # 1. verbruik per dag als lopend gemiddelde
        verbruik = gram[data[0]] / max(1, vast.get(data[0]) or _startduur(per_dag[data[0]]))
        gemeten: List[float] = []  # gemeten duren in dagen, voor de spreiding (voorraadvragen)
        for i in range(1, len(data)):
            vorige = data[i - 1]
            if vorige in vast:
                # jouw duur (of "op" vanuit Home-Hub) is een echt meetpunt voor die ene aankoop
                meting = gram[vorige] / vast[vorige]
                gemeten.append(float(vast[vorige]))
            else:
                pauze = max(1, (data[i] - vorige).days)
                verwacht = gram[vorige] / verbruik if verbruik > 0 else pauze
                if pauze > MAX_PAUZE_FACTOR * max(1.0, verwacht):
                    # 0.5.32: lange pauze (bijv. chips of aardbeien na 40 dagen): het product was al lang op,
                    # alleen weten we niet wanneer. Geen meetpunt, zodat het verbruik niet ten onrechte daalt.
                    continue
                meting = gram[vorige] / pauze
                gemeten.append(float(pauze))
            # 0.5.31: ook een vastgezette duur telt als uitschieter maar half mee, zodat één snelle of trage
            # verpakking niet meteen de verwachte duur van de volgende aankoop bepaalt
            w = LEER_GEWICHT_UITSCHIETER if (meting > 2 * verbruik or meting < verbruik / 2) else LEER_GEWICHT
            verbruik = (1 - w) * verbruik + w * meting

        # 2. duur per aankoop en doorschuivende voorraad
        # 0.5.36: einde van de vorige aankoop zoals hij echt meetelt: na doorschuiven of overslaan later; bij een
        # pauze de dag na de geblokkeerde dag, zodat de volgende aankoop niet in het gat schuift waar je iets anders at.
        categorieen = sorted({str(r.get("categorie") or "") for _, r in items})
        gram_groep = list(gram.values())
        eind_vorige: Optional[date] = None
        eind_echt: Optional[date] = None  # 0.5.36: na jouw verplaatsing (gelijk aan eind_vorige als er niets verplaatst is)
        for d in data:
            vaste = [r for r in per_dag[d] if _is_vast(r)]
            gewone = [r for r in per_dag[d] if not _is_vast(r)]
            dagen_auto, vloer, opgetild = 0, 1, False
            if gewone:
                gram_auto = sum(float(r.get("gewicht_g") or 0) for r in gewone)
                dagen_auto = int(max(1, min(round(gram_auto / verbruik), mx)))
                vloer = min(mx, ondergrens_geleerd(categorieen, gemeten, gram_auto, gram_groep))
                opgetild = dagen_auto < vloer
                dagen_auto = max(dagen_auto, vloer)
            eigen = {r["id"]: int(r["dagen"]) for r in vaste}
            if pv and d >= pv:
                # 0.5.44: parallel vanaf de bondatum; vaste regels lopen los en duwen niets op
                if not gewone:
                    continue
                dagen_g = dagen_auto
                if eind_vorige and eind_vorige > d:
                    # nog geleerde voorraad in de groep: uitrekken tot het wachtrij-einde (hooguit één eigen duur, max 60)
                    q_start = min(eind_vorige, d + timedelta(days=min(MAX_DOORSCHUIVEN, dagen_auto)))
                    if eind_echt and eind_echt > eind_vorige and eind_echt > d:
                        q_start = max(q_start, eind_echt)  # door jou verplaatst: tot daarna
                    dagen_g = (q_start - d).days + dagen_auto
                eind_vorige = d + timedelta(days=dagen_g)
                eind_echt = max([eind_vorige] + [e for e in (werkelijk_einde(r, dagen_g) for r in gewone) if e])
                for r in gewone:
                    uitleg = (f"geleerd uit {len(data)} aankopen van {naam}: je gebruikt ongeveer "
                              f"{round(verbruik)} g per dag")
                    if opgetild:
                        uitleg += f"; minstens {_dag_tekst(vloer)} (te weinig bewijs voor korter)"
                    if dagen_g > dagen_auto:
                        uitleg += (f"; telt meteen mee en loopt samen met de vorige aankoop door tot "
                                   f"{eind_vorige.strftime('%d-%m')}")
                    uitkomst[r["id"]] = {"dagen": dagen_g, "bron": "geleerd", "uitleg": uitleg, "start": None,
                                         "metingen": len(gemeten), "spreiding": _spreiding(gemeten),
                                         "verbruik_g_dag": round(verbruik, 1)}
                continue
            dagen = max(list(eigen.values()) + ([dagen_auto] if gewone else []))  # deze voorraad samen
            start = d
            if eind_vorige and eind_vorige > d:
                # hooguit één eigen duur (en max 60 dagen) doorschuiven, zodat een verkeerde schatting niet blijft oplopen
                start = min(eind_vorige, d + timedelta(days=min(MAX_DOORSCHUIVEN, dagen)))
            if eind_echt and eind_vorige and eind_echt > eind_vorige and eind_echt > d:
                # door jou verplaatst: de volgende begint pas daarna (die grens geldt niet voor jouw eigen keuze)
                start = max(start, eind_echt)
            eind_vorige = start + timedelta(days=dagen)
            eind_echt = max([eind_vorige] + [e for e in (werkelijk_einde({**r, "_start": start.isoformat()},
                                                                         eigen.get(r["id"], dagen_auto))
                                                        for r in per_dag[d]) if e])
            for r in gewone:
                uitleg = (f"geleerd uit {len(data)} aankopen van {naam}: je gebruikt ongeveer "
                          f"{round(verbruik)} g per dag")
                if opgetild:
                    uitleg += f"; minstens {_dag_tekst(vloer)} (te weinig bewijs voor korter)"
                if start > d:
                    uitleg += f"; begint op {start.strftime('%d-%m')}, als de vorige op is"
                uitkomst[r["id"]] = {"dagen": dagen_auto, "bron": "geleerd", "uitleg": uitleg,
                                     "start": start.isoformat() if start > d else None,
                                     "metingen": len(gemeten), "spreiding": _spreiding(gemeten),
                                     "verbruik_g_dag": round(verbruik, 1)}  # 0.5.38: voor analyse.json
            if start > d:
                # vastgezette regels houden hun eigen duur; alleen hun begindatum kan doorschuiven
                for r in vaste:
                    uitkomst[r["id"]] = {"dagen": eigen[r["id"]], "bron": "eigen",
                                         "uitleg": f"door jou vastgezet; begint op {start.strftime('%d-%m')}, als de vorige op is",
                                         "start": start.isoformat(),
                                         "metingen": len(gemeten), "spreiding": _spreiding(gemeten),
                                         "verbruik_g_dag": round(verbruik, 1)}
    return uitkomst


def dagen_uitleg(rijen: List[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """Per regel: hoeveel dagen, waar dat vandaan komt en een korte uitleg voor in de app."""
    vanaf = _leren_vanaf()
    geleerd = geleerde_duren(rijen, vanaf)
    duren = effectieve_dagen_map(rijen, geleerd)
    samen = {r["id"]: len(lijst) for lijst in _stapels_per_product(rijen, geleerd) for r in lijst}  # 0.5.44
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
        if rid in samen:
            uit[rid]["uitleg"] += f"; samen met {samen[rid] - 1} andere regel(s) van dit product op deze bon"
        if not r.get("dagen_vast") and not r.get("hand_toegevoegd"):
            if r.get("ingevroren_op"):
                uit[rid]["uitleg"] += (f"; ingevroren op {r['ingevroren_op']}, de klok staat "
                                       f"{_dag_tekst(dagen_in_vriezer(r))} stil (hoogstens {VRIEZER_MAX})")
            elif r.get("houdbaar_dagen"):
                uit[rid]["uitleg"] += f"; hoogstens {_dag_tekst(int(r['houdbaar_dagen']))} houdbaar"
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
            result[rid] = MAALTIJD_HAND_DAGEN  # los van de categorie: een gegeten maaltijd telt op één dag
        elif r["categorie"] in VERSE_MAX:
            result[rid] = verse.get(rid, VERSE_MAX[r["categorie"]])
        else:
            result[rid] = standaardduur(r["categorie"], float(r.get("gewicht_g") or 0))
    _voeg_samen_per_product(rijen, geleerd, result)
    for r in rijen:
        result[r["id"]] = pas_bewaren_toe(r, result[r["id"]])
    return result


def _stapels_per_product(rijen: List[Dict[str, Any]], geleerd: Dict[int, Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """0.5.44: groepjes van 2+ parallelle, niet-geleerde regels met hetzelfde product_id op dezelfde bondatum."""
    pv = parallel_vanaf()
    stapels: Dict[Tuple[Any, str], List[Dict[str, Any]]] = {}
    for r in rijen:
        g = geleerd.get(r["id"])
        if ((g and g.get("bron") == "geleerd") or r.get("hand_toegevoegd") or r.get("uit") or not r.get("product_id")
                or not is_parallel(r, pv)):
            continue
        stapels.setdefault((r["product_id"], str(r.get("datum") or "")[:10]), []).append(r)
    return [lijst for lijst in stapels.values() if len(lijst) >= 2]


def _voeg_samen_per_product(rijen: List[Dict[str, Any]], geleerd: Dict[int, Dict[str, Any]],
                            result: Dict[int, int]) -> None:
    """0.5.44: eigen en standaardduren lopen parallel vanaf de bondatum. Meerdere regels van hetzelfde product
    (product_id) op dezelfde bondatum zijn één aankoop (bijv. 2+1 gratis): elke regel krijgt de som van hun duren,
    zodat ze samen even lang meegaan in plaats van samen een 3x-piek te geven. Alleen per product_id, nooit over
    verschillende producten van dezelfde productgroep. Geleerde regels voegen al per productgroep en dag samen."""
    for lijst in _stapels_per_product(rijen, geleerd):
        samen = sum(result[r["id"]] for r in lijst)
        if not any(r.get("dagen") for r in lijst):
            # alleen standaardduren: binnen de grens van de categorie
            samen = min(samen, LEREN_MAX_VERS if lijst[0].get("categorie") in VERSE_MAX else LEREN_MAX_HOUDBAAR)
        for r in lijst:
            result[r["id"]] = int(samen)


def effectief_deel(r: Dict[str, Any], standaard_deel: float) -> float:
    """Jouw deel van een regel in procent. Volgorde (0.5.32):
    1. het deel van de regel zelf (ook 0 %);
    2. maaltijden en snacks: 100 %;
    3. "Mijn deel standaard (%)" van het product (variant, anders het basisproduct), ook 0 %;
    4. de algemene standaard (50 %).
    Overal `is not None`: 0 % betekent "eet ik niet" en mag nooit terugvallen op 50 %."""
    if r.get("deel_pct") is not None:
        return float(r["deel_pct"])
    if r.get("hand_toegevoegd"):
        return 100.0
    if r.get("product_deel_pct") is not None:
        return float(r["product_deel_pct"])
    return float(standaard_deel)


# deel van het product in SQL (variant gaat voor op basis); COALESCE laat 0 staan, alleen NULL valt door
# 0.5.33: ook de houdbaarheid van het product (variant gaat voor, 0 of leeg = basisproduct)
PRODUCT_DEEL_SQL = ("COALESCE(p.deel_pct, pb.deel_pct) AS product_deel_pct, "
                    "COALESCE(NULLIF(p.houdbaar_dagen, 0), pb.houdbaar_dagen) AS houdbaar_dagen")


def _laad_regels_met_bon() -> Tuple[List[Dict[str, Any]], Dict[int, int], float]:
    standaard_deel = float(get_instelling("standaard_deel_pct", "50") or 50)
    with get_conn() as conn:
        rijen = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, b.datum, b.aangemaakt, b.winkel, b.status AS status_bon,
                       COALESCE(NULLIF(p.subcategorie, ''), pb.subcategorie, '') AS productgroep,
                       COALESCE(p.nova_groep, pb.nova_groep) AS nova_groep,
                       COALESCE(NULLIF(p.nutriscore, ''), pb.nutriscore, '') AS nutriscore,
                       """ + PRODUCT_DEEL_SQL + """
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
        g = geleerd.get(r["id"]) or {}
        r["_start"] = r.get("start_vast") or g.get("start")  # 0.5.36: jouw vaste begindatum gaat voor
        r["_metingen"] = int(g.get("metingen") or 0)  # 0 = nog geen geleerd ritme
        r["_spreiding"] = g.get("spreiding")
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
        dagen = duren.get(r["id"], 7)
        if dag_index(r, dag, dagen) is not None:
            deel = effectief_deel(r, standaard_deel) / 100.0
            factor = (r["gewicht_g"] / 100.0) * deel / dagen
            for k in som:
                som[k] += (r.get(k) or 0.0) * factor
    return {k: round(v, 1) for k, v in som.items()}


VOORRAAD_MACROS = ("kcal", "eiwit", "kh", "vet", "vezel")


def voorraad(
    vandaag: date,
    rijen: List[Dict[str, Any]],
    duren: Dict[int, int],
    standaard_deel: float,
) -> Dict[str, Any]:
    """Wat er van jouw deel van de aankopen na vandaag nog over is.

    Zelfde uitsmeerlogica als _inname_voor_dag: een aankoop wordt gelijk
    verdeeld over zijn duur vanaf _start (of de bondatum). Vandaag telt als
    gegeten. Doorgeschoven voorraad (start na vandaag) telt volledig mee.
    Met de hand toegevoegde regels zijn al gegeten en tellen niet mee.
    Jouw deel 0 % telt nooit mee (0.5.33), zodat voorraad-kcal en dagen_genoeg alleen over jouw deel gaan.
    Per product (0.5.43) ook startdatum (eerste dag die meetelt, na doorschuiven of jouw verplaatsing),
    dagen_in_voorraad (dagen sinds de bondatum) en duur_dagen (de effectieve duur).
    0.5.44: groep_dagen_over = dagen tot de verste einddatum van alle open aankopen van dezelfde productgroep
    (zonder groep: hetzelfde product), zodat een bijna lege oude pot niet "bijna op" is als er al een nieuwe loopt.
    """
    som = {k: 0.0 for k in VOORRAAD_MACROS}
    producten: List[Dict[str, Any]] = []
    sleutels: List[str] = []
    groep_rest: Dict[str, int] = {}
    for r in rijen:
        if r["uit"] or r.get("hand_toegevoegd"):
            continue
        gekocht = _parse_datum(r["datum"])
        if not gekocht or gekocht > vandaag:
            continue
        dagen = duren.get(r["id"], 7)
        if dagen <= 0:
            continue
        # 0.5.36: overgeslagen dagen en pauze tellen niet als gegeten; gepauzeerd ligt dus nog volledig in huis
        gegeten = gegeten_dagen(r, dagen, vandaag)
        over = dagen - gegeten
        if over <= 0:
            continue
        deel = effectief_deel(r, standaard_deel) / 100.0
        if deel <= 0:
            continue  # 0.5.33: jouw deel 0 % hoort niet bij jouw voorraad (ook niet bij "bijna op")
        factor = (r["gewicht_g"] / 100.0) * deel * over / dagen
        for k in som:
            som[k] += (r.get(k) or 0.0) * factor
        gedekt = bedekte_dagen(r, dagen)
        tot_einde = max(over, (gedekt[-1] - vandaag).days if gedekt else 0)
        sleutel = groep_sleutel(r)
        sleutels.append(sleutel)
        groep_rest[sleutel] = max(groep_rest.get(sleutel, 0), tot_einde)
        producten.append({
            "naam": r.get("naam") or "",
            "dagen_over": over,
            "kcal": round((r.get("kcal") or 0.0) * factor),
            "ingevroren": in_vriezer(r, vandaag),
            # 0.5.43: context voor de kaart (compact: ISO-datum en gehele getallen)
            "startdatum": (plan_start(r) or gekocht).isoformat(),
            "dagen_in_voorraad": max(0, (vandaag - gekocht).days),
            "duur_dagen": int(dagen),
        })
    for p, sleutel in zip(producten, sleutels):
        p["groep_dagen_over"] = groep_rest[sleutel]  # 0.5.44
    producten.sort(key=lambda p: p["kcal"], reverse=True)
    return {
        "resterend": {k: round(v, 1) for k, v in som.items()},
        "producten": producten,
    }


def groep_sleutel(r: Dict[str, Any]) -> str:
    """0.5.44: waar een regel bij hoort voor "bijna op" en de stapel-hint: productgroep, anders product, anders zichzelf."""
    pg = str(r.get("productgroep") or "").strip().lower()
    if pg:
        return "g:" + pg
    return f"p:{r['product_id']}" if r.get("product_id") else f"r:{r['id']}"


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
        dagen = duren.get(r["id"], 7)
        i = dag_index(r, dag, dagen)
        if i is None:
            continue
        deel = effectief_deel(r, standaard_deel) / 100.0
        factor = (r["gewicht_g"] / 100.0) * deel / dagen
        bijdrage = {k: round((r.get(k) or 0.0) * factor, 1) for k in MACROS}
        for k in som:
            som[k] += (r.get(k) or 0.0) * factor
        posten.append({
            "regel_id": r["id"], "bon_id": r["bon_id"], "naam": r["naam"], "winkel": r["winkel"],
            "bon_datum": r["datum"], "maaltijd": bool(r.get("hand_toegevoegd")), "dag_nr": i + 1,
            "dagen": dagen, "deel_pct": round(deel * 100), "status": r["status"], **bijdrage,
        })
    posten.sort(key=lambda x: -x["kcal"])
    return {"datum": dag.isoformat(), "totaal": {k: round(v, 1) for k, v in som.items()}, "posten": posten}
