"""0.5.44: parallel vanaf de bondatum (parallel_vanaf), hybride geleerde duur, samenvoegen per product_id,
groep_dagen_over voor "bijna op", actief_tegelijk/stapel_hint in analyse.json."""
import json
from datetime import date, timedelta

import pytest

from app import analyse, avondeten, dag_analyse, db, duur, ha_push, main

from conftest import maak_bon, maak_product, maak_regel, regel

VANDAAG = date.today()


def _d(n: int) -> str:
    return (VANDAAG + timedelta(days=n)).isoformat()


@pytest.fixture(autouse=True)
def parallel(schone_db):
    db.set_instelling("parallel_vanaf", _d(-60))  # alle testaankopen lopen parallel, tenzij een test hem verzet


def _laad():
    rijen, duren, deel = duur._laad_regels_met_bon()
    return {r["id"]: r for r in rijen}, duren, deel


def _aankoop(n, naam, pid, gram=500, kcal=400, categorie="Droog", dagen=None, vast=0):
    return maak_regel(maak_bon(_d(n)), naam, gewicht_g=gram, kcal=kcal, categorie=categorie, product_id=pid,
                      dagen=dagen, dagen_vast=vast)


def test_versie_en_standaard():
    assert main.VERSIE == "0.5.44"
    assert duur.PARALLEL_VANAF_STANDAARD == "2026-12-14"


# 1. eigen duren: volledig parallel ------------------------------------------------------------------------------

def test_twee_potten_eiwitpoeder_met_eigen_duur_lopen_naast_elkaar():
    pid = maak_product("Eiwitpoeder vanille", "Eiwitpoeder", categorie="Droog")
    a = _aankoop(-20, "Eiwitpoeder vanille", pid, dagen=30, vast=1)
    b = _aankoop(-5, "Eiwitpoeder vanille", pid, dagen=30, vast=1)
    rijen, duren, _ = _laad()
    assert duren[a] == duren[b] == 30
    assert duur.plan_start(rijen[b]) == VANDAAG - timedelta(days=5)  # niet pas na de eerste pot
    # vóór parallel_vanaf: de oude wachtrij
    db.set_instelling("parallel_vanaf", _d(30))
    rijen, duren, _ = _laad()
    assert duur.plan_start(rijen[b]) == VANDAAG + timedelta(days=10)


def test_eigen_duur_duwt_geleerde_aankoop_niet_op():
    pid = maak_product("Muesli", "Muesli", categorie="Droog")
    _aankoop(-40, "Muesli", pid, dagen=60, vast=1)
    nieuw = _aankoop(-10, "Muesli", pid)
    rijen, duren, _ = _laad()
    assert duur.plan_start(rijen[nieuw]) == VANDAAG - timedelta(days=10)


def test_grens_parallel_vanaf():
    db.set_instelling("parallel_vanaf", _d(-30))
    pid = maak_product("Pindakaas", "Pindakaas", categorie="Beleg")
    _aankoop(-45, "Pindakaas", pid, dagen=30, vast=1)
    oud = _aankoop(-40, "Pindakaas", pid, dagen=30, vast=1)  # vóór de grens: wacht op de vorige
    nieuw = _aankoop(-5, "Pindakaas", pid, dagen=30, vast=1)  # na de grens: parallel
    rijen, _, _ = _laad()
    assert duur.plan_start(rijen[oud]) == VANDAAG - timedelta(days=15)
    assert duur.plan_start(rijen[nieuw]) == VANDAAG - timedelta(days=5)


# 2. geleerd: hybride (start op de bondatum, einde = wachtrij-einde) --------------------------------------------

def _hamster():
    pid = maak_product("Augurken", "Augurken", categorie="Droog")
    ids = [_aankoop(n, "Augurken", pid, gram=670, kcal=30) for n in (-60, -40, -20, -3, -2, -1)]
    return ids


def test_hamsteren_met_geleerde_duur_geeft_geen_piek():
    ids = _hamster()
    rijen, duren, deel = _laad()
    geleerd = duur.geleerde_duren(list(rijen.values()))
    eind_par = {i: duur._parse_datum(rijen[i]["datum"]) + timedelta(days=duren[i]) for i in ids}
    assert all(geleerd[i]["start"] is None for i in ids)  # telt meteen mee
    assert duren[ids[-1]] > duren[ids[-3]] - 3  # de laatste rekt uit tot het wachtrij-einde
    # zelfde einddatums als de oude wachtrij
    db.set_instelling("parallel_vanaf", _d(30))
    rijen_o, duren_o, _ = _laad()
    for i in ids:
        eind_oud = duur.plan_start(rijen_o[i]) + timedelta(days=duren_o[i])
        assert eind_oud == eind_par[i]
    # geen 3x-piek: na drie aankopen op drie dagen hooguit ongeveer 2x een gewone dag (volledig parallel: 3x)
    db.set_instelling("parallel_vanaf", _d(-60))
    rijen, duren, deel = duur._laad_regels_met_bon()
    normaal = duur._inname_voor_dag(VANDAAG - timedelta(days=60), rijen, duren, deel)["kcal"]  # één pot
    na = duur._inname_voor_dag(VANDAAG, rijen, duren, deel)["kcal"]
    assert normaal > 0 and na <= 2.2 * normaal


def test_geleerd_zonder_lopende_voorraad_niet_uitgerekt():
    pid = maak_product("Rijst", "Rijst", categorie="Droog")
    a = _aankoop(-90, "Rijst", pid, gram=1000)
    b = _aankoop(-30, "Rijst", pid, gram=1000)
    geleerd = duur.geleerde_duren(list(_laad()[0].values()))
    assert "loopt samen met de vorige" not in geleerd[b]["uitleg"]
    assert geleerd[a]["start"] is None and geleerd[b]["start"] is None


# 3. samenvoegen per product_id op één bondatum (eigen en standaard) --------------------------------------------

def test_2_plus_1_van_hetzelfde_product_geeft_geen_3x_piek():
    pid = maak_product("Pasta penne", "Pasta", categorie="Droog")
    bon = maak_bon(_d(-2))
    ids = [maak_regel(bon, "Pasta penne", gewicht_g=500, kcal=350, categorie="Droog", product_id=pid) for _ in range(3)]
    rijen, duren, deel = duur._laad_regels_met_bon()
    los = duur.standaardduur("Droog", 500)
    assert all(duren[i] == 3 * los for i in ids)
    kcal = duur._inname_voor_dag(VANDAAG, rijen, duren, deel)["kcal"]
    assert kcal == pytest.approx(350 * 5 * 0.5 / los, abs=0.2)  # gelijk aan één pak over zijn eigen duur
    uitleg = duur.dagen_uitleg(rijen)
    assert "samen met 2 andere regel(s)" in uitleg[ids[0]]["uitleg"]


def test_2_plus_1_met_eigen_duur_telt_de_duren_op():
    pid = maak_product("Augurken", "Zoetzuur", categorie="Droog")
    bon = maak_bon(_d(-2))
    a = maak_regel(bon, "Augurken", gewicht_g=670, product_id=pid, categorie="Droog", dagen=30, dagen_vast=1)
    b = maak_regel(bon, "Augurken", gewicht_g=670, product_id=pid, categorie="Droog", dagen=30, dagen_vast=1)
    _, duren, _ = _laad()
    assert duren[a] == duren[b] == 60


def test_verschillende_producten_uit_dezelfde_groep_niet_samenvoegen():
    aug = maak_product("Augurken", "Zoetzuur", categorie="Droog")
    ui = maak_product("Zilveruitjes", "Zoetzuur", categorie="Droog")
    bon = maak_bon(_d(-2))
    a = maak_regel(bon, "Augurken", gewicht_g=670, product_id=aug, categorie="Droog", dagen=30, dagen_vast=1)
    b = maak_regel(bon, "Zilveruitjes", gewicht_g=330, product_id=ui, categorie="Droog", dagen=30, dagen_vast=1)
    tom = maak_product("Tomaat", "Groente", categorie="Groente/fruit")
    kom = maak_product("Komkommer", "Groente", categorie="Groente/fruit")
    c = maak_regel(bon, "Tomaat", gewicht_g=500, product_id=tom, categorie="Groente/fruit")
    d = maak_regel(bon, "Komkommer", gewicht_g=350, product_id=kom, categorie="Groente/fruit")
    _, duren, _ = _laad()
    assert duren[a] == duren[b] == 30
    assert duren[c] == duren[d] == duur.VERSE_MAX["Groente/fruit"]


def test_samenvoegen_alleen_vanaf_parallel_vanaf():
    db.set_instelling("parallel_vanaf", _d(30))
    pid = maak_product("Pasta penne", "Pasta", categorie="Droog")
    bon = maak_bon(_d(-2))
    ids = [maak_regel(bon, "Pasta penne", gewicht_g=500, kcal=350, categorie="Droog", product_id=pid) for _ in range(2)]
    _, duren, _ = _laad()
    assert all(duren[i] == duur.standaardduur("Droog", 500) for i in ids)


# 4. bijna op per productgroep -----------------------------------------------------------------------------------

def test_oude_pot_niet_bijna_op_als_er_al_een_nieuwe_loopt():
    pid = maak_product("Pindakaas", "Pindakaas", categorie="Beleg")
    oud = _aankoop(-28, "Pindakaas oud", pid, gram=350, kcal=600, categorie="Beleg", dagen=30, vast=1)
    rijen, duren, deel = duur._laad_regels_met_bon()
    p = duur.voorraad(VANDAAG, rijen, duren, deel)["producten"][0]
    assert p["dagen_over"] == 1 and p["groep_dagen_over"] == 1
    assert "Bijna op" in dag_analyse.maak(VANDAAG)["samenvatting"]
    nieuw = _aankoop(-3, "Pindakaas nieuw", pid, gram=350, kcal=600, categorie="Beleg", dagen=30, vast=1)
    rijen, duren, deel = duur._laad_regels_met_bon()
    prod = {x["naam"]: x for x in duur.voorraad(VANDAAG, rijen, duren, deel)["producten"]}
    assert prod["Pindakaas oud"]["dagen_over"] == 1
    assert prod["Pindakaas oud"]["groep_dagen_over"] == prod["Pindakaas nieuw"]["groep_dagen_over"] == 26
    assert "Bijna op" not in dag_analyse.maak(VANDAAG)["samenvatting"]
    assert regel(oud)["dagen_vast"] == regel(nieuw)["dagen_vast"] == 1


def test_groep_dagen_over_kijkt_naar_de_verste_einddatum_ook_in_de_wachtrij():
    db.set_instelling("parallel_vanaf", _d(30))  # oude wachtrij: de nieuwe pot begint pas later
    pid = maak_product("Pindakaas", "Pindakaas", categorie="Beleg")
    _aankoop(-28, "Pindakaas oud", pid, gram=350, kcal=600, categorie="Beleg", dagen=30, vast=1)
    _aankoop(-3, "Pindakaas nieuw", pid, gram=350, kcal=600, categorie="Beleg", dagen=30, vast=1)
    rijen, duren, deel = duur._laad_regels_met_bon()
    prod = {x["naam"]: x for x in duur.voorraad(VANDAAG, rijen, duren, deel)["producten"]}
    assert prod["Pindakaas oud"]["groep_dagen_over"] == 31  # begint over 2 dagen en loopt 30 dagen


def test_ha_push_stuurt_groep_dagen_over_en_blijft_onder_16kb(monkeypatch):
    for i in range(40):
        pid = maak_product(f"Product met een behoorlijk lange naam {i}", f"Groep {i % 5}", categorie="Droog")
        _aankoop(-1 - (i % 3), f"Product met een behoorlijk lange naam {i}", pid, dagen=30, vast=1)
    verstuurd = {}
    monkeypatch.setattr(ha_push, "_get_supervisor_token", lambda: "x")
    monkeypatch.setattr(ha_push, "_post_state", lambda e, s, a, t: verstuurd.__setitem__(e, a))
    assert ha_push.push_naar_ha()
    attrs = verstuurd["sensor.voeding_voorraad_kcal"]
    assert all(isinstance(p["groep_dagen_over"], int) for p in attrs["producten"])
    assert len(json.dumps(attrs, ensure_ascii=False).encode()) < 16 * 1024


# 5. stapel-signaal in analyse.json ------------------------------------------------------------------------------

def test_stapel_hint_bij_3_aankoopdagen_tegelijk_open():
    pid = maak_product("Protein milkshake", "Eiwitshake", categorie="Drinken")
    for n in (-20, -10, -2):
        _aankoop(n, "Protein milkshake", pid, gram=1000, kcal=60, categorie="Drinken", dagen=45, vast=1)
    g = next(x for x in analyse.maak(VANDAAG)["productgroepen"] if x["productgroep"] == "Eiwitshake")
    assert g["actief_tegelijk"] == 3 and g["stapel_hint"] is True


def test_2_plus_1_op_een_bon_geeft_geen_stapel_hint():
    pid = maak_product("Pasta penne", "Pasta", categorie="Droog")
    bon = maak_bon(_d(-2))
    for _ in range(3):
        maak_regel(bon, "Pasta penne", gewicht_g=500, kcal=350, categorie="Droog", product_id=pid)
    a = analyse.maak(VANDAAG)
    g = next(x for x in a["productgroepen"] if x["productgroep"] == "Pasta")
    assert g["actief_tegelijk"] == 1 and g["stapel_hint"] is False
    assert a["meta"]["parallel_vanaf"] == _d(-60)


# 6. voorraadvragen en avondeten -----------------------------------------------------------------------------------

def test_op_antwoord_telt_vanaf_de_bondatum(client, kop):
    pid = maak_product("Eiwitpoeder vanille", "Eiwitpoeder", categorie="Droog")
    _aankoop(-20, "Eiwitpoeder vanille", pid, dagen=30, vast=1)
    b = _aankoop(-10, "Eiwitpoeder vanille", pid)
    res = client.post(f"/deel/antwoord?regel_id={b}&status=op", headers=kop)
    assert res.status_code == 200 and res.json()["dagen"] == 10
    assert regel(b)["dagen"] == 10 and regel(b)["dagen_vast"] == 1


def test_bevries_laat_parallelle_aankopen_staan():
    pid = maak_product("Kipfilet", "Kipfilet", categorie="Vlees")
    r = _aankoop(-10, "Kipfilet", pid, gram=500, kcal=110, categorie="Vlees")
    x = _aankoop(-8, "Kipfilet", pid, gram=500, kcal=110, categorie="Vlees")
    rijen, _, _ = duur._laad_regels_met_bon()
    avondeten._bevries(rijen, next(y for y in rijen if y["id"] == r), VANDAAG)
    assert not regel(x)["start_vast"]
    # vóór parallel_vanaf: de latere aankoop krijgt zijn huidige begin vast (gedrag van 0.5.36)
    db.set_instelling("parallel_vanaf", _d(30))
    rijen, _, _ = duur._laad_regels_met_bon()
    avondeten._bevries(rijen, next(y for y in rijen if y["id"] == r), VANDAAG)
    assert regel(x)["start_vast"]
