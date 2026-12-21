"""0.5.35: layout van het tabblad Bonnen in een echte browser (Playwright), breed en smal scherm.
Wordt overgeslagen als Playwright niet is geïnstalleerd; in CI draait hij wel."""
import socket
import threading
import time
from datetime import date, timedelta

import pytest

from app import db, main

from conftest import maak_bon, maak_regel, regel


def _d(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


def _zet(rid: int, **velden) -> None:
    with db.get_conn() as conn:
        conn.execute(f"UPDATE regels SET {', '.join(f'{k} = ?' for k in velden)} WHERE id = ?", (*velden.values(), rid))


# ---- layout in een echte browser -----------------------------------------------------------------------------------

sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright niet geïnstalleerd")


@pytest.fixture
def server(monkeypatch):
    import uvicorn

    monkeypatch.setattr(main, "ALLE_IPS", True)  # de browser komt van 127.0.0.1, niet via de HA-ingress
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        poort = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=poort, log_level="warning", lifespan="off"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{poort}/"
    srv.should_exit = True
    t.join(5)


@pytest.fixture
def browser():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _vul_bonnen() -> int:
    """Eén maaltijd met een eigen categorie-spelling en een lange lijst bonnen eronder."""
    maaltijd = maak_bon(_d(0), winkel="Uit eten / snack", soort="maaltijd")
    alfredo = maak_regel(maaltijd, "Foodmaker PRO Pasta Chicken Alfredo", gewicht_g=400, kcal=150, categorie="Maaltijden")
    _zet(alfredo, hand_toegevoegd=1)
    maak_regel(maaltijd, "Cola zero", gewicht_g=330, kcal=1, categorie="Drinken")
    for i in range(1, 25):
        bon = maak_bon(_d(-i))
        for n in ("Halfvolle melk", "Volkoren brood", "Kipfilet", "Appels"):
            maak_regel(bon, f"{n} {i}", categorie="Zuivel")
    return alfredo


def _in_beeld(page, selector: str) -> bool:
    return page.eval_on_selector(selector, "e => { const r = e.getBoundingClientRect(); "
                                           "return r.top >= 0 && r.bottom <= innerHeight && r.height > 0; }")


def test_bonnen_breed_scherm(server, browser):
    alfredo = _vul_bonnen()
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.goto(server)
    page.wait_for_selector(f'tr.l[data-r="{alfredo}"]')

    # twee los scrollende kolommen
    assert page.eval_on_selector("#lijst", "e => getComputedStyle(e).overflowY") == "auto"
    assert page.eval_on_selector("#ed", "e => getComputedStyle(e).overflowY") == "auto"
    assert page.eval_on_selector("#lijst", "e => e.scrollHeight > e.clientHeight")

    # categorie: de echte waarde, niet Zuivel; Opslaan verandert hem niet
    page.click(f'tr.l[data-r="{alfredo}"] td:first-child')
    page.wait_for_selector("#f_c")
    assert page.input_value("#f_c") == "Maaltijden"
    assert _in_beeld(page, "#opsl"), "Opslaan moet direct zichtbaar zijn"
    assert page.eval_on_selector("#ed", "e => e.scrollTop") == 0
    page.click("#opsl")
    page.wait_for_timeout(400)
    assert regel(alfredo)["categorie"] == "Maaltijd"  # bij Opslaan naar de vaste spelling, nooit Zuivel

    # Deel snel schakelen: opent niet de regel, slaat direct op
    andere = page.get_attribute('tr.l:not(.sel) [data-dl]', "data-dl")
    page.click(f'[data-dl="{andere}"]')
    page.wait_for_selector("#deelPop")
    page.click('#deelPop [data-dlv="0"]')
    page.wait_for_timeout(500)
    assert regel(int(andere))["deel_pct"] == 0
    assert page.get_attribute("tr.l.sel", "data-r") == str(alfredo)  # paneel bleef bij de Alfredo

    # slider: begint op het huidige deel, toont live het percentage en slaat op bij loslaten (change)
    derde = str(alfredo)  # de open regel zelf: portie 100 %
    page.click(f'[data-dl="{derde}"]')
    page.wait_for_selector("#deelSchuif")
    assert page.input_value("#deelSchuif") == "100"
    page.eval_on_selector("#deelSchuif", "e => { e.value = '35'; e.dispatchEvent(new Event('input', {bubbles: true})); }")
    assert page.text_content("#deelSchuifV") == "35 %"
    assert regel(int(derde))["deel_pct"] == 100  # nog niet opgeslagen tijdens het schuiven
    page.eval_on_selector("#deelSchuif", "e => e.dispatchEvent(new Event('change', {bubbles: true}))")
    page.wait_for_timeout(500)
    assert regel(int(derde))["deel_pct"] == 35
    assert page.get_attribute("tr.l.sel", "data-r") == str(alfredo)
    assert page.query_selector("#deelPop") is None

    # week-samenvatting inklappen, ook na herladen
    page.click("#weekKlap")
    assert "dicht" in page.get_attribute(".week", "class")
    assert not page.is_visible("#macros")
    page.reload()
    page.wait_for_selector("#lijst .bon")
    assert "dicht" in page.get_attribute(".week", "class")


def test_bonnen_smal_scherm_bottom_sheet(server, browser):
    alfredo = _vul_bonnen()
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page.goto(server)
    page.wait_for_selector(f'tr.l[data-r="{alfredo}"]')
    # het paneel staat niet open onder of over de lijst tot je een regel kiest
    assert "open" not in (page.get_attribute("#ed", "class") or "")
    assert page.eval_on_selector("#ed", "e => e.getBoundingClientRect().top >= innerHeight")
    page.click(f'tr.l[data-r="{alfredo}"] td:first-child')
    page.wait_for_timeout(400)  # sheet schuift in
    assert "open" in page.get_attribute("#ed", "class")
    assert page.input_value("#f_c") == "Maaltijden"
    assert _in_beeld(page, "#opsl"), "Opslaan moet onderin de sheet staan"
    page.click("#edX")
    page.wait_for_timeout(400)
    assert "open" not in page.get_attribute("#ed", "class")
