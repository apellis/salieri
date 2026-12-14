# Salieri: architecture proposal (draft 1)

Status: proposal for the owner's review, December 9 2026. Builds on `docs/spec.md` and the three research reports in `docs/research/`. Everything here is AP (agent proposal) unless tagged otherwise; requirement tags follow the spec's convention.

Claims I re-checked at the primary source myself: GPT-Live 1.1 pricing and client delegation (OpenAI docs); Chrome muting background mic input after about 5 seconds (Chromium issue 40282141, reproduced January 2026 on Android 14/16); Android Auto Car App Library 1.9.0-alpha03 (October 2026) has no conversational templates; Meta Open Sound steel guitar is CC0 and sampled string by string, chromatically to fret 21; SwiftF0 is MIT.

## Shape

```text
Phone (Android)                                   Cloud (one service)
┌──────────────────────────────┐                  ┌──────────────────────────────────────┐
│ Native voice core (Kotlin)   │◄── WebRTC ──────►│ Voice front-end (cheap, hosted)      │
│  foreground service, mic,    │    audio          │   speaks, listens, delegates         │
│  playback, call mode for car │                  │        │ sideband events                │
│                              │                  │        ▼                               │
│ Web UI in a WebView          │◄── HTTPS ───────►│ Conductor (plain code, not an LLM)   │
└──────────────────────────────┘                  │  sole writer of state, routing,      │
Desktop browser: same web UI ◄────── HTTPS ──────►│  memory, budgets, cost metering      │
                                                  │        │                              │
                                                  │        ▼                              │
                                                  │ Composer (strong model + music tools)│
                                                  │ Music core (exact facts, rendering)  │
                                                  │ Store: Postgres + object storage     │
                                                  └──────────────────────────────────────┘
```

## 1. Phone app: native core plus web UI

- **Native Kotlin core** in a user-started foreground service: microphone, the connection to the voice front-end, music playback, Bluetooth routing, and presenting as a phone call in the car. **EC:** Chrome stops delivering mic audio about 5 seconds after the screen locks, and Chromium developers consider that intended behaviour, so a browser or PWA can't do the walking use case.
- **One web UI** for everything visual (sessions, pieces, charts, tab, notation, memory, settings), used in a desktop browser and inside the Android app's WebView. Desktop access comes free; there is no separate desktop app.
- **iOS later:** a Swift core with CallKit behind the same web UI. AirPods on iPhone may sound better with the mic open than on Android (secondary sources; unverified).
- **Car:** the native core presents the session as a call (Android Core-Telecom), the way ChatGPT reportedly behaves; no Android Auto app. **EC:** no third-party voice category exists in Android Auto.

## 2. Voice front-end: cheap, swappable, never musical

- **First choice: OpenAI GPT-Live 1.1 with client delegation.** It's designed for exactly this split: a full-duplex voice model that hands work to your own backend and speaks results back. $0.05 per active minute, $0.02 standby; about $2–3 per hour. OpenAI moved ChatGPT's own voice to it in December 2026.
- **Alternative: `gpt-realtime-2.1-mini`** with async function calls: about $1 per hour if prompt caching holds, much more if not.
- **Fallback and cost floor: a cascade** of separate speech-to-text and text-to-speech (e.g. Deepgram plus ElevenLabs) on LiveKit or Pipecat: $0.30–1.20 per hour, but we own turn-taking quality.
- The native core and Conductor talk to it through one interface, so it can be swapped.
- **Rule: the voice model never authors musical content.** It speaks text the Conductor builds from stored state. Playback is triggered by the app because a revision exists, not by the voice model's say-so. This makes v0's "accepted but nothing changed" structurally impossible. (Spec principle 1, UD)

## 3. Backend: Conductor, Composer, music core

**Conductor**: ordinary backend code. It holds transcripts, task state, routing, memory writes, budgets and cost metering. Cheap things never reach a strong model: play, loop, compare, tempo, undo, switch branch.

**Composer**: a strong model with music tools.
- Default Claude Opus 5.5, effort chosen per task (low for small edits, higher for reharmonization and arrangement). Claude Fable 5.2 when you ask it to think harder. (UD: depth inferred from context, adjustable on request)
- Model choice is decided by our own listening test, not by benchmarks: no public benchmark covers the current frontier models on music.
- Generates genuinely different candidates by working from named strategies (e.g. "open-string pedal", "falling bass with modal mixture"). Code flags near-duplicates (same chords, different inversion) for the Composer to replace.
- **Optional critic** from a different model family (models favour their own output): about $0.60 per hour. Kept only if the listening test shows it helps.

**Music core**: code for exact facts and output only (spec principles 3–4).
- Pitch from string and fret in any tuning, spelling, bar arithmetic, MIDI.
- Playability descriptors for the Composer to weigh: fret span, position, open strings, stretch. It rejects only the physically impossible.
- Renders artifacts: tab (alphaTex), notation (MusicXML via music21), chord charts, MIDI.

## 4. Data

- **Store:** Postgres for structured state; object storage for audio and artifacts.
- **Music truth:** a canonical event model in which parts carry instrument and tuning. Notes have rational onsets, spelled pitches and optional string/fret. Revisions are immutable, with branches.
- **Models see a compact JSON view** of the music and propose changes; code canonicalizes them. Models never write the stored format directly.
- **Memory scopes:** piece, session and personal, as in the spec.
  - Summaries are always regenerated from the truth and tagged with the revision they came from, never summaries of summaries.
  - Musical facts in summaries are filled in from the store, not written by a model.
- **Accounts and per-user cost metering** from day one; cost data is admin-only. (UA)

## 5. Sound

- **Rendered on the server for v1**, streamed to the phone as audio clips. It's quicker to build and the same on every device, and there's nothing large to download to the phone. The renderer is portable C++, so on-device rendering can come later without a rewrite.
- **Piano:** a sampled grand played through sfizz (BSD-2). Candidates are Salamander Grand (CC-BY) and Meta Piano (CC0).
- **Electric piano:** Greg Sullivan E-Pianos (CC-BY). I found no free Rhodes samples licensed for commercial use, so a Rhodes is open: synthesize one or license it.
- **Guitar: a string-aware renderer** that takes string and fret, not just pitch. (UD: open versus fretted must be audible)
  - Per-string samples come from Meta Open Sound (CC0; every string sampled chromatically).
  - Open strings ring through chord changes; fretted notes are duller, decay faster and stop when the hand moves.
  - Six modelled strings tuned to the current open strings supply the sympathetic ring that makes open tunings sound open.
  - Open strings in alternate tunings are pitch-shifted samples (±2 semitones), which may sound unnatural; that's on the test list. Baritone and bass fall back to modelled strings.
- **Over Bluetooth with the mic open:** best effort. (UD)

## 6. Humming

- The phone captures raw audio, and pitch tracking (SwiftF0, MIT) turns it into notes. Speech models can't do this: benchmarks put the best general model near 15–20% on pitch identification, against 99% for dedicated pitch trackers.
- Code quantizes the rhythm; the Composer resolves ambiguity.
- Salieri plays back what it heard before using it.

## 7. Bluetooth: decided by a phone test

Two candidates:
- **A. Phone mic for listening, AirPods for output only.** Music stays full quality and interruption works over music, but the mic is in a pocket (fabric, wind). Echo is handled in-app.
- **B. AirPods mic while talking, switching to music mode for each musical example.** The earbud mic is good, but each switch costs 1–3 seconds (figures from other earbuds) and you interrupt music with a stem squeeze.

The research recommends A as the default with automatic fallback to B. The car uses call mode. Only a test on your Fold with your AirPods can decide.

## 8. Cost: one qualitative slider (UD)

User-facing Cost is a single slider in settings: no numbers, no percentages, and no model names. Users never choose model versions. The Conductor maps slider position internally to a routing policy: which voice front-end, which reasoning tier and effort, how many candidates to generate, whether a critic runs, and how much context to carry.

At today's prices the internal range spans roughly pennies per hour at the low end to about $20 per hour at the top. The top end means "best models within reason": the policy caps itself where extra spend stops buying useful quality rather than burning the full amount. the expected default is the midpoint.

For calibration only (not shown to users), the earlier busy-hour estimate was:

- GPT-Live voice: about $2.25.
- Opus-class composer with prompt caching: about $4.
- Optional critic: about $0.60.
- **Total: roughly $5–7.50 per busy hour**, before slider-driven routing.

Actual per-user cost stays metered and visible to the admin only. (UA)

## 9. Order of work

Following proportionality: reach real value before building platform.

**Step 1: hear it (desktop, no phone).** A minimal web page, typed or spoken, wired to the Composer, music core and server renderer. You describe ideas and listen to the results. This is the primary development surface: over 90% of iterative product work should happen here, not on a device. (UD) This tests the things that killed v0:
- **E1:** reharmonizations from several models, compared blind by you.
- **E2:** an open-versus-fretted guitar listening test in FACGCE, open E and DADGAD.
- **E3:** does code-assisted voicing beat the model alone, judged by you.

Exit: you'd want to use it.

**Step 2: phone tests (throwaway, in parallel with step 1).** On the Fold with AirPods:
1. pocket-mic quality on a walk;
2. AirPods mode-switch timing;
3. 60 minutes screen-off;
4. call mode in your car;
5. GPT-Live versus realtime-mini cost and feel.

These are throwaway: they produce answers, not production code.

**Step 3: the walk.** The native core, the voice front-end, sessions, pieces and memory, and the real web UI. The native core stays thin (audio, service, call mode); after the platform questions are settled, product polishing continues in the browser. Exit: a full walk with it.

**Step 4: the rest of the spec.** Artifacts, settings, search, polish; then friends.

## Distribution (2026-12-14)

Two editions, decided in order (UD, 2026-12-14). **Self-hosted first:** one instance per person on their own machine, their own provider key, loopback by default with a password gate for LAN binds, no tunnel assumed (`docs/self-hosted.md`). **Hosted later, only on traction:** a central web-facing service under the security invariants in `AGENTS.md` (`docs/hosted-plan.md`). The sections above describe the hosted shape as originally proposed; where they conflict with this ordering, this section wins. The as-built system today is the self-hosted shape: one user, SQLite, server-side rendering.

**One architecture, one codebase (UD, 2026-12-14).** There is exactly one Salieri application: the same entry point (`salieri-dev`), the same configuration surface (environment variables), and the same data layout (`SALIERI_VAR`), whether it is packaged by the Docker image in this repository or run natively. Docker is packaging, not a second edition. Anything specific to one host — a service-manager unit, a reverse proxy or tunnel, provider keys supplied by that host, restart scripts — is deployment configuration that lives on that host, outside this repository. The owner's private instance is therefore not a fork or a special build: it runs this same code, and its host-specific wiring is deliberately not recorded here.

## Decisions for the owner

Adopted by the owner (December 9): proceed with all of the above. Earlier: Step 1 before phone work (UD); the qualitative Cost slider (UD); web-first development with >90% of iterative work in the browser (UD).

Also adopted: phone = thin native core plus shared web UI; GPT-Live as the first voice front-end (swappable); server-side rendering for v1. (UA)

## Step 1 as built (December 9, 2026)

Desktop web page served privately (not on the public internet) from the development machine, running from the working tree. Typed or spoken input.

Deliberate shortcuts for Step 1, each replaceable without touching the rest:
- Renderer is Python/numpy over the Meta Open Sound samples, not the portable C++ core. No sympathetic string resonance yet. Electric piano and synth pad fall back to piano samples.
- Store is SQLite, not Postgres. Every row carries `user_id`; there is one user and no login.
- Composer is one strong-model call loop with two tools (`check_scores`, `submit`); submits with errors are refused and sent back. No critic.
- Text views (ASCII tab, note lists) stand in for alphaTab notation.
- Cost slider tiers (internal only): Haiku 5.5 low → Sonnet 5.5 medium → Opus 5.5 medium (midpoint) → Opus 5.5 high → Fable 5.2 high; candidate count 2 (three until December 10, 2026: each extra take added 35–45 s).

Measured so far (two real turns): a mid-slider turn takes about 60 seconds and costs about $0.15.

Listening lab at `/lab`: E2, open strings versus the same notes fretted, blind, in FACGCE, Open E and DADGAD. Answers are saved server-side. First run: 3 of 3 correct (chance 1 in 8).

Voice (desktop browser): GPT-Live 1.1 over WebRTC with client delegation. The server swaps the browser's SDP offer for an answer, so the key stays on the server. GPT-Live listens and speaks. Delegation events carry no text, so on each one the page rebuilds the request from the transcripts since the previous request: the user's words alone, or the short spoken exchange if the voice replied in between (so a misheard phrase the voice already answered doesn't get glued onto the next request). Playback commands (play X, loop X, again, stop) are handled in the page; anything else goes to the Conductor as a normal turn. A new request while one is running replaces it (the server stops the old one at its next step). Results are spoken in pieces: a one or two sentence overview, then each candidate's idea just before it plays. The microphone stays open during music; the user's first words stop the music and the narration (barge-in). Graceful close records active and standby seconds for the admin page. Verified with synthetic speech in a headless browser, and on a real microphone (where a phantom transcript showed up once: speech recognition can mishear, so the caption says "Heard").

Form: a score can have sections, each written once, and a form that orders them (repeats included). Audio and MIDI play the whole form; the views show a chord chart per section and the music for each section once. All parts share one grid with aligned bar lines, wrapped into systems of a few bars.

Restarts: a turn interrupted by a server restart is re-run under the same job id at startup, so a waiting page still gets its answer. Restart tooling for any particular host lives with that host's configuration, outside this repository.

Not yet: humming, E1 (blind model comparison), E3, alphaTab or a canvas tab view, accounts.
