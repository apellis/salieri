#!/bin/sh
# Self-hosted Salieri installer (Docker path). See docs/install.md.
# This prepares everything (image, .env) and stops there: it does NOT start the
# server. The last thing it prints is how to start and stop it.
# - No sudo. Installs nothing system-wide; Docker must already be installed.
# - No password by default: the default install is reachable only from this machine.
#   With --password <password>, the build is configured with that access password.
set -e
cd "$(dirname "$0")/.."

usage() {
  echo "Usage: scripts/install.sh [--password <password>]"
}

PASSWORD=""
case $# in
  0) ;;
  2)
    [ "$1" = "--password" ] || { usage; exit 2; }
    PASSWORD="$2"
    [ "${#PASSWORD}" -ge 8 ] || { echo "access password must be at least 8 characters"; exit 2; }
    ;;
  *) usage; exit 2 ;;
esac

command -v docker >/dev/null 2>&1 || { echo "Docker not found. Install Docker Desktop / Engine first: https://docs.docker.com/get-docker/"; exit 1; }

# Compose comes in two shapes: the v2 plugin (`docker compose`) and the standalone
# binary (`docker-compose`, common with Colima on macOS). Accept either.
if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  echo "Docker Compose not found (tried 'docker compose' and 'docker-compose')."
  echo "  Docker Desktop: update Docker Desktop, it bundles Compose v2."
  echo "  Colima (macOS):  brew install docker docker-compose"
  echo "                   mkdir -p ~/.docker/cli-plugins"
  echo "                   ln -sfn \$(brew --prefix)/opt/docker-compose/bin/docker-compose ~/.docker/cli-plugins/docker-compose"
  echo "                   colima start"
  exit 1
fi

compose() { $COMPOSE "$@"; }

# Daemon reachable? With Colima the usual cause is simply that it isn't started.
if ! docker info >/dev/null 2>&1; then
  if command -v colima >/dev/null 2>&1; then
    echo "Docker daemon not reachable; starting Colima..."
    colima start || { echo "Colima failed to start; try 'colima start' yourself and re-run."; exit 1; }
  else
    echo "Docker daemon not reachable. Start Docker Desktop / the docker service, then re-run."
    exit 1
  fi
fi

echo "Building the Salieri image (first build takes a few minutes)..."
compose build

if [ ! -f .env ]; then
  cp .env.example .env
fi

# Exactly one of the two installer modes, every run: no password, or the given one.
HASH=""
if [ -n "$PASSWORD" ]; then
  HASH=$(docker run --rm --entrypoint python salieri-selfhosted -c \
    "import hashlib,secrets,sys; s=secrets.token_bytes(16); d=hashlib.pbkdf2_hmac('sha256', sys.argv[1].encode(), s, 240000); print(f'pbkdf2_sha256\$240000\${s.hex()}\${d.hex()}')" \
    "$PASSWORD")
fi
grep -v '^SALIERI_ACCESS_PASSWORD_HASH=' .env > .env.tmp || true
# Single quotes matter: unquoted, Compose interpolates the $-delimited hash fields as
# variables and corrupts the hash (found by external review, 2026-12-14).
echo "SALIERI_ACCESS_PASSWORD_HASH='$HASH'" >> .env.tmp
mv .env.tmp .env
chmod 600 .env 2>/dev/null || true

echo
echo "Install complete. Salieri is NOT running yet."
[ -n "$PASSWORD" ] && echo "Access password: set (the one you supplied; only its hash is stored)."
echo
echo "To start Salieri (first start fetches instrument samples, ~160 MiB installed):"
echo "  $COMPOSE up -d"
echo "then open http://127.0.0.1:8790"
echo
echo "To check a running install:  $COMPOSE exec salieri uv run --no-sync salieri-doctor"
echo "To see logs:                  $COMPOSE logs -f"
echo "To stop Salieri:              $COMPOSE down"
echo
echo "Once it's running: open the page, go to Settings, and add YOUR OWN OpenAI or Anthropic API key."
echo "Do not paste that key anywhere else (not into chat, not into this terminal)."
