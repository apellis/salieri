# Salieri: notes for agents

Read `docs/spec.md` (requirements, with provenance tags) and `docs/architecture.md` before changing behaviour.

- Requirements carry tags: UD (the project owner said it), UA (the project owner adopted it), EC (cited external fact), AP (agent proposal, not binding). Never promote an AP to a rule without the owner adopting it.
- Musical judgment belongs to the model. Code computes only exact facts (pitch from string/fret, spelling, bar arithmetic) and renders audio. No rules-based style engines; code never ranks musical options.
- Playability is a judgment, not a gate: code reports facts and blocks only the physically impossible.
- Musical quality is judged by the owner's ears, not by tests. Tests cover exactness and plumbing.
- Web-first: product work happens in the browser; the phone gets the same web UI plus a thin native core.
- The owner's private dev instance is live. How it is run (service manager, proxy, host) is host configuration that lives outside this repository; restart it only when no turn is in flight, never mid-turn. Test in your own sessions and delete them afterwards, so the owner's current session stays theirs.
- Keep process lean: this file, small commits to `master`, no release ceremony.
- Never commit secrets, sample audio, personal data, or private infrastructure details.

## Security invariants

The owner asked for written security invariants (UD, 2026-12-14) and decided that **nothing is web-facing until it meets every invariant below, however few people are meant to use it** (UD, 2026-12-14: there is no lighter "friends only" phase). A change that breaks a rule needs the owner's explicit OK in words, recorded in the PR. If unsure whether a change touches one, assume it does and say so in the PR. Evidence: the security review of 2026-12-14 at master 1cca80a.

Tags follow `docs/spec.md`: **EC** = forced by a risk verified in the code or the SDK (the review cites file:line); **UD** = the owner decided it; **AP** = a design choice proposed by an agent, binding only once the owner adopts it. An AP rule still says what must be protected; until the owner adopts it, an equally strong alternative is allowed if the PR says why.

Items marked **(not yet true)** describe the required state before anything is web-facing. Don't make them less true.

Threat model: every user, and every model (a user can point a provider URL at a server they control), is a potential attacker against every other user, the operator's keys, and the host.

### The composer agent

1. **No built-in agent tools, ever.** (EC) The composer may call only the salieri MCP server and the app tools in `agent_composer.py`. The Claude runner keeps `tools=[]`, `allowed_tools` limited to `mcp__salieri`/`mcp__app`, `strict_mcp_config=True`, `setting_sources=[]` and a throwaway `cwd`; the OpenAI runner gets no tools beyond MCP and app tools. No Bash, file, web, fetch, code-execution, subagent, skill, plugin or hook tools, and no extra MCP servers. No managed Claude Code policy files (`/etc/claude-code/`) on a serving host. Keep a test that asserts the CLI flags, so an SDK upgrade can't re-enable built-ins. (holds today; asserted in `tests/test_security.py::test_claude_runner_options_disable_builtin_tools`)
2. **Tool arguments are hostile input.** (EC) No MCP or app tool may take a filesystem path, URL, host, shell string or SQL; none may start a subprocess with model-controlled arguments or make a network request. Resource reads use fixed folders and `pathlib.Path(name).name`. Any new import format (MusicXML, MIDI, audio upload) is parsed with size limits and safe parsers (no XML entities, no pickle/yaml/eval). (holds today)
3. **Bounded work, decided before allocating.** (EC) The score check bounds expansion (repeat nesting and expanded length) before anything is expanded. Before rendering, predict the allocation from expanded duration, part count and bytes per frame (including reverb FFT padding) and refuse with a plain fact ("too big to render here: needs about N GB, limit M GB") when it exceeds the budget. No fixed musical limit such as a maximum number of minutes. Rendering and engraving run in a memory- and time-limited child process, never in the web server process. **(partially true:** `render_budget_problem` predicts and refuses before allocating; rendering still runs in the web process, not a limited child.)
4. **Minimal environment for agent subprocesses.** (EC) The agent CLI and MCP server get only PATH, a per-turn HOME/`CLAUDE_CONFIG_DIR` temp folder deleted after the turn, the MCP paths and owner, the one provider key for this turn, and the egress proxy settings (`HTTPS_PROXY`, `NO_PROXY`) so provider calls still work. Never the app's full `os.environ`, another provider's key, SSH/GPG/DBus sockets, or a master key. The Claude Agent SDK merges `os.environ` into the CLI's env, so the Claude runner explicitly blanks every non-allowlisted variable and gives it a per-turn HOME/`CLAUDE_CONFIG_DIR` that is deleted after the turn (`runner._claude_env`, with a test). **(partially true:** the OpenAI runner's MCP environment is explicit, but the Claude-side scrub is the implemented half.)
5. **One user's data never reaches another user's model context.** (EC) Piece titles, memory, drafts and history in a prompt come only from the current user. The workspace runs with `owner=<user>`; never adopt workspace pieces across users. **(not yet true:** owner is always `"local"`; `_adopt_workspace_pieces` adopts everything.) Per-user workspace DB files (AP).
6. **Per-user isolation of the MCP and render children.** (AP) Each turn's MCP server and renderer run in a jail (bubblewrap or nsjail) that mounts the code read-only and only that user's workspace and media folders, with no network for the MCP child. A code-execution bug in score parsing, numpy rendering or Verovio then reaches only the attacker's own data. **(not yet true.)**

### Data and HTTP

7. **Every route resolves the current user and checks ownership.** (EC) Every object (session, message, proposal, job, piece, revision, memory, folder, setting, avatar, media file, voice usage) is fetched through a store call that filters by `user_id`. Another user's id returns 404, never 403 or the object. Media is served only after the owning session is checked. Every route gets an isolation test (user B with user A's ids gets 404). **(not yet true:** single hardcoded `USER`.)
8. **Admin and lab routes are admin-only** by a real identity check. (EC) **(not yet true:** `USER in ADMINS` is always true.) The admin is the Google `sub` set in server config at deploy time (AP): never the first account to sign in, never matched by email alone.
9. **Unguessable ids** (full UUID4 or equivalent) for anything a URL can name. (EC) **(not yet true:** 24 random bits.)
10. **State changes need a same-origin, JSON, non-GET request.** (EC) Keep the middleware in `app.py` (Sec-Fetch-Site, Origin, JSON-only). GET handlers never create, change, bill or fetch external URLs. With login cookies: `__Host-` prefix, `HttpOnly; Secure; SameSite=Lax`, server-side session tokens stored hashed and rotated at login. Never trust client-sent identity or `X-Forwarded-*` headers except from the configured proxy. **(not yet true:** `GET /api/sessions/current` creates a session, `GET /api/models` can fetch the base URL, `X-Forwarded-Host` is taken from the client.)
11. **Request and storage limits.** (EC) Reject oversized bodies before parsing; quotas and retention for media, renders and logs; per-user and global caps on concurrent turns and renders.

### Keys and money

12. **No fallback to the operator's keys or accounts.** (EC) For anyone but the admin, the composer, fast lane, classic composer, model-list fetch and voice use the requesting user's own key or refuse with an actionable message. The service user on a serving host has no Claude subscription login. **(not yet true:** env keys are the fallback; voice always uses the server's OpenAI key.)
13. **Key custody is the user's choice, browser-held by default.** (UD: either custody, browser default) A browser-held key lives only in the request and the turn's in-memory arguments. A server-held key is an opt-in the user accepts knowingly, stored encrypted (AP: authenticated encryption bound to user and provider, master key from systemd credentials or a root-owned file, never in the DB or `os.environ`). **(not yet true:** saved keys are plaintext in `secrets`.)
14. **Keys never land in plaintext storage, logs or dumps.** (EC) Not in the jobs table, messages, usage, error text, logs, transcripts, temp files or crash reports. Never log provider request or response bodies or headers. Never return a key to the page (status and last 4 only). Core dumps are off for every Salieri process (`LimitCORE=0`).
15. **Provider URLs come in three tiers.** (AP) Built-in providers for everyone; a curated allowlist of known OpenAI-compatible hosts for everyone; arbitrary URLs admin-only, or for everyone only behind a domain-aware egress proxy that blocks private, loopback, link-local and metadata addresses after resolution. HTTPS only, no redirects, errors that don't reveal reachability. The Settings page warns plainly never to paste an OpenAI or Anthropic key into a third-party base URL. The egress proxy's allowlist is the single place that decides which hosts are reachable: an admin's custom URL works only for a host already added there (AP). **(not yet true:** any URL, `http://` included.)

### The page

16. **All model and user text is escaped** before it reaches the DOM (`esc()` in templates; `textContent` otherwise). (EC) No markdown-to-HTML, `eval`, `new Function`, inline `on*=` handlers, or `javascript:` URLs. Engraved SVG is shown through `<img>`, never inlined. Uploaded images are raster only and served with `nosniff`. (holds today)
17. **No third-party scripts, fonts, analytics or CAPTCHA widgets on the app origin, and a strict CSP on the app shell.** (EC) A future signup challenge (e.g. Turnstile) needs its own decision and must not share the origin that holds keys. Browser-held keys are readable by any script on the origin. **(not yet true:** no CSP on the main page.)

### Deployment

18. **A web-facing instance never runs on a host with other reach.** (EC for the risk: on a typical development host the service user may be able to reach SSH agents, stored tokens, and private networks. AP for the remedy: a separate VPS.) It runs as a dedicated Unix user with systemd hardening (`ProtectHome`, `ProtectSystem=strict`, `PrivateTmp`, `NoNewPrivileges`, `MemoryMax`, `LimitCORE=0`), no route to private networks, and outbound HTTPS through a domain-aware egress proxy or an explicit allowlist (providers, login provider, ACME, DNS, OS updates). The dev instance is never exposed publicly.
19. **Two modes, and web mode fails closed.** (AP) A config setting chooses `private` (the dev instance: one admin, no login round-trip, loopback or a private network only) or `web`. In `web` mode the app refuses to start unless the web invariants are configured: admin `sub` set, master key from a systemd credential, no provider keys in its environment, egress proxy set, running behind the TLS proxy. Tenancy, ownership and agent hygiene code runs in both modes; never add a shortcut that bypasses it in `private` mode. **(not yet true.)**
20. **Backups are encrypted and restorable.** (EC: backups hold personal memory and the secrets table) Off-box backups are encrypted to a key that isn't on the server. The master key has its own backup off the server; a restore test that doesn't recover a server-held key doesn't count. Deleted accounts leave live data at once and backups within the stated retention (30 days, AP).

Dev:

```sh
uv sync
uv run python scripts/fetch_samples.py     # samples (Meta Open Sound, Karoryfer bass + electric, jRhodes3d Rhodes) -> assets/samples/ (SHA256-verified)
uv run pytest
uv run salieri-dev                         # or: uv run uvicorn salieri.app:app --port 8790
# (the owner's dev instance is restarted from host-local tooling outside this repo, never mid-turn)
```
