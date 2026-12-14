# Salieri, self-hosted edition — plan and status

Decision (UD, 2026-12-14): ship a self-hosted edition first and shop it around with a
few friends. If it has traction, invest in the hosted, web-facing version
(`docs/hosted-plan.md`). The hosted plan is recorded, not cancelled.

## What it is

Each person runs their own Salieri instance, with their own provider API key, on their
own machine. There is no central service: the author operates nothing, holds nobody's keys or
data, and pays no hosting bill. The instance is the existing app in what the hosted plan
calls `private` mode — one user per instance — packaged so a non-author can install it.

## Access model (UD, 2026-12-14: do not assume Tailscale or any tunnel)

- **Default: same machine.** The server binds loopback; the user works in the desktop
  browser. Voice works (localhost is a secure context).
- **Optional: home LAN.** Binding beyond loopback requires the local access gate below.
  Phone on home Wi-Fi gets the UI; voice on the phone additionally needs HTTPS (secure
  context), which is an advanced, documented step — not promised by default.
- **Away from home:** bring-your-own. One doc page states the requirements (HTTPS in
  front, an auth layer before the app, never expose the raw port) for people who already
  run a tunnel or reverse proxy. We do not pick their tool or walk them through it.

Sync in this edition means: same instance, from any device that can reach it. No offline
sync. Stated on the tin.

## The pieces

1. **Packaging.** Docker image + `docker-compose.yml` is the primary path (it hides the
   Python/ffmpeg/sample dependency mess). A `uv`-based native install is documented as
   the alternative. First run fetches the samples (SHA256-verified,
   `scripts/fetch_samples.py`) and runs `salieri doctor`.
2. **`salieri doctor`.** A smoke check that prints PASS/FAIL per line: Python/deps,
   ffmpeg present, samples installed and verified, Claude Code CLI present (only needed
   for the Anthropic composer), one tiny render to a temp file. Written so a human or an
   agent can act on the output without improvising.
3. **Local access gate (for LAN mode).** A single password the user sets when enabling
   LAN access (PBKDF2-hashed, stored as a hash in `.env`). Not used by the default
   desktop-only install, which is reachable only from the user's own machine; required
   before any LAN exposure, and the app refuses LAN mode without one. Phone pairing
   = entering the same password once; a signed session cookie follows. Login attempts
   are rate-limited. This is a household gate, not an account system.
4. **Install guide, human- and agent-facing.** Deterministic steps with verification
   after each ("run `uv run salieri doctor`, expect these PASS lines"). The provider API
   key is entered by the user in Settings — never pasted to an agent or into chat.
   Install from a pinned release/commit; no `sudo` in the default path.

## Known install hazards found in the code (EC, 2026-12-14)

- `ffmpeg` is required by `salieri/render.py` (MP3 encoding) but is not a declared
  dependency; its fallback path points at a machine-specific location. The Docker image
  ships ffmpeg; native installs are checked by `salieri doctor`.
- The Anthropic composer needs the Claude Code CLI (via `claude-agent-sdk`); OpenAI-key
  users don't. Doctor reports this as a per-provider requirement, not a failure.
- Samples are ~121 MB and the virtualenv is large; first install takes minutes and
  network. Doctor distinguishes "still downloading" from "broken".

## Updates and data

- Update = pull the new image (or `git pull` + `uv sync` natively), restart. SQLite
  migrations must stay automatic and backwards-safe; back up the data volume first
  (one short doc section).
- Uninstall leaves the data volume unless the user deletes it. Say so.

## Out of scope for this edition

Multi-user accounts, Google login, per-user workspaces/jails, egress proxy, VPS
deployment, billing, public exposure of any kind. Those are the hosted plan. Anyone who
exposes a self-hosted instance to the open internet is outside what this edition claims
to make safe, and the install guide says so plainly.

## Status

Building now (2026-12-14). Dev instance behaviour is unchanged; the access gate is off
unless a password is configured or a non-loopback bind is requested.
