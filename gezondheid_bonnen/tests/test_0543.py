"""0.5.43: bewijslast voor korte geleerde duren, dagen_vast per regel (ook via regels_aanpassen) en extra
voorraadvelden voor de HA-kaart."""
import json
from datetime import date, timedelta

from app import brievenbus, db, duur, ha_push, main

from conftest import maak_bon, maak_product, maak_regel, regel

VANDAAG = date.today()


def _d(n: int) -> str:
    return (VANDAAG + timedelta(days=n)).isoformat()


def _aankopen(dagen, naam="Komkommer", groep="Komkommer", categorie="Groente/fruit", gram=350, kcal=12):
    """Per dag één bon met één regel; dagen is een lijst (dag, gram) of alleen dagen."""
    pid = maak_product(naam, groep, categorie=categorie)
    ids = []
    for x in dagen:
        n, g = x if isinstance(x, tuple) else (x, gram)
        ids.append(maak_regel(maak_bon(_d(n)), naam, gewicht_g=g, kcal=kcal, categorie=categorie, product_id=pid))
    return ids


def _geleerd():
    rijen, duren, _ = duur._laad_regels_met_bon()
    return duur.geleerde_duren(rijen), duren


def test_versie():
    assert main.VERSIE.startswith("0.5.")


# 1. bewijslast voor korte geleerde duren ------------------------------------------------------------------------

def test_ondergrens_per_soort():
    # Maaltijd: geen grens
    assert duur.ondergrens_geleerd(["Maaltijd"], [1, 1, 1], 300, [300, 300]) == 1
    # houdbaar: 5 dagen, of de kortere eigen standaard (Snack 3, Kruidenmix 1)
    assert duur.ondergrens_geleerd(["Beleg"], [2, 2, 2, 2], 150, [150, 150]) == duur.VLOER_HOUDBAAR == 5
    assert duur.ondergrens_geleerd(["Snack"], [1, 1, 1], 200, [200]) == 3
    assert duur.ondergrens_geleerd(["Kruidenmix"], [1, 1, 1], 40, [40]) == 1
    # vers: zachte vloer 4, met bewijs 2
    assert duur.ondergrens_geleerd(["Groente/fruit"], [2], 350, [350, 350]) == 4  # één interval is geen bewijs
    assert duur.ondergrens_geleerd(["Groente/fruit"], [7, 1, 7], 350, [350] * 4) == 4  # mediaan 7
    assert duur.ondergrens_geleerd(["Groente/fruit"], [2, 3, 2], 350, [350] * 4) == 2  # herhaald patroon
    assert duur.ondergrens_geleerd(["Groente/fruit"], [2, 3, 2], 100, [350] * 4) == 4  # afwijkend kleine bijkoop
    # alleen de laatste metingen tellen: een oud kort patroon vervalt
    assert duur.ondergrens_geleerd(["Vlees"], [2, 2, 2, 7, 7, 7, 7, 7, 7], 500, [500] * 10) == 4


def test_eenmalige_dubbele_aankoop_vers_blijft_minstens_4_dagen():
    """Komkommer elke week, één keer de dag erna een kleine extra: geen 1-2 dagen voor die aankopen."""
    ids = _aankopen([(-21, 700), (-14, 700), (-7, 700), (-6, 200)])
    geleerd, duren = _geleerd()
    assert duren[ids[-1]] >= 4 and duren[ids[-2]] >= 4
    assert "minstens 4 dagen" in geleerd[ids[-1]]["uitleg"]


def test_herhaald_kort_verspatroon_mag_naar_2_tot_3_dagen():
    ids = _aankopen([-12, -10, -7, -5, -2, 0])  # telkens 2-3 dagen, gelijke verpakking
    geleerd, duren = _geleerd()
    assert 2 <= duren[ids[-1]] <= 3
    assert "minstens" not in geleerd[ids[-1]]["uitleg"]
    assert geleerd[ids[-1]]["bron"] == "geleerd"


def test_houdbaar_blijft_minstens_5_dagen_ook_bij_kort_patroon():
    ids = _aankopen([-12, -10, -8, -6, -4, -2], naam="Kipfilet gerookt", groep="Kipfilet beleg", categorie="Beleg",
                    gram=150, kcal=110)
    _, duren = _geleerd()
    assert all(duren[i] >= 5 for i in ids)


def test_maaltijd_bonregels_zonder_grens():
    ids = _aankopen([-6, -5, -4, -3, -2, -1], naam="Lasagne", groep="Lasagne", categorie="Maaltijd", gram=400, kcal=150)
    _, duren = _geleerd()
    assert duren[ids[-1]] < 4


def test_eigen_vaste_duur_gaat_voor_op_de_grens():
    ids = _aankopen([-14, -7, -6])
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET dagen = 2, dagen_vast = 1 WHERE id = ?", (ids[-1],))
    _, duren = _geleerd()
    assert duren[ids[-1]] == 2


# 3. dagen_vast per regel ----------------------------------------------------------------------------------------

def test_vaste_duur_geldt_alleen_voor_die_regel_op_dezelfde_dag():
    pid = maak_product("Augurken", "Zoetzuur", categorie="Groente/fruit")
    maak_regel(maak_bon(_d(-20)), "Augurken", gewicht_g=500, product_id=pid, categorie="Groente/fruit")
    bon = maak_bon(_d(-10))
    gewoon = maak_regel(bon, "Augurken", gewicht_g=500, product_id=pid, categorie="Groente/fruit")
    vast = maak_regel(bon, "Zilveruitjes", gewicht_g=500, product_id=pid, categorie="Groente/fruit", dagen=20,
                      dagen_vast=1)
    eigen30 = maak_regel(bon, "Piccalilly", gewicht_g=500, product_id=pid, categorie="Groente/fruit", dagen=30,
                         dagen_vast=1)
    geleerd, duren = _geleerd()
    assert duren[vast] == 20 and duren[eigen30] == 30  # elk zijn eigen duur, niet de grootste van de dag
    assert geleerd[gewoon]["bron"] == "geleerd" and duren[gewoon] != 20
    uitleg = duur.dagen_uitleg(duur._laad_regels_met_bon()[0])
    assert uitleg[vast]["bron"] == uitleg[eigen30]["bron"] == "eigen"


def test_op_antwoord_bij_twee_regels_op_dezelfde_dag(client, kop):
    pid = maak_product("Komkommer", "Komkommer", categorie="Groente/fruit")
    maak_regel(maak_bon(_d(-14)), "Komkommer", gewicht_g=350, kcal=12, categorie="Groente/fruit", product_id=pid)
    bon = maak_bon(_d(-7))
    a = maak_regel(bon, "Komkommer", gewicht_g=350, kcal=12, categorie="Groente/fruit", product_id=pid)
    b = maak_regel(bon, "Komkommer mini", gewicht_g=350, kcal=12, categorie="Groente/fruit", product_id=pid)
    res = client.post(f"/deel/antwoord?regel_id={a}&status=op", headers=kop)
    assert res.status_code == 200 and res.json()["dagen"] == 7
    assert regel(a)["dagen_vast"] == 1 and regel(a)["dagen"] == 7
    assert regel(b)["dagen_vast"] == 0 and regel(b)["dagen"] is None  # de andere regel blijft gewoon geleerd
    geleerd, duren = _geleerd()
    assert duren[a] == 7 and geleerd[b]["bron"] == "geleerd"
    # het tweede antwoord voor de andere regel werkt ook
    res = client.post(f"/deel/antwoord?regel_id={b}&status=op", headers=kop)
    assert res.status_code == 200 and regel(b)["dagen_vast"] == 1


# 2. regels_aanpassen: dagen zet dagen_vast ----------------------------------------------------------------------

def test_regels_aanpassen_dagen_staat_vast_en_gaat_voor_op_geleerd():
    ids = _aankopen([-20, -10, -3], naam="Augurken", groep="Zoetzuur", gram=500)
    uit = brievenbus.regels_aanpassen([{"regel_id": ids[1], "naam_bevat": "augurk", "dagen": 30}])
    assert uit[0]["nieuwe_dagen"] == 30 and uit[0]["nieuw_dagen_vast"] is True and uit[0]["oud_dagen_vast"] is False
    assert regel(ids[1])["dagen_vast"] == 1
    _, duren = _geleerd()
    assert duren[ids[1]] == 30


def test_regels_aanpassen_dagen_vast_loslaten_en_wissen():
    ids = _aankopen([-20, -10, -3], naam="Augurken", groep="Zoetzuur", gram=500)
    brievenbus.regels_aanpassen([{"regel_id": ids[1], "naam_bevat": "augurk", "dagen": 30}])
    # loslaten: de waarde blijft als schatting, geleerd gaat weer voor
    uit = brievenbus.regels_aanpassen([{"regel_id": ids[1], "naam_bevat": "augurk", "dagen_vast": False}])
    assert uit[0]["nieuw_dagen_vast"] is False and regel(ids[1])["dagen"] == 30 and regel(ids[1])["dagen_vast"] == 0
    geleerd, duren = _geleerd()
    assert geleerd[ids[1]]["bron"] == "geleerd" and duren[ids[1]] != 30
    # dagen met dagen_vast false: alleen een schatting
    brievenbus.regels_aanpassen([{"regel_id": ids[1], "naam_bevat": "augurk", "dagen": 12, "dagen_vast": False}])
    assert regel(ids[1])["dagen"] == 12 and regel(ids[1])["dagen_vast"] == 0
    # dagen null: helemaal wissen
    brievenbus.regels_aanpassen([{"regel_id": ids[1], "naam_bevat": "augurk", "dagen": 30}])
    uit = brievenbus.regels_aanpassen([{"regel_id": ids[1], "naam_bevat": "augurk", "dagen": None}])
    assert uit[0]["nieuwe_dagen"] is None and regel(ids[1])["dagen"] is None and regel(ids[1])["dagen_vast"] == 0


# 4. extra voorraadvelden voor sensor.voeding_voorraad_kcal ------------------------------------------------------

def test_voorraad_producten_hebben_startdatum_dagen_in_voorraad_en_duur():
    maak_regel(maak_bon(_d(-3)), "Halfvolle melk", gewicht_g=1000, kcal=46, dagen=7)
    rijen, duren, deel = duur._laad_regels_met_bon()
    p = duur.voorraad(VANDAAG, rijen, duren, deel)["producten"][0]
    assert p["startdatum"] == _d(-3) and p["dagen_in_voorraad"] == 3 and p["duur_dagen"] == 7 and p["dagen_over"] == 3
    assert {"naam", "dagen_over", "kcal", "ingevroren"} <= set(p)  # bestaande velden blijven


def test_voorraad_startdatum_volgt_doorschuiven():
    ids = _aankopen([-8, -2], naam="Volle kwark", groep="Kwark", categorie="Zuivel", gram=1000, kcal=60)
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET dagen = 10, dagen_vast = 1 WHERE id = ?", (ids[0],))
    rijen, duren, deel = duur._laad_regels_met_bon()
    nieuw = next(x for x in duur.voorraad(VANDAAG, rijen, duren, deel)["producten"] if x["dagen_in_voorraad"] == 2)
    assert nieuw["startdatum"] == _d(2)  # begint als de vorige (vast 10 dagen vanaf -8) op is


def test_ha_push_payload_compact_en_onder_16kb(monkeypatch):
    for i in range(40):
        maak_regel(maak_bon(_d(-1)), f"Product met een behoorlijk lange naam nummer {i}", gewicht_g=500, kcal=300,
                   categorie="Droog", dagen=30)
    verstuurd = {}
    monkeypatch.setattr(ha_push, "_get_supervisor_token", lambda: "x")
    monkeypatch.setattr(ha_push, "_post_state", lambda e, s, a, t: verstuurd.__setitem__(e, a))
    assert ha_push.push_naar_ha()
    attrs = verstuurd["sensor.voeding_voorraad_kcal"]
    p = attrs["producten"][0]
    assert isinstance(p["dagen_in_voorraad"], int) and isinstance(p["duur_dagen"], int)
    assert date.fromisoformat(p["startdatum"]) and len(p["startdatum"]) == 10
    assert len(attrs["producten"]) == 15
    assert len(json.dumps(attrs, ensure_ascii=False).encode()) < 16 * 1024
