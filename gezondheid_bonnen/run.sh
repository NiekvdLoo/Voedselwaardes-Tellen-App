#!/bin/sh
set -e
mkdir -p /data/uploads
exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8099
