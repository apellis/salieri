#!/bin/sh
# First start: fetch the instrument samples (SHA256-verified) into the samples volume.
# Later starts: skip straight to serving.
set -e
cd /app
if [ ! -f assets/samples/.fetched-ok ]; then
  echo "salieri: fetching instrument samples (first start only, ~121 MB)..."
  uv run --no-sync python scripts/fetch_samples.py
  touch assets/samples/.fetched-ok
fi
exec "$@"
