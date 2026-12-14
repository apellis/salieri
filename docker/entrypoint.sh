#!/bin/sh
# First start: fetch the instrument samples (SHA256-verified) into the samples volume.
# On older volumes, install the new bank without re-fetching the existing libraries.
set -e
cd /app
if [ ! -f assets/samples/.fetched-ok ]; then
  echo "salieri: fetching instrument samples (first start only)..."
  uv run --no-sync python scripts/fetch_samples.py
  touch assets/samples/.fetched-ok
elif [ ! -f assets/samples/musescore-general/MuseScore_General.sf3 ]; then
  echo "salieri: fetching expanded instrument samples..."
  uv run --no-sync python scripts/fetch_samples.py --soundfont-only
fi
exec "$@"
