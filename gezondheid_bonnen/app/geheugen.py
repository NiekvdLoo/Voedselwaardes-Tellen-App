"""Productgeheugen: basisproducten (zonder merk) met merkvarianten, bonnamen, prijzen en vaste maaltijden.

Twee niveaus:
- basis:   generiek product zonder merk (NEVO-waarden), draagt categorie, subcategorie, portie, deel en soort.
           Een 'gerecht' (bijv. broodje kroket onderweg) is een basis zonder varianten.
- variant: merk of huismerk van één winkel, met eigen voedingswaarden, EAN, verpakking, bonnamen en prijzen.

Bronnen en rangorde (hoog wint, gelijk mag overschrijven):
    hand > etiket = barcode > antigravity > nevo > ai_nuc
Per veld houdt `ai_velden` bij wie het invulde: {"categorie": "nuc" | "antigravity", ...}.
"""
import csv
import io
import json
import logging
import os
import re
import shutil
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .db import DB_PAD, categorie_norm, get_conn, norm_naam

log = logging.getLogger("geheugen")

MACRO_KEYS = ("kcal", "eiwit", "kh", "suiker", "vet", "verzadigd", "vezel", "zout")
BRON_RANG = {"hand": 5, "etiket": 4, "barcode": 4, "antigravity": 3, "nevo": 2, "ai_nuc": 1, "": 0}
BRON_LABEL = {
    "hand": "door jou bevestigd",
    "etiket": "etiketfoto",
    "barcode": "barcode (Open Food Facts)",
    "antigravity": "Antigravity (internet)",
    "nevo": "NEVO",
    "ai_nuc": "voorlopig (lokale AI)",
}
SCHEMA_VERSIE = 2

HUISMERK_WOORDEN = {
    "AH": ("ah ", "albert heijn"),
    "Jumbo": ("jumbo",),
    "Lidl": ("milbona", "combino", "milsani", "pilos", "crownfield", "freeway", "solevita", "lidl"),
    "Aldi": ("aldi", "milsani", "lyttos", "snackfun"),
    "Dirk": ("dirk", "1 de beste"),
}


# --------------------------------------------------------------------------------------------
# Algemeen
# --------------------------------------------------------------------------------------------

def mag_overschrijven(oud: str, nieuw: str) -> bool:
    """Een bron mag een veld alleen overschrijven als de nieuwe bron gelijk of hoger is."""
    return BRON_RANG.get(nieuw or "", 0) >= BRON_RANG.get(oud or "", 0)


def bron_uit_voedingsbron(vb: str, ean: str = "") -> str:
    v = (vb or "").lower()
    if v == "hand":
        return "hand"
    if v == "etiket":
        return "etiket"
    if v == "nevo":
        return "nevo"
    if v == "off":
        return "barcode" if ean else "ai_nuc"
    if v in ("barcode",):
        return "barcode"
    if v == "antigravity":
        return "antigravity"
    return "ai_nuc"


def gelijkenis(a: str, b: str) -> float:
    a, b = norm_naam(a), norm_naam(b)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _nu() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _json(v: Any, default: Any) -> Any:
    if v is None or v == "":
        return default
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except Exception:
        return default


def _titel(s: str) -> str:
    s = " ".join((s or "").split())
    return s[:1].upper() + s[1:] if s else s


def basisnaam_van(naam: str) -> str:
    """Productnaam zonder merk, winkel en hoeveelheid (deterministisch, voor migratie en terugval)."""
    from .voeding import normaliseer_voor_nevo

    s = normaliseer_voor_nevo(naam)
    s = re.sub(r"\b\d+\b", " ", s)
    s = re.sub(r"[^\w\s\-éèëïöüáàç]", " ", s)
    s = " ".join(s.split())
    return _titel(s or naam)


def detecteer_merk(naam: str, winkel: str) -> Tuple[str, str]:
    """Geeft (merk, winkel_voor_variant). Huismerk -> winkel vast; A-merk/merkloos -> winkel leeg."""
    n = f" {(naam or '').lower()} "
    for w, woorden in HUISMERK_WOORDEN.items():
        if any(x in n for x in woorden):
            if winkel and w.lower() == (winkel or "").lower():
                return "Huismerk", w
            if not winkel:
                return "Huismerk", w
    return "", winkel or ""


# --------------------------------------------------------------------------------------------
# Schema en migratie
# --------------------------------------------------------------------------------------------

PRODUCTEN_SQL = """
CREATE TABLE producten (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    niveau TEXT NOT NULL DEFAULT 'variant',
    basis_id INTEGER,
    naam TEXT NOT NULL DEFAULT '',
    naam_norm TEXT NOT NULL DEFAULT '',
    merk TEXT NOT NULL DEFAULT '',
    winkel TEXT NOT NULL DEFAULT '',
    categorie TEXT NOT NULL DEFAULT 'Droog',
    subcategorie TEXT NOT NULL DEFAULT '',
    soort TEXT NOT NULL DEFAULT 'product',
    gewicht_g REAL NOT NULL DEFAULT 0,
    portie_g REAL,
    portie_tekst TEXT NOT NULL DEFAULT '',
    deel_pct REAL,
    kcal REAL NOT NULL DEFAULT 0,
    eiwit REAL NOT NULL DEFAULT 0,
    kh REAL NOT NULL DEFAULT 0,
    suiker REAL NOT NULL DEFAULT 0,
    vet REAL NOT NULL DEFAULT 0,
    verzadigd REAL NOT NULL DEFAULT 0,
    vezel REAL NOT NULL DEFAULT 0,
    zout REAL NOT NULL DEFAULT 0,
    bron TEXT NOT NULL DEFAULT 'ai_nuc',
    bron_url TEXT NOT NULL DEFAULT '',
    bron_datum TEXT NOT NULL DEFAULT '',
    ai_velden TEXT NOT NULL DEFAULT '{}',
    controle_gevraagd INTEGER NOT NULL DEFAULT 0,
    keer_gekocht INTEGER NOT NULL DEFAULT 0,
    keer_gegeten INTEGER NOT NULL DEFAULT 0,
    laatst_gezien TEXT NOT NULL DEFAULT '',
    ean TEXT NOT NULL DEFAULT '',
    houdbaar_dagen INTEGER,
    nutriscore TEXT NOT NULL DEFAULT '',
    ingredienten TEXT NOT NULL DEFAULT '',
    nova_groep INTEGER,
    off_meta TEXT NOT NULL DEFAULT '{}',
    artikelcode TEXT NOT NULL DEFAULT '',
    geen_dubbel TEXT NOT NULL DEFAULT '[]',
    bijgewerkt TEXT NOT NULL DEFAULT '',
    aangemaakt TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

OVERIGE_SQL = """
CREATE TABLE IF NOT EXISTS bonnamen (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES producten(id) ON DELETE CASCADE,
    winkel TEXT NOT NULL DEFAULT '',
    naam_norm TEXT NOT NULL,
    naam_bon TEXT NOT NULL DEFAULT '',
    naam_sleutel TEXT NOT NULL DEFAULT '',
    UNIQUE(winkel, naam_norm)
);
CREATE TABLE IF NOT EXISTS nonfood_bonnamen (
    winkel TEXT NOT NULL DEFAULT '',
    naam_norm TEXT NOT NULL,
    PRIMARY KEY (winkel, naam_norm)
);
CREATE TABLE IF NOT EXISTS prijzen (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES producten(id) ON DELETE CASCADE,
    winkel TEXT NOT NULL DEFAULT '',
    prijs REAL NOT NULL DEFAULT 0,
    datum TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS maaltijd_sjablonen (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    naam_norm TEXT NOT NULL UNIQUE,
    naam TEXT NOT NULL DEFAULT '',
    onderdelen TEXT NOT NULL DEFAULT '[]',
    keer INTEGER NOT NULL DEFAULT 1,
    laatst TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS controle_vragen (
    product_id INTEGER PRIMARY KEY,
    vraag TEXT NOT NULL DEFAULT '',
    datum TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS controle_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER,
    veld TEXT NOT NULL,
    oud TEXT NOT NULL DEFAULT '',
    nieuw TEXT NOT NULL DEFAULT '',
    gelijk INTEGER,
    afwijking_pct REAL,
    datum TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_producten_basis ON producten(basis_id);
CREATE INDEX IF NOT EXISTS idx_producten_niveau ON producten(niveau);
CREATE INDEX IF NOT EXISTS idx_bonnamen_product ON bonnamen(product_id);
CREATE INDEX IF NOT EXISTS idx_prijzen_product ON prijzen(product_id);
"""


def _kolommen(conn, tabel: str) -> List[str]:
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({tabel})").fetchall()]


def _migreer_0533(conn) -> None:
    """0.5.33: houdbaarheid, Nutri-Score en ingrediënten bij producten; genormaliseerde sleutel bij bonnamen."""
    p_cols = _kolommen(conn, "producten")
    for kol, ddl in (("houdbaar_dagen", "INTEGER"), ("nutriscore", "TEXT NOT NULL DEFAULT ''"),
                     ("ingredienten", "TEXT NOT NULL DEFAULT ''")):
        if kol not in p_cols:
            conn.execute(f"ALTER TABLE producten ADD COLUMN {kol} {ddl}")
    if "naam_sleutel" not in _kolommen(conn, "bonnamen"):
        conn.execute("ALTER TABLE bonnamen ADD COLUMN naam_sleutel TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bonnamen_sleutel ON bonnamen(winkel, naam_sleutel)")
    for r in conn.execute("SELECT id, naam_bon, naam_norm FROM bonnamen WHERE naam_sleutel = ''").fetchall():
        sl = bon_sleutel(r["naam_bon"] or r["naam_norm"])
        if sl:
            conn.execute("UPDATE bonnamen SET naam_sleutel = ? WHERE id = ?", (sl, r["id"]))


def _migreer_0535(conn) -> None:
    """0.5.35: categorieën met een eigen spelling ("Maaltijden", "snacks") terug naar de vaste lijst.
    Een onbekende spelling blijft staan (de app toont hem dan gewoon en overschrijft hem niet)."""
    for tabel in ("regels", "producten"):
        for r in conn.execute(f"SELECT DISTINCT categorie FROM {tabel}").fetchall():
            oud = r["categorie"] or ""
            nieuw = categorie_norm(oud)
            if oud and nieuw and nieuw != oud:
                conn.execute(f"UPDATE {tabel} SET categorie = ? WHERE categorie = ?", (nieuw, oud))


def _migreer_0539(conn) -> None:
    """0.5.39: NOVA-groep (1-4) en overige productmetadata (off_meta: allergenen, additieven, keurmerken,
    Green-Score, meta_bron, meta_url, meta_datum). Alleen kolommen erbij; bestaande gegevens blijven staan."""
    p_cols = _kolommen(conn, "producten")
    for kol, ddl in (("nova_groep", "INTEGER"), ("off_meta", "TEXT NOT NULL DEFAULT '{}'")):
        if kol not in p_cols:
            conn.execute(f"ALTER TABLE producten ADD COLUMN {kol} {ddl}")


# ---- 0.5.33: bonnamen normaliseren en voorzichtig fuzzy koppelen -------------------------------------------
FUZZY_ZEKER = 92.0    # rapidfuzz token_sort_ratio: vanaf hier telt een bijna gelijke bonnaam als hetzelfde product
FUZZY_MARGE = 5.0     # ... mits minstens zoveel punten beter dan het op één na beste product
FUZZY_TWIJFEL = 85.0  # 85 tot 92: wel koppelen, maar als twijfel ("lijkt op ..., klopt dat?")

_PRIJS_RE = re.compile(r"(?<![\d.,])(?:€\s*)?\d{1,4}[.,]\d{2}(?![\d.,]*\s*(?:kg|g|gr|gram|ml|cl|l|ltr|liter|%)\b)(?:\s*€|\s*eur\b)?")
_AANTAL_RE = re.compile(r"(?:^|\s)\d{1,2}\s*[x×*](?=\s|$)|(?:^|\s)[x×*]\s*\d{1,2}(?=\s|$)")
_EENHEID_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|gr|gram|g|ml|cl|ltr|liter|l|st|stk|stuks|%)(?=\s|$|\+)")
_LEESTEKEN_RE = re.compile(r"[^\w%+.\s]")


def bon_sleutel(naam: str) -> str:
    """Bonregel genormaliseerd voor koppelen: kleine letters, zonder prijzen, aantallen ("2x") en leestekens.
    Inhoud blijft staan en wordt gelijk geschreven: "1,5 L" -> "1.5l", "500 GR" -> "500g"."""
    s = " " + (naam or "").lower() + " "
    s = _PRIJS_RE.sub(" ", s)
    s = _AANTAL_RE.sub(" ", s)
    s = _LEESTEKEN_RE.sub(" ", s.replace(",", "."))
    eenheid = {"gr": "g", "gram": "g", "ltr": "l", "liter": "l", "stk": "st", "stuks": "st"}
    s = _EENHEID_RE.sub(lambda m: m.group(1) + eenheid.get(m.group(2), m.group(2)), s)
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)  # punten die geen decimaal zijn
    return " ".join(s.split())


def getallen(sleutel: str) -> List[str]:
    """Alle stukjes met een cijfer (inhoud, vet %, 48+): verschillen die nooit fuzzy gelijk mogen worden."""
    return sorted(t for t in sleutel.split() if any(c.isdigit() for c in t))


def migreer_eigen_waarden() -> None:
    """0.5.11: aparte markering "voedingswaarden door Niek zelf ingevuld" op regels en producten.
    Bij het toevoegen blijft alles wat nu blauw/hand is gemarkeerd als eigen (niets verandert vanzelf);
    de eenmalige omzetting via de brievenbus (proefrun eerst) zet het daarna recht."""
    with get_conn() as conn:
        for tabel, voorwaarde in (("regels", "status = 'hand'"), ("producten", "bron = 'hand'")):
            if "eigen_waarden" not in _kolommen(conn, tabel):
                conn.execute(f"ALTER TABLE {tabel} ADD COLUMN eigen_waarden INTEGER NOT NULL DEFAULT 0")
                conn.execute(f"UPDATE {tabel} SET eigen_waarden = 1 WHERE {voorwaarde}")


def init_geheugen() -> Dict[str, Any]:
    """Idempotente migratie naar schema 2. Maakt vóór de eerste migratie een kopie van de database."""
    with get_conn() as conn:
        rij = conn.execute("SELECT waarde FROM instellingen WHERE sleutel = 'schema_versie'").fetchone()
        versie = int(rij["waarde"]) if rij else 1
    if versie >= SCHEMA_VERSIE:
        with get_conn() as conn:
            conn.executescript(OVERIGE_SQL)
            _migreer_0533(conn)
            _migreer_0535(conn)
            _migreer_0539(conn)
        return {"gemigreerd": False}

    # veiligheidskopie
    try:
        if os.path.isfile(DB_PAD):
            kopie = DB_PAD.replace(".db", "") + f"_voor_schema{SCHEMA_VERSIE}.db"
            if not os.path.exists(kopie):
                shutil.copy2(DB_PAD, kopie)
    except OSError as e:
        log.warning("Kon geen veiligheidskopie maken: %s", e)

    conn = get_conn()
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN")
        r_cols = _kolommen(conn, "regels")
        for kol, ddl in (
            ("product_id", "INTEGER"),
            ("verzadigd", "REAL NOT NULL DEFAULT 0"),
            ("herkomst", "TEXT NOT NULL DEFAULT ''"),
            ("bonnaam", "TEXT NOT NULL DEFAULT ''"),
        ):
            if kol not in r_cols:
                conn.execute(f"ALTER TABLE regels ADD COLUMN {kol} {ddl}")

        oude_cache: List[Dict[str, Any]] = []
        if "producten" in [r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
            p_cols = _kolommen(conn, "producten")
            if "niveau" not in p_cols:
                oude_cache = [dict(r) for r in conn.execute("SELECT * FROM producten").fetchall()]
                conn.execute("ALTER TABLE producten RENAME TO producten_oud_v1")
                conn.execute(PRODUCTEN_SQL)
        else:
            conn.execute(PRODUCTEN_SQL)
        for stmt in [s for s in OVERIGE_SQL.split(";") if s.strip()]:
            conn.execute(stmt)

        stats = _migreer_data(conn, oude_cache)
        conn.execute(
            "INSERT INTO instellingen (sleutel, waarde) VALUES ('schema_versie', ?) "
            "ON CONFLICT(sleutel) DO UPDATE SET waarde = excluded.waarde",
            (str(SCHEMA_VERSIE),),
        )
        _migreer_0533(conn)
        _migreer_0535(conn)
        _migreer_0539(conn)
        conn.execute("COMMIT")
        conn.execute("DROP TABLE IF EXISTS producten_oud_v1")
        log.info("Productgeheugen gemigreerd: %s", stats)
        return {"gemigreerd": True, **stats}
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.close()


def _migreer_data(conn, oude_cache: List[Dict[str, Any]]) -> Dict[str, int]:
    """Oude cache + alle bestaande regels -> basis + variant + bonnaam. Geen LLM, deterministisch."""
    from .voeding import zoek_nevo

    n_basis = n_var = n_gekoppeld = 0
    basis_cache: Dict[Tuple[str, str], int] = {}

    def basis_voor(naam: str, categorie: str, macro: Dict[str, float], bron: str, gerecht: bool) -> int:
        nonlocal n_basis
        bn = basisnaam_van(naam)
        key = (norm_naam(bn), categorie)
        if key in basis_cache:
            return basis_cache[key]
        bestaand = conn.execute(
            "SELECT id FROM producten WHERE niveau='basis' AND naam_norm=?", (norm_naam(bn),)
        ).fetchone()
        if bestaand:
            basis_cache[key] = bestaand["id"]
            return bestaand["id"]
        nevo = None if gerecht else zoek_nevo(bn, categorie)
        if nevo:
            m, b_bron = dict(nevo[0]), "nevo"
        else:
            m, b_bron = dict(macro), bron
        ai = {"categorie": "nuc", "subcategorie": "nuc"} if bron != "hand" else {}
        cur = conn.execute(
            """INSERT INTO producten (niveau, naam, naam_norm, categorie, soort,
                   kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout, bron, ai_velden, bijgewerkt)
               VALUES ('basis', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (bn, norm_naam(bn), categorie, "gerecht" if gerecht else "product",
             *[float(m.get(k) or 0) for k in MACRO_KEYS], b_bron, json.dumps(ai), _nu()),
        )
        n_basis += 1
        basis_cache[key] = cur.lastrowid
        return cur.lastrowid

    variant_cache: Dict[Tuple[str, str], int] = {}

    def variant_voor(naam: str, winkel: str, basis_id: int, gewicht: float, macro: Dict[str, float],
                     bron: str, ean: str, artikelcode: str) -> int:
        nonlocal n_var
        key = (norm_naam(naam), (winkel or "").lower())
        if key in variant_cache:
            return variant_cache[key]
        merk, v_winkel = detecteer_merk(naam, winkel)
        ai: Dict[str, str] = {"merk": "nuc", "basis": "nuc"} if bron != "hand" else {}
        if bron == "ai_nuc":
            ai["n"] = "nuc"
        cur = conn.execute(
            """INSERT INTO producten (niveau, basis_id, naam, naam_norm, merk, winkel, gewicht_g,
                   kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout, bron, ai_velden, ean, artikelcode, bijgewerkt)
               VALUES ('variant', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (basis_id, _titel(naam), norm_naam(naam), merk, v_winkel or winkel or "", gewicht,
             *[float(macro.get(k) or 0) for k in MACRO_KEYS], bron, json.dumps(ai), ean or "", artikelcode or "", _nu()),
        )
        vid = cur.lastrowid
        conn.execute(
            "INSERT OR IGNORE INTO bonnamen (product_id, winkel, naam_norm, naam_bon) VALUES (?, ?, ?, ?)",
            (vid, winkel or "", norm_naam(naam), _titel(naam)),
        )
        n_var += 1
        variant_cache[key] = vid
        return vid

    # 1. oude cache (alleen hand-correcties)
    for o in oude_cache:
        macro = {k: float(o.get(k) or 0) for k in MACRO_KEYS if k in o}
        bron = bron_uit_voedingsbron(o.get("voedingsbron") or "", o.get("ean") or "")
        cat = o.get("categorie") or "Droog"
        if (o.get("winkel") or "") == "Uit eten / snack":
            bid = basis_voor(o["naam_norm"], cat, macro, bron, gerecht=cat in ("Maaltijd", "Snack"))
            conn.execute(
                "UPDATE producten SET kcal=?, eiwit=?, kh=?, suiker=?, vet=?, vezel=?, zout=?, bron=? WHERE id=?",
                (*[macro.get(k, 0) for k in ("kcal", "eiwit", "kh", "suiker", "vet", "vezel", "zout")], bron, bid),
            )
            continue
        bid = basis_voor(o["naam_norm"], cat, macro, bron, gerecht=False)
        variant_voor(o["naam_norm"], o.get("winkel") or "", bid, float(o.get("gewicht_g") or 0), macro, bron,
                     o.get("ean") or "", o.get("artikelcode") or "")

    # 2. alle bestaande regels koppelen (bonregels -> variant, maaltijdregels -> basis)
    regels = [dict(r) for r in conn.execute(
        """SELECT r.*, b.winkel AS b_winkel, b.datum AS b_datum, b.soort AS b_soort
           FROM regels r JOIN bonnen b ON b.id = r.bon_id WHERE r.product_id IS NULL"""
    ).fetchall()]
    for r in regels:
        macro = {k: float(r.get(k) or 0) for k in MACRO_KEYS if k in r}
        bron = "hand" if r["status"] == "hand" else (
            bron_uit_voedingsbron(r.get("voedingsbron") or "", r.get("ean") or "") if r["status"] == "ok" else "ai_nuc"
        )
        cat = r.get("categorie") or "Droog"
        if r.get("b_soort") == "maaltijd" or r.get("hand_toegevoegd"):
            bid = basis_voor(r["naam"], cat, macro, bron, gerecht=cat in ("Maaltijd", "Snack"))
            conn.execute(
                "UPDATE producten SET keer_gegeten = keer_gegeten + 1, laatst_gezien = MAX(laatst_gezien, ?) WHERE id = ?",
                (r.get("b_datum") or "", bid),
            )
            conn.execute("UPDATE regels SET product_id=?, herkomst=? WHERE id=?",
                         (bid, "hand" if bron == "hand" else "ai", r["id"]))
        else:
            bid = basis_voor(r["naam"], cat, macro, bron, gerecht=False)
            aantal = max(1, int(r.get("aantal") or 1))
            vid = variant_voor(r["naam"], r.get("b_winkel") or "", bid, float(r.get("gewicht_g") or 0) / aantal,
                               macro, bron, r.get("ean") or "", r.get("artikelcode") or "")
            conn.execute(
                "UPDATE producten SET keer_gekocht = keer_gekocht + 1, laatst_gezien = MAX(laatst_gezien, ?) WHERE id = ?",
                (r.get("b_datum") or "", vid),
            )
            if r.get("prijs"):
                conn.execute("INSERT INTO prijzen (product_id, winkel, prijs, datum) VALUES (?, ?, ?, ?)",
                             (vid, r.get("b_winkel") or "", round(float(r["prijs"]) / aantal, 3), r.get("b_datum") or ""))
            conn.execute("UPDATE regels SET product_id=?, herkomst=?, bonnaam=? WHERE id=?",
                         (vid, "hand" if bron == "hand" else "ai", r["naam"], r["id"]))
        n_gekoppeld += 1
    return {"basisproducten": n_basis, "varianten": n_var, "regels_gekoppeld": n_gekoppeld}


# --------------------------------------------------------------------------------------------
# Lezen
# --------------------------------------------------------------------------------------------

def product(pid: Optional[int]) -> Optional[Dict[str, Any]]:
    if not pid:
        return None
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM producten WHERE id = ?", (pid,)).fetchone()
    return _rij(r) if r else None


def _rij(r: Any) -> Dict[str, Any]:
    d = dict(r)
    d["ai_velden"] = _json(d.get("ai_velden"), {})
    if isinstance(d["ai_velden"], list):  # oud formaat
        d["ai_velden"] = {k: "nuc" for k in d["ai_velden"]}
    d["geen_dubbel"] = _json(d.get("geen_dubbel"), [])
    if "off_meta" in d:
        d["off_meta"] = _json(d.get("off_meta"), {})
        if not isinstance(d["off_meta"], dict):
            d["off_meta"] = {}
    return d


def zoek_bonnaam(winkel: str, *namen: str) -> Optional[Dict[str, Any]]:
    """Exacte treffer op (winkel, genormaliseerde bonnaam). Probeert ook bonnamen zonder winkel."""
    with get_conn() as conn:
        for n in namen:
            nn = norm_naam(n)
            if not nn:
                continue
            r = conn.execute(
                """SELECT p.* FROM bonnamen b JOIN producten p ON p.id = b.product_id
                   WHERE b.naam_norm = ? AND lower(b.winkel) = lower(?)""",
                (nn, winkel or ""),
            ).fetchone()
            if r:
                return _rij(r)
        # 0.5.33: dezelfde regel na normalisatie (zonder prijs, aantal, leestekens; inhoud gelijk geschreven)
        for n in namen:
            sl = bon_sleutel(n)
            if not sl:
                continue
            r = conn.execute(
                """SELECT p.* FROM bonnamen b JOIN producten p ON p.id = b.product_id
                   WHERE b.naam_sleutel = ? AND lower(b.winkel) = lower(?)""",
                (sl, winkel or ""),
            ).fetchone()
            if r:
                return _rij(r)
    return None


def is_nonfood(winkel: str, naam: str) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM nonfood_bonnamen WHERE lower(winkel)=lower(?) AND naam_norm=?",
            (winkel or "", norm_naam(naam)),
        ).fetchone() is not None


def vergeet_nonfood(winkel: str, naam: str) -> int:
    with get_conn() as conn:
        return conn.execute("DELETE FROM nonfood_bonnamen WHERE lower(winkel)=lower(?) AND naam_norm=?",
                            (winkel or "", norm_naam(naam))).rowcount


def nonfood_lijst() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT winkel, naam_norm FROM nonfood_bonnamen ORDER BY winkel, naam_norm")]


def leer_nonfood(winkel: str, naam: str) -> None:
    nn = norm_naam(naam)
    if not nn:
        return
    with get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO nonfood_bonnamen (winkel, naam_norm) VALUES (?, ?)", (winkel or "", nn))


def zoek_bonnaam_fuzzy(winkel: str, naam: str, ean: str = "") -> Optional[Tuple[Dict[str, Any], float, bool]]:
    """Bijna gelijke bonnaam in dezelfde winkel, of dezelfde EAN. Geeft (product, score 0..1, zeker).

    0.5.33: rapidfuzz token_sort_ratio op de genormaliseerde bonregel (bon_sleutel), alleen binnen dezelfde winkel.
    - zeker: score >= FUZZY_ZEKER en minstens FUZZY_MARGE punten beter dan het beste andere product (of dezelfde EAN);
    - twijfel: score >= FUZZY_TWIJFEL;
    - nooit als de getallen verschillen (inhoud, vet %, 48+): "melk 1l" is geen "melk 1.5l".
    """
    from rapidfuzz import fuzz

    with get_conn() as conn:
        if ean and ean.strip().isdigit():
            r = conn.execute("SELECT * FROM producten WHERE niveau='variant' AND ean = ?", (ean.strip(),)).fetchone()
            if r:
                return _rij(r), 1.0, True
        if not winkel:
            return None
        rows = conn.execute(
            "SELECT b.naam_sleutel, b.naam_norm, p.* FROM bonnamen b JOIN producten p ON p.id = b.product_id "
            "WHERE lower(b.winkel) = lower(?)",
            (winkel,),
        ).fetchall()
    vraag = bon_sleutel(naam)
    if not vraag:
        return None
    vraag_getallen = getallen(vraag)
    per_product: Dict[int, Tuple[float, Any]] = {}
    for r in rows:
        kandidaat = r["naam_sleutel"] or bon_sleutel(r["naam_norm"])
        if not kandidaat or getallen(kandidaat) != vraag_getallen:
            continue
        score = float(fuzz.token_sort_ratio(vraag, kandidaat))
        if score > per_product.get(r["id"], (-1.0, None))[0]:
            per_product[r["id"]] = (score, r)
    if not per_product:
        return None
    volgorde = sorted(per_product.values(), key=lambda x: -x[0])
    beste_s, beste = volgorde[0]
    tweede_s = volgorde[1][0] if len(volgorde) > 1 else 0.0
    if beste_s < FUZZY_TWIJFEL:
        return None
    zeker = beste_s >= FUZZY_ZEKER and beste_s - tweede_s >= FUZZY_MARGE
    return _rij(beste), beste_s / 100.0, zeker


def alle_basis() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        return [_rij(r) for r in conn.execute("SELECT * FROM producten WHERE niveau='basis'").fetchall()]


def zoek_basis(naam: str, categorie: str = "", drempel: float = 0.90) -> Optional[Dict[str, Any]]:
    nn = norm_naam(naam)
    if not nn:
        return None
    beste, beste_s = None, 0.0
    for b in alle_basis():
        if b["naam_norm"] == nn:
            return b
        s = gelijkenis(nn, b["naam_norm"])
        if categorie and b["categorie"] != categorie:
            s -= 0.05
        if s > beste_s:
            beste, beste_s = b, s
    return beste if beste is not None and beste_s >= drempel else None


GECONTROLEERDE_BRONNEN = ("antigravity", "etiket", "barcode", "nevo")


def _is_gecontroleerd(p: Dict[str, Any]) -> bool:
    """Waarden die niet meer van een voorlopige schatting komen (geschikt als voorbeeld voor nieuwe producten)."""
    return p.get("bron") in GECONTROLEERDE_BRONNEN or (p.get("bron") == "hand" and bool(p.get("eigen_waarden")))


def _gemiddelde_macro(producten: List[Dict[str, Any]]) -> Dict[str, float]:
    n = max(1, len(producten))
    return {k: round(sum(float(p.get(k) or 0) for p in producten) / n, 2 if k == "zout" else 1) for k in MACRO_KEYS}


def productgroep_van(p: Dict[str, Any]) -> str:
    """Productgroep (subcategorie) van een product, anders die van zijn basisproduct."""
    if p.get("subcategorie"):
        return str(p["subcategorie"])
    b = product(int(p["basis_id"])) if p.get("basis_id") else None
    return str((b or {}).get("subcategorie") or "")


def zonder_productgroep() -> List[Dict[str, Any]]:
    """Varianten met gecontroleerde waarden maar zonder productgroep (voor de wekelijkse controle)."""
    with get_conn() as conn:
        rijen = [_rij(r) for r in conn.execute(
            """SELECT v.* FROM producten v LEFT JOIN producten b ON b.id = v.basis_id
               WHERE v.niveau = 'variant' AND COALESCE(NULLIF(v.subcategorie, ''), b.subcategorie, '') = ''
               ORDER BY v.id"""
        ).fetchall()]
    return [{"id": p["id"], "naam": p["naam"], "basis": (product(p["basis_id"]) or {}).get("naam") if p.get("basis_id") else None,
             "categorie": p["categorie"]} for p in rijen if _is_gecontroleerd(p)]


def waarden_uit_productgroep(basisnaam: str, productgroep: str, categorie: str = "") -> Optional[Dict[str, Any]]:
    """Terugval voor een onbekend product: gecontroleerde producten uit dezelfde productgroep in het geheugen.

    1. hetzelfde basisproduct (bijv. 'Wortels'): gemiddelde van de gecontroleerde varianten, anders de basis zelf;
    2. dezelfde productgroep (subcategorie, bijv. 'Instant noedels'): gemiddelde van de gecontroleerde producten.
    Geeft {"macro", "label", "aantal"} of None.
    """
    with get_conn() as conn:
        rijen = [_rij(r) for r in conn.execute(
            """SELECT v.*, COALESCE(NULLIF(v.subcategorie, ''), b.subcategorie, '') AS groep
               FROM producten v LEFT JOIN producten b ON b.id = v.basis_id
               WHERE v.niveau = 'variant' AND v.kcal > 0"""
        ).fetchall()]
    basis = zoek_basis(basisnaam, categorie) if basisnaam else None
    if basis:
        goed = [v for v in rijen if v.get("basis_id") == basis["id"] and _is_gecontroleerd(v)]
        if goed:
            return {"macro": _gemiddelde_macro(goed), "label": basis["naam"], "aantal": len(goed)}
        if _is_gecontroleerd(basis) and float(basis.get("kcal") or 0) > 0:
            return {"macro": {k: float(basis.get(k) or 0) for k in MACRO_KEYS}, "label": basis["naam"], "aantal": 1}
    pg = norm_naam(productgroep)
    if pg:
        goed = [v for v in rijen if v.get("groep") and gelijkenis(pg, v["groep"]) >= 0.9 and _is_gecontroleerd(v)]
        if goed:
            return {"macro": _gemiddelde_macro(goed), "label": _titel(productgroep), "aantal": len(goed)}
    return None


def vind_voor_maaltijd(naam: str, generiek: str, tekst: str) -> Optional[Tuple[Dict[str, Any], str]]:
    """Maaltijdonderdeel -> (product, herkomst). Merk genoemd -> variant; anders basis (incl. gerechten)."""
    zoek = [x for x in (naam, generiek) if x]
    tekst_l = f" {(tekst or '').lower()} "
    with get_conn() as conn:
        varianten = [_rij(r) for r in conn.execute(
            "SELECT * FROM producten WHERE niveau='variant' AND merk NOT IN ('', 'Huismerk', 'Merkloos')"
        ).fetchall()]
    for v in varianten:
        merk = v["merk"].lower()
        if merk and f" {merk} " in tekst_l or (merk and merk in tekst_l):
            if any(gelijkenis(z, v["naam"]) >= 0.6 or gelijkenis(z, v["naam"].lower().replace(merk, "")) >= 0.8 for z in zoek):
                return v, "geheugen"
    beste, beste_s = None, 0.0
    for b in alle_basis():
        for z in zoek:
            s = gelijkenis(z, b["naam"])
            s += min(0.05, 0.01 * (b.get("keer_gegeten") or 0) + 0.005 * (b.get("keer_gekocht") or 0))
            if s > beste_s:
                beste, beste_s = b, s
    if beste is not None and beste_s >= 0.85:
        return beste, "geheugen"
    return None


# --------------------------------------------------------------------------------------------
# Schrijven / leren
# --------------------------------------------------------------------------------------------

def maak_basis(naam: str, categorie: str, macro: Dict[str, float], bron: str, subcategorie: str = "",
               soort: str = "product", ai_door: str = "nuc") -> Dict[str, Any]:
    from .voeding import zoek_nevo

    categorie = categorie_norm(categorie, categorie or "Droog")  # 0.5.35: vaste spelling
    bestaand = zoek_basis(naam, categorie)
    if bestaand:
        return bestaand
    m, b_bron = dict(macro), bron
    if soort != "gerecht" and bron in ("ai_nuc", ""):
        nevo = zoek_nevo(naam, categorie)
        if nevo and nevo[1] == "ok":
            m, b_bron = dict(nevo[0]), "nevo"
    ai = {} if bron == "hand" else {"categorie": ai_door, "subcategorie": ai_door}
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO producten (niveau, naam, naam_norm, categorie, subcategorie, soort,
                   kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout, bron, ai_velden, bijgewerkt)
               VALUES ('basis', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (_titel(naam), norm_naam(naam), categorie, subcategorie or "", soort,
             *[float(m.get(k) or 0) for k in MACRO_KEYS], b_bron, json.dumps(ai), _nu()),
        )
        pid = cur.lastrowid
    return product(pid)  # type: ignore[return-value]


def maak_variant(basis_id: int, naam: str, merk: str, winkel: str, gewicht_g: float, macro: Dict[str, float],
                 bron: str, ean: str = "", artikelcode: str = "", ai_door: str = "nuc",
                 categorie: str = "") -> Dict[str, Any]:
    """Nieuwe variant, of hergebruik een bijna gelijke variant (zelfde basis, merk en winkel).
    0.5.41: een nieuwe variant krijgt [categorie], anders die van het basisproduct (niet meer stil 'Droog')."""
    with get_conn() as conn:
        kandidaten = [_rij(r) for r in conn.execute(
            "SELECT * FROM producten WHERE niveau='variant' AND basis_id=? AND lower(merk)=lower(?) AND lower(winkel)=lower(?)",
            (basis_id, merk or "", winkel or ""),
        ).fetchall()]
    for k in kandidaten:
        if gelijkenis(k["naam"], naam) >= 0.92 or (ean and k["ean"] == ean):
            return k
    ai: Dict[str, str] = {} if bron == "hand" else {"merk": ai_door, "basis": ai_door}
    if bron == "ai_nuc":
        ai["n"] = "nuc"
    basis = product(basis_id) or {}
    cat = categorie_norm(categorie, "") or categorie_norm(basis.get("categorie"), "") or "Droog"
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO producten (niveau, basis_id, naam, naam_norm, merk, winkel, categorie, gewicht_g,
                   kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout, bron, ai_velden, ean, artikelcode, bijgewerkt)
               VALUES ('variant', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (basis_id, _titel(naam), norm_naam(naam), merk or "", winkel or "", cat, float(gewicht_g or 0),
             *[float(macro.get(k) or 0) for k in MACRO_KEYS], bron, json.dumps(ai), ean or "", artikelcode or "", _nu()),
        )
        pid = cur.lastrowid
    return product(pid)  # type: ignore[return-value]


def koppel_bonnaam(product_id: int, winkel: str, naam_bon: str) -> bool:
    """Bonnaam aan variant koppelen. Huismerk: alleen bonnamen van de eigen winkel."""
    nn = norm_naam(naam_bon)
    if not nn:
        return False
    p = product(product_id)
    if not p or p["niveau"] != "variant":
        return False
    if p["winkel"] and winkel and p["winkel"].lower() != winkel.lower():
        return False
    with get_conn() as conn:
        bestaat = conn.execute(
            "SELECT product_id FROM bonnamen WHERE lower(winkel)=lower(?) AND naam_norm=?", (winkel or "", nn)
        ).fetchone()
        if bestaat:
            return bestaat["product_id"] == product_id
        conn.execute("INSERT INTO bonnamen (product_id, winkel, naam_norm, naam_bon, naam_sleutel) VALUES (?, ?, ?, ?, ?)",
                     (product_id, winkel or "", nn, naam_bon.strip(), bon_sleutel(naam_bon)))
    return True


def verplaats_bonnaam(product_id: int, winkel: str, naam_bon: str) -> None:
    """Deze bonnaam hoort voortaan bij dit product (ook als hij eerder aan een ander product hing)."""
    nn = norm_naam(naam_bon)
    if not nn:
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM bonnamen WHERE lower(winkel)=lower(?) AND naam_norm=?", (winkel or "", nn))
        conn.execute("INSERT INTO bonnamen (product_id, winkel, naam_norm, naam_bon, naam_sleutel) VALUES (?, ?, ?, ?, ?)",
                     (product_id, winkel or "", nn, naam_bon.strip(), bon_sleutel(naam_bon)))


def zet_off_info(product_id: Optional[int], ean: str = "", meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """0.5.33: na een Open Food Facts-match of -controle de barcode en metadata bij de variant bewaren.
    De EAN alleen als het veld nog leeg is en geen ander product hem al heeft. Nutri-Score, ingrediënten en
    (0.5.39) NOVA-groep, allergenen, additieven, keurmerken en Green-Score zijn alleen metadata; ze tellen nergens mee.
    0.5.39: is de metadata eerder van de winkelsite gehaald (off_meta.meta_bron = "winkel", of 0.5.41 "definitie"), dan vult OFF alleen
    lege velden aan en overschrijft het niets (zelfde rangorde als bij de voedingswaarden: winkel gaat voor)."""
    p = product(product_id) if product_id else None
    if not p or p["niveau"] != "variant":
        return {}
    sets: Dict[str, Any] = {}
    ean = (ean or "").strip()
    if ean.isdigit() and not (p.get("ean") or "").strip():
        with get_conn() as conn:
            al = conn.execute("SELECT 1 FROM producten WHERE ean = ? AND id != ?", (ean, p["id"])).fetchone()
        if not al:
            sets["ean"] = ean
    meta = {k: v for k, v in (meta or {}).items() if k in OFF_INFO_VELDEN}
    schoon, _ = schoon_metavelden(meta)
    oud_meta = dict(p.get("off_meta") or {})
    winkel_eerst = oud_meta.get("meta_bron") in META_BRON_BESCHERMD  # 0.5.41: ook "definitie"
    nieuw_meta = dict(oud_meta)
    for k, v in schoon.items():
        if k == "meta_url" or v in (None, "", []):
            continue  # OFF zonder waarde wist nooit iets; de link hoort bij meta_bron (hieronder)
        huidig = oud_meta.get(k) if k in OFF_META_KEYS else p.get(k)
        if winkel_eerst and huidig not in (None, "", []):
            continue
        if k in OFF_META_KEYS:
            if huidig != v:
                nieuw_meta[k] = v
        elif huidig != v:
            sets[k] = v
    if nieuw_meta != oud_meta or any(k in sets for k in ("nutriscore", "ingredienten", "nova_groep")):
        if not winkel_eerst:
            nieuw_meta["meta_bron"] = "off"
            if meta.get("meta_url"):
                nieuw_meta["meta_url"] = str(meta["meta_url"])[:META_URL_MAX]
        nieuw_meta["meta_datum"] = date.today().isoformat()
        sets["off_meta"] = nieuw_meta
    if sets:
        args = [json.dumps(v, ensure_ascii=False) if k == "off_meta" else v for k, v in sets.items()]
        with get_conn() as conn:
            conn.execute(f"UPDATE producten SET {', '.join(f'{k} = ?' for k in sets)}, bijgewerkt = ? WHERE id = ?",
                         (*args, _nu(), p["id"]))
    return sets


def zet_bron_url(product_id: int, url: str) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE producten SET bron_url=?, bron_datum=? WHERE id=?", (url or "", date.today().isoformat(), product_id))


def registreer_aankoop(product_id: int, winkel: str, prijs: float, datum: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE producten SET keer_gekocht = keer_gekocht + 1, laatst_gezien = MAX(laatst_gezien, ?) WHERE id = ?",
            (datum or "", product_id),
        )
        if prijs and prijs > 0:
            conn.execute("INSERT INTO prijzen (product_id, winkel, prijs, datum) VALUES (?, ?, ?, ?)",
                         (product_id, winkel or "", round(prijs, 3), datum or ""))


def eenheidsprijs(product_id: int, winkel: str) -> Optional[float]:
    """Laatst bekende prijs per stuk/pak in deze winkel (voor het aantal op bonnen zonder taalmodel)."""
    with get_conn() as conn:
        r = conn.execute(
            "SELECT prijs FROM prijzen WHERE product_id=? AND lower(winkel)=lower(?) AND prijs > 0 "
            "ORDER BY datum DESC, id DESC LIMIT 1",
            (product_id, winkel or ""),
        ).fetchone()
    return float(r["prijs"]) if r else None


def recente_prijzen(product_id: int, winkel: str, n: int = 5) -> List[float]:
    """De laatste n stukprijzen van dit product in deze winkel (nieuwste eerst)."""
    with get_conn() as conn:
        rijen = conn.execute(
            "SELECT prijs FROM prijzen WHERE product_id=? AND lower(winkel)=lower(?) AND prijs > 0 "
            "ORDER BY datum DESC, id DESC LIMIT ?",
            (product_id, winkel or "", n),
        ).fetchall()
    return [float(r["prijs"]) for r in rijen]


def registreer_gegeten(product_id: int, datum: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE producten SET keer_gegeten = keer_gegeten + 1, laatst_gezien = MAX(laatst_gezien, ?) WHERE id = ?",
            (datum or "", product_id),
        )


def leer_nieuw_uit_bon(g: Dict[str, Any], winkel: str, categorie: str, gewicht_g: float, aantal: int,
                       macro: Dict[str, float], voedingsbron: str, ean: str = "") -> Dict[str, Any]:
    """Onbekende bonregel -> basis (zoek of maak) + variant + bonnaam."""
    omschr = str(g.get("omschrijving") or "").strip()
    naam_voluit = str(g.get("naam_voluit") or omschr).strip()
    basisnaam = str(g.get("basisnaam") or "").strip() or basisnaam_van(str(g.get("generiek") or naam_voluit))
    sub = str(g.get("subcategorie") or "").strip()
    merk_llm = str(g.get("merk") or "").strip()
    bron = bron_uit_voedingsbron(voedingsbron, ean)

    basis = maak_basis(basisnaam, categorie, macro, "ai_nuc", subcategorie=sub)
    if sub and not basis.get("subcategorie"):
        werk_bij(basis["id"], {"subcategorie": sub}, "ai_nuc")

    merk_det, winkel_det = detecteer_merk(f"{omschr} {naam_voluit}", winkel)
    merk = merk_llm or merk_det
    if merk.lower() in ("huismerk", "") or merk_det == "Huismerk":
        v_winkel = winkel or winkel_det
        merk = merk if merk else ("Huismerk" if merk_det else "")
    else:
        v_winkel = ""  # A-merk: alle winkels
    variant = maak_variant(basis["id"], naam_voluit, merk, v_winkel, gewicht_g / max(1, aantal), macro, bron, ean=ean,
                           categorie=categorie)  # 0.5.41
    koppel_bonnaam(variant["id"], winkel, omschr or naam_voluit)
    return variant


INGREDIENTEN_MAX = 500  # tekens, net als bij Open Food Facts (zet_off_info)
META_LIJST_MAX = 30     # 0.5.39: max. aantal allergenen/additieven/keurmerken
META_ITEM_MAX = 60      # ... en tekens per item
META_URL_MAX = 300
GREEN_SCORES = ("a-plus", "a", "b", "c", "d", "e", "f")  # Green-Score (OFF, voorheen Eco-Score)
META_BRONNEN = ("winkel", "off", "definitie")  # 0.5.41: definitie = per definitie onbewerkt vers (bijv. NOVA 1)
META_BRON_BESCHERMD = ("winkel", "definitie")  # OFF vult dan alleen lege velden aan
OFF_META_KEYS = ("allergenen", "additieven", "keurmerken", "green_score", "meta_bron", "meta_url")  # in off_meta (JSON)
OFF_INFO_VELDEN = ("nutriscore", "ingredienten", "nova_groep", "allergenen", "additieven", "keurmerken",
                   "green_score", "meta_url")  # wat zet_off_info van Open Food Facts overneemt


def _meta_lijst(waarde: Any) -> Optional[List[str]]:
    """Lijst (of komma-tekst) naar schone lijst unieke korte teksten; None als het geen lijst/tekst is."""
    if isinstance(waarde, str):
        waarde = waarde.split(",")
    if not isinstance(waarde, list) or any(isinstance(x, (dict, list)) for x in waarde):
        return None
    uit: List[str] = []
    for x in waarde:
        t = " ".join(str(x if x is not None else "").split())[:META_ITEM_MAX]
        if t and t not in uit:
            uit.append(t)
    return uit[:META_LIJST_MAX]


def schoon_metavelden(velden: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """0.5.37: Nutri-Score (a-e, kleine letter; leeg = wissen) en ingrediënten (ingekort tot 500 tekens) controleren.
    0.5.39: ook nova_groep (1-4; leeg/null = wissen), allergenen/additieven/keurmerken (lijsten), green_score
    (a-plus, a-f; leeg = wissen), meta_bron (winkel/off; 0.5.41 ook definitie) en meta_bron_url (wordt meta_url).
    Geeft (velden, genegeerd): een ongeldige waarde valt weg en staat in genegeerd, zodat de brievenbus het kan melden."""
    uit = dict(velden)
    genegeerd: List[str] = []
    if "nutriscore" in uit:
        ns = str(uit["nutriscore"] or "").strip().lower()
        if ns in ("", "a", "b", "c", "d", "e"):
            uit["nutriscore"] = ns
        else:
            uit.pop("nutriscore")
            genegeerd.append(f"nutriscore '{velden['nutriscore']}' (alleen a-e)")
    if "ingredienten" in uit:
        uit["ingredienten"] = " ".join(str(uit["ingredienten"] or "").split())[:INGREDIENTEN_MAX]
    if "nova_groep" in uit:
        v = uit["nova_groep"]
        if v is None or (isinstance(v, str) and not v.strip()):
            uit["nova_groep"] = None
        else:
            try:
                n = int(str(v).strip()) if not isinstance(v, bool) else 0
            except ValueError:
                n = 0
            if 1 <= n <= 4:
                uit["nova_groep"] = n
            else:
                uit.pop("nova_groep")
                genegeerd.append(f"nova_groep '{v}' (alleen 1-4)")
    for k in ("allergenen", "additieven", "keurmerken"):
        if k in uit:
            lijst = _meta_lijst(uit[k]) if uit[k] is not None else []
            if lijst is None:
                uit.pop(k)
                genegeerd.append(f"{k} (geen lijst)")
            else:
                uit[k] = lijst
    if "green_score" in uit:
        gs = str(uit["green_score"] or "").strip().lower().replace(" ", "")
        gs = {"a+": "a-plus", "aplus": "a-plus", "unknown": "", "not-applicable": ""}.get(gs, gs)
        if gs == "" or gs in GREEN_SCORES:
            uit["green_score"] = gs
        else:
            uit.pop("green_score")
            genegeerd.append(f"green_score '{velden['green_score']}' (alleen a-plus, a-f)")
    if "meta_bron" in uit:
        mb = str(uit["meta_bron"] or "").strip().lower()
        if mb in META_BRONNEN:
            uit["meta_bron"] = mb
        else:
            uit.pop("meta_bron")
            genegeerd.append(f"meta_bron '{velden['meta_bron']}' (alleen winkel, off of definitie)")
    if "meta_bron_url" in uit:
        url = str(uit.pop("meta_bron_url") or "").strip()
        if url == "" or url.startswith(("https://", "http://")):
            uit["meta_url"] = url[:META_URL_MAX]
        else:
            genegeerd.append("meta_bron_url (geen http(s)-link)")
    if "meta_url" in uit:
        url = str(uit["meta_url"] or "").strip()
        if url == "" or url.startswith(("https://", "http://")):
            uit["meta_url"] = url[:META_URL_MAX]
        else:
            uit.pop("meta_url")
    return uit, genegeerd


def werk_bij(pid: int, velden: Dict[str, Any], bron: str, bron_url: str = "", forceer: bool = False) -> Dict[str, Any]:
    """Velden bijwerken met respect voor de rangorde. Geeft de gewijzigde velden terug."""
    p = product(pid)
    if not p:
        return {}
    velden, _ = schoon_metavelden(velden)
    ai = dict(p["ai_velden"])
    door = {"ai_nuc": "nuc", "antigravity": "antigravity"}.get(bron)
    gewijzigd: Dict[str, Any] = {}
    sets: List[str] = []
    args: List[Any] = []

    if velden.get("categorie"):
        velden = {**velden, "categorie": categorie_norm(velden["categorie"], velden["categorie"])}  # 0.5.35
    macro_nieuw = {k: velden[k] for k in MACRO_KEYS if k in velden and velden[k] is not None}
    if macro_nieuw:
        # "door jou bevestigd" zonder zelf ingevulde waarden (knop "klopt"): de waarden komen nog van een
        # schatting, dus een controle mag ze verbeteren (lokale AI niet)
        oud_bron = "nevo" if p["bron"] == "hand" and not p.get("eigen_waarden") else p["bron"]
        if forceer or mag_overschrijven(oud_bron, bron):
            for k, v in macro_nieuw.items():
                if abs(float(v) - float(p.get(k) or 0)) > 1e-6:
                    gewijzigd[k] = float(v)
                sets.append(f"{k} = ?")
                args.append(float(v))
            sets.append("bron = ?")
            args.append(bron)
            if "eigen_waarden" in p:
                sets.append("eigen_waarden = ?")
                args.append(1 if bron == "hand" else 0)
            if bron == "antigravity":
                sets += ["bron_url = ?", "bron_datum = ?"]
                args += [bron_url, date.today().isoformat()]
            if door:
                ai["n"] = door
            else:
                ai.pop("n", None)

    veld_map = {"naam": "naam", "merk": "merk", "winkel": "winkel", "categorie": "categorie",
                "subcategorie": "subcategorie", "soort": "soort", "gewicht_g": "gewicht_g", "portie_g": "portie_g",
                "portie_tekst": "portie_tekst", "deel_pct": "deel_pct", "ean": "ean", "artikelcode": "artikelcode",
                "basis_id": "basis_id", "houdbaar_dagen": "houdbaar_dagen",
                "nutriscore": "nutriscore", "ingredienten": "ingredienten",  # 0.5.37
                "nova_groep": "nova_groep"}  # 0.5.39
    for k, kol in veld_map.items():
        if k not in velden:
            continue
        ai_key = "basis" if k == "basis_id" else k
        huidige_door = ai.get(ai_key)
        # een veld dat door jou (hand) is gezet heeft geen ai-markering; AI mag dat niet overschrijven
        if not forceer and door and huidige_door is None and p.get(kol) not in (None, "", 0) and k in (
            "categorie", "subcategorie", "merk", "basis_id"
        ) and p["bron"] == "hand":
            continue
        if door == "nuc" and huidige_door == "antigravity":
            continue
        v = velden[k]
        if p.get(kol) != v:
            gewijzigd[k] = v
        sets.append(f"{kol} = ?")
        args.append(v)
        if k == "naam":
            sets.append("naam_norm = ?")
            args.append(norm_naam(v))
        if ai_key in ("categorie", "subcategorie", "merk", "basis"):
            if door:
                ai[ai_key] = door
            else:
                ai.pop(ai_key, None)

    # 0.5.39: overige metadata in off_meta (JSON); leeg (""/[]) = wissen
    meta_nieuw = {k: velden[k] for k in OFF_META_KEYS if k in velden}
    if meta_nieuw:
        oud_meta = dict(p.get("off_meta") or {})
        nieuw_meta = dict(oud_meta)
        for k, v in meta_nieuw.items():
            if v in (None, "", []):
                nieuw_meta.pop(k, None)
            else:
                nieuw_meta[k] = v
        if nieuw_meta != oud_meta:
            nieuw_meta["meta_datum"] = date.today().isoformat()
            gewijzigd.update({k: v for k, v in meta_nieuw.items() if oud_meta.get(k) != nieuw_meta.get(k)})
            sets.append("off_meta = ?")
            args.append(json.dumps(nieuw_meta, ensure_ascii=False))

    if not sets:
        return {}
    sets += ["ai_velden = ?", "bijgewerkt = ?"]
    args += [json.dumps(ai), _nu(), pid]
    with get_conn() as conn:
        conn.execute(f"UPDATE producten SET {', '.join(sets)} WHERE id = ?", args)
    return gewijzigd


def bevestig_ai(pid: int) -> None:
    p = product(pid)
    if not p:
        return
    nieuwe_bron = "hand" if p["bron"] in ("ai_nuc", "") else p["bron"]
    with get_conn() as conn:
        conn.execute("UPDATE producten SET ai_velden='{}', bron=?, controle_gevraagd=0, bijgewerkt=? WHERE id=?",
                     (nieuwe_bron, _nu(), pid))


def leer_van_regel(oud: Dict[str, Any], nieuw: Dict[str, Any], leer_gewicht: bool = True) -> Optional[int]:
    """Correctie in de bon-editor -> product bijwerken (bron hand). Geeft product_id terug."""
    pid = oud.get("product_id")
    p = product(pid)
    is_maaltijd = bool(oud.get("hand_toegevoegd"))
    if not p:
        # nog geen product: maak er een (bron hand)
        macro = {k: float(nieuw.get(k) or 0) for k in MACRO_KEYS if k in nieuw}
        if is_maaltijd:
            soort = "gerecht" if nieuw.get("categorie") in ("Maaltijd", "Snack") else "product"
            p = maak_basis(nieuw["naam"], nieuw["categorie"], macro, "hand", soort=soort)
        else:
            g = {"omschrijving": oud.get("bonnaam") or oud.get("naam"), "naam_voluit": nieuw["naam"]}
            aantal = max(1, int(oud.get("aantal") or 1))
            p = leer_nieuw_uit_bon(g, oud.get("winkel") or "", nieuw["categorie"], float(nieuw.get("gewicht_g") or 0),
                                   aantal, macro, "hand", ean=nieuw.get("ean") or "")
        pid = p["id"]

    basis_id = p["id"] if p["niveau"] == "basis" else p["basis_id"]
    macro_gewijzigd = any(abs(float(nieuw.get(k) or 0) - float(oud.get(k) or 0)) > 0.05 for k in MACRO_KEYS if k in nieuw)
    if macro_gewijzigd:
        werk_bij(pid, {k: float(nieuw.get(k) or 0) for k in MACRO_KEYS if k in nieuw}, "hand")
    if nieuw.get("categorie") and nieuw["categorie"] != oud.get("categorie") and basis_id:
        werk_bij(basis_id, {"categorie": nieuw["categorie"]}, "hand")
    if nieuw.get("naam") and nieuw["naam"] != oud.get("naam") and p["niveau"] == "variant":
        werk_bij(pid, {"naam": nieuw["naam"]}, "hand")
    if nieuw.get("ean") and nieuw["ean"] != oud.get("ean") and p["niveau"] == "variant":
        werk_bij(pid, {"ean": nieuw["ean"]}, "hand")
    g_oud, g_nieuw = float(oud.get("gewicht_g") or 0), float(nieuw.get("gewicht_g") or 0)
    if g_nieuw > 0 and abs(g_nieuw - g_oud) > 0.5:
        if is_maaltijd:
            doel = pid
            werk_bij(doel, {"portie_g": g_nieuw, "portie_tekst": f"{round(g_nieuw)} g"}, "hand")
        elif leer_gewicht and p["niveau"] == "variant":
            werk_bij(pid, {"gewicht_g": g_nieuw / max(1, int(oud.get("aantal") or 1))}, "hand")
    # alles wat je bekeken en opgeslagen hebt geldt als bevestigd
    if p["niveau"] == "variant" and oud.get("bonnaam"):
        koppel_bonnaam(pid, oud.get("winkel") or "", oud["bonnaam"])
    return pid


# --------------------------------------------------------------------------------------------
# Vaste maaltijden
# --------------------------------------------------------------------------------------------

def sjabloon_voor_tekst(tekst: str) -> Optional[Dict[str, Any]]:
    nn = norm_naam(tekst)
    if not nn:
        return None
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM maaltijd_sjablonen WHERE keer >= 2").fetchall()]
    beste, beste_s = None, 0.0
    for r in rows:
        s = 1.0 if r["naam_norm"] == nn else gelijkenis(nn, r["naam_norm"])
        if s > beste_s:
            beste, beste_s = r, s
    if beste and beste_s >= 0.9:
        beste["onderdelen"] = _json(beste["onderdelen"], [])
        return beste
    return None


def registreer_combinatie(tekst: str, onderdelen: List[Dict[str, Any]], forceer: bool = False) -> Optional[Dict[str, Any]]:
    """Zelfde combinatie voor de 2e keer -> vaste maaltijd (keer >= 2)."""
    nn = norm_naam(tekst)
    if not nn or not onderdelen:
        return None
    ond = sorted(({"product_id": int(o["product_id"]), "gram": float(o["gram"])} for o in onderdelen if o.get("product_id")),
                 key=lambda x: x["product_id"])
    if not ond:
        return None
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM maaltijd_sjablonen WHERE naam_norm = ?", (nn,)).fetchone()
        if r:
            oude_ids = sorted(o["product_id"] for o in _json(r["onderdelen"], []))
            keer = r["keer"] + 1 if oude_ids == [o["product_id"] for o in ond] else 1
            if forceer:
                keer = max(keer, 2)
            conn.execute("UPDATE maaltijd_sjablonen SET onderdelen=?, keer=?, laatst=? WHERE id=?",
                         (json.dumps(ond), keer, date.today().isoformat(), r["id"]))
        else:
            conn.execute("INSERT INTO maaltijd_sjablonen (naam_norm, naam, onderdelen, keer, laatst) VALUES (?, ?, ?, ?, ?)",
                         (nn, _titel(tekst), json.dumps(ond), 2 if forceer else 1, date.today().isoformat()))
        r = conn.execute("SELECT * FROM maaltijd_sjablonen WHERE naam_norm = ?", (nn,)).fetchone()
    return dict(r) if r else None


# --------------------------------------------------------------------------------------------
# Dubbelen en samenvoegen
# --------------------------------------------------------------------------------------------

def dubbel_paren() -> List[Tuple[int, int]]:
    with get_conn() as conn:
        alle = [_rij(r) for r in conn.execute("SELECT * FROM producten").fetchall()]
    paren: List[Tuple[int, int]] = []
    var = [p for p in alle if p["niveau"] == "variant"]
    groepen: Dict[Tuple[Any, str, str], List[Dict[str, Any]]] = {}
    for v in var:
        groepen.setdefault((v["basis_id"], v["merk"].lower(), v["winkel"].lower()), []).append(v)
    for lijst in groepen.values():
        for i in range(len(lijst)):
            for j in range(i + 1, len(lijst)):
                a, b = lijst[i], lijst[j]
                if b["id"] in a["geen_dubbel"] or a["id"] in b["geen_dubbel"]:
                    continue
                if (a["ean"] and a["ean"] == b["ean"]) or gelijkenis(a["naam"], b["naam"]) >= 0.85:
                    paren.append((a["id"], b["id"]))
    eans: Dict[str, List[int]] = {}
    for v in var:
        if v["ean"]:
            eans.setdefault(v["ean"], []).append(v["id"])
    for ids in eans.values():
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                if (ids[i], ids[j]) not in paren:
                    paren.append((ids[i], ids[j]))
    bas = [p for p in alle if p["niveau"] == "basis"]
    for i in range(len(bas)):
        for j in range(i + 1, len(bas)):
            a, b = bas[i], bas[j]
            if a["categorie"] != b["categorie"] or b["id"] in a["geen_dubbel"] or a["id"] in b["geen_dubbel"]:
                continue
            if gelijkenis(a["naam"], b["naam"]) >= 0.90:
                paren.append((a["id"], b["id"]))
    return paren


def geen_dubbel(a: int, b: int) -> None:
    for x, y in ((a, b), (b, a)):
        p = product(x)
        if not p:
            continue
        lijst = sorted(set(p["geen_dubbel"]) | {y})
        with get_conn() as conn:
            conn.execute("UPDATE producten SET geen_dubbel=? WHERE id=?", (json.dumps(lijst), x))


def samenvoegen(houd: int, weg: int) -> Dict[str, Any]:
    ph, pw = product(houd), product(weg)
    if not ph or not pw or houd == weg:
        raise ValueError("Onbekend product")
    if ph["niveau"] != pw["niveau"]:
        raise ValueError("Alleen twee varianten of twee basisproducten samenvoegen")
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        conn.execute(
            """UPDATE OR IGNORE bonnamen SET product_id=? WHERE product_id=?""", (houd, weg)
        )
        conn.execute("DELETE FROM bonnamen WHERE product_id=?", (weg,))
        conn.execute("UPDATE prijzen SET product_id=? WHERE product_id=?", (houd, weg))
        conn.execute("UPDATE regels SET product_id=? WHERE product_id=?", (houd, weg))
        if ph["niveau"] == "basis":
            conn.execute("UPDATE producten SET basis_id=? WHERE basis_id=?", (houd, weg))
        conn.execute(
            "UPDATE producten SET keer_gekocht=keer_gekocht+?, keer_gegeten=keer_gegeten+?, "
            "laatst_gezien=MAX(laatst_gezien, ?), ean=CASE WHEN ean='' THEN ? ELSE ean END, bijgewerkt=? WHERE id=?",
            (pw["keer_gekocht"], pw["keer_gegeten"], pw["laatst_gezien"], pw["ean"], _nu(), houd),
        )
        for s in conn.execute("SELECT id, onderdelen FROM maaltijd_sjablonen").fetchall():
            ond = _json(s["onderdelen"], [])
            if any(o.get("product_id") == weg for o in ond):
                for o in ond:
                    if o.get("product_id") == weg:
                        o["product_id"] = houd
                conn.execute("UPDATE maaltijd_sjablonen SET onderdelen=? WHERE id=?", (json.dumps(ond), s["id"]))
        conn.execute("DELETE FROM producten WHERE id=?", (weg,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return product(houd) or {}


def verwijder_product(pid: int) -> Dict[str, Any]:
    """Product uit het geheugen halen. Regels blijven bestaan (met hun eigen voedingswaarden), alleen de koppeling vervalt."""
    p = product(pid)
    if not p:
        raise ValueError("Onbekend product")
    conn = get_conn()
    try:
        if p["niveau"] == "basis":
            n_var = conn.execute("SELECT COUNT(*) FROM producten WHERE basis_id=?", (pid,)).fetchone()[0]
            if n_var:
                raise ValueError(f"Dit basisproduct heeft nog {n_var} merkvariant(en). Verwijder of verplaats die eerst.")
        conn.execute("BEGIN")
        n_regels = conn.execute("UPDATE regels SET product_id=NULL WHERE product_id=?", (pid,)).rowcount
        conn.execute("DELETE FROM bonnamen WHERE product_id=?", (pid,))
        conn.execute("DELETE FROM prijzen WHERE product_id=?", (pid,))
        conn.execute("DELETE FROM controle_log WHERE product_id=?", (pid,))
        n_sj = 0
        for s in conn.execute("SELECT id, onderdelen FROM maaltijd_sjablonen").fetchall():
            if any(o.get("product_id") == pid for o in _json(s["onderdelen"], [])):
                conn.execute("DELETE FROM maaltijd_sjablonen WHERE id=?", (s["id"],))
                n_sj += 1
        conn.execute("DELETE FROM producten WHERE id=?", (pid,))
        conn.execute("COMMIT")
    except ValueError:
        raise
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {"ok": True, "naam": p["naam"], "regels_ontkoppeld": n_regels, "sjablonen_weg": n_sj}


def gemiddelde_van_varianten(basis_id: int) -> Dict[str, Any]:
    with get_conn() as conn:
        var = [dict(r) for r in conn.execute("SELECT * FROM producten WHERE basis_id=?", (basis_id,)).fetchall()]
    if not var:
        return {}
    gem = {k: round(sum(float(v.get(k) or 0) for v in var) / len(var), 2) for k in MACRO_KEYS}
    werk_bij(basis_id, gem, "hand", forceer=True)
    return gem


# --------------------------------------------------------------------------------------------
# Overzicht, statistiek, export, controleronde
# --------------------------------------------------------------------------------------------

def lijst(categorie: str = "", ai: str = "", dubbel: bool = False, alleen_ik: bool = False, q: str = "") -> Dict[str, Any]:
    with get_conn() as conn:
        alle = [_rij(r) for r in conn.execute("SELECT * FROM producten ORDER BY naam COLLATE NOCASE").fetchall()]
        bonnamen = [dict(r) for r in conn.execute("SELECT * FROM bonnamen ORDER BY winkel, naam_bon").fetchall()]
        prijzen = [dict(r) for r in conn.execute("SELECT * FROM prijzen ORDER BY datum DESC, id DESC").fetchall()]
        sjablonen = [dict(r) for r in conn.execute("SELECT * FROM maaltijd_sjablonen WHERE keer >= 2").fetchall()]
        standaard = conn.execute("SELECT waarde FROM instellingen WHERE sleutel='standaard_deel_pct'").fetchone()
    standaard_deel = float(standaard["waarde"]) if standaard else 50.0
    bn_per: Dict[int, List[Dict[str, Any]]] = {}
    for b in bonnamen:
        bn_per.setdefault(b["product_id"], []).append({"id": b["id"], "winkel": b["winkel"], "naam": b["naam_bon"] or b["naam_norm"]})
    pr_per: Dict[int, List[Dict[str, Any]]] = {}
    for p in prijzen:
        lst = pr_per.setdefault(p["product_id"], [])
        if not any(x["winkel"] == p["winkel"] for x in lst):
            lst.append({"winkel": p["winkel"], "prijs": p["prijs"], "datum": p["datum"]})
    gebruik: Dict[int, List[str]] = {}
    for s in sjablonen:
        for o in _json(s["onderdelen"], []):
            gebruik.setdefault(o.get("product_id"), []).append(f"{s['naam']} ({s['keer']}×)")
    dub = dubbel_paren()
    dub_map: Dict[int, int] = {}
    for a, b in dub:
        dub_map.setdefault(a, b)
        dub_map.setdefault(b, a)

    q_l = (q or "").strip().lower()
    basis = [p for p in alle if p["niveau"] == "basis"]
    var_per: Dict[int, List[Dict[str, Any]]] = {}
    for p in alle:
        if p["niveau"] == "variant":
            p["bonnamen"] = bn_per.get(p["id"], [])
            p["prijzen"] = pr_per.get(p["id"], [])[:4]
            p["dubbel_met"] = dub_map.get(p["id"])
            var_per.setdefault(p["basis_id"], []).append(p)

    def ai_match(p: Dict[str, Any]) -> bool:
        if not ai:
            return True
        door = "antigravity" if ai == "antigravity" else "nuc"
        return door in p["ai_velden"].values()

    uit = []
    for b in basis:
        b["dubbel_met"] = dub_map.get(b["id"])
        b["gebruikt_in"] = gebruik.get(b["id"], [])
        b["effectief_deel_pct"] = b["deel_pct"] if b["deel_pct"] is not None else standaard_deel
        if categorie and b["categorie"] != categorie:
            continue
        if alleen_ik and (b["deel_pct"] or 0) < 100:
            continue
        kinderen = var_per.get(b["id"], [])
        for k in kinderen:
            k["gebruikt_in"] = gebruik.get(k["id"], [])
        def zichtbaar(p: Dict[str, Any], is_basis: bool) -> bool:
            if dubbel and not p.get("dubbel_met"):
                return False
            if not ai_match(p):
                return False
            if q_l:
                hooi = " ".join([p["naam"], p.get("merk", ""), p.get("winkel", ""), p.get("ean", ""), p.get("subcategorie", ""),
                                 *[x["naam"] for x in p.get("bonnamen", [])]]).lower()
                if q_l not in hooi:
                    return False
            return True
        k_zicht = [k for k in kinderen if zichtbaar(k, False)]
        b_zicht = zichtbaar(b, True)
        if not k_zicht and not b_zicht:
            continue
        b["varianten"] = k_zicht if (q_l or dubbel or ai) else kinderen
        b["aantal_varianten"] = len(kinderen)
        b["keer_gekocht_totaal"] = sum(k["keer_gekocht"] for k in kinderen)
        uit.append(b)
    uit.sort(key=lambda x: (-(x["keer_gekocht_totaal"] + x["keer_gegeten"]), x["naam"].lower()))
    return {"basis": uit, "standaard_deel_pct": standaard_deel}


def stats() -> Dict[str, Any]:
    maand = date.today().strftime("%Y-%m")
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT r.herkomst, COUNT(*) AS n FROM regels r JOIN bonnen b ON b.id = r.bon_id
               WHERE substr(b.aangemaakt, 1, 7) = ? AND r.herkomst != '' GROUP BY r.herkomst""",
            (maand,),
        ).fetchall()
        alle = [_rij(r) for r in conn.execute("SELECT * FROM producten").fetchall()]
        n_bon = conn.execute("SELECT COUNT(*) AS n FROM bonnamen").fetchone()["n"]
        log_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM controle_log WHERE datum = (SELECT MAX(datum) FROM controle_log)"
        ).fetchall()]
    h = {r["herkomst"]: r["n"] for r in rows}
    uit_geheugen = h.get("geheugen", 0) + h.get("geheugen_fuzzy", 0)
    door_ai = h.get("ai", 0) + h.get("nieuw", 0)
    totaal = uit_geheugen + door_ai
    met_ai = [p for p in alle if p["ai_velden"]]
    nauwk = None
    if log_rows:
        cat = [r for r in log_rows if r["veld"] == "categorie"]
        kc = [r for r in log_rows if r["veld"] == "kcal" and r["afwijking_pct"] is not None]
        nauwk = {
            "datum": log_rows[0]["datum"],
            "categorie_goed_pct": round(100 * sum(1 for r in cat if r["gelijk"]) / len(cat)) if cat else None,
            "kcal_gem_afwijking_pct": round(sum(abs(r["afwijking_pct"]) for r in kc) / len(kc), 1) if kc else None,
            "aantal": len({r["product_id"] for r in log_rows}),
        }
    return {
        "maand": maand,
        "bonregels_totaal": totaal,
        "uit_geheugen": uit_geheugen,
        "door_ai": door_ai,
        "basisproducten": sum(1 for p in alle if p["niveau"] == "basis"),
        "varianten": sum(1 for p in alle if p["niveau"] == "variant"),
        "bonnamen": n_bon,
        "ai_totaal": len(met_ai),
        "ai_nuc": sum(1 for p in met_ai if "nuc" in p["ai_velden"].values()),
        "ai_antigravity": sum(1 for p in met_ai if "antigravity" in p["ai_velden"].values() and "nuc" not in p["ai_velden"].values()),
        "mogelijk_dubbel": len(dubbel_paren()),
        "nuc_nauwkeurigheid": nauwk,
    }


def csv_export() -> str:
    data = lijst()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["niveau", "id", "basis", "naam", "merk", "winkel", "categorie", "subcategorie", "soort",
                "verpakking_g", "portie_g", "mijn_deel_pct", "kcal", "eiwit", "koolhydraten", "suikers", "vet",
                "verzadigd", "onverzadigd", "vezels", "zout", "bron", "ai_ingevuld", "ean", "bonnamen",
                "keer_gekocht", "keer_gegeten", "laatst"])
    f = lambda x: ("" if x is None else str(round(float(x), 2)).replace(".", ","))
    for b in data["basis"]:
        rij_b = b
        for p in [rij_b] + rij_b.get("varianten", []):
            is_b = p["niveau"] == "basis"
            w.writerow([
                p["niveau"], p["id"], b["naam"], p["naam"], p.get("merk", ""), p.get("winkel", ""),
                b["categorie"], b.get("subcategorie", ""), b.get("soort", ""),
                f(p.get("gewicht_g")) if not is_b else "", f(b.get("portie_g")), f(b.get("deel_pct")),
                f(p["kcal"]), f(p["eiwit"]), f(p["kh"]), f(p["suiker"]), f(p["vet"]), f(p["verzadigd"]),
                f(max(0.0, float(p["vet"] or 0) - float(p["verzadigd"] or 0))), f(p["vezel"]), f(p["zout"]),
                BRON_LABEL.get(p["bron"], p["bron"]),
                ", ".join(f"{k}:{v}" for k, v in p["ai_velden"].items()), p.get("ean", ""),
                " | ".join(f"{x['winkel']}: {x['naam']}" for x in p.get("bonnamen", [])),
                p.get("keer_gekocht", 0), p.get("keer_gegeten", 0), p.get("laatst_gezien", ""),
            ])
    return "﻿" + buf.getvalue()


def metavelden(p: Dict[str, Any]) -> Dict[str, Any]:
    """Houdbaarheid, Nutri-Score en ingrediënten van een product, voor de export naar de brievenbus (0.5.37)."""
    return {"houdbaar_dagen": p.get("houdbaar_dagen"), "nutriscore": p.get("nutriscore") or "",
            "ingredienten": p.get("ingredienten") or "",
            "nova_groep": p.get("nova_groep"), "off_meta": p.get("off_meta") or {}}  # 0.5.39


def controle_export() -> Dict[str, Any]:
    with get_conn() as conn:
        alle = [_rij(r) for r in conn.execute("SELECT * FROM producten").fetchall()]
        bonnamen = [dict(r) for r in conn.execute("SELECT product_id, winkel, naam_bon FROM bonnamen").fetchall()]
    bn: Dict[int, List[str]] = {}
    for b in bonnamen:
        bn.setdefault(b["product_id"], []).append(f"{b['winkel']}: {b['naam_bon']}")
    te_controleren = [p for p in alle if p["controle_gevraagd"] or "nuc" in p["ai_velden"].values()
                      or (p["bron"] == "hand" and not p.get("eigen_waarden", 1))]
    basis_naam = {p["id"]: p["naam"] for p in alle if p["niveau"] == "basis"}
    basis_groep = {p["id"]: p["subcategorie"] for p in alle if p["niveau"] == "basis"}
    return {
        "uitleg": "Controleer per product de velden met bron 'nuc'. Stuur terug via POST /api/producten/controle_import "
                  "als {\"producten\": [{\"id\": .., \"velden\": {..}, \"bron_url\": \"..\", \"regels_bijwerken\": true}]}. Velden: naam, merk, winkel, "
                  "categorie, subcategorie, gewicht_g, kcal, eiwit, kh, suiker, vet, verzadigd, vezel, zout (per 100 g), "
                  "houdbaar_dagen, nutriscore (a-e), ingredienten (max. 500 tekens), nova_groep (1-4), allergenen, "
                  "additieven, keurmerken (lijsten), green_score (a-plus, a-f), meta_bron (winkel/off), meta_bron_url.",
        "producten": [{
            "id": p["id"], "niveau": p["niveau"], "basis": basis_naam.get(p["basis_id"]) if p["basis_id"] else None,
            "naam": p["naam"], "merk": p["merk"], "winkel": p["winkel"], "categorie": p["categorie"],
            "subcategorie": p["subcategorie"] or basis_groep.get(p["basis_id"], ""),  # = productgroep
            "gewicht_g": p["gewicht_g"], "ean": p["ean"],
            "waarden_per_100g": {k: p[k] for k in MACRO_KEYS}, "bron": p["bron"], "ai_velden": p["ai_velden"],
            "controle_gevraagd": bool(p["controle_gevraagd"]), "bonnamen": bn.get(p["id"], []),
            "eigen_waarden": bool(p.get("eigen_waarden", 0)),
            **metavelden(p),  # 0.5.37: zodat Antigravity ziet wat er al staat
        } for p in te_controleren],
    }


def controle_import(items: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    vandaag = date.today().isoformat()
    n_bij = n_geweigerd = n_gewicht = 0
    for it in items:
        pid = int(it.get("id") or 0)
        p = product(pid)
        if not p:
            continue
        velden = dict(it.get("velden") or {})
        # nauwkeurigheid NUC vastleggen vóór het overschrijven
        with get_conn() as conn:
            if "categorie" in velden and p["ai_velden"].get("categorie") == "nuc":
                conn.execute("INSERT INTO controle_log (product_id, veld, oud, nieuw, gelijk, datum) VALUES (?, 'categorie', ?, ?, ?, ?)",
                             (pid, p["categorie"], velden["categorie"], int(p["categorie"] == velden["categorie"]), vandaag))
            if "kcal" in velden and p["ai_velden"].get("n") == "nuc":
                nieuw = float(velden["kcal"] or 0)
                afw = None if nieuw == 0 else round(100.0 * (float(p["kcal"] or 0) - nieuw) / nieuw, 1)
                conn.execute("INSERT INTO controle_log (product_id, veld, oud, nieuw, afwijking_pct, datum) VALUES (?, 'kcal', ?, ?, ?, ?)",
                             (pid, str(p["kcal"]), str(nieuw), afw, vandaag))
        if p["bron"] == "hand" and p.get("eigen_waarden"):
            velden = {k: v for k, v in velden.items() if k not in MACRO_KEYS}
        gew = werk_bij(pid, velden, "antigravity", bron_url=str(it.get("bron_url") or ""))
        # gecontroleerd gewicht per stuk/verpakking: bonregels die dat gewicht van het product overnamen
        # (aantal x oud gewicht) krijgen het nieuwe gewicht; een zelf ingevuld ander gewicht blijft staan
        if "gewicht_g" in gew and p["niveau"] == "variant" and float(p.get("gewicht_g") or 0) > 0:
            oud_g, nieuw_g = float(p["gewicht_g"]), float(gew["gewicht_g"] or 0)
            if nieuw_g > 0:
                with get_conn() as conn:
                    for r in conn.execute("SELECT id, aantal, gewicht_g FROM regels WHERE product_id = ? AND hand_toegevoegd = 0",
                                          (pid,)).fetchall():
                        n = max(1, int(r["aantal"] or 1))
                        if abs(float(r["gewicht_g"] or 0) - oud_g * n) < 1:
                            conn.execute("UPDATE regels SET gewicht_g = ? WHERE id = ?", (round(nieuw_g * n, 1), r["id"]))
                            n_gewicht += 1
        macro_nieuw = {k: velden[k] for k in MACRO_KEYS if k in velden and k in gew}
        if it.get("regels_bijwerken") and macro_nieuw:
            # bestaande bon- en maaltijdregels van dit product meenemen (regels waarvan Niek zelf de waarden invulde niet)
            with get_conn() as conn:
                conn.execute(
                    f"UPDATE regels SET {', '.join(f'{k} = ?' for k in macro_nieuw)}, voedingsbron = 'antigravity', "
                    "status = CASE WHEN status IN ('gok', 'hand') THEN 'ok' ELSE status END, reden = '' "
                    "WHERE product_id = ? AND eigen_waarden = 0",
                    (*[float(v or 0) for v in macro_nieuw.values()], pid),
                )
        with get_conn() as conn:
            conn.execute("UPDATE producten SET controle_gevraagd=0 WHERE id=?", (pid,))
        if gew:
            n_bij += 1
        else:
            n_geweigerd += 1
    return {"bijgewerkt": n_bij, "ongewijzigd_of_geweigerd": n_geweigerd, "regels_gewicht_aangepast": n_gewicht}
