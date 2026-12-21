"""Welke twijfelregels van een bon of maaltijd zijn het waard om in de Home-Hub-app te vragen ("Klopt / Anders")?

Sinds 0.5.32 alleen ECHTE twijfel met hoge kcal-impact. Routine-twijfel die de wekelijkse controle van Antigravity
toch rechtzet (voorlopige schatting, geschat gewicht of portie, som van de bon) wordt niet gevraagd.
Echte twijfel is bijvoorbeeld: "lijkt op ... klopt dat?", "Open Food Facts: lijkt op", "gelijkwaardig product",
"prijs wijkt af", "kcal/gewicht ongewoon" of "Antigravity twijfelt". Een onbekende nieuwe reden telt als echte twijfel.
"""
from typing import Any, Dict

from .duur import effectief_deel

MIN_KCAL_BON = 1000       # jouw deel van een bonregel
MIN_KCAL_MAALTIJD = 250   # een onderdeel van een maaltijd die je zelf at

ROUTINE_REDENEN = (
    "voorlopig",
    "gewicht geschat",
    "portie geschat",
    "maaltijd geschat",
    "som klopt niet",
    "deel ",
    "mogelijk 2 bonnen",
    "datum geschat",
)


def echte_twijfel(reden: str) -> bool:
    r = (reden or "").strip().lower()
    return bool(r) and not r.startswith(ROUTINE_REDENEN)


def kcal_impact(r: Dict[str, Any], standaard_deel: float) -> float:
    return float(r.get("kcal") or 0) * float(r.get("gewicht_g") or 0) / 100.0 * effectief_deel(r, standaard_deel) / 100.0


def vragen_waard(r: Dict[str, Any], standaard_deel: float) -> bool:
    """True als deze regel in de app als twijfel voorgelegd moet worden."""
    if r.get("status") != "gok" or r.get("uit") or not echte_twijfel(str(r.get("reden") or "")):
        return False
    if effectief_deel(r, standaard_deel) <= 0:
        return False  # 0.5.33: jouw deel 0 % (eet je niet) wordt nooit gevraagd
    drempel = MIN_KCAL_MAALTIJD if r.get("hand_toegevoegd") else MIN_KCAL_BON
    return kcal_impact(r, standaard_deel) >= drempel
