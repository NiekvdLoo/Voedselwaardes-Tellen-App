# Bonnen en voeding (Home Assistant-app)

Lokale Home Assistant-app die kassabonnen, maaltijden en snacks omzet in calorieën en macro's.
Alles draait op de eigen Home Assistant-server: OCR (Tesseract), een lokaal taalmodel via Ollama
en de NEVO-voedingsdatabank. Alleen bij een barcode wordt Open Food Facts geraadpleegd.

## Installeren
1. Home Assistant → Instellingen → Apps → Store → ⋮ → Repositories.
2. Voeg toe: `https://github.com/NiekvdLoo/Voedselwaardes-Tellen-App`
3. Installeer **Bonnen en voeding**.

## Benodigd op de server
- Ollama-app met `qwen3:4b` en `qwen2.5vl:3b`.
- Het NEVO-bestand (`NEVO2025_v9.0.csv`, te downloaden bij RIVM na het accepteren van de voorwaarden)
  in `/share/gezondheid/nevo/`. Het staat bewust niet in deze repository.

## Privacy
Deze repository bevat alleen code. Bonnen, foto's, de database en voedingsdata blijven op de server
(zie `.gitignore`).
