"""0.5.35: tabblad Bonnen — categorie nooit stil "Zuivel", Deel snel schakelen, en de layout (Playwright, breed + smal)."""
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db, geheugen, main

from conftest import maak_bon, maak_regel, regel

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def _d(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


@pytest.fixture
def ingress():
    return TestClient(main.app, client=(main.INGRESS_IP, 50000))


def _zet(rid: int, **velden) -> None:
    with db.get_conn() as conn:
        conn.execute(f"UPDATE regels SET {', '.join(f'{k} = ?' for k in velden)} WHERE id = ?", (*velden.values(), rid))


# ---- categorie ---------------------------------------------------------------------------------------------------

def test_categorie_norm_vaste_spelling():
    assert db.categorie_norm("Maaltijden") == "Maaltijd"
    assert db.categorie_norm("  maaltijd ") == "Maaltijd"
    assert db.categorie_norm("snacks") == "Snack"
    assert db.categorie_norm("Groente") == "Groente/fruit"
    assert db.categorie_norm("ZUIVEL") == "Zuivel"
    assert db.categorie_norm("Iets heel anders") == ""
    assert db.categorie_norm("Iets heel anders", "Droog") == "Droog"
    assert db.categorie_norm(None, "Maaltijd") == "Maaltijd"


def test_categorieen_gelijk_aan_de_app():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    blok = re.search(r"const CATS = \[(.*?)\];", js, re.S).group(1)
    assert tuple(re.findall(r'"([^"]+)"', blok)) == db.CATEGORIEEN


def test_migratie_zet_eigen_spelling_recht_en_laat_onbekend_staan():
    bon = maak_bon(_d(0), winkel="Uit eten / snack", soort="maaltijd")
    a = maak_regel(bon, "Foodmaker PRO Pasta Chicken Alfredo", categorie="Maaltijden")
    b = maak_regel(bon, "Iets vreemds", categorie="Wereldkeuken")
    geheugen.init_geheugen()
    assert regel(a)["categorie"] == "Maaltijd"
    assert regel(b)["categorie"] == "Wereldkeuken"


def test_patch_met_onbekende_categorie_overschrijft_niet(ingress):
    rid = maak_regel(maak_bon(_d(0)), "Pasta Alfredo", categorie="Maaltijd")
    assert ingress.patch(f"/api/regel/{rid}", json={"categorie": "Onzin"}).status_code == 200
    assert regel(rid)["categorie"] == "Maaltijd"
    ingress.patch(f"/api/regel/{rid}", json={"categorie": "snacks", "voor_volgende_keer": False})
    assert regel(rid)["categorie"] == "Snack"


def test_deel_snel_schakelen_raakt_alleen_het_deel(ingress):
    rid = maak_regel(maak_bon(_d(0)), "Pasta Alfredo", categorie="Maaltijd")
    voor = regel(rid)
    assert ingress.patch(f"/api/regel/{rid}", json={"deel_pct": 0}).json()["ok"]
    na = regel(rid)
    assert na["deel_pct"] == 0
    assert {k: na[k] for k in ("categorie", "status", "kcal", "naam", "gewicht_g")} == \
        {k: voor[k] for k in ("categorie", "status", "kcal", "naam", "gewicht_g")}
    ingress.patch(f"/api/regel/{rid}", json={"deel_pct": 100})
    assert regel(rid)["deel_pct"] == 100
