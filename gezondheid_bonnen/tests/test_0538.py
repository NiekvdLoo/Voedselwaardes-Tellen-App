"""0.5.38: analyse.json, het read-only overzicht van 8 weken voor de wekelijkse analyse door Antigravity."""
import json
import os
from datetime import date, timedelta

from app import analyse, brievenbus, db, duur, geheugen
from app.main import VERSIE

from conftest import maak_bon, maak_product, maak_regel

VANDAAG = date.today()


def _d(n: int) -> str:
    return (VANDAAG + timedelta(days=n)).isoformat()


def _zet(tabel: str, rid: int, **velden) -> None:
    with db.get_conn() as conn:
        conn.execute(f"UPDATE {tabel} SET {', '.join(f'{k} = ?' for k in velden)} WHERE id = ?", (*velden.values(), rid))


def _maaltijd(datum: str, status: str = "gok", kcal: float = 200, gram: float = 300, tekst: str = "pasta") -> int:
    with db.get_conn() as conn:
        bon = conn.execute(
            "INSERT INTO bonnen (winkel, datum, bron, soort, status, extra_json) VALUES ('Uit eten / snack', ?, 'zelf', "
            "'maaltijd', 'klaar', ?)", (datum, json.dumps({"tekst": tekst}))).lastrowid
        conn.execute(
            "INSERT INTO regels (bon_id, naam, gewicht_g, kcal, categorie, status, reden, hand_toegevoegd, dagen) "
            "VALUES (?, 'Pasta', ?, ?, 'Maaltijd', ?, ?, 1, 1)",
            (bon, gram, kcal, status, "maaltijd geschat" if status == "gok" else ""))
    return bon


def _dag(a: dict, datum: str) -> dict:
    return next(x for x in a["per_dag"] if x["datum"] == datum)


# opbouw en secties -----------------------------------------------------------------------------------------------

def test_secties_en_meta():
    a = analyse.maak(VANDAAG)
    assert set(a) == {"meta", "per_dag", "per_week", "productgroepen", "regels", "nog_te_plannen", "kwaliteit", "voorraad"}
    assert a["meta"]["versie"] == VERSIE
    assert a["meta"]["standaard_deel_pct"] == 50
    assert a["meta"]["leren_vanaf"] == "2000-01-01"
    assert len(a["per_week"]) == analyse.WEKEN
    assert a["per_dag"][-1]["datum"] == VANDAAG.isoformat()
    assert date.fromisoformat(a["per_dag"][0]["datum"]).weekday() == 0  # begint op een maandag
    assert json.dumps(a)  # alles is JSON


def test_per_dag_gelijk_aan_de_app_en_gok_maaltijd_bon_apart():
    bon = maak_bon(_d(-3))
    ok = maak_regel(bon, "Melk", gewicht_g=1000, kcal=50, dagen=7)
    gok = maak_regel(bon, "Kaas", gewicht_g=500, kcal=350, categorie="Beleg", dagen=10)
    _zet("regels", gok, status="gok", reden="prijs wijkt af (€4,00 i.p.v. €3,00), andere verpakking?")
    _maaltijd(_d(-1), status="ok", kcal=200, gram=300)
    a = analyse.maak(VANDAAG)
    rijen, duren, deel = duur._laad_regels_met_bon()
    for d in (_d(-3), _d(-1), _d(0)):
        app = duur._inname_voor_dag(date.fromisoformat(d), rijen, duren, deel)
        x = _dag(a, d)
        assert abs(x["kcal"] - app["kcal"]) < 0.11 and abs(x["eiwit"] - app["eiwit"]) < 0.11
    x = _dag(a, _d(-1))
    assert x["kcal_gok"] == round(350 * 5 * 0.5 / 10)  # alleen de oranje kaas
    assert x["kcal_maaltijd"] == 600  # maaltijd 100 %
    assert x["kcal_bon"] == round(50 * 10 * 0.5 / 7 + 350 * 5 * 0.5 / 10)
    assert a["kwaliteit"]["kcal_aandeel_per_status"]["gok"] > 0
    assert a["kwaliteit"]["twijfel_per_reden"] == {"prijs wijkt af": 1}


def test_per_week_categorie_productgroep_gram_en_bonnen():
    pid = maak_product("Halfvolle melk", "Halfvolle melk")
    bon = maak_bon(_d(0))
    maak_regel(bon, "Melk", gewicht_g=1000, kcal=50, dagen=1, product_id=pid)
    maak_regel(bon, "Brood", gewicht_g=800, kcal=250, categorie="Brood", dagen=1)
    w = analyse.maak(VANDAAG)["per_week"][-1]
    assert w["boodschappenbonnen"] == 1 and w["maaltijden"] == 0
    assert w["gekocht_g_per_categorie"] == {"Brood": 800, "Zuivel": 1000}
    assert w["per_categorie"]["Zuivel"]["kcal"] == 250 and w["per_categorie"]["Brood"]["kcal"] == 1000
    assert w["per_productgroep"]["Halfvolle melk"]["kcal"] == 250
    assert "(geen productgroep)" in w["per_productgroep"]
    assert analyse.maak(VANDAAG)["per_week"][0]["boodschappenbonnen"] == 0  # een lege week valt op


def test_productgroepen_met_geleerd_verbruik():
    pid = maak_product("Halfvolle melk", "Halfvolle melk")
    for n in (-20, -13, -6):
        maak_regel(maak_bon(_d(n)), "Melk", gewicht_g=1000, product_id=pid)
    g = next(x for x in analyse.maak(VANDAAG)["productgroepen"] if x["productgroep"] == "Halfvolle melk")
    assert g["aankopen"] == 3 and g["laatste_aankoop"] == _d(-6)
    assert g["metingen"] == 2 and g["verbruik_g_dag"] and g["verbruik_g_dag"] > 0
    assert g["duur_bron"] == "geleerd" and g["laatste_duur"] >= 1


# regels: top 50 per week -----------------------------------------------------------------------------------------

def test_regels_top_50_per_week_met_velden():
    bon = maak_bon(_d(0))
    for i in range(60):
        maak_regel(bon, f"Product {i}", gewicht_g=100, kcal=100 + i, dagen=1)
    a = analyse.maak(VANDAAG)
    deze_week = [r for r in a["regels"] if r["week"] == a["per_week"][-1]["week"]]
    assert len(deze_week) == analyse.TOP_REGELS
    assert deze_week[0]["naam"] == "Product 59" and deze_week[-1]["naam"] == "Product 10"
    assert {"regel_id", "bon_id", "datum", "winkel", "categorie", "productgroep", "dagen", "dagen_bron",
            "status", "deel", "kcal_week", "kcal_totaal_deel"} <= set(deze_week[0])
    assert "start_vast" not in deze_week[0] and "reden" not in deze_week[0]  # leeg = weggelaten


def test_regels_tonen_verplaatsing_en_twijfel():
    rid = maak_regel(maak_bon(_d(-1)), "Kipfilet", gewicht_g=500, kcal=110, categorie="Vlees", dagen=3)
    _zet("regels", rid, overslaan=_d(0), status="gok", reden="gewicht geschat")
    r = next(x for x in analyse.maak(VANDAAG)["regels"] if x["regel_id"] == rid)
    assert (r["overslaan"], r["status"], r["reden"]) == (_d(0), "gok", "gewicht geschat")


# nog te plannen --------------------------------------------------------------------------------------------------

def test_gepauzeerde_regel_staat_in_nog_te_plannen():
    rid = maak_regel(maak_bon(_d(-1)), "Kipfilet", gewicht_g=500, kcal=110, categorie="Vlees", dagen=3)
    _zet("regels", rid, pauze_op=_d(0))
    a = analyse.maak(VANDAAG)
    assert [x["regel_id"] for x in a["nog_te_plannen"]] == [rid]
    assert a["nog_te_plannen"][0]["dagen_over"] == 2
    assert _dag(a, _d(0))["kcal"] == 0  # telt tijdens de pauze nergens mee


# kwaliteit buiten de 21- en 14-dagengrens ------------------------------------------------------------------------

def test_oude_bon_met_verschil_en_zonder_foto_staat_erin():
    oud = maak_bon(_d(-30))
    _zet("bonnen", oud, extra_json=json.dumps({"verschil": 3.19, "som_regels": 40}))
    gecontroleerd = maak_bon(_d(-25))
    _zet("bonnen", gecontroleerd, extra_json=json.dumps({"verschil": 2.0, "antigravity_bon": {"datum": _d(-1)}}))
    k = analyse.maak(VANDAAG)["kwaliteit"]
    assert [b["bon_id"] for b in k["bonnen_open"]] == [oud]
    assert k["bonnen_open"][0] == {"bon_id": oud, "winkel": "AH", "datum": _d(-30), "verschil": 3.19,
                                   "foto_bewaard": False, "binnen_21_dagen": False}
    assert oud not in [b["bon_id"] for b in brievenbus.bonnen_controleren()]  # daar valt hij al buiten


def test_oranje_maaltijd_ouder_dan_14_dagen():
    oud = _maaltijd(_d(-20), status="gok")
    _maaltijd(_d(-3), status="gok")  # die staat nog gewoon in te_controleren.json
    _maaltijd(_d(-25), status="ok")
    k = analyse.maak(VANDAAG)["kwaliteit"]
    assert [m["bon_id"] for m in k["maaltijden_open_ouder_dan_14_dagen"]] == [oud]


def test_uitschieters():
    bon = maak_bon(_d(-2))
    groot = maak_regel(bon, "Olie 5 L", gewicht_g=5000, kcal=900, categorie="Suiker/meel/olie", dagen=120)
    raar = maak_regel(bon, "Chips", gewicht_g=200, kcal=530, categorie="Snack", dagen=3)
    _zet("regels", raar, status="gok", reden="kcal/gewicht ongewoon")
    maak_regel(bon, "Melk", gewicht_g=1000, kcal=50, dagen=7)
    k = analyse.maak(VANDAAG)["kwaliteit"]
    assert [u["regel_id"] for u in k["uitschieters"]] == [groot, raar]
    assert k["uitschieters"][0]["kcal_deel"] == 22500


def test_reden_soort_groepeert_bedragen_en_namen():
    assert analyse.reden_soort("prijs wijkt af (€2,19 i.p.v. €1,99), andere verpakking?") == "prijs wijkt af"
    assert analyse.reden_soort("lijkt op Jumbo Hummus (88%), klopt dat?") == "lijkt op"
    assert analyse.reden_soort("Open Food Facts: lijkt op Hummus (70%)") == "Open Food Facts: lijkt op"
    assert analyse.reden_soort("gelijkwaardig: productgroep Wortels") == "gelijkwaardig: productgroep"
    assert analyse.reden_soort("") == "(geen reden)"


# schrijven -------------------------------------------------------------------------------------------------------

def _map(tmp_path, monkeypatch):
    m = tmp_path / "controle"
    monkeypatch.setattr(brievenbus, "MAP", str(m))
    monkeypatch.setattr(analyse, "_GESCHREVEN_OP", None)
    geheugen.migreer_eigen_waarden()  # zoals bij het opstarten van de app
    return m


def test_ronde_schrijft_analyse_bij_opstarten_en_daarna_een_keer_per_dag(tmp_path, monkeypatch):
    m = _map(tmp_path, monkeypatch)
    brievenbus.ronde()  # eerste ronde na het opstarten
    pad = m / "analyse.json"
    assert json.loads(pad.read_text(encoding="utf-8"))["meta"]["versie"] == VERSIE
    t = os.path.getmtime(pad)
    os.utime(pad, (t - 100, t - 100))
    brievenbus.ronde()  # zelfde dag: niet opnieuw
    assert os.path.getmtime(pad) == t - 100
    monkeypatch.setattr(analyse, "_GESCHREVEN_OP", VANDAAG - timedelta(days=1))  # nieuwe dag
    brievenbus.ronde()
    assert os.path.getmtime(pad) > t - 100
    assert not list(m.glob("*.tmp"))


def test_antwoord_analyse_schrijft_meteen(tmp_path, monkeypatch):
    m = _map(tmp_path, monkeypatch)
    m.mkdir()
    (m / "antwoord_20261221120000_analyse.json").write_text('{"analyse": {}}', encoding="utf-8")
    brievenbus.ronde()
    assert (m / "analyse.json").is_file()
    res = json.loads((m / "verwerkt" / "antwoord_20261221120000_analyse.resultaat.json").read_text(encoding="utf-8"))
    assert res["analyse"] == {"geschreven": "analyse.json"}


def test_fout_in_analyse_legt_de_brievenbus_niet_stil(tmp_path, monkeypatch):
    m = _map(tmp_path, monkeypatch)
    monkeypatch.setattr(analyse, "maak", lambda vandaag=None: 1 / 0)
    brievenbus.ronde()
    assert (m / "te_controleren.json").is_file()
    assert not (m / "analyse.json").exists()


def test_omvang_bij_een_volle_maand_of_twee(tmp_path, monkeypatch):
    """Ongeveer zoals bij Niek: 2 boodschappenbonnen van 25 regels per week en 2 maaltijden per dag, 8 weken."""
    groepen = [f"Groep {i}" for i in range(60)]
    pids = [maak_product(f"Product {i}", groepen[i % 60], categorie=["Zuivel", "Brood", "Vlees", "Snack", "Droog"][i % 5])
            for i in range(120)]
    for w in range(8):
        for b in range(2):
            bon = maak_bon(_d(-7 * w - 3 * b))
            for i in range(25):
                maak_regel(bon, f"Product {i}", gewicht_g=500, kcal=150 + i, dagen=7, product_id=pids[(w * 7 + b * 25 + i) % 120])
    for n in range(56):
        _maaltijd(_d(-n), status="ok")
        _maaltijd(_d(-n), status="gok")
    m = _map(tmp_path, monkeypatch)
    brievenbus.ronde()
    kb = os.path.getsize(m / "analyse.json") / 1024
    print(f"analyse.json: {kb:.0f} KB")
    assert kb < 800
