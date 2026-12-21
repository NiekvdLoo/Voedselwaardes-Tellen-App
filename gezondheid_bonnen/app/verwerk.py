"""Achtergrondwachtrij en verwerking van digitale bonnen, bonfoto's en maaltijden (fase 1b)."""
import base64
import io
import itertools
import json
import logging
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

from .db import categorie_norm, get_conn, norm_naam, ruim_uploads_op
from .duur import STUK_GEWICHT
from . import geheugen
from .voeding import _off_macro, off_meta, zoek_voeding

log = logging.getLogger("verwerk")

OLLAMA_URL = os.environ.get("BONNEN_OLLAMA", "http://76e18fb5-ollama:11434")
TEKST_MODEL = os.environ.get("BONNEN_MODEL", "qwen3:4b")
VISIE_MODEL = os.environ.get("BONNEN_VISIEMODEL", "qwen2.5vl:3b")
MIN_VRIJ_MB = 3500

PROMPT = """Je krijgt een Nederlandse kassabon (tekst). Haal ALLE artikelregels eruit, ook kortingen
(negatief bedrag), statiegeld en non-food. Geef alleen JSON in deze vorm:
{"winkel": "...", "datum": "JJJJ-MM-DD of leeg", "totaal": 12.34,
 "regels": [{"omschrijving": "zoals op de bon", "naam_voluit": "productnaam voluit in normaal Nederlands",
             "generiek": "algemene Nederlandse productnaam zoals NEVO (zonder merk/winkel/afkorting)",
             "merk": "merknaam, of Huismerk, of leeg",
             "subcategorie": "productgroep zonder merk, bijv. Melk, Kaas, Wortels, Hartige taart, Instant noedels, Eiwitpoeder",
             "aantal": 1, "eenheid": "g|ml|st", "inhoud": null, "gewicht_schatting_g": 250,
             "bedrag": 1.23, "voeding": true}]}
Regels:
- bedrag = het regelbedrag (bij "2 x 0,49" is het bedrag 0.98 en aantal 2); korting en statiegeld-inname negatief.
- voeding = false voor statiegeld, korting/actie, tassen, schoonmaak, verzorging en andere non-food; anders true.
- Een regel als "6 x 0,74 €" of "2x3,19" (alleen aantal en prijs, geen productnaam) hoort bij het product
  ernaast (aantal 6), en is NOOIT een eigen regel. omschrijving en naam_voluit bevatten altijd een productnaam met letters.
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
   {"omschrijving": "HV MELK 1L", "naam_voluit": "Halfvolle melk 1 liter", "generiek": "melk halfvolle", "subcategorie": "Melk", "aantal": 1, "eenheid": "ml", "inhoud": 1000, "gewicht_schatting_g": 1000, "bedrag": 1.19, "voeding": true}
2) "MLTS. CAESAR        3,99" ->
   {"omschrijving": "MLTS. CAESAR", "naam_voluit": "Maaltijdsalade caesar", "generiek": "maaltijdsalade caesar", "subcategorie": "Maaltijdsalade", "aantal": 1, "eenheid": "g", "inhoud": null, "gewicht_schatting_g": 350, "bedrag": 3.99, "voeding": true}
3) "SCHARREL 10ST       2,89" ->
   {"omschrijving": "SCHARREL 10ST", "naam_voluit": "Scharreleieren 10 stuks", "generiek": "ei kippen- gekookt/rauw", "subcategorie": "Eieren", "aantal": 10, "eenheid": "st", "inhoud": null, "gewicht_schatting_g": 600, "bedrag": 2.89, "voeding": true}"""

VISIE_BON_PROMPT = """Je krijgt een Nederlandse kassabon (afbeelding). Haal ALLE artikelregels eruit die echt op de bon staan, ook kortingen (negatief bedrag) en statiegeld.
Neem geen subtotaal, totaal, betaalregels, BTW, punten of zegels op.
Een regel met alleen een aantal en een prijs (bijv. "2 x 3,19" of "2x415") is GEEN artikel: tel hem bij het artikel
ernaast op (bedrag = aantal x stukprijs) en zet "aantal" bij dat artikel. "naam" bevat altijd letters.
Geef alleen JSON in deze vorm:
{"winkel": "...", "regels": [{"naam": "productnaam zoals op de bon", "aantal": 1, "bedrag": 1.23}], "twee_bonnen": false}
Zet "twee_bonnen": true alleen als er duidelijk twee losse bonnen naast elkaar op de foto staan."""

MAALTIJD_VISIE_PROMPT = """Bekijk deze foto van een maaltijd, snack of menukaart.
Beschrijf de gegeten gerechten/producten en schat de portie in gram per gerecht.
{menu_hint}
Geef alleen JSON:
{{"gerechten": [{{"naam": "Nederlandse naam", "gewicht_g": 350}}]}}"""

MAALTIJD_TEKST_PROMPT = """Zet deze maaltijd- of snackbeschrijving om in losse voedingsregels in het Nederlands.
Geef alleen JSON in deze vorm:
{{"regels": [{{"naam_voluit": "Wortels", "generiek": "wortel", "gewicht_g": 500, "categorie": "Groente/fruit"}},
{{"naam_voluit": "Komkommer", "generiek": "komkommer", "gewicht_g": 350, "categorie": "Groente/fruit"}}]}}
(dit voorbeeld hoort bij "zak wortels en een komkommer")
Regels:
- Elk los product of gerecht is een EIGEN regel. Zet nooit twee producten samen in één naam: "brood met kaas en een appel" wordt drie regels (Brood, Kaas, Appel).
- Een vast gerecht met één naam blijft één regel (bijv. "Pizza margherita", "Nasi goreng", "Tosti ham kaas").
- Een mix zoals "havermout met rozijnen en noten" of "yoghurt met muesli" wordt per onderdeel een regel (Havermout, Rozijnen, Noten).
- naam_voluit zonder hoeveelheid, maat of verpakking ("zak", "stuk", "een", "2", "eetlepels", "theelepel", "handje", "schep").
  Reken de hoeveelheid om naar gewicht_g: 1 eetlepel ≈ 15 g (havermout/muesli ≈ 10 g), 1 theelepel ≈ 5 g, handje noten ≈ 25 g.
- Kies realistische portiegewichten in gram voor de genoemde hoeveelheid (bijv. blikje cola = 330, pizza = 450, bord spaghetti = 400, zak wortels = 500, komkommer = 350, appel = 180).
- categorie is één van: Maaltijd, Snack, Drinken, Brood, Zuivel, Vlees, Vis, Groente/fruit, Droog.
Beschrijving: {tekst}"""

_MAALTIJD_SPLITS = re.compile(r"\s*(?:,|;|\+|&|\ben\b|\bplus\b|\bmet\b)\s*", re.IGNORECASE)
_HOEVEELHEID = re.compile(
    r"^(?:\d+(?:[.,]\d+)?\s*(?:x|g|gram|kg|ml|l|stuks?)?|een|één|twee|drie|vier|paar|half|halve|"
    r"zak(?:je)?|stuk(?:je|s)?|bak(?:je)?|blik(?:je)?|pak(?:je)?|plak(?:je|ken)?|snee|sneetjes?|bord(?:je)?|kom(?:metje)?|glas|"
    r"flesje|fles|beker|schaal(?:tje)?|portie|eetlepels?|el|theelepels?|tl|lepels?|handje|handvol|schep(?:je|pen)?|"
    r"klont(?:je)?|scheut(?:je)?|snuf(?:je)?|beetje|wat|bakje|potje|reep|repen|stukje)\s+",
    re.IGNORECASE,
)


def _kale_naam(deel: str) -> str:
    """'een zak wortels' -> 'wortels'."""
    d = deel.strip(" .")
    for _ in range(3):
        nieuw = _HOEVEELHEID.sub("", d)
        if nieuw == d:
            break
        d = nieuw
    return d.strip()


def _splits_maaltijdregels(regels: List[Any]) -> List[Dict[str, Any]]:
    """Vangnet: noemt de AI toch meerdere producten in één naam ('Zak wortels en een komkommer',
    'Gebakken rijst met satésaus en boontjes'), splits die dan, en haal hoeveelheden ('eetlepels') uit de naam.
    Vaste combinaties horen in een vaste maaltijd (sjabloon), die wordt eerder in de verwerking al herkend."""
    uit: List[Dict[str, Any]] = []
    for g in regels:
        if not isinstance(g, dict) or not g.get("naam_voluit"):
            continue
        naam = str(g["naam_voluit"]).strip()
        delen = [d for d in (_kale_naam(x) for x in _MAALTIJD_SPLITS.split(naam)) if len(d) >= 2]
        if len(delen) < 2:
            kaal = _kale_naam(naam)
            if kaal and kaal.lower() != naam.lower() and _letters(kaal) >= 2:
                g = {**g, "naam_voluit": kaal[:1].upper() + kaal[1:]}
                gen = str(g.get("generiek") or "")
                if gen:
                    g["generiek"] = _kale_naam(gen) or gen
            uit.append(g)
            continue
        totaal = float(_getal(g.get("gewicht_g")) or 0)
        for d in delen:
            dl = d.lower()
            stuk = next((gram for sleutel, gram in STUK_GEWICHT.items() if re.search(rf"\b{sleutel}", dl)), None)
            uit.append({
                "naam_voluit": d[:1].upper() + d[1:],
                "generiek": dl,
                # gewicht: bekend stukgewicht, anders het geschatte totaal eerlijk verdelen (blijft een gok om na te kijken)
                "gewicht_g": stuk or (round(totaal / len(delen)) if totaal else None),
                "categorie": _schat_categorie(d),
            })
    return uit



# ---- Getypte maaltijd eerst splitsen (zonder taalmodel, direct antwoord) ----------------------
_WOORD_GETAL = {"een": 1, "één": 1, "1": 1, "twee": 2, "drie": 3, "vier": 4, "vijf": 5, "zes": 6,
                "half": 0.5, "halve": 0.5, "anderhalf": 1.5, "paar": 2}
# gram per eenheid; None = per stuk (gewicht uit het geheugen of de stuklijst)
_EENHEID_GRAM = {
    "g": 1, "gr": 1, "gram": 1, "kg": 1000, "ml": 1, "cl": 10, "l": 1000, "liter": 1000,
    "eetlepel": 15, "eetlepels": 15, "el": 15, "theelepel": 5, "theelepels": 5, "tl": 5,
    "lepel": 15, "lepels": 15, "schep": 15, "schepje": 10, "scheppen": 15,
    "handje": 25, "handvol": 25, "snee": 35, "sneetje": 35, "sneetjes": 35, "plak": 20, "plakje": 15,
    "plakken": 20, "plakjes": 15, "glas": 200, "glazen": 200, "beker": 250, "bekers": 250, "kop": 150,
    "kopje": 150, "kom": 250, "kommetje": 200, "bord": 400, "bordje": 300, "blik": 400, "blikje": 330,
    "blikjes": 330, "flesje": 330, "fles": 500, "bakje": 150, "schaaltje": 150, "portie": None,
    "stuk": None, "stuks": None, "stukje": None, "stukjes": None, "reep": None, "repen": None,
    "zak": None, "zakje": None,
}
_EXTRA_STUK = {"boterham": 35, "snee": 35, "cracker": 10, "beschuit": 10, "rijstwafel": 8, "pistolet": 60,
               "croissant": 60, "kiwi": 75, "mandarijn": 70, "peer": 170, "sinaasappel": 180, "tomaat": 90,
               "koek": 15, "biscuit": 8, "stroopwafel": 30, "mueslireep": 25, "eitje": 60, "eieren": 60}
# gewone portie als je geen hoeveelheid noemt (blijft "geschat")
_STANDAARD_PORTIE = {"kaas": 20, "pindakaas": 15, "jam": 15, "hagelslag": 15, "ham": 15, "boter": 5,
                     "smeerkaas": 15, "hummus": 30, "mayonaise": 15, "ketchup": 15, "saus": 30, "satésaus": 40,
                     "havermout": 40, "muesli": 45, "granola": 45, "cruesli": 45, "yoghurt": 150, "kwark": 150,
                     "vla": 150, "melk": 200, "sap": 200, "koffie": 150, "thee": 200, "cola": 330, "bier": 300,
                     "rijst": 200, "pasta": 250, "spaghetti": 400, "aardappel": 200, "friet": 150, "patat": 150,
                     "pizza": 450, "noten": 25, "pinda": 25, "chips": 50, "rozijnen": 20, "brood": 35,
                     "soep": 250, "salade": 150, "groente": 150, "boontjes": 150, "kip": 120, "vlees": 120,
                     "gehakt": 100, "vis": 120, "zalm": 120, "ei": 60, "eieren": 120}
_VULWOORDEN = re.compile(r"\s+(?:helemaal\s+)?(?:op|gegeten|gedronken|opgegeten)\s*$", re.I)
_GETAL = r"(\d+(?:[.,]\d+)?|een|één|twee|drie|vier|vijf|zes|half|halve|anderhalf|paar)"
_EENH = "|".join(sorted((re.escape(k) for k in _EENHEID_GRAM), key=len, reverse=True))
_VOOR = re.compile(rf"^\s*{_GETAL}?\s*(?:({_EENH})\b\.?)?\s*", re.I)
_ACHTER = re.compile(rf"\s+(\d+(?:[.,]\d+)?)\s*({_EENH})\.?\s*$", re.I)


def _stukgewicht(naam: str) -> Optional[float]:
    nl = naam.lower()
    for tabel in (_EXTRA_STUK, STUK_GEWICHT):
        for sleutel, gram in tabel.items():
            if re.search(rf"\b{sleutel}", nl):
                return float(gram)
    return None


def _standaard_portie(naam: str) -> Optional[float]:
    nl = naam.lower()
    for sleutel, gram in sorted(_STANDAARD_PORTIE.items(), key=lambda x: -len(x[0])):
        if re.search(rf"\b{sleutel}", nl):
            return float(gram)
    return None


def _lees_onderdeel(deel: str, tekst: str) -> Optional[Dict[str, Any]]:
    """'2 eetlepels rozijnen' -> naam Rozijnen, 30 g, jouw hoeveelheid. Zonder hoeveelheid: geschat."""
    d = _VULWOORDEN.sub("", deel.strip(" ."))
    if _letters(d) < 2:
        return None
    getal: Optional[float] = None
    eenheid = ""
    m = _ACHTER.search(d)
    if m:
        getal, eenheid = _getal(m.group(1)), m.group(2).lower()
        d = d[: m.start()]
    else:
        m = _VOOR.match(d)
        if m and (m.group(1) or m.group(2)):
            g_txt = (m.group(1) or "").lower()
            getal = float(_WOORD_GETAL.get(g_txt, 0) or _getal(g_txt) or 0) or (1.0 if m.group(2) else None)
            eenheid = (m.group(2) or "").lower()
            d = d[m.end():]
    naam = _kale_naam(d).strip(" .")
    if _letters(naam) < 2:
        return None
    naam = naam[:1].upper() + naam[1:]
    hoeveelheid = ""
    if getal:
        hoeveelheid = f"{getal:g} {eenheid}".strip() if eenheid else f"{getal:g} stuk".replace(".", ",")
    gevonden = geheugen.vind_voor_maaltijd(naam, naam.lower(), tekst)
    p = gevonden[0] if gevonden else None
    per_stuk = float((p or {}).get("portie_g") or 0) or _stukgewicht(naam)
    if getal is not None:
        g_per = _EENHEID_GRAM.get(eenheid) if eenheid else None
        if eenheid in ("eetlepel", "eetlepels", "el", "lepel", "lepels") and re.search(r"havermout|muesli|granola|cruesli", naam, re.I):
            g_per = 10
        if g_per is not None:
            return {"naam": naam, "gram": round(getal * g_per), "geschat": False, "hoeveelheid": hoeveelheid,
                    "product_id": p["id"] if p else None}
        if per_stuk:
            return {"naam": naam, "gram": round(getal * per_stuk), "geschat": False, "hoeveelheid": hoeveelheid,
                    "product_id": p["id"] if p else None}
        return {"naam": naam, "gram": round(getal * 100), "geschat": True, "hoeveelheid": hoeveelheid,
                "product_id": p["id"] if p else None}
    portie = float((p or {}).get("portie_g") or 0) or _standaard_portie(naam) or _stukgewicht(naam) or 100
    return {"naam": naam, "gram": round(portie), "geschat": True, "hoeveelheid": "",
            "product_id": p["id"] if p else None}


def splits_maaltijdtekst(tekst: str) -> Dict[str, Any]:
    """Voorbeeld voor de gebruiker: losse onderdelen met gram, nog niets opgeslagen."""
    tekst = (tekst or "").strip()
    if not tekst:
        return {"onderdelen": [], "vaste_maaltijd": ""}
    sj = geheugen.sjabloon_voor_tekst(tekst)
    if sj:
        uit = []
        for o in sj["onderdelen"]:
            p = geheugen.product(o["product_id"])
            if p:
                uit.append({"naam": p["naam"], "gram": round(float(o["gram"])), "geschat": False,
                            "hoeveelheid": "vaste maaltijd", "product_id": p["id"]})
        if uit:
            return {"onderdelen": uit, "vaste_maaltijd": sj["naam"]}
    delen = [x for x in _MAALTIJD_SPLITS.split(tekst) if x and x.strip()]
    uit = [o for o in (_lees_onderdeel(x, tekst) for x in delen) if o]
    return {"onderdelen": uit, "vaste_maaltijd": ""}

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


_GEEN_EINDTOTAAL = re.compile(r"subtotaal|btw|korting|voordeel|bespaard|besparing|punten|zegels|excl", re.I)


def _detecteer_totaal(tekst: str) -> Optional[float]:
    """Het bedrag dat je betaalde. Voorkeur: 'Totaal (incl. BTW)' of 'Te betalen'; nooit het BTW-totaal,
    de korting of het subtotaal (0.5.20: Jumbo-bon gaf eerst het bedrag zonder btw)."""
    voorkeur: List[float] = []
    gewoon: List[float] = []
    for regel in tekst.splitlines():
        if not re.search(r"\b(totaal|te\s+betalen)\b", regel, re.I):
            continue
        incl = re.search(r"incl|te\s+betalen", regel, re.I)
        if _GEEN_EINDTOTAAL.search(re.sub(r"incl\.?\s*btw", "", regel, flags=re.I)):
            continue
        m = re.search(r"(\d+[.,]\d{2})\s*[€a-zA-Z]*\s*$", regel)
        val = _getal(m.group(1)) if m else None
        if val is not None:
            (voorkeur if incl else gewoon).append(val)
    if voorkeur:
        return voorkeur[0]
    return gewoon[0] if gewoon else None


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
    timeout: int = 900,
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
            with urllib.request.urlopen(req, timeout=timeout) as r:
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


def _basis_categorie(p: Dict[str, Any]) -> str:
    if p.get("niveau") == "basis":
        return p.get("categorie") or "Droog"
    b = geheugen.product(p.get("basis_id"))
    return (b or p).get("categorie") or "Droog"


def _regel_uit_geheugen(
    p: Dict[str, Any], g: Dict[str, Any], winkel: str, prijs: float, herkomst: str, reden_fuzzy: str = ""
) -> Dict[str, Any]:
    """Bekend product: waarden uit het geheugen, aantal uit de bon of via de eenheidsprijs."""
    aantal = int(_getal(g.get("aantal")) or 0)
    ref0 = geheugen.eenheidsprijs(p["id"], winkel)
    namen = " ".join(str(x or "") for x in (g.get("omschrijving"), g.get("naam_voluit"), p.get("naam")))
    m_st = re.search(r"\b(\d{1,2})\s*(?:st|stk|stuks?)\b", namen, re.I)
    stuks = int(m_st.group(1)) if m_st else 0
    per_stuk_geleerd = False
    if stuks > 1 and ref0 and prijs > 0 and prijs / ref0 >= 0.75 * stuks:
        # eerder geleerd als prijs per ei i.p.v. per doos: omrekenen naar de doos
        ref0, per_stuk_geleerd = ref0 * stuks, True
    if stuks > 1 and aantal == stuks:
        # "Scharrel M/L 12st": 12 is de inhoud van één doos, niet het aantal dozen (0.5.21)
        aantal = int(round(prijs / ref0)) if ref0 and prijs > 0 else 1
    if aantal <= 0:
        aantal = int(round(prijs / ref0)) if ref0 and prijs > 0 else 1
    aantal = max(1, min(50, aantal))
    categorie = _basis_categorie(p)
    gewicht_g = float(p.get("gewicht_g") or 0) * aantal
    geschat = False
    if gewicht_g <= 0:
        naam = str(g.get("naam_voluit") or p["naam"])
        gewicht_g, geschat = bepaal_gewicht(naam, str(g.get("generiek") or ""), aantal,
                                            str(g.get("eenheid") or "").lower(), _getal(g.get("inhoud")),
                                            _getal(g.get("gewicht_schatting_g")), categorie)
    zeker = geheugen.BRON_RANG.get(p.get("bron") or "", 0) >= geheugen.BRON_RANG["nevo"]
    status, reden = "ok", ""
    # prijscheck: wijkt de stukprijs meer dan 20 % af van ALLE recente prijzen, dan is het misschien een ander pak
    eerder = geheugen.recente_prijzen(p["id"], winkel)
    if per_stuk_geleerd:
        eerder = [x * stuks if x * stuks <= 2 * ref0 else x for x in eerder]
    stukprijs = prijs / aantal if prijs > 0 else 0.0
    if herkomst == "geheugen_fuzzy":
        status, reden = "gok", reden_fuzzy
    elif eerder and stukprijs and all(abs(stukprijs - x) / x > 0.20 for x in eerder):
        euro = lambda x: f"€{x:.2f}".replace(".", ",")
        status, reden = "gok", f"prijs wijkt af ({euro(stukprijs)} i.p.v. {euro(eerder[0])}), andere verpakking?"
    elif not zeker:
        status, reden = "gok", "voorlopig: schatting lokale AI, nog niet bevestigd"
    elif geschat:
        status, reden = "gok", "gewicht geschat"
    return {
        "product_id": p["id"], "naam": p["naam"], "aantal": aantal, "gewicht_g": round(gewicht_g, 1),
        "categorie": categorie, "macro": {k: float(p.get(k) or 0) for k in geheugen.MACRO_KEYS},
        "voedingsbron": geheugen.BRON_LABEL.get(p.get("bron") or "", "geheugen"), "status": status,
        "reden": reden, "ean": p.get("ean") or "", "herkomst": herkomst,
    }


_ALLEEN_AANTAL = re.compile(
    r"^\s*(\d{1,2})\s*[xX×*]{1,2}\s*(?:€\s*)?(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|eur|[A-Za-z])?\s*$"
)


GELIJKWAARDIG_PROMPT = """Product van een kassabon: "{naam}" (productgroep: {groep}).
Het staat niet in de voedingstabel. Kies uit deze lijst het product dat qua soort en voedingswaarde
het meest gelijkwaardig is. Kies 0 als geen enkel product er echt op lijkt.
{lijst}
Geef alleen JSON: {{"keuze": nummer}}"""


def _kies_gelijkwaardig(naam: str, generiek: str, productgroep: str, categorie: str) -> Optional[Dict[str, Any]]:
    """Lokale AI kiest een gelijkwaardig NEVO-product uit een korte lijst (geen vrije schatting)."""
    from .voeding import nevo_kandidaten

    kandidaten = nevo_kandidaten([generiek, naam, productgroep], categorie=categorie, n=12)
    if not kandidaten:
        return None
    lijst = "\n".join(f"{i}. {k[0]}" for i, k in enumerate(kandidaten, 1))
    uit = _ollama_chat(
        GELIJKWAARDIG_PROMPT.format(naam=generiek or naam, groep=productgroep or "onbekend", lijst=lijst),
        model=TEKST_MODEL, ctx=2048, keep_alive="30s", num_predict=30, timeout=180,
    )
    keuze = int(_getal(uit.get("keuze")) or 0)
    if not 1 <= keuze <= len(kandidaten):
        return None
    nevo_naam, _groep, macro = kandidaten[keuze - 1]
    log.info("gelijkwaardig product voor %s: %s", naam, nevo_naam)
    return {"macro": dict(macro), "voedingsbron": "gelijkwaardig", "status": "gok",
            "reden": f"gelijkwaardig product: {nevo_naam} (NEVO), wacht op controle"}


def _uit_productgroep(basisnaam: str, productgroep: str, categorie: str) -> Optional[Dict[str, Any]]:
    hit = geheugen.waarden_uit_productgroep(basisnaam, productgroep, categorie)
    if not hit:
        return None
    n = hit["aantal"]
    return {"macro": hit["macro"], "voedingsbron": "productgroep", "status": "gok",
            "reden": f"gelijkwaardig: productgroep {hit['label']} ({n} gecontroleerd product{'en' if n != 1 else ''}), "
                     "wacht op controle"}


def _letters(tekst: str) -> int:
    """Aantal echte letters; de x van '2x' telt niet mee ('2xX2,19 P' heeft er 1)."""
    return len(re.sub(r"[^A-Za-zÀ-ÿ]|[xX×]", "", tekst or ""))


def _voeg_aantalregels_samen(regels: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Regels als '2x3,19' of '2 x 415' zijn geen artikel maar 'aantal x stukprijs' van het artikel ernaast.
    Koppel ze aan dat artikel (eerst het artikel waarvan het bedrag klopt, anders het volgende, anders het vorige).
    Een regel zonder letters wordt nooit een product."""
    regels = [dict(g) for g in regels if isinstance(g, dict)]
    naam = lambda g: str(g.get("omschrijving") or g.get("naam_voluit") or g.get("naam") or "")
    uit: List[Dict[str, Any]] = []
    i = 0
    while i < len(regels):
        g = regels[i]
        n = naam(g)
        if _letters(n) >= 2:
            uit.append(g)
            i += 1
            continue
        m = _ALLEEN_AANTAL.match(n)
        if m:
            aantal = int(m.group(1))
            ruw = m.group(2)
            stuk = float(ruw.replace(",", ".")) if ("," in ruw or "." in ruw) else int(ruw) / 100.0
            totaal = round(aantal * stuk, 2)
            vorige = uit[-1] if uit else None
            volgende = regels[i + 1] if i + 1 < len(regels) and _letters(naam(regels[i + 1])) >= 2 else None
            klopt = lambda x: x is not None and abs((_getal(x.get("bedrag")) or 0) - totaal) < 0.02
            zonder_bedrag = lambda x: x is not None and not (_getal(x.get("bedrag")) or 0)
            # Jumbo/AH: eerst de naam (zonder bedrag), op de regel eronder "2 X 3,19  6,38" -> hoort bij de vorige
            doel = (vorige if klopt(vorige) else volgende if klopt(volgende)
                    else vorige if zonder_bedrag(vorige) else (volgende or vorige))
            if doel is not None:
                doel["aantal"] = aantal
                if not (_getal(doel.get("bedrag")) or 0):
                    doel["bedrag"] = totaal
                elif not klopt(doel) and abs((_getal(doel.get("bedrag")) or 0) - stuk) < 0.02:
                    doel["bedrag"] = totaal  # het artikel had alleen de stukprijs
        # regel zonder letters (aantal/prijs, ruis): nooit als product opslaan
        i += 1
    return uit


def _bouw_regels(
    bon_id: int,
    winkel: str,
    nakijken: int,
    regels_raw: List[Dict[str, Any]],
    hand_regels: List[Dict[str, Any]],
    extra_reden: str = "",
    forceer_voeding: bool = False,
) -> Tuple[List[Tuple[Any, ...]], List[Tuple[int, float]], List[Dict[str, Any]]]:
    """Bonregels -> rijen voor de tabel regels. Wat niet meetelt komt met de reden in `overgeslagen`,
    zodat Niek het onder de bon ziet en met "Telt wel mee" kan terugzetten."""
    opgeslagen: List[Tuple[Any, ...]] = []
    aankopen: List[Tuple[int, float]] = []
    overgeslagen: List[Dict[str, Any]] = []
    for g in regels_raw:
        omschr = str(g.get("omschrijving") or "").strip()
        naam_voluit = str(g.get("naam_voluit") or omschr).strip()
        generiek = str(g.get("generiek") or "").strip()
        gecombineerd = f"{omschr} {naam_voluit} {generiek}"
        prijs = _getal(g.get("bedrag")) or 0.0
        naam_bon = omschr or naam_voluit

        def sla_over(reden: str, kan_meetellen: bool = True) -> None:
            bewaar = {k: g.get(k) for k in ("omschrijving", "naam_voluit", "generiek", "bedrag", "aantal", "eenheid",
                                            "inhoud", "gewicht_schatting_g", "merk", "ean") if g.get(k) not in (None, "")}
            overgeslagen.append({"naam": naam_bon, "bedrag": round(prijs, 2), "reden": reden,
                                 "kan_meetellen": kan_meetellen, "regel": bewaar})

        if not forceer_voeding:
            if prijs < 0:
                sla_over("korting of negatief bedrag", kan_meetellen=False)
                continue
            if geheugen.is_nonfood(winkel, naam_bon):
                sla_over("eerder onthouden als geen voeding")
                continue
            if NONFOOD.search(gecombineerd):
                # zeker geen eten (statiegeld, tas, drogisterij ...): onthouden voor volgende bonnen
                geheugen.leer_nonfood(winkel, naam_bon)
                sla_over("geen voeding (statiegeld, tas, drogisterij of korting)")
                continue
            if not bool(g.get("voeding", True)):
                # alleen het oordeel van de lokale AI: niet onthouden, kan een vergissing zijn
                sla_over("geen voeding volgens de lokale AI")
                continue
            if any(
                abs(prijs - (h["prijs"] or 0.0)) < 0.02
                or fuzz.token_set_ratio(norm_naam(naam_voluit), norm_naam(h["naam"])) >= 80
                or (generiek and fuzz.token_set_ratio(norm_naam(generiek), norm_naam(h["naam"])) >= 80)
                for h in hand_regels
            ):
                sla_over("lijkt al op een regel die je zelf toevoegde")
                continue

        bonnaam = omschr or naam_voluit
        r: Optional[Dict[str, Any]] = None
        p = geheugen.zoek_bonnaam(winkel, omschr, naam_voluit)
        if p:
            r = _regel_uit_geheugen(p, g, winkel, prijs, "geheugen")
            if omschr and p.get("niveau") == "variant":
                geheugen.koppel_bonnaam(p["id"], winkel, omschr)  # de echte bonnaam ook onthouden
        else:
            fz = geheugen.zoek_bonnaam_fuzzy(winkel, bonnaam, ean=str(g.get("ean") or ""))
            if fz:
                p, score, zeker = fz
                if zeker:
                    # 0.5.33: duidelijk dezelfde bonregel (of dezelfde EAN): gewoon uit het geheugen, en onthouden
                    r = _regel_uit_geheugen(p, g, winkel, prijs, "geheugen")
                    if p.get("niveau") == "variant":
                        geheugen.koppel_bonnaam(p["id"], winkel, bonnaam)
                else:
                    r = _regel_uit_geheugen(p, g, winkel, prijs, "geheugen_fuzzy",
                                            f"lijkt op {p['naam']} ({round(score * 100)}%), klopt dat?")

        if r is None:
            aantal = int(_getal(g.get("aantal")) or 1)
            eenheid = str(g.get("eenheid") or "").strip().lower()
            categorie = _schat_categorie(f"{naam_voluit} {generiek}")
            gewicht_g, gewicht_geschat = bepaal_gewicht(
                naam_voluit, generiek, aantal, eenheid, _getal(g.get("inhoud")), _getal(g.get("gewicht_schatting_g")), categorie
            )
            productgroep = str(g.get("subcategorie") or "").strip()
            basisnaam = str(g.get("basisnaam") or "").strip() or geheugen.basisnaam_van(generiek or naam_voluit)
            voed = zoek_voeding(
                naam_voluit, winkel, categorie, generiek=generiek, bonnaam=bonnaam,
                productgroep_fn=lambda: _uit_productgroep(basisnaam, productgroep, categorie),
                gelijkwaardig_fn=lambda: _kies_gelijkwaardig(naam_voluit, generiek, productgroep, categorie),
            )
            macro = voed["macro"]
            status = voed["status"]
            reden = voed.get("reden") or ""
            off = voed.get("off") if status == "ok" else None
            g_leer = g
            if off:
                # echt product gevonden: officiele naam en inhoud van de verpakking gebruiken
                naam_voluit = off["naam"]
                g_leer = {**g, "naam_voluit": off["naam"], "merk": off.get("merk") or g.get("merk") or ""}
                if gewicht_geschat and off.get("gewicht_g"):
                    gewicht_g, gewicht_geschat = float(off["gewicht_g"]) * aantal, False
            if status == "ok" and gewicht_geschat:
                status, reden = "gok", "gewicht geschat"
            variant = geheugen.leer_nieuw_uit_bon(g_leer, winkel, categorie, gewicht_g, aantal, macro,
                                                  voed["voedingsbron"], ean=str(voed.get("ean") or ""))
            if off and off.get("url"):
                geheugen.zet_bron_url(variant["id"], off["url"])
            if off:
                geheugen.zet_off_info(variant["id"], str(off.get("ean") or ""), off.get("meta"))
            r = {
                "product_id": variant["id"], "naam": naam_voluit, "aantal": aantal, "gewicht_g": gewicht_g,
                "categorie": categorie, "macro": macro, "voedingsbron": voed["voedingsbron"], "status": status,
                "reden": reden, "ean": str(voed.get("ean") or ""), "herkomst": "nieuw",
            }

        macro = r["macro"]
        status, reden = r["status"], extra_reden or r["reden"]
        kcal_totaal = macro["kcal"] * r["gewicht_g"] / 100.0
        if (
            macro["kcal"] > 900
            or (kcal_totaal > 5000 and r["categorie"] != "Suiker/meel/olie")
            or (r["gewicht_g"] > 5000 and r["categorie"] != "Drinken")
        ):
            status, reden = "gok", "kcal/gewicht ongewoon"
        elif status == "ok" and nakijken:
            status, reden = "gok", extra_reden or "som klopt niet"

        aankopen.append((r["product_id"], prijs / max(1, r["aantal"])))
        opgeslagen.append(
            (
                bon_id, r["naam"], r["aantal"], r["gewicht_g"], round(prijs, 2), r["categorie"],
                macro["kcal"], macro["eiwit"], macro["kh"], macro["suiker"], macro["vet"],
                float(macro.get("verzadigd") or 0), macro["vezel"], macro["zout"],
                r["voedingsbron"], status, reden, r["ean"], r["product_id"], r["herkomst"], bonnaam,
            )
        )

    return opgeslagen, aankopen, overgeslagen


def voeg_bonregel_toe(bon_id: int, g: Dict[str, Any]) -> Dict[str, Any]:
    """Een overgeslagen (of vergeten) regel alsnog meetellen. De app vergeet hem als "geen voeding"."""
    with get_conn() as conn:
        bon = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
    if not bon:
        raise ValueError("bon bestaat niet")
    bon = dict(bon)
    g = {k: v for k, v in (g or {}).items()}
    naam = str(g.get("omschrijving") or g.get("naam_voluit") or "").strip()
    if _letters(naam) < 2:
        raise ValueError("regel zonder naam")
    g.setdefault("voeding", True)
    geheugen.vergeet_nonfood(bon["winkel"], naam)
    opgeslagen, aankopen, _ = _bouw_regels(bon_id, bon["winkel"], 0, [g], [], forceer_voeding=True)
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO regels (bon_id, naam, aantal, gewicht_g, prijs, categorie,
                                kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout,
                                voedingsbron, status, reden, ean, product_id, herkomst, bonnaam)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            opgeslagen,
        )
        rid = conn.execute("SELECT max(id) FROM regels WHERE bon_id = ?", (bon_id,)).fetchone()[0]
    for pid, eenheid_prijs in aankopen:
        geheugen.registreer_aankoop(pid, bon["winkel"], eenheid_prijs, bon["datum"])
    return {"regel_id": rid, "naam": opgeslagen[0][1] if opgeslagen else naam}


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
    """Eerst het productgeheugen (exact, dan bijna gelijk); alleen onbekende regels via NEVO/OFF + leren."""
    regels_raw = _voeg_aantalregels_samen(regels_raw)
    # controle: tellen alle regels (ook korting, statiegeld en non-food) op tot het totaal? Zo niet, dan mist er iets
    som_regels = round(sum((_getal(g.get("bedrag")) or 0.0) for g in regels_raw), 2)
    verschil = round(totaal - som_regels, 2) if totaal is not None else None
    if verschil is not None and abs(verschil) > 0.10:
        nakijken = 1
    opgeslagen, aankopen, overgeslagen = _bouw_regels(bon_id, winkel, nakijken, regels_raw, hand_regels, extra_reden)
    try:
        extra = json.loads(extra_json) if extra_json else {}
        if not isinstance(extra, dict):
            extra = {"info": extra}
    except ValueError:
        extra = {"info": extra_json}
    extra["niet_meegeteld"] = overgeslagen
    extra["som_regels"] = som_regels
    if verschil is not None and abs(verschil) > 0.10:
        extra["verschil"] = verschil  # positief: er mist een product van ongeveer dit bedrag
    extra_json = json.dumps(extra, ensure_ascii=False)

    duur_sec = round(time.time() - t0, 1)
    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO regels (bon_id, naam, aantal, gewicht_g, prijs, categorie,
                                kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout,
                                voedingsbron, status, reden, ean, product_id, herkomst, bonnaam)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    for pid, eenheid_prijs in aankopen:
        geheugen.registreer_aankoop(pid, winkel, eenheid_prijs, datum)
    ruim_uploads_op()


ARTIKEL_REGEL = re.compile(r"^\s*(?P<naam>.*?[A-Za-z].*?)\s+(?P<bedrag>-?\d{1,4}[.,]\d{2})\s*[A-Z€]?\s*$")
AANTAL_REGEL = re.compile(r"\d+\s*[xX×]\s*\d")
NIET_ARTIKEL = re.compile(r"\b(sub)?totaal\b|te betalen|btw|bonuskaart|pinnen|betaald|wisselgeld|zegels?|punten", re.I)


def probeer_zonder_llm(tekst: str, winkel: str, totaal: Optional[float]) -> Optional[List[Dict[str, Any]]]:
    """Alle regels al bekend (product of non-food) en de som klopt -> geen taalmodel nodig.

    Stopt bij twijfel: aantal-regels ("2 x 0,49"), onbekende regels of een som die niet klopt.
    """
    if not winkel or totaal is None:
        return None
    regels: List[Dict[str, Any]] = []
    for lijn in tekst.splitlines():
        lijn = lijn.strip()
        if not lijn or NIET_ARTIKEL.search(lijn):
            continue
        if AANTAL_REGEL.search(lijn):
            return None
        m = ARTIKEL_REGEL.match(lijn)
        if not m:
            continue
        naam = m.group("naam").strip()
        bedrag = _getal(m.group("bedrag"))
        if bedrag is None:
            return None
        if bedrag < 0 or geheugen.is_nonfood(winkel, naam):
            regels.append({"omschrijving": naam, "naam_voluit": naam, "bedrag": bedrag, "voeding": False})
            continue
        if not geheugen.zoek_bonnaam(winkel, naam):
            return None
        regels.append({"omschrijving": naam, "naam_voluit": naam, "bedrag": bedrag, "voeding": True})
    if not regels or abs(sum(r["bedrag"] for r in regels) - totaal) > 0.05:
        return None
    return regels


BEKEND_PROMPT_EXTRA = (
    "\n\nLET OP: {n} artikelregels van deze bon zijn al herkend en weggelaten. Haal alleen de artikelregels "
    "eruit die hieronder nog staan. De som van deze regels klopt daarom NIET met het totaal; dat is goed zo."
)


def splits_bekende_regels(tekst: str, winkel: str) -> Tuple[List[Dict[str, Any]], str, int]:
    """Hybride bon (0.5.32): regels die al in het geheugen staan direct overnemen, alleen de rest naar de lokale AI.

    Bekend = een artikelregel ("NAAM  1,23") waarvan de bonnaam bij deze winkel al bij een product hoort, plus
    kortingen (negatief bedrag) en regels die eerder als "geen voeding" zijn onthouden. Zulke regels gaan niet naar
    het taalmodel. Uitzondering: staat er direct boven of onder een aantalregel ("2 x 3,19"), dan blijven beide in
    de tekst voor het taalmodel, zodat aantal en bedrag aan het juiste product gekoppeld blijven.
    Geeft (bekende regels, overgebleven tekst, aantal overgebleven artikelregels).
    """
    def met_bedrag(l: str) -> bool:
        # elke regel met een bedrag die geen totaal/betaling is, ook "2 X 3,19  6,38" onder een naam zonder bedrag
        return bool(ARTIKEL_REGEL.match(l.strip())) and not NIET_ARTIKEL.search(l)

    if not winkel:
        return [], tekst, sum(1 for l in tekst.splitlines() if met_bedrag(l))
    lijnen = tekst.splitlines()
    bekend: List[Dict[str, Any]] = []
    rest: List[str] = []
    for i, ruw in enumerate(lijnen):
        lijn = ruw.strip()
        buren = (lijnen[i - 1] if i > 0 else "", lijnen[i + 1] if i + 1 < len(lijnen) else "")
        m = ARTIKEL_REGEL.match(lijn) if lijn else None
        if (not m or NIET_ARTIKEL.search(lijn) or AANTAL_REGEL.search(lijn)
                or any(_is_aantalregel(b) for b in buren)):
            rest.append(ruw)
            continue
        naam = m.group("naam").strip()
        bedrag = _getal(m.group("bedrag"))
        if bedrag is None:
            rest.append(ruw)
        elif bedrag < 0 or geheugen.is_nonfood(winkel, naam):
            bekend.append({"omschrijving": naam, "naam_voluit": naam, "bedrag": bedrag, "voeding": False})
        elif geheugen.zoek_bonnaam(winkel, naam):
            bekend.append({"omschrijving": naam, "naam_voluit": naam, "bedrag": bedrag, "voeding": True})
        else:
            rest.append(ruw)
    rest_tekst = "\n".join(rest)
    return bekend, rest_tekst, sum(1 for l in rest if met_bedrag(l))


DEEL_MAX_REGELS = 18     # artikelregels per vraag aan het taalmodel
DEEL_VANAF_REGELS = 24   # pas vanaf zoveel artikelregels in delen (korte bonnen gaan in één keer)
DEEL_PROMPT_EXTRA = (
    "\n\nLET OP: dit is deel {i} van {n} van een lange bon. Haal alleen de artikelregels uit DIT deel. "
    "De som van deze regels hoeft NIET gelijk te zijn aan het totaal; verzin geen regels om op het totaal uit te komen. "
    "Zet winkel, datum of totaal alleen als ze in dit deel staan, anders leeg/null."
)


def _is_artikelregel(lijn: str) -> bool:
    return len(re.findall(r"[A-Za-z]", lijn)) >= 3 and bool(re.search(r"-?\d{1,4}[.,]\d{2}\s*[A-Z€]?\s*$", lijn))


def _is_aantalregel(lijn: str) -> bool:
    """"2 x 3,19" zonder productnaam: hoort bij het artikel ernaast, dus nooit op de grens knippen."""
    return bool(AANTAL_REGEL.search(lijn)) and len(re.findall(r"[A-Za-z]", lijn)) < 3


def _verdeel_bontekst(tekst: str, max_regels: int = DEEL_MAX_REGELS, vanaf: int = DEEL_VANAF_REGELS) -> List[str]:
    """Knip een lange bontekst in stukken van ~max_regels artikelregels, nooit naast een aantalregel."""
    lijnen = tekst.splitlines()
    if sum(1 for l in lijnen if _is_artikelregel(l)) < vanaf:
        return [tekst]
    delen: List[List[str]] = [[]]
    teller = 0
    for i, lijn in enumerate(lijnen):
        vorige = lijnen[i - 1] if i > 0 else ""
        if (teller >= max_regels and _is_artikelregel(lijn)
                and not _is_aantalregel(lijn) and not _is_aantalregel(vorige)):
            delen.append([])
            teller = 0
        delen[-1].append(lijn)
        if _is_artikelregel(lijn):
            teller += 1
    # een staartje van een paar regels (meestal totaal/betaling) bij het vorige deel houden
    if len(delen) > 1 and sum(1 for l in delen[-1] if _is_artikelregel(l)) < 4:
        delen[-2].extend(delen.pop())
    return ["\n".join(d) for d in delen if any(x.strip() for x in d)]


def _tekstmodel_bon(schone_tekst: str, extra: str = "") -> Tuple[Dict[str, Any], str]:
    """Bontekst -> JSON via het taalmodel. Lange bonnen in delen, zodat één vraag nooit de time-out raakt.

    Lukt een deel niet (bijv. time-out), dan gaan de andere delen gewoon door en krijgt de bon "nakijken"
    met de reden erbij. Alleen als geen enkel deel lukt, volgt de fout.
    """
    delen = _verdeel_bontekst(schone_tekst)
    if len(delen) == 1:
        return _ollama_chat(PROMPT + extra + "\n\nBON:\n" + schone_tekst, model=TEKST_MODEL, ctx=8192, keep_alive=0), ""
    n = len(delen)
    samen: Dict[str, Any] = {"winkel": "", "datum": "", "totaal": None, "regels": []}
    mislukt: List[int] = []
    laatste_fout: Optional[Exception] = None
    for i, deel in enumerate(delen, 1):
        try:
            uit = _ollama_chat(
                PROMPT + extra + DEEL_PROMPT_EXTRA.format(i=i, n=n) + "\n\nBON (deel %d van %d):\n" % (i, n) + deel,
                model=TEKST_MODEL, ctx=8192, keep_alive="2m" if i < n else 0,
            )
        except Exception as e:  # noqa: BLE001 - één deel mag de hele bon niet laten vallen
            log.warning("bon deel %d/%d mislukt: %s", i, n, e)
            mislukt.append(i)
            laatste_fout = e
            continue
        if not samen["winkel"] and uit.get("winkel"):
            samen["winkel"] = uit.get("winkel")
        if not samen["datum"] and uit.get("datum"):
            samen["datum"] = uit.get("datum")
        if uit.get("totaal") is not None:
            samen["totaal"] = uit.get("totaal")  # het totaal staat onderaan: laatste waarde wint
        samen["regels"].extend(g for g in (uit.get("regels") or []) if isinstance(g, dict))
    if len(mislukt) == n:
        ontlaad([TEKST_MODEL])
        raise RuntimeError(f"lokale AI: alle {n} delen mislukt ({laatste_fout})")
    if mislukt:
        ontlaad([TEKST_MODEL])
    reden = ("deel " + ", ".join(map(str, mislukt)) + f" van {n} niet gelukt, regels missen") if mislukt else ""
    log.info("lange bon in %d delen verwerkt, mislukt: %s", n, mislukt or "geen")
    return samen, reden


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
    snel = probeer_zonder_llm(schone_tekst, winkel_meta, totaal_meta) if datum_meta else None
    if snel is not None:
        _sla_bonregels_op(bon_id, winkel_meta, datum_meta, totaal_meta, 0, snel, hand_regels, t0,
                          extra_json=json.dumps({"zonder_taalmodel": True}))
        return
    # 0.5.32: bekende regels direct uit het geheugen, alleen de onbekende naar de lokale AI
    bekend, rest_tekst, rest_artikelen = splits_bekende_regels(schone_tekst, winkel_meta)
    if bekend and rest_artikelen == 0 and datum_meta:
        uitkomst, deel_reden = {"regels": []}, ""
    elif bekend:
        uitkomst, deel_reden = _tekstmodel_bon(rest_tekst, BEKEND_PROMPT_EXTRA.format(n=len(bekend)))
    else:
        uitkomst, deel_reden = _tekstmodel_bon(schone_tekst)

    winkel = winkel_meta or _detecteer_winkel(str(uitkomst.get("winkel") or ""), schone_tekst)
    datum = datum_meta or _detecteer_datum(str(uitkomst.get("datum") or ""), schone_tekst)
    totaal = totaal_meta if totaal_meta is not None else _getal(uitkomst.get("totaal"))

    regels_raw = bekend + [g for g in (uitkomst.get("regels") or []) if isinstance(g, dict)]
    # totaalcheck altijd over de hele bon: bekende regels + wat de lokale AI vond
    som_alle = sum((_getal(g.get("bedrag")) or 0.0) for g in regels_raw)
    nakijken = 1 if (deel_reden or not winkel or not datum or totaal is None or abs(som_alle - totaal) > 0.05) else 0
    extra: Dict[str, Any] = {}
    if deel_reden:
        extra["delen_mislukt"] = deel_reden
    if bekend:
        extra["uit_geheugen"] = len(bekend)
        log.info("bon %s: %d regels uit het geheugen, %d naar de lokale AI", bon_id, len(bekend), rest_artikelen)
    _sla_bonregels_op(bon_id, winkel, datum, totaal, nakijken, regels_raw, hand_regels, t0,
                      extra_json=json.dumps(extra) if extra else "")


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
    mem_info_d: Dict[str, Any] = {"vrij_voor_visie_mb": vrij_voor, "vrij_na_visie_mb": vrij_na, "stroken": strook_stats}
    mem_info = json.dumps(mem_info_d)
    if datum_meta and not twee_bonnen and not fallback_ocr_blokken:
        snel = probeer_zonder_llm(schone_tekst, winkel_meta, totaal_meta)
        if snel is not None:
            _sla_bonregels_op(bon_id, winkel_meta, datum_meta, totaal_meta, 0, snel, hand_regels, t0, extra_json=mem_info)
            return
    uitkomst, deel_reden = _tekstmodel_bon(schone_tekst)

    winkel = winkel_meta or _detecteer_winkel(str(visie_winkel or uitkomst.get("winkel") or ""), ruw_ocr)
    datum = datum_meta or _detecteer_datum(str(uitkomst.get("datum") or ""), ruw_ocr)
    datum_geschat = False
    if not datum:
        datum = _exif_datum(pad) or datetime.now().strftime("%Y-%m-%d")
        datum_geschat = True
    totaal = totaal_meta if totaal_meta is not None else _getal(uitkomst.get("totaal"))

    regels_raw = [g for g in (uitkomst.get("regels") or []) if isinstance(g, dict)]
    som_alle = sum((_getal(g.get("bedrag")) or 0.0) for g in regels_raw)
    nakijken = 1 if (deel_reden or twee_bonnen or datum_geschat or not winkel or not datum or totaal is None or abs(som_alle - totaal) > 0.05) else 0
    extra_reden = "mogelijk 2 bonnen op 1 foto" if twee_bonnen else ("datum geschat" if datum_geschat else "")
    if deel_reden:
        mem_info_d["delen_mislukt"] = deel_reden
        mem_info = json.dumps(mem_info_d)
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
        return {"naam": naam, "macro": macro, "gewicht_g": g, "ean": ean, "meta": off_meta(p)}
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
        "verzadigd": r"(?<!on)verzadigd[^\d\n]{0,25}(\d+(?:\.\d+)?)(?:\s*[g9]\b)?",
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
        "verzadigd": round(min(beste.get("verzadigd") or 0.0, beste["vet"] or 0.0), 1),
        "vezel": round(beste["vezel"] or 0.0, 1),
        "zout": round(beste["zout"] or 0.0, 2),
        "status": status,
        "reden": reden,
    }


MAALTIJD_FOTO_MAX = 768      # px; genoeg om eten te herkennen, veel sneller dan 1600
MAALTIJD_FOTO_TIMEOUT = 300  # s per foto


def _maaltijd_rij(bon_id: int, naam: str, gewicht: float, categorie: str, macro: Dict[str, float], bron: str,
                  status: str, reden: str, portie: float, ean: str, foto: str, product_id: Optional[int],
                  herkomst: str) -> Tuple[Any, ...]:
    return (
        bon_id, naam, 1, round(float(gewicht), 1), 0.0, categorie,
        macro["kcal"], macro["eiwit"], macro["kh"], macro["suiker"], macro["vet"], float(macro.get("verzadigd") or 0),
        macro["vezel"], macro["zout"], bron, status, reden, portie, 1, 1, ean, foto, product_id, herkomst,
    )


def _macro_van(p: Dict[str, Any]) -> Dict[str, float]:
    return {k: float(p.get(k) or 0) for k in geheugen.MACRO_KEYS}


def _verwerk_maaltijd(bon_id: int) -> None:
    t0 = time.time()
    with get_conn() as conn:
        bon = conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not bon:
            return
        extra = json.loads(bon["extra_json"] or "{}")
        datum = bon["datum"] or datetime.now().strftime("%Y-%m-%d")
        conn.execute("UPDATE bonnen SET status = 'bezig', fout = '' WHERE id = ?", (bon_id,))

    tekst = str(extra.get("tekst") or "").strip()
    portie = float(extra.get("portie") or 100.0)
    fotos = extra.get("fotos") or []

    with _STATUS_LOCK:
        _STATUS["bezig"] = True
        _STATUS["bon_id"] = bon_id
        _STATUS["bestand"] = "Maaltijd / snack"

    opgeslagen: List[Tuple[Any, ...]] = []
    gegeten: List[Dict[str, Any]] = []
    mem_stats: Dict[str, Any] = {"fotos": fotos, "tekst": tekst, "portie": portie}
    eerste_foto = next((f.get("pad", "") for f in fotos if f.get("pad")), "")

    def voeg_toe(p: Dict[str, Any], naam: str, gram: float, bron: str, status: str, reden: str, ean: str, herkomst: str) -> None:
        cat = _basis_categorie(p)
        opgeslagen.append(_maaltijd_rij(bon_id, naam, gram, cat, _macro_van(p), bron, status, reden, portie, ean,
                                        eerste_foto, p["id"], herkomst))
        gegeten.append({"product_id": p["id"], "gram": gram})

    # 0. Door jou nagekeken onderdelen (getypte maaltijd, eerst gesplitst): direct opslaan, geen taalmodel
    for o in (extra.get("onderdelen") or []):
        naam = str(o.get("naam") or "").strip()
        gram = float(_getal(o.get("gram")) or 0)
        if _letters(naam) < 2 or gram <= 0:
            continue
        geschat = bool(o.get("geschat"))
        p = geheugen.product(int(o["product_id"])) if o.get("product_id") else None
        if p and geheugen.gelijkenis(p["naam"], naam) < 0.6:
            p = None  # naam aangepast: opnieuw zoeken
        herkomst = "geheugen"
        if not p:
            gevonden = geheugen.vind_voor_maaltijd(naam, naam.lower(), tekst)
            p = gevonden[0] if gevonden else None
        if not p:
            cat = _schat_categorie(naam)
            voed = zoek_voeding(naam, "Uit eten / snack", cat, generiek=naam.lower())
            soort = "gerecht" if cat in ("Maaltijd", "Snack") else "product"
            p = geheugen.maak_basis(naam, cat, voed["macro"], "ai_nuc", soort=soort)
            if p.get("bron") != "nevo" and voed["voedingsbron"] == "NEVO":
                p = {**p, **voed["macro"], "bron": "nevo"}
            herkomst = "nieuw"
        zeker = geheugen.BRON_RANG.get(p.get("bron") or "", 0) >= geheugen.BRON_RANG["nevo"]
        if not zeker:
            status, reden = "gok", "voorlopig: schatting lokale AI, nog niet bevestigd"
        elif geschat:
            status, reden = "gok", "portie geschat"
        else:
            status, reden = "ok", ""
        voeg_toe(p, p["naam"] if herkomst == "geheugen" else naam, gram,
                 geheugen.BRON_LABEL.get(p.get("bron") or "", "geheugen"), status, reden, p.get("ean") or "", herkomst)
    if extra.get("onderdelen"):
        mem_stats["onderdelen"] = extra["onderdelen"]

    # 1. Barcode en etiket (gaan vóór schatting)
    def barcode_toevoegen(ean: str) -> None:
        hit = haal_off_barcode(ean)
        if not hit:
            return
        p = geheugen.zoek_bonnaam_fuzzy("", "", ean=ean)
        if p:
            v = p[0]
        else:
            m = dict(hit["macro"])
            cat = _schat_categorie(hit["naam"])
            basis = geheugen.maak_basis(geheugen.basisnaam_van(hit["naam"]), cat, m, "ai_nuc")
            v = geheugen.maak_variant(basis["id"], hit["naam"], "", "", hit["gewicht_g"], m, "barcode", ean=ean)
        geheugen.zet_off_info(v["id"], ean, hit.get("meta"))
        voeg_toe(v, v["naam"], float(v.get("portie_g") or hit["gewicht_g"]), "barcode", "ok", "", ean, "barcode")

    for ean in (extra.get("eans") or []):  # in de Home-Hub-app gescand
        barcode_toevoegen(str(ean))
    for f in fotos:
        soort, pad = f.get("soort", ""), f.get("pad", "")
        if not pad or not os.path.isfile(pad):
            continue
        if soort == "Barcode":
            ean = decodeer_barcode(pad)
            if ean:
                barcode_toevoegen(ean)
        elif soort == "Etiket":
            tab = parse_etiket_tekst(ocr(pad, psm="6"))
            if tab:
                naam = tekst or "Product (etiket)"
                reden_et = tab.get("reden") or ("" if tab["status"] == "ok" else "etiket onvolledig")
                gevonden = geheugen.vind_voor_maaltijd(naam, naam, tekst) if tekst else None
                p = gevonden[0] if gevonden else geheugen.maak_basis(naam, _schat_categorie(naam), tab, "etiket")
                if tab["status"] == "ok":
                    geheugen.werk_bij(p["id"], {k: tab[k] for k in geheugen.MACRO_KEYS if k in tab}, "etiket")
                    p = geheugen.product(p["id"]) or p
                else:
                    p = {**p, **{k: tab[k] for k in geheugen.MACRO_KEYS if k in tab}}
                voeg_toe(p, naam, float(p.get("portie_g") or 100.0), "etiket", tab["status"], reden_et, "", "etiket")

    # 2. Vaste maaltijd? (zelfde omschrijving al 2x met dezelfde onderdelen)
    if tekst and not opgeslagen:
        sj = geheugen.sjabloon_voor_tekst(tekst)
        if sj:
            for o in sj["onderdelen"]:
                p = geheugen.product(o["product_id"])
                if p:
                    voeg_toe(p, p["naam"], float(o["gram"]), "vaste maaltijd", "ok", "", p.get("ean") or "", "sjabloon")
            mem_stats["sjabloon"] = sj["naam"]

    # 3. Eten / Menu foto's (visiemodel, kleiner beeld en tijdslimiet)
    eten_menu = [f for f in fotos if f.get("soort") in ("Eten", "Menu") and os.path.isfile(f.get("pad", ""))]
    visie_beschrijvingen: List[str] = []
    foto_fout = ""
    if eten_menu and not opgeslagen:
        vrij_voor = wacht_op_geheugen(bon_id)
        with get_conn() as conn:
            conn.execute("UPDATE bonnen SET status = 'bezig' WHERE id = ?", (bon_id,))
        for f in eten_menu:
            hint = f"De gebruiker koos/schreef: {tekst}" if tekst else "Kies het eerste of duidelijkste gerecht."
            try:
                v = _ollama_chat(
                    MAALTIJD_VISIE_PROMPT.format(menu_hint=hint),
                    model=VISIE_MODEL,
                    afbeelding=_afbeelding_b64(f["pad"], maxzijde=MAALTIJD_FOTO_MAX),
                    ctx=4096,
                    keep_alive=0,
                    num_predict=400,
                    timeout=MAALTIJD_FOTO_TIMEOUT,
                )
                for g in (v.get("gerechten") or []):
                    if isinstance(g, dict) and g.get("naam"):
                        visie_beschrijvingen.append(f"{g['naam']} ({g.get('gewicht_g', 300)} g)")
            except Exception as e:
                foto_fout = f"foto niet herkend ({str(e)[:80]})"
        mem_stats.update({"vrij_voor_visie_mb": vrij_voor, "vrij_na_visie_mb": vrij_mb()})
        if foto_fout:
            mem_stats["foto_fout"] = foto_fout
        ontlaad([VISIE_MODEL])

    # 4. Tekst of visie-beschrijving -> qwen3:4b -> eerst het productgeheugen, anders NEVO + leren
    gecombineerde_tekst = "; ".join(visie_beschrijvingen) if visie_beschrijvingen else tekst
    if gecombineerde_tekst and not opgeslagen:
        uit = _ollama_chat(MAALTIJD_TEKST_PROMPT.format(tekst=gecombineerde_tekst), model=TEKST_MODEL, ctx=4096, keep_alive=0)
        for g in _splits_maaltijdregels(uit.get("regels") or []):
            if not isinstance(g, dict) or not g.get("naam_voluit"):
                continue
            naam = str(g["naam_voluit"]).strip()
            gen = str(g.get("generiek") or naam).strip()
            cat = categorie_norm(g.get("categorie")) or _schat_categorie(naam)  # 0.5.35: vaste spelling
            gew = float(_getal(g.get("gewicht_g")) or 300.0)
            gevonden = geheugen.vind_voor_maaltijd(naam, gen, tekst)
            if gevonden:
                p = gevonden[0]
                gram = float(p.get("portie_g") or gew)
                zeker = geheugen.BRON_RANG.get(p.get("bron") or "", 0) >= geheugen.BRON_RANG["nevo"]
                voeg_toe(p, p["naam"], gram, geheugen.BRON_LABEL.get(p.get("bron") or "", "geheugen"),
                         "gok", "portie geschat" if zeker else "maaltijd geschat", "", "geheugen")
                continue
            voed = zoek_voeding(naam, "Uit eten / snack", cat, generiek=gen)
            soort = "gerecht" if cat in ("Maaltijd", "Snack") else "product"
            p = geheugen.maak_basis(naam, cat, voed["macro"], "ai_nuc", soort=soort)
            voeg_toe({**p, **({} if p.get("bron") == "nevo" else voed["macro"])}, naam, gew, voed["voedingsbron"],
                     "gok", "maaltijd geschat", "", "nieuw")

    duur_sec = round(time.time() - t0, 1)
    with get_conn() as conn:
        if opgeslagen:
            conn.executemany(
                """
                INSERT INTO regels (bon_id, naam, aantal, gewicht_g, prijs, categorie,
                                    kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout,
                                    voedingsbron, status, reden, deel_pct, dagen, hand_toegevoegd, ean, foto_pad,
                                    product_id, herkomst)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                opgeslagen,
            )
            conn.execute(
                "UPDATE bonnen SET status = 'klaar', verwerk_sec = ?, extra_json = ?, fout = ? WHERE id = ?",
                (duur_sec, json.dumps(mem_stats), foto_fout, bon_id),
            )
        else:
            melding = ("De foto kon niet op tijd herkend worden. Typ wat je gegeten hebt en voeg het opnieuw toe; "
                       "de foto blijft 30 dagen bewaard.") if foto_fout else "Niets herkend. Typ wat je gegeten hebt."
            conn.execute(
                "UPDATE bonnen SET status = 'fout', nakijken = 1, verwerk_sec = ?, extra_json = ?, fout = ? WHERE id = ?",
                (duur_sec, json.dumps(mem_stats), melding, bon_id),
            )
    for o in gegeten:
        geheugen.registreer_gegeten(o["product_id"], datum)
    if tekst and gegeten and "sjabloon" not in mem_stats:
        geheugen.registreer_combinatie(tekst, gegeten)
