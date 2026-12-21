"""0.5.40: analyse_vragen. Gerichte vragen van de wekelijkse analyse via de brievenbus, tonen in /deel/dag_analyse,
beantwoorden met POST /deel/analyse_antwoord en terugkoppelen in te_controleren.json."""
from datetime import date, datetime, timedelta

from app import analyse_vragen, brievenbus, db

VANDAAG = date.today()


def _d(n: int) -> str:
    return (VANDAAG + timedelta(days=n)).isoformat()


def _vraag(vid: str = "2026-W52-snack", **extra) -> dict:
    return {"id": vid, "vraag": "Je at deze week ~350 kcal/dag meer snacks dan vorige week. Klopt dat?",
            "reden": "Snack 1.900 -> 4.350 kcal/week", "onderwerp": {"soort": "productgroep", "waarde": "Chips"},
            "opties": [{"waarde": "klopt", "label": "Klopt"}, {"waarde": "cadeau", "label": "Was cadeau/feest"},
                       {"waarde": "fout", "label": "Klopt niet"}],
            "geldig_tot": _d(7), **extra}


def _stel(*vragen) -> dict:
    return brievenbus._verwerk_antwoord({"analyse_vragen": list(vragen)})["analyse_vragen"]


def _rij(vid: str) -> dict:
    with db.get_conn() as conn:
        return dict(conn.execute("SELECT * FROM analyse_vragen WHERE id = ?", (vid,)).fetchone())


def _zet(vid: str, **velden) -> None:
    with db.get_conn() as conn:
        conn.execute(f"UPDATE analyse_vragen SET {', '.join(f'{k} = ?' for k in velden)} WHERE id = ?", (*velden.values(), vid))


# 1. schema en migratie -------------------------------------------------------------------------------------------

def test_tabel_bestaat_met_de_afgesproken_kolommen():
    with db.get_conn() as conn:
        kol = [r["name"] for r in conn.execute("PRAGMA table_info(analyse_vragen)")]
    assert kol[:10] == ["id", "vraag", "reden", "onderwerp_json", "opties_json", "gesteld", "geldig_tot", "antwoord",
                        "antwoord_op", "bron"]
    assert "verwerkt_op" in kol


def test_migratie_op_een_bestaande_database_is_veilig_en_idempotent():
    _stel(_vraag())
    with db.get_conn() as conn:
        conn.execute("DROP TABLE analyse_vragen")
        conn.execute("INSERT INTO instellingen (sleutel, waarde) VALUES ('blijft', 'staan')")
    db.init_db()  # bestaande database zonder de tabel (zoals 0.5.39)
    db.init_db()  # nog een keer: verandert niets
    assert db.get_instelling("blijft", "") == "staan"
    assert _stel(_vraag())["gesteld"] == ["2026-W52-snack"]
    db.init_db()
    assert _rij("2026-W52-snack")["vraag"].startswith("Je at")


# 2. brievenbus: analyse_vragen ------------------------------------------------------------------------------------

def test_vraag_stellen_bewaart_alles():
    uit = _stel(_vraag())
    assert uit == {"gesteld": ["2026-W52-snack"]}
    r = _rij("2026-W52-snack")
    assert r["gesteld"] == VANDAAG.isoformat() and r["geldig_tot"] == _d(7) and r["bron"] == "antigravity"
    assert r["antwoord"] == "" and r["antwoord_op"] == "" and r["verwerkt_op"] == ""
    assert '"Chips"' in r["onderwerp_json"] and '"cadeau"' in r["opties_json"]


def test_bestaand_id_wordt_niet_opnieuw_gesteld_of_overschreven():
    _stel(_vraag())
    analyse_vragen.beantwoord("2026-W52-snack", "klopt")
    uit = _stel(_vraag(vraag="Andere tekst"), _vraag("tweede"))
    assert uit["gesteld"] == ["tweede"]
    assert uit["genegeerd"] == [{"id": "2026-W52-snack", "reden": "id bestaat al; niet opnieuw gesteld"}]
    r = _rij("2026-W52-snack")
    assert r["vraag"].startswith("Je at") and r["antwoord"] == "klopt"
    # ook binnen één bestand: de tweede keer hetzelfde id telt niet
    uit = _stel(_vraag("derde"), _vraag("derde"))
    assert uit["gesteld"] == ["derde"] and len(uit["genegeerd"]) == 1


def test_ongeldige_vragen_worden_genegeerd_en_de_rest_gaat_door():
    fout = [
        _vraag("een-optie", opties=[{"waarde": "klopt", "label": "Klopt"}]),
        _vraag("dubbel", opties=[{"waarde": "ja", "label": "Ja"}, {"waarde": "ja", "label": "Ook ja"}]),
        _vraag("geen-lijst", opties="ja,nee"),
        _vraag("rare-waarde", opties=[{"waarde": "ja|nee", "label": "x"}, {"waarde": "nee", "label": "Nee"}]),
        _vraag("vijf", opties=[{"waarde": str(i), "label": str(i)} for i in range(5)]),
        _vraag("verlopen", geldig_tot=_d(-1)),
        _vraag("te-ver", geldig_tot=_d(61)),
        _vraag("geen-datum", geldig_tot="volgende week"),
        _vraag("geen-vraag", vraag=" "),
        _vraag("onderwerp", onderwerp="Chips"),
        _vraag("met|streep"),
        "geen object",
    ]
    uit = _stel(*fout, _vraag("goed"))
    assert uit["gesteld"] == ["goed"]
    assert len(uit["genegeerd"]) == len(fout)
    assert all(g["reden"] for g in uit["genegeerd"])
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM analyse_vragen").fetchone()["n"] == 1


def test_label_mag_ontbreken_en_onderwerp_is_optioneel():
    v = _vraag("kort", opties=[{"waarde": "ja"}, {"waarde": "nee"}])
    v.pop("onderwerp")
    assert _stel(v)["gesteld"] == ["kort"]
    open_ = analyse_vragen.open_vragen()
    assert open_[0]["opties"] == [{"waarde": "ja", "label": "ja"}, {"waarde": "nee", "label": "nee"}]
    assert open_[0]["onderwerp"] == {}


def test_hoogstens_4_open_vragen():
    uit = _stel(*[_vraag(f"v{i}") for i in range(6)])
    assert uit["gesteld"] == ["v0", "v1", "v2", "v3"]
    assert [g["id"] for g in uit["genegeerd"]] == ["v4", "v5"]
    assert "4 open vragen" in uit["genegeerd"][0]["reden"]
    # beantwoorde en verlopen vragen tellen niet mee
    analyse_vragen.beantwoord("v0", "klopt")
    _zet("v1", geldig_tot=_d(-1))
    assert _stel(_vraag("v4"), _vraag("v5"), _vraag("v6"))["gesteld"] == ["v4", "v5"]


def test_brievenbus_geeft_een_fout_bij_een_object_in_plaats_van_een_lijst():
    uit = _stel()
    assert uit == {"gesteld": []}
    uit = brievenbus._verwerk_antwoord({"analyse_vragen": {"id": "x"}})["analyse_vragen"]
    assert uit["gesteld"] == [] and uit["genegeerd"][0]["reden"] == "analyse_vragen moet een lijst zijn"


# 3. GET /deel/dag_analyse --------------------------------------------------------------------------------------

def test_dag_analyse_toont_alleen_open_en_niet_verlopen_vragen(client, kop):
    _stel(_vraag("open"), _vraag("vandaag-laatste", geldig_tot=_d(0)), _vraag("verlopen"), _vraag("beantwoord"))
    _zet("verlopen", geldig_tot=_d(-1))
    analyse_vragen.beantwoord("beantwoord", "fout")
    a = client.get("/deel/dag_analyse", headers=kop).json()
    assert [v["id"] for v in a["analyse_vragen"]] == ["open", "vandaag-laatste"]
    v = a["analyse_vragen"][0]
    assert set(v) == {"id", "vraag", "reden", "onderwerp", "opties", "gesteld", "geldig_tot"}
    assert v["onderwerp"] == {"soort": "productgroep", "waarde": "Chips"}
    assert v["opties"][1] == {"waarde": "cadeau", "label": "Was cadeau/feest"}
    assert "vragen" in a and "samenvatting" in a  # de rest blijft zoals het was


def test_dag_analyse_is_actueel_ook_als_de_dag_analyse_al_bewaard_is(client, kop):
    assert client.get("/deel/dag_analyse", headers=kop).json()["analyse_vragen"] == []
    _stel(_vraag())
    assert [v["id"] for v in client.get("/deel/dag_analyse", headers=kop).json()["analyse_vragen"]] == ["2026-W52-snack"]
    client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "klopt"}, headers=kop)
    assert client.get("/deel/dag_analyse", headers=kop).json()["analyse_vragen"] == []


# 4. POST /deel/analyse_antwoord ---------------------------------------------------------------------------------

def test_antwoord_geldig(client, kop):
    _stel(_vraag())
    r = client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "cadeau"}, headers=kop)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "id": "2026-W52-snack", "antwoord": "cadeau", "al_beantwoord": False}
    rij = _rij("2026-W52-snack")
    assert rij["antwoord"] == "cadeau" and rij["antwoord_op"][:10] == VANDAAG.isoformat()


def test_tweede_antwoord_overschrijft_niets(client, kop):
    _stel(_vraag())
    client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "klopt"}, headers=kop)
    r = client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "fout"}, headers=kop)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "id": "2026-W52-snack", "antwoord": "klopt", "al_beantwoord": True}
    assert _rij("2026-W52-snack")["antwoord"] == "klopt"


def test_zelfde_verzoek_id_geeft_hetzelfde_antwoord(client, kop):
    _stel(_vraag())
    k = {**kop, "X-Verzoek-Id": "abc-123"}
    eerste = client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "klopt"}, headers=k)
    tweede = client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "klopt"}, headers=k)
    assert eerste.status_code == tweede.status_code == 200
    assert eerste.json() == tweede.json() == {"ok": True, "id": "2026-W52-snack", "antwoord": "klopt", "al_beantwoord": False}


def test_ongeldige_waarde_onbekend_id_verlopen_en_ontbrekend(client, kop):
    _stel(_vraag(), _vraag("oud"))
    _zet("oud", geldig_tot=_d(-1))
    r = client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "misschien"}, headers=kop)
    assert r.status_code == 400 and r.json()["opties"] == ["klopt", "cadeau", "fout"]
    assert _rij("2026-W52-snack")["antwoord"] == ""
    r = client.post("/deel/analyse_antwoord", params={"id": "bestaat-niet", "waarde": "klopt"}, headers=kop)
    assert r.status_code == 404 and r.json()["fout"] == "onbekende vraag"
    r = client.post("/deel/analyse_antwoord", params={"id": "oud", "waarde": "klopt"}, headers=kop)
    assert r.status_code == 410 and _rij("oud")["antwoord"] == ""
    assert client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack"}, headers=kop).status_code == 400
    # een fout antwoord wordt niet onthouden bij het verzoek-id: daarna kan het goede antwoord nog
    k = {**kop, "X-Verzoek-Id": "fout-eerst"}
    assert client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "x"}, headers=k).status_code == 400
    assert client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "fout"}, headers=k).status_code == 200


def test_zonder_of_met_verkeerde_deel_sleutel(client, kop):
    _stel(_vraag())
    assert client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "klopt"}).status_code == 401
    r = client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "klopt"},
                    headers={"X-Deel-Sleutel": "fout"})
    assert r.status_code == 401
    assert _rij("2026-W52-snack")["antwoord"] == ""
    # sleutel als query-parameter werkt, net als bij /deel/antwoord
    r = client.post("/deel/analyse_antwoord", params={"id": "2026-W52-snack", "waarde": "klopt", "sleutel": kop["X-Deel-Sleutel"]})
    assert r.status_code == 200


# 5. terugkoppeling in te_controleren.json ----------------------------------------------------------------------

def test_te_controleren_toont_open_vragen_en_antwoorden():
    _stel(_vraag("open"), _vraag("beantwoord"))
    analyse_vragen.beantwoord("beantwoord", "cadeau")
    lijst = brievenbus.maak_lijst()
    assert [v["id"] for v in lijst["analyse_vragen_open"]] == ["open"]
    a = lijst["analyse_antwoorden"]
    assert [x["id"] for x in a] == ["beantwoord"]
    assert a[0]["antwoord"] == "cadeau" and a[0]["antwoord_label"] == "Was cadeau/feest"
    assert a[0]["onderwerp"] == {"soort": "productgroep", "waarde": "Chips"} and a[0]["bron"] == "antigravity"
    assert a[0]["antwoord_op"][:10] == VANDAAG.isoformat()
    assert "analyse_antwoorden_verwerkt" in lijst["uitleg"]


def test_antwoord_blijft_staan_tot_verwerkt_en_hoogstens_28_dagen():
    _stel(_vraag("a"), _vraag("b"), _vraag("c"))
    for vid in ("a", "b", "c"):
        analyse_vragen.beantwoord(vid, "klopt")
    oud = (datetime.now() - timedelta(days=29)).isoformat(timespec="seconds")
    bijna = (datetime.now() - timedelta(days=27)).isoformat(timespec="seconds")
    _zet("b", antwoord_op=oud)
    _zet("c", antwoord_op=bijna)
    # meerdere rondes zonder verwerkt-melding: het antwoord blijft staan
    assert [x["id"] for x in brievenbus.maak_lijst()["analyse_antwoorden"]] == ["c", "a"]
    assert [x["id"] for x in brievenbus.maak_lijst()["analyse_antwoorden"]] == ["c", "a"]
    uit = brievenbus._verwerk_antwoord({"analyse_antwoorden_verwerkt": {"ids": ["a", "bestaat-niet"]}})
    assert uit["analyse_antwoorden_verwerkt"]["verwerkt"] == ["a"]
    assert uit["analyse_antwoorden_verwerkt"]["genegeerd"] == [{"id": "bestaat-niet", "reden": "onbekende vraag"}]
    assert [x["id"] for x in brievenbus.maak_lijst()["analyse_antwoorden"]] == ["c"]
    assert _rij("a")["verwerkt_op"] == VANDAAG.isoformat()


def test_verwerkt_markeren_kan_alleen_voor_beantwoorde_vragen():
    _stel(_vraag("open"))
    uit = analyse_vragen.markeer_verwerkt({"ids": ["open"]})
    assert uit == {"verwerkt": [], "genegeerd": [{"id": "open", "reden": "nog niet beantwoord"}]}
    assert analyse_vragen.markeer_verwerkt({"ids": "open"})["genegeerd"][0]["reden"] == "ids moet een lijst zijn"
    assert _rij("open")["verwerkt_op"] == ""
