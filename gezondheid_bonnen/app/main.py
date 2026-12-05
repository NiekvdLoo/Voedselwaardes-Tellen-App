"""FastAPI backend en statische UI voor Bonnen en voeding (fase 1b)."""
import json
import os
import shutil
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .db import UPLOADS_DIR, get_conn, get_instelling, init_db, ruim_uploads_op, set_instelling
from .duur import effectief_deel, effectieve_dagen_map, weekoverzicht
from .ha_push import start_ha_push_loop, trigger_push
from .verwerk import get_status, start_worker, voeg_toe_aan_wachtrij
from .voeding import sla_product_op, zoek_off

app = FastAPI(title="Bonnen en voeding", version="0.3.2")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
FOTOS_DIR = os.path.join(os.path.dirname(UPLOADS_DIR), "fotos")


@app.on_event("startup")
def _startup() -> None:
    os.makedirs(FOTOS_DIR, exist_ok=True)
    init_db()
    start_worker()
    start_ha_push_loop()


class RegelPatch(BaseModel):
    naam: Optional[str] = None
    gewicht_g: Optional[float] = None
    categorie: Optional[str] = None
    kcal: Optional[float] = None
    eiwit: Optional[float] = None
    kh: Optional[float] = None
    suiker: Optional[float] = None
    vet: Optional[float] = None
    vezel: Optional[float] = None
    zout: Optional[float] = None
    deel_pct: Optional[float] = None
    dagen: Optional[int] = None
    ean: Optional[str] = None
    artikelcode: Optional[str] = None
    uit: Optional[bool] = None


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
    return weekoverzicht(start)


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
                "SELECT r.*, b.datum, b.aangemaakt, b.winkel FROM regels r JOIN bonnen b ON b.id = r.bon_id"
            ).fetchall()
        ]
    duren = effectieve_dagen_map(alle_regels)
    regels_per_bon: Dict[int, List[Dict[str, Any]]] = {}
    for r in alle_regels:
        r["effectieve_dagen"] = duren.get(r["id"], 7)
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
        b.pop("upload_pad", None)
        regels = regels_per_bon.get(b["id"], [])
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
) -> Dict[str, Any]:
    if not tekst.strip() and not fotos:
        raise HTTPException(status_code=400, detail="Typ een omschrijving of voeg minstens één foto toe")
    os.makedirs(FOTOS_DIR, exist_ok=True)
    try:
        soorten_lijst = json.loads(soorten) if soorten else []
    except Exception:
        soorten_lijst = []

    opgeslagen_fotos = []
    for idx, bestand in enumerate(fotos):
        ext = os.path.splitext(bestand.filename or "foto.jpg")[1].lower() or ".jpg"
        doel = os.path.join(FOTOS_DIR, f"maaltijd_{uuid.uuid4().hex}{ext}")
        with open(doel, "wb") as f:
            shutil.copyfileobj(bestand.file, f)
        f_soort = soorten_lijst[idx] if idx < len(soorten_lijst) else "Eten"
        opgeslagen_fotos.append({"soort": f_soort, "pad": doel})

    nu_datum = datetime.now().strftime("%Y-%m-%d")
    extra_json = json.dumps({"tekst": tekst.strip(), "portie": portie, "fotos": opgeslagen_fotos})
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO bonnen (winkel, datum, bron, soort, status, totaal, extra_json)
            VALUES ('Uit eten / snack', ?, 'zelf toegevoegd', 'maaltijd', 'wachtrij', 0, ?)
            """,
            (nu_datum, extra_json),
        )
        bon_id = cur.lastrowid
    voeg_toe_aan_wachtrij(bon_id)
    trigger_push()
    return {"id": bon_id, "status": "wachtrij"}


@app.delete("/api/bon/{bon_id}")
def api_delete_bon(bon_id: int) -> Dict[str, Any]:
    with get_conn() as conn:
        b = conn.execute("SELECT upload_pad FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not b:
            raise HTTPException(status_code=404, detail="Bon niet gevonden")
        conn.execute("DELETE FROM bonnen WHERE id = ?", (bon_id,))
    trigger_push()
    return {"ok": True}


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
        velden = {
            "naam": data.get("naam", r["naam"]),
            "gewicht_g": data.get("gewicht_g", r["gewicht_g"]),
            "categorie": data.get("categorie", r["categorie"]),
            "kcal": data.get("kcal", r["kcal"]),
            "eiwit": data.get("eiwit", r["eiwit"]),
            "kh": data.get("kh", r["kh"]),
            "suiker": data.get("suiker", r["suiker"]),
            "vet": data.get("vet", r["vet"]),
            "vezel": data.get("vezel", r["vezel"]),
            "zout": data.get("zout", r["zout"]),
            "deel_pct": data.get("deel_pct", r["deel_pct"]),
            "dagen": data.get("dagen", r["dagen"]),
            "ean": data.get("ean", r["ean"]),
            "artikelcode": data.get("artikelcode", r["artikelcode"]),
            "uit": int(data["uit"]) if "uit" in data else r["uit"],
        }
        conn.execute(
            """
            UPDATE regels SET
                naam = ?, gewicht_g = ?, categorie = ?,
                kcal = ?, eiwit = ?, kh = ?, suiker = ?, vet = ?, vezel = ?, zout = ?,
                deel_pct = ?, dagen = ?, ean = ?, artikelcode = ?, uit = ?,
                status = 'hand', reden = '', voedingsbron = 'hand'
            WHERE id = ?
            """,
            (
                velden["naam"], velden["gewicht_g"], velden["categorie"],
                velden["kcal"], velden["eiwit"], velden["kh"], velden["suiker"],
                velden["vet"], velden["vezel"], velden["zout"],
                velden["deel_pct"], velden["dagen"], velden["ean"], velden["artikelcode"], velden["uit"],
                regel_id,
            ),
        )
    sla_product_op(
        naam=velden["naam"],
        winkel=r["winkel"],
        categorie=velden["categorie"],
        gewicht_g=float(velden["gewicht_g"] or 0),
        macro={k: float(velden[k] or 0) for k in ("kcal", "eiwit", "kh", "suiker", "vet", "vezel", "zout")},
        voedingsbron="hand",
        ean=velden["ean"],
        artikelcode=velden["artikelcode"],
    )
    ruim_uploads_op()
    trigger_push()
    return {"ok": True, "status": "hand"}


@app.post("/api/regel/{regel_id}/off")
def api_regel_off(regel_id: int) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM regels WHERE id = ?", (regel_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Regel niet gevonden")
    hit = zoek_off(row["naam"], ean=row["ean"])
    if not hit:
        raise HTTPException(status_code=404, detail="Geen product gevonden in Open Food Facts")
    macro, status, gevonden_ean = hit
    reden = "" if status == "ok" else "geen NEVO-match"
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE regels SET kcal=?, eiwit=?, kh=?, suiker=?, vet=?, vezel=?, zout=?,
                              voedingsbron='OFF', status=?, reden=?, ean=?
            WHERE id = ?
            """,
            (
                macro["kcal"], macro["eiwit"], macro["kh"], macro["suiker"],
                macro["vet"], macro["vezel"], macro["zout"],
                status, reden, gevonden_ean or row["ean"], regel_id,
            ),
        )
    ruim_uploads_op()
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


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
@app.get("/maaltijd")
@app.get("/bon")
def index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))
