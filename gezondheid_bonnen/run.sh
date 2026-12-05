#!/bin/sh
set -e
mkdir -p /data/uploads

# Eenmalige overstap van de lokale app: database en uploads overnemen uit /share (alleen als /data nog leeg is).
MIG=/share/gezondheid/migratie
if [ ! -f /data/bonnen.db ] && [ -f "$MIG/bonnen.db" ]; then
  echo "[bonnen] Overstap: database overnemen uit $MIG"
  cp "$MIG/bonnen.db" /data/bonnen.db
  if [ -d "$MIG/uploads" ]; then cp -r "$MIG/uploads/." /data/uploads/; fi
  touch /data/.overgenomen_uit_share
fi

exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8099
