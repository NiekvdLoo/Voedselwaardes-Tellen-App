# STATUS — Voedselwaardes-Tellen-App

- **Repo & zichtbaarheid:** `PUBLIC` — Home Assistant-app-repository voor bonnen, voeding, calorieën en macro's.
- **Actuele versie & laatste code-commit vóór dit document:** `0.5.44` (bevestigd in `gezondheid_bonnen/config.yaml`, `gezondheid_bonnen/CHANGELOG.md` en `gezondheid_bonnen/app/main.py`), commit `0f29b1f` (2026-12-31).
- **Bestandsstructuur:**
  - `gezondheid_bonnen/` — de Home Assistant-app (FastAPI backend in `app/`, frontend in `app/static/`, `config.yaml`, `Dockerfile`, `run.sh`, `CHANGELOG.md`) en automatische tests in `tests/`.
  - `repository.yaml` — metadata voor de Home Assistant app-store.
  - `.github/workflows/tests.yml` — draait `pytest` (incl. Playwright/Chromium) bij pushes naar `main` en pull requests.
- **Bekend aandachtspunt:** `gezondheid_bonnen/app/main.py:36` leest `BONNEN_INGRESS_IP` uit een environment variable met een standaard intern netwerkadres als fallback. Controleer bij een volgende code-update of dat standaardadres gewenst blijft of volledig via config/environment variable ingesteld moet worden.
- **Werkwijze:** lees `STATUS.md` eerst bij nieuwe sessies en houd CI groen (`.github/workflows/tests.yml`). Gebruik `[skip ci]` bij pure doc-commits op `main`. Commit nooit `data/`, `uploads/`, `.env`, tokens, privé-IP's, e-mailadressen of `RESULTAAT_*.md`.
