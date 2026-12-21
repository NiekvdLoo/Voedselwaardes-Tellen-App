"""0.5.36: tik-keuze voor avondeten en het lijstje "nog te plannen" in een echte browser (Playwright)."""
from datetime import date, timedelta

from app import db

from conftest import maak_bon, maak_regel, regel
from test_0535_ui import browser, server  # noqa: F401  (fixtures; slaat over zonder Playwright)


def _d(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _vlees(datum: str, naam: str, dagen: int) -> int:
    rid = maak_regel(maak_bon(datum), naam, gewicht_g=500, kcal=200, categorie="Vlees", dagen=dagen, dagen_vast=1)
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET deel_pct = 100 WHERE id = ?", (rid,))
    return rid


def test_avondeten_kiezen_en_weer_inplannen(server, browser):  # noqa: F811
    bron = maak_bon(_d(-3), winkel="Uit eten / snack", soort="maaltijd")
    pizza = maak_regel(bron, "Pizza margherita", gewicht_g=300, kcal=250, categorie="Maaltijd")
    with db.get_conn() as conn:
        conn.execute("UPDATE regels SET hand_toegevoegd = 1 WHERE id = ?", (pizza,))
        conn.execute("UPDATE bonnen SET extra_json = ? WHERE id = ?", ('{"tekst": "pizza margherita"}', bron))
    kip = _vlees(_d(0), "Kipfilet", 1)
    gehakt = _vlees(_d(-1), "Gehakt", 3)

    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page.goto(server)
    page.wait_for_selector("#lijst .bon")
    assert page.is_hidden("#plan")
    page.click("#snM")
    page.wait_for_selector('[data-mdag="gisteren"]')
    assert page.get_attribute('[data-mdag="vandaag"]', "aria-pressed") == "true"
    page.wait_for_selector("[data-vg]")
    page.click("[data-vg]")  # vaak gegeten: één tik = vandaag nog eens

    page.wait_for_selector("#dlgAvond.on")
    assert page.locator("#avLijst .av").count() == 2
    assert page.is_disabled("#avOk")  # pas als elke regel een keuze heeft: niets per ongeluk overslaan
    page.click(f'[data-ar="{kip}"][data-ak="door"]')
    assert page.is_disabled("#avOk")
    page.click(f'[data-ar="{gehakt}"][data-ak="pauze"]')
    page.click("#avOk")
    page.wait_for_selector("#plan:not([hidden]) .pl")
    assert regel(kip)["start_vast"] == _d(1)
    assert regel(gehakt)["pauze_op"] == _d(0)
    assert "Gehakt" in page.text_content("#plan")

    page.click("#mx")  # maaltijd-pop-up sluiten ("Klaar")
    page.click(f'[data-pl="{gehakt}"][data-pld="{_d(1)}"]')
    page.wait_for_selector("#plan", state="hidden")
    assert regel(gehakt)["pauze_op"] == ""
