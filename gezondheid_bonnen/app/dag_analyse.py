"""Kleine dagelijkse analyse voor JARVIS in de Home-Hub-app (GET /deel/dag_analyse).

Eén keer per kalenderdag gemaakt en bewaard als instelling dag_analyse_<datum>; opnieuw opvragen geeft dezelfde
analyse terug en kost geen nieuwe vragen. Wel vallen vragen weg die intussen beantwoord, gesnoozed of overgeslagen zijn.
Analyses ouder dan BEWAAR_DAGEN dagen worden opgeruimd.
"""
import json
from datetime import date, timedelta
from typing import Any, Dict, List

from . import analyse_vragen, voorraadvragen
from .db import get_conn, get_instelling, set_instelling
from .duur import _inname_voor_dag, _laad_regels_met_bon, voorraad

BEWAAR_DAGEN = 7
SLEUTEL = "dag_analyse_"
MARGE = 0.10  # binnen 10 % van het weekgemiddelde heet "rond je gemiddelde"


def _sleutel(d: date) -> str:
    return f"{SLEUTEL}{d.isoformat()}"


def _ruim_op(vandaag: date) -> None:
    grens = _sleutel(vandaag - timedelta(days=BEWAAR_DAGEN))
    with get_conn() as conn:
        conn.execute("DELETE FROM instellingen WHERE sleutel LIKE ? AND sleutel < ?", (SLEUTEL + "%", grens))


def voor_dag(vandaag: date) -> Dict[str, Any]:
    _ruim_op(vandaag)
    bewaard = get_instelling(_sleutel(vandaag), "")
    if bewaard:
        analyse = json.loads(bewaard)
    else:
        analyse = maak(vandaag)
        set_instelling(_sleutel(vandaag), json.dumps(analyse))
    alle = voorraadvragen.antwoorden()
    analyse["vragen"] = [v for v in analyse.get("vragen", []) if not voorraadvragen.geblokkeerd(v["regel_id"], vandaag, alle)]
    # 0.5.40: vragen van de wekelijkse analyse, altijd actueel (niet uit de bewaarde dag-analyse)
    analyse["analyse_vragen"] = analyse_vragen.open_vragen(vandaag)
    return analyse


def _gelogd_vandaag(vandaag: date) -> int:
    """Bonnen en maaltijden met de datum van vandaag (ook als ze nog worden verwerkt)."""
    with get_conn() as conn:
        r = conn.execute("SELECT COUNT(*) AS n FROM bonnen WHERE datum = ? AND status != 'fout'", (vandaag.isoformat(),)).fetchone()
    return int(r["n"] or 0)


def _vergelijk(waarde: float, gemiddelde: float) -> str:
    if gemiddelde <= 0:
        return ""
    if waarde > gemiddelde * (1 + MARGE):
        return "boven"
    if waarde < gemiddelde * (1 - MARGE):
        return "onder"
    return "rond"


def _namen(lijst: List[str]) -> str:
    return lijst[0] if len(lijst) == 1 else ", ".join(lijst[:-1]) + " en " + lijst[-1]


def maak(vandaag: date) -> Dict[str, Any]:
    rijen, duren, deel = _laad_regels_met_bon()
    vandaag_in = _inname_voor_dag(vandaag, rijen, duren, deel)
    gisteren_in = _inname_voor_dag(vandaag - timedelta(days=1), rijen, duren, deel)
    week = [_inname_voor_dag(vandaag - timedelta(days=i), rijen, duren, deel) for i in range(1, 8)]
    gem_kcal = sum(d["kcal"] for d in week) / 7
    gem_eiwit = sum(d["eiwit"] for d in week) / 7
    gelogd = _gelogd_vandaag(vandaag)
    vragen = voorraadvragen.kies(vandaag, rijen, duren, standaard_deel=deel)
    # 0.5.44: per productgroep naar de verste einddatum, zodat een oude pot naast een nieuwe niet "bijna op" is
    bijna_op = [p["naam"] for p in voorraad(vandaag, rijen, duren, deel)["producten"]
                if p.get("groep_dagen_over", p["dagen_over"]) <= 1 and not p.get("ingevroren")][:3]

    zinnen: List[str] = []
    kcal, eiwit = round(vandaag_in["kcal"]), round(vandaag_in["eiwit"])
    stand = _vergelijk(vandaag_in["kcal"], gem_kcal)
    if gelogd == 0:
        zin = "Vandaag heb je nog niets gelogd"
        if kcal > 0:
            zin += f"; op basis van je boodschappen kom je op ongeveer {kcal} kcal en {eiwit} g eiwit"
        zinnen.append(zin + ".")
    elif stand:
        zinnen.append(f"Vandaag sta je op ongeveer {kcal} kcal en {eiwit} g eiwit, {stand} je weekgemiddelde "
                      f"van {round(gem_kcal)} kcal en {round(gem_eiwit)} g eiwit.")
    else:
        zinnen.append(f"Vandaag sta je op ongeveer {kcal} kcal en {eiwit} g eiwit.")
    if gisteren_in["kcal"] > 0:
        zinnen.append(f"Gisteren was het {round(gisteren_in['kcal'])} kcal en {round(gisteren_in['eiwit'])} g eiwit.")
    if bijna_op:
        zinnen.append(f"Bijna op volgens de planning: {_namen(bijna_op)}.")
    elif vragen:
        zinnen.append("Ik heb nog een korte vraag over je voorraad.")
    elif not rijen:
        zinnen = ["Er staan nog geen boodschappen of maaltijden in de app, dus er valt nog niets te vergelijken."]

    return {
        "datum": vandaag.isoformat(),
        "samenvatting": " ".join(zinnen[:3]),
        "vragen": vragen,
        "cijfers": {
            "kcal_vandaag": kcal, "eiwit_vandaag": eiwit,
            "kcal_gisteren": round(gisteren_in["kcal"]), "eiwit_gisteren": round(gisteren_in["eiwit"]),
            "kcal_gemiddeld_7d": round(gem_kcal), "eiwit_gemiddeld_7d": round(gem_eiwit),
            "gelogd_vandaag": gelogd,
        },
    }
