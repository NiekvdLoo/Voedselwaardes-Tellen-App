"""0.5.37: brievenbus-fixes. Productgroep (subcategorie) bij regels_aanpassen -> nieuw_product, gelijke optionele velden
(ean, houdbaar_dagen, nutriscore, ingredienten) in beide nieuw_product-paden, Nutri-Score en ingrediënten via bijwerken,
en houdbaarheid, Nutri-Score en ingrediënten in de export voor de controle."""
from datetime import date

from app import brievenbus, db, geheugen

from conftest import maak_bon

WAARDEN = {"kcal": 120, "eiwit": 4, "kh": 20, "suiker": 2, "vet": 3, "verzadigd": 1, "vezel": 2, "zout": 0.5}


def _bonregel(naam: str = "JUMBO HUMMUS NATUREL", categorie: str = "Beleg") -> int:
    bon = maak_bon(date.today().isoformat(), winkel="Jumbo")
    with db.get_conn() as conn:
        return conn.execute(
            "INSERT INTO regels (bon_id, naam, bonnaam, aantal, gewicht_g, kcal, categorie, status, reden) "
            "VALUES (?, ?, ?, 1, 200, 300, ?, 'gok', 'voorlopig: schatting lokale AI, nog niet bevestigd')",
            (bon, naam, naam, categorie),
        ).lastrowid


def _nieuw(**extra) -> dict:
    return {"naam": "Jumbo Hummus naturel 200 g", "merk": "Jumbo", "categorie": "Beleg", "gewicht_g": 200,
            "bron_url": "https://www.jumbo.com/producten/hummus", **WAARDEN, **extra}


def _product_van_regel(rid: int) -> dict:
    with db.get_conn() as conn:
        pid = conn.execute("SELECT product_id FROM regels WHERE id = ?", (rid,)).fetchone()["product_id"]
    return geheugen.product(pid)


# 1. subcategorie bij regels_aanpassen -> nieuw_product ------------------------------------------------------------

def test_regels_aanpassen_nieuw_product_krijgt_productgroep():
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "hummus", "nieuw_product": _nieuw(subcategorie="Hummus")}])
    assert "fout" not in uit[0]
    p = _product_van_regel(rid)
    assert p["niveau"] == "variant"
    assert p["subcategorie"] == "Hummus"
    assert geheugen.productgroep_van(p) == "Hummus"
    basis = geheugen.product(p["basis_id"])
    assert basis["subcategorie"] == "Hummus"  # een nieuw basisproduct krijgt de groep ook


def test_variant_krijgt_eigen_groep_als_basis_al_een_andere_groep_heeft():
    basis = geheugen.maak_basis("Hummus", "Beleg", WAARDEN, "nevo", subcategorie="Spreads")
    assert geheugen.product(basis["id"])["subcategorie"] == "Spreads"
    rid = _bonregel()
    brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "hummus",
                                  "nieuw_product": _nieuw(generiek="hummus", subcategorie="Hummus")}])
    p = _product_van_regel(rid)
    assert p["basis_id"] == basis["id"]
    assert p["subcategorie"] == "Hummus"
    assert geheugen.product(basis["id"])["subcategorie"] == "Spreads"  # het basisproduct blijft zoals het was


def test_regels_aanpassen_nieuw_product_optionele_velden():
    rid = _bonregel()
    brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "hummus", "nieuw_product": _nieuw(
        subcategorie="Hummus", ean="8718452000001", houdbaar_dagen=10, nutriscore="B", ingredienten="kikkererwten,  sesam")}])
    p = _product_van_regel(rid)
    assert p["ean"] == "8718452000001"
    assert p["houdbaar_dagen"] == 10
    assert p["nutriscore"] == "b"
    assert p["ingredienten"] == "kikkererwten, sesam"


def test_regels_aanpassen_zonder_subcategorie_werkt_zoals_voorheen():
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "hummus", "nieuw_product": _nieuw()}])
    assert "fout" not in uit[0]
    assert _product_van_regel(rid)["naam"] == "Jumbo Hummus naturel 200 g"


# 2. maaltijd_aanpassen -> nieuw_product: dezelfde optionele velden ---------------------------------------------------

def _maaltijd(tekst: str = "boterham met hummus") -> int:
    with db.get_conn() as conn:
        bon = conn.execute(
            "INSERT INTO bonnen (winkel, datum, bron, soort, status, extra_json) VALUES ('Uit eten / snack', ?, 'zelf', "
            "'maaltijd', 'klaar', ?)", (date.today().isoformat(), '{"tekst": "%s"}' % tekst)).lastrowid
        rid = conn.execute(
            "INSERT INTO regels (bon_id, naam, gewicht_g, kcal, categorie, status, reden, hand_toegevoegd) "
            "VALUES (?, 'Hummus', 30, 250, 'Beleg', 'gok', 'maaltijd geschat', 1)", (bon,)).lastrowid
    return bon, rid


def test_maaltijd_aanpassen_nieuw_product_optionele_velden():
    bon, rid = _maaltijd()
    uit = brievenbus.maaltijd_aanpassen([{"bon_id": bon, "tekst_bevat": "hummus", "vervang_regel_ids": [rid], "zeker": True,
                                          "onderdelen": [{"naam": "Hummus", "gram": 30, "nieuw_product": {
                                              "naam": "Hummus naturel", "categorie": "Beleg", "subcategorie": "Hummus",
                                              "ean": "8718452000002", "houdbaar_dagen": 7, "nutriscore": "c",
                                              "ingredienten": "kikkererwten", "bron_url": "NEVO 1234", **WAARDEN}}]}])
    assert "fout" not in uit[0], uit
    p = geheugen.product(uit[0]["onderdelen"][0]["product_id"])
    assert (p["subcategorie"], p["ean"], p["houdbaar_dagen"], p["nutriscore"], p["ingredienten"]) == \
        ("Hummus", "8718452000002", 7, "c", "kikkererwten")


def test_maaltijd_ean_van_een_ander_product_wordt_niet_gedubbeld():
    ander = geheugen.maak_basis("Pindakaas", "Beleg", WAARDEN, "nevo")
    geheugen.werk_bij(ander["id"], {"ean": "8718452000003"}, "hand")
    bon, rid = _maaltijd()
    uit = brievenbus.maaltijd_aanpassen([{"bon_id": bon, "tekst_bevat": "hummus", "vervang_regel_ids": [rid],
                                          "onderdelen": [{"naam": "Hummus", "gram": 30, "nieuw_product": {
                                              "naam": "Hummus naturel", "categorie": "Beleg", "ean": "8718452000003",
                                              **WAARDEN}}]}])
    p = geheugen.product(uit[0]["onderdelen"][0]["product_id"])
    assert p["ean"] == ""


# 3. bijwerken: Nutri-Score en ingrediënten ---------------------------------------------------------------------------

def _product() -> int:
    return geheugen.maak_basis("Volkoren brood", "Brood", WAARDEN, "ai_nuc")["id"]


def test_bijwerken_nutriscore_wordt_kleine_letter():
    pid = _product()
    brievenbus._verwerk_antwoord({"producten": [{"id": pid, "actie": "bijwerken", "velden": {"nutriscore": " A "}}]})
    assert geheugen.product(pid)["nutriscore"] == "a"


def test_bijwerken_ongeldige_nutriscore_wordt_genegeerd_en_gemeld():
    pid = _product()
    geheugen.werk_bij(pid, {"nutriscore": "b"}, "antigravity")
    uit = brievenbus._verwerk_antwoord({"producten": [{"id": pid, "actie": "bijwerken",
                                                       "velden": {"nutriscore": "f", "houdbaar_dagen": 5}}]})
    p = geheugen.product(pid)
    assert p["nutriscore"] == "b"  # ongewijzigd
    assert p["houdbaar_dagen"] == 5  # de rest van het antwoord gaat gewoon door
    assert uit["genegeerd"] == [{"id": pid, "velden": ["nutriscore 'f' (alleen a-e)"]}]


def test_bijwerken_lege_nutriscore_wist_hem():
    pid = _product()
    geheugen.werk_bij(pid, {"nutriscore": "d"}, "antigravity")
    geheugen.werk_bij(pid, {"nutriscore": ""}, "antigravity")
    assert geheugen.product(pid)["nutriscore"] == ""


def test_bijwerken_ingredienten_hoogstens_500_tekens():
    pid = _product()
    brievenbus._verwerk_antwoord({"producten": [{"id": pid, "actie": "bijwerken",
                                                 "velden": {"ingredienten": "tarwebloem,\n  water " + "x" * 600}}]})
    ingr = geheugen.product(pid)["ingredienten"]
    assert len(ingr) == geheugen.INGREDIENTEN_MAX == 500
    assert ingr.startswith("tarwebloem, water x")


def test_api_product_kan_nutriscore_niet_zetten():
    """De bewerkpagina in de app blijft zoals hij was: Nutri-Score en ingrediënten zijn daar alleen-lezen."""
    from fastapi.testclient import TestClient
    from app import main
    pid = _product()
    c = TestClient(main.app, client=(main.INGRESS_IP, 50000))
    assert c.put(f"/api/product/{pid}", json={"velden": {"nutriscore": "a"}}).status_code == 200
    assert geheugen.product(pid)["nutriscore"] == ""


# 4. export voor de controle ------------------------------------------------------------------------------------------

def test_controle_export_bevat_houdbaarheid_nutriscore_en_ingredienten():
    pid = _product()  # bron ai_nuc: staat op de lijst
    geheugen.werk_bij(pid, {"houdbaar_dagen": 4, "nutriscore": "a", "ingredienten": "volkorentarwe"}, "ai_nuc")
    p = next(x for x in geheugen.controle_export()["producten"] if x["id"] == pid)
    assert (p["houdbaar_dagen"], p["nutriscore"], p["ingredienten"]) == (4, "a", "volkorentarwe")


def test_controle_export_lege_waarden():
    pid = _product()
    p = next(x for x in geheugen.controle_export()["producten"] if x["id"] == pid)
    assert (p["houdbaar_dagen"], p["nutriscore"], p["ingredienten"]) == (None, "", "")


def test_te_controleren_lijst_bevat_de_nieuwe_velden():
    pid = _product()
    lijst = brievenbus.maak_lijst()
    p = next(x for x in lijst["producten"] if x["id"] == pid)
    assert {"houdbaar_dagen", "nutriscore", "ingredienten"} <= set(p)
