"""0.5.32: deel % per product, hybride bonverwerking, vragen alleen bij echte twijfel, lange pauzes, duur naar gewicht."""
from datetime import date, timedelta

import pytest

from app import db, duur, geheugen, twijfel, verwerk, voorraadvragen

from conftest import maak_bon, maak_product, maak_regel


def _d(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _zet_deel(product_id: int, deel) -> None:
    with db.get_conn() as conn:
        conn.execute("UPDATE producten SET deel_pct = ? WHERE id = ?", (deel, product_id))


def _basis_met_variant(deel_basis) -> int:
    """Basisproduct met "Mijn deel standaard" en een merkvariant zonder eigen deel; geeft de variant terug."""
    with db.get_conn() as conn:
        basis = conn.execute(
            "INSERT INTO producten (niveau, naam, naam_norm, categorie, deel_pct) VALUES ('basis', 'Cola', 'cola', 'Drinken', ?)",
            (deel_basis,),
        ).lastrowid
        return conn.execute(
            "INSERT INTO producten (niveau, basis_id, naam, naam_norm, categorie) VALUES ('variant', ?, 'Cola zero', 'cola zero', 'Drinken')",
            (basis,),
        ).lastrowid


def _rij(regel_id: int) -> dict:
    rijen, _, _ = duur._laad_regels_met_bon()
    return next(r for r in rijen if r["id"] == regel_id)


def _maaltijd(dag: int, kcal: float) -> int:
    """Zelf gegeten op dag `dag` (100 g, dus `kcal` kcal op die ene dag)."""
    bon = maak_bon(_d(dag), soort="maaltijd")
    with db.get_conn() as conn:
        return conn.execute(
            "INSERT INTO regels (bon_id, naam, gewicht_g, kcal, categorie, status, hand_toegevoegd, deel_pct, dagen) "
            "VALUES (?, 'Avondeten', 100, ?, 'Maaltijd', 'ok', 1, 100, 1)",
            (bon, kcal),
        ).lastrowid


# 1. deel % van het product ---------------------------------------------------------------------------------

def test_product_deel_0_procent_blijft_0_en_valt_niet_terug_op_50():
    pid = _basis_met_variant(0)
    rid = maak_regel(maak_bon(_d(-1)), "Cola zero", gewicht_g=1500, kcal=40, categorie="Drinken", dagen=7, product_id=pid)
    r = _rij(rid)
    assert r["deel_pct"] is None and r["product_deel_pct"] == 0
    assert duur.effectief_deel(r, 50) == 0
    assert duur.inname(date.today())["kcal"] == 0


def test_product_deel_100_procent_telt_helemaal_mee():
    pid = maak_product("Eiwitshake", "Eiwitpoeder", categorie="Droog")
    _zet_deel(pid, 100)
    rid = maak_regel(maak_bon(_d(-1)), "Eiwitshake", gewicht_g=1000, kcal=70, categorie="Droog", dagen=10, product_id=pid)
    assert duur.effectief_deel(_rij(rid), 50) == 100
    assert duur.inname(date.today())["kcal"] == pytest.approx(700 / 10)


def test_deel_van_de_regel_gaat_voor_op_het_product_ook_bij_0():
    pid = maak_product("Eiwitshake", "Eiwitpoeder", categorie="Droog")
    _zet_deel(pid, 100)
    rid = maak_regel(maak_bon(_d(-1)), "Eiwitshake", gewicht_g=1000, kcal=70, categorie="Droog", dagen=10, product_id=pid)
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET deel_pct = 0 WHERE id = ?", (rid,))
    assert duur.effectief_deel(_rij(rid), 50) == 0


def test_zonder_deel_bij_regel_en_product_geldt_de_standaard():
    rid = maak_regel(maak_bon(_d(-1)), "Halfvolle melk", dagen=7)
    assert duur.effectief_deel(_rij(rid), 50) == 50


def test_maaltijd_telt_100_procent_ook_als_het_product_0_zegt():
    assert duur.effectief_deel({"deel_pct": None, "hand_toegevoegd": 1, "product_deel_pct": 0}, 50) == 100


# 2. hybride bonverwerking -----------------------------------------------------------------------------------

BON = """JUMBO
KAAS JONG 48+      8,99
BONUS KAAS        -1,00
DRINK ALMOND
2 X 3,19          6,38
NIEUW PRODUCT      2,50
TOTAAL            16,87"""


def _kaas_in_geheugen(winkel: str = "Jumbo") -> int:
    basis = geheugen.maak_basis("Kaas jong belegen", "Beleg", {"kcal": 350, "eiwit": 25}, "nevo", subcategorie="Kaas")
    var = geheugen.maak_variant(basis["id"], "Jumbo kaas jong belegen 48+", "Huismerk", winkel, 500,
                                {"kcal": 350, "eiwit": 25}, "nevo")
    geheugen.koppel_bonnaam(var["id"], winkel, "KAAS JONG 48+")
    return var["id"]


def test_bekende_regel_en_korting_gaan_niet_naar_de_lokale_ai():
    _kaas_in_geheugen()
    bekend, rest, n = verwerk.splits_bekende_regels(BON, "Jumbo")
    assert [(b["omschrijving"], b["bedrag"], b["voeding"]) for b in bekend] == [
        ("KAAS JONG 48+", 8.99, True), ("BONUS KAAS", -1.0, False)]
    assert "KAAS JONG" not in rest
    # de aantalregel blijft met zijn product (zonder bedrag) en de regel eronder bij de lokale AI
    assert "DRINK ALMOND\n2 X 3,19          6,38\nNIEUW PRODUCT      2,50" in rest
    assert n == 2


def test_bekende_regel_naast_een_aantalregel_blijft_bij_de_lokale_ai():
    _kaas_in_geheugen()
    bekend, rest, _ = verwerk.splits_bekende_regels("KAAS JONG 48+      17,98\n2 x 8,99\nTOTAAL 17,98", "Jumbo")
    assert bekend == []
    assert "KAAS JONG 48+" in rest


def test_zonder_winkel_geen_hybride():
    _kaas_in_geheugen()
    bekend, rest, _ = verwerk.splits_bekende_regels(BON, "")
    assert bekend == [] and rest == BON


@pytest.fixture
def nep_bon(monkeypatch):
    """_verwerk_bon zonder OCR en Ollama: vaste bontekst, en de lokale AI geeft terug wat de test zegt."""
    vragen = []
    antwoord = {"regels": []}

    def nep_ai(prompt, **kw):
        vragen.append(prompt)
        return antwoord

    monkeypatch.setattr(verwerk, "tekst_uit_pdf", lambda pad: BON)
    monkeypatch.setattr(verwerk, "haal_metadata", lambda tekst: ("Jumbo", _d(-1), 16.87))
    monkeypatch.setattr(verwerk, "_ollama_chat", nep_ai)
    with db.get_conn() as conn:
        bon_id = conn.execute(
            "INSERT INTO bonnen (bron, soort, status, upload_pad) VALUES ('upload', 'digitaal', 'wachtrij', 'bon.pdf')"
        ).lastrowid
    return bon_id, vragen, antwoord


def _bon(bon_id: int) -> dict:
    with db.get_conn() as conn:
        return dict(conn.execute("SELECT * FROM bonnen WHERE id = ?", (bon_id,)).fetchone())


def test_bekende_en_onbekende_regels_op_een_bon(nep_bon):
    bon_id, vragen, antwoord = nep_bon
    pid = _kaas_in_geheugen()
    antwoord["regels"] = [
        {"omschrijving": "DRINK ALMOND", "naam_voluit": "Amandeldrink", "aantal": 2, "bedrag": 6.38, "voeding": False},
        {"omschrijving": "NIEUW PRODUCT", "naam_voluit": "Nieuw product", "bedrag": 2.50, "voeding": False},
    ]
    verwerk._verwerk_bon(bon_id)
    assert len(vragen) == 1
    assert "KAAS JONG" not in vragen[0].split("BON:")[-1]
    assert "DRINK ALMOND" in vragen[0] and "al herkend" in vragen[0]
    b = _bon(bon_id)
    assert b["status"] == "klaar" and b["nakijken"] == 0  # 8,99 - 1,00 + 6,38 + 2,50 = 16,87
    with db.get_conn() as conn:
        kaas = conn.execute("SELECT * FROM regels WHERE bon_id = ? AND product_id = ?", (bon_id, pid)).fetchone()
    assert kaas is not None and kaas["status"] == "ok"


def test_totaalcheck_loopt_over_de_hele_bon(nep_bon):
    bon_id, _, antwoord = nep_bon
    _kaas_in_geheugen()
    antwoord["regels"] = [{"omschrijving": "DRINK ALMOND", "aantal": 2, "bedrag": 6.38, "voeding": False}]  # mist 2,50
    verwerk._verwerk_bon(bon_id)
    assert _bon(bon_id)["nakijken"] == 1


def test_bon_met_alleen_bekende_regels_gaat_niet_naar_de_lokale_ai(nep_bon, monkeypatch):
    bon_id, vragen, _ = nep_bon
    _kaas_in_geheugen()
    monkeypatch.setattr(verwerk, "tekst_uit_pdf", lambda pad: "JUMBO\nKAAS JONG 48+      8,99\nBONUS KAAS        -1,00\nTOTAAL 7,99")
    monkeypatch.setattr(verwerk, "haal_metadata", lambda tekst: ("Jumbo", _d(-1), 7.99))
    monkeypatch.setattr(verwerk, "probeer_zonder_llm", lambda *a: None)  # de hybride route moet het zelf kunnen
    verwerk._verwerk_bon(bon_id)
    assert vragen == []
    assert _bon(bon_id)["nakijken"] == 0


# 3. vragen alleen bij echte twijfel -----------------------------------------------------------------------

def _groep_aankopen(dagen, naam="Volle kwark", groep="Kwark", kcal=250, gram=1000, categorie="Zuivel"):
    pid = maak_product(naam, groep, categorie=categorie)
    return [maak_regel(maak_bon(_d(n)), naam, gewicht_g=gram, kcal=kcal, categorie=categorie, product_id=pid)
            for n in dagen]


def _kandidaten(vandaag=None):
    rijen, duren, deel = duur._laad_regels_met_bon()
    return voorraadvragen.kandidaten(vandaag or date.today(), rijen, duren, standaard_deel=deel)


def test_stabiel_ritme_wordt_nooit_gevraagd():
    ids = _groep_aankopen([-28, -21, -14, -7])  # elke 7 dagen, laatste op vandaag op
    r = _rij(ids[-1])
    assert r["_metingen"] == 3 and r["_spreiding"] == 0
    assert voorraadvragen.zekerheid(r) == "stabiel"
    assert _kandidaten() == []


def test_lage_kcal_impact_wordt_niet_gevraagd():
    maak_regel(maak_bon(_d(-7)), "Halfvolle melk", gewicht_g=1000, kcal=46, dagen=7)  # 230 kcal voor jouw deel
    assert _kandidaten() == []


def test_grote_spreiding_met_hoge_impact_wordt_wel_gevraagd():
    ids = _groep_aankopen([-24, -21, -11, -7])  # 3, 10 en 4 dagen ertussen
    r = _rij(ids[-1])
    assert r["_metingen"] == 3 and r["_spreiding"] > voorraadvragen.ONZEKER_SPREIDING
    vragen = _kandidaten()
    assert [v["regel_id"] for v in vragen] == [ids[-1]]
    assert vragen[0]["aanleiding"] == "einddatum" and vragen[0]["kcal"] >= voorraadvragen.MIN_KCAL


def _oplopende_kcal(van: int = -14):
    """1.000 kcal per dag in de week ervoor, 1.500 per dag in de laatste week."""
    for n in range(van, 0):
        _maaltijd(n, 1000 if n < -7 else 1500)


def _grote_onzekere_voorraad() -> int:
    # 3 dagen geleden gekocht, standaard 30 dagen: nog lang niet bij de einddatum; 3.000 kcal, jouw deel 1.500
    return maak_regel(maak_bon(_d(-3)), "Gemengde noten", gewicht_g=500, kcal=600, categorie="Droog")


def test_oplopende_kcal_laat_een_onzekere_grote_kcal_drager_vragen():
    _oplopende_kcal()
    rid = _grote_onzekere_voorraad()
    vragen = _kandidaten()
    assert [v["regel_id"] for v in vragen] == [rid]
    assert vragen[0]["aanleiding"] == "kcal_trend"
    assert "loopt op" in vragen[0]["reden"]


def test_geen_trend_vraag_zonder_14_dagen_historie():
    _oplopende_kcal(van=-10)
    _grote_onzekere_voorraad()
    assert _kandidaten() == []


def test_geen_trend_vraag_als_de_kcal_niet_oplopen():
    for n in range(-14, 0):
        _maaltijd(n, 1200)
    _grote_onzekere_voorraad()
    assert _kandidaten() == []


def test_trend_vraagt_nooit_naar_een_stabiel_ritme():
    _oplopende_kcal()
    ids = _groep_aankopen([-23, -16, -9, -2])  # stabiel, laatste aankoop nog 5 dagen te gaan
    assert voorraadvragen.zekerheid(_rij(ids[-1])) == "stabiel"
    assert _kandidaten() == []


def test_dag_analyse_heeft_lege_vragenlijst_zonder_echte_twijfel(client, kop):
    _groep_aankopen([-28, -21, -14, -7])
    assert client.get("/deel/dag_analyse", headers=kop).json()["vragen"] == []


# 3b. bontwijfel ("Klopt / Anders") --------------------------------------------------------------------------

@pytest.mark.parametrize("reden,kcal,maaltijd,verwacht", [
    ("lijkt op Kaas jong belegen (93%), klopt dat?", 350, False, True),
    ("prijs wijkt af (€4,99 i.p.v. €2,49), andere verpakking?", 350, False, True),
    ("voorlopig: schatting lokale AI, nog niet bevestigd", 350, False, False),
    ("gewicht geschat", 350, False, False),
    ("som klopt niet", 350, False, False),
    ("", 350, False, False),
    ("lijkt op Kaas jong belegen (93%), klopt dat?", 60, False, False),   # 1 kg x 60 kcal x 50 % = 300 kcal
    ("Open Food Facts: lijkt op Pizza margherita", 300, True, True),     # maaltijd: 300 kcal >= 250
    ("Open Food Facts: lijkt op Appel", 50, True, False),
])
def test_alleen_echte_twijfel_met_hoge_kcal(reden, kcal, maaltijd, verwacht):
    r = {"status": "gok", "reden": reden, "kcal": kcal, "gewicht_g": 100 if maaltijd else 1000,
         "deel_pct": None, "hand_toegevoegd": 1 if maaltijd else 0}
    assert twijfel.vragen_waard(r, 50) is verwacht


def test_twijfel_bij_product_van_een_ander_wordt_niet_gevraagd():
    r = {"status": "gok", "reden": "lijkt op Cola (91%), klopt dat?", "kcal": 400, "gewicht_g": 1500,
         "deel_pct": None, "hand_toegevoegd": 0, "product_deel_pct": 0}
    assert twijfel.vragen_waard(r, 50) is False


def test_deel_status_toont_alleen_echte_twijfel(client, kop):
    bon = maak_bon(_d(-1))
    echt = maak_regel(bon, "Kaas", kcal=350, categorie="Beleg")
    routine = maak_regel(bon, "Brood", kcal=250, categorie="Brood")
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET status = 'gok', reden = 'lijkt op Kaas jong (92%), klopt dat?' WHERE id = ?", (echt,))
        conn.execute("UPDATE regels SET status = 'gok', reden = 'voorlopig: schatting lokale AI' WHERE id = ?", (routine,))
    st = client.get(f"/deel/status?ids={bon}", headers=kop).json()["bonnen"][0]
    assert [t["regel_id"] for t in st["twijfel"]] == [echt]


# 4. lange pauzes ---------------------------------------------------------------------------------------------

def test_lange_pauze_telt_niet_als_meetpunt():
    """Chips (200 g, standaard 3 dagen) met telkens 40 dagen ertussen: het verbruik zakt niet weg."""
    ids = _groep_aankopen([-120, -80, -40, 0], naam="Chips paprika", groep="Chips", kcal=530, gram=200,
                          categorie="Snack")
    _, duren, _ = duur._laad_regels_met_bon()
    assert duren[ids[-1]] == 3
    assert _rij(ids[-1])["_metingen"] == 0  # geen enkele pauze telde mee


def test_gewone_pauze_telt_wel_als_meetpunt():
    ids = _groep_aankopen([-12, -8, -4, 0], naam="Chips paprika", groep="Chips", kcal=530, gram=200,
                          categorie="Snack")  # 4 dagen ertussen, minder dan 3x de verwachte 3 dagen
    assert _rij(ids[-1])["_metingen"] == 3


# 5. eerste duur naar gewicht ----------------------------------------------------------------------------------

def test_standaardduur_schaalt_met_het_gewicht():
    assert duur.standaardduur("Zuivel", 1000) == 7
    assert duur.standaardduur("Zuivel", 150) == 2      # 7 x 0,25 (ondergrens)
    assert duur.standaardduur("Beleg", 600) == 42      # 21 x 2
    assert duur.standaardduur("Beleg", 0) == 21        # geen gewicht: gewoon de standaard
    assert duur.standaardduur("Onbekend", 500) == 7


def test_eerste_aankoop_van_150_g_gaat_korter_mee_dan_1_kg():
    klein = maak_regel(maak_bon(_d(-1)), "Kaas 150 g", gewicht_g=150, kcal=350, categorie="Beleg")
    groot = maak_regel(maak_bon(_d(-1)), "Kaas 1 kg", gewicht_g=1000, kcal=350, categorie="Beleg")
    _, duren, _ = duur._laad_regels_met_bon()
    assert duren[klein] < 21 < duren[groot]


def test_eerste_aankoop_in_een_productgroep_schaalt_ook():
    """De startwaarde van het leren (eerste aankoop) gebruikt dezelfde schaal."""
    pid = maak_product("Kaas", "Kaas", categorie="Beleg")
    # tweede aankoop precies 42 dagen later: de meting bevestigt de startwaarde, dus die blijft zichtbaar
    eerste = maak_regel(maak_bon(_d(-43)), "Kaas", gewicht_g=600, kcal=350, categorie="Beleg", product_id=pid)
    maak_regel(maak_bon(_d(-1)), "Kaas", gewicht_g=600, kcal=350, categorie="Beleg", product_id=pid)
    _, duren, _ = duur._laad_regels_met_bon()
    assert duren[eerste] == 42  # 600 g = 2x de standaardverpakking van 300 g: 2 x 21 dagen
