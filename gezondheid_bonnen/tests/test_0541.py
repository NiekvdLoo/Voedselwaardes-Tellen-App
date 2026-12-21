"""0.5.41: regels_categorie_gelijk, categorie bij nieuw_product (niet meer stil 'Droog'), meta_bron 'definitie'
en de read-only lijst basis_producten."""
from datetime import date

from app import brievenbus, db, geheugen, main

from conftest import maak_bon, maak_product, maak_regel

WAARDEN = {"kcal": 120, "eiwit": 4, "kh": 20, "suiker": 2, "vet": 3, "verzadigd": 1, "vezel": 2, "zout": 0.5}
VANDAAG = date.today().isoformat()


def _regel(rid: int) -> dict:
    with db.get_conn() as conn:
        return dict(conn.execute("SELECT * FROM regels WHERE id = ?", (rid,)).fetchone())


def _zet_cat(pid: int, cat: str):
    with db.get_conn() as conn:
        conn.execute("UPDATE producten SET categorie = ? WHERE id = ?", (cat, pid))


def test_versie():
    assert main.VERSIE.startswith("0.5.")


# 1. regels_categorie_gelijk ---------------------------------------------------------------------------------------

def _opzet():
    geheugen.migreer_eigen_waarden()  # gebeurt in de app bij het opstarten
    pid = maak_product("Volkoren brood", "Brood", categorie="Brood")
    bon = maak_bon(VANDAAG)
    gewoon = maak_regel(bon, "AH VOLKOREN", categorie="Zuivel", dagen=4, product_id=pid)
    al_goed = maak_regel(bon, "AH VOLKOREN 2", categorie="Brood", product_id=pid)
    niek = maak_regel(bon, "AH VOLKOREN 3", categorie="Zuivel", product_id=pid)
    maaltijd = maak_regel(bon, "Boterham", categorie="Beleg", product_id=pid)
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET eigen_waarden = 1 WHERE id = ?", (niek,))
        conn.execute("UPDATE regels SET hand_toegevoegd = 1 WHERE id = ?", (maaltijd,))
    return pid, gewoon, al_goed, niek, maaltijd


def test_categorie_gelijk_proefrun_verandert_niets():
    pid, gewoon, _, niek, maaltijd = _opzet()
    voor = _regel(gewoon)
    uit = brievenbus._verwerk_antwoord({"regels_categorie_gelijk": {"product_ids": [pid], "proefrun": True}})
    res = uit["regels_categorie_gelijk"]
    assert res["proefrun"] is True and res["aantal"] == 1
    assert res["regels"] == [{"regel_id": gewoon, "product_id": pid, "naam": "AH VOLKOREN",
                              "oude_categorie": "Zuivel", "nieuwe_categorie": "Brood"}]
    assert res["overgeslagen"] == {"maaltijd": 1, "door_niek": 1}
    assert _regel(gewoon) == voor


def test_categorie_gelijk_zonder_proefrun_is_ook_proef():
    pid, gewoon, *_ = _opzet()
    res = brievenbus.regels_categorie_gelijk({"product_ids": [pid]})
    assert res["proefrun"] is True and _regel(gewoon)["categorie"] == "Zuivel"


def test_categorie_gelijk_echt_zet_alleen_categorie():
    pid, gewoon, al_goed, niek, maaltijd = _opzet()
    voor = _regel(gewoon)
    res = brievenbus.regels_categorie_gelijk({"product_ids": [pid], "proefrun": False})
    assert res["proefrun"] is False and res["aantal"] == 1
    na = _regel(gewoon)
    assert na["categorie"] == "Brood"
    assert {k: v for k, v in na.items() if k != "categorie"} == {k: v for k, v in voor.items() if k != "categorie"}
    assert _regel(niek)["categorie"] == "Zuivel" and _regel(maaltijd)["categorie"] == "Beleg"
    assert _regel(al_goed)["categorie"] == "Brood"
    # tweede keer: niets meer te doen
    assert brievenbus.regels_categorie_gelijk({"product_ids": [pid], "proefrun": False})["aantal"] == 0


def test_categorie_gelijk_status_hand_is_van_niek():
    """Ook zonder de kolom eigen_waarden (oude database) telt status hand als regel van Niek."""
    pid = maak_product("Kaas", "Kaas", categorie="Beleg")
    rid = maak_regel(maak_bon(VANDAAG), "KAAS", categorie="Zuivel", product_id=pid)
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET status = 'hand' WHERE id = ?", (rid,))
    res = brievenbus.regels_categorie_gelijk({"product_ids": [pid], "proefrun": False})
    assert res["aantal"] == 0 and res["overgeslagen"]["door_niek"] == 1 and _regel(rid)["categorie"] == "Zuivel"


def test_categorie_gelijk_droog_alleen_met_toestemming():
    pid = maak_product("Rijst", "Rijst", categorie="Droog")
    rid = maak_regel(maak_bon(VANDAAG), "RIJST", categorie="Zuivel", product_id=pid)
    res = brievenbus.regels_categorie_gelijk({"product_ids": [pid], "proefrun": False})
    assert res["aantal"] == 0 and "Droog" in res["meldingen"][0] and _regel(rid)["categorie"] == "Zuivel"
    res = brievenbus.regels_categorie_gelijk({"product_ids": [pid], "proefrun": False, "droog_toegestaan": [pid]})
    assert res["aantal"] == 1 and _regel(rid)["categorie"] == "Droog"


def test_categorie_gelijk_meldingen_bij_onzin():
    pid = maak_product("Ding", "Ding", categorie="Rommel")
    res = brievenbus.regels_categorie_gelijk({"product_ids": ["x", 99999, pid]})
    assert len(res["meldingen"]) == 3 and res["aantal"] == 0
    assert "fout" in brievenbus.regels_categorie_gelijk({"product_ids": "1"})


# 2. categorie bij nieuw_product -----------------------------------------------------------------------------------

def _bonregel(cat: str = "Zuivel") -> int:
    bon = maak_bon(VANDAAG, winkel="AH")
    with db.get_conn() as conn:
        return conn.execute(
            "INSERT INTO regels (bon_id, naam, bonnaam, aantal, gewicht_g, kcal, categorie, status, reden) "
            "VALUES (?, 'AH MEERGRANEN', 'AH MEERGRANEN', 1, 800, 300, ?, 'gok', 'voorlopig')", (bon, cat)).lastrowid


def _nieuw(**extra) -> dict:
    return {"naam": "AH Meergranenbrood 800 g", "merk": "AH", "categorie": "Brood", "subcategorie": "Brood",
            "gewicht_g": 800, "bron_url": "https://www.ah.nl/producten/brood", **WAARDEN, **extra}


def test_nieuw_product_zet_categorie_op_variant_en_regel():
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "meergranen", "nieuw_product": _nieuw()}])
    assert "fout" not in uit[0], uit
    r = _regel(rid)
    p = geheugen.product(r["product_id"])
    assert p["niveau"] == "variant" and p["categorie"] == "Brood"
    assert r["categorie"] == "Brood"


def test_nieuw_product_onbekende_categorie_wordt_gemeld():
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "meergranen",
                                        "nieuw_product": _nieuw(categorie="Bakkerij-ding")}])
    assert any("onbekend" in m for m in uit[0].get("meldingen", [])), uit
    r = _regel(rid)
    assert r["categorie"] == "Zuivel" and geheugen.product(r["product_id"])["categorie"] == "Zuivel"


def test_maak_variant_erft_categorie_van_basis():
    basis = geheugen.maak_basis("Kwark", "Zuivel", WAARDEN, "nevo")
    v = geheugen.maak_variant(basis["id"], "AH Kwark", "AH", "AH", 500, WAARDEN, "antigravity")
    assert v["categorie"] == "Zuivel"
    v2 = geheugen.maak_variant(basis["id"], "Jumbo Kwark", "Jumbo", "Jumbo", 500, WAARDEN, "antigravity",
                               categorie="Zuivel")
    assert v2["categorie"] == "Zuivel"


def test_maaltijd_nieuw_product_krijgt_eigen_categorie():
    with db.get_conn() as conn:
        bon = conn.execute(
            "INSERT INTO bonnen (winkel, datum, bron, soort, status, extra_json) VALUES ('Uit eten / snack', ?, 'zelf', "
            "'maaltijd', 'klaar', '{\"tekst\": \"broodje\"}')", (VANDAAG,)).lastrowid
    uit = brievenbus.maaltijd_aanpassen([{"bon_id": bon, "tekst_bevat": "broodje", "zeker": True, "onderdelen": [
        {"naam": "Pistolet", "gram": 60, "nieuw_product": {"naam": "Pistolet wit", "categorie": "Brood",
                                                           "subcategorie": "Broodjes", "bron_url": "NEVO", **WAARDEN}}]}])
    assert "fout" not in uit[0], uit
    pid = uit[0]["onderdelen"][0]["product_id"]
    assert geheugen.product(pid)["categorie"] == "Brood"
    with db.get_conn() as conn:
        assert conn.execute("SELECT categorie FROM regels WHERE bon_id = ?", (bon,)).fetchone()["categorie"] == "Brood"


# 3. meta_bron definitie -------------------------------------------------------------------------------------------

def test_meta_bron_definitie_geaccepteerd():
    uit, gen = geheugen.schoon_metavelden({"meta_bron": "Definitie"})
    assert uit["meta_bron"] == "definitie" and gen == []
    uit, gen = geheugen.schoon_metavelden({"meta_bron": "nevo"})
    assert "meta_bron" not in uit and "definitie" in gen[0]


def test_meta_bron_definitie_via_bijwerken_en_beschermd_tegen_off():
    pid = maak_product("Wortel", "Wortels", categorie="Groente/fruit")
    res = brievenbus._verwerk_antwoord({"producten": [{"id": pid, "actie": "bijwerken", "velden": {
        "nova_groep": 1, "meta_bron": "definitie"}}]})
    assert not res.get("genegeerd"), res
    assert geheugen.product(pid)["off_meta"]["meta_bron"] == "definitie"
    geheugen.zet_off_info(pid, "", {"nova_groep": 3, "nutriscore": "c", "green_score": "b"})
    p = geheugen.product(pid)
    assert p["nova_groep"] == 1 and p["off_meta"]["meta_bron"] == "definitie"
    assert p["nutriscore"] == "c" and p["off_meta"]["green_score"] == "b"  # lege velden mogen wel aangevuld


def test_meta_bron_definitie_bij_nieuw_product():
    rid = _bonregel()
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "meergranen",
                                        "nieuw_product": _nieuw(nova_groep=1, meta_bron="definitie")}])
    assert not uit[0].get("meldingen"), uit
    assert geheugen.product(_regel(rid)["product_id"])["off_meta"]["meta_bron"] == "definitie"


# 4. basis_producten -----------------------------------------------------------------------------------------------

def test_basis_producten_alleen_gecontroleerd_en_zoek():
    geheugen.maak_basis("Wortel", "Groente/fruit", WAARDEN, "nevo", subcategorie="Wortels")
    geheugen.maak_basis("Winterpeen", "Groente/fruit", WAARDEN, "nevo", subcategorie="Wortels")
    geheugen.maak_basis("Gok-snack", "Snacks", WAARDEN, "ai_nuc")
    res = brievenbus._verwerk_antwoord({"basis_producten": {}})["basis_producten"]
    namen = [p["naam"] for p in res["producten"]]
    assert "Gok-snack" not in namen and {"Wortel", "Winterpeen"} <= set(namen) and res["afgekapt"] is False
    p = next(x for x in res["producten"] if x["naam"] == "Wortel")
    assert set(p) == {"id", "naam", "categorie", "subcategorie", "soort", "bron", "kcal", "keer_gegeten"}
    assert p["categorie"] == "Groente/fruit" and p["subcategorie"] == "Wortels"
    zoek = brievenbus.basis_producten({"zoek": "wortels"})
    assert {x["naam"] for x in zoek["producten"]} == {"Wortel", "Winterpeen"}
    assert "Gok-snack" in [x["naam"] for x in brievenbus.basis_producten({"alle": True})["producten"]]
