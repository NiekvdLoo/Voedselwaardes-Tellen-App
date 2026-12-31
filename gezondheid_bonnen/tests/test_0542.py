"""0.5.42: standaardduur Maaltijd 7 dagen voor bonregels (handmatige maaltijden blijven 1 dag), deel_pct en prijs
in regels_aanpassen, en de brievenbusactie regels_verwijderen."""
from datetime import date

from app import brievenbus, db, duur, geheugen, main

from conftest import maak_bon, maak_regel

VANDAAG = date.today().isoformat()


def _regel(rid: int):
    with db.get_conn() as conn:
        r = conn.execute("SELECT * FROM regels WHERE id = ?", (rid,)).fetchone()
    return dict(r) if r else None


def _duur(rid: int) -> int:
    with db.get_conn() as conn:
        rijen = [dict(r) for r in conn.execute(
            "SELECT r.*, b.datum, b.aangemaakt, b.status AS status_bon, '' AS productgroep "
            "FROM regels r JOIN bonnen b ON b.id = r.bon_id")]
    return duur.effectieve_dagen_map(rijen)[rid]


def test_versie():
    assert main.VERSIE.startswith("0.5.")


# 1. standaardduren ------------------------------------------------------------------------------------------------

def test_maaltijd_bonregel_standaard_7_dagen():
    assert duur.VASTE_STANDAARDEN["Maaltijd"] == 7
    rid = maak_regel(maak_bon(VANDAAG), "AH LASAGNE", gewicht_g=450, categorie="Maaltijd")
    assert _duur(rid) == 7
    # meegeschaald met het gewicht: een kleine maaltijd gaat korter mee, nooit onder 1 dag
    assert duur.standaardduur("Maaltijd", 900) == 14 and duur.standaardduur("Maaltijd", 50) >= 1


def test_handmatige_maaltijd_blijft_1_dag_ook_zonder_dagen():
    bon = maak_bon(VANDAAG, winkel="Uit eten / snack")
    rid = maak_regel(bon, "Lasagne", gewicht_g=450, categorie="Maaltijd")
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET hand_toegevoegd = 1, dagen = NULL WHERE id = ?", (rid,))
    assert _duur(rid) == duur.MAALTIJD_HAND_DAGEN == 1
    # Niek kan het zelf aanpassen
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET dagen = 2 WHERE id = ?", (rid,))
    assert _duur(rid) == 2


def test_eigen_duur_gaat_voor_op_de_standaard():
    rid = maak_regel(maak_bon(VANDAAG), "AH NASI", gewicht_g=450, categorie="Maaltijd", dagen=1, dagen_vast=1)
    assert _duur(rid) == 1


# 2. deel_pct en prijs ---------------------------------------------------------------------------------------------

def test_deel_pct_en_prijs_aanpassen():
    rid = maak_regel(maak_bon(VANDAAG), "AH HALFVOLLE MELK")
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "melk", "deel_pct": 100, "prijs": 1.29}])
    assert "fout" not in uit[0], uit
    assert (uit[0]["oud_deel_pct"], uit[0]["nieuw_deel_pct"]) == (None, 100)
    assert (uit[0]["oude_prijs"], uit[0]["nieuwe_prijs"]) == (0, 1.29)
    r = _regel(rid)
    assert r["deel_pct"] == 100 and r["prijs"] == 1.29


def test_deel_pct_nul_en_null():
    rid = maak_regel(maak_bon(VANDAAG), "AH HALFVOLLE MELK")
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "melk", "deel_pct": 0}])
    assert "fout" not in uit[0] and _regel(rid)["deel_pct"] == 0
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "melk", "deel_pct": None}])
    assert (uit[0]["oud_deel_pct"], uit[0]["nieuw_deel_pct"]) == (0, None) and _regel(rid)["deel_pct"] is None


def test_ongeldige_deel_pct_en_prijs():
    rid = maak_regel(maak_bon(VANDAAG), "AH HALFVOLLE MELK")
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "melk", "deel_pct": 150, "prijs": -2}])
    assert uit[0]["fout"] == "niets om aan te passen" and len(uit[0]["meldingen"]) == 2
    # geldig veld gaat door, ongeldig wordt gemeld
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "melk", "deel_pct": "veel", "prijs": 0.99}])
    assert uit[0]["nieuwe_prijs"] == 0.99 and "deel_pct" in uit[0]["meldingen"][0]
    assert _regel(rid)["deel_pct"] is None


def test_deel_pct_met_verkeerde_naam_bevat():
    rid = maak_regel(maak_bon(VANDAAG), "AH HALFVOLLE MELK")
    uit = brievenbus.regels_aanpassen([{"regel_id": rid, "naam_bevat": "kaas", "deel_pct": 100}])
    assert "fout" in uit[0] and _regel(rid)["deel_pct"] is None


# 3. regels_verwijderen --------------------------------------------------------------------------------------------

def test_verwijderen_proefrun_en_echt():
    bon = maak_bon(VANDAAG)
    rid = maak_regel(bon, "AH TROSTOMATEN", gewicht_g=500)
    maak_regel(bon, "AH MELK")
    res = brievenbus._verwerk_antwoord({"regels_verwijderen": [
        {"regel_id": rid, "bon_id": bon, "naam_bevat": "trostomaten"}]})["regels_verwijderen"]
    assert res[0]["proefrun"] is True and res[0]["verwijderd"] is False and _regel(rid)
    regel = res[0]["regel"]
    assert (regel["regel_id"], regel["bon_id"], regel["naam"], regel["gewicht_g"], regel["prijs"], regel["product_id"]) == \
        (rid, bon, "AH TROSTOMATEN", 500, 0, None)
    res = brievenbus.regels_verwijderen([{"regel_id": rid, "bon_id": bon, "naam_bevat": "trostomaten", "proefrun": False}])
    assert res[0]["verwijderd"] is True and _regel(rid) is None
    with db.get_conn() as conn:  # een boodschappenbon blijft staan, ook als hij leeg raakt
        assert conn.execute("SELECT id FROM bonnen WHERE id = ?", (bon,)).fetchone()


def test_verwijderen_weigert_verkeerde_bon_of_naam():
    bon, ander = maak_bon(VANDAAG), maak_bon(VANDAAG)
    rid = maak_regel(bon, "AH TROSTOMATEN")
    res = brievenbus.regels_verwijderen([
        {"regel_id": rid, "bon_id": ander, "naam_bevat": "trostomaten", "proefrun": False},
        {"regel_id": rid, "bon_id": bon, "naam_bevat": "komkommer", "proefrun": False},
        {"regel_id": rid, "naam_bevat": "trostomaten", "proefrun": False},
        {"regel_id": 99999, "bon_id": bon, "naam_bevat": "x", "proefrun": False}])
    assert all("fout" in x for x in res) and _regel(rid)


def test_verwijderen_weigert_door_niek_en_maaltijd():
    geheugen.migreer_eigen_waarden()
    bon = maak_bon(VANDAAG)
    niek = maak_regel(bon, "AH KAAS")
    hand = maak_regel(bon, "AH BROOD")
    maaltijd = maak_regel(bon, "Boterham")
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET eigen_waarden = 1 WHERE id = ?", (niek,))
        conn.execute("UPDATE regels SET status = 'hand' WHERE id = ?", (hand,))
        conn.execute("UPDATE regels SET hand_toegevoegd = 1 WHERE id = ?", (maaltijd,))
    res = brievenbus.regels_verwijderen([
        {"regel_id": niek, "bon_id": bon, "naam_bevat": "kaas", "proefrun": False},
        {"regel_id": hand, "bon_id": bon, "naam_bevat": "brood", "proefrun": False},
        {"regel_id": maaltijd, "bon_id": bon, "naam_bevat": "boterham", "proefrun": False}])
    assert "door_niek" in res[0]["fout"] and "door_niek" in res[1]["fout"] and "maaltijd" in res[2]["fout"]
    assert _regel(niek) and _regel(hand) and _regel(maaltijd)


def test_knop_in_de_app_werkt_nog(client):
    from fastapi.testclient import TestClient
    bon = maak_bon(VANDAAG)
    rid = maak_regel(bon, "AH MELK")
    c = TestClient(main.app, client=(main.INGRESS_IP, 50000))
    r = c.delete(f"/api/regel/{rid}")
    assert r.status_code == 200 and r.json() == {"ok": True, "bon_verwijderd": False} and _regel(rid) is None
    assert c.delete(f"/api/regel/{rid}").status_code == 404
