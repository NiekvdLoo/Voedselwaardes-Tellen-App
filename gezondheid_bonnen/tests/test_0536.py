"""0.5.36: avondeten verplaatsen bij een nieuwe maaltijd (doorschuiven, lege dag, nog te plannen, laat staan)."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import avondeten, db, duur, main

from conftest import maak_bon, maak_product, maak_regel, regel

D = date.today()


def _d(n: int, basis: date = D) -> str:
    return (basis + timedelta(days=n)).isoformat()


@pytest.fixture
def ingress():
    return TestClient(main.app, client=(main.INGRESS_IP, 50000))


def _vlees(datum: str, dagen: int, naam: str = "Kipfilet", categorie: str = "Vlees", product_id=None) -> int:
    # 500 g x 200 kcal/100 g = 1000 kcal, 100 % voor mij
    rid = maak_regel(maak_bon(datum), naam, gewicht_g=500, kcal=200, categorie=categorie, dagen=dagen,
                     dagen_vast=1, product_id=product_id)
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET deel_pct = 100 WHERE id = ?", (rid,))
    return rid


def _dagen(rid: int) -> list:
    rijen, duren, _ = duur._laad_regels_met_bon()
    r = next(x for x in rijen if x["id"] == rid)
    return [d.isoformat() for d in duur.bedekte_dagen(r, duren[rid])]


def _kcal(dag: str) -> float:
    rijen, duren, sd = duur._laad_regels_met_bon()
    return duur._inname_voor_dag(date.fromisoformat(dag), rijen, duren, sd)["kcal"]


def _maaltijd(ingress, datum: str = "vandaag") -> dict:
    r = ingress.post("/api/maaltijd", data={"tekst": "pizza uit eten", "datum": datum})
    assert r.status_code == 200, r.text
    return r.json()


def test_migratie_voegt_kolommen_toe_zonder_dataverlies():
    rid = _vlees(_d(0), 1)
    with db.get_conn() as conn:
        # oude database nabootsen: kolommen weg, daarna opnieuw starten
        for kolom in ("start_vast", "overslaan", "pauze_op"):
            conn.execute(f"ALTER TABLE regels DROP COLUMN {kolom}")
    db.init_db()
    r = regel(rid)
    assert (r["naam"], r["start_vast"], r["overslaan"], r["pauze_op"]) == ("Kipfilet", "", "", "")
    db.init_db()  # tweede keer: niets dubbel
    assert _dagen(rid) == [_d(0)]


def test_maaltijd_vandaag_of_gisteren(ingress):
    assert _maaltijd(ingress)["datum"] == _d(0)
    m = _maaltijd(ingress, "gisteren")
    assert m["datum"] == _d(-1)
    with db.get_conn() as conn:
        assert conn.execute("SELECT datum FROM bonnen WHERE id = ?", (m["id"],)).fetchone()["datum"] == _d(-1)
    assert ingress.post("/api/maaltijd", data={"tekst": "x", "datum": _d(-5)}).status_code == 400


def test_duur_1_schuif_een_dag_door(ingress):
    rid = _vlees(_d(0), 1)
    m = _maaltijd(ingress)
    assert [o["regel_id"] for o in m["overlap"]] == [rid]
    assert m["overlap"][0]["gestart"] is False
    assert _kcal(_d(0)) == 1000
    r = ingress.post("/api/avondeten/verplaats", json={"datum": "vandaag", "keuzes": [{"regel_id": rid, "keuze": "door"}]})
    assert r.json()["resultaat"][0]["ok"]
    assert regel(rid)["start_vast"] == _d(1)
    assert _dagen(rid) == [_d(1)]
    assert _kcal(_d(0)) == 0 and _kcal(_d(1)) == 1000
    # nog een keer dezelfde tik: niets dubbel
    ingress.post("/api/avondeten/verplaats", json={"datum": "vandaag", "keuzes": [{"regel_id": rid, "keuze": "door"}]})
    assert _dagen(rid) == [_d(1)]


def test_al_gestarte_meerdaagse_regel_houdt_eerdere_dag(ingress):
    rid = _vlees(_d(-1), 3)  # gisteren t/m morgen
    voor_gisteren = _kcal(_d(-1))
    m = _maaltijd(ingress)
    o = m["overlap"][0]
    assert (o["regel_id"], o["dag_nr"], o["gestart"]) == (rid, 2, True)
    ingress.post("/api/avondeten/verplaats", json={"datum": "vandaag", "keuzes": [{"regel_id": rid, "keuze": "door"}]})
    r = regel(rid)
    assert r["start_vast"] == "" and r["overslaan"] == _d(0)
    assert _dagen(rid) == [_d(-1), _d(1), _d(2)]
    assert _kcal(_d(-1)) == voor_gisteren  # gisteren blijft precies gelijk
    assert _kcal(_d(0)) == 0


def test_eerstvolgende_lege_dag_over_zondag_heen():
    za = date(2026, 12, 26)  # zaterdag
    a = _vlees(za.isoformat(), 1)
    b = _vlees((za + timedelta(days=1)).isoformat(), 1, naam="Zalm", categorie="Vis")  # zondag bezet
    uit = avondeten.verplaats(za, [{"regel_id": a, "keuze": "lege_dag"}])
    assert uit[0]["ok"] and "28-12" in uit[0]["tekst"]
    assert _dagen(a) == ["2026-12-28"]  # maandag: volgende week
    assert _dagen(b) == ["2026-12-27"]
    volgende = duur.weekoverzicht(date(2026, 12, 28))
    assert volgende["per_dag"][0]["kcal"] == 1000
    assert duur.weekoverzicht(date(2026, 12, 21))["per_dag"][5]["kcal"] == 0  # zaterdag leeg


def test_twee_regels_naar_lege_dag_landen_niet_op_dezelfde_dag():
    za = date(2026, 12, 26)
    a = _vlees(za.isoformat(), 1)
    b = _vlees(za.isoformat(), 1, naam="Gehakt")
    avondeten.verplaats(za, [{"regel_id": a, "keuze": "lege_dag"}, {"regel_id": b, "keuze": "lege_dag"}])
    assert _dagen(a) == ["2026-12-27"]
    assert _dagen(b) == ["2026-12-28"]


def test_nog_te_plannen_en_weer_inplannen(ingress):
    rid = _vlees(_d(0), 2)  # vandaag en morgen
    _maaltijd(ingress)
    ingress.post("/api/avondeten/verplaats", json={"datum": "vandaag", "keuzes": [{"regel_id": rid, "keuze": "pauze"}]})
    assert regel(rid)["pauze_op"] == _d(0)
    assert _dagen(rid) == []
    assert _kcal(_d(0)) == 0 and _kcal(_d(1)) == 0
    week = ingress.get("/api/week").json()
    lijst = week["nog_te_plannen"]
    assert [x["regel_id"] for x in lijst] == [rid]
    assert lijst[0]["dagen_over"] == 2 and lijst[0]["kcal"] == 1000
    # gepauzeerd ligt nog in huis: voorraad telt hem helemaal
    rijen, duren, sd = duur._laad_regels_met_bon()
    assert duur.voorraad(D, rijen, duren, sd)["resterend"]["kcal"] == 1000
    r = ingress.post(f"/api/avondeten/{rid}/inplannen", json={"datum": _d(3)})
    assert r.json()["datum"] == _d(3)
    assert regel(rid)["pauze_op"] == "" and regel(rid)["start_vast"] == _d(3)
    assert _dagen(rid) == [_d(3), _d(4)]
    assert ingress.get("/api/week").json()["nog_te_plannen"] == []
    assert ingress.post(f"/api/avondeten/{rid}/inplannen", json={}).status_code == 404  # staat niet meer op pauze


def test_gestarte_regel_op_pauze_houdt_eerdere_dag_en_gaat_later_verder():
    rid = _vlees(_d(-1), 3)
    avondeten.verplaats(D, [{"regel_id": rid, "keuze": "pauze"}])
    assert _dagen(rid) == [_d(-1)]
    lijst = avondeten.gepauzeerd()
    assert lijst[0]["dagen_over"] == 2
    avondeten.inplannen(rid, None)  # eerstvolgende lege dag vanaf vandaag
    assert _dagen(rid) == [_d(-1), _d(0), _d(1)]
    assert regel(rid)["overslaan"] == ""


def test_melding_voor_houdbaarheid():
    rid = _vlees(_d(-6), 1)  # Vlees: 7 dagen goed, dus vandaag de laatste dag
    avondeten.verplaats(date.fromisoformat(_d(-6)), [{"regel_id": rid, "keuze": "pauze"}])
    x = avondeten.gepauzeerd()[0]
    assert x["houdbaar_tot"] == _d(0) and x["melding"] == "vandaag de laatste dag"
    assert avondeten.gepauzeerd(D + timedelta(days=2))[0]["melding"].startswith("over de datum sinds")
    assert avondeten.gepauzeerd(D - timedelta(days=3))[0]["melding"] == ""


def test_start_met_tweede_aankoop_schuift_mee_en_overlapt_niet():
    pid = maak_product("Kipfilet", "kip", categorie="Vlees")
    a = _vlees(_d(-1), 3, product_id=pid)  # gisteren t/m morgen
    b = _vlees(_d(0), 2, product_id=pid)   # vandaag gekocht, wacht tot a op is
    assert _dagen(b) == [_d(2), _d(3)]
    avondeten.verplaats(D, [{"regel_id": a, "keuze": "door"}])
    assert _dagen(a) == [_d(-1), _d(1), _d(2)]
    assert _dagen(b) == [_d(3), _d(4)]  # wacht nog steeds: geen overlap
    assert not set(_dagen(a)) & set(_dagen(b))


def test_start_bij_gepauzeerde_voorganger():
    pid = maak_product("Kipfilet", "kip", categorie="Vlees")
    a = _vlees(_d(-1), 3, product_id=pid)
    b = _vlees(_d(0), 2, product_id=pid)
    avondeten.verplaats(D, [{"regel_id": a, "keuze": "pauze"}])
    # b schuift niet naar voren in het gat van vandaag (daar at je iets anders) en houdt zijn plek
    assert _dagen(b) == [_d(2), _d(3)]
    assert _kcal(_d(0)) == 0
    # a weer inplannen na b: b is nog niet begonnen en blijft staan, a komt erachter
    avondeten.inplannen(a, date.fromisoformat(_d(4)))
    assert _dagen(a) == [_d(-1), _d(4), _d(5)]
    assert not set(_dagen(a)) & set(_dagen(b))


def test_inplannen_laat_al_begonnen_latere_aankoop_staan():
    pid = maak_product("Kipfilet", "kip", categorie="Vlees")
    a = _vlees(_d(-4), 1, product_id=pid)
    avondeten.verplaats(date.fromisoformat(_d(-4)), [{"regel_id": a, "keuze": "pauze"}])
    b = _vlees(_d(-2), 3, product_id=pid)  # al begonnen
    assert _dagen(b) == [_d(-2), _d(-1), _d(0)]
    avondeten.inplannen(a, date.fromisoformat(_d(0)))
    assert _dagen(b) == [_d(-2), _d(-1), _d(0)]  # niets met terugwerkende kracht
    assert regel(b)["start_vast"] == _d(-2)


def test_laat_staan_doet_niets(ingress):
    rid = _vlees(_d(0), 2)
    voor = regel(rid)
    ingress.post("/api/avondeten/verplaats", json={"datum": "vandaag", "keuzes": [{"regel_id": rid, "keuze": "laat"}]})
    assert regel(rid) == voor
    assert _dagen(rid) == [_d(0), _d(1)]


def test_geen_overlap_voor_andere_categorie_of_deel_nul(ingress):
    maak_regel(maak_bon(_d(0)), "Melk", categorie="Zuivel", dagen=1)
    rid = _vlees(_d(0), 1)
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET deel_pct = 0 WHERE id = ?", (rid,))
    assert _maaltijd(ingress)["overlap"] == []


def test_nog_eens_met_overlap(ingress):
    bron = maak_bon(_d(-3), winkel="Uit eten / snack", soort="maaltijd")
    pizza = maak_regel(bron, "Pizza", gewicht_g=300, kcal=250, categorie="Maaltijd")
    with db.get_conn() as conn:  # 0.5.42: zoals in de app is een maaltijdregel hand_toegevoegd (1 dag)
        conn.execute("UPDATE regels SET hand_toegevoegd = 1 WHERE id = ?", (pizza,))
    rid = _vlees(_d(-1), 1)
    r = ingress.post(f"/api/maaltijd/{bron}/nog_eens?datum=gisteren").json()
    assert r["datum"] == _d(-1)
    assert [o["regel_id"] for o in r["overlap"]] == [rid]
