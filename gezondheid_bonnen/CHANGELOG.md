# Changelog

## 0.3.3
- Eerste versie in de GitHub-repository (code gelijk aan lokale 0.3.2).
- NEVO-bestand niet meer in het image: wordt gelezen uit `/share/gezondheid/nevo/NEVO2025_v9.0.csv`.
- `share:ro` gekoppeld; `startup`/`boot` expliciet.
- Eenmalige overstap: neemt `bonnen.db` en `uploads` over uit `/share/gezondheid/migratie/` als `/data` nog leeg is.
