"""Testopzet: tijdelijke SQLite-database per test, de app zonder achtergrondtaken (Ollama, HA-push, brievenbus)."""
import os
import sys
import tempfile

import pytest

_MAP = tempfile.mkdtemp(prefix="voeding-test-")
os.environ["BONNEN_DB"] = os.path.join(_MAP, "bonnen.db")
os.environ["BONNEN_UPLOADS"] = os.path.join(_MAP, "uploads")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from app import db, geheugen, main  # noqa: E402

SLEUTEL = "test-sleutel"


@pytest.fixture(autouse=True)
def schone_db(monkeypatch):
    if os.path.exists(db.DB_PAD):
        os.remove(db.DB_PAD)
    db.init_db()
    geheugen.init_geheugen()
    db.set_instelling("deel_sleutel", SLEUTEL)
    db.set_instelling("leren_vanaf", "2000-01-01")  # testdata ligt rond vandaag
    db.set_instelling("parallel_vanaf", "2999-01-01")  # 0.5.44: bestaande tests rekenen met de wachtrij; test_0544 zet hem zelf
    # geen verwerking of HA-push tijdens de tests
    monkeypatch.setattr(main, "voeg_toe_aan_wachtrij", lambda bon_id: None)
    monkeypatch.setattr(main, "trigger_push", lambda: None)
    yield


@pytest.fixture
def client():
    return TestClient(main.app)  # zonder "with": de startup (worker, brievenbus) draait niet


@pytest.fixture
def kop():
    return {"X-Deel-Sleutel": SLEUTEL}


def maak_bon(datum: str, winkel: str = "AH", soort: str = "digitaal") -> int:
    with db.get_conn() as conn:
        return conn.execute(
            "INSERT INTO bonnen (winkel, datum, bron, soort, status) VALUES (?, ?, 'gedeeld vanaf telefoon', ?, 'klaar')",
            (winkel, datum, soort),
        ).lastrowid


def maak_regel(bon_id: int, naam: str, gewicht_g: float = 1000, kcal: float = 60, eiwit: float = 3.5,
               categorie: str = "Zuivel", dagen=None, dagen_vast: int = 0, product_id=None) -> int:
    with db.get_conn() as conn:
        return conn.execute(
            "INSERT INTO regels (bon_id, naam, gewicht_g, kcal, eiwit, categorie, status, dagen, dagen_vast, product_id) "
            "VALUES (?, ?, ?, ?, ?, ?, 'ok', ?, ?, ?)",
            (bon_id, naam, gewicht_g, kcal, eiwit, categorie, dagen, dagen_vast, product_id),
        ).lastrowid


def regel(regel_id: int) -> dict:
    with db.get_conn() as conn:
        return dict(conn.execute("SELECT * FROM regels WHERE id = ?", (regel_id,)).fetchone())


def maak_product(naam: str, groep: str, categorie: str = "Zuivel") -> int:
    with db.get_conn() as conn:
        return conn.execute(
            "INSERT INTO producten (naam, naam_norm, categorie, subcategorie) VALUES (?, ?, ?, ?)",
            (naam, naam.lower(), categorie, groep),
        ).lastrowid
