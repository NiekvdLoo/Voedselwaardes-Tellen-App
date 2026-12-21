"""0.5.33: deel 0 % nooit vragen, oudere actieve voorraad, houdbaarheid en vriezer, bonnaam-sleutel en voorzichtige
fuzzy-koppeling, EAN en Open Food Facts-metadata in het productgeheugen."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import db, duur, geheugen, main, twijfel, voorraadvragen

from conftest import maak_bon, maak_product, maak_regel


@pytest.fixture
def ingress():
    """De app-API (niet /deel) is alleen bereikbaar via de HA-ingress."""
    return TestClient(main.app, client=(main.INGRESS_IP, 50000))


def _d(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _zet(tabel: str, rid: int, **velden) -> None:
    with db.get_conn() as conn:
        conn.execute(f"UPDATE {tabel} SET {', '.join(f'{k} = ?' for k in velden)} WHERE id = ?", (*velden.values(), rid))


def _vragen():
    rijen, duren, deel = duur._laad_regels_met_bon()
    return voorraadvragen.kies(date.today(), rijen, duren, aantal=5, standaard_deel=deel)


def _duur(rid: int) -> int:
    _, duren, _ = duur._laad_regels_met_bon()
    return duren[rid]


# 1. jouw deel 0 % ----------------------------------------------------------------------------------------------

def test_deel_nul_via_product_wordt_nooit_gevraagd():
    pid = maak_product("Jong belegen kaas", "")
    _zet("producten", pid, deel_pct=0)
    maak_regel(maak_bon(_d(-7)), "Jong belegen kaas", dagen=7, kcal=350, categorie="Beleg", product_id=pid)
    assert _vragen() == []


def test_deel_nul_op_de_regel_wordt_nooit_gevraagd_ook_niet_als_actief():
    rid = maak_regel(maak_bon(_d(-12)), "Pindakaas", dagen=20, kcal=600, categorie="Beleg")
    assert [v["regel_id"] for v in _vragen()] == [rid]
    _zet("regels", rid, deel_pct=0)
    assert _vragen() == []


def test_twijfel_met_deel_nul_wordt_niet_gevraagd():
    r = {"status": "gok", "reden": "lijkt op Pindakaas (88%), klopt dat?", "kcal": 600, "gewicht_g": 1000}
    assert twijfel.vragen_waard(dict(r), 50)
    assert not twijfel.vragen_waard({**r, "deel_pct": 0}, 50)
    assert not twijfel.vragen_waard({**r, "product_deel_pct": 0}, 50)


def test_voorraad_en_bijna_op_alleen_over_jouw_deel():
    bon = maak_bon(_d(-1))
    melk = maak_regel(bon, "Melk van een ander", dagen=7, kcal=60)
    maak_regel(bon, "Yoghurt", dagen=7, kcal=60)
    kaas = maak_regel(bon, "Kaas van een ander", dagen=7, kcal=350)
    _zet("regels", melk, deel_pct=0)
    _zet("regels", kaas, deel_pct=0)
    rijen, duren, deel = duur._laad_regels_met_bon()
    vr = duur.voorraad(date.today(), rijen, duren, deel)
    assert [p["naam"] for p in vr["producten"]] == ["Yoghurt"]
    # 1000 g yoghurt, 60 kcal/100 g, 50 %, nog 5 van de 7 dagen over
    assert abs(vr["resterend"]["kcal"] - 600 * 0.5 * 5 / 7) < 1


# 2. oudere, nog actieve voorraad -------------------------------------------------------------------------------

def test_oudere_actieve_regel_wordt_gevraagd_met_reden():
    rid = maak_regel(maak_bon(_d(-12)), "Pindakaas", dagen=20, kcal=600, categorie="Beleg")
    vragen = _vragen()
    assert [v["regel_id"] for v in vragen] == [rid]
    assert vragen[0]["aanleiding"] == "actief"
    assert "al 12 dagen" in vragen[0]["reden"] and "onzeker" in vragen[0]["reden"]


def test_jonge_of_net_begonnen_regel_niet_als_actief():
    maak_regel(maak_bon(_d(-5)), "Pindakaas", dagen=20, kcal=600, categorie="Beleg")   # te jong
    maak_regel(maak_bon(_d(-8)), "Hagelslag", dagen=30, kcal=400, categorie="Beleg")   # minder dan de helft voorbij
    assert _vragen() == []


def test_einddatum_gaat_voor_actief_en_actief_op_score():
    eind = maak_regel(maak_bon(_d(-7)), "Jong belegen kaas", dagen=7, kcal=350, categorie="Beleg")
    klein = maak_regel(maak_bon(_d(-12)), "Hagelslag", dagen=20, kcal=250, categorie="Beleg")
    groot = maak_regel(maak_bon(_d(-12)), "Pindakaas", dagen=20, kcal=600, categorie="Beleg")
    assert [v["regel_id"] for v in _vragen()] == [eind, groot, klein]


def test_onzekerheid_schaal():
    assert voorraadvragen.onzekerheid({"_metingen": 0}) == 1.0
    assert voorraadvragen.onzekerheid({"_metingen": 3, "_spreiding": 0.5}) == 0.5
    assert voorraadvragen.onzekerheid({"_metingen": 5, "_spreiding": 2.0}) == 1.0


# 3. houdbaarheid en vriezer ------------------------------------------------------------------------------------

def test_houdbaarheid_begrenst_de_duur():
    pid = maak_product("Verse pesto", "")
    rid = maak_regel(maak_bon(_d(-1)), "Verse pesto", gewicht_g=300, kcal=450, categorie="Sauzen", product_id=pid)
    zonder = _duur(rid)
    assert zonder > 5
    _zet("producten", pid, houdbaar_dagen=5)
    assert _duur(rid) == 5


def test_houdbaarheid_van_het_basisproduct_geldt_ook_voor_de_variant():
    basis = maak_product("Pesto", "")
    variant = maak_product("AH Verse pesto", "")
    _zet("producten", basis, niveau="basis", houdbaar_dagen=4)
    _zet("producten", variant, basis_id=basis)
    rid = maak_regel(maak_bon(_d(-1)), "AH Verse pesto", gewicht_g=300, kcal=450, categorie="Sauzen", product_id=variant)
    assert _duur(rid) == 4


def test_vriezer_heft_houdbaarheid_op_en_pauzeert_hoogstens_90_dagen():
    pid = maak_product("Gehakt", "")
    _zet("producten", pid, houdbaar_dagen=3)
    rid = maak_regel(maak_bon(_d(-2)), "Gehakt", gewicht_g=500, kcal=250, categorie="Vlees", dagen=7, product_id=pid)
    assert _duur(rid) == 3
    _zet("regels", rid, ingevroren_op=_d(-1))
    assert _duur(rid) == 7 + 1
    _zet("regels", rid, ingevroren_op=_d(-200))
    assert _duur(rid) == 7 + duur.VRIEZER_MAX


def test_vastgezette_duur_blijft_staan():
    pid = maak_product("Gehakt", "")
    _zet("producten", pid, houdbaar_dagen=3)
    rid = maak_regel(maak_bon(_d(-2)), "Gehakt", categorie="Vlees", dagen=10, dagen_vast=1, product_id=pid)
    _zet("regels", rid, ingevroren_op=_d(-1))
    assert _duur(rid) == 10


def test_ingevroren_niet_gevraagd_en_niet_bijna_op():
    rid = maak_regel(maak_bon(_d(-7)), "Jong belegen kaas", dagen=7, kcal=350, categorie="Beleg")
    assert [v["regel_id"] for v in _vragen()] == [rid]
    _zet("regels", rid, ingevroren_op=_d(-3))  # klok 3 dagen stil: nog 2 dagen over
    assert _vragen() == []
    rijen, duren, deel = duur._laad_regels_met_bon()
    p = duur.voorraad(date.today(), rijen, duren, deel)["producten"]
    assert p and p[0]["ingevroren"] is True


def test_ingevroren_knop(ingress):
    rid = maak_regel(maak_bon(_d(-1)), "Gehakt", categorie="Vlees")
    assert ingress.post(f"/api/regel/{rid}/ingevroren", json={"ingevroren": True}).json()["ingevroren_op"] == _d(0)
    assert ingress.post(f"/api/regel/{rid}/ingevroren", json={"ingevroren": False}).json()["ingevroren_op"] == ""
    assert ingress.post("/api/regel/99999/ingevroren", json={"ingevroren": True}).status_code == 404


# 4. bonnamen: sleutel en voorzichtige fuzzy-koppeling -----------------------------------------------------------

def test_bon_sleutel_laat_prijs_aantal_en_leestekens_weg():
    assert geheugen.bon_sleutel("2 x AH Halfvolle melk 1,5 L 1,98") == "ah halfvolle melk 1.5l"
    assert geheugen.bon_sleutel("*AH Jong Belegen 48+ 500 GR €4,99") == "ah jong belegen 48+ 500g"
    assert geheugen.bon_sleutel("Bananen 1,29") == "bananen"
    assert geheugen.getallen("ah jong belegen 48+ 500g") == ["48+", "500g"]


def _variant_met_bonnaam(naam: str, bonnaam: str, winkel: str = "AH") -> int:
    pid = maak_product(naam, "")
    assert geheugen.koppel_bonnaam(pid, winkel, bonnaam)
    return pid


def test_zelfde_regel_na_normalisatie_is_een_exacte_treffer():
    pid = _variant_met_bonnaam("AH Halfvolle melk", "AH Halfvolle melk 1,5 L")
    assert geheugen.zoek_bonnaam("AH", "2 x AH HALFVOLLE MELK 1.5L 3,96")["id"] == pid
    assert geheugen.zoek_bonnaam("Jumbo", "AH HALFVOLLE MELK 1.5L") is None  # andere winkel


def test_fuzzy_zeker_twijfel_en_niets():
    melk = _variant_met_bonnaam("AH Halfvolle melk", "AH Halfvolle melk 1.5L")
    pinda = _variant_met_bonnaam("AH Pindakaas", "AH Pindakaas 600g")
    p, score, zeker = geheugen.zoek_bonnaam_fuzzy("AH", "AH Halfvole melk 1,5 L")
    assert p["id"] == melk and zeker and score >= 0.92
    p, score, zeker = geheugen.zoek_bonnaam_fuzzy("AH", "AH Pindakaas grof 600g")  # ~87
    assert p["id"] == pinda and not zeker and 0.85 <= score < 0.92
    assert geheugen.zoek_bonnaam_fuzzy("AH", "AH Pindakaas naturel 600g") is None  # ~81: geen koppeling
    assert geheugen.zoek_bonnaam_fuzzy("Jumbo", "AH Halfvole melk 1,5 L") is None  # alleen dezelfde winkel


def test_fuzzy_nooit_bij_ander_gewicht_of_getal():
    _variant_met_bonnaam("AH Halfvolle melk", "AH Halfvolle melk 1.5L")
    _variant_met_bonnaam("AH Kaas", "AH Jong belegen 48+ 500g")
    assert geheugen.zoek_bonnaam_fuzzy("AH", "AH Halfvolle melk 1L") is None
    assert geheugen.zoek_bonnaam_fuzzy("AH", "AH Jong belegen 30+ 500g") is None


def test_fuzzy_zonder_marge_alleen_twijfel():
    _variant_met_bonnaam("AH Kaas jong", "AH Kaas jong 500g")
    _variant_met_bonnaam("AH Kaas jonge", "AH Kaas jonge 500g")
    p, score, zeker = geheugen.zoek_bonnaam_fuzzy("AH", "AH Kaas jon 500g")  # 97 tegen 94: te weinig marge
    assert score >= 0.92 and not zeker


def test_fuzzy_op_ean_is_zeker():
    pid = maak_product("AH Skyr", "")
    _zet("producten", pid, ean="8710400000001")
    p, score, zeker = geheugen.zoek_bonnaam_fuzzy("", "", ean="8710400000001")
    assert p["id"] == pid and score == 1.0 and zeker


def test_bestaande_bonnamen_krijgen_een_sleutel_bij_de_migratie():
    pid = maak_product("AH Halfvolle melk", "")
    with db.get_conn() as conn:
        conn.execute("INSERT INTO bonnamen (product_id, winkel, naam_norm, naam_bon) VALUES (?, 'AH', ?, ?)",
                     (pid, "ah halfvolle melk 1,5 l", "AH Halfvolle melk 1,5 L"))
    geheugen.init_geheugen()
    with db.get_conn() as conn:
        assert conn.execute("SELECT naam_sleutel FROM bonnamen").fetchone()["naam_sleutel"] == "ah halfvolle melk 1.5l"


# 5. Open Food Facts: EAN en metadata ---------------------------------------------------------------------------

def test_off_info_bewaart_ean_alleen_als_die_leeg_en_uniek_is():
    a = maak_product("AH Skyr", "")
    b = maak_product("Arla Skyr", "")
    meta = {"nutriscore": "A", "ingredienten": "magere   melk,\n zuursel " + "x" * 600}
    uit = geheugen.zet_off_info(a, "8710400000001", meta)
    assert uit["ean"] == "8710400000001" and uit["nutriscore"] == "a"
    p = geheugen.product(a)
    assert p["ean"] == "8710400000001" and p["nutriscore"] == "a"
    assert p["ingredienten"].startswith("magere melk, zuursel") and len(p["ingredienten"]) == 500
    assert "ean" not in geheugen.zet_off_info(b, "8710400000001")         # al bij een ander product
    assert "ean" not in geheugen.zet_off_info(a, "8710400000002")         # al een EAN: niet overschrijven
    assert geheugen.zet_off_info(a, "", {"nutriscore": "unknown"}) == {}  # onbekende score telt niet


def test_off_meta_uit_product():
    from app.voeding import off_meta
    meta = off_meta({"nutriscore_grade": "c", "ingredients_text_nl": "tarwebloem, water"})
    assert {k: meta[k] for k in ("nutriscore", "ingredienten")} == {"nutriscore": "c", "ingredienten": "tarwebloem, water"}
    assert off_meta({"nutriscore_grade": "not-applicable", "ingredients_text": "sugar"})["nutriscore"] == ""


def test_houdbaar_dagen_via_productformulier(ingress):
    pid = maak_product("Verse pesto", "")
    r = ingress.put(f"/api/product/{pid}", json={"velden": {"houdbaar_dagen": 5}})
    assert r.status_code == 200 and r.json()["product"]["houdbaar_dagen"] == 5
