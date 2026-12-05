"""Achtergrondwachtrij en verwerking van digitale bonnen, bonfoto's en maaltijden (fase 1b)."""
import base64
import io
import itertools
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageOps
from rapidfuzz import fuzz

from .db import get_conn, norm_naam, ruim_uploads_op
from .duur import STUK_GEWICHT
from .voeding import _off_macro, zoek_voeding

OLLAMA_URL = os.environ.get("BONNEN_OLLAMA", "http://76e18fb5-ollama:11434")
TEKST_MODEL = os.environ.get("BONNEN_MODEL", "qwen3:4b")
VISIE_MODEL = os.environ.get("BONNEN_VISIEMODEL", "qwen2.5vl:3b")
MIN_VRIJ_MB = 3500

PROMPT = """Je krijgt een Nederlandse kassabon (tekst). Haal ALLE artikelregels eruit, ook kortingen
(negatief bedrag), statiegeld en non-food. Geef alleen JSON in deze vorm:
{"winkel": "...", "datum": "JJJJ-MM-DD of leeg", "totaal": 12.34,
 "regels": [{"omschrijving": "zoals op de bon", "naam_voluit": "productnaam voluit in normaal Nederlands",
             "generiek": "algemene Nederlandse productnaam zoals NEVO (zonder merk/winkel/afkorting)",
             "aantal": 1, "eenheid": "g|ml|st", "inhoud": null, "gewicht_schatting_g": 250,
             "bedrag": 1.23, "voeding": true}]}
Regels:
- bedrag = het regelbedrag (bij "2 x 0,49" is het bedrag 0.98 en aantal 2); korting en statiegeld-inname negatief.
- voeding = false voor statiegeld, korting/actie, tassen, schoonmaak, verzorging en andere non-food; anders true.
- Een regel als "6 x 0,74 €" boven een product hoort bij dat product (aantal 6), niet als losse regel.
- Neem geen subtotaal, totaal, betaalregels, BTW, punten of zegels op als regel.
- De prijs staat aan het EIND van een artikelregel. Een getal van 3 of 4 cijfers zonder komma aan het eind is een
  prijs in centen: "175" = 1.75, "1361" = 13.61.
- "THT afprijzing", "korting", "actie" en "bonus" zijn kortingen: negatief bedrag, voeding false.
- Verzorging en huishouden (deodorant, shampoo, tandpasta, wasmiddel, tassen) en statiegeld/lege flessen: voeding false.
- inhoud = inhoud per stuk in g of ml als die op de bon staat (bijv. 500 bij "500 g" of 1000 bij "1 L"), anders null.
- gewicht_schatting_g = realistische schatting van het totale gewicht in gram als de inhoud niet op de bon staat.
- Controleer zelf: de som van alle regelbedragen moet gelijk zijn aan het totaal.

Voorbeelden (verzonnen):
1) "HV MELK 1L          1,19" ->
   {"omschrijving": "HV MELK 1L", "naam_voluit": "Halfvolle melk 1 liter", "generiek": "melk halfvolle", "aantal": 1, "eenheid": "ml", "inhoud": 1000, "gewicht_schatting_g": 1000, "bedrag": 1.19, "voeding": true}
2) "MLTS. CAESAR        3,99" ->
   {"omschrijving": "MLTS. CAESAR", "naam_voluit": "Maaltijdsalade caesar", "generiek": "maaltijdsalade caesar", "aantal": 1, "eenheid": "g", "inhoud": null, "gewicht_schatting_g": 350, "bedrag": 3.99, "voeding": true}
3) "SCHARREL 10ST       2,89" ->
   {"omschrijving": "SCHARREL 10ST", "naam_voluit": "Scharreleieren 10 stuks", "generiek": "ei kippen- gekookt/rauw", "aantal": 10, "eenheid": "st", "inhoud": null, "gewicht_schatting_g": 600, "bedrag": 2.89, "voeding": true}"""

VISIE_BON_PROMPT = """Je krijgt een Nederlandse kassabon (afbeelding). Haal ALLE artikelregels eruit die echt op de bon staan, ook kortingen (negatief bedrag) en statiegeld.
Neem geen subtotaal, totaal, betaalregels, BTW, punten of zegels op.
Geef alleen JSON in deze vorm:
{"winkel": "...", "regels": [{"naam": "productnaam zoals op de bon", "bedrag": 1.23}], "twee_bonnen": false}
Zet "twee_bonnen": true alleen als er duidelijk twee losse bonnen naast elkaar op de foto staan."""

MAALTIJD_VISIE_PROMPT = """Bekijk deze foto van een maaltijd, snack of menukaart.
Beschrijf de gegeten gerechten/producten en schat de portie in gram per gerecht.
{menu_hint}
Geef alleen JSON:
{{"gerechten": [{{"naam": "Nederlandse naam", "gewicht_g": 350}}]}}"""

MAALTIJD_TEKST_PROMPT = """Zet deze maaltijd- of snackbeschrijving om in losse voedingsregels in het Nederlands.
Geef alleen JSON in deze vorm:
{{"regels": [{{"naam_voluit": "Pizza margherita", "generiek": "pizza margherita", "gewicht_g": 450, "categorie": "Maaltijd"}}]}}
Regels:
- Kies realistische portiegewichten in gram (bijv. blikje cola = 330, pizza = 450, bord spaghetti = 400).
- categorie is één van: Maaltijd, Snack, Drinken, Brood, Zuivel, Vlees, Vis, Groente/fruit, Droog.
Beschrijving: {tekst}"""

NONFOOD = re.compile(
    r"\b(axe|deo|deodorant|shampoo|douche|tandpasta|wasmiddel|afwas|toiletpapier|wc-reiniger|"
    r"trekbandzak|vuilniszak|tas|tasje|statiegeld|emballage|pet\b|fles(je)? klein|"
    r"korting|afprijzing|bonus|actie|zegel)",
    re.I,
)
PRIJS_EIND = re.compile(r"(?<=\s)(\d{1,2})(\d{2})\s*$")
BETAAL_REGEL = re.compile(
    r"\b(pin|betaling|betaald|contactloos|terminal|autorisatie|transactie|maestro|v\s*pay|visa|mastercard|iban|kaartnummer|pasnummer)\b|\*{4}",
    re.I,
)
MASK_CIJFERS = re.compile(r"([*xX]{2,})\s*(\d{4,})")

TYPISCH_GEWICHT: Dict[str, float] = {
    "Zuivel": 500, "Brood": 400, "Vlees": 300, "Vis": 250, "Eieren": 600,
    "Groente/fruit": 500, "Droog": 500, "Beleg": 200, "Suiker/meel/olie": 1000,
    "Kruiden": 40, "Kruidenmix": 40, "Sauzen": 300, "Snack": 150, "Drinken": 1000, "Maaltijd": 400,
}

_WACHTRIJ: "queue.Queue[int]" = queue.Queue()
_STATUS_LOCK = threading.Lock()
_STATUS: Dict[str, Any] = {"bezig": False, "bon_id": None, "bestand": "", "laatste_fout": ""}
_WORKER_STARTED = False


def get_status() -> Dict[str, Any]:
    with _STATUS_LOCK:
        return {**_STATUS, "wachtrij_aantal": _WACHTRIJ.qsize()}


def voeg_toe_aan_wachtrij(bon_id: int) -> None:
    start_worker()
    _WACHTRIJ.put(bon_id)


def start_worker() -> None:
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    _WORKER_STARTED = True
    t = threading.Thread(target=_worker_loop, daemon=True)
    t.start()


def vrij_mb() -> Optional[int]:
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for r in f:
                if r.startswith("MemAvailable:"):
                    return int(r.split()[1]) // 1024
    except Exception:
        return None
    return None


def ontlaad(modellen: List[str]) -> None:
    for m in modellen:
        try:
            req = urllib.request.Request(
                OLLAMA_URL.rstrip("/") + "/api/generate",
                data=json.dumps({"model": m, "keep_alive": 0}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=30) as r:
                r.read()
        except Exception:
            pass


def wacht_op_geheugen(bon_id: int, min_mb: int = MIN_VRIJ_MB) -> Optional[int]:
    """Ontlaad qwen3 en wacht tot MemAvailable > min_mb (max 10 min)."""
    ontlaad([TEKST_MODEL, "qwen3:4b-instruct"])
    time.sleep(2)
    for _ in range(40):
        vrij = vrij_mb()
        if vrij is None or vrij > min_mb:
            return vrij
        with get_conn() as conn:
            conn.execute("UPDATE bonnen SET status = 'wacht_geheugen' WHERE id = ?", (bon_id,))
        time.sleep(15)
    return vrij_mb()


def _worker_loop() -> None:
    while True:
        bon_id = _WACHTRIJ.get()
        try:
            with get_conn() as conn:
                bon = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
            if bon:
                if bon["soort"] == "maaltijd":
                    _verwerk_maaltijd(bon_id)
                elif bon["soort"] == "foto_bon":
                    _verwerk_bonfoto(bon_id)
                else:
                    _verwerk_bon(bon_id)
        except Exception as e:
            with get_conn() as conn:
                conn.execute(
                    "UPDATE bonnen SET status = 'fout', fout = ?, nakijken = 1 WHERE id = ?",
                    (str(e)[:300], bon_id),
                )
            with _STATUS_LOCK:
                _STATUS["laatste_fout"] = str(e)[:300]
        finally:
            with _STATUS_LOCK:
                _STATUS["bezig"] = False
                _STATUS["bon_id"] = None
                _STATUS["bestand"] = ""
            _WACHTRIJ.task_done()


def herstel_prijzen(tekst: str) -> str:
    uit = []
    for regel in tekst.splitlines():
        if re.search(r"[a-zA-Z]{3}", regel) and not re.search(r"\d[,.]\d{2}\s*$", regel):
            regel = PRIJS_EIND.sub(lambda m: m.group(1) + "," + m.group(2), regel)
        uit.append(regel)
    return "\n".join(uit)


def filter_betaalregels(tekst: str) -> str:
    uit = []
    for regel in tekst.splitlines():
        if BETAAL_REGEL.search(regel):
            continue
        regel = MASK_CIJFERS.sub(lambda m: m.group(1) + "[weg]", regel)
        uit.append(regel)
    return "\n".join(uit)


def haal_metadata(ruwe_tekst: str) -> Tuple[str, str, Optional[float]]:
    return _detecteer_winkel("", ruwe_tekst), _detecteer_datum("", ruwe_tekst), _detecteer_totaal(ruwe_tekst)


def _detecteer_totaal(tekst: str) -> Optional[float]:
    gevonden: List[float] = []
    for regel in tekst.splitlines():
        if re.search(r"\b(totaal|te\s+betalen)\b", regel, re.I) and not re.search(r"subtotaal", regel, re.I):
            m = re.search(r"(\d+[.,]\d{2})\s*[€a-zA-Z]*\s*$", regel)
            if m:
                val = _getal(m.group(1))
                if val is not None:
                    gevonden.append(val)
    return gevonden[-1] if gevonden else None


def ocr(pad: str, psm: str = "4") -> str:
    im = Image.open(pad).convert("L")
    im = im.resize((im.width * 2, im.height * 2), Image.LANCZOS)
    im = ImageOps.autocontrast(im)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_pad = tmp.name
    try:
        im.save(tmp_pad, "PNG")
        res = subprocess.run(
            ["tesseract", tmp_pad, "stdout", "-l", "nld", "--psm", psm],
            capture_output=True, text=True, check=True,
        )
        return res.stdout
    finally:
        if os.path.exists(tmp_pad):
            os.remove(tmp_pad)


def tekst_uit_pdf(pad: str) -> str:
    res = subprocess.run(["pdftotext", "-layout", pad, "-"], capture_output=True, text=True, check=True)
    return res.stdout


def _afbeelding_b64(pad: str, maxzijde: int = 1600) -> str:
    im = Image.open(pad).convert("RGB")
    if max(im.size) > maxzijde:
        f = maxzijde / max(im.size)
        im = im.resize((int(im.width * f), int(im.height * f)), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    return base64.b64encode(b.getvalue()).decode("ascii")


def _pil_b64(im: Image.Image) -> str:
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=90)
    return base64.b64encode(b.getvalue()).decode("ascii")


def _knip_stroken(pad: str, max_breedte: int = 1600, strook_h: int = 1000, overlap: int = 120) -> List[Image.Image]:
    im = Image.open(pad).convert("RGB")
    if im.width > max_breedte:
        f = max_breedte / im.width
        im = im.resize((max_breedte, int(im.height * f)), Image.LANCZOS)
    if im.height <= 1300:
        return [im]
    stroken: List[Image.Image] = []
    stap = max(200, strook_h - overlap)
    y = 0
    while y < im.height:
        eind = min(im.height, y + strook_h)
        stroken.append(im.crop((0, y, im.width, eind)))
        if eind >= im.height:
            break
        y += stap
    return stroken


def _ocr_pil(im: Image.Image, psm: str = "4") -> str:
    gray = im.convert("L")
    gray = gray.resize((gray.width * 2, gray.height * 2), Image.LANCZOS)
    gray = ImageOps.autocontrast(gray)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_pad = tmp.name
    try:
        gray.save(tmp_pad, "PNG")
        res = subprocess.run(
            ["tesseract", tmp_pad, "stdout", "-l", "nld", "--psm", psm],
            capture_output=True, text=True, check=True,
        )
        return res.stdout
    finally:
        if os.path.exists(tmp_pad):
            os.remove(tmp_pad)


def _exif_datum(pad: str) -> str:
    try:
        im = Image.open(pad)
        exif = im.getexif()
        for tag in (36867, 36868, 306):
            val = exif.get(tag)
            if val:
                m = re.match(r"(\d{4}):(\d{2}):(\d{2})", str(val).strip())
                if m:
                    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    except Exception:
        pass
    return ""


def _voeg_stroken_samen(strook_lijsten: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Voeg regels van opeenvolgende stroken samen en ontdubbel overlapregels op de grens."""
    samengevoegd: List[Dict[str, Any]] = []
    for lijst in strook_lijsten:
        if not samengevoegd:
            samengevoegd.extend(lijst)
            continue
        staart_start = max(0, len(samengevoegd) - 6)
        gebruikt: set = set()
        for idx_n, g in enumerate(lijst):
            naam_n = norm_naam(str(g.get("naam") or ""))
            bedrag_n = _getal(g.get("bedrag"))
            is_overlap = False
            if idx_n < 6 and naam_n and bedrag_n is not None:
                for idx_o in range(staart_start, len(samengevoegd)):
                    if idx_o in gebruikt:
                        continue
                    o = samengevoegd[idx_o]
                    naam_o = norm_naam(str(o.get("naam") or ""))
                    bedrag_o = _getal(o.get("bedrag"))
                    if bedrag_o is not None and abs(bedrag_n - bedrag_o) < 0.02:
                        if fuzz.token_set_ratio(naam_n, naam_o) >= 85:
                            gebruikt.add(idx_o)
                            is_overlap = True
                            break
            if not is_overlap:
                samengevoegd.append(g)
    return samengevoegd


def _ollama_chat(
    prompt: str,
    model: str = TEKST_MODEL,
    afbeelding: Optional[str] = None,
    ctx: int = 8192,
    keep_alive: Any = 0,
    num_predict: Optional[int] = None,
) -> Dict[str, Any]:
    url = OLLAMA_URL.rstrip("/") + "/api/chat"
    bericht: Dict[str, Any] = {"role": "user", "content": prompt}
    if afbeelding:
        bericht["images"] = [afbeelding]
    opts: Dict[str, Any] = {"temperature": 0, "num_ctx": ctx}
    if num_predict is not None:
        opts["num_predict"] = num_predict
    payload = json.dumps(
        {
            "model": model,
            "messages": [bericht],
            "stream": False,
            "format": "json",
            "think": False,
            "keep_alive": keep_alive,
            "options": opts,
        }
    ).encode("utf-8")
    laatste_fout: Optional[Exception] = None
    for poging in range(2):
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                data = json.loads(r.read().decode("utf-8"))
                return json.loads(data["message"]["content"])
        except urllib.error.HTTPError as e:
            laatste_fout = e
            if e.code == 500 and poging == 0:
                time.sleep(5)
                continue
            raise
        except json.JSONDecodeError as e:
            laatste_fout = e
            if poging == 0:
                time.sleep(2)
                continue
            raise
        except Exception as e:
            laatste_fout = e
            raise
    raise laatste_fout or RuntimeError("Ollama onbekende fout")


def _getal(v: Any) -> Optional[float]:
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace("€", "").replace(",", ".").strip())
    except Exception:
        return None


def _detecteer_winkel(winkel_model: str, tekst: str) -> str:
    s = f"{winkel_model} {tekst[:500]}".lower()
    if "albert heijn" in s or re.search(r"\bah\b", s) or re.match(r"^\d{8,}$", (winkel_model or "").strip()):
        return "AH"
    if "jumbo" in s:
        return "Jumbo"
    if "lidl" in s:
        return "Lidl"
    if "aldi" in s:
        return "Aldi"
    if "dirk" in s:
        return "Dirk"
    return (winkel_model or "").strip()


def _detecteer_datum(datum_model: str, tekst: str) -> str:
    data: List[str] = []
    for kandidaat in (tekst, datum_model or ""):
        for m in re.finditer(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", kandidaat):
            j, mnd, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mnd <= 12 and 1 <= d <= 31:
                data.append(f"{j:04d}-{mnd:02d}-{d:02d}")
        for m in re.finditer(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b", kandidaat):
            d, mnd, j = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mnd <= 12 and 1 <= d <= 31:
                data.append(f"{j:04d}-{mnd:02d}-{d:02d}")
        for m in re.finditer(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2})\b", kandidaat):
            d, mnd, j2 = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= mnd <= 12 and 1 <= d <= 31 and 20 <= j2 <= 35:
                data.append(f"20{j2:02d}-{mnd:02d}-{d:02d}")
    if not data:
        return ""
    telling = Counter(data)
    hoogste = max(telling.values())
    for d in reversed(data):
        if telling[d] == hoogste:
            return d
    return data[-1]


def _schat_categorie(naam: str) -> str:
    n = naam.lower()
    if any(w in n for w in ("melk", "yoghurt", "kwark", "kaas", "vla", "room", "boter", "cottage")):
        return "Zuivel"
    if any(w in n for w in ("brood", "croissant", "baguette", "stokbrood", "pistolet", "bolletje", "focaccia")):
        return "Brood"
    if any(w in n for w in ("kip", "rund", "varken", "gehakt", "spek", "bacon", "worst", "shoarma", "filet americain", "kalkoen", "ham")):
        return "Vlees"
    if any(w in n for w in ("zalm", "tonijn", "vis", "garnaal", "haring", "makreel", "kabeljauw")):
        return "Vis"
    if any(w in n for w in ("eieren", "scharrelei", "scharrel", "ei ")):
        return "Eieren"
    if any(w in n for w in ("appel", "banaan", "bananen", "mango", "aardbei", "tomaat", "komkommer", "sla", "spinazie", "wortel", "broccoli", "ui", "aardappel", "mandarijn", "druif", "druiven", "bes", "paprika", "courgette", "avocado", "citroen")):
        return "Groente/fruit"
    if any(w in n for w in ("pindakaas", "hagelslag", "jam", "chocopasta", "hummus", "salami", "kipfilet")):
        return "Beleg"
    if any(w in n for w in ("suiker", "meel", "bloem", "olie", "zonnebloemolie", "olijfolie")):
        return "Suiker/meel/olie"
    if any(w in n for w in ("kruidenmix", "zakje", "nasi", "bami", "taco", "burrito")):
        return "Kruidenmix"
    if any(w in n for w in ("peper", "zout", "oregano", "tijm", "rozemarijn", "kaneel", "paprikapoeder")):
        return "Kruiden"
    if any(w in n for w in ("saus", "ketchup", "mayonaise", "mayo", "pesto", "pindasaus", "mosterd")):
        return "Sauzen"
    if any(w in n for w in ("chips", "doritos", "koek", "chocola", "snoep", "haribo", "noot", "noten", "walnoot", "walnoten", "pecan", "cheesecake", "oliebol")):
        return "Snack"
    if any(w in n for w in ("cola", "fanta", "cassis", "sap", "water", "thee", "ijsthee", "koffie", "siroop", "energy", "bier", "wijn", "drink")):
        return "Drinken"
    if any(w in n for w in ("maaltijd", "mlts", "salade", "pizza", "spaghetti", "pasta", "burger", "friet", "börek", "borek", "lasagne", "soep")):
        return "Maaltijd"
    return "Droog"


def bepaal_gewicht(
    naam: str,
    generiek: str,
    aantal: int,
    eenheid: str,
    inhoud: Optional[float],
    gewicht_schatting: Optional[float],
    categorie: str,
) -> Tuple[float, bool]:
    aantal = max(1, aantal)
    tekst = f"{naam} {generiek}".lower()
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(kg|g|gr|gram|l|ltr|liter|ml|cl)\b", tekst)
    if m:
        val = float(m.group(1).replace(",", "."))
        eenh = m.group(2)
        if eenh in ("kg", "l", "ltr", "liter"):
            return round(val * 1000.0 * aantal, 1), False
        if eenh == "cl":
            return round(val * 10.0 * aantal, 1), False
        return round(val * aantal, 1), False

    if inhoud is not None and inhoud > 0 and eenheid in ("g", "ml", ""):
        return round(float(inhoud) * aantal, 1), False

    m_st = re.search(r"(\d+)\s*st(?:uks?)?\b", tekst)
    stuks = int(m_st.group(1)) if m_st else (aantal if eenheid == "st" else 0)
    if stuks > 0:
        totaal_stuks = stuks if (m_st and aantal == stuks) else (stuks * aantal if m_st else stuks)
        for sleutel, gram in STUK_GEWICHT.items():
            if sleutel in tekst or (sleutel == "ei" and ("eier" in tekst or "scharrel" in tekst)):
                return round(totaal_stuks * gram, 1), False
        if gewicht_schatting and gewicht_schatting > 0:
            return round(float(gewicht_schatting), 1), True

    if gewicht_schatting and gewicht_schatting > 0:
        return round(float(gewicht_schatting), 1), True

    return round(TYPISCH_GEWICHT.get(categorie, 250) * aantal, 1), True


def _sla_bonregels_op(
    bon_id: int,
    winkel: str,
    datum: str,
    totaal: Optional[float],
    nakijken: int,
    regels_raw: List[Dict[str, Any]],
    hand_regels: List[Dict[str, Any]],
    t0: float,
    extra_reden: str = "",
    extra_json: str = "",
) -> None:
    opgeslagen: List[Tuple[Any, ...]] = []
    for g in regels_raw:
        omschr = str(g.get("omschrijving") or "").strip()
        naam_voluit = str(g.get("naam_voluit") or omschr).strip()
        generiek = str(g.get("generiek") or "").strip()
        gecombineerd = f"{omschr} {naam_voluit} {generiek}"
        prijs = _getal(g.get("bedrag")) or 0.0
        if not bool(g.get("voeding", True)) or NONFOOD.search(gecombineerd) or prijs < 0:
            continue
        if any(
            abs(prijs - (h["prijs"] or 0.0)) < 0.02
            or fuzz.token_set_ratio(norm_naam(naam_voluit), norm_naam(h["naam"])) >= 80
            or (generiek and fuzz.token_set_ratio(norm_naam(generiek), norm_naam(h["naam"])) >= 80)
            for h in hand_regels
        ):
            continue

        aantal = int(_getal(g.get("aantal")) or 1)
        eenheid = str(g.get("eenheid") or "").strip().lower()
        inhoud = _getal(g.get("inhoud"))
        gewicht_schatting = _getal(g.get("gewicht_schatting_g"))

        categorie = _schat_categorie(f"{naam_voluit} {generiek}")
        gewicht_g, gewicht_geschat = bepaal_gewicht(
            naam_voluit, generiek, aantal, eenheid, inhoud, gewicht_schatting, categorie
        )
        voed = zoek_voeding(naam_voluit, winkel, categorie, generiek=generiek)
        if "categorie" in voed and voed["categorie"]:
            categorie = voed["categorie"]
        if "gewicht_g" in voed and voed["gewicht_g"]:
            gewicht_g = voed["gewicht_g"]
            gewicht_geschat = False

        macro = voed["macro"]
        status = voed["status"]
        reden = extra_reden or voed.get("reden") or ""

        kcal_totaal = macro["kcal"] * gewicht_g / 100.0
        if (
            macro["kcal"] > 900
            or (kcal_totaal > 5000 and categorie != "Suiker/meel/olie")
            or (gewicht_g > 5000 and categorie != "Drinken")
        ):
            status = "gok"
            reden = "kcal/gewicht ongewoon"
        elif status == "ok" and gewicht_geschat:
            status = "gok"
            reden = "gewicht geschat"
        elif status == "ok" and nakijken:
            status = "gok"
            reden = extra_reden or "som klopt niet"

        opgeslagen.append(
            (
                bon_id, naam_voluit, aantal, gewicht_g, round(prijs, 2), categorie,
                macro["kcal"], macro["eiwit"], macro["kh"], macro["suiker"], macro["vet"], macro["vezel"], macro["zout"],
                voed["voedingsbron"], status, reden, str(voed.get("ean") or ""),
            )
        )

    duur_sec = round(time.time() - t0, 1)
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO regels (bon_id, naam, aantal, gewicht_g, prijs, categorie,
                                kcal, eiwit, kh, suiker, vet, vezel, zout,
                                voedingsbron, status, reden, ean)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            opgeslagen,
        )
        conn.execute(
            """
            UPDATE bonnen SET winkel = ?, datum = ?, totaal = ?, nakijken = ?,
                              status = 'klaar', verwerk_sec = ?, extra_json = ?
            WHERE id = ?
            """,
            (winkel, datum, totaal, nakijken, duur_sec, extra_json, bon_id),
        )
    ruim_uploads_op()


def _verwerk_bon(bon_id: int) -> None:
    t0 = time.time()
    with get_conn() as conn:
        bon = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not bon:
            return
        pad = bon["upload_pad"]
        conn.execute("UPDATE bonnen SET status = 'bezig', fout = '' WHERE id = ?", (bon_id,))
        hand_regels = [
            dict(r)
            for r in conn.execute("SELECT id, naam, prijs FROM regels WHERE bon_id = ? AND status = 'hand'", (bon_id,)).fetchall()
        ]

    with _STATUS_LOCK:
        _STATUS["bezig"] = True
        _STATUS["bon_id"] = bon_id
        _STATUS["bestand"] = os.path.basename(pad)

    ruw_tekst = tekst_uit_pdf(pad) if pad.lower().endswith(".pdf") else ocr(pad)
    winkel_meta, datum_meta, totaal_meta = haal_metadata(ruw_tekst)
    schone_tekst = herstel_prijzen(filter_betaalregels(ruw_tekst))
    uitkomst = _ollama_chat(PROMPT + "\n\nBON:\n" + schone_tekst, model=TEKST_MODEL, ctx=8192, keep_alive=0)

    winkel = winkel_meta or _detecteer_winkel(str(uitkomst.get("winkel") or ""), schone_tekst)
    datum = datum_meta or _detecteer_datum(str(uitkomst.get("datum") or ""), schone_tekst)
    totaal = _getal(uitkomst.get("totaal"))
    if totaal is None:
        totaal = totaal_meta

    regels_raw = [g for g in (uitkomst.get("regels") or []) if isinstance(g, dict)]
    som_alle = sum((_getal(g.get("bedrag")) or 0.0) for g in regels_raw)
    nakijken = 1 if (not winkel or not datum or totaal is None or abs(som_alle - totaal) > 0.05) else 0
    _sla_bonregels_op(bon_id, winkel, datum, totaal, nakijken, regels_raw, hand_regels, t0)


def _verwerk_bonfoto(bon_id: int) -> None:
    """Hybride bonfoto-route: OCR voor metadata -> qwen2.5vl:3b voor regels -> qwen3:4b voor classificatie."""
    t0 = time.time()
    with get_conn() as conn:
        bon = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not bon:
            return
        pad = bon["upload_pad"]
        conn.execute("UPDATE bonnen SET status = 'bezig', fout = '' WHERE id = ?", (bon_id,))
        hand_regels = [
            dict(r)
            for r in conn.execute("SELECT id, naam, prijs FROM regels WHERE bon_id = ? AND status = 'hand'", (bon_id,)).fetchall()
        ]

    with _STATUS_LOCK:
        _STATUS["bezig"] = True
        _STATUS["bon_id"] = bon_id
        _STATUS["bestand"] = os.path.basename(pad)

    ruw_ocr = ocr(pad)
    winkel_meta, datum_meta, totaal_meta = haal_metadata(ruw_ocr)

    stroken = _knip_stroken(pad)
    vrij_voor = wacht_op_geheugen(bon_id)
    with get_conn() as conn:
        conn.execute("UPDATE bonnen SET status = 'bezig' WHERE id = ?", (bon_id,))

    strook_lijsten: List[List[Dict[str, Any]]] = []
    strook_stats: List[Dict[str, Any]] = []
    fallback_ocr_blokken: List[str] = []
    twee_bonnen = False
    visie_winkel = ""

    for idx, im_s in enumerate(stroken):
        t_s = time.time()
        used_fallback = False
        regels_s: List[Dict[str, Any]] = []
        try:
            visie = _ollama_chat(
                VISIE_BON_PROMPT,
                model=VISIE_MODEL,
                afbeelding=_pil_b64(im_s),
                ctx=6144,
                keep_alive="2m",
                num_predict=1500,
            )
            if visie.get("twee_bonnen"):
                twee_bonnen = True
            if not visie_winkel and visie.get("winkel"):
                visie_winkel = str(visie.get("winkel") or "")
            regels_s = [g for g in (visie.get("regels") or []) if isinstance(g, dict) and g.get("naam")]
            strook_lijsten.append(regels_s)
        except Exception:
            used_fallback = True
            fallback_ocr_blokken.append(herstel_prijzen(filter_betaalregels(_ocr_pil(im_s))))
        strook_stats.append({
            "strook": idx + 1,
            "sec": round(time.time() - t_s, 1),
            "vrij_mb": vrij_mb(),
            "regels": len(regels_s),
            "ocr_fallback": used_fallback,
        })

    vrij_na = vrij_mb()
    ontlaad([VISIE_MODEL])

    samengevoegd = _voeg_stroken_samen(strook_lijsten)
    regels_tekst = "\n".join(
        f"{g.get('naam', '')}  {(_getal(g.get('bedrag')) or 0):.2f}".replace(".", ",")
        for g in samengevoegd
        if g.get("naam")
    )
    if fallback_ocr_blokken:
        regels_tekst = (regels_tekst + "\n" + "\n".join(fallback_ocr_blokken)).strip()
    schone_tekst = filter_betaalregels(regels_tekst) if regels_tekst else herstel_prijzen(filter_betaalregels(ruw_ocr))
    uitkomst = _ollama_chat(PROMPT + "\n\nBON:\n" + schone_tekst, model=TEKST_MODEL, ctx=8192, keep_alive=0)

    winkel = winkel_meta or _detecteer_winkel(str(visie_winkel or uitkomst.get("winkel") or ""), ruw_ocr)
    datum = datum_meta or _detecteer_datum(str(uitkomst.get("datum") or ""), ruw_ocr)
    datum_geschat = False
    if not datum:
        datum = _exif_datum(pad) or datetime.now().strftime("%Y-%m-%d")
        datum_geschat = True
    totaal = totaal_meta if totaal_meta is not None else _getal(uitkomst.get("totaal"))

    regels_raw = [g for g in (uitkomst.get("regels") or []) if isinstance(g, dict)]
    som_alle = sum((_getal(g.get("bedrag")) or 0.0) for g in regels_raw)
    nakijken = 1 if (twee_bonnen or datum_geschat or not winkel or not datum or totaal is None or abs(som_alle - totaal) > 0.05) else 0
    extra_reden = "mogelijk 2 bonnen op 1 foto" if twee_bonnen else ("datum geschat" if datum_geschat else "")
    mem_info = json.dumps({"vrij_voor_visie_mb": vrij_voor, "vrij_na_visie_mb": vrij_na, "stroken": strook_stats})
    _sla_bonregels_op(bon_id, winkel, datum, totaal, nakijken, regels_raw, hand_regels, t0, extra_reden=extra_reden, extra_json=mem_info)


def decodeer_barcode(pad: str) -> str:
    try:
        from pyzbar.pyzbar import decode
        res = decode(Image.open(pad))
        for item in res:
            code = item.data.decode("utf-8", errors="ignore").strip()
            if code.isdigit() and len(code) >= 8:
                return code
    except Exception:
        pass
    return ""


def haal_off_barcode(ean: str) -> Optional[Dict[str, Any]]:
    headers = {"User-Agent": "BonnenEnVoeding/0.3 (home-assistant-local; no-personal-data)"}
    url = f"https://world.openfoodfacts.org/api/v2/product/{ean}.json"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        if data.get("status") != 1 or not isinstance(data.get("product"), dict):
            return None
        p = data["product"]
        macro = _off_macro(p)
        if not macro:
            return None
        naam = (p.get("product_name_nl") or p.get("product_name") or f"Product {ean}").strip()
        qty = str(p.get("quantity") or p.get("product_quantity") or "")
        g, _ = bepaal_gewicht(qty, "", 1, "g", _getal(p.get("product_quantity")), None, "Snack")
        return {"naam": naam, "macro": macro, "gewicht_g": g, "ean": ean}
    except Exception:
        return None


def parse_etiket_tekst(tekst: str) -> Optional[Dict[str, Any]]:
    """Parse Nederlandse voedingswaardetabel per 100 g met 9-als-g correctie en kcal-controle."""
    s = tekst.lower().replace(",", ".")

    def vind_raw(pat: str) -> Optional[str]:
        m = re.search(pat, s)
        return m.group(1) if m else None

    kcal_s = vind_raw(r"(\d+(?:\.\d+)?)\s*kcal")
    if kcal_s is None:
        kcal_s = vind_raw(r"energie[^\d\n]{0,25}(\d+(?:\.\d+)?)")
    if kcal_s is None:
        return None
    kcal = float(kcal_s)

    veld_pats = {
        "vet": r"vet(?:ten)?[^\d\n]{0,20}(\d+(?:\.\d+)?)(?:\s*[g9]\b)?",
        "kh": r"koolhydrat(?:en)?[^\d\n]{0,20}(\d+(?:\.\d+)?)(?:\s*[g9]\b)?",
        "suiker": r"suiker(?:s)?[^\d\n]{0,20}(\d+(?:\.\d+)?)(?:\s*[g9]\b)?",
        "vezel": r"vezel(?:s)?[^\d\n]{0,20}(\d+(?:\.\d+)?)(?:\s*[g9]\b)?",
        "eiwit": r"eiwit(?:ten)?[^\d\n]{0,20}(\d+(?:\.\d+)?)(?:\s*[g9]\b)?",
        "zout": r"zout[^\d\n]{0,20}(\d+(?:\.\d+)?)(?:\s*[g9]\b)?",
    }
    raw_vals: Dict[str, Optional[str]] = {k: vind_raw(p) for k, p in veld_pats.items()}
    vals: Dict[str, Optional[float]] = {}
    verdacht: Dict[str, List[float]] = {}

    for k, rs in raw_vals.items():
        if rs is None:
            vals[k] = None
            continue
        v = float(rs)
        # Grens: per 100 g nooit > 100; eindigt geheel getal > 100 op 9 -> laatste 9 weg
        if v > 100 and "." not in rs and rs.endswith("9") and len(rs) > 1:
            v = float(rs[:-1])
            vals[k] = v
        else:
            vals[k] = v
            if "." not in rs and rs.endswith("9") and len(rs) > 1:
                verdacht[k] = [v, float(rs[:-1])]

    gevonden_macros = sum(1 for x in vals.values() if x is not None)
    if gevonden_macros < 1:
        return None

    def calc_kcal(d: Dict[str, Optional[float]]) -> float:
        return 4.0 * (d["kh"] or 0.0) + 4.0 * (d["eiwit"] or 0.0) + 9.0 * (d["vet"] or 0.0) + 2.0 * (d["vezel"] or 0.0)

    beste = dict(vals)
    beste_afw = abs(calc_kcal(beste) - kcal)
    if kcal > 0 and (beste_afw / kcal) > 0.15 and verdacht:
        sleutels = list(verdacht.keys())
        for combo in itertools.product(*(verdacht[k] for k in sleutels)):
            kand = dict(vals)
            for k, val in zip(sleutels, combo):
                kand[k] = val
            afw = abs(calc_kcal(kand) - kcal)
            if afw < beste_afw:
                beste_afw = afw
                beste = kand
        # Zout: als ruwe zoutwaarde > 10 en eindigt op 9 (bijv. 19 -> 1 g), kies variant zonder 9
        if "zout" in verdacht and (beste["zout"] or 0) > 10:
            beste["zout"] = verdacht["zout"][1]

    reden = ""
    status = "ok" if gevonden_macros >= 3 else "gok"
    if kcal > 0 and (abs(calc_kcal(beste) - kcal) / kcal) > 0.15:
        status = "gok"
        reden = "etiket controleren"

    return {
        "kcal": round(kcal, 1),
        "eiwit": round(beste["eiwit"] or 0.0, 1),
        "kh": round(beste["kh"] or 0.0, 1),
        "suiker": round(beste["suiker"] or 0.0, 1),
        "vet": round(beste["vet"] or 0.0, 1),
        "vezel": round(beste["vezel"] or 0.0, 1),
        "zout": round(beste["zout"] or 0.0, 2),
        "status": status,
        "reden": reden,
    }


def _verwerk_maaltijd(bon_id: int) -> None:
    t0 = time.time()
    with get_conn() as conn:
        bon = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not bon:
            return
        extra = json.loads(bon["extra_json"] or "{}")
        conn.execute("UPDATE bonnen SET status = 'bezig', fout = '' WHERE id = ?", (bon_id,))

    tekst = str(extra.get("tekst") or "").strip()
    portie = float(extra.get("portie") or 100.0)
    fotos = extra.get("fotos") or []

    with _STATUS_LOCK:
        _STATUS["bezig"] = True
        _STATUS["bon_id"] = bon_id
        _STATUS["bestand"] = "Maaltijd / snack"

    opgeslagen: List[Tuple[Any, ...]] = []
    mem_stats: Dict[str, Any] = {}

    # 1. Barcode en Etiket (gaan vóór schatting)
    for f in fotos:
        soort, pad = f.get("soort", ""), f.get("pad", "")
        if not pad or not os.path.isfile(pad):
            continue
        if soort == "Barcode":
            ean = decodeer_barcode(pad)
            hit = haal_off_barcode(ean) if ean else None
            if hit:
                m = hit["macro"]
                opgeslagen.append((
                    bon_id, hit["naam"], 1, hit["gewicht_g"], 0.0, _schat_categorie(hit["naam"]),
                    m["kcal"], m["eiwit"], m["kh"], m["suiker"], m["vet"], m["vezel"], m["zout"],
                    "OFF", "ok", "", portie, 1, 1, ean, pad,
                ))
        elif soort == "Etiket":
            tab = parse_etiket_tekst(ocr(pad, psm="6"))
            if tab:
                naam = tekst or "Product (etiket)"
                reden_et = tab.get("reden") or ("" if tab["status"] == "ok" else "etiket onvolledig")
                opgeslagen.append((
                    bon_id, naam, 1, 100.0, 0.0, _schat_categorie(naam),
                    tab["kcal"], tab["eiwit"], tab["kh"], tab["suiker"], tab["vet"], tab["vezel"], tab["zout"],
                    "etiket", tab["status"], reden_et, portie, 1, 1, "", pad,
                ))

    # 2. Eten / Menu foto's (visiemodel)
    eten_menu = [f for f in fotos if f.get("soort") in ("Eten", "Menu") and os.path.isfile(f.get("pad", ""))]
    visie_beschrijvingen: List[str] = []
    eerste_foto = next((f.get("pad", "") for f in fotos if f.get("pad")), "")
    if eten_menu and not opgeslagen:
        vrij_voor = wacht_op_geheugen(bon_id)
        with get_conn() as conn:
            conn.execute("UPDATE bonnen SET status = 'bezig' WHERE id = ?", (bon_id,))
        for f in eten_menu:
            hint = f"De gebruiker koos/schreef: {tekst}" if tekst else "Kies het eerste of duidelijkste gerecht."
            v = _ollama_chat(
                MAALTIJD_VISIE_PROMPT.format(menu_hint=hint),
                model=VISIE_MODEL,
                afbeelding=_afbeelding_b64(f["pad"]),
                ctx=4096,
                keep_alive=0,
            )
            for g in (v.get("gerechten") or []):
                if isinstance(g, dict) and g.get("naam"):
                    visie_beschrijvingen.append(f"{g['naam']} ({g.get('gewicht_g', 300)} g)")
        mem_stats = {"vrij_voor_visie_mb": vrij_voor, "vrij_na_visie_mb": vrij_mb()}
        ontlaad([VISIE_MODEL])

    # 3. Tekst of visie-beschrijving -> qwen3:4b -> NEVO
    gecombineerde_tekst = "; ".join(visie_beschrijvingen) if visie_beschrijvingen else tekst
    if gecombineerde_tekst and not opgeslagen:
        uit = _ollama_chat(MAALTIJD_TEKST_PROMPT.format(tekst=gecombineerde_tekst), model=TEKST_MODEL, ctx=4096, keep_alive=0)
        for g in (uit.get("regels") or []):
            if not isinstance(g, dict) or not g.get("naam_voluit"):
                continue
            naam = str(g["naam_voluit"]).strip()
            gen = str(g.get("generiek") or naam).strip()
            cat = str(g.get("categorie") or _schat_categorie(naam))
            gew = float(_getal(g.get("gewicht_g")) or 300.0)
            voed = zoek_voeding(naam, "Uit eten / snack", cat, generiek=gen)
            m = voed["macro"]
            opgeslagen.append((
                bon_id, naam, 1, gew, 0.0, cat,
                m["kcal"], m["eiwit"], m["kh"], m["suiker"], m["vet"], m["vezel"], m["zout"],
                voed["voedingsbron"], "gok", "maaltijd geschat", portie, 1, 1, "", eerste_foto,
            ))

    duur_sec = round(time.time() - t0, 1)
    with get_conn() as conn:
        if opgeslagen:
            conn.executemany(
                """
                INSERT INTO regels (bon_id, naam, aantal, gewicht_g, prijs, categorie,
                                    kcal, eiwit, kh, suiker, vet, vezel, zout,
                                    voedingsbron, status, reden, deel_pct, dagen, hand_toegevoegd, ean, foto_pad)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                opgeslagen,
            )
        conn.execute(
            "UPDATE bonnen SET status = 'klaar', verwerk_sec = ?, extra_json = ? WHERE id = ?",
            (duur_sec, json.dumps(mem_stats) if mem_stats else "", bon_id),
        )
