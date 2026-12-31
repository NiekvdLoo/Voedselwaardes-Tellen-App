"""0.5.38: read-only overzicht voor de wekelijkse analyse door Antigravity: `analyse.json` in de brievenbus.

Alles komt uit dezelfde berekening als de app zelf (duur._laad_regels_met_bon, geleerde_duren, dagen_uitleg, voorraad,
avondeten.gepauzeerd). De app schrijft het bestand bij het opstarten en daarna één keer per dag (brievenbus.ronde), of
meteen na {"analyse": {}} in een antwoordbestand. Geen prijzen per regel, geen tokens; alleen wat nodig is om een
stijgende of dalende kcal-lijn te splitsen in rekenoorzaken en echt eet- en koopgedrag.

Secties (0.5.39: NOVA- en Nutri-Score-aandeel van de kcal in per_week en kwaliteit):
- meta, per_dag (8 ISO-weken t/m vandaag), per_week, productgroepen, regels (top per week), nog_te_plannen,
  kwaliteit, voorraad.
"""
import json
import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import avondeten
from .db import get_conn
from .duur import (
    MACROS, _laad_regels_met_bon, _leren_vanaf, _parse_datum, bedekte_dagen, dagen_uitleg, effectief_deel, geleerde_duren,
    gegeten_dagen, parallel_vanaf, plan_start, voorraad,
)

WEKEN = 8                 # zoveel ISO-weken terug, de huidige week meegeteld
TOP_REGELS = 50           # kcal-dragers per week
KCAL_GROOT = 3000         # een regel boven deze kcal (jouw deel) is een uitschieter
MAALTIJD_DAGEN = 14       # oudere open maaltijden staan niet meer in te_controleren.json
NOVA_SLEUTELS = ("1", "2", "3", "4", "onbekend")  # 0.5.39
NUTRISCORES = ("a", "b", "c", "d", "e")
MAX_LIJST = 40            # bovengrens voor lijsten in kwaliteit, zodat het bestand compact blijft
BESTAND = "analyse.json"
_WEGLAATBAAR = ("_start", "start_vast", "overslaan", "pauze_op", "ingevroren_op", "reden")

# bekende redenen: een vast begin, zodat bedragen en productnamen de telling niet versnipperen
_REDENEN = (
    "voorlopig", "gewicht geschat", "portie geschat", "maaltijd geschat", "som klopt niet", "mogelijk 2 bonnen",
    "datum geschat", "prijs wijkt af", "kcal/gewicht ongewoon", "lijkt op", "Open Food Facts: lijkt op",
    "gelijkwaardig product", "gelijkwaardig: productgroep", "Antigravity twijfelt", "AI-schatting", "geen NEVO-match",
    "NEVO-match onzeker", "etiket controleren",
)


def reden_soort(reden: str) -> str:
    r = (reden or "").strip()
    if not r:
        return "(geen reden)"
    for k in sorted(_REDENEN, key=len, reverse=True):
        if r.lower().startswith(k.lower()):
            return k
    return re.split(r"[(:€]", r, maxsplit=1)[0].strip()[:40] or r[:40]


def _r(v: float, n: int = 1) -> float:
    return round(float(v or 0), n)


def _macros(m: Dict[str, float]) -> Dict[str, float]:
    return {k: _r(m.get(k), 2 if k == "zout" else 1) for k in MACROS}


def _week(d: date) -> str:
    j, w, _ = d.isocalendar()
    return f"{j}-W{w:02d}"


def _extra(s: str) -> Dict[str, Any]:
    try:
        return json.loads(s or "{}") or {}
    except Exception:
        return {}


def maak(vandaag: Optional[date] = None) -> Dict[str, Any]:
    vandaag = vandaag or date.today()
    van = vandaag - timedelta(days=vandaag.weekday()) - timedelta(weeks=WEKEN - 1)
    dagen_lijst = [van + timedelta(days=i) for i in range((vandaag - van).days + 1)]
    weken = sorted({_week(d) for d in dagen_lijst})

    rijen, duren, standaard_deel = _laad_regels_met_bon()
    uitleg = dagen_uitleg(rijen)

    per_dag = {d: {**{k: 0.0 for k in MACROS}, "kcal_gok": 0.0, "kcal_maaltijd": 0.0, "kcal_bon": 0.0} for d in dagen_lijst}
    status_kcal: Dict[str, float] = {}
    wk_cat: Dict[str, Dict[str, Dict[str, float]]] = {w: {} for w in weken}
    wk_groep: Dict[str, Dict[str, Dict[str, float]]] = {w: {} for w in weken}
    wk_regel: Dict[str, Dict[int, float]] = {w: {} for w in weken}
    wk_nova: Dict[str, Dict[str, float]] = {w: {} for w in weken}  # 0.5.39
    wk_ns: Dict[str, Dict[str, float]] = {w: {} for w in weken}
    per_id = {r["id"]: r for r in rijen}

    for r in rijen:
        if r["uit"]:
            continue
        dagen = duren.get(r["id"], 7)
        gedekt = [d for d in bedekte_dagen(r, dagen) if van <= d <= vandaag]
        if not gedekt:
            continue
        deel = effectief_deel(r, standaard_deel) / 100.0
        factor = (float(r["gewicht_g"] or 0) / 100.0) * deel / dagen
        bijdrage = {k: float(r.get(k) or 0.0) * factor for k in MACROS}
        soort = "kcal_maaltijd" if r.get("hand_toegevoegd") else "kcal_bon"
        cat = r.get("categorie") or "(geen)"
        groep = str(r.get("productgroep") or "").strip() or "(geen productgroep)"
        nova = str(r.get("nova_groep") or "") if r.get("nova_groep") in (1, 2, 3, 4) else "onbekend"
        ns = str(r.get("nutriscore") or "") if r.get("nutriscore") in NUTRISCORES else "onbekend"
        for d in gedekt:
            pd = per_dag[d]
            for k in MACROS:
                pd[k] += bijdrage[k]
            pd[soort] += bijdrage["kcal"]
            if r["status"] == "gok":
                pd["kcal_gok"] += bijdrage["kcal"]
            status_kcal[r["status"]] = status_kcal.get(r["status"], 0.0) + bijdrage["kcal"]
            w = _week(d)
            for doel, sleutel in ((wk_cat[w], cat), (wk_groep[w], groep)):
                m = doel.setdefault(sleutel, {k: 0.0 for k in MACROS})
                for k in MACROS:
                    m[k] += bijdrage[k]
            wk_regel[w][r["id"]] = wk_regel[w].get(r["id"], 0.0) + bijdrage["kcal"]
            wk_nova[w][nova] = wk_nova[w].get(nova, 0.0) + bijdrage["kcal"]
            wk_ns[w][ns] = wk_ns[w].get(ns, 0.0) + bijdrage["kcal"]

    # boodschappen per week: bonnen, gekochte grammen per categorie
    grens = van.isoformat()
    with get_conn() as conn:
        bonnen = [dict(b) for b in conn.execute(
            "SELECT id, winkel, datum, soort, status, totaal, upload_pad, extra_json FROM bonnen WHERE datum >= ? "
            "ORDER BY datum, id", (grens,))]
    boodschappen = [b for b in bonnen if b["soort"] != "maaltijd" and b["status"] == "klaar"]
    bon_ids = {b["id"] for b in boodschappen}
    wk_bonnen = {w: 0 for w in weken}
    wk_maaltijden = {w: 0 for w in weken}
    wk_gram: Dict[str, Dict[str, float]] = {w: {} for w in weken}
    for b in bonnen:
        d = _parse_datum(b["datum"])
        if not d or _week(d) not in wk_bonnen or b["status"] != "klaar":
            continue
        if b["soort"] == "maaltijd":
            wk_maaltijden[_week(d)] += 1
        else:
            wk_bonnen[_week(d)] += 1
    for r in rijen:
        if r["bon_id"] in bon_ids and not r["uit"]:
            d = _parse_datum(r.get("datum") or "")
            if d and _week(d) in wk_gram:
                g = wk_gram[_week(d)]
                c = r.get("categorie") or "(geen)"
                g[c] = g.get(c, 0.0) + float(r["gewicht_g"] or 0)

    per_week = []
    for w in weken:
        dagen_w = [d for d in dagen_lijst if _week(d) == w]
        tot = {k: sum(per_dag[d][k] for d in dagen_w) for k in MACROS}
        per_week.append({
            "week": w, "van": dagen_w[0].isoformat(), "tot": dagen_w[-1].isoformat(), "dagen": len(dagen_w),
            "totaal": _macros(tot),
            "gem_per_dag": _macros({k: v / len(dagen_w) for k, v in tot.items()}),
            "kcal_gok": _r(sum(per_dag[d]["kcal_gok"] for d in dagen_w), 0),
            "kcal_maaltijd": _r(sum(per_dag[d]["kcal_maaltijd"] for d in dagen_w), 0),
            "boodschappenbonnen": wk_bonnen[w], "maaltijden": wk_maaltijden[w],
            "gekocht_g_per_categorie": {c: _r(g, 0) for c, g in sorted(wk_gram[w].items())},
            "per_categorie": {c: _macros(m) for c, m in sorted(wk_cat[w].items(), key=lambda x: -x[1]["kcal"])
                              if m["kcal"] >= 1},
            "per_productgroep": {g: _macros(m) for g, m in sorted(wk_groep[w].items(), key=lambda x: -x[1]["kcal"])
                                 if m["kcal"] >= 1},
            "nova_aandeel_kcal": _aandeel(wk_nova[w], NOVA_SLEUTELS),
            "nutriscore_aandeel_kcal": _aandeel(wk_ns[w], NUTRISCORES + ("onbekend",)),
        })

    # top-kcal-dragers per week
    regels = []
    for w in weken:
        top = sorted(wk_regel[w].items(), key=lambda x: -x[1])[:TOP_REGELS]
        for rid, kcal in top:
            r = per_id[rid]
            item = {
                "week": w, "regel_id": rid, "bon_id": r["bon_id"], "datum": r.get("datum") or "",
                "winkel": r.get("winkel") or "", "naam": r["naam"], "categorie": r.get("categorie") or "",
                "productgroep": r.get("productgroep") or "", "maaltijd": bool(r.get("hand_toegevoegd")),
                "dagen": duren.get(rid, 7), "dagen_bron": (uitleg.get(rid) or {}).get("bron", ""),
                "_start": r.get("_start") or None, "start_vast": r.get("start_vast") or "",
                "overslaan": r.get("overslaan") or "", "pauze_op": r.get("pauze_op") or "",
                "ingevroren_op": r.get("ingevroren_op") or "", "status": r["status"], "reden": r.get("reden") or "",
                "deel": round(effectief_deel(r, standaard_deel)), "kcal_week": _r(kcal, 0),
                "kcal_totaal_deel": _r(float(r.get("kcal") or 0) * float(r["gewicht_g"] or 0) / 100.0
                                       * effectief_deel(r, standaard_deel) / 100.0, 0),
            }
            # compact: lege plan- en twijfelvelden weglaten (ontbreekt = leeg / niet van toepassing)
            regels.append({k: v for k, v in item.items() if not (k in _WEGLAATBAAR and v in ("", None))})

    return {
        "meta": {
            "gemaakt": datetime.now().isoformat(timespec="seconds"),
            "versie": _versie(),
            "standaard_deel_pct": standaard_deel,
            "leren_vanaf": _leren_vanaf().isoformat() if _leren_vanaf() else "",
            "parallel_vanaf": parallel_vanaf().isoformat() if parallel_vanaf() else "",
            "van": van.isoformat(), "tot": vandaag.isoformat(), "weken": WEKEN, "top_regels": TOP_REGELS,
            "uitleg": "Read-only. per_dag en per_week = jouw deel, zoals de app nu rekent (oude dagen kunnen "
                      "verschuiven door nieuwe aankopen, duur of verplaatsingen). kcal_gok = uit oranje regels. In regels "
                      "ontbreken _start, start_vast, overslaan, pauze_op, ingevroren_op en reden als ze leeg zijn. "
                      "nova_aandeel_kcal en nutriscore_aandeel_kcal = % van de kcal per NOVA-groep (1-4) of Nutri-Score "
                      "(a-e) van het product (anders van het basisproduct); onbekend = niet ingevuld. Vanaf parallel_vanaf lopen "
                      "aankopen parallel vanaf de bondatum; productgroepen.actief_tegelijk = verschillende aankoopdagen "
                      "die nu tegelijk openstaan, stapel_hint = 3 of meer (duur staat waarschijnlijk te lang).",
        },
        "per_dag": [{"datum": d.isoformat(), **_macros(per_dag[d]), "kcal_gok": _r(per_dag[d]["kcal_gok"], 0),
                     "kcal_maaltijd": _r(per_dag[d]["kcal_maaltijd"], 0), "kcal_bon": _r(per_dag[d]["kcal_bon"], 0)}
                    for d in dagen_lijst],
        "per_week": per_week,
        "productgroepen": _productgroepen(rijen, duren, vandaag),
        "regels": regels,
        "nog_te_plannen": avondeten.gepauzeerd(vandaag),
        "kwaliteit": {
            **_kwaliteit(vandaag, van, rijen, standaard_deel, status_kcal, bonnen),
            "nova_aandeel_kcal": _aandeel(_som(wk_nova.values()), NOVA_SLEUTELS),
            "nutriscore_aandeel_kcal": _aandeel(_som(wk_ns.values()), NUTRISCORES + ("onbekend",)),
        },
        "voorraad": voorraad(vandaag, rijen, duren, standaard_deel),
    }


def _som(delen: Any) -> Dict[str, float]:
    uit: Dict[str, float] = {}
    for d in delen:
        for k, v in d.items():
            uit[k] = uit.get(k, 0.0) + v
    return uit


def _aandeel(kcal: Dict[str, float], sleutels: Tuple[str, ...]) -> Dict[str, float]:
    """0.5.39: aandeel van de kcal (%, 1 decimaal) per NOVA-groep of Nutri-Score; alle sleutels altijd aanwezig."""
    totaal = sum(kcal.values())
    return {k: (round(100.0 * kcal.get(k, 0.0) / totaal, 1) if totaal > 0 else 0.0) for k in sleutels}


def _versie() -> str:
    try:
        from .main import VERSIE
        return VERSIE
    except Exception:
        return ""


STAPEL_HINT_VANAF = 3  # 0.5.44: zoveel verschillende aankoopdagen tegelijk open = duur staat waarschijnlijk te lang


def _actief_tegelijk(rijen: List[Dict[str, Any]], duren: Dict[int, int], vandaag: date) -> Dict[str, int]:
    """0.5.44: per productgroep (kleine letters) het aantal verschillende aankoopdagen met een regel die vandaag
    openstaat (begonnen en nog niet op). Aankoopdagen, geen regels: een 2+1-aanbieding telt als één."""
    open_dagen: Dict[str, set] = {}
    for r in rijen:
        naam = str(r.get("productgroep") or "").strip().lower()
        if not naam or r.get("uit") or r.get("hand_toegevoegd"):
            continue
        dagen = duren.get(r["id"], 7)
        start = plan_start(r)
        if not start or start > vandaag or dagen <= 0 or gegeten_dagen(r, dagen, vandaag) >= dagen:
            continue
        open_dagen.setdefault(naam, set()).add(str(r.get("datum") or "")[:10])
    return {k: len(v) for k, v in open_dagen.items()}


def _productgroepen(rijen: List[Dict[str, Any]], duren: Dict[int, int],
                    vandaag: Optional[date] = None) -> List[Dict[str, Any]]:
    """Per productgroep: geleerd verbruik, metingen en spreiding, de laatste aankoop met zijn duur en de houdbaarheid."""
    geleerd = geleerde_duren(rijen)
    actief = _actief_tegelijk(rijen, duren, vandaag or date.today())
    groepen: Dict[str, Dict[str, Any]] = {}
    for r in rijen:
        naam = str(r.get("productgroep") or "").strip()
        if not naam or r.get("hand_toegevoegd") or r.get("uit"):
            continue
        g = groepen.setdefault(naam.lower(), {"productgroep": naam, "aankoopdagen": set(), "laatste": None})
        d = r.get("datum") or ""
        g["aankoopdagen"].add(d)
        if g["laatste"] is None or (d, r["id"]) > (g["laatste"].get("datum") or "", g["laatste"]["id"]):
            g["laatste"] = r
    uit = []
    for g in groepen.values():
        r = g["laatste"]
        info = geleerd.get(r["id"]) or {}
        uit.append({
            "productgroep": g["productgroep"], "categorie": r.get("categorie") or "",
            "aankopen": len(g["aankoopdagen"]), "laatste_aankoop": r.get("datum") or "",
            "laatste_duur": duren.get(r["id"], 7), "duur_bron": info.get("bron") or ("eigen" if r.get("dagen") else "standaard"),
            "verbruik_g_dag": info.get("verbruik_g_dag"), "metingen": int(info.get("metingen") or 0),
            "spreiding": info.get("spreiding"), "houdbaar_dagen": r.get("houdbaar_dagen"),
            "actief_tegelijk": actief.get(g["productgroep"].lower(), 0),
            "stapel_hint": actief.get(g["productgroep"].lower(), 0) >= STAPEL_HINT_VANAF,
        })
    uit.sort(key=lambda x: (x["productgroep"].lower()))
    return uit


def _kwaliteit(vandaag: date, van: date, rijen: List[Dict[str, Any]], standaard_deel: float,
               status_kcal: Dict[str, float], bonnen: List[Dict[str, Any]]) -> Dict[str, Any]:
    totaal = sum(status_kcal.values()) or 1.0
    binnen = [r for r in rijen if (r.get("datum") or "") >= van.isoformat() and not r["uit"]]

    redenen: Dict[str, int] = {}
    uitschieters = []
    for r in binnen:
        if r["status"] == "gok":
            k = reden_soort(r.get("reden") or "")
            redenen[k] = redenen.get(k, 0) + 1
        kcal_deel = float(r.get("kcal") or 0) * float(r["gewicht_g"] or 0) / 100.0 * effectief_deel(r, standaard_deel) / 100.0
        reden = r.get("reden") or ""
        if (r["status"] == "gok" and reden.startswith(("kcal/gewicht ongewoon", "prijs wijkt af"))) or kcal_deel > KCAL_GROOT:
            uitschieters.append({"regel_id": r["id"], "bon_id": r["bon_id"], "datum": r.get("datum") or "",
                                 "naam": r["naam"], "gewicht_g": _r(r["gewicht_g"], 0), "kcal_deel": _r(kcal_deel, 0),
                                 "status": r["status"], "reden": reden_soort(reden) if reden else ""})
    uitschieters.sort(key=lambda x: -x["kcal_deel"])

    bon_lijst = []
    for b in bonnen:
        if b["soort"] == "maaltijd" or b["status"] != "klaar":
            continue
        extra = _extra(b["extra_json"])
        verschil = extra.get("verschil")
        foto = bool(b["upload_pad"] and os.path.isfile(b["upload_pad"]))
        gecontroleerd = bool(extra.get("antigravity_bon"))
        if gecontroleerd or not ((verschil or 0) > 0.10 or not foto):
            continue
        bon_lijst.append({"bon_id": b["id"], "winkel": b["winkel"], "datum": b["datum"], "verschil": verschil,
                          "foto_bewaard": foto, "binnen_21_dagen": b["datum"] >= (vandaag - timedelta(days=21)).isoformat()})

    maaltijden = []
    grens14 = (vandaag - timedelta(days=MAALTIJD_DAGEN)).isoformat()
    oranje_per_bon: Dict[int, int] = {}
    for r in binnen:
        if r.get("hand_toegevoegd") and r["status"] == "gok" and not r.get("eigen_waarden"):
            oranje_per_bon[r["bon_id"]] = oranje_per_bon.get(r["bon_id"], 0) + 1
    for b in bonnen:
        if b["soort"] != "maaltijd" or (b["datum"] or "") >= grens14:
            continue
        if _extra(b["extra_json"]).get("antigravity"):
            continue
        if b["status"] == "fout" or oranje_per_bon.get(b["id"]):
            maaltijden.append({"bon_id": b["id"], "datum": b["datum"], "status": b["status"],
                               "oranje_regels": oranje_per_bon.get(b["id"], 0),
                               "tekst": str(_extra(b["extra_json"]).get("tekst") or "")[:80]})

    return {
        "kcal_aandeel_per_status": {s: round(100.0 * k / totaal, 1) for s, k in sorted(status_kcal.items())},
        "twijfel_per_reden": dict(sorted(redenen.items(), key=lambda x: -x[1])),
        "bonnen_open": bon_lijst[:MAX_LIJST], "aantal_bonnen_open": len(bon_lijst),
        "uitschieters": uitschieters[:MAX_LIJST], "aantal_uitschieters": len(uitschieters),
        "maaltijden_open_ouder_dan_14_dagen": maaltijden[:MAX_LIJST],
        "geen_voeding_aantal": _geen_voeding_aantal(),
    }


def _geen_voeding_aantal() -> int:
    with get_conn() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM nonfood_bonnamen").fetchone()[0])


# ---- schrijven -------------------------------------------------------------------------------------------------------
_GESCHREVEN_OP: Optional[date] = None


def schrijf(map_: str, schrijver, vandaag: Optional[date] = None) -> None:
    """Schrijft analyse.json (atomisch, met dezelfde hulpfunctie als te_controleren.json)."""
    global _GESCHREVEN_OP
    vandaag = vandaag or date.today()
    schrijver(os.path.join(map_, BESTAND), maak(vandaag))
    _GESCHREVEN_OP = vandaag


def schrijf_indien_nodig(map_: str, schrijver, vandaag: Optional[date] = None) -> bool:
    """Bij de eerste ronde na het opstarten en daarna één keer per kalenderdag."""
    vandaag = vandaag or date.today()
    if _GESCHREVEN_OP == vandaag and os.path.isfile(os.path.join(map_, BESTAND)):
        return False
    schrijf(map_, schrijver, vandaag)
    return True
