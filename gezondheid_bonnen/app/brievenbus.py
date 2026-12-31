"""Brievenbus voor de controleronde van Antigravity, via bestanden in /share (geen browser nodig).

Elke minuut:
- de app schrijft `te_controleren.json` met de producten die nog gecontroleerd moeten worden;
- de app leest `antwoord_*.json` van Antigravity, verwerkt die en verplaatst ze naar `verwerkt/`
  (met een resultaatbestand ernaast) of naar `fout/` als het bestand niet klopt;
- vraagt een antwoord om een bonfoto, dan zet de app een kopie in `bonfotos/` (alleen die bon).

De database zelf blijft afgeschermd in /data.
"""
import json
import logging
import os
import re
import shutil
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import analyse, analyse_vragen, geheugen
from .db import FOTOS_DIR, UPLOADS_DIR, categorie_norm, get_conn, get_instelling, set_instelling, verwijder_regel

log = logging.getLogger("brievenbus")

MAP = os.environ.get("BONNEN_BRIEVENBUS", "/share/gezondheid/controle")
INTERVAL_SEC = int(os.environ.get("BONNEN_BRIEVENBUS_SEC", "60"))
VRAAG_DAGEN = 30  # een vraag aan Niek houdt een product zo lang van de lijst
TWIJFEL_REDENEN = ("Open Food Facts: lijkt op", "prijs wijkt af", "voorlopig", "gelijkwaardig")
_GESTART = False

UITLEG = (
    "Lijst van de app Voeding. Controleer maximaal 5 producten per ronde. Schrijf na ELK product meteen een "
    "nieuw bestand antwoord_<JJJJMMDDuummss>_<id>.json in deze map, met: "
    '{"producten": [{"id": .., "actie": "bijwerken", "velden": {..}, "bron_url": "..", "regels_bijwerken": true}]}. '
    "Acties: 'bijwerken' (velden: naam, merk, winkel, categorie, subcategorie, gewicht_g, kcal, eiwit, kh, suiker, "
    "vet, verzadigd, vezel, zout per 100 g; optioneel houdbaar_dagen, nutriscore (a-e), ingredienten (max. 500 tekens), nova_groep (1-4), allergenen, additieven, keurmerken (lijsten), green_score (a-plus, a-f), meta_bron (winkel, off of definitie; winkel en definitie worden niet door OFF overschreven) en meta_bron_url; een ongeldige waarde staat in het resultaat onder genegeerd, de rest gaat door), 'vraag' (met \"vraag\": \"..\" voor Niek; het product gaat 30 dagen van "
    "de lijst), 'bonfoto' (met \"bon_id\": ..; de app zet de foto binnen een minuut in bonfotos/). "
    "Binnen een minuut staat het resultaat in verwerkt/ en is het product van deze lijst af. "
    "subcategorie = de productgroep (bijv. Wortels, Hartige taart, Instant noedels, Eiwitpoeder): controleer of die "
    "klopt en vul hem in als hij leeg is, want nieuwe onbekende producten krijgen voorlopig de waarden van "
    "gecontroleerde producten uit dezelfde productgroep. Is het exacte product nergens te vinden, gebruik dan het "
    "meest gelijkwaardige product met een voedingstabel en zet in bron_url welk product dat is. "
    "productgroep_leeg = gecontroleerde producten zonder productgroep: stuur per product alleen "
    '{"id": .., "actie": "bijwerken", "velden": {"subcategorie": ".."}} (waarden niet opnieuw opzoeken). '
    "Controleer ook gewicht_g (gewicht per stuk of verpakking): bonregels die aantal x dat gewicht hebben, krijgen het "
    "nieuwe gewicht vanzelf. Klopt een losse bonregel niet (verkeerd gewicht, aantal of verkeerd product gekoppeld): "
    '{"regels_aanpassen": [{"regel_id": .., "naam_bevat": "..", "gewicht_g": .., "aantal": .., "product_id": ..}]} '
    "(alleen de velden die moeten veranderen; naam_bevat = een stukje van de bonnaam, als controle). Hoort de bonnaam "
    'bij een product dat nog niet bestaat: "nieuw_product": {"naam", "merk", "categorie", "subcategorie", "gewicht_g" (per stuk), '
    '"kcal", "eiwit", "kh", "suiker", "vet", "verzadigd", "vezel", "zout" (per 100 g), "bron_url"; optioneel "ean", '
    '"houdbaar_dagen", "nutriscore", "ingredienten", "nova_groep", "allergenen", "additieven", "keurmerken", "green_score", '
    '"meta_bron", "meta_bron_url"} in plaats van product_id (hoort de ean al bij een ander product, dan meldt het resultaat '
    'dat; koppel dan met dat product_id); '
    "de bonnaam gaat dan voortaan naar dat product. "
    'Alle regels van een bon bekijken: {"bon_regels": {"bon_id": ..}}. '
    "maaltijden = geschatte maaltijden/snacks (tekst van Niek, foto's, onderdelen). Foto's bekijken: "
    '{"maaltijdfoto": {"bon_id": ..}} (kopie in bonfotos/). Onderdelen vervangen: {"maaltijd_aanpassen": [{"bon_id": .., '
    '"tekst_bevat": "..", "onderdelen": [{"naam": "Pistolet", "gram": 120, "product_id": ..}], "zeker": true, '
    '"toelichting": "2 x 60 g"}]} (per onderdeel product_id of "nieuw_product": {naam, categorie, subcategorie, 8 waarden '
    'per 100 g, bron_url; optioneel ean, houdbaar_dagen en dezelfde metadata als hierboven}); zeker=true wordt groen, false blijft oranje. Regels met door_niek=true blijven altijd staan; '
    'met "vervang_regel_ids" vervang je alleen die regels. '
    "bonnen_controleren = boodschappenbonnen die nog niet tegen de bonfoto zijn gelegd (verschil > 0: de regels tellen "
    "niet op tot het totaal, er mist waarschijnlijk een product van ongeveer dat bedrag). Foto: "
    '{"producten": [{"actie": "bonfoto", "bon_id": ..}]}. Ontbrekend product toevoegen: {"bonregel_toevoegen": '
    '{"bon_id": .., "verwacht_winkel": "..", "verwacht_datum": "JJJJ-MM-DD", "omschrijving": "zoals op de bon", '
    '"naam_voluit": "..", "generiek": "..", "aantal": 2, "bedrag": 6.38, "gewicht_per_stuk_g": 1000}}. '
    'Daarna altijd: {"bon_gecontroleerd": {"bon_id": .., "totaal": 40.36, "opmerking": ".."}} (totaal = het bedrag '
    "incl. btw dat op de bon staat; de bon gaat dan van de lijst; optioneel ook \"winkel\" en \"datum\"). "
    "regels_aanpassen kan ook \"dagen\" zetten (hoe lang een product meegaat; staat dan vast en gaat voor op de "
    "geleerde duur, alleen voor die regel; \"dagen_vast\": false laat de duur los zodat hij weer geleerd wordt, "
    "\"dagen\": null wist hem; het resultaat noemt oude_dagen/nieuwe_dagen en oud_dagen_vast/nieuw_dagen_vast), \"deel_pct\" (Niek's deel, 0-100, null = "
    "standaard) en \"prijs\" (>= 0); het resultaat noemt dan oud_deel_pct/nieuw_deel_pct en oude_prijs/nieuwe_prijs. "
    'Een bonregel verwijderen: {"regels_verwijderen": [{"regel_id": .., "bon_id": .., "naam_bevat": "..", "proefrun": true}]} '
    "(zonder proefrun=false alleen een proef; nooit maaltijdregels of regels van Niek; het resultaat bevat de hele regel). "
    'Categorie van bonregels gelijkzetten met hun product: {"regels_categorie_gelijk": {"product_ids": [..], "proefrun": true}} '
    "(proefrun=true toont alleen wat er zou veranderen; maaltijdregels en regels van Niek blijven staan; een product op 'Droog' "
    "wordt overgeslagen tenzij het id ook in \"droog_toegestaan\" staat). Een nieuw_product in regels_aanpassen zet de categorie "
    "ook op die bonregel. Basisproducten bekijken (alleen lezen): {\"basis_producten\": {\"zoek\": \"..\"}} "
    "(standaard alleen gecontroleerde; \"alle\": true voor alle). "
    "analyse.json in deze map = read-only overzicht van 8 weken (inname per dag en week, per categorie en productgroep, "
    "duur per productgroep, grootste kcal-dragers, nog te plannen, kwaliteit, voorraad); de app schrijft hem bij het "
    'opstarten en elke dag opnieuw, of meteen met {"analyse": {}}. '
    "Gerichte vragen aan Niek (komen via Home-Hub bij hem, hoogstens 4 open tegelijk, een bestaand id wordt niet "
    'opnieuw gesteld): {"analyse_vragen": [{"id": "2026-W52-snack", "vraag": "..", "reden": "..", "onderwerp": '
    '{"soort": "productgroep", "waarde": "Chips"}, "opties": [{"waarde": "klopt", "label": "Klopt"}, {"waarde": "fout", '
    '"label": "Klopt niet"}], "geldig_tot": "JJJJ-MM-DD"}]} (id: letters, cijfers, _ . : -; 2 tot 4 unieke opties; '
    "waarde: letters, cijfers, _ . -; geldig_tot vandaag tot 60 dagen vooruit). analyse_vragen_open = nog open; "
    "analyse_antwoorden = beantwoord en nog niet verwerkt (blijven 28 dagen staan). De app doet zelf niets met een "
    "antwoord: verwerk het (bijv. bon_gecontroleerd of regels_aanpassen) en meld daarna "
    '{"analyse_antwoorden_verwerkt": {"ids": [..]}}.'
)


def _schrijf_atomisch(pad: str, data: Any) -> None:
    tmp = pad + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, pad)


META_EXTRA = ("nutriscore", "ingredienten", "nova_groep", "allergenen", "additieven", "keurmerken", "green_score",
              "meta_bron", "meta_bron_url")  # 0.5.39: optionele metadata bij nieuw_product


def ean_bezet(ean: str) -> Optional[Dict[str, Any]]:
    """0.5.39: het product dat deze EAN al heeft (of None)."""
    ean = str(ean or "").strip()
    if not ean:
        return None
    with get_conn() as conn:
        r = conn.execute("SELECT id, naam FROM producten WHERE ean = ? ORDER BY id LIMIT 1", (ean,)).fetchone()
    return dict(r) if r else None


def _ean_melding(ean: str, p: Dict[str, Any]) -> str:
    return (f"ean {ean} hoort al bij product {p['id']} ({p['naam']}); niet overgenomen. Is het hetzelfde product, "
            f"koppel dan met product_id {p['id']}")


def _extra_velden(np_: Dict[str, Any], met_ean: bool) -> Tuple[Dict[str, Any], List[str]]:
    """0.5.37: optionele velden van een nieuw_product, gelijk voor regels_aanpassen en maaltijd_aanpassen:
    subcategorie (productgroep), houdbaar_dagen, nutriscore, ingredienten en (alleen waar nodig) ean.
    0.5.39: ook nova_groep, allergenen, additieven, keurmerken, green_score, meta_bron en meta_bron_url.
    Geeft (velden, meldingen): een ongeldige waarde valt weg en een EAN die al bij een ander product hoort
    wordt niet nog eens gebruikt; beide staan in meldingen, de rest gaat gewoon door."""
    velden: Dict[str, Any] = {}
    if str(np_.get("subcategorie") or "").strip():
        velden["subcategorie"] = " ".join(str(np_["subcategorie"]).split())
    try:
        houdbaar = int(np_.get("houdbaar_dagen") or 0)
    except (TypeError, ValueError):
        houdbaar = 0
    if houdbaar > 0:
        velden["houdbaar_dagen"] = min(houdbaar, 3650)
    meta = {k: np_[k] for k in META_EXTRA if k in np_ and np_[k] not in (None, "", [])}
    meta, meldingen = geheugen.schoon_metavelden(meta)
    velden.update(meta)
    ean = str(np_.get("ean") or "").strip()
    if met_ean and ean.isdigit():
        al = ean_bezet(ean)
        if al:
            meldingen.append(_ean_melding(ean, al))
        else:
            velden["ean"] = ean
    return velden, meldingen


def _open_vragen() -> Dict[int, Dict[str, str]]:
    grens = (date.today() - timedelta(days=VRAAG_DAGEN)).isoformat()
    with get_conn() as conn:
        # vragen over verwijderde producten zijn vervallen
        conn.execute("DELETE FROM controle_vragen WHERE product_id NOT IN (SELECT id FROM producten)")
        rijen = conn.execute("SELECT * FROM controle_vragen WHERE datum >= ?", (grens,)).fetchall()
    return {int(r["product_id"]): {"vraag": r["vraag"], "datum": r["datum"]} for r in rijen}


def maak_lijst() -> Dict[str, Any]:
    basis = geheugen.controle_export()
    vragen = _open_vragen()
    grens = (date.today() - timedelta(days=7)).isoformat()
    with get_conn() as conn:
        regels = [dict(r) for r in conn.execute(
            "SELECT r.id AS regel_id, r.product_id, r.bon_id, r.bonnaam, r.naam, r.reden, r.prijs, r.aantal, r.gewicht_g, "
            "b.winkel, b.datum "
            "FROM regels r JOIN bonnen b ON b.id = r.bon_id "
            "WHERE r.product_id IS NOT NULL AND (b.datum >= ? OR b.datum = '')", (grens,)
        ).fetchall()]
    per_product: Dict[int, List[Dict[str, Any]]] = {}
    twijfel_ids = set()
    for r in regels:
        item = {"regel_id": r["regel_id"], "bon_id": r["bon_id"], "datum": r["datum"], "winkel": r["winkel"],
                "bonnaam": r["bonnaam"] or r["naam"], "aantal": r["aantal"], "gewicht_g": r["gewicht_g"], "prijs": r["prijs"]}
        if r["reden"] and r["reden"].startswith(TWIJFEL_REDENEN):
            item["reden"] = r["reden"]  # bij "prijs wijkt af" staan de bedragen in de reden; niet gebruiken om te zoeken
            twijfel_ids.add(int(r["product_id"]))
        per_product.setdefault(int(r["product_id"]), []).append(item)

    producten = {p["id"]: p for p in basis["producten"]}
    for pid in twijfel_ids - set(producten):
        p = geheugen.product(pid)
        if p:
            producten[pid] = {"id": p["id"], "niveau": p["niveau"], "naam": p["naam"], "merk": p["merk"],
                              "winkel": p["winkel"], "categorie": p["categorie"],
                              "subcategorie": geheugen.productgroep_van(p), "gewicht_g": p["gewicht_g"],
                              "ean": p["ean"], "waarden_per_100g": {k: p[k] for k in geheugen.MACRO_KEYS},
                              "bron": p["bron"], "eigen_waarden": bool(p.get("eigen_waarden")), "bonnamen": [],
                              **geheugen.metavelden(p)}
    lijst = []
    for pid, p in sorted(producten.items()):
        if pid in vragen:
            continue
        # door Niek zelf ingevulde waarden niet opnieuw controleren (wel als hij erom vraagt of er twijfel is)
        if p.get("bron") == "hand" and p.get("eigen_waarden") and pid not in twijfel_ids and not p.get("controle_gevraagd"):
            continue
        lijst.append({**p, "recente_bonregels": per_product.get(pid, [])[:5]})
    return {
        "gemaakt": datetime.now().isoformat(timespec="seconds"),
        "uitleg": UITLEG,
        "aantal": len(lijst),
        "producten": lijst,
        "twijfelregels": twijfel_overzicht(),
        "maaltijden": maaltijden_lijst(),
        "bonnen_controleren": bonnen_controleren(),
        "productgroep_leeg": [x for x in geheugen.zonder_productgroep() if x["id"] not in {p["id"] for p in lijst}][:40],
        "wacht_op_niek": [{"id": pid, **v, "naam": (geheugen.product(pid) or {}).get("naam", "")} for pid, v in vragen.items()],
        "analyse_vragen_open": analyse_vragen.open_vragen(),  # 0.5.40
        "analyse_antwoorden": analyse_vragen.antwoorden(),
    }


def herstel_blauwe_regels(uitvoeren: bool) -> Dict[str, Any]:
    """Eenmalig herstel (0.5.4): regels die alleen door een percentage-aanpassing op "hand" kwamen.

    Alleen regels waarvan het product inmiddels een betrouwbare bron heeft (niet hand, niet lokale AI)
    en waarvan de voedingswaarden afwijken. Product op bron "hand" = Niek heeft de waarden zelf
    vastgelegd, die blijven dus altijd staan. Deel, gewicht en dagen blijven ongemoeid.
    """
    with get_conn() as conn:
        rijen = [dict(r) for r in conn.execute(
            "SELECT r.id AS regel_id, r.bon_id, r.naam, " + ", ".join(f"r.{k} AS r_{k}, p.{k} AS p_{k}" for k in geheugen.MACRO_KEYS)
            + ", p.bron AS p_bron, p.naam AS p_naam FROM regels r JOIN producten p ON p.id = r.product_id "
            "WHERE r.status = 'hand' AND p.bron NOT IN ('hand', 'ai_nuc', '')"
        ).fetchall()]
    kandidaten = [r for r in rijen if any(abs(float(r[f"r_{k}"] or 0) - float(r[f"p_{k}"] or 0)) > 0.05 for k in geheugen.MACRO_KEYS)]
    lijst = [{"regel_id": r["regel_id"], "bon_id": r["bon_id"], "naam": r["naam"], "product": r["p_naam"],
              "bron": r["p_bron"], "kcal_oud": r["r_kcal"], "kcal_nieuw": r["p_kcal"]} for r in kandidaten]
    if uitvoeren and kandidaten:
        with get_conn() as conn:
            for r in kandidaten:
                vb = "antigravity" if r["p_bron"] == "antigravity" else geheugen.BRON_LABEL.get(r["p_bron"], r["p_bron"])
                conn.execute(
                    f"UPDATE regels SET {', '.join(f'{k} = ?' for k in geheugen.MACRO_KEYS)}, status = 'ok', reden = '', "
                    "voedingsbron = ? WHERE id = ?",
                    (*[float(r[f"p_{k}"] or 0) for k in geheugen.MACRO_KEYS], vb, r["regel_id"]),
                )
    return {"uitgevoerd": bool(uitvoeren), "aantal": len(lijst), "regels": lijst}


# twijfel die alleen over de voedingswaarden ging: weg zodra het product gecontroleerd is
_WAARDE_REDENEN = ("maaltijd geschat", "portie geschat", "voorlopig", "AI-schatting", "geen NEVO-match",
                   "NEVO-match onzeker", "Open Food Facts: lijkt op")
_BETROUWBAAR = ("antigravity", "nevo", "barcode", "etiket", "hand")


def _gecontroleerd(bron: str, eigen_waarden: Any) -> bool:
    """Waarden die je kunt vertrouwen: gecontroleerd, of door Niek zelf ingevuld. Alleen op "klopt" drukken
    (bron hand zonder eigen waarden) telt niet: die waarden kwamen nog van een schatting."""
    return bron in ("antigravity", "nevo", "barcode", "etiket") or (bron == "hand" and bool(eigen_waarden))


def sync_gecontroleerde_regels() -> int:
    """Elke regel (behalve die je zelf aanpaste) krijgt de waarden van zijn product zodra dat product
    gecontroleerd is. Ging de twijfel alleen over de voedingswaarden, dan wordt de regel ook groen.
    Gewicht, deel en dagen blijven altijd zoals ze zijn."""
    with get_conn() as conn:
        rijen = [dict(r) for r in conn.execute(
            "SELECT r.id, r.status, r.reden, r.aantal, r.gewicht_g AS r_gewicht, p.gewicht_g AS p_gewicht, p.niveau, "
            + ", ".join(f"r.{k} AS r_{k}, p.{k} AS p_{k}" for k in geheugen.MACRO_KEYS)
            + ", p.bron, p.eigen_waarden AS p_eigen FROM regels r JOIN producten p ON p.id = r.product_id "
            "WHERE r.eigen_waarden = 0"
        ).fetchall()]
        n_waarden = n_groen = 0
        for r in rijen:
            if not _gecontroleerd(r["bron"], r["p_eigen"]):
                continue
            reden = (r["reden"] or "").strip()
            anders = any(abs(float(r[f"r_{k}"] or 0) - float(r[f"p_{k}"] or 0)) > 0.05 for k in geheugen.MACRO_KEYS)
            # lege reden: oudere versies gaven bij maaltijden geen reden mee, dat was ook twijfel over de waarden
            groen = (r["status"] == "gok" and (not reden or reden.startswith(_WAARDE_REDENEN))) or r["status"] == "hand"
            # "gewicht geschat" op een bon: de gecontroleerde variant weet de echte inhoud van de verpakking
            gewicht_nieuw = None
            if r["status"] == "gok" and reden.startswith("gewicht geschat") and r["niveau"] == "variant" \
                    and float(r["p_gewicht"] or 0) > 0:
                gewicht_nieuw = round(float(r["p_gewicht"]) * max(1, int(r["aantal"] or 1)), 1)
                groen = True
            if not anders and not groen:
                continue
            if gewicht_nieuw is not None:
                conn.execute("UPDATE regels SET gewicht_g = ? WHERE id = ?", (gewicht_nieuw, r["id"]))
            vb = "antigravity" if r["bron"] == "antigravity" else geheugen.BRON_LABEL.get(r["bron"], r["bron"])
            conn.execute(
                f"UPDATE regels SET {', '.join(f'{k} = ?' for k in geheugen.MACRO_KEYS)}, voedingsbron = ?"
                + (", status = 'ok', reden = ''" if groen else "") + " WHERE id = ?",
                (*[float(r[f"p_{k}"] or 0) for k in geheugen.MACRO_KEYS], vb, r["id"]),
            )
            n_waarden += int(anders)
            n_groen += int(groen)
    if n_waarden or n_groen:
        log.info("Regels bijgewerkt naar gecontroleerd product: %d waarden overgenomen, %d groen gezet", n_waarden, n_groen)
    return n_waarden + n_groen


def blauw_naar_groen_eenmalig() -> int:
    """Eenmalig (0.5.9): tot 0.5.4 werd een regel ook blauw als je alleen je deel (%) aanpaste.
    Blauwe regels waarvan de voedingswaarden gelijk zijn aan een gecontroleerd product (niet door jou
    vastgelegd) komen dus uit een controle: die worden groen. Daarna geldt weer: jij past aan = blauw."""
    if get_instelling("blauw_naar_groen_059", "") == "klaar":
        return 0
    with get_conn() as conn:
        rijen = [dict(r) for r in conn.execute(
            "SELECT r.id, " + ", ".join(f"r.{k} AS r_{k}, p.{k} AS p_{k}" for k in geheugen.MACRO_KEYS)
            + ", p.bron FROM regels r JOIN producten p ON p.id = r.product_id WHERE r.status = 'hand'"
        ).fetchall()]
        ids = [r["id"] for r in rijen if r["bron"] in _BETROUWBAAR and r["bron"] != "hand" and not any(
            abs(float(r[f"r_{k}"] or 0) - float(r[f"p_{k}"] or 0)) > 0.05 for k in geheugen.MACRO_KEYS)]
        conn.executemany("UPDATE regels SET status = 'ok', reden = '' WHERE id = ?", [(i,) for i in ids])
    set_instelling("blauw_naar_groen_059", "klaar")
    log.info("Eenmalig: %d blauwe regels met gecontroleerde waarden groen gezet", len(ids))
    return len(ids)


def blauwe_regels_0511(uitvoeren: bool) -> Dict[str, Any]:
    """Eenmalig (0.5.11): alle blauwe regels gelden als "niet zelf aangepast" (Niek paste zelden zelf
    voedingswaarden aan; blauw kwam vooral van oude percentage-aanpassingen en de knop "klopt").
    - product gecontroleerd -> regel krijgt die waarden en wordt groen;
    - product nog niet gecontroleerd -> oranje "voorlopig: wacht op controle", wordt groen na de controle;
    - geen product gekoppeld -> blijft blauw.
    Producten met bron "door jou bevestigd" gaan mee in de controleronde. Eerst proefrun (uitvoeren false)."""
    if get_instelling("blauwe_regels_0511", "") == "klaar":
        return {"al_uitgevoerd": True}
    with get_conn() as conn:
        rijen = [dict(r) for r in conn.execute(
            "SELECT r.id, r.bon_id, b.datum, b.winkel, r.naam, r.gewicht_g, r.deel_pct, r.product_id, "
            + ", ".join(f"r.{k} AS r_{k}, p.{k} AS p_{k}" for k in geheugen.MACRO_KEYS)
            + ", p.naam AS p_naam, p.bron AS p_bron FROM regels r JOIN bonnen b ON b.id = r.bon_id "
            "LEFT JOIN producten p ON p.id = r.product_id WHERE r.status = 'hand' ORDER BY b.datum DESC, r.id"
        ).fetchall()]
        producten = [dict(r) for r in conn.execute(
            "SELECT id, naam, niveau, kcal, eigen_waarden FROM producten WHERE bron = 'hand' ORDER BY naam"
        ).fetchall()]
    groen, oranje, blauw = [], [], []
    for r in rijen:
        totaal = lambda kcal: round(float(kcal or 0) * float(r["gewicht_g"] or 0) / 100)  # noqa: E731
        item = {"regel_id": r["id"], "bon_id": r["bon_id"], "datum": r["datum"], "winkel": r["winkel"],
                "naam": r["naam"], "product": r["p_naam"], "product_bron": r["p_bron"],
                "kcal_per_100g_nu": r["r_kcal"], "kcal_totaal_nu": totaal(r["r_kcal"])}
        if r["product_id"] is None or r["p_naam"] is None:
            blauw.append(item)
        elif r["p_bron"] in ("antigravity", "nevo", "barcode", "etiket"):
            item.update(kcal_per_100g_nieuw=r["p_kcal"], kcal_totaal_nieuw=totaal(r["p_kcal"]))
            groen.append(item)
        else:
            oranje.append(item)
    uit = {
        "uitgevoerd": bool(uitvoeren),
        "uitleg": "groen = krijgt de gecontroleerde waarden; oranje = wacht op de controleronde; blauw = blijft blauw "
                  "(geen product gekoppeld). producten_naar_controle = 'door jou bevestigd' zonder zelf ingevulde waarden.",
        "aantal": {"groen": len(groen), "oranje": len(oranje), "blauw": len(blauw), "producten_naar_controle": len(producten)},
        "groen": groen, "oranje": oranje, "blauw": blauw,
        "producten_naar_controle": [{"id": p["id"], "naam": p["naam"], "kcal_per_100g": p["kcal"]} for p in producten],
    }
    if uitvoeren:
        with get_conn() as conn:
            conn.execute("UPDATE producten SET eigen_waarden = 0 WHERE bron = 'hand'")
            prod = {r["id"]: r for r in rijen}
            for it in groen:
                r = prod[it["regel_id"]]
                vb = "antigravity" if r["p_bron"] == "antigravity" else geheugen.BRON_LABEL.get(r["p_bron"], r["p_bron"])
                conn.execute(
                    f"UPDATE regels SET {', '.join(f'{k} = ?' for k in geheugen.MACRO_KEYS)}, status = 'ok', reden = '', "
                    "voedingsbron = ?, eigen_waarden = 0 WHERE id = ?",
                    (*[float(r[f"p_{k}"] or 0) for k in geheugen.MACRO_KEYS], vb, it["regel_id"]),
                )
            conn.executemany(
                "UPDATE regels SET status = 'gok', reden = 'voorlopig: wacht op controle', eigen_waarden = 0 WHERE id = ?",
                [(it["regel_id"],) for it in oranje],
            )
        set_instelling("blauwe_regels_0511", "klaar")
        log.info("Eenmalig 0.5.11: %d regels groen, %d wachten op controle, %d blijven blauw, %d producten naar controle",
                 len(groen), len(oranje), len(blauw), len(producten))
    return uit


def twijfel_overzicht() -> List[Dict[str, Any]]:
    """Alle regels die nog op 'gok' staan, met de reden en het product, zodat zichtbaar is waarom."""
    with get_conn() as conn:
        rijen = conn.execute(
            "SELECT r.id AS regel_id, r.bon_id, b.datum, b.winkel, r.naam, r.reden, r.kcal, r.product_id, "
            "p.naam AS product, p.bron AS product_bron FROM regels r JOIN bonnen b ON b.id = r.bon_id "
            "LEFT JOIN producten p ON p.id = r.product_id WHERE r.status = 'gok' ORDER BY b.datum DESC"
        ).fetchall()
    return [dict(r) for r in rijen]


def geen_voeding(opdracht: Dict[str, Any]) -> Dict[str, Any]:
    """Lijst van bonnamen die de app als "geen voeding" onthoudt; met "vergeet" haal je er namen uit."""
    vergeten = []
    for v in opdracht.get("vergeet") or []:
        if isinstance(v, dict) and geheugen.vergeet_nonfood(str(v.get("winkel") or ""), str(v.get("naam") or "")):
            vergeten.append(v)
    return {"vergeten": vergeten, "lijst": geheugen.nonfood_lijst()}


def bonregel_toevoegen(opdracht: Dict[str, Any]) -> Dict[str, Any]:
    """Een vergeten bonregel alsnog toevoegen. Alleen als winkel en datum van de bon kloppen
    en er nog geen regel met (bijna) dezelfde naam op de bon staat."""
    from rapidfuzz import fuzz
    from . import verwerk

    bon_id = int(opdracht.get("bon_id") or 0)
    naam = str(opdracht.get("omschrijving") or "").strip()
    with get_conn() as conn:
        bon = conn.execute("SELECT id, winkel, datum, extra_json FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        namen = [r["naam"] for r in conn.execute("SELECT coalesce(nullif(bonnaam, ''), naam) AS naam FROM regels WHERE bon_id = ?", (bon_id,))]
    if not bon:
        raise ValueError(f"bon {bon_id} bestaat niet")
    if (bon["winkel"] or "").lower() != str(opdracht.get("verwacht_winkel") or "").lower() \
            or bon["datum"] != str(opdracht.get("verwacht_datum") or ""):
        raise ValueError(f"bon {bon_id} is {bon['winkel']} {bon['datum']}, niet wat verwacht werd; niets toegevoegd")
    dubbel = [n for n in namen if fuzz.token_set_ratio(geheugen.norm_naam(n), geheugen.norm_naam(naam)) >= 85]
    if dubbel and not opdracht.get("toch"):
        raise ValueError(f"staat al op de bon: {dubbel}; niets toegevoegd")
    g = {"omschrijving": naam, "bedrag": opdracht.get("bedrag"), "aantal": opdracht.get("aantal") or 1}
    for k in ("naam_voluit", "generiek"):
        if opdracht.get(k):
            g[k] = str(opdracht[k])
    if float(opdracht.get("gewicht_per_stuk_g") or 0) > 0:
        g["inhoud"], g["eenheid"] = float(opdracht["gewicht_per_stuk_g"]), "g"
    res = verwerk.voeg_bonregel_toe(bon_id, g)
    if float(opdracht.get("gewicht_per_stuk_g") or 0) > 0:
        # het opgezochte gewicht gaat voor, ook als de app een bestaand product met een ander gewicht vond
        n = max(1, int(opdracht.get("aantal") or 1))
        with get_conn() as conn:
            conn.execute("UPDATE regels SET gewicht_g = ? WHERE id = ?",
                         (round(float(opdracht["gewicht_per_stuk_g"]) * n, 1), res["regel_id"]))
    with get_conn() as conn:
        r = conn.execute("SELECT naam, aantal, gewicht_g, kcal, status, reden FROM regels WHERE id = ?", (res["regel_id"],)).fetchone()
    return {"toegevoegd": dict(r) if r else res}


def regels_aanpassen(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Losse bonregels corrigeren na een controle: gewicht, aantal of het gekoppelde product.
    Een regel waarvan Niek zelf de voedingswaarden invulde, houdt die waarden."""
    uit = []
    for it in items:
        if not isinstance(it, dict):
            continue
        rid = int(it.get("regel_id") or 0)
        with get_conn() as conn:
            r = conn.execute("SELECT * FROM regels WHERE id = ?", (rid,)).fetchone()
        if not r:
            uit.append({"regel_id": rid, "fout": "regel bestaat niet"})
            continue
        r = dict(r)
        controle = str(it.get("naam_bevat") or "").strip().lower()
        namen = f"{r.get('bonnaam') or ''} {r['naam']}".lower()
        if not controle or controle not in namen:
            uit.append({"regel_id": rid, "fout": f"naam_bevat '{controle}' past niet bij '{r['naam']}'; niets veranderd"})
            continue
        sets: Dict[str, Any] = {}
        meldingen: List[str] = []
        with get_conn() as conn:
            w = conn.execute("SELECT winkel FROM bonnen WHERE id = ?", (r["bon_id"],)).fetchone()
        winkel = w["winkel"] if w else ""
        if isinstance(it.get("nieuw_product"), dict):
            # het gekoppelde product was een ander product: maak het juiste aan (gecontroleerd door Antigravity)
            np_ = it["nieuw_product"]
            macro = {k: float((np_.get("waarden_per_100g") or np_).get(k) or 0) for k in geheugen.MACRO_KEYS}
            if not str(np_.get("naam") or "").strip() or not macro["kcal"] or not float(np_.get("gewicht_g") or 0):
                uit.append({"regel_id": rid, "fout": "nieuw_product mist naam, gewicht_g of kcal; niets veranderd"})
                continue
            n = max(1, int(it.get("aantal") or r["aantal"] or 1))
            extra, meldingen = _extra_velden(np_, met_ean=False)  # de EAN gaat via leer_nieuw_uit_bon mee
            ean = str(np_.get("ean") or "").strip()
            al = ean_bezet(ean) if ean.isdigit() else None
            if al:
                # 0.5.39: net als bij maaltijd_aanpassen geen tweede product met dezelfde EAN
                meldingen.append(_ean_melding(ean, al))
                ean = ""
            g = {"omschrijving": r.get("bonnaam") or r["naam"], "naam_voluit": str(np_["naam"]).strip(),
                 "merk": str(np_.get("merk") or ""), "generiek": str(np_.get("generiek") or np_["naam"]),
                 "subcategorie": extra.get("subcategorie", "")}  # 0.5.37: productgroep werd hier vergeten
            # 0.5.41: een geldige categorie gaat naar de variant én naar deze regel; een onbekende wordt gemeld
            cat_np = categorie_norm(np_.get("categorie"), "")
            if cat_np:
                extra["categorie"] = cat_np
                sets["categorie"] = cat_np
            elif str(np_.get("categorie") or "").strip():
                meldingen.append(f"categorie '{np_['categorie']}' onbekend; de regel houdt '{r['categorie']}'")
            v = geheugen.leer_nieuw_uit_bon(g, winkel, cat_np or categorie_norm(r["categorie"], "Droog"),
                                            float(np_["gewicht_g"]) * n, n, macro, "antigravity", ean=ean if ean.isdigit() else "")
            # ook op de variant zelf: het basisproduct kan al een andere productgroep of categorie hebben
            geheugen.werk_bij(v["id"], {"naam": str(np_["naam"]).strip(), "gewicht_g": float(np_["gewicht_g"]), **macro, **extra},
                              "antigravity", bron_url=str(np_.get("bron_url") or ""))
            it = {**it, "product_id": v["id"]}
            if not it.get("gewicht_g"):
                it["gewicht_g"] = float(np_["gewicht_g"]) * n
        if it.get("product_id"):
            p = geheugen.product(int(it["product_id"]))
            if not p:
                uit.append({"regel_id": rid, "fout": "product bestaat niet; niets veranderd"})
                continue
            sets["product_id"] = p["id"]
            sets["naam"] = p["naam"]
            if not r.get("eigen_waarden"):
                sets.update({k: float(p.get(k) or 0) for k in geheugen.MACRO_KEYS})
                vb = "antigravity" if p["bron"] == "antigravity" else geheugen.BRON_LABEL.get(p["bron"], p["bron"])
                sets["voedingsbron"] = vb
                if _gecontroleerd(p["bron"], p.get("eigen_waarden")):
                    sets.update(status="ok", reden="")
            if r.get("bonnaam") and r["hand_toegevoegd"] == 0 and p["niveau"] == "variant":
                # deze bonnaam hoort voortaan bij het juiste product, ook op volgende bonnen
                geheugen.verplaats_bonnaam(p["id"], winkel, r["bonnaam"])
        if it.get("aantal"):
            sets["aantal"] = max(1, int(it["aantal"]))
        wijziging: Dict[str, Any] = {}
        if it.get("dagen"):
            sets["dagen"] = max(1, min(365, int(it["dagen"])))  # hoe lang het meegaat (bijv. een cadeau zonder bon)
            # 0.5.43: een expliciete duur staat vast (gaat voor op "geleerd"), tenzij "dagen_vast": false erbij staat
            sets["dagen_vast"] = 0 if it.get("dagen_vast") is False else 1
        elif "dagen" in it and it["dagen"] is None:
            sets.update(dagen=None, dagen_vast=0)  # 0.5.43: terug naar standaard/geleerd
        elif it.get("dagen_vast") is False:
            sets["dagen_vast"] = 0  # 0.5.43: duur loslaten; de waarde blijft als schatting, geleerd gaat weer voor
        if "dagen" in sets or "dagen_vast" in sets:
            wijziging.update(oude_dagen=r.get("dagen"), oud_dagen_vast=bool(r.get("dagen_vast")),
                             nieuwe_dagen=sets.get("dagen", r.get("dagen")),
                             nieuw_dagen_vast=bool(sets.get("dagen_vast", r.get("dagen_vast"))))
        # 0.5.42: jouw deel (0-100 %, null = terug naar de standaard) en de prijs (>= 0); ongeldig = melding
        if "deel_pct" in it:
            d = it["deel_pct"]
            if d is None:
                sets["deel_pct"] = None
            else:
                try:
                    d = float(d)
                except (TypeError, ValueError):
                    d = -1.0
                if 0 <= d <= 100:
                    sets["deel_pct"] = round(d, 1)
                else:
                    meldingen.append(f"deel_pct '{it['deel_pct']}' (alleen 0 t/m 100 of null); niet aangepast")
            if "deel_pct" in sets:
                wijziging.update(oud_deel_pct=r.get("deel_pct"), nieuw_deel_pct=sets["deel_pct"])
        if "prijs" in it:
            try:
                pr = float(it["prijs"])
            except (TypeError, ValueError):
                pr = -1.0
            if pr >= 0:
                sets["prijs"] = round(pr, 2)
                wijziging.update(oude_prijs=r.get("prijs"), nieuwe_prijs=sets["prijs"])
            else:
                meldingen.append(f"prijs '{it['prijs']}' (alleen een getal vanaf 0); niet aangepast")
        if it.get("gewicht_g"):
            sets["gewicht_g"] = round(float(it["gewicht_g"]), 1)
            # Antigravity zette gewicht/aantal recht: een twijfel over gewicht of aantal is daarmee opgelost (0.5.22)
            if r["status"] == "gok" and (r.get("reden") or "").startswith(("gewicht geschat", "kcal/gewicht ongewoon", "prijs wijkt af")):
                sets.update(status="ok", reden="")
        if not sets:
            uit.append({"regel_id": rid, "fout": "niets om aan te passen", **({"meldingen": meldingen} if meldingen else {})})
            continue
        with get_conn() as conn:
            conn.execute(f"UPDATE regels SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?", (*sets.values(), rid))
            nieuw = dict(conn.execute("SELECT naam, aantal, gewicht_g, kcal, status, reden, product_id FROM regels WHERE id = ?",
                                      (rid,)).fetchone())
        uit.append({"regel_id": rid, "nu": nieuw, **wijziging, **({"meldingen": meldingen} if meldingen else {})})
    return uit


def regels_categorie_gelijk(opdracht: Any) -> Dict[str, Any]:
    """0.5.41: de categorie van bestaande bonregels gelijktrekken met die van hun (gecorrigeerde) product.
    {"product_ids": [..], "proefrun": true, "droog_toegestaan": [..]}. Alleen regels.categorie verandert: gewicht,
    voedingswaarden, productgroep en duren blijven staan (de standaardduur van de categorie kan wel meeschuiven).
    Maaltijdregels (hand_toegevoegd) en regels van Niek zelf (eigen waarden of status hand) worden overgeslagen.
    Een product op 'Droog' (ook de oude standaardwaarde van varianten) telt alleen als zijn id in droog_toegestaan staat."""
    if not isinstance(opdracht, dict) or not isinstance(opdracht.get("product_ids"), list):
        return {"fout": "geef {\"product_ids\": [..], \"proefrun\": true}"}
    proefrun = opdracht.get("proefrun", True) is not False  # zonder proefrun: eerst proef, voor de zekerheid
    droog_ok = {int(x) for x in (opdracht.get("droog_toegestaan") or []) if str(x).strip().isdigit()}
    uit: Dict[str, Any] = {"proefrun": proefrun, "regels": [], "meldingen": [],
                           "overgeslagen": {"maaltijd": 0, "door_niek": 0}}
    for x in opdracht["product_ids"]:
        try:
            pid = int(x)
        except (TypeError, ValueError):
            uit["meldingen"].append(f"product_id '{x}' is geen getal")
            continue
        p = geheugen.product(pid)
        if not p:
            uit["meldingen"].append(f"product {pid} bestaat niet")
            continue
        cat = categorie_norm(p.get("categorie"), "")
        if not cat:
            uit["meldingen"].append(f"product {pid} ({p['naam']}) heeft geen vaste categorie ('{p.get('categorie')}'); "
                                    "zet hem eerst met bijwerken")
            continue
        if cat == "Droog" and pid not in droog_ok:
            uit["meldingen"].append(f"product {pid} ({p['naam']}) staat op 'Droog' (mogelijk de oude standaardwaarde); "
                                    "niet gebruikt. Klopt Droog, zet het id in droog_toegestaan; anders eerst bijwerken")
            continue
        with get_conn() as conn:
            rijen = [dict(r) for r in conn.execute(
                "SELECT * FROM regels WHERE product_id = ? AND categorie != ? ORDER BY id", (pid, cat))]
            for r in rijen:
                if r["hand_toegevoegd"]:
                    uit["overgeslagen"]["maaltijd"] += 1
                    continue
                if r.get("eigen_waarden") or r["status"] == "hand":
                    uit["overgeslagen"]["door_niek"] += 1
                    continue
                uit["regels"].append({"regel_id": r["id"], "product_id": pid, "naam": r["naam"],
                                      "oude_categorie": r["categorie"], "nieuwe_categorie": cat})
                if not proefrun:
                    conn.execute("UPDATE regels SET categorie = ? WHERE id = ?", (cat, r["id"]))
    uit["aantal"] = len(uit["regels"])
    if not uit["meldingen"]:
        uit.pop("meldingen")
    return uit


def regels_verwijderen(items: Any) -> List[Dict[str, Any]]:
    """0.5.42: losse bonregels verwijderen, met dezelfde functie als de knop in de app.
    [{"regel_id": .., "bon_id": .., "naam_bevat": "..", "proefrun": true}]: zonder "proefrun": false alleen een proef.
    Geweigerd bij een verkeerde bon_id of naam_bevat, en bij maaltijdregels en regels van Niek zelf.
    Het resultaat bevat de volledige regel, zodat alles terug te vinden is."""
    if not isinstance(items, list):
        return [{"fout": "geef een lijst: [{\"regel_id\": .., \"bon_id\": .., \"naam_bevat\": \"..\", \"proefrun\": true}]"}]
    uit: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            rid = int(it.get("regel_id"))
            bon_id = int(it.get("bon_id"))
        except (TypeError, ValueError):
            uit.append({"regel_id": it.get("regel_id"), "fout": "regel_id en bon_id zijn verplicht (getallen); niets verwijderd"})
            continue
        proefrun = it.get("proefrun", True) is not False
        with get_conn() as conn:
            r = conn.execute("SELECT * FROM regels WHERE id = ?", (rid,)).fetchone()
        if not r:
            uit.append({"regel_id": rid, "fout": "regel bestaat niet; niets verwijderd"})
            continue
        r = dict(r)
        regel = {k: r.get(k) for k in ("regel_id", "bon_id", "naam", "bonnaam", "aantal", "gewicht_g", "prijs", "kcal",
                                       "categorie", "status", "product_id")}
        regel["regel_id"] = rid
        basis = {"regel_id": rid, "proefrun": proefrun, "regel": regel}
        controle = str(it.get("naam_bevat") or "").strip().lower()
        namen = f"{r.get('bonnaam') or ''} {r['naam']}".lower()
        if r["bon_id"] != bon_id:
            uit.append({**basis, "fout": f"regel {rid} hoort bij bon {r['bon_id']}, niet bij {bon_id}; niets verwijderd"})
        elif not controle or controle not in namen:
            uit.append({**basis, "fout": f"naam_bevat '{controle}' past niet bij '{r['naam']}'; niets verwijderd"})
        elif r.get("hand_toegevoegd"):
            uit.append({**basis, "fout": "maaltijdregel; gebruik maaltijd_aanpassen. Niets verwijderd"})
        elif r.get("eigen_waarden") or r["status"] == "hand":
            uit.append({**basis, "fout": "regel van Niek zelf (door_niek); niets verwijderd"})
        elif proefrun:
            uit.append({**basis, "verwijderd": False})
        else:
            verwijder_regel(rid)
            log.info("brievenbus: regel %s (%s) van bon %s verwijderd", rid, r["naam"], bon_id)
            uit.append({**basis, "verwijderd": True})
    if any(x.get("verwijderd") for x in uit):
        from .ha_push import trigger_push
        trigger_push()
    return uit


BASIS_MAX = 400


def basis_producten(opdracht: Any) -> Dict[str, Any]:
    """0.5.41: read-only lijst van basisproducten, om ze bij maaltijden op product_id te hergebruiken.
    {"zoek": "wortel", "alle": false}: standaard alleen gecontroleerde basisproducten; zoek = stukje van de naam."""
    opdracht = opdracht if isinstance(opdracht, dict) else {}
    zoek = geheugen.norm_naam(str(opdracht.get("zoek") or ""))
    alle = bool(opdracht.get("alle"))
    lijst = []
    for p in sorted(geheugen.alle_basis(), key=lambda b: (b["naam_norm"], b["id"])):
        if not alle and not geheugen._is_gecontroleerd(p):
            continue
        if zoek and zoek not in p["naam_norm"] and zoek not in str(p.get("subcategorie") or "").lower():
            continue
        lijst.append({"id": p["id"], "naam": p["naam"], "categorie": p["categorie"], "subcategorie": p["subcategorie"],
                      "soort": p["soort"], "bron": p["bron"], "kcal": p["kcal"], "keer_gegeten": p["keer_gegeten"]})
    return {"aantal": len(lijst), "producten": lijst[:BASIS_MAX], "afgekapt": len(lijst) > BASIS_MAX}


MAALTIJD_DAGEN = 14


def bonnen_controleren() -> List[Dict[str, Any]]:
    """Boodschappenbonnen van de laatste 21 dagen die Antigravity nog niet tegen de bonfoto heeft gelegd.
    Bonnen waar de regels niet optellen tot het totaal (verschil) staan bovenaan."""
    grens = (date.today() - timedelta(days=21)).isoformat()
    uit: List[Dict[str, Any]] = []
    with get_conn() as conn:
        bonnen = conn.execute(
            "SELECT id, winkel, datum, totaal, upload_pad, extra_json FROM bonnen "
            "WHERE soort != 'maaltijd' AND status = 'klaar' AND datum >= ? ORDER BY datum, id", (grens,)
        ).fetchall()
        for b in bonnen:
            extra = _maaltijd_extra(b)
            if extra.get("antigravity_bon"):
                continue
            regels = [dict(r) for r in conn.execute(
                "SELECT id AS regel_id, naam, bonnaam, aantal, gewicht_g, prijs, status FROM regels WHERE bon_id = ? ORDER BY id",
                (b["id"],))]
            uit.append({
                "bon_id": b["id"], "winkel": b["winkel"], "datum": b["datum"], "totaal_volgens_app": b["totaal"],
                "som_regels": extra.get("som_regels"), "verschil": extra.get("verschil"),
                "foto_bewaard": bool(b["upload_pad"] and os.path.isfile(b["upload_pad"])),
                "regels": regels,
                "niet_meegeteld": [{k: x.get(k) for k in ("naam", "bedrag", "reden")} for x in (extra.get("niet_meegeteld") or [])],
            })
    uit.sort(key=lambda x: (0 if (x["verschil"] or 0) > 0.10 else 1, x["datum"]))
    return uit


def bon_gecontroleerd(opdracht: Dict[str, Any]) -> Dict[str, Any]:
    """Antigravity heeft de bon tegen de foto gelegd (en ontbrekende producten toegevoegd met bonregel_toevoegen).
    Optioneel het juiste totaal (incl. btw). Daarna staat de bon niet meer op de lijst."""
    bon_id = int(opdracht.get("bon_id") or 0)
    with get_conn() as conn:
        b = conn.execute("SELECT id, totaal, extra_json, soort FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
        if not b or b["soort"] == "maaltijd":
            raise ValueError(f"bon {bon_id} bestaat niet of is een maaltijd")
        extra = _maaltijd_extra(b)
        totaal = b["totaal"]
        if opdracht.get("totaal") not in (None, ""):
            totaal = round(float(opdracht["totaal"]), 2)
        # optioneel winkel en datum rechtzetten (bijv. een cadeau zonder kassabon: winkel "Cadeau")
        if str(opdracht.get("winkel") or "").strip():
            conn.execute("UPDATE bonnen SET winkel = ? WHERE id = ?", (str(opdracht["winkel"]).strip()[:60], bon_id))
        if re.match(r"^\d{4}-\d{2}-\d{2}$", str(opdracht.get("datum") or "")):
            conn.execute("UPDATE bonnen SET datum = ? WHERE id = ?", (str(opdracht["datum"]), bon_id))
        extra["antigravity_bon"] = {"datum": datetime.now().isoformat(timespec="seconds"),
                                    "opmerking": str(opdracht.get("opmerking") or "")[:300],
                                    "oud_totaal": b["totaal"]}
        conn.execute("UPDATE bonnen SET totaal = ?, nakijken = 0, extra_json = ? WHERE id = ?",
                     (totaal, json.dumps(extra, ensure_ascii=False), bon_id))
    return {"bon_id": bon_id, "totaal": totaal, "gecontroleerd": True}


def _maaltijd_extra(b: Any) -> Dict[str, Any]:
    try:
        return json.loads(b["extra_json"] or "{}")
    except Exception:
        return {}


def _maaltijd_fotos(extra: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Bewaarde foto's van een maaltijd (alleen bestanden in de fotomap van de app)."""
    uit = []
    for f in extra.get("fotos") or []:
        pad = str(f.get("pad") or "")
        if pad and os.path.isfile(pad) and os.path.dirname(os.path.abspath(pad)) == os.path.abspath(FOTOS_DIR):
            uit.append({"soort": f.get("soort") or "Eten", "pad": pad})
    return uit


def maaltijden_lijst() -> List[Dict[str, Any]]:
    """Maaltijden en snacks met een oranje schatting (of niets herkend, laatste 14 dagen) die Antigravity
    nog niet heeft nagekeken. Regels die Niek zelf invulde (door_niek) blijven altijd staan."""
    grens = (date.today() - timedelta(days=MAALTIJD_DAGEN)).isoformat()
    with get_conn() as conn:
        bonnen = conn.execute(
            "SELECT * FROM bonnen WHERE soort = 'maaltijd' AND status IN ('klaar', 'fout') ORDER BY datum, id").fetchall()
        uit = []
        for b in bonnen:
            extra = _maaltijd_extra(b)
            if extra.get("antigravity"):
                continue
            regels = [dict(r) for r in conn.execute(
                "SELECT r.id AS regel_id, r.naam, r.gewicht_g, r.kcal AS kcal_per_100g, r.status, r.reden, r.product_id, "
                "r.eigen_waarden, p.naam AS product FROM regels r LEFT JOIN producten p ON p.id = r.product_id "
                "WHERE r.bon_id = ? ORDER BY r.id", (b["id"],))]
            for r in regels:
                r["door_niek"] = bool(r["eigen_waarden"] or r["status"] == "hand")
            oranje = any(r["status"] == "gok" and not r["door_niek"] for r in regels)
            if b["status"] == "klaar" and not oranje:
                continue
            if (b["datum"] or "") < grens and not oranje:
                continue  # oude "niets herkend" zonder regels: laten rusten
            for r in regels:
                r.pop("eigen_waarden", None)
                r["kcal_totaal"] = round(float(r["kcal_per_100g"] or 0) * float(r["gewicht_g"] or 0) / 100.0)
            uit.append({"bon_id": b["id"], "datum": b["datum"], "tekst": str(extra.get("tekst") or ""),
                        "portie_pct": extra.get("portie", 100), "fotos": [f["soort"] for f in _maaltijd_fotos(extra)],
                        "melding": b["fout"] or "", "regels": regels,
                        "kcal_totaal": sum(r["kcal_totaal"] for r in regels)})
    return uit


def maaltijdfoto(opdracht: Dict[str, Any]) -> Dict[str, Any]:
    bon_id = int(opdracht.get("bon_id") or 0)
    with get_conn() as conn:
        b = conn.execute("SELECT * FROM bonnen WHERE id = ? AND soort = 'maaltijd'", (bon_id,)).fetchone()
    if not b:
        return {"bon_id": bon_id, "fout": "geen maaltijd met dit bon_id"}
    fotos = _maaltijd_fotos(_maaltijd_extra(b))
    if not fotos:
        return {"bon_id": bon_id, "fout": "geen foto (meer) bewaard"}
    os.makedirs(os.path.join(MAP, "bonfotos"), exist_ok=True)
    paden = []
    for i, f in enumerate(fotos, 1):
        doel = os.path.join(MAP, "bonfotos", f"maaltijd_{bon_id}_{i}{os.path.splitext(f['pad'])[1].lower()}")
        shutil.copyfile(f["pad"], doel)
        paden.append({"bestand": os.path.relpath(doel, MAP), "soort": f["soort"]})
    return {"bon_id": bon_id, "fotos": paden}


def _getal_of_none(v: Any) -> Any:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def maaltijd_aanpassen(items: List[Any]) -> List[Dict[str, Any]]:
    """Antigravity vervangt de onderdelen van een geschatte maaltijd door de juiste producten met gram.

    Per maaltijd: {"bon_id", "tekst_bevat", "vervang_regel_ids": [..] (optioneel), "onderdelen": [{"naam", "gram",
    "product_id" | "nieuw_product": {..}}], "zeker": true/false, "toelichting": ".."}. Zeker -> groen, anders oranje.
    Zonder vervang_regel_ids worden alle regels vervangen behalve die Niek zelf invulde; die blijven altijd staan.
    """
    uit: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        bon_id = int(it.get("bon_id") or 0)
        with get_conn() as conn:
            b = conn.execute("SELECT * FROM bonnen WHERE id = ? AND soort = 'maaltijd'", (bon_id,)).fetchone()
            oude = [dict(r) for r in conn.execute("SELECT * FROM regels WHERE bon_id = ?", (bon_id,))] if b else []
        if not b:
            uit.append({"bon_id": bon_id, "fout": "geen maaltijd met dit bon_id"})
            continue
        extra = _maaltijd_extra(b)
        tekst = str(extra.get("tekst") or "")
        controle = str(it.get("tekst_bevat") or "").strip().lower()
        if tekst and (not controle or controle not in tekst.lower()):
            uit.append({"bon_id": bon_id, "fout": "tekst_bevat ontbreekt of komt niet voor in de tekst van de maaltijd"})
            continue
        van_niek = [r for r in oude if r.get("eigen_waarden") or r["status"] == "hand"]
        ids = it.get("vervang_regel_ids")
        if isinstance(ids, list) and ids:
            ids = {int(x) for x in ids}
            if not ids <= {r["id"] for r in oude}:
                uit.append({"bon_id": bon_id, "fout": "vervang_regel_ids hoort niet (allemaal) bij deze maaltijd"})
                continue
            # regels van Niek alleen met zijn uitdrukkelijke akkoord, en alleen de regels die genoemd worden
            if ids & {r["id"] for r in van_niek} and not it.get("niek_akkoord"):
                uit.append({"bon_id": bon_id, "fout": "regels die Niek zelf invulde worden niet vervangen "
                                                      "(alleen met \"niek_akkoord\": true als Niek dat zelf vroeg)"})
                continue
            weg = [r for r in oude if r["id"] in ids]
        else:
            weg = [r for r in oude if r not in van_niek]
        onderdelen = [o for o in (it.get("onderdelen") or []) if isinstance(o, dict)]
        if not onderdelen:
            uit.append({"bon_id": bon_id, "fout": "geen onderdelen"})
            continue
        zeker = bool(it.get("zeker", True))
        toelichting = " ".join(str(it.get("toelichting") or "").split())[:200]
        nieuw: List[Dict[str, Any]] = []
        meldingen: List[str] = []
        fout = ""
        for o in onderdelen:
            naam = " ".join(str(o.get("naam") or "").split())
            gram = _getal_of_none(o.get("gram"))
            if not naam or gram is None or not 0 < gram <= 3000:
                fout = f"onderdeel '{naam}': naam en gram (1-3000) zijn verplicht"
                break
            p = None
            if o.get("product_id"):
                p = geheugen.product(int(o["product_id"]))
                if not p:
                    fout = f"product {o['product_id']} bestaat niet"
                    break
            elif isinstance(o.get("nieuw_product"), dict):
                np_ = o["nieuw_product"]
                macro = {k: _getal_of_none(np_.get(k)) for k in geheugen.MACRO_KEYS}
                if any(v is None or v < 0 for v in macro.values()) or macro["kcal"] > 900:
                    fout = f"nieuw_product '{naam}': alle 8 voedingswaarden per 100 g zijn verplicht"
                    break
                cat = categorie_norm(np_.get("categorie"), "Maaltijd")
                pnaam = " ".join(str(np_.get("naam") or naam).split())
                p = geheugen.maak_basis(pnaam, cat, macro, "antigravity",
                                        soort="gerecht" if cat in ("Maaltijd", "Snack") else "product", ai_door="antigravity")
                extra_np, m = _extra_velden(np_, met_ean=True)
                meldingen += [f"{pnaam}: {x}" for x in m]
                velden: Dict[str, Any] = {**macro, **extra_np}
                geheugen.werk_bij(p["id"], velden, "antigravity", str(np_.get("bron_url") or ""))
                p = geheugen.product(p["id"]) or p
            else:
                fout = f"onderdeel '{naam}': product_id of nieuw_product is verplicht"
                break
            nieuw.append({"p": p, "naam": naam, "gram": round(float(gram), 1)})
        if fout:
            uit.append({"bon_id": bon_id, "fout": fout})
            continue
        portie = float(extra.get("portie") or 100.0)
        foto = next((r["foto_pad"] for r in oude if r.get("foto_pad")), "")
        blijft = [r for r in oude if r not in weg]
        status = "ok" if zeker else "gok"
        reden = toelichting if zeker else f"Antigravity twijfelt: {toelichting or 'portie onzeker'}"
        with get_conn() as conn:
            conn.executemany("DELETE FROM regels WHERE id = ?", [(r["id"],) for r in weg])
            for n in nieuw:
                p = n["p"]
                conn.execute(
                    f"""INSERT INTO regels (bon_id, naam, aantal, gewicht_g, prijs, categorie,
                           {', '.join(geheugen.MACRO_KEYS)}, voedingsbron, status, reden, deel_pct, dagen,
                           hand_toegevoegd, ean, foto_pad, product_id, herkomst)
                        VALUES (?, ?, 1, ?, 0, ?, {', '.join('?' for _ in geheugen.MACRO_KEYS)}, ?, ?, ?, ?, 1, 1, ?, ?, ?, 'antigravity')""",
                    (bon_id, n["naam"], n["gram"], categorie_norm(p.get("categorie"), "Maaltijd"),
                     *[float(p.get(k) or 0) for k in geheugen.MACRO_KEYS],
                     geheugen.BRON_LABEL.get(p.get("bron") or "", "antigravity"), status, reden, portie,
                     p.get("ean") or "", foto, p["id"]),
                )
            extra["antigravity"] = {"datum": date.today().isoformat(), "zeker": zeker, "toelichting": toelichting,
                                    "oude_regels": [{"naam": r["naam"], "gewicht_g": r["gewicht_g"], "kcal": r["kcal"]} for r in weg]}
            conn.execute("UPDATE bonnen SET status = 'klaar', fout = '', nakijken = 0, extra_json = ? WHERE id = ?",
                         (json.dumps(extra), bon_id))
        if tekst and not blijft:
            # volgende keer dezelfde omschrijving: deze onderdelen (na 2x wordt het een vaste maaltijd)
            geheugen.registreer_combinatie(tekst, [{"product_id": n["p"]["id"], "gram": n["gram"]} for n in nieuw])
        kcal = round(sum(float(n["p"].get("kcal") or 0) * n["gram"] / 100.0 for n in nieuw))
        uit.append({"bon_id": bon_id, "status": status, "kcal_vervangen": kcal, "vervangen_regels": [r["id"] for r in weg],
                    "blijven_staan": [r["id"] for r in blijft],
                    "onderdelen": [{"naam": n["naam"], "gram": n["gram"], "product_id": n["p"]["id"]} for n in nieuw],
                    **({"meldingen": meldingen} if meldingen else {})})
    return uit


def _verwerk_antwoord(data: Dict[str, Any]) -> Dict[str, Any]:
    speciaal: Dict[str, Any] = {}
    if isinstance(data.get("bon_regels"), dict):
        bid = int(data["bon_regels"].get("bon_id") or 0)
        with get_conn() as conn:
            speciaal["bon_regels"] = [dict(r) for r in conn.execute(
                "SELECT r.id AS regel_id, r.naam, r.bonnaam, r.aantal, r.gewicht_g, r.prijs, r.kcal, r.status, r.reden, "
                "r.product_id, p.naam AS product, p.gewicht_g AS product_gewicht_per_stuk_g, p.bron AS product_bron "
                "FROM regels r LEFT JOIN producten p ON p.id = r.product_id WHERE r.bon_id = ? ORDER BY r.id", (bid,))]
    if isinstance(data.get("regels_aanpassen"), list):
        speciaal["regels_aanpassen"] = regels_aanpassen(data["regels_aanpassen"])
    if isinstance(data.get("geen_voeding"), dict):
        speciaal["geen_voeding"] = geen_voeding(data["geen_voeding"])
    if isinstance(data.get("bonregel_toevoegen"), dict):
        speciaal["bonregel_toevoegen"] = bonregel_toevoegen(data["bonregel_toevoegen"])
    if isinstance(data.get("bon_gecontroleerd"), dict):
        speciaal["bon_gecontroleerd"] = bon_gecontroleerd(data["bon_gecontroleerd"])
    if isinstance(data.get("maaltijdfoto"), dict):
        speciaal["maaltijdfoto"] = maaltijdfoto(data["maaltijdfoto"])
    if isinstance(data.get("maaltijd_aanpassen"), list):
        speciaal["maaltijd_aanpassen"] = maaltijd_aanpassen(data["maaltijd_aanpassen"])
    if "regels_categorie_gelijk" in data:
        speciaal["regels_categorie_gelijk"] = regels_categorie_gelijk(data["regels_categorie_gelijk"])  # 0.5.41
    if "regels_verwijderen" in data:
        speciaal["regels_verwijderen"] = regels_verwijderen(data["regels_verwijderen"])  # 0.5.42
    if "basis_producten" in data:
        speciaal["basis_producten"] = basis_producten(data["basis_producten"])
    if "analyse_vragen" in data:
        # 0.5.40: gerichte vragen van de wekelijkse analyse voor Home-Hub
        speciaal["analyse_vragen"] = analyse_vragen.stel(data["analyse_vragen"])
    if "analyse_antwoorden_verwerkt" in data:
        speciaal["analyse_antwoorden_verwerkt"] = analyse_vragen.markeer_verwerkt(data["analyse_antwoorden_verwerkt"])
    if isinstance(data.get("analyse"), dict):
        # 0.5.38: analyse.json nu opnieuw schrijven (bijv. na correcties in dezelfde ronde)
        analyse.schrijf(MAP, _schrijf_atomisch)
        speciaal["analyse"] = {"geschreven": analyse.BESTAND}
    if speciaal and "producten" not in data and "blauwe_regels_0511" not in data:
        return speciaal
    if isinstance(data.get("blauwe_regels_0511"), dict):
        return {"blauwe_regels_0511": blauwe_regels_0511(bool(data["blauwe_regels_0511"].get("uitvoeren")))}
    if isinstance(data.get("herstel_blauwe_regels"), dict):
        return {"herstel_blauwe_regels": herstel_blauwe_regels(bool(data["herstel_blauwe_regels"].get("uitvoeren")))}
    items = data.get("producten")
    if not isinstance(items, list):
        raise ValueError("'producten' ontbreekt of is geen lijst")
    uit: Dict[str, Any] = {"bijgewerkt": [], "vraag_genoteerd": [], "bonfoto": [], "overgeslagen": []}
    bijwerken = []
    for it in items:
        if not isinstance(it, dict):
            continue
        actie = str(it.get("actie") or "bijwerken")
        pid = int(it.get("id") or 0)
        if actie == "bonfoto":
            bon_id = int(it.get("bon_id") or 0)
            with get_conn() as conn:
                b = conn.execute("SELECT upload_pad FROM bonnen WHERE id = ?", (bon_id,)).fetchone()
            pad = b["upload_pad"] if b else ""
            if pad and os.path.isfile(pad) and os.path.dirname(os.path.abspath(pad)) == os.path.abspath(UPLOADS_DIR):
                os.makedirs(os.path.join(MAP, "bonfotos"), exist_ok=True)
                doel = os.path.join(MAP, "bonfotos", f"bon_{bon_id}{os.path.splitext(pad)[1].lower()}")
                shutil.copyfile(pad, doel)
                uit["bonfoto"].append(os.path.relpath(doel, MAP))
            else:
                uit["overgeslagen"].append({"bon_id": bon_id, "reden": "geen bonfoto (meer) bewaard"})
            continue
        if not geheugen.product(pid):
            uit["overgeslagen"].append({"id": pid, "reden": "product bestaat niet"})
            continue
        if actie == "vraag":
            with get_conn() as conn:
                conn.execute("INSERT OR REPLACE INTO controle_vragen (product_id, vraag, datum) VALUES (?, ?, ?)",
                             (pid, str(it.get("vraag") or "")[:500], date.today().isoformat()))
            uit["vraag_genoteerd"].append(pid)
        elif actie == "bijwerken":
            if not isinstance(it.get("velden"), dict) or not it["velden"]:
                uit["overgeslagen"].append({"id": pid, "reden": "geen velden"})
                continue
            _, genegeerd = geheugen.schoon_metavelden(it["velden"])
            if genegeerd:
                uit.setdefault("genegeerd", []).append({"id": pid, "velden": genegeerd})
            bijwerken.append({"id": pid, "velden": it["velden"], "bron_url": str(it.get("bron_url") or ""),
                              "regels_bijwerken": bool(it.get("regels_bijwerken", True))})
            uit["bijgewerkt"].append(pid)
        else:
            uit["overgeslagen"].append({"id": pid, "reden": f"onbekende actie '{actie}'"})
    if bijwerken:
        uit["import"] = geheugen.controle_import(bijwerken)
        with get_conn() as conn:
            conn.executemany("DELETE FROM controle_vragen WHERE product_id = ?", [(b["id"],) for b in bijwerken])
        # Antigravity heeft het hele product nagekeken: ook de overige NUC-gokken (categorie, merk ...) gelden als gecontroleerd
        for b in bijwerken:
            p = geheugen.product(b["id"])
            if p and "nuc" in p["ai_velden"].values():
                ai = {k: ("antigravity" if v == "nuc" else v) for k, v in p["ai_velden"].items()}
                with get_conn() as conn:
                    conn.execute("UPDATE producten SET ai_velden = ? WHERE id = ?", (json.dumps(ai), b["id"]))
    return uit


def ronde() -> None:
    if not os.path.isdir(os.path.dirname(MAP)) and not os.path.isdir(MAP):
        return
    os.makedirs(MAP, exist_ok=True)
    for sub in ("verwerkt", "fout"):
        os.makedirs(os.path.join(MAP, sub), exist_ok=True)
    for fn in sorted(os.listdir(MAP)):
        if not (fn.startswith("antwoord") and fn.endswith(".json")):
            continue
        pad = os.path.join(MAP, fn)
        try:
            with open(pad, encoding="utf-8") as f:
                data = json.load(f)
            res = _verwerk_antwoord(data)
            res["verwerkt_op"] = datetime.now().isoformat(timespec="seconds")
            shutil.move(pad, os.path.join(MAP, "verwerkt", fn))
            _schrijf_atomisch(os.path.join(MAP, "verwerkt", fn[:-5] + ".resultaat.json"), res)
            log.info("Antwoord %s verwerkt: %s", fn, {k: v for k, v in res.items() if k != "import"})
        except Exception as e:  # kapot of half geschreven bestand: apart zetten met de fout erbij
            if time.time() - os.path.getmtime(pad) < 10:
                continue  # wordt misschien nog geschreven
            shutil.move(pad, os.path.join(MAP, "fout", fn))
            _schrijf_atomisch(os.path.join(MAP, "fout", fn[:-5] + ".fout.json"), {"fout": str(e)[:300]})
            log.warning("Antwoord %s afgekeurd: %s", fn, e)
    blauw_naar_groen_eenmalig()
    sync_gecontroleerde_regels()
    _schrijf_atomisch(os.path.join(MAP, "te_controleren.json"), maak_lijst())
    try:
        # 0.5.38: bij de eerste ronde na het opstarten en daarna één keer per dag
        if analyse.schrijf_indien_nodig(MAP, _schrijf_atomisch):
            log.info("analyse.json geschreven")
    except Exception as e:  # de analyse mag de brievenbus nooit stilleggen
        log.warning("analyse.json niet geschreven: %s", e)


def _lus() -> None:
    while True:
        try:
            ronde()
        except Exception as e:
            log.warning("Brievenbus: %s", e)
        time.sleep(INTERVAL_SEC)


def start() -> None:
    global _GESTART
    if _GESTART:
        return
    _GESTART = True
    threading.Thread(target=_lus, daemon=True).start()
