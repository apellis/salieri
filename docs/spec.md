# Salieri: principles and product spec (draft 1)

Status: draft for the owner's review, December 8 2026. Architecture and platform choices are deliberately absent; they follow research (`docs/research/`) and will be proposed separately.

Every requirement carries its provenance:

- **UD**: the project owner said it directly.
- **UA**: the owner adopted an agent proposal.
- **EC**: an external fact forces it (cited).
- **AP**: agent proposal, not yet adopted. Non-binding until the owner adopts it.

## Purpose

Salieri is for people who think about music most clearly by hearing it: it lets a user work on music by talking and hear the results immediately. (UD)

It is a musical assistant. It can teach when asked, but it is not a tutor. (UD)

## Principles

1. **Salieri is the ear.** Sound answers musical questions. Everything Salieri says it is playing, showing or changing must be exactly what is actually playing, shown or changed. (UD; July 22 device feedback)
2. **Strong models think; cheap models listen and speak.** Musical reasoning is never done by a cheap speech model. (UD)
3. **Judgment from models, exactness from code.** Taste, style, interpretation and invention belong to strong models; rules-based style engines are out. (UD) Code computes only what has an exact answer: which pitch a string and fret produce in a tuning, pitch spelling, bar and duration arithmetic, and audio rendering. (AP: proposed after the owner's playability correction; awaiting confirmation)
4. **Playability is a judgment, not a gate.** It's approximate and not binary: it depends on position, the particular guitar (neck radius, headstock), and the tempo of the passage. The model judges it, helped by code-computed facts (fret span, position, open strings). Code rejects only the physically impossible, such as two notes on one string at once. (UD)
5. **Eyes-free first, screen when available.** Every core action works by voice with the screen off; the screen adds charts, notation, tab and history. (UD)
6. **Concise.** Short spoken replies; let the music answer. (UD)
7. **Nothing remembered silently or irrevocably.** Memory is visible and editable. (UD) Each automatic memory write is announced briefly and can be undone by voice. (UA)
8. **Don't spend money we don't need to.** A few dollars per hour of active use is acceptable. (UD)
9. **More useful, simpler, user-first.** Function over form. (UD, July 2026)

## Situations

| Situation | Hands/eyes | Audio | Provenance |
|---|---|---|---|
| Walking, phone in pocket, screen off | Busy | AirPods, open mic | UD |
| Driving | Busy | Car audio, behaving like a phone call; no dashboard UI | UD |
| At guitar or keyboard | Hands busy, eyes partly free | Speaker or earbuds | UD |
| At the desktop in the studio | Free | Desktop audio | UD |

The user moves fluidly between phone and desktop; the same sessions, pieces and artifacts must be available on both. (UD)

## The core loop

1. The user opens Salieri (one gesture) and talks: what they're working on, how they feel about it, directions they want to try, which to start with. (UD)
2. Salieri responds briefly, works out ideas, and plays them. "Give me a moment" is fine for harder thinking; the conversation stays responsive meanwhile. (UD)
3. The user reacts in any mode: chord names, descriptions, references to other music, humming. Salieri translates between them. (UD)
4. Salieri revises, compares and keeps track of what's been tried.
5. The user leaves with what fits the situation: a chord chart, voicings, tab, notation, a list of ideas to try. (UD)

Interruption is natural: no push-to-talk. (UD, July 2026) Reasoning depth is inferred from context and adjustable on request ("think harder", "just quick ideas"). (UD)

## Concepts

### Session

- A conversation with its own memory; resumable. (UD)
- Opening the app starts a new session if the last interaction was more than N minutes ago; N is a setting, default 30. (UD)
- Refreshing the browser restores the selected session if it still exists and is unarchived. New session explicitly starts a fresh one. (UD)
- Past sessions are easy to find and select, with search. (UD)
- Sessions can be renamed, deleted, grouped into flat folders (no nesting), moved between folders or out of one, and archived/unarchived; archived sessions leave the main list but stay reachable and searchable. (UD)
- Sessions reference the pieces they work on. Working on separate things in separate sessions must not pollute each other's context. (UD)

### Piece

- A bundle of musical data with its own memory. (UD)
- Starts untitled and labelled by the session it came from; can be promoted to a named piece later. Promotion renames; it doesn't copy. (UD, mechanism UA)
- Contains: (UD in outline, details AP)
  - the music as structured truth: parts, sections, chords, voicings, melody, form;
  - the user's stated intent in their own words;
  - ideas to try;
  - ideas tried and rejected, with reasons;
  - revision history, with alternatives as branches and undo that works across sessions.
- Any number of sessions can reference a piece. (UA)
- What the agent knows about a piece is reconstructed from the piece itself, not from other sessions' transcripts. (UA)

### Part

- A line or layer within a piece (guitar, bass, piano, synth, melody, etc.).
- Playability constraints belong to parts, not sessions or pieces. (UD)
- Parts default to no instrument constraint (for example, music to be programmed into a sequencer). (UD)
- When a part names an instrument, everything generated for it must be playable on that instrument. (UD)

### Instruments and tunings

- Reason about arbitrary tunings from first principles. (UD)
- Playability can be approximate; "playable but difficult" is a valid judgment that depends on context. (UD)
- Built-in knowledge of common guitar tunings: E standard, drop D, DADGAD, FACGCE, EAEABE, open E (E B E G♯ B E). (UD)
- Also: bass EADG, baritone A standard, keyboard, synth. (UD)

### Artifacts

- Supported at minimum: chord chart, guitar tab, standard notation, MIDI export. Lead sheet as needed. (UD)
- Created only when needed, never all at once by default. (UD)
- Defaults, overridable by request: (UD)
  - guitar pieces → tab;
  - piano pieces → standard notation, or chords plus notation;
  - chord chart or lead sheet when the agent judges it appropriate.
- Stored with the session or the piece, whichever fits. (UD)
- Easy to view on desktop. (UD)

### Personal memory

- Durable memory about the user: things that generalize beyond a session or piece. (UD)
- Written by the agent on its own, including mid-session. (UD)
- Global on/off setting plus a per-session toggle. (UD)
- A screen to view and edit everything in it. (UD)

## Sound

- New results play automatically by default. Users can turn autoplay off in Settings and play results on request. The choice persists across sessions. (UD, 2026-12-14)
- Stop rewinds the playing version to 0:00. Pause preserves its position for resume. (UD)
- Identify the current version in chat and keep Play for that version beside the message box. Previewing a candidate leaves the current version unchanged. (UD)
- Highlight the current bar in the score of the version playing. The marker follows the audio without scrolling the page. (UD, 2026-12-14)
- Selecting a written bar seeks that version to the bar's start and preserves whether it was playing or paused. (UD)
- Requested dynamics should be written into the score, visible and audible in playback. Preserve unmarked music without adding markings. (UD)
- Crescendo and diminuendo hairpins are visible in the score and change playback gradually, including during sustained notes. (UD)
- Play once by default; loop on request. (UD)
- A lead-sheet candidate (chord symbols over a fretted part, no piano written) offers a "Piano comp" checkbox: playback adds a simple piano comping the chord symbols underneath. A playback variant only — the piece itself is unchanged. (UD, 2026-12-14)
- Back-to-back comparisons make clear which is which. (UD)
- Feel (strummed, fingerpicked, arpeggiated, tempo) is the agent's choice; the user can override. (UD)
- A good piano is always enough to judge harmony unless noted otherwise. (UD)
- Guitar must audibly distinguish open strings from fretted strings; this is much of what matters in open tunings. (UD)
- Over Bluetooth earbuds with the mic open, playback degrades to call quality (mono, narrowband). (EC: classic Bluetooth HFP; AirPods don't support LE Audio.) Best effort there is acceptable: basic harmony without faithful timbre. (UD)

## Voice

- Name: Salieri. (UD)
- Personality: concise and helpful. (UD)
- Pronounce musical symbols musically ("five" not "vee", "major" not "mage"). (UD, July 2026)

## Settings

| Setting | Scope | Default | Provenance |
|---|---|---|---|
| New-session timeout | Global | 30 minutes | UD |
| Personal memory | Global, overridable per session | On (UA) | UD |
| Proactivity | Global, overridable per session | Medium | UD |
| Cost | Global | Middle of the slider | UD |

The Cost setting is literally just a slider: no numbers, no percentages, and no model names anywhere in user-facing settings. (UD) Internally it maps to a spending policy spanning, at today's prices, roughly pennies per hour at the low end to about $20 per hour at the top; the top is a "best models within reason" tier, and the system should not spend up to a level that buys nothing useful. (UD) Most users are expected to sit near the midpoint most of the time. (UD)

## Platform constraints

- Must work fluidly and with great results on Android: Pixel 10 Pro Fold. (UD)
- Must work with the screen off and the phone in a pocket, over AirPods. (UD)
- Desktop access to the same data. (UD)
- Development is web-first: the browser experience is the primary iterative surface, targeting over 90% of product work there, with the phone experience following from the same web UI plus a thin native core. Early device work is expected while Android platform questions are settled; product polishing after that should rarely need a device. (UD)
- iOS eventually. (UD)
- Native versus web: no preference; whatever feels great. (UD)
- Browser microphone capture on Android 14+ reportedly goes silent about 5 seconds after screen lock. (EC, to verify on device) A pure web app likely can't meet the screen-off requirement.
- Android Auto has no category for third-party voice apps. (EC) Car use instead behaves like a phone call through the car's audio. (UD)

## Service constraints

- Distribution: a self-hosted edition first — each person runs their own instance with their own provider API key; no central service, no assumption that the user runs Tailscale or any tunnel (UD, 2026-12-14; plan `docs/self-hosted.md`). A hosted, web-facing edition follows only if the self-hosted edition has traction (UD, 2026-12-14; plan `docs/hosted-plan.md`). This supersedes the earlier "cloud-hosted backend" line.
- Single user now; a few friends next; possibly public later. (UD)
- No billing until public, but nothing may make billing hard to add later. (UD)
- Accounts and per-user cost metering from the start. Cost data is visible to the admin only, not to ordinary users. (UA)

## Roadmap (not v1)

- Selectable personalities. (UD)
- Vocal writing support, unless it's easy in v1. (UD)
- Listening to a full piece of recorded music and explaining how it works. (UD)
- Billing, when going public. (UD)
- iOS app. (UD)

## Out of scope

- Microtonality. (UD, July 2026)
- Ear training as a feature. (UD, July 2026; reaffirmed by "assistant, not tutor")
- Polyphonic input (playing chords into it). (UD)

## Open, pending research

- Voice layer: speech-to-speech model as a thin front-end versus a speech-to-text plus text-to-speech pipeline; how slow musical reasoning runs while the conversation continues.
- Agent harness: which strong models do what; the deterministic tool set; candidate generation and critique; memory writing.
- Bluetooth: switching between call mode and music mode versus using the phone's mic.
- Phone app shape: native core plus web UI, cross-platform framework, or fully native.
- Rendering: physically modelled guitar versus samples; on-device versus server-rendered audio.
- Humming input: pitch tracking choice.
- Notation and tab rendering.
