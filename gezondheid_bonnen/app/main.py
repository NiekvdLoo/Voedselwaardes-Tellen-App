"""FastAPI backend en statische UI voor Bonnen en voeding (met productgeheugen)."""
import hmac
import logging
import json
import re
import os
import secrets
import shutil
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import geheugen
from .db import (
    FOTOS_DIR, UPLOADS_DIR, bewaar_verzoek, categorie_norm, get_conn, get_instelling, init_db, set_instelling, verzoek_antwoord,
)
from .duur import PRODUCT_DEEL_SQL, dag_detail, dagen_uitleg, effectief_deel, effectieve_dagen_map, weekoverzicht
from .ha_push import lees_state, start_ha_push_loop, trigger_push
from . import analyse_vragen, avondeten, brievenbus, dag_analyse, twijfel, verwerk, voorraadvragen
from .verwerk import get_status, splits_maaltijdtekst, start_worker, voeg_toe_aan_wachtrij
from .voeding import zoek_off

log = logging.getLogger("bonnen")
# eigen informatieregels (brievenbus, geheugen) ook in de app-log, naast die van uvicorn
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

VERSIE = "0.5.41"
app = FastAPI(title="Voeding", version=VERSIE)
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
INGRESS_IP = os.environ.get("BONNEN_INGRESS_IP", "172.30.32.2")  # Supervisor (HA-ingress, met HA-login)
ALLE_IPS = os.environ.get("BONNEN_ALLE_IPS", "") == "1"  # alleen voor lokaal testen
DEEL_MAX_MB = 25
DEEL_PADEN = (
    "/deel", "/deel/status", "/deel/bevestig", "/deel/vragen", "/deel/antwoord", "/deel/maaltijd", "/deel/dag_analyse",
    "/deel/analyse_antwoord",  # 0.5.40
)
# bonnen en maaltijden die de telefoon mag volgen en bevestigen
DEEL_BRONNEN = ("gedeeld vanaf telefoon", "via Home-Hub")
NACHTMODUS_ENTITY = os.environ.get("BONNEN_NACHTMODUS", "input_boolean.dashboard_nachtmodus")


@app.middleware("http")
async def alleen_ingress(request: Request, call_next):
    """De app zelf is alleen bereikbaar via Home Assistant (ingress, met je HA-login).
    Via de losse poort (8100) werken uitsluitend /deel en /deel/status, en die vragen de deel-sleutel."""
    ip = request.client.host if request.client else ""
    if not ALLE_IPS and ip != INGRESS_IP and request.url.path not in DEEL_PADEN:
        return PlainTextResponse("Niet toegestaan", status_code=403)
    return await call_next(request)


def deel_sleutel(nieuw: bool = False) -> str:
    s = get_instelling("deel_sleutel", "")
    if nieuw or not s:
        s = secrets.token_urlsafe(24)
        set_instelling("deel_sleutel", s)
    return s


@app.post("/deel")
async def deel(request: Request, sleutel: str = Query(default=""), soort: str = Query(default="digitaal")) -> PlainTextResponse:
    """Bon delen vanaf de telefoon (bijv. HTTP Shortcuts via het deelmenu). Sleutel in header of ?sleutel=."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    verzoek_id = _verzoek_id(request)
    eerder = verzoek_antwoord(verzoek_id, "deel")
    if eerder is not None:
        # dezelfde upload nog eens (bijv. de telefoon kreeg het antwoord niet): geen tweede bon
        e = json.loads(eerder)
        return PlainTextResponse(e["tekst"], headers={"X-Bon-Ids": e["bon_ids"]})
    form = await request.form()
    bestanden = [v for _, v in form.multi_items() if hasattr(v, "filename") and hasattr(v, "read")]
    if not bestanden:
        return PlainTextResponse("Geen bestand ontvangen", status_code=400)
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    bon_ids: List[int] = []
    for b in bestanden:
        data = await b.read()
        if len(data) > DEEL_MAX_MB * 1024 * 1024:
            return PlainTextResponse(f"Bestand te groot (max {DEEL_MAX_MB} MB)", status_code=413)
        ext = os.path.splitext(b.filename or "")[1].lower()
        ct = (getattr(b, "content_type", "") or "").lower()
        if ext not in (".pdf", ".png", ".jpg", ".jpeg"):
            ext = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg"}.get(ct, "")
        if not ext:
            return PlainTextResponse("Alleen PDF, PNG of JPG", status_code=400)
        if ext != ".pdf" and data[:4] not in (b"\x89PNG",) and data[:3] != b"\xff\xd8\xff":
            return PlainTextResponse("Bestand is geen geldige afbeelding", status_code=400)
        if ext == ".pdf" and not data.startswith(b"%PDF"):
            return PlainTextResponse("Bestand is geen geldige PDF", status_code=400)
        doel = os.path.join(UPLOADS_DIR, f"{uuid.uuid4().hex}{ext}")
        with open(doel, "wb") as f:
            f.write(data)
        bon_soort = "foto_bon" if (soort == "foto_bon" and ext != ".pdf") else "digitaal"
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO bonnen (bron, soort, status, upload_pad) VALUES (?, ?, 'wachtrij', ?)",
                ("gedeeld vanaf telefoon", bon_soort, doel),
            )
            bon_id = cur.lastrowid
        voeg_toe_aan_wachtrij(bon_id)
        bon_ids.append(bon_id)
    trigger_push()
    tekst = f"Bon ontvangen ({len(bon_ids)}), wordt verwerkt"
    ids = ",".join(str(i) for i in bon_ids)
    bewaar_verzoek(verzoek_id, "deel", json.dumps({"tekst": tekst, "bon_ids": ids}))
    # X-Bon-Ids: zodat de Home-Hub-app via /deel/status kan volgen wanneer de bon klaar is
    return PlainTextResponse(tekst, headers={"X-Bon-Ids": ids})


def _verzoek_id(request: Request) -> str:
    """X-Verzoek-Id van de Home-Hub-app. Leeg = geen idempotency (HTTP Shortcuts en oudere versies)."""
    return (request.headers.get("x-verzoek-id", "") or "").strip()[:100]


def _deel_sleutel_ok(request: Request, sleutel: str) -> bool:
    gegeven = request.headers.get("x-deel-sleutel", "") or sleutel
    return bool(gegeven) and hmac.compare_digest(gegeven, deel_sleutel())


@app.get("/deel/status")
def deel_status(request: Request, ids: str = Query(default=""), sleutel: str = Query(default="")) -> Response:
    """Verwerkingsstatus van gedeelde bonnen (voor de Home-Hub-app). Zelfde deel-sleutel als /deel.
    Geeft per bon alleen een samenvatting: status, winkel, datum, kcal, eiwit, twijfels en de grootste producten."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    try:
        bon_ids = [int(x) for x in ids.split(",") if x.strip()][:20]
    except ValueError:
        return PlainTextResponse("ids moet een lijst met getallen zijn", status_code=400)
    uit: List[Dict[str, Any]] = []
    standaard_deel = float(get_instelling("standaard_deel_pct", "50") or 50)
    with get_conn() as conn:
        for bon_id in bon_ids:
            b = conn.execute(
                "SELECT id, status, winkel, datum, fout FROM bonnen WHERE id = ? AND bron IN (?, ?)",
                (bon_id, *DEEL_BRONNEN),
            ).fetchone()
            if not b:
                uit.append({"id": bon_id, "status": "onbekend"})
                continue
            # kcal en eiwit staan per 100 g; de hele regel is dat maal gewicht_g / 100
            regels = conn.execute(
                "SELECT r.id, r.naam, r.bonnaam, r.status, r.reden, r.uit, r.kcal, r.gewicht_g, r.deel_pct, r.hand_toegevoegd, "
                "r.kcal * r.gewicht_g / 100.0 AS kcal_regel, r.eiwit * r.gewicht_g / 100.0 AS eiwit_regel, "
                + PRODUCT_DEEL_SQL + " FROM regels r "
                "LEFT JOIN producten p ON p.id = r.product_id LEFT JOIN producten pb ON pb.id = p.basis_id "
                "WHERE r.bon_id = ? ORDER BY kcal_regel DESC", (bon_id,)
            ).fetchall()
            uit.append({
                "id": b["id"],
                "status": b["status"],
                "winkel": b["winkel"],
                "datum": b["datum"],
                "fout": b["fout"] if b["status"] == "fout" else "",
                "aantal_regels": len(regels),
                # twijfel: voor de vraag "Op je bon stond X. Is dat Y?" in de app; sinds 0.5.32 alleen echte twijfel
                # met hoge kcal-impact (zie twijfel.py), dus vaak leeg
                "twijfel": [
                    {"regel_id": r["id"], "bonnaam": r["bonnaam"] or r["naam"], "product": r["naam"]}
                    for r in regels if twijfel.vragen_waard(dict(r), standaard_deel)
                ][:5],
                "kcal": round(sum(r["kcal_regel"] or 0 for r in regels)),
                "eiwit": round(sum(r["eiwit_regel"] or 0 for r in regels)),
                "top": [{"naam": r["naam"], "kcal": round(r["kcal_regel"] or 0)} for r in regels[:3]],
            })
    return Response(json.dumps({"bonnen": uit}), media_type="application/json")


@app.post("/deel/bevestig")
def deel_bevestig(request: Request, regel_id: int = Query(...), sleutel: str = Query(default="")) -> Response:
    """Twijfelregel bevestigen vanaf de telefoon ("Klopt"). Alleen voor regels van gedeelde bonnen.
    Een ander product kiezen gaat in de Voeding-app zelf."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    with get_conn() as conn:
        ok = conn.execute(
            "SELECT 1 FROM regels r JOIN bonnen b ON b.id = r.bon_id "
            "WHERE r.id = ? AND b.bron IN (?, ?)", (regel_id, *DEEL_BRONNEN)
        ).fetchone()
    if not ok:
        return PlainTextResponse("Regel niet gevonden", status_code=404)
    uit = api_bevestig_product(regel_id, BevestigProduct(klopt=True))
    p = uit.get("product") or {}
    return Response(json.dumps({"ok": bool(p), "product": p.get("naam", "")}), media_type="application/json")


@app.post("/deel/maaltijd")
async def deel_maaltijd(
    request: Request,
    sleutel: str = Query(default=""),
    tekst: str = Form(""),
    portie: float = Form(100.0),
    soorten: str = Form("[]"),
    eans: str = Form(""),
    fotos: List[UploadFile] = File(default=[]),
) -> Response:
    """Wat je gegeten hebt, vanuit de Home-Hub-app: tekst, foto's (Eten/Etiket/Barcode), gescande barcodes
    en de portie in procenten (100 = alles). Daarna volgen met /deel/status."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    verzoek_id = _verzoek_id(request)
    eerder = verzoek_antwoord(verzoek_id, "maaltijd")
    if eerder is not None:
        return Response(eerder, media_type="application/json")
    try:
        soorten_lijst = [str(x) for x in json.loads(soorten or "[]")][:6]
    except Exception:
        soorten_lijst = []
    ean_lijst = [e.strip() for e in eans.split(",") if e.strip().isdigit()][:10]
    portie = max(5.0, min(400.0, portie))
    try:
        uit = await _maak_maaltijd(tekst[:500], portie, soorten_lijst, fotos[:6], [], ean_lijst, "via Home-Hub")
    except HTTPException as e:
        return PlainTextResponse(str(e.detail), status_code=e.status_code)
    bewaar_verzoek(verzoek_id, "maaltijd", json.dumps(uit))
    return Response(json.dumps(uit), media_type="application/json")


@app.get("/deel/vragen")
def deel_vragen(request: Request, sleutel: str = Query(default="")) -> Response:
    """Oude voorraadvragen voor Home-Hub-versies zonder dag-analyse. Nieuwe versies gebruiken /deel/dag_analyse."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    vragen = voorraadvragen.nieuwe_vragen(date.today())
    return Response(json.dumps({"vragen": vragen}), media_type="application/json")


@app.get("/deel/dag_analyse")
def deel_dag_analyse(request: Request, sleutel: str = Query(default="")) -> Response:
    """Kleine dag-analyse voor JARVIS: samenvatting plus hoogstens 2 voorraadvragen. Per kalenderdag hetzelfde antwoord."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    return Response(json.dumps(dag_analyse.voor_dag(date.today())), media_type="application/json")


@app.post("/deel/antwoord")
def deel_antwoord(
    request: Request,
    regel_id: int = Query(...),
    status: str = Query(default=""),
    op: Optional[bool] = Query(default=None),
    sleutel: str = Query(default=""),
) -> Response:
    """Antwoord op een voorraadvraag: status=op|nog_niet|overslaan (of de oude op=true|false).
    - op: alleen deze aankoop krijgt de werkelijke duur (tot vandaag);
    - nog_niet: deze regel wordt een paar dagen niet gevraagd; de duur blijft ongewijzigd;
    - overslaan: deze regel wordt nooit meer gevraagd; de duur blijft ongewijzigd."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    if not status:
        if op is None:
            return PlainTextResponse("Geef status=op|nog_niet|overslaan", status_code=400)
        status = voorraadvragen.OP if op else voorraadvragen.NOG_NIET
    if status not in voorraadvragen.STATUSSEN:
        return PlainTextResponse("status moet op, nog_niet of overslaan zijn", status_code=400)
    rijen, _, _ = voorraadvragen._laad_regels_met_bon()
    r = next((x for x in rijen if x["id"] == regel_id), None)
    if not r:
        return PlainTextResponse("Regel niet gevonden", status_code=404)
    vandaag = date.today()
    uit: Dict[str, Any] = {"ok": True, "status": status}
    if status == voorraadvragen.OP:
        dagen = voorraadvragen.werkelijke_dagen(r, vandaag)
        api_patch_regel(regel_id, RegelPatch(dagen=dagen, dagen_vast=True))
        uit["dagen"] = dagen
    voorraadvragen.registreer_antwoord(regel_id, status, vandaag)
    return Response(json.dumps(uit), media_type="application/json")


@app.post("/deel/analyse_antwoord")
def deel_analyse_antwoord(
    request: Request,
    id: str = Query(default=""),
    waarde: str = Query(default=""),
    sleutel: str = Query(default=""),
) -> Response:
    """0.5.40: antwoord op een vraag van de wekelijkse analyse (uit /deel/dag_analyse -> analyse_vragen).
    Het eerste antwoord telt; daarna geeft elk verzoek 200 met al_beantwoord=true en het eerste antwoord.
    404 = onbekende vraag, 410 = verlopen, 400 = waarde hoort niet bij de opties of id/waarde ontbreekt."""
    if not _deel_sleutel_ok(request, sleutel):
        return PlainTextResponse("Onjuiste deel-sleutel", status_code=401)
    verzoek_id = _verzoek_id(request)
    eerder = verzoek_antwoord(verzoek_id, "analyse_antwoord")
    if eerder is not None:
        return Response(eerder, media_type="application/json")
    if not id.strip() or not waarde.strip():
        return Response(json.dumps({"ok": False, "fout": "geef id en waarde"}), status_code=400, media_type="application/json")
    status, body = analyse_vragen.beantwoord(id, waarde, date.today())
    tekst = json.dumps(body, ensure_ascii=False)
    if status == 200:
        bewaar_verzoek(verzoek_id, "analyse_antwoord", tekst)
    return Response(tekst, status_code=status, media_type="application/json")


@app.get("/api/deel_info")
def api_deel_info() -> Dict[str, Any]:
    return {"sleutel": deel_sleutel(), "poort": 8100, "pad": "/deel"}


@app.post("/api/deel_info/nieuw")
def api_deel_nieuw() -> Dict[str, Any]:
    return {"sleutel": deel_sleutel(nieuw=True), "poort": 8100, "pad": "/deel"}


@app.on_event("startup")
def _startup() -> None:
    os.makedirs(FOTOS_DIR, exist_ok=True)
    init_db()
    geheugen.init_geheugen()
    geheugen.migreer_eigen_waarden()
    start_worker()
    _hervat_onderbroken_bonnen()
    brievenbus.start()
    start_ha_push_loop()


def _hervat_onderbroken_bonnen() -> None:
    """Na een herstart of update midden in de verwerking: bonnen die op 'wachtrij' of 'bezig' bleven staan
    opnieuw in de wachtrij zetten (half verwerkte regels eerst weg, handmatige regels blijven)."""
    with get_conn() as conn:
        rijen = conn.execute("SELECT id FROM bonnen WHERE status IN ('wachtrij', 'bezig') ORDER BY id").fetchall()
        for r in rijen:
            conn.execute("DELETE FROM regels WHERE bon_id = ? AND status IN ('ok', 'gok')", (r["id"],))
            conn.execute("UPDATE bonnen SET status = 'wachtrij', fout = '' WHERE id = ?", (r["id"],))
    for r in rijen:
        voeg_toe_aan_wachtrij(r["id"])
    if rijen:
        log.info("Onderbroken bonnen opnieuw in de wachtrij: %s", [r["id"] for r in rijen])


class RegelPatch(BaseModel):
    naam: Optional[str] = None
    gewicht_g: Optional[float] = None
    categorie: Optional[str] = None
    kcal: Optional[float] = None
    eiwit: Optional[float] = None
    kh: Optional[float] = None
    suiker: Optional[float] = None
    vet: Optional[float] = None
    verzadigd: Optional[float] = None
    vezel: Optional[float] = None
    zout: Optional[float] = None
    deel_pct: Optional[float] = None
    dagen: Optional[int] = None
    dagen_vast: Optional[bool] = None
    ean: Optional[str] = None
    artikelcode: Optional[str] = None
    uit: Optional[bool] = None
    voor_volgende_keer: Optional[bool] = True


class BonPatch(BaseModel):
    winkel: Optional[str] = None
    datum: Optional[str] = None
    nakijken: Optional[bool] = None


class InstellingenPut(BaseModel):
    standaard_deel_pct: float


@app.get("/api/week")
def api_week(van: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    if van:
        try:
            start = datetime.strptime(van, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Ongeldige datum (gebruik JJJJ-MM-DD)")
    else:
        vandaag = date.today()
        start = vandaag - timedelta(days=vandaag.weekday())
    uit = weekoverzicht(start)
    uit["nog_te_plannen"] = avondeten.gepauzeerd()  # 0.5.36: compact lijstje op de week-kaart
    return uit


def _maaltijd_datum(keuze: str) -> date:
    """0.5.36: datum van een nieuwe maaltijd: vandaag (standaard) of gisteren."""
    vandaag = date.today()
    k = (keuze or "").strip().lower()
    if k in ("", "vandaag", vandaag.isoformat()):
        return vandaag
    if k in ("gisteren", (vandaag - timedelta(days=1)).isoformat()):
        return vandaag - timedelta(days=1)
    raise HTTPException(status_code=400, detail="Kies vandaag of gisteren")


class AvondVerplaats(BaseModel):
    datum: str
    keuzes: List[Dict[str, Any]]


@app.post("/api/avondeten/verplaats")
def api_avondeten_verplaats(body: AvondVerplaats) -> Dict[str, Any]:
    """Tik-keuze bij overlap: per regel door / lege_dag / pauze / laat."""
    dag = _maaltijd_datum(body.datum)
    resultaat = avondeten.verplaats(dag, body.keuzes[:20])
    trigger_push()
    return {"resultaat": resultaat}


class AvondInplannen(BaseModel):
    datum: str = ""  # JJJJ-MM-DD, of leeg = eerstvolgende lege dag


@app.post("/api/avondeten/{regel_id}/inplannen")
def api_avondeten_inplannen(regel_id: int, body: AvondInplannen) -> Dict[str, Any]:
    doel = None
    if body.datum:
        try:
            doel = datetime.strptime(body.datum, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Ongeldige datum (gebruik JJJJ-MM-DD)")
    uit = avondeten.inplannen(regel_id, doel)
    if not uit["ok"]:
        raise HTTPException(status_code=404, detail=uit["tekst"])
    trigger_push()
    return uit


def _keer_gekocht(r: Dict[str, Any]) -> int:
    """'2x' tonen als je hetzelfde product vaker kocht: aantal x gewicht per stuk = gewicht van de regel.
    Niet bij stuks in één verpakking (bijv. 'eieren 12 stuks')."""
    try:
        n = int(r.get("aantal") or 1)
        stuk = float(r.get("product_gewicht_g") or 0)
        g = float(r.get("gewicht_g") or 0)
    except (TypeError, ValueError):
        return 1
    if n < 2 or n > 20 or stuk <= 0 or g <= 0 or abs(n * stuk - g) > 0.05 * g:
        return 1
    if re.search(rf"\b{n}\s*(st|stuks|x)\b", f"{r.get('naam') or ''} {r.get('bonnaam') or ''}", re.I):
        return 1
    return n


@app.get("/api/bonnen")
def api_bonnen(
    winkel: str = Query(default=""),
    nakijken: Optional[bool] = Query(default=None),
    onzeker: Optional[bool] = Query(default=None),
    q: str = Query(default=""),
) -> Dict[str, Any]:
    standaard_deel = float(get_instelling("standaard_deel_pct", "50") or 50)
    with get_conn() as conn:
        bonnen = [
            dict(b)
            for b in conn.execute(
                "SELECT * FROM bonnen ORDER BY CASE WHEN datum = '' THEN '9999-99-99' ELSE datum END DESC, id DESC"
            ).fetchall()
        ]
        alle_regels = [
            dict(r)
            for r in conn.execute(
                "SELECT r.*, b.datum, b.aangemaakt, b.winkel, b.status AS status_bon, pb.naam AS wat_het_is, "
                "COALESCE(NULLIF(p.subcategorie, ''), pb.subcategorie, '') AS productgroep, p.gewicht_g AS product_gewicht_g, "
                + PRODUCT_DEEL_SQL + " "
                "FROM regels r JOIN bonnen b ON b.id = r.bon_id "
                "LEFT JOIN producten p ON p.id = r.product_id "
                "LEFT JOIN producten pb ON pb.id = COALESCE(p.basis_id, p.id)"
            ).fetchall()
        ]
    duren = dagen_uitleg(alle_regels)
    regels_per_bon: Dict[int, List[Dict[str, Any]]] = {}
    for r in alle_regels:
        info = duren.get(r["id"]) or {"dagen": 7, "bron": "standaard", "uitleg": ""}
        r["effectieve_dagen"] = info["dagen"]
        r["dagen_bron"] = info["bron"]
        r["dagen_uitleg"] = info["uitleg"]
        r["keer"] = _keer_gekocht(r)
        r["effectief_deel_pct"] = effectief_deel(r, standaard_deel)
        regels_per_bon.setdefault(r["bon_id"], []).append(r)

    q_l = q.strip().lower()
    uitkomst = []
    for b in bonnen:
        if winkel and winkel != "Alle" and b["winkel"].lower() != winkel.lower():
            continue
        if nakijken is True and not b["nakijken"]:
            continue
        b["heeft_upload"] = bool(b["upload_pad"] and os.path.isfile(b["upload_pad"]))
        b["upload_pdf"] = b["upload_pad"].lower().endswith(".pdf") if b["heeft_upload"] else False
        b.pop("upload_pad", None)
        try:
            b["niet_meegeteld"] = [
                {k: x.get(k) for k in ("naam", "bedrag", "reden", "kan_meetellen")}
                for x in (json.loads(b.get("extra_json") or "{}").get("niet_meegeteld") or [])
            ] if b["soort"] != "maaltijd" else []
        except Exception:
            b["niet_meegeteld"] = []
        try:
            ex = json.loads(b.get("extra_json") or "{}")
            # verschil tussen bontotaal en de som van de regels: er mist waarschijnlijk een product
            b["verschil"] = ex.get("verschil") if b["soort"] != "maaltijd" and not ex.get("antigravity_bon") else None
            b["antigravity_bon"] = ex.get("antigravity_bon") or None
        except Exception:
            b["verschil"] = None
            b["antigravity_bon"] = None
        if b["soort"] == "maaltijd":
            try:
                b["jouw_tekst"] = str(json.loads(b.get("extra_json") or "{}").get("tekst") or "")
            except Exception:
                b["jouw_tekst"] = ""
        regels = regels_per_bon.get(b["id"], [])
        if b["status"] == "klaar" and b["nakijken"] and regels and not any(r["status"] == "gok" for r in regels) \
                and b["winkel"] and b["datum"]:
            b["nakijken"] = 0  # alles is gecontroleerd: niet meer op "nakijken"
            with get_conn() as conn:
                conn.execute("UPDATE bonnen SET nakijken = 0 WHERE id = ?", (b["id"],))
        if b["status"] == "klaar":
            if onzeker:
                regels = [r for r in regels if r["status"] == "gok"]
            if q_l:
                regels = [
                    r
                    for r in regels
                    if q_l in f"{r['naam']} {r['ean']} {r['artikelcode']}".lower()
                ]
            if (onzeker or q_l) and not regels:
                continue
        b["regels"] = regels
        uitkomst.append(b)
    return {"bonnen": uitkomst, "standaard_deel_pct": standaard_deel}


@app.post("/api/bon")
async def api_post_bon(
    bestanden: List[UploadFile] = File(...),
    soort: str = Form("digitaal"),
) -> Dict[str, Any]:
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    toegevoegd = []
    for bestand in bestanden:
        fn = os.path.basename(bestand.filename or "bon.png")
        ext = os.path.splitext(fn)[1].lower()
        if ext not in (".pdf", ".png", ".jpg", ".jpeg"):
            raise HTTPException(status_code=400, detail=f"Alleen PDF/PNG/JPG toegestaan ({fn})")
        doel = os.path.join(UPLOADS_DIR, f"{uuid.uuid4().hex}{ext}")
        with open(doel, "wb") as f:
            shutil.copyfileobj(bestand.file, f)
        bon_soort = "digitaal" if ext == ".pdf" or soort != "foto_bon" else "foto_bon"
        bron = "PDF-upload" if ext == ".pdf" else ("foto van bon" if bon_soort == "foto_bon" else "Screenshot-upload")
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO bonnen (bron, soort, status, upload_pad) VALUES (?, ?, 'wachtrij', ?)",
                (bron, bon_soort, doel),
            )
            bon_id = cur.lastrowid
        voeg_toe_aan_wachtrij(bon_id)
        toegevoegd.append({"id": bon_id, "bestand": fn, "soort": bon_soort})
    trigger_push()
    return {"toegevoegd": toegevoegd}


@app.post("/api/maaltijd")
async def api_post_maaltijd(
    tekst: str = Form(""),
    portie: float = Form(100.0),
    soorten: str = Form("[]"),
    fotos: List[UploadFile] = File(default=[]),
    onderdelen: str = Form(""),
    datum: str = Form(""),
) -> Dict[str, Any]:
    dag = _maaltijd_datum(datum)
    try:
        ond = [o for o in (json.loads(onderdelen) if onderdelen else []) if isinstance(o, dict)][:30]
    except Exception:
        ond = []
    try:
        soorten_lijst = json.loads(soorten) if soorten else []
    except Exception:
        soorten_lijst = []
    uit = await _maak_maaltijd(tekst, portie, soorten_lijst, fotos, ond, [], "zelf toegevoegd", dag)
    # 0.5.36: staat er op die dag al ander avondeten verdeeld? Dan kies je in de app wat ermee gebeurt.
    return {**uit, "datum": dag.isoformat(), "overlap": avondeten.overlap(dag, uit["id"])}


async def _maak_maaltijd(
    tekst: str, portie: float, soorten_lijst: List[str], fotos: List[UploadFile],
    ond: List[Dict[str, Any]], eans: List[str], bron: str, dag: Optional[date] = None,
) -> Dict[str, Any]:
    """Maaltijd of snack aanmaken en in de wachtrij zetten (Voeding-app zelf en Home-Hub-app)."""
    if not tekst.strip() and not fotos and not eans:
        raise HTTPException(status_code=400, detail="Typ een omschrijving of voeg minstens één foto toe")
    os.makedirs(FOTOS_DIR, exist_ok=True)

    opgeslagen_fotos = []
    for idx, bestand in enumerate(fotos):
        ext = os.path.splitext(bestand.filename or "foto.jpg")[1].lower() or ".jpg"
        doel = os.path.join(FOTOS_DIR, f"maaltijd_{uuid.uuid4().hex}{ext}")
        with open(doel, "wb") as f:
            shutil.copyfileobj(bestand.file, f)
        f_soort = soorten_lijst[idx] if idx < len(soorten_lijst) else "Eten"
        opgeslagen_fotos.append({"soort": f_soort, "pad": doel})

    nu_datum = (dag or date.today()).isoformat()
    extra = {"tekst": tekst.strip(), "portie": portie, "fotos": opgeslagen_fotos, "onderdelen": ond}
    if eans:
        extra["eans"] = eans  # in de app gescande barcodes
    extra_json = json.dumps(extra)
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO bonnen (winkel, datum, bron, soort, status, totaal, extra_json)
            VALUES ('Uit eten / snack', ?, ?, 'maaltijd', 'wachtrij', 0, ?)
            """,
            (nu_datum, bron, extra_json),
        )
        bon_id = cur.lastrowid
    voeg_toe_aan_wachtrij(bon_id)
    trigger_push()
    return {"id": bon_id, "status": "wachtrij"}


def _maaltijd_tekst(extra_json: str) -> str:
    try:
        return str((json.loads(extra_json or "{}") or {}).get("tekst") or "").strip()
    except Exception:
        return ""


@app.get("/api/vaak_gegeten")
def api_vaak_gegeten(dagen: int = Query(60, ge=7, le=365), max_n: int = Query(12, ge=1, le=30)) -> Dict[str, Any]:
    """Wat je de laatste tijd het vaakst zelf toevoegde, met de laatste keer als voorbeeld (gram en portie)."""
    vanaf = (date.today() - timedelta(days=dagen)).isoformat()
    groepen: Dict[str, Dict[str, Any]] = {}
    with get_conn() as conn:
        bonnen = conn.execute(
            "SELECT id, datum, extra_json FROM bonnen WHERE soort = 'maaltijd' AND status = 'klaar' AND datum >= ? "
            "ORDER BY datum, id",
            (vanaf,),
        ).fetchall()
        for b in bonnen:
            tekst = _maaltijd_tekst(b["extra_json"])
            sleutel = geheugen.norm_naam(tekst)
            if not sleutel:
                continue
            g = groepen.setdefault(sleutel, {"keer": 0})
            g.update({"keer": g["keer"] + 1, "naam": tekst, "bon_id": b["id"], "laatst": b["datum"]})
        for g in groepen.values():
            r = conn.execute(
                "SELECT COALESCE(SUM(gewicht_g / 100.0 * kcal), 0) AS kcal FROM regels WHERE bon_id = ? AND uit = 0",
                (g["bon_id"],),
            ).fetchone()
            g["kcal"] = round(r["kcal"] or 0)  # hele portie: "nog eens" telt altijd alles, half kan daarna
            g["naam"] = g["naam"][:1].upper() + g["naam"][1:]
    lijst = sorted((g for g in groepen.values() if g["kcal"] > 0), key=lambda g: (g["keer"], g["laatst"]), reverse=True)
    return {"items": lijst[:max_n]}


@app.post("/api/maaltijd/{bon_id}/nog_eens")
def api_maaltijd_nog_eens(bon_id: int, datum: str = Query(default="")) -> Dict[str, Any]:
    """Eén tik: dezelfde maaltijd nog eens, vandaag (of gisteren), met dezelfde onderdelen en grammen. Geen AI nodig."""
    dag = _maaltijd_datum(datum)
    vandaag = dag.isoformat()
    with get_conn() as conn:
        bron = conn.execute("SELECT * FROM bonnen WHERE id = ? AND soort = 'maaltijd' AND status = 'klaar'",
                            (bon_id,)).fetchone()
        if not bron:
            raise HTTPException(status_code=404, detail="Maaltijd niet gevonden")
        regels = [dict(r) for r in conn.execute("SELECT * FROM regels WHERE bon_id = ? AND uit = 0", (bon_id,)).fetchall()]
        if not regels:
            raise HTTPException(status_code=400, detail="Deze maaltijd heeft geen onderdelen")
        tekst = _maaltijd_tekst(bron["extra_json"])
        extra = json.dumps({"tekst": tekst, "portie": 100.0, "fotos": [], "kopie_van": bon_id})
        cur = conn.execute(
            "INSERT INTO bonnen (winkel, datum, bron, soort, status, totaal, extra_json) "
            "VALUES (?, ?, 'zelf toegevoegd', 'maaltijd', 'klaar', 0, ?)",
            (bron["winkel"] or "Uit eten / snack", vandaag, extra),
        )
        nieuw_id = cur.lastrowid
        weg = {"id", "bon_id", "foto_pad"}
        for r in regels:
            r["deel_pct"] = 100.0
            kol = [k for k in r if k not in weg]
            conn.execute(
                f"INSERT INTO regels (bon_id, foto_pad, {', '.join(kol)}) VALUES (?, '', {', '.join('?' for _ in kol)})",
                (nieuw_id, *[r[k] for k in kol]),
            )
    for r in regels:
        if r.get("product_id"):
            geheugen.registreer_gegeten(int(r["product_id"]), vandaag)
    trigger_push()
    return {"id": nieuw_id, **_maaltijd_samenvatting(nieuw_id), "datum": vandaag, "overlap": avondeten.overlap(dag, nieuw_id)}


class PortiePost(BaseModel):
    portie: float


@app.post("/api/maaltijd/{bon_id}/portie")
def api_maaltijd_portie(bon_id: int, body: PortiePost) -> Dict[str, Any]:
    """Hele maaltijd op een andere portie zetten (bijv. 50 = half gegeten)."""
    portie = max(1.0, min(400.0, float(body.portie)))
    with get_conn() as conn:
        b = conn.execute("SELECT id FROM bonnen WHERE id = ? AND soort = 'maaltijd'", (bon_id,)).fetchone()
        if not b:
            raise HTTPException(status_code=404, detail="Maaltijd niet gevonden")
        conn.execute("UPDATE regels SET deel_pct = ? WHERE bon_id = ?", (portie, bon_id))
    trigger_push()
    return {"id": bon_id, **_maaltijd_samenvatting(bon_id)}


def _maaltijd_samenvatting(bon_id: int) -> Dict[str, Any]:
    with get_conn() as conn:
        r = conn.execute(
            "SELECT COALESCE(SUM(gewicht_g), 0) AS gram, "
            "COALESCE(SUM(gewicht_g / 100.0 * kcal * COALESCE(deel_pct, 100) / 100.0), 0) AS kcal, "
            "COALESCE(SUM(gewicht_g / 100.0 * eiwit * COALESCE(deel_pct, 100) / 100.0), 0) AS eiwit "
            "FROM regels WHERE bon_id = ? AND uit = 0",
            (bon_id,),
        ).fetchone()
    return {"gram": round(r["gram"]), "kcal": round(r["kcal"]), "eiwit": round(r["eiwit"])}


@app.post("/api/maaltijd/splits")
def api_maaltijd_splits(tekst: str = Form("")) -> Dict[str, Any]:
    """Getypte maaltijd eerst splitsen, zodat je de onderdelen en hoeveelheden kunt nakijken."""
    return splits_maaltijdtekst(tekst)


@app.get("/api/bon/{bon_id}/upload")
def api_bon_upload(bon_id: int) -> FileResponse:
    """De originele foto of pdf van een bon (30 dagen bewaard)."""
    with get_conn() as conn:
        b = conn.execute("SELECT upload_pad FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
    pad = b["upload_pad"] if b else ""
    if not pad or not os.path.isfile(pad) or os.path.dirname(os.path.abspath(pad)) != os.path.abspath(UPLOADS_DIR):
        raise HTTPException(status_code=404, detail="Bon is niet meer bewaard (na 30 dagen opgeruimd)")
    return FileResponse(pad, headers={"Cache-Control": "private, max-age=3600"})


@app.delete("/api/bon/{bon_id}")
def api_delete_bon(bon_id: int) -> Dict[str, Any]:
    with get_conn() as conn:
        b = conn.execute("SELECT upload_pad FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not b:
            raise HTTPException(status_code=404, detail="Bon niet gevonden")
        conn.execute("DELETE FROM bonnen WHERE id = ?", (bon_id,))
    trigger_push()
    return {"ok": True}


@app.delete("/api/regel/{regel_id}")
def api_delete_regel(regel_id: int) -> Dict[str, Any]:
    """Eén regel (product van een bon of onderdeel van een maaltijd) verwijderen. Het productgeheugen blijft."""
    with get_conn() as conn:
        r = conn.execute("SELECT bon_id FROM regels WHERE id = ?", (regel_id,)).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="Regel niet gevonden")
        conn.execute("DELETE FROM regels WHERE id = ?", (regel_id,))
        over = conn.execute("SELECT COUNT(*) AS n FROM regels WHERE bon_id = ?", (r["bon_id"],)).fetchone()["n"]
        b = conn.execute("SELECT soort FROM bonnen WHERE id = ?", (r["bon_id"],)).fetchone()
        bon_weg = bool(b and b["soort"] == "maaltijd" and over == 0)
        if bon_weg:
            conn.execute("DELETE FROM bonnen WHERE id = ?", (r["bon_id"],))
    trigger_push()
    return {"ok": True, "bon_verwijderd": bon_weg}


class Meetellen(BaseModel):
    index: int


def _niet_meegeteld(bon_id: int) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    with get_conn() as conn:
        b = conn.execute("SELECT extra_json FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
    if not b:
        raise HTTPException(status_code=404, detail="Bon niet gevonden")
    try:
        extra = json.loads(b["extra_json"] or "{}")
        if not isinstance(extra, dict):
            extra = {}
    except ValueError:
        extra = {}
    return extra, list(extra.get("niet_meegeteld") or [])


@app.post("/api/bon/{bon_id}/meetellen")
def api_meetellen(bon_id: int, body: Meetellen) -> Dict[str, Any]:
    """Een regel uit "Niet meegeteld" telt toch mee (de app vergeet hem als geen voeding)."""
    extra, lijst = _niet_meegeteld(bon_id)
    if not 0 <= body.index < len(lijst):
        raise HTTPException(status_code=404, detail="Regel niet gevonden")
    item = lijst[body.index]
    if not item.get("kan_meetellen", True):
        raise HTTPException(status_code=400, detail="Een korting telt niet als voeding")
    g = dict(item.get("regel") or {"omschrijving": item.get("naam"), "bedrag": item.get("bedrag")})
    try:
        res = verwerk.voeg_bonregel_toe(bon_id, g)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    lijst.pop(body.index)
    extra["niet_meegeteld"] = lijst
    with get_conn() as conn:
        conn.execute("UPDATE bonnen SET extra_json = ? WHERE id = ?", (json.dumps(extra, ensure_ascii=False), bon_id))
    trigger_push()
    return {"ok": True, **res}


@app.post("/api/bon/{bon_id}/herverwerk")
def api_herverwerk_bon(bon_id: int) -> Dict[str, Any]:
    with get_conn() as conn:
        b = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not b:
            raise HTTPException(status_code=404, detail="Bon niet gevonden")
        if not b["upload_pad"] or not os.path.isfile(b["upload_pad"]):
            raise HTTPException(status_code=400, detail="Originele upload is al opgeruimd")
        conn.execute("DELETE FROM regels WHERE bon_id = ? AND status IN ('ok', 'gok')", (bon_id,))
        conn.execute("UPDATE bonnen SET status = 'wachtrij', fout = '' WHERE id = ?", (bon_id,))
    voeg_toe_aan_wachtrij(bon_id)
    trigger_push()
    return {"ok": True}


@app.get("/api/status")
def api_status() -> Dict[str, Any]:
    return get_status()


@app.patch("/api/bon/{bon_id}")
def api_patch_bon(bon_id: int, body: BonPatch) -> Dict[str, Any]:
    with get_conn() as conn:
        b = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not b:
            raise HTTPException(status_code=404, detail="Bon niet gevonden")
        winkel = body.winkel if body.winkel is not None else b["winkel"]
        datum = body.datum if body.datum is not None else b["datum"]
        nakijken = int(body.nakijken) if body.nakijken is not None else b["nakijken"]
        conn.execute(
            "UPDATE bonnen SET winkel = ?, datum = ?, nakijken = ? WHERE id = ?",
            (winkel.strip(), datum.strip(), nakijken, bon_id),
        )
    trigger_push()
    return {"ok": True}


MACRO_VELDEN = ("kcal", "eiwit", "kh", "suiker", "vet", "verzadigd", "vezel", "zout")


@app.patch("/api/regel/{regel_id}")
def api_patch_regel(regel_id: int, body: RegelPatch) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.*, b.winkel FROM regels r JOIN bonnen b ON b.id = r.bon_id WHERE r.id = ?",
            (regel_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Regel niet gevonden")
    r = dict(row)
    data = body.model_dump(exclude_unset=True)
    if "categorie" in data:
        # 0.5.35: vaste spelling; een onbekende waarde laat de bestaande categorie staan (nooit stil "Zuivel")
        data["categorie"] = categorie_norm(data["categorie"]) or r.get("categorie") or "Droog"
    leer = bool(data.pop("voor_volgende_keer", True))
    vastzetten = bool(data.pop("dagen_vast", False)) and bool(data.get("dagen"))

    def _anders(k: str, v: Any) -> bool:
        oud = r.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return oud is None or abs(float(v) - float(oud or 0)) > 1e-6
        return (v or "") != (oud or "")

    # alleen wat echt veranderd is telt: het paneel stuurt altijd alle velden mee, en alleen het
    # percentage aanpassen mag de voedingswaarden niet als "door jou aangepast" markeren
    data = {k: v for k, v in data.items() if _anders(k, v) or (k == "dagen" and vastzetten)}
    if not data:
        return {"ok": True, "status": r["status"], "product_id": r.get("product_id")}
    velden = {k: data.get(k, r.get(k)) for k in (
        "naam", "gewicht_g", "categorie", *MACRO_VELDEN, "deel_pct", "dagen", "ean", "artikelcode"
    )}
    velden["uit"] = int(data["uit"]) if "uit" in data else r["uit"]
    alleen_verdeling = set(data) <= {"deel_pct", "dagen", "uit"}
    # blauw ("door jou aangepast") alleen als je de voedingswaarden zelf invult; naam, gewicht of
    # categorie aanpassen laat de kleur staan (een zelf ingevuld gewicht maakt "gewicht geschat" wel groen)
    eigen = any(k in data for k in MACRO_VELDEN)
    if eigen:
        status_sql = ", status = 'hand', reden = '', voedingsbron = 'hand', eigen_waarden = 1"
        nieuwe_status = "hand"
    elif "gewicht_g" in data and r["status"] == "gok" and (r.get("reden") or "").startswith("gewicht geschat"):
        status_sql = ", status = 'ok', reden = ''"
        nieuwe_status = "ok"
    else:
        status_sql = ""
        nieuwe_status = r["status"]
    if vastzetten:
        status_sql += ", dagen_vast = 1"  # jouw duur gaat voor op de gemeten duur (bijv. alvast gekocht)
    pid = r.get("product_id")
    if not alleen_verdeling:
        pid = geheugen.leer_van_regel(r, velden, leer_gewicht=leer) or pid
    with get_conn() as conn:
        conn.execute(
            f"""
            UPDATE regels SET
                naam = ?, gewicht_g = ?, categorie = ?, {", ".join(f"{k} = ?" for k in MACRO_VELDEN)},
                deel_pct = ?, dagen = ?, ean = ?, artikelcode = ?, uit = ?, product_id = ?
                {status_sql}
            WHERE id = ?
            """,
            (
                velden["naam"], velden["gewicht_g"], velden["categorie"], *[velden[k] or 0 for k in MACRO_VELDEN],
                velden["deel_pct"], velden["dagen"], velden["ean"], velden["artikelcode"], velden["uit"], pid,
                regel_id,
            ),
        )
    trigger_push()
    return {"ok": True, "status": nieuwe_status, "product_id": pid}


class Ingevroren(BaseModel):
    ingevroren: bool


@app.post("/api/regel/{regel_id}/ingevroren")
def api_regel_ingevroren(regel_id: int, body: Ingevroren) -> Dict[str, Any]:
    """0.5.33: aankoop in de vriezer gelegd (of toch niet). Zolang hij in de vriezer ligt staat de klok stil
    (hoogstens 90 dagen) en geldt de houdbaarheid van het product niet."""
    op = date.today().isoformat() if body.ingevroren else ""
    with get_conn() as conn:
        if not conn.execute("UPDATE regels SET ingevroren_op = ? WHERE id = ?", (op, regel_id)).rowcount:
            raise HTTPException(status_code=404, detail="Regel niet gevonden")
    trigger_push()
    return {"ok": True, "ingevroren_op": op}


class BevestigProduct(BaseModel):
    klopt: bool
    product_id: Optional[int] = None


@app.post("/api/regel/{regel_id}/bevestig_product")
def api_bevestig_product(regel_id: int, body: BevestigProduct) -> Dict[str, Any]:
    """Herkenning bij een bijna gelijke bonnaam bevestigen, of een ander product kiezen."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.*, b.winkel, b.datum FROM regels r JOIN bonnen b ON b.id = r.bon_id WHERE r.id = ?", (regel_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Regel niet gevonden")
    r = dict(row)
    pid = r["product_id"] if body.klopt else body.product_id
    p = geheugen.product(pid)
    if not p:
        with get_conn() as conn:
            conn.execute("UPDATE regels SET status='gok', reden='kies of verbeter het product', herkomst='nieuw' WHERE id=?",
                         (regel_id,))
        return {"ok": True, "product": None}
    if r.get("bonnaam") and p["niveau"] == "variant":
        geheugen.koppel_bonnaam(p["id"], r["winkel"], r["bonnaam"])
    m = {k: float(p.get(k) or 0) for k in MACRO_VELDEN}
    gewicht = float(p.get("gewicht_g") or 0) * max(1, int(r["aantal"] or 1)) or r["gewicht_g"]
    with get_conn() as conn:
        conn.execute(
            f"""UPDATE regels SET product_id=?, naam=?, gewicht_g=?, {", ".join(f"{k}=?" for k in MACRO_VELDEN)},
                   status='ok', reden='', herkomst='geheugen' WHERE id=?""",
            (p["id"], p["naam"], gewicht, *m.values(), regel_id),
        )
    trigger_push()
    return {"ok": True, "product": p}


@app.post("/api/regel/{regel_id}/off")
def api_regel_off(regel_id: int) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM regels WHERE id = ?", (regel_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Regel niet gevonden")
    hit = zoek_off(row["naam"], ean=row["ean"])
    if not hit:
        raise HTTPException(status_code=404, detail="Geen product gevonden in Open Food Facts")
    macro, status, gevonden_ean, meta = hit
    reden = "" if status == "ok" else "geen NEVO-match"
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE regels SET kcal=?, eiwit=?, kh=?, suiker=?, vet=?, verzadigd=?, vezel=?, zout=?,
                              voedingsbron='OFF', status=?, reden=?, ean=?
            WHERE id = ?
            """,
            (
                macro["kcal"], macro["eiwit"], macro["kh"], macro["suiker"],
                macro["vet"], macro.get("verzadigd", 0), macro["vezel"], macro["zout"],
                status, reden, gevonden_ean or row["ean"], regel_id,
            ),
        )
    if row["product_id"]:
        bron = "barcode" if (status == "ok" and (gevonden_ean or row["ean"])) else "ai_nuc"
        geheugen.werk_bij(row["product_id"], dict(macro), bron)
        if status == "ok":
            # 0.5.33: barcode (als die nog ontbreekt) en Nutri-Score/ingrediënten bij het product bewaren
            geheugen.zet_off_info(row["product_id"], gevonden_ean or row["ean"], meta)
    trigger_push()
    return {"ok": True, "macro": macro, "status": status}


@app.post("/api/regel/{regel_id}/foto")
async def api_regel_foto(regel_id: int, foto: UploadFile = File(...)) -> Dict[str, Any]:
    os.makedirs(FOTOS_DIR, exist_ok=True)
    ext = os.path.splitext(foto.filename or "foto.jpg")[1].lower() or ".jpg"
    doel = os.path.join(FOTOS_DIR, f"regel_{regel_id}_{uuid.uuid4().hex}{ext}")
    with open(doel, "wb") as f:
        shutil.copyfileobj(foto.file, f)
    with get_conn() as conn:
        conn.execute("UPDATE regels SET foto_pad = ? WHERE id = ?", (doel, regel_id))
    return {"ok": True, "foto_url": f"api/regel/{regel_id}/foto"}


@app.get("/api/regel/{regel_id}/foto")
def api_get_regel_foto(regel_id: int) -> FileResponse:
    with get_conn() as conn:
        row = conn.execute("SELECT foto_pad FROM regels WHERE id = ?", (regel_id,)).fetchone()
    if not row or not row["foto_pad"] or not os.path.isfile(row["foto_pad"]):
        raise HTTPException(status_code=404, detail="Geen foto")
    return FileResponse(row["foto_pad"])


@app.put("/api/instellingen")
def api_put_instellingen(body: InstellingenPut) -> Dict[str, Any]:
    val = max(0.0, min(100.0, body.standaard_deel_pct))
    set_instelling("standaard_deel_pct", str(val))
    trigger_push()
    return {"ok": True, "standaard_deel_pct": val}


# ------------------------------------------------------------------------------------------
# Dag, thema
# ------------------------------------------------------------------------------------------

@app.get("/api/dag")
def api_dag(datum: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    try:
        d = datetime.strptime(datum, "%Y-%m-%d").date() if datum else date.today()
    except ValueError:
        raise HTTPException(status_code=400, detail="Ongeldige datum (gebruik JJJJ-MM-DD)")
    return dag_detail(d)


@app.get("/api/thema")
def api_thema() -> Dict[str, Any]:
    state = lees_state(NACHTMODUS_ENTITY)
    return {"nacht": None if state is None else state == "on", "bron": NACHTMODUS_ENTITY if state is not None else "browser",
            "versie": VERSIE}


# ------------------------------------------------------------------------------------------
# Productgeheugen
# ------------------------------------------------------------------------------------------

@app.get("/api/producten")
def api_producten(
    categorie: str = Query(default=""),
    ai: str = Query(default=""),
    dubbel: bool = Query(default=False),
    alleen_ik: bool = Query(default=False),
    q: str = Query(default=""),
) -> Dict[str, Any]:
    return geheugen.lijst(categorie=categorie, ai=ai, dubbel=dubbel, alleen_ik=alleen_ik, q=q)


@app.get("/api/producten/stats")
def api_producten_stats() -> Dict[str, Any]:
    return geheugen.stats()


@app.get("/api/producten.csv")
def api_producten_csv() -> Response:
    return Response(
        content=geheugen.csv_export().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="producten_{date.today().isoformat()}.csv"'},
    )


@app.get("/api/producten/controle_export")
def api_controle_export() -> Dict[str, Any]:
    return geheugen.controle_export()


class ControleImport(BaseModel):
    producten: List[Dict[str, Any]]


@app.post("/api/producten/controle_import")
def api_controle_import(body: ControleImport) -> Dict[str, Any]:
    uit = geheugen.controle_import(body.producten)
    trigger_push()
    return uit


def _product_of_404(pid: int) -> Dict[str, Any]:
    p = geheugen.product(pid)
    if not p:
        raise HTTPException(status_code=404, detail="Product niet gevonden")
    return p


@app.get("/api/product/{pid}")
def api_product(pid: int) -> Dict[str, Any]:
    p = _product_of_404(pid)
    basis_id = p["id"] if p["niveau"] == "basis" else p["basis_id"]
    for b in geheugen.lijst()["basis"]:
        if b["id"] == basis_id:
            if p["niveau"] == "basis":
                return b
            for v in b.get("varianten", []):
                if v["id"] == pid:
                    v["basis"] = {k: b[k] for k in ("id", "naam", "categorie", "subcategorie", "soort", "portie_g",
                                                    "portie_tekst", "deel_pct", "effectief_deel_pct")}
                    return v
    return p


class ProductPut(BaseModel):
    velden: Dict[str, Any]
    regels_bijwerken: bool = True


@app.put("/api/product/{pid}")
def api_put_product(pid: int, body: ProductPut) -> Dict[str, Any]:
    _product_of_404(pid)
    toegestaan = {"naam", "merk", "winkel", "categorie", "subcategorie", "soort", "gewicht_g", "portie_g",
                  "portie_tekst", "deel_pct", "ean", "artikelcode", "basis_id", "houdbaar_dagen", *MACRO_VELDEN}
    velden = {k: v for k, v in body.velden.items() if k in toegestaan}
    gewijzigd = geheugen.werk_bij(pid, velden, "hand", forceer=True)
    macro = {k: velden[k] for k in MACRO_VELDEN if k in velden}
    if body.regels_bijwerken and macro:
        with get_conn() as conn:
            conn.execute(
                f"UPDATE regels SET {', '.join(f'{k} = ?' for k in macro)}, voedingsbron='hand', status='hand', reden='', eigen_waarden=1 "
                "WHERE product_id = ?",
                (*[float(v or 0) for v in macro.values()], pid),
            )
        trigger_push()
    return {"ok": True, "gewijzigd": gewijzigd, "product": geheugen.product(pid)}


@app.delete("/api/product/{pid}")
def api_verwijder_product(pid: int) -> Dict[str, Any]:
    _product_of_404(pid)
    try:
        return geheugen.verwijder_product(pid)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.post("/api/product/{pid}/bevestig_ai")
def api_bevestig_ai(pid: int) -> Dict[str, Any]:
    _product_of_404(pid)
    geheugen.bevestig_ai(pid)
    return {"ok": True}


@app.post("/api/product/{pid}/controle")
def api_vraag_controle(pid: int) -> Dict[str, Any]:
    _product_of_404(pid)
    with get_conn() as conn:
        conn.execute("UPDATE producten SET controle_gevraagd = 1 WHERE id = ?", (pid,))
    return {"ok": True}


@app.post("/api/product/{pid}/gemiddelde")
def api_gemiddelde(pid: int) -> Dict[str, Any]:
    p = _product_of_404(pid)
    if p["niveau"] != "basis":
        raise HTTPException(status_code=400, detail="Alleen voor een basisproduct")
    return {"ok": True, "waarden": geheugen.gemiddelde_van_varianten(pid)}


class BonnaamPost(BaseModel):
    winkel: str
    naam: str


@app.post("/api/product/{pid}/bonnaam")
def api_bonnaam_toevoegen(pid: int, body: BonnaamPost) -> Dict[str, Any]:
    _product_of_404(pid)
    if not geheugen.koppel_bonnaam(pid, body.winkel.strip(), body.naam.strip()):
        raise HTTPException(status_code=400, detail="Kan niet: huismerk van een andere winkel, of bonnaam hoort al bij een ander product")
    return {"ok": True}


@app.delete("/api/bonnaam/{bid}")
def api_bonnaam_weg(bid: int) -> Dict[str, Any]:
    with get_conn() as conn:
        conn.execute("DELETE FROM bonnamen WHERE id = ?", (bid,))
    return {"ok": True}


class Samenvoegen(BaseModel):
    houd: int
    weg: int


@app.post("/api/producten/samenvoegen")
def api_samenvoegen(body: Samenvoegen) -> Dict[str, Any]:
    try:
        p = geheugen.samenvoegen(body.houd, body.weg)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    trigger_push()
    return {"ok": True, "product": p}


class GeenDubbel(BaseModel):
    ander: int


@app.post("/api/product/{pid}/geen_dubbel")
def api_geen_dubbel(pid: int, body: GeenDubbel) -> Dict[str, Any]:
    geheugen.geen_dubbel(pid, body.ander)
    return {"ok": True}


class SjabloonPost(BaseModel):
    naam: str


@app.post("/api/bon/{bon_id}/sjabloon")
def api_sjabloon(bon_id: int, body: SjabloonPost) -> Dict[str, Any]:
    """Maaltijd opslaan als vaste maaltijd: dezelfde omschrijving geeft voortaan meteen deze onderdelen."""
    with get_conn() as conn:
        regels = conn.execute("SELECT product_id, gewicht_g FROM regels WHERE bon_id = ? AND product_id IS NOT NULL",
                              (bon_id,)).fetchall()
    if not regels:
        raise HTTPException(status_code=400, detail="Deze maaltijd heeft nog geen herkende onderdelen")
    s = geheugen.registreer_combinatie(body.naam, [{"product_id": r["product_id"], "gram": r["gewicht_g"]} for r in regels],
                                       forceer=True)
    return {"ok": True, "sjabloon": s}


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
@app.get("/maaltijd")
@app.get("/bon")
@app.get("/producten")
def index() -> Response:
    # versienummer achter css/js, zodat de browser na een update nooit een oude app.js met een nieuwe pagina mengt
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read()
    for naam in ("app.css", "app.js", "producten.js"):
        html = html.replace(f'"static/{naam}"', f'"static/{naam}?v={VERSIE}"')
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})
