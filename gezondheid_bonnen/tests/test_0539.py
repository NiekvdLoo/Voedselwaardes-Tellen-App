"""0.5.39: OFF-metadata (NOVA-groep, allergenen, additieven, keurmerken, Green-Score, meta_bron) en de dubbele-EAN-fix
bij regels_aanpassen -> nieuw_product. Plus het NOVA- en Nutri-Score-aandeel van de kcal in analyse.json."""
import json
from datetime import date, timedelta

from app import analyse, brievenbus, db, geheugen
from app.voeding import OFF_META_VELDEN, off_meta

from conftest import maak_bon, maak_product, maak_regel

WAARDEN = {"kcal": 120, "eiwit": 4, "kh": 20, "suiker": 2, "vet": 3, "verzadigd": 1, "vezel": 2, "zout": 0.5}
VANDAAG = date.today()


def _bonregel(naam: str = "JUMBO HUMMUS NATUREL") -> int:
    bon = maak_bon(VANDAAG.isoformat(), winkel="Jumbo")
    with db.get_conn() as conn:
        return conn.execute(
            "INSERT INTO regels (bon_id, naam, bonnaam, aantal, gewicht_g, kcal, categorie, status, reden) "
            "VALUES (?, ?, ?, 1, 200, 300, 'Beleg', 'gok', 'voorlopig: schatting lokale AI, nog niet bevestigd')",
            (bon, naam, naam),
        ).lastrowid


def _nieuw(**extra) -> dict:
    return {"naam": "Jumbo Hummus naturel 200 g", "merk": "Jumbo", "categorie": "Beleg", "gewicht_g": 200,
            "bron_url": "https://www.jumbo.com/producten/hummus", **WAARDEN, **extra}


def _product_van_regel(rid: int) -> dict:
    with db.get_conn() as conn:
        pid = conn.execute("SELECT product_id FROM regels WHERE id = ?", (rid,)).fetchone()["product_id"]
    return geheugen.product(pid)


# 1. schema en migratie -------------------------------------------------------------------------------------------

def test_nieuwe_kolommen_in_een_nieuwe_database():
    with db.get_conn() as conn:
        kol = {r["name"]: r for r in conn.execute("PRAGMA table_info(producten)")}
    assert "nova_groep" in kol and "off_meta" in kol
    p = geheugen.product(maak_product("Kwark", "Kwark"))
    assert p["nova_groep"] is None and p["off_meta"] == {}


def test_migratie_voegt_kolommen_toe_en_laat_gegevens_staan():
    with db.get_conn() as conn:
        conn.execute("ALTER TABLE producten DROP COLUMN off_meta")
        conn.execute("ALTER TABLE producten DROP COLUMN nova_groep")
    pid = maak_product("Kwark", "Kwark")
    geheugen.werk_bij(pid, {"nutriscore": "a"}, "hand")
    geheugen.init_geheugen()  # bij het opstarten
    geheugen.init_geheugen()  # nog een keer: idempotent
    p = geheugen.product(pid)
    assert p["nova_groep"] is None and p["off_meta"] == {} and p["nutriscore"] == "a" and p["naam"] == "Kwark"


def test_kapotte_off_meta_wordt_een_lege_dict():
    pid = maak_product("Kwark", "Kwark")
    with db.get_conn() as conn:
        conn.execute("UPDATE producten SET off_meta = 'geen json' WHERE id = ?", (pid,))
    assert geheugen.product(pid)["off_meta"] == {}


# 2. validatie ----------------------------------------------------------------------------------------------------

def test_nova_groep_alleen_1_tot_4_en_leeg_wist():
    uit, gen = geheugen.schoon_metavelden({"nova_groep": "3"})
    assert uit["nova_groep"] == 3 and gen == []
    for fout in (0, 5, "x", 2.5, True):
        uit, gen = geheugen.schoon_metavelden({"nova_groep": fout})
        assert "nova_groep" not in uit and gen and gen[0].startswith("nova_groep"), fout
    for leeg in ("", None):
        assert geheugen.schoon_metavelden({"nova_groep": leeg})[0]["nova_groep"] is None


def test_green_score_validatie():
    assert geheugen.schoon_metavelden({"green_score": "B"})[0]["green_score"] == "b"
    assert geheugen.schoon_metavelden({"green_score": "A+"})[0]["green_score"] == "a-plus"
    assert geheugen.schoon_metavelden({"green_score": "f"})[0]["green_score"] == "f"
    assert geheugen.schoon_metavelden({"green_score": "unknown"})[0]["green_score"] == ""
    uit, gen = geheugen.schoon_metavelden({"green_score": "z"})
    assert "green_score" not in uit and gen[0].startswith("green_score")


def test_lijsten_meta_bron_en_url():
    uit, gen = geheugen.schoon_metavelden({
        "allergenen": ["gluten", " gluten ", "melk", ""], "additieven": "E330, E300", "keurmerken": [],
        "meta_bron": "Winkel", "meta_bron_url": "https://www.ah.nl/producten/x"})
    assert gen == []
    assert uit["allergenen"] == ["gluten", "melk"] and uit["additieven"] == ["E330", "E300"] and uit["keurmerken"] == []
    assert uit["meta_bron"] == "winkel" and uit["meta_url"] == "https://www.ah.nl/producten/x" and "meta_bron_url" not in uit
    uit, gen = geheugen.schoon_metavelden({"allergenen": {"x": 1}, "meta_bron": "nevo", "meta_bron_url": "javascript:x"})
    assert set(uit) == set() and len(gen) == 3


def test_bijwerken_via_brievenbus_slaat_alleen_ongeldige_velden_over():
    pid = geheugen.maak_basis("Volkoren brood", "Brood", WAARDEN, "ai_nuc")["id"]
    uit = brievenbus._verwerk_antwoord({"producten": [{"id": pid, "actie": "bijwerken", "velden": {
        "nova_groep": 7, "green_score": "q", "allergenen": ["gluten"], "keurmerken": ["Biologisch"], "meta_bron": "winkel",
        "meta_bron_url": "https://www.ah.nl/producten/brood", "nutriscore": "b"}}]})
    assert uit["genegeerd"][0]["id"] == pid
    assert any(g.startswith("nova_groep") for g in uit["genegeerd"][0]["velden"])
    assert any(g.startswith("green_score") for g in uit["genegeerd"][0]["velden"])
    p = geheugen.product(pid)
    assert p["nova_groep"] is None and p["nutriscore"] == "b"
    assert p["off_meta"]["allergenen"] == ["gluten"] and p["off_meta"]["keurmerken"] == ["Biologisch"]
    assert p["off_meta"]["meta_bron"] == "winkel" and p["off_meta"]["meta_url"] == "https://www.ah.nl/producten/brood"
    assert p["off_meta"]["meta_datum"] == VANDAAG.isoformat() and "green_score" not in p["off_meta"]
    # leeg = wissen
    brievenbus._verwerk_antwoord({"producten": [{"id": pid, "actie": "bijwerken", "velden": {
        "nova_groep": 2, "allergenen": [], "green_score": "a-plus"}}]})
    p = geheugen.product(pid)
    assert p["nova_groep"] == 2 and "allergenen" not in p["off_meta"] and p["off_meta"]["green_score"] == "a-plus"
    brievenbus._verwerk_antwoord({"producten": [{"id": pid, "actie": "bijwerken", "velden": {"nova_groep": ""}}]})
    assert geheugen.product(pid)["nova_groep"] is None


def test_productformulier_kan_metadata_niet_zetten():
    """De bewerkpagina in de app blijft zoals hij was: NOVA en de overige metadata zijn daar niet te wijzigen."""
    from fastapi.testclient import TestClient
    from app import main
    pid = maak_product("Kwark", "Kwark")
    c = TestClient(main.app, client=(main.INGRESS_IP, 50000))
    r = c.put(f"/api/product/{pid}", json={"velden": {"nova_groep": 4, "green_score": "a", "off_meta": "{}"}})
    assert r.status_code == 200
    p = geheugen.product(pid)
    assert p["nova_groep"] is None and p["off_meta"] == {}


# 3. Open Food Facts en de rangorde --------------------------------------------------------------------------------

def test_off_meta_velden_en_green_score_naam():
    for v in ("nova_group", "allergens_tags", "additives_tags", "labels_tags", "environmental_score_grade", "ecoscore_grade"):
        assert v in OFF_META_VELDEN.split(",")
    m = off_meta({"code": "8710400000001", "nova_group": 4, "allergens_tags": ["en:gluten", "en:milk"],
                  "additives_tags": ["en:e330", "en:e471"], "labels_tags": ["en:organic", "nl:beter-leven-1-ster"],
                  "environmental_score_grade": "a-plus", "ecoscore_grade": "b"})
    assert m["nova_groep"] == 4 and m["allergenen"] == ["gluten", "milk"] and m["additieven"] == ["E330", "E471"]
    assert m["keurmerken"] == ["organic", "beter leven 1 ster"]
    assert m["green_score"] == "a-plus"  # de nieuwe naam gaat voor
    assert m["meta_url"] == "https://nl.openfoodfacts.org/product/8710400000001"
    # API v2 geeft de oude naam; onbekend / niet van toepassing telt niet
    assert off_meta({"ecoscore_grade": "c"})["green_score"] == "c"
    assert off_meta({"environmental_score_grade": "not-applicable", "ecoscore_grade": "unknown"})["green_score"] == ""
    assert off_meta({"nova_group": "9"})["nova_groep"] is None


def _off(**extra) -> dict:
    return {"nutriscore": "c", "ingredienten": "kikkererwten, sesam", "nova_groep": 3, "allergenen": ["sesame-seeds"],
            "additieven": ["E330"], "keurmerken": [], "green_score": "b",
            "meta_url": "https://nl.openfoodfacts.org/product/8718452000009", **extra}


def test_zet_off_info_vult_metadata_en_zet_meta_bron_off():
    pid = maak_product("Hummus", "Hummus")
    uit = geheugen.zet_off_info(pid, "8718452000009", _off())
    p = geheugen.product(pid)
    assert uit["ean"] == "8718452000009" and p["nova_groep"] == 3 and p["nutriscore"] == "c"
    om = p["off_meta"]
    assert om["meta_bron"] == "off" and om["green_score"] == "b" and om["allergenen"] == ["sesame-seeds"]
    assert om["meta_url"].endswith("8718452000009") and om["meta_datum"] == VANDAAG.isoformat()
    assert "keurmerken" not in om  # OFF zonder waarde wist of zet niets
    # een nieuwe OFF-zoekactie mag eigen OFF-gegevens verversen
    geheugen.zet_off_info(pid, "", _off(green_score="c", nova_groep=4))
    p = geheugen.product(pid)
    assert p["off_meta"]["green_score"] == "c" and p["nova_groep"] == 4


def test_zet_off_info_overschrijft_winkelgegevens_niet():
    pid = maak_product("Hummus", "Hummus")
    geheugen.werk_bij(pid, {"nutriscore": "a", "nova_groep": 1, "allergenen": ["sesam"], "meta_bron": "winkel",
                            "meta_bron_url": "https://www.jumbo.com/producten/hummus"}, "antigravity")
    uit = geheugen.zet_off_info(pid, "8718452000009", _off())
    p = geheugen.product(pid)
    assert p["nutriscore"] == "a" and p["nova_groep"] == 1  # winkel gaat voor
    om = p["off_meta"]
    assert om["allergenen"] == ["sesam"] and om["meta_bron"] == "winkel"
    assert om["meta_url"] == "https://www.jumbo.com/producten/hummus"
    # lege velden vult OFF wel aan
    assert p["ingredienten"] == "kikkererwten, sesam" and om["green_score"] == "b" and om["additieven"] == ["E330"]
    assert p["ean"] == "8718452000009" and "nutriscore" not in uit


def test_zet_off_info_zonder_nieuwe_gegevens_verandert_niets():
    pid = maak_product("Hummus", "Hummus")
    geheugen.zet_off_info(pid, "", _off())
    assert geheugen.zet_off_info(pid, "", _off()) == {}


# 4. brievenbus: nieuw_product met metadata en dubbele EAN --------------------------------------------------------

def test_regels_aanpassen_nieuw_product_met_metadata():
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "hummus", "nieuw_product": _nieuw(
        nova_groep=3, allergenen=["sesam"], additieven=["E330"], keurmerken=["Vegan"], green_score="B",
        meta_bron="winkel", meta_bron_url="https://www.jumbo.com/producten/hummus")}])
    assert "fout" not in uit[0] and "meldingen" not in uit[0]
    p = _product_van_regel(rid)
    assert p["nova_groep"] == 3
    assert p["off_meta"]["allergenen"] == ["sesam"] and p["off_meta"]["green_score"] == "b"
    assert p["off_meta"]["meta_bron"] == "winkel" and p["off_meta"]["keurmerken"] == ["Vegan"]


def test_regels_aanpassen_nieuw_product_ongeldige_metadata_gaat_door_met_melding():
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "hummus",
                                        "nieuw_product": _nieuw(nova_groep=6, green_score="b")}])
    assert "fout" not in uit[0]
    assert any(m.startswith("nova_groep") for m in uit[0]["meldingen"])
    p = _product_van_regel(rid)
    assert p["nova_groep"] is None and p["off_meta"]["green_score"] == "b"


def test_regels_aanpassen_neemt_een_bestaande_ean_niet_over():
    ander = geheugen.maak_basis("Pindakaas", "Beleg", WAARDEN, "nevo")
    geheugen.werk_bij(ander["id"], {"ean": "8718452000003"}, "hand")
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "hummus", "nieuw_product": _nieuw(ean="8718452000003")}])
    assert "fout" not in uit[0]
    p = _product_van_regel(rid)
    assert p["id"] != ander["id"] and p["ean"] == ""
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM producten WHERE ean = '8718452000003'").fetchone()["n"] == 1
    assert any(f"product {ander['id']}" in m and "product_id" in m for m in uit[0]["meldingen"])


def test_maaltijd_aanpassen_meldt_een_bestaande_ean_en_neemt_metadata_mee():
    ander = geheugen.maak_basis("Pindakaas", "Beleg", WAARDEN, "nevo")
    geheugen.werk_bij(ander["id"], {"ean": "8718452000004"}, "hand")
    with db.get_conn() as conn:
        bon = conn.execute(
            "INSERT INTO bonnen (winkel, datum, bron, soort, status, extra_json) VALUES ('Uit eten / snack', ?, 'zelf', "
            "'maaltijd', 'klaar', ?)", (VANDAAG.isoformat(), json.dumps({"tekst": "boterham met hummus"}))).lastrowid
        rid = conn.execute(
            "INSERT INTO regels (bon_id, naam, gewicht_g, kcal, categorie, status, reden, hand_toegevoegd) "
            "VALUES (?, 'Hummus', 30, 250, 'Beleg', 'gok', 'maaltijd geschat', 1)", (bon,)).lastrowid
    uit = brievenbus.maaltijd_aanpassen([{"bon_id": bon, "tekst_bevat": "hummus", "vervang_regel_ids": [rid],
                                          "onderdelen": [{"naam": "Hummus", "gram": 30, "nieuw_product": {
                                              "naam": "Hummus naturel", "categorie": "Beleg", "ean": "8718452000004",
                                              "nova_groep": 3, **WAARDEN}}]}])
    assert "fout" not in uit[0], uit
    p = geheugen.product(uit[0]["onderdelen"][0]["product_id"])
    assert p["ean"] == "" and p["nova_groep"] == 3
    assert any("8718452000004" in m and f"product {ander['id']}" in m for m in uit[0]["meldingen"])


# 5. export -------------------------------------------------------------------------------------------------------

def test_export_bevat_nova_groep_en_off_meta():
    pid = geheugen.maak_basis("Volkoren brood", "Brood", WAARDEN, "ai_nuc")["id"]
    geheugen.werk_bij(pid, {"nova_groep": 3, "green_score": "a", "meta_bron": "off"}, "hand")
    exp = {p["id"]: p for p in geheugen.controle_export()["producten"]}
    assert exp[pid]["nova_groep"] == 3
    assert exp[pid]["off_meta"]["green_score"] == "a" and exp[pid]["off_meta"]["meta_bron"] == "off"
    assert "nova_groep" in geheugen.controle_export()["uitleg"]
    assert "green_score" in brievenbus.UITLEG and "meta_bron" in brievenbus.UITLEG


# 6. analyse.json: NOVA- en Nutri-Score-aandeel ------------------------------------------------------------------

def test_analyse_nova_en_nutriscore_aandeel_naar_kcal():
    bon = maak_bon((VANDAAG - timedelta(days=VANDAAG.weekday())).isoformat())  # maandag van deze week
    brood = geheugen.maak_basis("Brood", "Brood", WAARDEN, "nevo")["id"]
    geheugen.werk_bij(brood, {"nova_groep": 3, "nutriscore": "a"}, "hand")
    # variant zonder eigen NOVA neemt die van het basisproduct; eigen Nutri-Score gaat voor
    variant = geheugen.maak_variant(brood, "AH Volkorenbrood", "AH", "AH", 800, WAARDEN, "nevo")["id"]
    geheugen.werk_bij(variant, {"nutriscore": "b"}, "hand")
    chips = geheugen.maak_basis("Chips", "Snack", WAARDEN, "nevo")["id"]
    geheugen.werk_bij(chips, {"nova_groep": 4}, "hand")
    maak_regel(bon, "Brood", gewicht_g=1000, kcal=100, dagen=1, product_id=variant)   # 500 kcal (deel 50 %)
    maak_regel(bon, "Chips", gewicht_g=600, kcal=500, dagen=1, product_id=chips)       # 1500 kcal
    maak_regel(bon, "Appel", gewicht_g=1000, kcal=50, dagen=1)                         # 250 kcal, geen product
    a = analyse.maak(VANDAAG)
    wk = a["per_week"][-1]
    assert wk["nova_aandeel_kcal"] == {"1": 0.0, "2": 0.0, "3": round(100 * 500 / 2250, 1),
                                       "4": round(100 * 1500 / 2250, 1), "onbekend": round(100 * 250 / 2250, 1)}
    assert wk["nutriscore_aandeel_kcal"] == {"a": 0.0, "b": round(100 * 500 / 2250, 1), "c": 0.0, "d": 0.0, "e": 0.0,
                                             "onbekend": round(100 * 1750 / 2250, 1)}
    assert a["kwaliteit"]["nova_aandeel_kcal"] == wk["nova_aandeel_kcal"]
    assert a["kwaliteit"]["nutriscore_aandeel_kcal"]["onbekend"] == wk["nutriscore_aandeel_kcal"]["onbekend"]
    assert a["per_week"][0]["nova_aandeel_kcal"]["onbekend"] == 0.0  # lege week: alles 0
