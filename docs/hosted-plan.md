# Salieri, hosted edition — plan (deferred, not cancelled)

Decision (UD, 2026-12-14): build the self-hosted edition first (`docs/self-hosted.md`).
Invest in this hosted, web-facing version **if the self-hosted edition has traction**.
Until then this file is the record of the plan, so the work is not re-derived later.

## Shape in one paragraph

A central service the operator runs: Google sign-in with an invite/allowlist (later open
signup), each user bringing their own OpenAI / Anthropic / OpenAI-compatible API key —
browser-held by default, server-held encrypted as an explicit opt-in — sessions and
pieces stored server-side so phone and desktop stay in sync. Small VPS, SQLite, Caddy,
an egress proxy, per-user workspace databases, and per-user process isolation for the
music tools. Estimated running cost ≈ $10/mo at invited scale (mostly the VPS); users
pay their own model bills.

## The gate

The owner decided (UD, 2026-12-14) there is no lighter "friends-only" phase for anything
web-facing: an instance is exposed only when it meets **every** security invariant in
`AGENTS.md` ("Security invariants", PRs #62–#64), which this plan does not restate.
The plan of record is the 2026-12-14 security review and hardening plan: accounts and
admin bootstrap, store-level tenancy with isolation tests, per-user workspaces, agent
environment hygiene, key custody, three-tier provider URLs behind an egress proxy,
separate hardened host, allocation-bounded rendering in limited child processes,
per-user jails for MCP/render children, privacy/operations (delete, export, kill
switch), and a final isolation test suite as the acceptance gate. Roughly 22–25 working
days as one gate.

## Trigger to start

Evidence from the self-hosted edition that people who cannot or will not self-host
would use a hosted version. Traction among self-hosters alone does not trigger this —
it triggers more self-hosted polish.

## What the self-hosted edition deliberately does not build toward this

Accounts, tenancy, jails and the egress proxy are hosted-only concerns; the self-hosted
edition must not grow half-versions of them. The overlap is real but small: the local
access gate's session cookie, the render allocation bound, and the agent environment
hygiene are worth having in both, and are built once, properly, when either edition
needs them.
