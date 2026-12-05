"""SQLite database en opslagbeheer voor Bonnen en voeding (fase 1b)."""
import os
import sqlite3
import time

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

        conn.execute(
            "INSERT OR IGNORE INTO instellingen (sleutel, waarde) VALUES ('standaard_deel_pct', '50')"
        )
    ruim_uploads_op()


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


def ruim_uploads_op() -> None:
    """Verwijder originele uploads zodra alle regels ok/hand zijn, en alles ouder dan 30 dagen."""
    nu = time.time()
    max_leeftijd = 30 * 86400
    with get_conn() as conn:
        bonnen = conn.execute(
            "SELECT id, status, upload_pad FROM bonnen WHERE upload_pad != ''"
        ).fetchall()
        for b in bonnen:
            pad = b["upload_pad"]
            if b["status"] == "klaar":
                regels = conn.execute(
                    "SELECT status FROM regels WHERE bon_id = ?", (b["id"],)
                ).fetchall()
                if regels and all(r["status"] in ("ok", "hand") for r in regels):
                    _verwijder_bestand(pad)
                    conn.execute(
                        "UPDATE bonnen SET upload_pad = '' WHERE id = ?", (b["id"],)
                    )
                    continue
            if pad and os.path.exists(pad) and (nu - os.path.getmtime(pad)) > max_leeftijd:
                _verwijder_bestand(pad)
                conn.execute(
                    "UPDATE bonnen SET upload_pad = '' WHERE id = ?", (b["id"],)
                )

    if os.path.isdir(UPLOADS_DIR):
        for fn in os.listdir(UPLOADS_DIR):
            pad = os.path.join(UPLOADS_DIR, fn)
            if os.path.isfile(pad) and (nu - os.path.getmtime(pad)) > max_leeftijd:
                _verwijder_bestand(pad)


def _verwijder_bestand(pad: str) -> None:
    try:
        if pad and os.path.isfile(pad):
            os.remove(pad)
    except OSError:
        pass
