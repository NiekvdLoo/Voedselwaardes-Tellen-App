"""Voedingswaarden zoeken: Cache -> NEVO 2025 v9.0 -> Open Food Facts -> Categoriegemiddelde."""
import csv
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from rapidfuzz import fuzz

log = logging.getLogger("voeding")



# NEVO staat NIET in de repository (licentievoorwaarden RIVM). Het bestand staat op de NUC in /share.
_NEVO_KANDIDATEN = [
    os.environ.get("BONNEN_NEVO", ""),
    "/share/gezondheid/nevo/NEVO2025_v9.0.csv",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "NEVO2025_v9.0.csv"),
]
NEVO_PAD = next((p for p in _NEVO_KANDIDATEN if p and os.path.isfile(p)), _NEVO_KANDIDATEN[1])

# Gemiddelden per 100 g als laatste redmiddel (altijd status='gok', bron='categorie')
CATEGORIE_GEMIDDELDEN: Dict[str, Dict[str, float]] = {
    "Zuivel": {"kcal": 62, "eiwit": 4.0, "kh": 4.5, "suiker": 4.5, "vet": 3.0, "vezel": 0.0, "zout": 0.1},
    "Brood": {"kcal": 245, "eiwit": 9.0, "kh": 45.0, "suiker": 3.0, "vet": 3.0, "vezel": 5.5, "zout": 1.0},
    "Vlees": {"kcal": 175, "eiwit": 21.0, "kh": 0.5, "suiker": 0.0, "vet": 9.5, "vezel": 0.0, "zout": 0.8},
    "Vis": {"kcal": 150, "eiwit": 20.0, "kh": 0.5, "suiker": 0.0, "vet": 7.5, "vezel": 0.0, "zout": 0.4},
    "Eieren": {"kcal": 143, "eiwit": 12.6, "kh": 0.7, "suiker": 0.4, "vet": 9.5, "vezel": 0.0, "zout": 0.4},
    "Groente/fruit": {"kcal": 45, "eiwit": 1.5, "kh": 8.0, "suiker": 5.5, "vet": 0.3, "vezel": 2.4, "zout": 0.02},
    "Droog": {"kcal": 355, "eiwit": 11.0, "kh": 68.0, "suiker": 3.0, "vet": 3.0, "vezel": 5.0, "zout": 0.1},
    "Beleg": {"kcal": 310, "eiwit": 18.0, "kh": 5.0, "suiker": 3.0, "vet": 24.0, "vezel": 1.0, "zout": 1.6},
    "Suiker/meel/olie": {"kcal": 450, "eiwit": 3.0, "kh": 50.0, "suiker": 30.0, "vet": 25.0, "vezel": 1.0, "zout": 0.05},
    "Kruiden": {"kcal": 250, "eiwit": 10.0, "kh": 40.0, "suiker": 5.0, "vet": 5.0, "vezel": 15.0, "zout": 2.0},
    "Kruidenmix": {"kcal": 290, "eiwit": 8.0, "kh": 55.0, "suiker": 15.0, "vet": 4.0, "vezel": 6.0, "zout": 12.0},
    "Sauzen": {"kcal": 220, "eiwit": 1.5, "kh": 14.0, "suiker": 10.0, "vet": 17.0, "vezel": 0.5, "zout": 1.8},
    "Snack": {"kcal": 460, "eiwit": 6.0, "kh": 55.0, "suiker": 20.0, "vet": 24.0, "vezel": 3.0, "zout": 1.0},
    "Drinken": {"kcal": 35, "eiwit": 0.2, "kh": 8.5, "suiker": 8.0, "vet": 0.0, "vezel": 0.0, "zout": 0.02},
    "Maaltijd": {"kcal": 175, "eiwit": 8.0, "kh": 19.0, "suiker": 3.0, "vet": 7.0, "vezel": 2.0, "zout": 0.9},
}

GROEPEN_PER_CATEGORIE: Dict[str, Set[str]] = {
    "Zuivel": {"Melk en melkproducten", "Kaas", "Vleesvervangers en zuivelvervangers"},
    "Brood": {"Brood", "Gebak en koek"},
    "Vlees": {"Vlees en gevogelte", "Vleeswaren", "Vleesvervangers en zuivelvervangers"},
    "Vis": {"Vis, schaal- en schelpdieren"},
    "Eieren": {"Eieren"},
    "Groente/fruit": {"Groente", "Fruit", "Aardappelen en knolgewassen", "Peulvruchten"},
    "Droog": {"Graanproducten en meelsoorten", "Peulvruchten", "Noten en zaden", "Brood"},
    "Beleg": {"Kaas", "Vleeswaren", "Hartig broodbeleg", "Suiker, snoep, zoet beleg en zoete sauzen", "Noten en zaden"},
    "Suiker/meel/olie": {"Vetten en oliën", "Suiker, snoep, zoet beleg en zoete sauzen", "Graanproducten en meelsoorten"},
    "Kruiden": {"Kruiden en specerijen"},
    "Kruidenmix": {"Kruiden en specerijen", "Soepen", "Hartige sauzen"},
    "Sauzen": {"Hartige sauzen", "Suiker, snoep, zoet beleg en zoete sauzen"},
    "Snack": {"Hartige snacks en zoutjes", "Gebak en koek", "Suiker, snoep, zoet beleg en zoete sauzen", "Noten en zaden"},
    "Drinken": {"Niet-alcoholische dranken", "Alcoholische dranken", "Melk en melkproducten"},
    "Maaltijd": {"Samengestelde gerechten", "Soepen", "Groente"},
}

MERKEN_RE = re.compile(
    r"\b(albert heijn|ah|jumbo|lidl|aldi|dirk|milbona|pirkka|easy|deluxe|unox|hak|calve|knorr|maggi|ola|doritos|haribo|bio|biologisch)\b",
    re.I,
)
INHOUD_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:kg|g|gr|gram|ml|l|ltr|liter|cl|st|stuks?)\b", re.I)
AFKORTINGEN = {
    "mlts": "maaltijd",
    "hv": "halfvolle",
    "vv": "volle",
    "zb": "zonnebloem",
    "kipfil": "kipfilet",
    "gesn": "gesneden",
}

_NEVO_DATA: List[Tuple[str, str, Dict[str, float]]] = []
_NEVO_NAAM: Dict[str, str] = {}  # zoekstring -> officiele NEVO-naam (voor weergave)
_NEVO_LOCK = threading.Lock()
_OFF_LOCK = threading.Lock()
_LAST_OFF_TS = 0.0


# grove aandeel verzadigd vet in het totale vet per categorie (alleen voor categorie-gokken)
VERZADIGD_AANDEEL = {"Zuivel": 0.65, "Beleg": 0.55, "Vlees": 0.4, "Snack": 0.45, "Suiker/meel/olie": 0.3,
                     "Vis": 0.25, "Sauzen": 0.15, "Groente/fruit": 0.15}


def _num(val: Any) -> float:
    if val is None or val == "":
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def normaliseer_voor_nevo(naam: str) -> str:
    s = (naam or "").lower()
    s = MERKEN_RE.sub(" ", s)
    s = INHOUD_RE.sub(" ", s)
    s = re.sub(r"[.,/()]+", " ", s)
    woorden = [AFKORTINGEN.get(w, w) for w in s.split()]
    return " ".join(w for w in woorden if w)


def _laad_nevo() -> List[Tuple[str, str, Dict[str, float]]]:
    global _NEVO_DATA
    if _NEVO_DATA:
        return _NEVO_DATA
    with _NEVO_LOCK:
        if _NEVO_DATA:
            return _NEVO_DATA
        if not os.path.isfile(NEVO_PAD):
            return []
        rijen: List[Tuple[str, str, Dict[str, float]]] = []
        with open(NEVO_PAD, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter="|")
            for row in reader:
                naam = (row.get("Voedingsmiddelnaam/Dutch food name") or "").strip()
                syn = (row.get("Synoniem") or "").strip()
                groep = (row.get("Voedingsmiddelgroep") or "").strip()
                if not naam:
                    continue
                zoek = f"{naam} {syn}".strip().lower()
                na_mg = _num(row.get("NA (mg)"))
                macro = {
                    "kcal": round(_num(row.get("ENERCC (kcal)")), 1),
                    "eiwit": round(_num(row.get("PROT (g)")), 1),
                    "kh": round(_num(row.get("CHO (g)")), 1),
                    "suiker": round(_num(row.get("SUGAR (g)")), 1),
                    "vet": round(_num(row.get("FAT (g)")), 1),
                    "verzadigd": round(_num(row.get("FASAT (g)")), 1),
                    "vezel": round(_num(row.get("FIBT (g)")), 1),
                    "zout": round(na_mg * 2.5 / 1000.0, 2),
                }
                rijen.append((zoek, groep, macro))
                _NEVO_NAAM.setdefault(zoek, naam)
        _NEVO_DATA = rijen
        return _NEVO_DATA


def zoek_nevo(naam: str, categorie: str = "") -> Optional[Tuple[Dict[str, float], str, str]]:
    """Fuzzy match op NEVO met normalisatie, groepscontrole en top-5 vergelijking."""
    nevo = _laad_nevo()
    if not nevo:
        return None
    q = normaliseer_voor_nevo(naam)
    if not q:
        return None
    verwachte_groepen = GROEPEN_PER_CATEGORIE.get(categorie)
    top: List[Tuple[float, Dict[str, float]]] = []
    for zoek_naam, groep, macro in nevo:
        s = float(fuzz.token_set_ratio(q, zoek_naam))
        if verwachte_groepen and groep and groep != "Diversen" and groep not in verwachte_groepen:
            s -= 15.0
        if s >= 55.0:
            top.append((s, macro))
    if not top:
        return None
    top.sort(key=lambda x: x[0], reverse=True)
    top5 = top[:5]
    beste_score, beste_macro = top5[0]
    if beste_score < 70.0:
        return None
    tweede_score = top5[1][0] if len(top5) > 1 else 0.0
    if beste_score < 85.0 or (beste_score - tweede_score) < 5.0:
        return beste_macro, "gok", f"NEVO-match onzeker (score {round(beste_score)})"
    return beste_macro, "ok", ""


def nevo_kandidaten(zoektermen: List[str], categorie: str = "", n: int = 12,
                    min_score: float = 45.0) -> List[Tuple[str, str, Dict[str, float]]]:
    """Brede lijst NEVO-producten die op een van de zoektermen lijken (voor 'gelijkwaardig product').

    Geeft (officiele NEVO-naam, groep, macro).
    """
    nevo = _laad_nevo()
    qs = [q for q in dict.fromkeys(normaliseer_voor_nevo(t) for t in zoektermen if t) if q]
    if not nevo or not qs:
        return []
    verwachte_groepen = GROEPEN_PER_CATEGORIE.get(categorie)
    scores: List[Tuple[float, int]] = []
    for i, (zoek_naam, groep, _m) in enumerate(nevo):
        s = max(max(fuzz.token_set_ratio(q, zoek_naam), 0.9 * fuzz.partial_ratio(q, zoek_naam)) for q in qs)
        if verwachte_groepen and groep and groep != "Diversen" and groep not in verwachte_groepen:
            s -= 15.0
        if s >= min_score:
            scores.append((s, i))
    scores.sort(key=lambda x: -x[0])
    return [(_NEVO_NAAM.get(nevo[i][0], nevo[i][0]), nevo[i][1], nevo[i][2]) for _s, i in scores[:n]]


def _off_wacht() -> None:
    global _LAST_OFF_TS
    with _OFF_LOCK:
        nu = time.time()
        verschil = nu - _LAST_OFF_TS
        if verschil < 7.0:
            time.sleep(7.0 - verschil)
        _LAST_OFF_TS = time.time()


def _off_macro(p: Dict[str, Any]) -> Optional[Dict[str, float]]:
    nut = p.get("nutriments") or {}
    kcal = nut.get("energy-kcal_100g")
    if kcal is None:
        return None
    return {
        "kcal": round(_num(kcal), 1),
        "eiwit": round(_num(nut.get("proteins_100g")), 1),
        "kh": round(_num(nut.get("carbohydrates_100g")), 1),
        "suiker": round(_num(nut.get("sugars_100g")), 1),
        "vet": round(_num(nut.get("fat_100g")), 1),
        "verzadigd": round(_num(nut.get("saturated-fat_100g")), 1),
        "vezel": round(_num(nut.get("fiber_100g")), 1),
        "zout": round(_num(nut.get("salt_100g")), 2),
    }


GREEN_SCORES = ("a-plus", "a", "b", "c", "d", "e", "f")  # 0.5.39: Green-Score (voorheen Eco-Score)


def _off_tags(waarde: Any, max_n: int = 30) -> List[str]:
    """OFF-tags ("en:gluten", "nl:...") als leesbare lijst zonder taalvoorvoegsel: ["gluten", ...]."""
    if not isinstance(waarde, list):
        return []
    uit: List[str] = []
    for t in waarde:
        t = str(t or "").strip()
        if ":" in t[:4]:
            t = t.split(":", 1)[1]
        t = t.replace("-", " ").strip()[:60]
        if t and t not in uit:
            uit.append(t)
    return uit[:max_n]


def off_meta(p: Dict[str, Any]) -> Dict[str, Any]:
    """0.5.33: Nutri-Score (a-e) en ingrediënten (NL als die er is, ingekort) als metadata.
    0.5.39: ook NOVA-groep (1-4), allergenen, additieven (E-nummers), keurmerken en Green-Score.
    Green-Score heet sinds OFF API 3.1 environmental_score_grade; via API v2 (wat de app gebruikt)
    komt nog ecoscore_grade terug. Beide worden gevraagd, de nieuwe naam gaat voor."""
    ns = str(p.get("nutriscore_grade") or "").strip().lower()
    ingr = " ".join(str(p.get("ingredients_text_nl") or p.get("ingredients_text") or "").split())
    try:
        nova = int(float(p.get("nova_group") or 0))
    except (TypeError, ValueError):
        nova = 0
    gs = ""
    for k in ("environmental_score_grade", "ecoscore_grade"):
        v = str(p.get(k) or "").strip().lower()
        if v in GREEN_SCORES:
            gs = v
            break
    code = str(p.get("code") or "").strip()
    return {
        "nutriscore": ns if ns in ("a", "b", "c", "d", "e") else "",
        "ingredienten": ingr[:500],
        "nova_groep": nova if 1 <= nova <= 4 else None,
        "allergenen": _off_tags(p.get("allergens_tags")),
        "additieven": [a.upper() if a[:1].lower() == "e" and a[1:2].isdigit() else a
                       for a in _off_tags(p.get("additives_tags"))],
        "keurmerken": _off_tags(p.get("labels_tags")),
        "green_score": gs,
        "meta_url": f"https://nl.openfoodfacts.org/product/{code}" if code.isdigit() else "",
    }


OFF_META_VELDEN = ("nutriscore_grade,ingredients_text_nl,ingredients_text,nova_group,allergens_tags,"
                   "additives_tags,labels_tags,environmental_score_grade,ecoscore_grade")


def zoek_off(naam: str, ean: str = "") -> Optional[Tuple[Dict[str, float], str, str, Dict[str, str]]]:
    """Zoek op Open Food Facts (max 1 per 7 s). Alleen treffers met kcal/100 g.
    Geeft (macro, status, ean, meta); meta = Nutri-Score en ingrediënten (0.5.33)."""
    headers = {"User-Agent": "BonnenEnVoeding/0.2 (home-assistant-local; no-personal-data)"}
    _off_wacht()
    if ean and ean.strip().isdigit():
        url = f"https://world.openfoodfacts.org/api/v2/product/{ean.strip()}.json"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("status") == 1 and isinstance(data.get("product"), dict):
                m = _off_macro(data["product"])
                if m is not None:
                    return m, "ok", ean.strip(), off_meta(data["product"])
        except Exception:
            pass
        _off_wacht()

    q = urllib.parse.urlencode(
        {
            "search_terms": naam,
            "search_simple": 1,
            "action": "process",
            "json": 1,
            "page_size": 3,
            "tagtype_0": "countries",
            "tag_contains_0": "contains",
            "tag_0": "netherlands",
            "fields": "product_name,brands,code,nutriments," + OFF_META_VELDEN,
        }
    )
    try:
        req = urllib.request.Request(
            "https://world.openfoodfacts.org/cgi/search.pl?" + q, headers=headers
        )
        with urllib.request.urlopen(req, timeout=45) as r:
            data = json.loads(r.read().decode("utf-8"))
        for p in data.get("products") or []:
            m = _off_macro(p)
            if m is not None:
                return m, "gok", str(p.get("code") or ""), off_meta(p)
    except Exception:
        pass
    return None


_HOEVEEL_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|g|gr|gram|ml|cl|l|ltr|liter)\b", re.I)


def _off_gewicht(p: Dict[str, Any]) -> float:
    """Inhoud van de verpakking in gram (ml telt als gram)."""
    pq = _num(p.get("product_quantity"))
    if pq > 0:
        return pq
    m = _HOEVEEL_RE.search(str(p.get("quantity") or ""))
    if not m:
        return 0.0
    getal, eenheid = _num(m.group(1)), m.group(2).lower()
    factor = {"kg": 1000, "l": 1000, "ltr": 1000, "liter": 1000, "cl": 10}.get(eenheid, 1)
    return getal * factor


def zoek_off_product(naam: str, bonnaam: str = "", winkel: str = "") -> Optional[Dict[str, Any]]:
    """Zoek het echte product op Open Food Facts (NL), op naam en winkel.

    Geeft het beste product terug met waarden, officiele naam, inhoud, EAN en link, plus 'status':
    ok bij een duidelijke match (score >= 80 en duidelijk beter dan de rest), gok bij 65-80. Anders None.
    """
    zoekterm = (naam or bonnaam or "").strip()
    if len(zoekterm) < 3:
        return None
    headers = {"User-Agent": "BonnenEnVoeding/0.5 (home-assistant-local; no-personal-data)"}
    q = urllib.parse.urlencode({
        "search_terms": zoekterm, "search_simple": 1, "action": "process", "json": 1, "page_size": 10,
        "tagtype_0": "countries", "tag_contains_0": "contains", "tag_0": "netherlands",
        "fields": "product_name,product_name_nl,brands,quantity,product_quantity,stores,code,nutriments," + OFF_META_VELDEN,
    })
    _off_wacht()
    try:
        req = urllib.request.Request("https://world.openfoodfacts.org/cgi/search.pl?" + q, headers=headers)
        with urllib.request.urlopen(req, timeout=45) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    return kies_off_product(data.get("products") or [], zoekterm, bonnaam, winkel)


# huismerken per winkel: een huismerk van een andere winkel kan nooit op deze bon staan (0.5.21)
HUISMERKEN: Dict[str, Tuple[str, ...]] = {
    "albert heijn": ("albert heijn", "ah", "ah biologisch", "ah excellent", "ah terra"),
    "jumbo": ("jumbo",),
    "lidl": ("lidl", "milbona", "pilos", "solevita", "combino", "freeway", "crownfield", "chef select", "deluxe", "vitasia"),
    "aldi": ("aldi", "milsani", "farmer's market", "golden bridge"),
    "plus": ("plus",),
    "dirk": ("dirk", "1 de beste"),
    "vomar": ("vomar",),
    "hoogvliet": ("hoogvliet",),
    "spar": ("spar",),
    "coop": ("coop",),
    "ekoplaza": ("ekoplaza",),
    "dekamarkt": ("dekamarkt",),
    "kruidvat": ("kruidvat",),
    "etos": ("etos",),
}


def _winkel_sleutel(winkel: str) -> str:
    w = (winkel or "").strip().lower()
    if w in ("ah", "albert heijn", "ah to go"):
        return "albert heijn"
    for k in HUISMERKEN:
        if k in w:
            return k
    return w


def _ander_huismerk(p: Dict[str, Any], winkel: str) -> str:
    """Naam van de andere winkel als het product een huismerk van een andere supermarkt is, anders ''."""
    eigen = _winkel_sleutel(winkel)
    if not eigen:
        return ""
    merken = [m.strip().lower() for m in str(p.get("brands") or "").split(",") if m.strip()]
    pnaam = str(p.get("product_name_nl") or p.get("product_name") or "").strip().lower()
    for k, woorden in HUISMERKEN.items():
        if k == eigen:
            continue
        if any(m in woorden for m in merken) or any(pnaam.startswith(x + " ") for x in woorden if len(x) > 2 or x == "ah"):
            return k
    return ""


_PCT_RE = re.compile(r"(\d{1,2}(?:[.,]\d)?)\s*%")
_INHOUD_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|cl|ltr|liter|l)\b", re.I)


def _afwijking_bon(bonnaam: str, p: Dict[str, Any], macro: Dict[str, float]) -> str:
    """Getallen op de bon (vetpercentage, inhoud) die niet passen bij het gevonden product. '' als alles past."""
    t = (bonnaam or "").lower()
    m = _PCT_RE.search(t)
    if m:
        pct = _num(m.group(1).replace(",", "."))
        vet = float(macro.get("vet") or 0)
        if 0 <= pct < 50 and abs(vet - pct) > max(1.5, 0.5 * pct):
            return f"op de bon {m.group(1)}% vet, product heeft {vet:g} g vet per 100 g"
    m = _INHOUD_RE.search(t)
    gew = _off_gewicht(p)
    if m and gew > 0:
        getal, eenheid = _num(m.group(1).replace(",", ".")), m.group(2).lower()
        bon_g = getal * {"kg": 1000, "l": 1000, "ltr": 1000, "liter": 1000, "cl": 10}.get(eenheid, 1)
        if bon_g > 0 and not (0.8 <= gew / bon_g <= 1.25):
            return f"op de bon {m.group(0)}, product is {gew:g} g"
    return ""


def kies_off_product(producten: List[Dict[str, Any]], zoekterm: str, bonnaam: str = "",
                     winkel: str = "") -> Optional[Dict[str, Any]]:
    """Kies uit OFF-zoekresultaten het product dat het best bij de bonregel past.
    Nooit een huismerk van een andere winkel; past een getal van de bon (vet %, inhoud) niet, dan 'gok'."""
    vraag = normaliseer_voor_nevo(zoekterm)
    vraag_bon = normaliseer_voor_nevo(bonnaam) if bonnaam else ""
    w_woorden = HUISMERKEN.get(_winkel_sleutel(winkel), ((winkel or "").strip().lower(),) if winkel else ())
    scores: List[Tuple[float, Dict[str, Any]]] = []
    for p in producten:
        m = _off_macro(p)
        pnaam = str(p.get("product_name_nl") or p.get("product_name") or "").strip()
        if m is None or not pnaam:
            continue
        if bonnaam and _ander_huismerk(p, winkel):
            continue
        kandidaat = normaliseer_voor_nevo(pnaam)
        score = float(fuzz.token_set_ratio(vraag, kandidaat))
        if vraag_bon:
            score = max(score, float(fuzz.token_set_ratio(vraag_bon, kandidaat)))
        merken_winkels = f"{p.get('brands') or ''},{p.get('stores') or ''}".lower()
        if w_woorden and any(re.search(r"\b" + re.escape(x) + r"\b", merken_winkels) for x in w_woorden):
            score += 5.0
        if bonnaam and _afwijking_bon(bonnaam, p, m).startswith("op de bon") and "vet" in _afwijking_bon(bonnaam, p, m):
            score -= 15.0  # ander vetpercentage: liever een ander product
        scores.append((min(100.0, score), p))
    if not scores:
        return None
    scores.sort(key=lambda x: -x[0])
    beste, p = scores[0]
    tweede = scores[1][0] if len(scores) > 1 else 0.0
    if beste < 65.0:
        return None
    status = "ok" if beste >= 80.0 and (beste - tweede >= 5.0 or len(scores) == 1) else "gok"
    afwijking = _afwijking_bon(bonnaam, p, _off_macro(p) or {}) if bonnaam else ""
    if afwijking:
        status = "gok"
    pnaam = str(p.get("product_name_nl") or p.get("product_name") or "").strip()
    merk = str(p.get("brands") or "").split(",")[0].strip()
    officieel = pnaam if not merk or merk.lower() in pnaam.lower() else f"{merk} {pnaam}"
    hoeveel = str(p.get("quantity") or "").strip()
    code = str(p.get("code") or "").strip()
    return {
        "macro": _off_macro(p), "status": status, "score": round(beste),
        "naam": officieel, "merk": merk, "inhoud": hoeveel, "gewicht_g": _off_gewicht(p), "ean": code,
        "url": f"https://nl.openfoodfacts.org/product/{code}" if code else "", "afwijking": afwijking,
        "meta": off_meta(p),
    }


def zoek_voeding(
    naam: str,
    winkel: str,
    categorie: str,
    ean: str = "",
    generiek: str = "",
    bonnaam: str = "",
    productgroep_fn: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    gelijkwaardig_fn: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Voedingszoektocht voor onbekende producten (het productgeheugen komt daarvoor).

    Bonregel (bonnaam gegeven): eerst het echte product op Open Food Facts, dan NEVO, dan een
    twijfelachtige OFF-match, en pas daarna een voorlopige categorie-schatting.
    Optioneel (bonregels): productgroep_fn (gecontroleerde producten uit dezelfde productgroep, na het echte
    product) en gelijkwaardig_fn (lokale AI kiest een gelijkwaardig NEVO-product, voor de onzekere NEVO-match).
    Zonder bonnaam (maaltijden): NEVO -> OFF -> categorie.
    """
    zoekterm = (generiek or "").strip() or naam

    def _probeer(fn: Optional[Callable[[], Optional[Dict[str, Any]]]]) -> Optional[Dict[str, Any]]:
        if fn is None:
            return None
        try:
            return fn()
        except Exception as e:  # terugval mag de bon nooit laten mislukken
            log.warning("terugvalstap mislukt: %s", e)
            return None

    def _nevo() -> Optional[Tuple[Dict[str, float], str, str]]:
        hit = zoek_nevo(zoekterm, categorie=categorie)
        if not hit and generiek and generiek.strip() != naam.strip():
            hit = zoek_nevo(naam, categorie=categorie)
        return hit

    if bonnaam:
        prod = zoek_off_product(naam, bonnaam=bonnaam, winkel=winkel)
        if prod and prod["status"] == "ok":
            return {"macro": prod["macro"], "voedingsbron": "OFF", "status": "ok", "reden": "",
                    "ean": prod["ean"], "off": prod}
        pg = _probeer(productgroep_fn)
        if pg:
            return pg
        nevo_hit = _nevo()
        if nevo_hit and nevo_hit[1] == "ok":
            return {"macro": nevo_hit[0], "voedingsbron": "NEVO", "status": "ok", "reden": ""}
        if prod:
            return {"macro": prod["macro"], "voedingsbron": "OFF", "status": "gok", "ean": "", "off": prod,
                    "reden": f"Open Food Facts: lijkt op {prod['naam']} ({prod['score']}%)"
                             + (f", maar {prod['afwijking']}" if prod.get("afwijking") else "") + ", klopt dat?"}
        gw = _probeer(gelijkwaardig_fn)
        if gw:
            return gw
        if nevo_hit:
            macro, status, reden = nevo_hit
            return {"macro": macro, "voedingsbron": "NEVO", "status": status, "reden": reden}
    else:
        nevo_hit = _nevo()
        if nevo_hit:
            macro, status, reden = nevo_hit
            return {"macro": macro, "voedingsbron": "NEVO", "status": status, "reden": reden}
        off_hit = zoek_off(zoekterm, ean=ean)
        if off_hit:
            macro, status, gevonden_ean, _meta = off_hit
            return {
                "macro": macro,
                "voedingsbron": "OFF",
                "status": status,
                "reden": "" if status == "ok" else "geen NEVO-match",
                "ean": gevonden_ean,
            }

    macro = CATEGORIE_GEMIDDELDEN.get(categorie, CATEGORIE_GEMIDDELDEN["Droog"]).copy()
    macro.setdefault("verzadigd", round(macro["vet"] * VERZADIGD_AANDEEL.get(categorie, 0.35), 1))
    return {"macro": macro, "voedingsbron": "categorie", "status": "gok",
            "reden": "voorlopig: niet gevonden, schatting op categorie"}
