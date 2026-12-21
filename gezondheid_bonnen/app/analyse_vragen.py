"""0.5.40: gerichte vragen van de wekelijkse analyse (Antigravity) aan Niek, via Home-Hub.

Stroom: Antigravity stelt via de brievenbus hoogstens 4 open vragen ({"analyse_vragen": [..]}); Home-Hub toont ze uit
GET /deel/dag_analyse (veld analyse_vragen) en stuurt het antwoord naar POST /deel/analyse_antwoord?id=..&waarde=..
Het eerste antwoord telt. te_controleren.json toont de open vragen en de antwoorden die nog niet als verwerkt zijn
gemarkeerd (hoogstens 28 dagen na het antwoord), zodat een afgebroken ronde niets kwijtraakt. De app interpreteert
zelf niets: Antigravity verwerkt een antwoord in de volgende ronde en meldt dat met
{"analyse_antwoorden_verwerkt": {"ids": [..]}}.
"""
import json
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .db import get_conn

MAX_OPEN = 4            # hoogstens zoveel open (onbeantwoorde, niet verlopen) vragen tegelijk
MIN_OPTIES, MAX_OPTIES = 2, 4
MAX_GELDIG_DAGEN = 60   # geldig_tot hoogstens zo ver vooruit
ANTWOORD_DAGEN = 28     # een onverwerkt antwoord blijft zo lang in te_controleren.json
MAX_TEKST = 300
MAX_LABEL = 40
MAX_ONDERWERP = 500     # tekens JSON
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")   # geen | (Home-Hub zet "id|waarde" in één actie)
WAARDE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")


def _tekst(v: Any, n: int = MAX_TEKST) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


def _json(v: str, standaard: Any) -> Any:
    try:
        uit = json.loads(v or "")
    except ValueError:
        return standaard
    return uit if isinstance(uit, type(standaard)) else standaard


def _valideer(it: Any, vandaag: date) -> Tuple[Optional[Dict[str, Any]], str]:
    """Eén vraag uit de brievenbus controleren. Geeft (schone vraag, "") of (None, reden)."""
    if not isinstance(it, dict):
        return None, "geen object"
    vid = str(it.get("id") or "").strip()
    if not ID_RE.match(vid):
        return None, "id ontbreekt of is ongeldig (letters, cijfers, _ . : -, max. 80 tekens)"
    vraag = _tekst(it.get("vraag"))
    if not vraag:
        return None, "vraag ontbreekt"
    onderwerp = it.get("onderwerp", {})
    if onderwerp is None:
        onderwerp = {}
    if not isinstance(onderwerp, dict) or len(json.dumps(onderwerp, ensure_ascii=False)) > MAX_ONDERWERP:
        return None, f"onderwerp moet een object zijn (max. {MAX_ONDERWERP} tekens)"
    opties_in = it.get("opties")
    if not isinstance(opties_in, list):
        return None, "opties ontbreekt of is geen lijst"
    opties: List[Dict[str, str]] = []
    for o in opties_in:
        if not isinstance(o, dict):
            return None, "elke optie moet {\"waarde\", \"label\"} zijn"
        waarde = str(o.get("waarde") or "").strip()
        if not WAARDE_RE.match(waarde):
            return None, f"optie-waarde '{waarde}' is ongeldig (letters, cijfers, _ . -, max. 40 tekens)"
        if any(x["waarde"] == waarde for x in opties):
            return None, f"optie-waarde '{waarde}' komt dubbel voor"
        opties.append({"waarde": waarde, "label": _tekst(o.get("label"), MAX_LABEL) or waarde})
    if not MIN_OPTIES <= len(opties) <= MAX_OPTIES:
        return None, f"{MIN_OPTIES} tot {MAX_OPTIES} unieke opties nodig"
    try:
        geldig = date.fromisoformat(str(it.get("geldig_tot") or ""))
    except ValueError:
        return None, "geldig_tot ontbreekt of is geen JJJJ-MM-DD"
    if geldig < vandaag:
        return None, "geldig_tot ligt in het verleden"
    if geldig > vandaag + timedelta(days=MAX_GELDIG_DAGEN):
        return None, f"geldig_tot ligt meer dan {MAX_GELDIG_DAGEN} dagen vooruit"
    return {"id": vid, "vraag": vraag, "reden": _tekst(it.get("reden")), "onderwerp": onderwerp,
            "opties": opties, "geldig_tot": geldig.isoformat()}, ""


def aantal_open(vandaag: date) -> int:
    with get_conn() as conn:
        r = conn.execute("SELECT COUNT(*) AS n FROM analyse_vragen WHERE antwoord = '' AND geldig_tot >= ?",
                         (vandaag.isoformat(),)).fetchone()
    return int(r["n"] or 0)


def stel(items: Any, vandaag: Optional[date] = None, bron: str = "antigravity") -> Dict[str, Any]:
    """Brievenbus-actie analyse_vragen. Een bestaand id wordt niet opnieuw gesteld of overschreven.
    Ongeldige vragen en vragen boven de limiet van MAX_OPEN open vragen staan onder genegeerd; de rest gaat door."""
    vandaag = vandaag or date.today()
    uit: Dict[str, Any] = {"gesteld": [], "genegeerd": []}
    if not isinstance(items, list):
        uit["genegeerd"].append({"id": "", "reden": "analyse_vragen moet een lijst zijn"})
        return uit
    ruimte = MAX_OPEN - aantal_open(vandaag)
    for it in items:
        v, reden = _valideer(it, vandaag)
        vid = str(it.get("id") or "") if isinstance(it, dict) else ""
        if not v:
            uit["genegeerd"].append({"id": vid, "reden": reden})
            continue
        with get_conn() as conn:
            if conn.execute("SELECT 1 FROM analyse_vragen WHERE id = ?", (v["id"],)).fetchone():
                uit["genegeerd"].append({"id": v["id"], "reden": "id bestaat al; niet opnieuw gesteld"})
                continue
            if ruimte <= 0:
                uit["genegeerd"].append({"id": v["id"], "reden": f"al {MAX_OPEN} open vragen; niet gesteld"})
                continue
            conn.execute(
                "INSERT INTO analyse_vragen (id, vraag, reden, onderwerp_json, opties_json, gesteld, geldig_tot, bron) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (v["id"], v["vraag"], v["reden"], json.dumps(v["onderwerp"], ensure_ascii=False),
                 json.dumps(v["opties"], ensure_ascii=False), vandaag.isoformat(), v["geldig_tot"], bron),
            )
        ruimte -= 1
        uit["gesteld"].append(v["id"])
    if not uit["genegeerd"]:
        uit.pop("genegeerd")
    return uit


def _vorm(r: Any) -> Dict[str, Any]:
    return {"id": r["id"], "vraag": r["vraag"], "reden": r["reden"], "onderwerp": _json(r["onderwerp_json"], {}),
            "opties": _json(r["opties_json"], []), "gesteld": r["gesteld"], "geldig_tot": r["geldig_tot"]}


def open_vragen(vandaag: Optional[date] = None) -> List[Dict[str, Any]]:
    """Onbeantwoorde vragen die nog niet verlopen zijn (geldig_tot >= vandaag), oudste eerst."""
    vandaag = vandaag or date.today()
    with get_conn() as conn:
        rijen = conn.execute("SELECT * FROM analyse_vragen WHERE antwoord = '' AND geldig_tot >= ? "
                             "ORDER BY gesteld, id", (vandaag.isoformat(),)).fetchall()
    return [_vorm(r) for r in rijen]


def beantwoord(vid: str, waarde: str, vandaag: Optional[date] = None) -> Tuple[int, Dict[str, Any]]:
    """Antwoord van Home-Hub. Geeft (HTTP-status, body). Het eerste antwoord telt: een tweede verzoek voor dezelfde
    vraag verandert niets en geeft 200 met al_beantwoord=true en het eerste antwoord."""
    vandaag = vandaag or date.today()
    vid, waarde = str(vid or "").strip(), str(waarde or "").strip()
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM analyse_vragen WHERE id = ?", (vid,)).fetchone()
    if not r:
        return 404, {"ok": False, "fout": "onbekende vraag"}
    if r["antwoord"]:
        return 200, {"ok": True, "id": vid, "antwoord": r["antwoord"], "al_beantwoord": True}
    if r["geldig_tot"] < vandaag.isoformat():
        return 410, {"ok": False, "fout": "vraag is verlopen"}
    opties = _json(r["opties_json"], [])
    if waarde not in {o.get("waarde") for o in opties if isinstance(o, dict)}:
        return 400, {"ok": False, "fout": "waarde hoort niet bij de opties van deze vraag",
                     "opties": [o.get("waarde") for o in opties if isinstance(o, dict)]}
    with get_conn() as conn:
        n = conn.execute("UPDATE analyse_vragen SET antwoord = ?, antwoord_op = ? WHERE id = ? AND antwoord = ''",
                         (waarde, datetime.now().isoformat(timespec="seconds"), vid)).rowcount
        eerste = conn.execute("SELECT antwoord FROM analyse_vragen WHERE id = ?", (vid,)).fetchone()["antwoord"]
    return 200, {"ok": True, "id": vid, "antwoord": eerste, "al_beantwoord": n == 0}


def antwoorden(vandaag: Optional[date] = None) -> List[Dict[str, Any]]:
    """Beantwoorde vragen die Antigravity nog niet als verwerkt heeft gemarkeerd, hoogstens ANTWOORD_DAGEN oud."""
    vandaag = vandaag or date.today()
    grens = (vandaag - timedelta(days=ANTWOORD_DAGEN)).isoformat()
    with get_conn() as conn:
        rijen = conn.execute("SELECT * FROM analyse_vragen WHERE antwoord != '' AND verwerkt_op = '' AND antwoord_op >= ? "
                             "ORDER BY antwoord_op, id", (grens,)).fetchall()
    uit = []
    for r in rijen:
        v = _vorm(r)
        label = next((o.get("label") for o in v["opties"] if isinstance(o, dict) and o.get("waarde") == r["antwoord"]), "")
        uit.append({**v, "antwoord": r["antwoord"], "antwoord_label": label or r["antwoord"],
                    "antwoord_op": r["antwoord_op"], "bron": r["bron"]})
    return uit


def markeer_verwerkt(opdracht: Any, vandaag: Optional[date] = None) -> Dict[str, Any]:
    """Brievenbus-actie analyse_antwoorden_verwerkt: {"ids": [..]}. Alleen beantwoorde vragen; onbekende of nog
    onbeantwoorde ids staan onder genegeerd."""
    vandaag = vandaag or date.today()
    ids = opdracht.get("ids") if isinstance(opdracht, dict) else None
    uit: Dict[str, Any] = {"verwerkt": [], "genegeerd": []}
    if not isinstance(ids, list):
        uit["genegeerd"].append({"id": "", "reden": "ids moet een lijst zijn"})
        return uit
    for vid in ids:
        vid = str(vid or "").strip()
        with get_conn() as conn:
            r = conn.execute("SELECT antwoord FROM analyse_vragen WHERE id = ?", (vid,)).fetchone()
            if not r:
                uit["genegeerd"].append({"id": vid, "reden": "onbekende vraag"})
                continue
            if not r["antwoord"]:
                uit["genegeerd"].append({"id": vid, "reden": "nog niet beantwoord"})
                continue
            conn.execute("UPDATE analyse_vragen SET verwerkt_op = ? WHERE id = ? AND verwerkt_op = ''",
                         (vandaag.isoformat(), vid))
        uit["verwerkt"].append(vid)
    if not uit["genegeerd"]:
        uit.pop("genegeerd")
    return uit
