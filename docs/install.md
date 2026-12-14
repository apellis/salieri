# Installing Salieri (self-hosted)

Salieri runs on your own machine, with your own OpenAI or Anthropic API key. Nobody
else's server is involved. Plan and rationale: `docs/self-hosted.md`.

## If you're an agent installing this for someone

Follow the numbered steps exactly; verify after each one and stop at the first failure
with the failing output. Never ask the user to paste an API key to you or into a
terminal — the key is entered by the user, in the browser, at the end. Do not use
`sudo`. Do not change the port bindings to anything but loopback unless the user
explicitly asks for home-Wi-Fi access and has read that section below.

## Docker install (recommended)

You need: a working Docker with Compose, ~2 GB free disk, and network for the first
build and sample download.

- **Docker Desktop** (Mac/Windows/Linux): includes Compose; nothing else to do.
- **Colima on macOS** (instead of Docker Desktop):
  `brew install colima docker docker-compose`, then link the Compose plugin once:
  `mkdir -p ~/.docker/cli-plugins && ln -sfn $(brew --prefix)/opt/docker-compose/bin/docker-compose ~/.docker/cli-plugins/docker-compose`,
  then `colima start`. The installer detects either `docker compose` or the standalone
  `docker-compose`, and starts Colima for you if the daemon isn't up yet.
- **Linux**: Docker Engine + the Compose plugin, daemon running.

1. Get the code and enter it:
   `git clone https://github.com/apellis/salieri.git && cd salieri`
   (Or download a release archive and unzip it.)
2. Run the installer: `scripts/install.sh`
   It builds the image and prepares `.env`, then stops — it does **not** start the
   server. Its last output tells you how to start and stop Salieri.
3. Start it: `docker compose up -d`. (Colima without the Compose plugin linked:
   `docker-compose up -d` — see the Colima note above. The installer detects either
   form and prints the one that works on your machine.) First start downloads
   the instrument samples (~160 MiB installed); this takes a few minutes. Stop it any time with
   `docker compose down` (or `docker-compose down`).
4. Verify a running install: `docker compose exec salieri uv run --no-sync salieri-doctor`
   Expect every line to start with `PASS` (one `WARN` about the Claude CLI is fine if
   the user will use an OpenAI key). If anything says `FAIL`, stop and fix that line;
   each one says how.
5. Open http://127.0.0.1:8790 in the browser.
6. **The user, not the agent:** go to Settings and paste their own provider API key
   (OpenAI for voice + composer, or Anthropic for composer only). Ask for a phrase or
   chord idea and confirm you can hear the result.

Your data (sessions, pieces, settings) lives in the `salieri-data` volume and survives
stops, restarts, and updates.

### Installer password (the only option)

`scripts/install.sh` with no arguments installs with **no password**, reachable only
from this computer. `scripts/install.sh --password '<password>'` (at least 8
characters) installs with that access password. Re-running with no arguments removes
a password set earlier. Only a PBKDF2 hash is stored, in `.env`; a forgotten password
can't be recovered — install again with a new one. A password typed on the command
line can remain in your shell history. Changing the password revokes every browser
paired so far; they'll be asked to sign in again.

## Native install (no Docker)

You need Python 3.13+, `uv`, `ffmpeg` on your PATH (for MP3), and the FluidSynth 2.x
runtime (for the expanded instrument bank). Install the two audio dependencies with
`brew install ffmpeg fluid-synth` on macOS or `sudo apt install ffmpeg libfluidsynth3`
on Debian/Ubuntu. That step may need admin rights; the rest doesn't.

The native path runs Salieri (and everything it installs) with your own account's
permissions — no container boundary. Prefer Docker unless you have a reason not to.

```sh
git clone https://github.com/apellis/salieri.git && cd salieri
uv sync
uv run python scripts/fetch_samples.py   # SHA256-verified samples, ~160 MiB installed
uv run salieri-doctor                    # expect PASS lines
uv run salieri-dev                       # serves http://127.0.0.1:8790
```

## Phone on home Wi-Fi (optional)

Desktop-only use needs no password: the default install is reachable only from your
own computer. Sharing it on your home network is the step that needs one.

1. Give the installation a password, if it doesn't have one:
   `scripts/install.sh --password '<password>'`. Then start it with the LAN override:
   `docker compose -f docker-compose.yml -f docker-compose.lan.yml up -d`.
   The app refuses LAN exposure without a password, by design.
   (Natively instead: `uv run salieri-access-hash`, put the printed line in your
   environment, then `SALIERI_HOST=0.0.0.0 uv run salieri-dev`.)
2. On the phone open `http://<computer's LAN address>:8790`
   and enter the access password once. It stays paired for 30 days. This traffic is
   **unencrypted**: the password and the pairing cookie cross your network in the
   clear, so do this only on a home network you trust — never a shared, guest or
   public network.
3. Honest limits: this works only at home, only while the computer is awake. Phone
   **voice** needs HTTPS (browsers block the microphone on plain-HTTP LAN pages);
   setting that up is an advanced step involving a local certificate — the UI works
   without it, voice doesn't. Away-from-home access is bring-your-own tunnel/reverse
   proxy; see `docs/self-hosted.md`.

**Never port-forward this to the internet.** This edition has no account system; the
password gate is for a household network, not the open internet.

## Updating

Back up first: `docker compose exec salieri tar czf /tmp/salieri-backup.tgz -C /app var`
(or just note that the `salieri-data` volume is the thing to snapshot). Then
`git pull && docker compose up -d --build` (Docker) or `git pull && uv sync` (native).
An existing Docker samples volume fetches the expanded instrument bank on its next
start. Natively, install FluidSynth as above and run
`uv run python scripts/fetch_samples.py --soundfont-only` before restarting.
Database migrations are automatic.

## Troubleshooting

- `salieri-doctor` FAIL on ffmpeg → install ffmpeg, or switch to the Docker install.
- FAIL on expanded instruments → install FluidSynth and run `uv run python scripts/fetch_samples.py --soundfont-only`.
- FAIL on samples → rerun `uv run python scripts/fetch_samples.py` (it resumes and
  verifies hashes).
- Service won't start and mentions an access password → you bound a non-loopback
  address without `SALIERI_ACCESS_PASSWORD_HASH`. Set it, or go back to loopback.
- Everything passes but no sound → check the key in Settings first; the doctor verifies
  rendering locally, but composing needs a valid provider key with credit.
- Still stuck → `docker compose logs` (Docker) and include the doctor output when
  asking for help. Neither contains your API key.
