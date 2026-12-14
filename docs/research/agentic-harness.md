# Agentic harness and LLM musical reasoning: research findings

Status: research input to `docs/spec.md`. Written 2026-12-09. Every web source was retrieved on 2026-12-09. Sources are numbered `[n]` and listed at the end with their publication or "read on" date. Claims I could not verify carry `[unverified]`. Statements with no citation are my own design reasoning.

## TL;DR

- **No public benchmark covers the current frontier models on music.** Benchmark Almanac, read 2026-12-08, says nobody has scored Claude Fable 5.2, GPT-6.2 Astra, Gemini 4 Carbon or Gemini 4 Neon on FretBench, WildScore or SSMR-Bench.[18][19][20] Any claim that one model is "best at music" today is extrapolation. Salieri needs its own small eval, which is also the first offline experiment below.
- **On the previous generation, the best scores came from Gemini and Claude.** On FretBench (tab reading in 4 tunings), Gemini 3.1 Pro scored 100%, Claude Opus 4.7 87.2% and GPT-5.4 63.2%.[18] On SSMR-Bench, the top models were gemini-3.1-flash (95.5%) and Claude Opus 4.6 (90.5%).[20] Reading sheet music from images is a separate skill where models differ sharply: on OmniScore, GPT-6.1 Sol scored 91.0 and Claude Opus 5.5 scored 7.9.[21]
- **The same weaknesses show up across studies:** counting and bar sums, chord and scale identification, joint satisfaction of many constraints, and multi-step song-level reasoning.[11][14][22] Anything with a checkable answer should be computed by code: pitch and interval arithmetic, spelling, fret mapping, playability, bar durations, voice-leading rule checks, and transposition.
- **Representation.** Store one structured event model as the source of truth. Show models a compact JSON view with explicit onsets in rational beats (the explicit onset slots in Libretto's grammar are the same idea), spelled pitches, and string/fret fields. Render MusicXML (via music21), alphaTex (tab in custom tunings) and MIDI deterministically from that store. Don't ask models to write MusicXML or ABC as the primary output.[16][40][41]
- **Harness.** Use a cheap full-duplex voice model whose only job is conversation. It hands off to the app backend (OpenAI GPT-Live "client delegation" is built for this and lets the backend be any model). The backend runs a strong model (Claude Opus 5.5 by default, Fable 5.2 on request or escalation) with deterministic music tools, a separate critic pass, and a rule that the voice model only speaks results the app has committed.[7][2][1]
- **Rough cost** is about $3–6 per active hour (assumptions in §6). The two levers that matter most are prompt caching (Opus 5.5 cache reads cost 0.05× base input) and routing routine edits to code or smaller models.[3][2]

---

## 1. Frontier LLMs and symbolic music reasoning

### 1.1 What the evidence says

| Evidence | Models tested | Finding |
|---|---|---|
| ABC-Eval, Sep 2025 | GPT-5 family, Gemini 2.5, DeepSeek | Bar-count estimation on ABC ranged from 30% (DeepSeek-chat) to 99% (GPT-5-mini). GPT-5 scored 50.4% on next-bar prediction.[11] |
| MSU-Bench v4, Apr 2026 | 15+ incl. GPT-5, Claude Opus 4, Gemini 2.5 Pro | Whole-score questions in ABC: best text model was Gemini 2.5 Pro at 49.4%, then ChatGPT-5 at 47.3%. From PDF images, the best was about 24% (Claude Opus 4).[12] |
| CSyMR-Bench, Dec 2025 | GPT-4.1(-mini), Claude 3.7 Sonnet, Gemini 1.5 Pro, DeepSeek V3.1 | Compositional multi-step analysis: direct answers scored about 46–52%. A music21 tool-augmented agent added 5–7 points absolute.[10] |
| Harmonic Reasoning, 2024 | GPT-3.5, GPT-4o | Intervals were handled well; recognizing chords and scales was not.[14] |
| "Can LLMs reason in music?", 2024 | GPT-4, Llama2, Qwen | Song-level multi-step reasoning was poor, and models failed to apply music knowledge they had.[15] |
| RCM Level-6 exam, 2025 | ChatGPT, Claude, Gemini | Format mattered. MEI did best: 52% without context (ChatGPT) and 75% with in-context teaching (Claude).[13] |
| MusicConstraintBench, Sep 2026 | open models | Joint satisfaction of programmatically checkable score constraints "drops sharply as constraints accumulate".[22] |
| FretBench (leaderboard read 2026-12-08) | up to Apr-2026 models | Naming notes from ASCII tab in Standard, Drop D, Half-step down and Drop Db: Gemini 3.1 Pro 100%, DeepSeek-V3.2-Speciale / Kimi K2.5 / Qwen3.5-Plus 99.6%, Claude Opus 4.7 87.2%, GPT-5.4 63.2%, Claude Opus 4.6 59.8%.[18][17] |
| WildScore via MuTheoryEval (read 2026-12-08) | ≤Mar-2026 models | gemini-3.1-flash 81%, Claude Sonnet 4.6 75%, Claude Opus 4.6 and GPT-5.4 72%.[19] |
| SSMR-Bench via MuTheoryEval (read 2026-12-08) | ≤Mar-2026 models | gemini-3.1-flash 95.5%, Claude Opus 4.6 90.5%, Claude Sonnet 4.6 84%, GPT-5.4 67.5%.[20] |
| OmniScore-Bench (read 2026-12-04) | incl. GPT-6.x, Claude 5.x, Gemini 4 Argon | Visual notehead/rest localization: GPT-6.1 Sol 91.0, GPT-6 Astra 89.8, Gemini 4 Argon 75.1, Claude Opus 5.5 7.9, Claude Fable 5.1 4.1.[21] |

How to read this:
- Older benchmarks lag the frontier by 1–2 model generations. The Benchmark Almanac pages state outright that nobody has tested the top current models.[18][19][20]
- FretBench measures **reading** tab in near-standard tunings. It does not measure generating **playable** tab in FACGCE or EAEABE. I found no public benchmark of LLMs generating playable tab in arbitrary tunings. Published work there uses specialized trained models, such as the tuning- and capo-conditioned generator in a Dec 2026 preprint.[24]
- Single-run leaderboard gaps of a few points (e.g., 72 vs 75) are probably noise, but I haven't verified that.
- On style imitation (folk fingerpicking, Midwest emo, jazz comping) I found no quantitative evaluation. There is no evidence either way on whether current models can do it. Only listening tests can settle it.

### 1.2 Current model families (official docs, 2026-12-09)

| Family | Strong tier | Mid tier | Cheap tier |
|---|---|---|---|
| Anthropic | Fable 5.2: $8/$40 per MTok, effort default `high`, supports `max`; Opus 5.5: $4/$20, default `medium`[1][4] | Sonnet 5.5: $2/$10[1] | Haiku 5.5: from $0.10/$0.50[1] |
| OpenAI | gpt-6.2-astra: $8/$40 standard short context[5] | gpt-6.2-sol: $2/$10[5] | gpt-6-luna: $0.05/$0.25 (flex table)[5] |
| Google | Gemini 4 Carbon ("most capable reasoning"): $4/$20; Neon: $3/$15[9] | Gemini 4 Hydrogen: $1.50/$7.50[9] | Gemini 3.6 Flash: $0.75/$3.75 until 2026-12-31[9] |

Anthropic's guidance: start with Opus 5.5, and use Fable 5.2 "when your evals on Claude Opus 5.5 at higher effort still fall short".[1] Opus 5.5 always has adaptive thinking on. The effort parameter controls depth, and lower effort also means "fewer and terser tool calls".[2][4] That maps directly onto "reasoning depth inferred from context and adjustable by request".

### 1.3 Failure modes and what to make deterministic

| Operation | Evidence of LLM weakness | Assign to |
|---|---|---|
| Counting beats, bar sums, onsets | Bar counting ranged 30–99% across models[11] | Code. Models write onsets, code validates bars. |
| Chord and scale identification and spelling | Weak in GPT-4o[14] | Code (music21[41]). Model chooses chord quality; code spells it. |
| Jointly satisfying many constraints | Sharp drop as constraints are added[22] | Code verifier plus a revise loop |
| Fret ↔ pitch in an arbitrary tuning | Tab reading spans 60–100% even in near-standard tunings[18] | Code: a fretboard model built from the tuning |
| Playability (stretch, string sets, open strings ringing) | No LLM evidence. Specialized models are used for it.[24] | Code search over fingerings. Model gives preferences such as "use open strings" or "keep the drone". |
| Multi-step whole-piece analysis | 46–52% direct; tools add 5–7 points[10] | Model reasons using analysis tools |
| Taste, idiom, intent, choosing what to try, explaining | No benchmark exists | Strong model. This is the reason to pay for one. |

---

## 2. Representations

Evidence:
- ABC is the common LLM-facing text format in research. MSU-Bench found ABC far more reliable than score images.[12]
- ABC timing is implicit (you have to keep running sums). Libretto argues this makes "onset reasoning and local editing harder for a language-model agent" and uses explicit onset slots, voices and bar-level organization instead.[16]
- With in-context teaching, MEI beat ABC, Humdrum and MusicXML on a theory exam.[13] That was a single small study.
- MusicXML-tokenized **trained** models beat MIDI and ABC on understanding and generation.[23] That says notational richness helps; it says nothing about prompting general LLMs to write raw MusicXML.
- ComposerX's GPT-4-Turbo multi-agent system produced parseable ABC 98.2% of the time.[25] So syntax validity is mostly solved. Musical correctness (bar sums, constraints) is the open problem.[11][22]
- alphaTex is a plain-text tab format with a `\tuning (strings)` tag for custom tunings, and alphaTab renders it in the browser.[40]

Recommendation:
- **Canonical store** (truth, never model-authored directly):
  - per part: `instrument`, `tuning` (string pitches low→high), `capo`, range and playability profile;
  - events: `onset` and `duration` as rational quarter-note values, pitch as spelled name plus octave (keep enharmonic spelling), optional `string`/`fret`, `voice`, `velocity`;
  - chord symbols as annotations with time spans;
  - immutable revisions with parent ids, so branches are explicit.
- **Model-facing view**: compact JSON of the same model, one object per bar, with `onset` in beats within the bar. Plus a one-line chord-symbol summary and, for fretted parts, a tab-like `string:fret` field the model can read but code rewrites. Models submit **proposals** (an intent plus a sketch), and tools canonicalize them. Example proposal: a chord sequence with voicing preferences such as "top voice D–E–F#", "keep open C and E ringing", "drop-2", "no root on the bass string".
- **Renderers**, all deterministic: MusicXML via music21[41], alphaTex for tab[40], MIDI for playback, and spoken chord names (v0's pronunciation lesson).
- Don't let the model emit ABC or MusicXML as truth. If a model is tuned to read ABC well, derive an ABC view for analysis prompts only (cheap to test in experiment E3).

---

## 3. Harness architecture

### 3.1 Patterns from primary sources

- **Voice front-end with a separate backend is now a first-class vendor pattern.**
  - OpenAI's voice guide lists three architectures. One is GPT-Live, for "full-duplex conversations with a separate backend".[6]
  - In **client delegation**, "your application prepares the context, runs an agent or workflow, and sends results back to GPT-Live". It is the recommended choice when you need "another backend, multiple models" or must "validate, redact, combine, or discard results".[7]
  - The delegation event carries metadata, not task text. The app keeps the transcript and task state.[7]
  - The guide also says: "Only send that result after the booking has actually succeeded."[7]
  - Google's Gemini Live API supports barge-in, tool use and transcriptions.[42]
- **Keep the design simple.** Anthropic recommends "the simplest solution possible, and only increasing complexity when needed". It describes orchestrator-workers and evaluator-optimizer as building blocks.[27]
- **Multi-agent cost.** In Anthropic's data, multi-agent systems used about 15× the tokens of chat and agents about 4×. Token usage alone explained 80% of the performance variance on their search eval.[28] Spend tokens where they buy musical quality, not on coordination.
- **Tools beat bare reasoning on music analysis.** music21 tools added 5–7 points absolute.[10] WeaveMuse has specialist agents "validate[] its own outputs" while a manager "maintains state across turns".[37] Loop Copilot keeps "essential attributes … in a shared data structure" to stay coherent across edits.[36]
- **Diversity.** Verbalized sampling (ask for N responses with their probabilities) raised creative-writing diversity 1.6–2.1× over direct prompting, and more capable models benefited more.[29] For Salieri, add hard distinctness checks in code, e.g., a different bass motion, harmonic rhythm or chord-family set.
- **Critic bias.** LLM evaluators recognize and favour their own generations.[30] Use a different model family or a fresh-context critic, and give it rubric checks that code has already computed.

### 3.2 Recommended v1 harness

```
AirPods ─ audio ─► Voice front-end (GPT-Live or Gemini Live; cheap)
                     │ transcript + "delegate" events
                     ▼
              Conductor (app backend, plain code — NOT an LLM)
               ├─ intent router: Haiku 5.5 / gpt-6-luna classifier → {chat, transport, deterministic edit, musical task}
               ├─ deterministic ops: play, loop, tempo, transpose, undo, switch branch  (no LLM)
               ├─ musical task → Composer agent (Opus 5.5; effort by difficulty; Fable 5.2 on "think hard")
               │       tools: music core library (below)
               │       → N proposals → code validation → Critic (other family, e.g. GPT-6.2 Sol or Gemini 4 Hydrogen)
               │       → commit revision(s) to Piece store → render audio
               └─ returns to voice: a short, templated summary built from committed state + "playing option A now"
```

Rules:
1. **The voice model never authors musical content.** Its instructions allow it to speak only text from the Conductor's result payload, plus small talk. Anything musical ("I changed the bridge") must quote a `revision_id` the Conductor returned. The Conductor generates the spoken summary from stored data (for example chord names read from the revision), not from the LLM's prose.
2. **Playback is driven by the app, not the voice model.** Audio for option A plays because revision A exists. That makes "verbally accepted but nothing changed" (a v0 failure) structurally impossible.
3. **Tell the user about latency honestly.** The voice model says "give me a moment" when it delegates. The Conductor can stream progress ("got the melody, harmonizing"). OpenAI notes that voice time spent waiting is billed as active time.[8] Use standby where the front-end supports it.[8]
4. **Effort routing**:
   - deterministic: $0;
   - small edits, e.g. "make the second chord darker": Opus 5.5 at `low`, or Sonnet 5.5;
   - reharmonize or arrange: Opus 5.5 at `medium`/`high`;
   - "really think about this": Fable 5.2 at `high`/`max`.[4][1]
   Expose the tier in settings and by voice ("go deeper").

### 3.3 Core deterministic tool set (Composer-facing)

Keep it to about 10 tools with strict JSON schemas:

| Tool | Purpose |
|---|---|
| `get_piece(view)` | Model-facing JSON view of the current revision, intent and ideas lists |
| `analyze(span)` | Key and mode estimates, chord labels, melody scale degrees, cadences (music21) |
| `spell(pitches, context_key)` | Correct enharmonic spelling |
| `realize_chords(symbols, part_id, prefs)` | Chord symbols plus preferences → ranked playable voicings for the part's tuning (fretboard search: stretch ≤ N frets, open strings, string set, top-voice target, drone or common tones) |
| `fingerings(notes, part_id)` | Melody or line → playable string/fret path (minimum-cost path, i.e. Viterbi over positions) |
| `check(proposal)` | Bar sums, range, playability, parallel 5ths/8ves if requested, melody–harmony clashes (e.g. ♮11 against the major 3rd), distinctness against other candidates |
| `voice_lead(chords, constraints)` | Minimal-motion or targeted-motion voicing sequence |
| `transform(op, span)` | Transpose, invert, retrograde, augment, reharmonize-by-substitution primitives (tritone sub, modal interchange) as candidate generators. These supply raw material for the model and are not a style engine. |
| `commit(proposals, label)` | Validate, store revisions on a branch, return ids |
| `render(revision_id, formats)` | MIDI/audio, alphaTex, MusicXML, chord chart |

These are lookup and checking tools; none of them encodes style. The model decides what is musically good, and the tools make sure the result is correct and playable.

### 3.4 Generating genuinely different candidates

- Ask for one proposal per *named strategy*, e.g. "pedal-point/drone", "chromatic inner-voice", "modal-interchange". Pick the strategies from the piece's intent, user memory and the rejected-ideas list. Alternatively, ask for a verbalized distribution of approaches and sample the tails.[29]
- Code computes distance between candidates (chord-root sets, bass contour, harmonic rhythm, voicing texture) and rejects near-duplicates. This prevents v0's "same chords, inversion only" alternatives.
- The critic sees all candidates plus code-computed metrics, and returns keep, patch or replace per candidate. Cap the loop at 2 rounds.

### 3.5 Prompt caching and cost control

- Anthropic: up to 4 cache breakpoints. Opus 5.5 and Sonnet 5.5 cache hits cost 0.05× base input, and Fable 5.2 hits cost 0.025×.[3] Opus 5.5 minimum cacheable prefix is 512 tokens; 5-minute writes cost $5/MTok and 1-hour writes $8/MTok.[2]
- Order the prompt by volatility: tools and system prompt (static) → style notes and user memory (per session) → piece JSON (per revision) → turn. Use the 1-hour TTL for the static prefix, because walking sessions have long gaps.
- OpenAI GPT-Live bills the voice session separately from backend tokens. Its guide recommends stable prefixes for backend caching.[8]
- Budget guard: track $/session in the Conductor and announce when it crosses a threshold.

---

## 4. Memory design (piece / session / user)

Primary sources for patterns:
- MemGPT/Letta "memory blocks": discrete, size-limited, agent-editable context sections such as "human" and "persona".[33]
- Anthropic's memory tool is client-side: "Claude only requests memory operations. Your application runs each request against storage you control."[32]
- ChatGPT exposes Memory, Reference saved memories, Reference chat history, and a Manage view of what it remembers.[31]

Recommended design:

| Scope | Truth | Derived (regenerable) | Writer |
|---|---|---|---|
| **Piece** | Revision DAG of the canonical store; intent quotes **verbatim** with timestamp and session id; ideas-to-try and rejected-ideas items, each linked to the revision or utterance that caused it | "Where we are" summary, chord chart | Conductor writes truth. Composer proposes list entries. Summary is regenerated by code from truth on each commit. |
| **Session** | Full transcript, delegation log (task → revision ids), pieces referenced | Rolling summary for the voice model | Conductor. Summary from Haiku 5.5, regenerated (not edited) at session end. |
| **User** | Entries `{text, evidence: [session/utterance ids], created, last_confirmed, source: auto|user}` | Compact profile block injected into prompts | Composer proposes; a cheap checker de-duplicates; user can view, edit, delete, or turn it off |

Anti-drift rules:
1. Summaries are never inputs to other summaries. Always regenerate from truth, so there is no summary-of-summary chain.
2. Musical facts in any summary (key, chords, tuning) are filled into templates from the store, not written by the LLM.
3. Every summary carries the `revision_id` it was built from. A stale id triggers regeneration.
4. Verbatim intent is never paraphrased in storage. Paraphrases live only in prompts.

When to write personal memory autonomously:
- Write when there is a durable preference or fact that has repeated or was stated explicitly. Examples: "prefers open strings ringing", "dislikes ii–V clichés", "owns a baritone in A", or a rejection repeated across 2+ pieces.
- Don't write single-piece choices, moods, or anything already in a piece record.
- Say it briefly out loud ("noted: you like drones under changes"), so the write stays visible without a confirmation step.

---

## 5. Existing products and research (2024–2026)

| System | What it does | Lesson |
|---|---|---|
| Hookpad Aria (Hooktheory, Mar 2024–) | Continuation, infilling, melody↔harmony inside a lead-sheet editor | Worked: suggestions inside a structured editor. Paper reports 318k suggestions for 3k users, 74k accepted.[34] |
| Amuse (CHI 2025) | Multimodal LLM produces noisy chord suggestions; a unimodal chord model filters them | Worked: LLM proposes, a domain model or checker filters. The user study reported more agency.[35] |
| Loop Copilot (2023) | LLM interprets intent and dispatches to specialist audio models; shared attribute table | Worked: shared structured state across turns.[36] |
| WeaveMuse (2025) | Manager plus specialist agents with self-validation and constraint schemas | Same pattern; open models.[37] |
| ComposerX (2024), CoComposer (2025) | Multi-agent LLM composition in ABC | Mostly-valid ABC (98.2% GPT-4-Turbo) but quality limited. CoComposer was built in response to ComposerX/AutoGen limitations.[25][26] |
| Libretto (Jun 2026) | Agent-facing symbolic grammar plus statistical structure metrics for self-revision | Supports explicit-onset representations and measurable revise loops.[16] |
| CSyMR agent (Dec 2025) | music21 tool-augmented reasoning | Tools gave a measurable gain.[10] |
| Magenta RealTime 3 (2026-12-08) | Open-weights live accompaniment from a live audio stream, including humming; runs on a MacBook | Audio-domain jam partner, not symbolic. A possible future "at the instrument" mode, out of scope for v1.[38] |
| Salieri v0 (internal) | gpt-realtime-mini as the brain plus a toy rules engine | Failed: thin music, confabulated state (see `docs/v0-digest.md`). |

Nothing I found does what Salieri proposes: voice-first, a strong model plus tools, and instrument-specific playable output in arbitrary tunings. Closest are Loop Copilot (architecture) and Hookpad Aria (structured co-writing).

---

## 6. Recommendation for v1

### 6.1 Components
1. **Voice front-end**: GPT-Live with client delegation[7], or Gemini Live[42]. Pick by experiment E4. Instruct it to be brief, never musical, and to relay Conductor text.
2. **Conductor**: plain backend code holding the transcript, task state, budget, routing and memory writes. It is the only writer of state.
3. **Composer**: Opus 5.5 with the §3.3 tools, effort set per task; Fable 5.2 on escalation.[1][4]
4. **Critic**: a different family (GPT-6.2 Sol or Gemini 4 Hydrogen/Neon) given code-computed metrics.[5][9][30]
5. **Music core**: Python. music21 for spelling and analysis[41], plus a custom fretboard/playability search (no off-the-shelf library verified), alphaTex/MusicXML/MIDI renderers[40], and a sampler or soundfont renderer (outside this report).
6. **Transcription**: Basic Pitch (audio→MIDI with pitch bends, instrument-agnostic) for humming. Then quantize, infer key and meter in code, and let the model resolve ambiguity.[39]

### 6.2 Data flow: hum → three FACGCE reharmonizations
1. User: "Here's the melody" and hums 8 bars. The front-end delegates with the audio clip id.
2. Conductor: Basic Pitch → notes.[39] Then quantize, estimate key and meter, and call `commit` with a melody-only revision. It plays the quantized melody back ("this what you hummed?"). The cheap confirmation is by ear, not by question.
3. User: "Yeah. Give me a few ways to harmonize it on guitar, FACGCE, kind of Drake-y but sadder."
4. Conductor builds the Composer task:
   - the piece view;
   - the verbatim intent;
   - the part `guitar, tuning F2 A2 C3 G3 C4 E4` (assumed string octaves for FACGCE; unverified];
   - user memory, rejected ideas, N=3, effort `medium`.
5. Composer:
   - `analyze` the melody;
   - choose 3 named strategies (e.g., open-string pedal on C/G; descending bass with modal mixture; slower harmonic rhythm with suspended colors);
   - for each, propose chord symbols per span plus voicing preferences;
   - call `realize_chords` and `fingerings` (playable voicings in FACGCE) and `check`, then fix any violations.
6. Code distinctness check, then Critic (keep, patch or replace). At most one revise round.
7. `commit` three revisions on branches A/B/C, then `render`.
8. Conductor tells the front-end: "Three options. A: drone under it. B: falling bass, darker. C: slow and suspended. Playing A." Playback is app-driven, with the user saying "next" or "again".
9. Edits ("B but keep A's last chord") go back to the Composer at `low` effort. Artifacts (tab and chart) are rendered on request from the stored revision.

Expected latency for a medium task is roughly 10–40 s [unverified; measure in E1].

### 6.3 Rough per-hour cost

Assumptions:
- 60-minute walking session: 35 min active voice and 25 min standby.
- 12 "heavy" musical tasks per hour, i.e. reharmonize or arrange: Opus 5.5, about 4 tool-loop turns each, 25k-token cached prefix, about 30k uncached input and 10k output (thinking + tool args) per task.
- 30 light edits per hour: mostly deterministic, with a Haiku 5.5 or Luna router call each.
- 12 critic calls on a mid-tier model.

| Item | Calculation | $/hour |
|---|---|---|
| GPT-Live voice | 35 × $0.05 + 25 × $0.02[5] | 2.25 |
| *alt:* Gemini 4 Live voice | ≈60 min audio in × $0.005 + ≈15 min audio out × $0.018, plus text tokens[9] | ≈0.6 |
| Composer, Opus 5.5 | per task: cache reads 100k × $0.20/M = $0.02; uncached 30k × $4/M = $0.12; output 10k × $20/M = $0.20 → $0.34 × 12[2] | ≈4.1 |
| Cache writes | 25k × $8/M (1h) ≈ $0.20, a few times per hour[2] | ≈0.5 |
| Critic | ≈15k in / 2k out at $2/$10 → $0.05 × 12[5] | ≈0.6 |
| Router | 30–50 tiny calls | <0.05 |
| **Total** | | **≈$5–7.5 with GPT-Live; ≈$4–5.5 with Gemini Live** |

Ways to bring it under $4:
- Sonnet 5.5 for medium tasks (half of Opus prices[1]).
- Effort `low` for edits[4].
- Fewer loop turns, by having tools return validated, ranked voicings in one call.
- Fable 5.2 only on request, at about 2× Opus per token[1].

gpt-realtime-2.1-mini audio is $10/$20 per MTok,[5] but I didn't find its audio-tokens-per-minute rate, so its hourly cost is [unverified].

### 6.4 Riskiest assumptions → cheap offline experiments (do these first)

| # | Assumption | Experiment | Cost |
|---|---|---|---|
| E1 | Strong model + tools produce musically good, **distinct** reharmonizations that the user prefers | 10 fixed melodies (in varied styles). Run Opus 5.5 / Fable 5.2 / GPT-6.2 Sol / Gemini 4 Neon with identical tools. Render audio. The user does blind A/B listening and rates. Log latency and $. | ≈$10–30 API + 1–2 h of user time |
| E2 | The tool division (model chooses, code realizes on the fretboard) beats the model writing frets directly | Same tasks in FACGCE, EAEABE and DADGAD. Measure playability-violation rate and wrong-pitch rate with and without `realize_chords`. | <$10 |
| E3 | The JSON explicit-onset view beats ABC for model I/O | Same edit tasks in both views. Measure bar-sum errors and edit locality. | <$5 |
| E4 | The voice front-end relays results faithfully and doesn't confabulate | Scripted conversations with injected results (including failures and "no change"). Count invented musical claims. Compare GPT-Live and Gemini Live. | <$5 |
| E5 | Humming → usable melody | 20 hums recorded on AirPods while walking, through Basic Pitch[39] + quantization. Measure note/rhythm accuracy against the user's intent. | free |

---

## Claims I could not verify

- Relative music ability of Claude Fable 5.2, Opus 5.5, GPT-6.2 Astra/Sol and Gemini 4 Carbon/Neon: no benchmark has tested them.[18][19][20]
- Any LLM's ability to generate playable tab in arbitrary tunings (FACGCE, EAEABE): no public evaluation found.
- Style-imitation quality across genres: no quantitative evidence found.
- gpt-realtime-2.1-mini per-minute cost; end-to-end latency estimates.
- The FretBench figures come from Benchmark Almanac's reading of fretbench.tymo.ai. I did not fetch the primary leaderboard.[18]
- FACGCE string octaves (assumed F2 A2 C3 G3 C4 E4).

## Sources

[1] https://platform.claude.com/docs/en/models/overview — Anthropic, Models overview (accessed 2026-12-09)
[2] https://platform.claude.com/docs/en/models/opus-5-5/overview — Anthropic, Claude Opus 5.5 overview (released 2026-09-22; accessed 2026-12-09)
[3] https://platform.claude.com/docs/en/build-with-claude/prompt-caching — Anthropic, Prompt caching (accessed 2026-12-09)
[4] https://platform.claude.com/docs/en/build-with-claude/effort — Anthropic, Effort parameter (accessed 2026-12-09)
[5] https://developers.openai.com/api/docs/pricing — OpenAI API pricing (accessed 2026-12-09)
[6] https://developers.openai.com/api/docs/guides/voice-agents — OpenAI, Voice agents guide (accessed 2026-12-09)
[7] https://developers.openai.com/api/docs/guides/live-delegation — OpenAI, GPT-Live delegation and tools (accessed 2026-12-09)
[8] https://developers.openai.com/api/docs/guides/voice-latency-cost — OpenAI, Voice cost optimization (accessed 2026-12-09)
[9] https://aistudio.google.com/docs/pricing — Google, Gemini API pricing (accessed 2026-12-09)
[10] https://arxiv.org/html/2601.11556v1 — CSyMR-Bench, tool-augmented symbolic music reasoning (arXiv 2025-12-16)
[11] https://arxiv.org/html/2509.23350 — ABC-Eval (arXiv 2025-09-27)
[12] https://arxiv.org/html/2511.20697v4 — MSU-Bench, Musical Score Understanding Benchmark (arXiv v4 2026-04-23)
[13] https://arxiv.org/pdf/2503.22853 — Teaching LLMs Music Theory with ICL and CoT; encodings ABC/Humdrum/MEI/MusicXML (CSME 2025)
[14] https://arxiv.org/html/2409.05521 — Harmonic Reasoning in LLMs (arXiv 2024-09)
[15] https://arxiv.org/html/2407.21531v1 — Can LLMs Reason in Music? (arXiv 2024-07)
[16] https://arxiv.org/html/2606.22708v1 — Libretto: agent-facing symbolic music grammar (arXiv 2026-06)
[17] https://github.com/jmcapra/FretBench — FretBench repository (accessed 2026-12-09)
[18] https://www.benchmarkalmanac.com/benchmarks/fretbench — Benchmark Almanac, FretBench leaderboard (read 2026-12-08)
[19] https://www.benchmarkalmanac.com/benchmarks/wildscore — Benchmark Almanac, WildScore/MuTheoryEval leaderboard (read 2026-12-08)
[20] https://www.benchmarkalmanac.com/benchmarks/ssmr-bench — Benchmark Almanac, SSMR-Bench leaderboard (read 2026-12-08)
[21] https://www.benchmarkalmanac.com/benchmarks/omniscore-bench — Benchmark Almanac, OmniScore-Bench (read 2026-12-04)
[22] https://arxiv.org/html/2609.23665v1 — MusicConstraintBench / MusicRLVR (arXiv 2026-09)
[23] https://arxiv.org/html/2610.34247v1 — Does Notation Matter? MusicXML tokenisation (arXiv 2026-10)
[24] https://www.preprints.org/manuscript/202612.0336 — Within-pitch action head for guitar generation in alternate tunings (Preprints 2026-12)
[25] https://arxiv.org/html/2404.18081v1 — ComposerX (arXiv 2024-04)
[26] https://arxiv.org/html/2509.00132 — CoComposer (arXiv 2025-08)
[27] https://www.anthropic.com/research/building-effective-agents — Anthropic, Building effective agents (2024-12)
[28] https://www.anthropic.com/research/multi-agent-research-system — Anthropic, How we built our multi-agent research system (2025)
[29] https://arxiv.org/html/2510.01171v3 — Verbalized Sampling (arXiv 2025-10)
[30] https://papers.neurips.cc/paper_files/paper/2024/file/7f1f0218e45f5414c79c0679633e47bc-Paper-Conference.pdf — LLM Evaluators Recognize and Favor Their Own Generations (NeurIPS 2024)
[31] https://help.openai.com/en/articles/8590148-memory-in-chatgpt — OpenAI Help, Memory in ChatGPT (accessed 2026-12-09)
[32] https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool — Anthropic, Memory tool (accessed 2026-12-09)
[33] https://www.letta.com/blog/memory-blocks — Letta, Memory blocks
[34] https://arxiv.org/html/2502.08122 — Hookpad Aria (arXiv 2025-02)
[35] https://arxiv.org/abs/2412.18940 — Amuse (CHI 2025)
[36] https://arxiv.org/html/2310.12404v2 — Loop Copilot (arXiv 2023-10)
[37] https://arxiv.org/html/2509.11183 — WeaveMuse (arXiv 2025-09)
[38] https://magenta.tensorflow.org/magenta-realtime-3 — Magenta RealTime 3 (2026-12-08)
[39] https://github.com/spotify/basic-pitch — Spotify Basic Pitch (accessed 2026-12-09)
[40] https://alphatab.net/docs/alphatex/staff-metadata — alphaTab, alphaTex staff metadata (tuning) (accessed 2026-12-09)
[41] https://pypi.org/project/music21 — music21 on PyPI (accessed 2026-12-09)
[42] https://aistudio.google.com/docs/live-api — Google, Gemini Live API overview (accessed 2026-12-09)
