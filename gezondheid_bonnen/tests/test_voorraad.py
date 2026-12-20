"""b) dag-analyse idempotent, c) nog_niet zonder dagen_vast met snooze, d) op alleen voor die regel, e) uitschieters."""
from datetime import date, timedelta

from app import db, duur, voorraadvragen

from conftest import maak_bon, maak_product, maak_regel, regel


def _d(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _melk_die_vandaag_op_zou_zijn() -> int:
    """Aankoop van 7 dagen geleden met een duur van 7 dagen: verwachte einddatum vandaag.
    Sinds 0.5.32 wordt alleen gevraagd bij hoge kcal-impact (>= 1.000 kcal voor jouw deel), dus een kilo kaas
    (3.500 kcal, 50 % = 1.750) in plaats van een liter melk (600 kcal)."""
    return maak_regel(maak_bon(_d(-7)), "Jong belegen kaas", dagen=7, kcal=350, categorie="Beleg")


# b) ---------------------------------------------------------------------------------------------------------

def test_dag_analyse_is_idempotent_op_dezelfde_dag(client, kop):
    rid = _melk_die_vandaag_op_zou_zijn()
    eerste = client.get("/deel/dag_analyse", headers=kop).json()
    tweede = client.get("/deel/dag_analyse", headers=kop).json()
    assert eerste == tweede
    assert eerste["datum"] == date.today().isoformat()
    assert eerste["samenvatting"]
    assert [v["regel_id"] for v in eerste["vragen"]] == [rid]
    v = eerste["vragen"][0]
    assert set(v) >= {"regel_id", "naam", "gekocht", "winkel", "reden", "dagen_sinds_start"}
    assert "gekocht op" in v["reden"]


def test_dag_analyse_blijft_gelijk_ook_als_er_later_kandidaten_bijkomen(client, kop):
    _melk_die_vandaag_op_zou_zijn()
    eerste = client.get("/deel/dag_analyse", headers=kop).json()
    maak_regel(maak_bon(_d(-7)), "Yoghurt", dagen=7)
    assert client.get("/deel/dag_analyse", headers=kop).json() == eerste


def test_dag_analyse_laat_beantwoorde_vragen_weg(client, kop):
    rid = _melk_die_vandaag_op_zou_zijn()
    assert client.get("/deel/dag_analyse", headers=kop).json()["vragen"]
    client.post(f"/deel/antwoord?regel_id={rid}&status=overslaan", headers=kop)
    assert client.get("/deel/dag_analyse", headers=kop).json()["vragen"] == []


def test_dag_analyse_zonder_sleutel_geweigerd(client):
    assert client.get("/deel/dag_analyse").status_code == 401


def test_oude_dag_analyses_worden_opgeruimd(client, kop):
    db.set_instelling("dag_analyse_" + _d(-8), "{}")
    db.set_instelling("dag_analyse_" + _d(-6), "{}")
    client.get("/deel/dag_analyse", headers=kop)
    assert db.get_instelling("dag_analyse_" + _d(-8), "weg") == "weg"
    assert db.get_instelling("dag_analyse_" + _d(-6), "weg") == "{}"


def test_niets_gelogd_vandaag_geeft_rustige_constatering(client, kop):
    maak_regel(maak_bon(_d(-2)), "Halfvolle melk", dagen=7)
    tekst = client.get("/deel/dag_analyse", headers=kop).json()["samenvatting"]
    assert tekst.startswith("Vandaag heb je nog niets gelogd")


# c) ---------------------------------------------------------------------------------------------------------

def test_nog_niet_zet_geen_dagen_vast_en_snoozet(client, kop):
    rid = _melk_die_vandaag_op_zou_zijn()
    r = client.post(f"/deel/antwoord?regel_id={rid}&status=nog_niet", headers=kop)
    assert r.status_code == 200
    na = regel(rid)
    assert na["dagen_vast"] == 0
    assert na["dagen"] == 7  # duur ongewijzigd
    rijen, duren, _ = duur._laad_regels_met_bon()
    for dag in range(voorraadvragen.SNOOZE_DAGEN):
        vandaag = date.today() + timedelta(days=dag)
        assert rid not in [v["regel_id"] for v in voorraadvragen.kandidaten(vandaag, rijen, duren)]
    na_snooze = date.today() + timedelta(days=voorraadvragen.SNOOZE_DAGEN)
    assert rid in [v["regel_id"] for v in voorraadvragen.kandidaten(na_snooze, rijen, duren)]


def test_oude_parameter_op_false_werkt_als_nog_niet(client, kop):
    rid = _melk_die_vandaag_op_zou_zijn()
    assert client.post(f"/deel/antwoord?regel_id={rid}&op=false", headers=kop).status_code == 200
    assert regel(rid)["dagen_vast"] == 0
    assert voorraadvragen.geblokkeerd(rid, date.today())


def test_overslaan_verandert_duur_niet_en_vraagt_nooit_meer(client, kop):
    rid = _melk_die_vandaag_op_zou_zijn()
    client.post(f"/deel/antwoord?regel_id={rid}&status=overslaan", headers=kop)
    assert regel(rid)["dagen"] == 7 and regel(rid)["dagen_vast"] == 0
    assert voorraadvragen.geblokkeerd(rid, date.today() + timedelta(days=30))


def test_ongeldige_status_geeft_400(client, kop):
    rid = _melk_die_vandaag_op_zou_zijn()
    assert client.post(f"/deel/antwoord?regel_id={rid}&status=misschien", headers=kop).status_code == 400
    assert client.post(f"/deel/antwoord?regel_id={rid}", headers=kop).status_code == 400


# d) ---------------------------------------------------------------------------------------------------------

def test_op_werkt_alleen_de_duur_van_die_regel_bij(client, kop):
    pid = maak_product("Halfvolle melk", "melk")
    eerder = maak_regel(maak_bon(_d(-14)), "Halfvolle melk", product_id=pid)
    nu = maak_regel(maak_bon(_d(-5)), "Halfvolle melk", product_id=pid)
    voor = regel(eerder)
    r = client.post(f"/deel/antwoord?regel_id={nu}&status=op", headers=kop)
    assert r.status_code == 200 and r.json()["dagen"] == 5
    assert regel(nu)["dagen"] == 5 and regel(nu)["dagen_vast"] == 1
    assert regel(eerder) == voor  # de vorige aankoop blijft ongemoeid
    assert voorraadvragen.geblokkeerd(nu, date.today())


def test_oude_parameter_op_true_werkt_als_op(client, kop):
    rid = _melk_die_vandaag_op_zou_zijn()
    assert client.post(f"/deel/antwoord?regel_id={rid}&op=true", headers=kop).json()["dagen"] == 7
    assert regel(rid)["dagen_vast"] == 1


# e) ---------------------------------------------------------------------------------------------------------

def test_een_trage_verpakking_zet_de_volgende_aankoop_niet_vast(client, kop):
    """Melk elke 7 dagen (1 liter); één pak was pas na 21 dagen op. De volgende aankoop blijft dicht bij 7 dagen."""
    pid = maak_product("Halfvolle melk", "melk")
    for n in (-49, -42, -35, -28):
        maak_regel(maak_bon(_d(n)), "Halfvolle melk", product_id=pid)
    traag = maak_regel(maak_bon(_d(-21)), "Halfvolle melk", product_id=pid, dagen=21, dagen_vast=1)
    volgende = maak_regel(maak_bon(_d(0)), "Halfvolle melk", product_id=pid)
    rijen, duren, _ = duur._laad_regels_met_bon()
    assert duren[traag] == 21  # die ene aankoop houdt zijn eigen duur
    assert duren[volgende] <= 8, duren[volgende]  # niet richting 21; vóór 0.5.31 werd dit 9


def test_een_snelle_verpakking_zet_de_volgende_aankoop_niet_vast(client, kop):
    pid = maak_product("Halfvolle melk", "melk")
    for n in (-49, -42, -35, -28):
        maak_regel(maak_bon(_d(n)), "Halfvolle melk", product_id=pid)
    maak_regel(maak_bon(_d(-21)), "Halfvolle melk", product_id=pid, dagen=2, dagen_vast=1)
    volgende = maak_regel(maak_bon(_d(0)), "Halfvolle melk", product_id=pid)
    _, duren, _ = duur._laad_regels_met_bon()
    assert duren[volgende] >= 5, duren[volgende]


def test_kandidaten_kiezen_dichtst_bij_einddatum():
    vandaag = date.today()
    ver = maak_regel(maak_bon(_d(-10)), "Kaas", dagen=8, kcal=350, categorie="Beleg")            # einde 2 dagen geleden
    dichtbij = maak_regel(maak_bon(_d(-7)), "Pindakaas", dagen=7, kcal=600, categorie="Beleg")   # einde vandaag
    buiten = maak_regel(maak_bon(_d(-20)), "Rijst", dagen=10, kcal=350, categorie="Droog")      # einde 10 dagen geleden
    rijen, duren, _ = duur._laad_regels_met_bon()
    ids = [v["regel_id"] for v in voorraadvragen.kandidaten(vandaag, rijen, duren)]
    assert ids == [dichtbij, ver]
    assert buiten not in ids
