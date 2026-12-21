"""SQLite database en opslagbeheer voor Bonnen en voeding (fase 1b)."""
import os
import sqlite3
import time
from typing import Any, Dict, Optional

DB_PAD = os.environ.get("BONNEN_DB", "/data/bonnen.db")
UPLOADS_DIR = os.environ.get("BONNEN_UPLOADS", "/data/uploads")


def get_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PAD) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PAD, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS bonnen (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                winkel TEXT NOT NULL DEFAULT '',
                datum TEXT NOT NULL DEFAULT '',
                bron TEXT NOT NULL DEFAULT 'upload',
                soort TEXT NOT NULL DEFAULT 'digitaal',
                status TEXT NOT NULL DEFAULT 'wachtrij',
                totaal REAL,
                nakijken INTEGER NOT NULL DEFAULT 0,
                fout TEXT NOT NULL DEFAULT '',
                verwerk_sec REAL,
                upload_pad TEXT NOT NULL DEFAULT '',
                extra_json TEXT NOT NULL DEFAULT '',
                aangemaakt TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS regels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bon_id INTEGER NOT NULL REFERENCES bonnen(id) ON DELETE CASCADE,
                naam TEXT NOT NULL,
                aantal INTEGER NOT NULL DEFAULT 1,
                gewicht_g REAL NOT NULL DEFAULT 0,
                prijs REAL NOT NULL DEFAULT 0,
                categorie TEXT NOT NULL DEFAULT 'Droog',
                kcal REAL NOT NULL DEFAULT 0,
                eiwit REAL NOT NULL DEFAULT 0,
                kh REAL NOT NULL DEFAULT 0,
                suiker REAL NOT NULL DEFAULT 0,
                vet REAL NOT NULL DEFAULT 0,
                vezel REAL NOT NULL DEFAULT 0,
                zout REAL NOT NULL DEFAULT 0,
                voedingsbron TEXT NOT NULL DEFAULT 'categorie',
                status TEXT NOT NULL DEFAULT 'gok',
                reden TEXT NOT NULL DEFAULT '',
                deel_pct REAL,
                dagen INTEGER,
                hand_toegevoegd INTEGER NOT NULL DEFAULT 0,
                ean TEXT NOT NULL DEFAULT '',
                artikelcode TEXT NOT NULL DEFAULT '',
                foto_pad TEXT NOT NULL DEFAULT '',
                uit INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS producten (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                naam_norm TEXT NOT NULL,
                winkel TEXT NOT NULL DEFAULT '',
                categorie TEXT NOT NULL DEFAULT 'Droog',
                gewicht_g REAL NOT NULL DEFAULT 0,
                kcal REAL NOT NULL DEFAULT 0,
                eiwit REAL NOT NULL DEFAULT 0,
                kh REAL NOT NULL DEFAULT 0,
                suiker REAL NOT NULL DEFAULT 0,
                vet REAL NOT NULL DEFAULT 0,
                vezel REAL NOT NULL DEFAULT 0,
                zout REAL NOT NULL DEFAULT 0,
                voedingsbron TEXT NOT NULL DEFAULT 'hand',
                ean TEXT NOT NULL DEFAULT '',
                artikelcode TEXT NOT NULL DEFAULT '',
                UNIQUE(naam_norm, winkel)
            );

            CREATE TABLE IF NOT EXISTS instellingen (
                sleutel TEXT PRIMARY KEY,
                waarde TEXT NOT NULL
            );

            -- 0.5.31: X-Verzoek-Id van de Home-Hub-app; een herhaald verzoek krijgt hetzelfde antwoord
            CREATE TABLE IF NOT EXISTS verzoeken (
                verzoek_id TEXT NOT NULL,
                soort TEXT NOT NULL,
                antwoord TEXT NOT NULL,
                tijd TEXT NOT NULL DEFAULT (datetime('now')),
                PRIMARY KEY (verzoek_id, soort)
            );

            -- 0.5.40: gerichte vragen van de wekelijkse analyse (Antigravity) voor Home-Hub; eerste antwoord telt
            CREATE TABLE IF NOT EXISTS analyse_vragen (
                id TEXT PRIMARY KEY,
                vraag TEXT NOT NULL,
                reden TEXT NOT NULL DEFAULT '',
                onderwerp_json TEXT NOT NULL DEFAULT '{}',
                opties_json TEXT NOT NULL DEFAULT '[]',
                gesteld TEXT NOT NULL DEFAULT '',
                geldig_tot TEXT NOT NULL DEFAULT '',
                antwoord TEXT NOT NULL DEFAULT '',
                antwoord_op TEXT NOT NULL DEFAULT '',
                bron TEXT NOT NULL DEFAULT 'antigravity',
                verwerkt_op TEXT NOT NULL DEFAULT ''
            );
            """
        )
        b_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bonnen)").fetchall()}
        if "soort" not in b_cols:
            conn.execute("ALTER TABLE bonnen ADD COLUMN soort TEXT NOT NULL DEFAULT 'digitaal'")
        if "extra_json" not in b_cols:
            conn.execute("ALTER TABLE bonnen ADD COLUMN extra_json TEXT NOT NULL DEFAULT ''")

        r_cols = {r["name"] for r in conn.execute("PRAGMA table_info(regels)").fetchall()}
        if "reden" not in r_cols:
            conn.execute("ALTER TABLE regels ADD COLUMN reden TEXT NOT NULL DEFAULT ''")
        if "hand_toegevoegd" not in r_cols:
            conn.execute("ALTER TABLE regels ADD COLUMN hand_toegevoegd INTEGER NOT NULL DEFAULT 0")
        if "dagen_vast" not in r_cols:
            # 0.5.24: door Niek zelf vastgezette duur; gaat voor op de gemeten duur
            conn.execute("ALTER TABLE regels ADD COLUMN dagen_vast INTEGER NOT NULL DEFAULT 0")
        if "ingevroren_op" not in r_cols:
            # 0.5.33: datum waarop je deze aankoop invroor ('' = niet ingevroren)
            conn.execute("ALTER TABLE regels ADD COLUMN ingevroren_op TEXT NOT NULL DEFAULT ''")
        # 0.5.36: avondeten verplaatsen (zie duur.py). Lege tekst = niets aangepast, dus bestaande regels blijven gelijk.
        for kolom in ("start_vast", "overslaan", "pauze_op"):
            if kolom not in r_cols:
                conn.execute(f"ALTER TABLE regels ADD COLUMN {kolom} TEXT NOT NULL DEFAULT ''")

        conn.execute(
            "INSERT OR IGNORE INTO instellingen (sleutel, waarde) VALUES ('standaard_deel_pct', '50')"
        )
    ruim_uploads_op()


# 0.5.35: de vaste categorieën (gelijk aan CATS in static/app.js). De lokale AI en Antigravity schrijven soms
# een eigen spelling ("Maaltijden", "snacks", "Groente"); die wordt hiermee teruggebracht naar een vaste categorie.
CATEGORIEEN = (
    "Zuivel", "Brood", "Vlees", "Vis", "Eieren", "Groente/fruit", "Droog", "Beleg", "Suiker/meel/olie",
    "Kruiden", "Kruidenmix", "Sauzen", "Snack", "Drinken", "Maaltijd",
)
_CATEGORIE_SYNONIEMEN = {
    "maaltijden": "Maaltijd", "gerecht": "Maaltijd", "gerechten": "Maaltijd", "samengestelde gerechten": "Maaltijd",
    "kant-en-klaar": "Maaltijd", "kant en klaar": "Maaltijd", "kant-en-klaarmaaltijd": "Maaltijd", "uit eten": "Maaltijd",
    "uit eten / snack": "Maaltijd", "restaurant": "Maaltijd", "pasta": "Maaltijd", "soep": "Maaltijd", "soepen": "Maaltijd",
    "snacks": "Snack", "tussendoortje": "Snack", "tussendoortjes": "Snack", "koek": "Snack", "koekjes": "Snack",
    "snoep": "Snack", "chips": "Snack", "zoetwaren": "Snack",
    "drank": "Drinken", "dranken": "Drinken", "frisdrank": "Drinken", "sap": "Drinken", "koffie": "Drinken", "thee": "Drinken",
    "zuivelproducten": "Zuivel", "melk": "Zuivel", "kaas": "Zuivel", "yoghurt": "Zuivel",
    "bakkerij": "Brood", "broodproducten": "Brood",
    "gevogelte": "Vlees", "vleesproducten": "Vlees",
    "vis/schaaldieren": "Vis", "vis en schaaldieren": "Vis", "schaaldieren": "Vis",
    "ei": "Eieren",
    "groente": "Groente/fruit", "groenten": "Groente/fruit", "fruit": "Groente/fruit", "groente en fruit": "Groente/fruit",
    "groente & fruit": "Groente/fruit", "groenten en fruit": "Groente/fruit", "aardappelen": "Groente/fruit",
    "droge waren": "Droog", "graanproducten": "Droog", "ontbijtgranen": "Droog", "houdbaar": "Droog",
    "broodbeleg": "Beleg", "vleeswaren": "Beleg", "smeerbaar": "Beleg",
    "olie": "Suiker/meel/olie", "vetten": "Suiker/meel/olie", "bakproducten": "Suiker/meel/olie",
    "specerijen": "Kruiden", "saus": "Sauzen",
}


def categorie_norm(cat: object, standaard: str = "") -> str:
    """Vaste categorie voor een (vrije) spelling; onbekend -> standaard."""
    c = " ".join(str(cat or "").strip().split())
    if not c:
        return standaard
    for vast in CATEGORIEEN:
        if c.lower() == vast.lower():
            return vast
    return _CATEGORIE_SYNONIEMEN.get(c.lower(), standaard)


def norm_naam(naam: str) -> str:
    return " ".join((naam or "").lower().strip().split())


def get_instelling(sleutel: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT waarde FROM instellingen WHERE sleutel = ?", (sleutel,)
        ).fetchone()
        return row["waarde"] if row else default


def set_instelling(sleutel: str, waarde: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO instellingen (sleutel, waarde) VALUES (?, ?) "
            "ON CONFLICT(sleutel) DO UPDATE SET waarde = excluded.waarde",
            (sleutel, str(waarde)),
        )


BEWAAR_DAGEN = 30
FOTOS_DIR = os.path.join(os.path.dirname(UPLOADS_DIR) or ".", "fotos")


VERZOEK_BEWAAR_UREN = 24


def verzoek_antwoord(verzoek_id: str, soort: str) -> Optional[str]:
    """Opgeslagen antwoord voor een eerder verzoek met dit X-Verzoek-Id (jonger dan 24 uur), anders None."""
    if not verzoek_id:
        return None
    with get_conn() as conn:
        conn.execute("DELETE FROM verzoeken WHERE tijd < datetime('now', ?)", (f"-{VERZOEK_BEWAAR_UREN} hours",))
        r = conn.execute(
            "SELECT antwoord FROM verzoeken WHERE verzoek_id = ? AND soort = ?", (verzoek_id, soort)
        ).fetchone()
    return r["antwoord"] if r else None


def bewaar_verzoek(verzoek_id: str, soort: str, antwoord: str) -> None:
    if not verzoek_id:
        return
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO verzoeken (verzoek_id, soort, antwoord) VALUES (?, ?, ?)",
            (verzoek_id, soort, antwoord),
        )


def ruim_uploads_op() -> None:
    """Bonnen en foto's blijven altijd 30 dagen bewaard (ook na verwerking), zodat ze nog
    nagekeken kunnen worden. Daarna worden ze verwijderd en de verwijzing leeggemaakt."""
    nu = time.time()
    max_leeftijd = BEWAAR_DAGEN * 86400

    def oud(pad: str) -> bool:
        return bool(pad) and os.path.isfile(pad) and (nu - os.path.getmtime(pad)) > max_leeftijd

    with get_conn() as conn:
        for b in conn.execute("SELECT id, upload_pad FROM bonnen WHERE upload_pad != ''").fetchall():
            pad = b["upload_pad"]
            if oud(pad) or not os.path.isfile(pad):
                _verwijder_bestand(pad)
                conn.execute("UPDATE bonnen SET upload_pad = '' WHERE id = ?", (b["id"],))
        for r in conn.execute("SELECT id, foto_pad FROM regels WHERE foto_pad != ''").fetchall():
            pad = r["foto_pad"]
            if oud(pad) or not os.path.isfile(pad):
                _verwijder_bestand(pad)
                conn.execute("UPDATE regels SET foto_pad = '' WHERE id = ?", (r["id"],))

    for map_ in (UPLOADS_DIR, FOTOS_DIR):
        if os.path.isdir(map_):
            for fn in os.listdir(map_):
                pad = os.path.join(map_, fn)
                if oud(pad):
                    _verwijder_bestand(pad)


def _verwijder_bestand(pad: str) -> None:
    try:
        if pad and os.path.isfile(pad):
            os.remove(pad)
    except OSError:
        pass


def verwijder_regel(regel_id: int) -> Optional[Dict[str, Any]]:
    """Eén regel verwijderen (zelfde logica als de knop in de app, 0.5.42 ook voor de brievenbus).
    Een maaltijd zonder regels verdwijnt mee. Geeft None als de regel niet bestaat, anders {"bon_verwijderd": ..}.
    Het productgeheugen blijft staan."""
    with get_conn() as conn:
        r = conn.execute("SELECT bon_id FROM regels WHERE id = ?", (regel_id,)).fetchone()
        if not r:
            return None
        conn.execute("DELETE FROM regels WHERE id = ?", (regel_id,))
        over = conn.execute("SELECT COUNT(*) AS n FROM regels WHERE bon_id = ?", (r["bon_id"],)).fetchone()["n"]
        b = conn.execute("SELECT soort FROM bonnen WHERE id = ?", (r["bon_id"],)).fetchone()
        bon_weg = bool(b and b["soort"] == "maaltijd" and over == 0)
        if bon_weg:
            conn.execute("DELETE FROM bonnen WHERE id = ?", (r["bon_id"],))
    return {"bon_verwijderd": bon_weg}
