# salieri-score 0.1: format guide

Salieri scores are exact. Tools report facts about them and never judge the music: taste is yours.

A score has two equivalent forms: JSON (for programs) and draft text (one fact per line, for editing). The server
converts between them without loss and always gives back the canonical form.

## Conventions

- **Positions** are `bar:beat` inside a section. Bars and beats count from 1. The beat unit is the meter's
  denominator: a quarter note in 4/4, an eighth note in 6/8. Fractions are exact: `2+1/2` is halfway through
  beat 2, `1+1/3` a triplet eighth after the downbeat in 4/4.
- **Durations** are fractions of a whole note: `1` whole, `1/2` half, `1/4` quarter, `3/8` dotted quarter,
  `1/8` eighth, `1/12` triplet eighth, `1/16` sixteenth. A note may cross bar lines (ties are drawn for you) but
  not the end of its section.
- **Pitches are sounding (concert) pitch**, with C4 as middle C. Guitar and bass sheet music is written an octave
  above what sounds; this format writes what sounds. In standard tuning the open strings sound E2 A2 D3 G3 B3 E4,
  so open position (frets 0-4) covers E2 to G#4, and a tune that sits on the treble staff around G4-G5 in guitar
  sheet music sounds G3-G4 here.
- **Fretted notes** may give string and fret, pitch, or both. String 1 is the highest. Frets count from the capo.
  With both, they must agree; with one, the server fills in the other (a pitch alone goes on its open string if
  it is one, else the string giving the lowest fret, and a fact `F_PLACED` says so).
- **Spelling is kept.** Write `Db4` or `C#4` as you mean it; the server never respells.
- **Sections** are written once; the **form** says how often and in what order they are played.

## Invariants

A score is valid when it meets every invariant below. A saved version, a render, an export or a canonical
pointer never holds an invalid score. Every other finding is a fact or warning and never blocks anything.

{invariants}

## Draft text

```
salieri-score 0.1
title "Morning Song"
tempo 92
meter 4/4
key G major
part gtr steel_guitar tuning=standard
part bass bass tuning=standard
part keys piano name="Piano"
form |: verse :| tag

section verse "Verse" bars=8
verse 1:1 chord G
verse 1:1 gtr s3f0 G3 1/4 mf let_ring
verse 1:1 bass s4f3 G1 1/2
verse 1:1+1/2 gtr s2f1 C4 1/8 hammer
verse 2:3 keys B4 1/2

section tag "Tag" bars=1
tag 1:1 keys G4 1
```

- The first line is always `salieri-score 0.1`. Then header lines (`title`, `tempo`, `meter`, `key`), one `part`
  line per part, an optional `form` line, then each `section` line followed by its events.
- `part <id> <instrument> [tuning=<name or open strings low to high, comma separated>] [capo=N] [name="..."]`.
- `section <id> ["Display name"] bars=N [tempo=N] [swing=1/3]`.
- Chord line: `<section> <bar:beat> chord <symbol>` (no spaces in the symbol).
- Note line: `<section> <bar:beat> <part> [s<string>f<fret>] [<pitch>] <duration> [dynamic] [flags] [key=value]`.
- Lines are sorted by position, then chords first, then part order, then string (1 first) or pitch (low first).
  Every line is unique, so any line is a safe anchor for an exact-text edit.
- Expressive words: dynamics `ppp pp p mp mf f ff fff`; flags `let_ring palm_mute hammer pull harmonic vibrato
  accent staccato`; settings `slide=up|down|in|out`, `bend=<tones, e.g. 1/2>`, `strum=down|up` (strum spreads
  notes at the same onset). Strum and let_ring are heard on fretted parts.
  Other marks are kept and shown, and a fact
  `F_NOT_RENDERED` says which are not heard yet.
- Write a dynamic after the duration, for example `verse 2:3 keys B4 1/2 mf`, or use `"dyn": "mf"` in JSON.
  It applies to the whole chord and following attacks in that part until the next change, across sections
  and repeats in playing order. Mark the first attack of a repeated section to set its opening level on
  every pass. Distinct marks on simultaneous notes affect just those notes. The score prints changes,
  including explicit mf.
  Older imports can contain `vel=1`, `vel=2` or `vel=3` for playback alone. Written dynamics take precedence.
- For gradual changes use `<section> <bar:beat> <part> hairpin <from> <to> <duration>`.
  For a swell over a held whole note in 4/4, write `verse 1:1 keys hairpin p mf 1/2` and
  `verse 1:3 keys hairpin mf p 1/2` on separate lines alongside the note. In JSON put
  `{"at":"1:1","part":"keys","from":"p","to":"mf","dur":"1/2"}` in that section's `hairpins` list.
  The endpoints supply the printed levels. A hairpin affects the whole part, even between attacks.
  Keep it within one section, split longer changes at section boundaries and match touching levels.
  Do not overlap hairpins in one part or add conflicting dynamics. The target holds until the next
  change. Each repeat plays the same hairpin again.
- A fretted-instrument note sounds for its written duration. `let_ring` lets it ring on: an open string until it is
  struck again, a fretted note until it is struck again or the next chord symbol (where the hand moves).
- Form: section ids in order; `|: ... :|` repeats (twice by default, `:|x3` for three times); `[1 ...] [2 ...]`
  endings right after a repeat (`form intro |: verse chorus :| [1 turn] [2 bridge] outro`); markers `segno coda to_coda fine ds_al_coda ds_al_fine dc_al_coda dc_al_fine`
  at the top level. After a D.S. or D.C., repeats are played once with their last ending.

## JSON

The same score as JSON. Field names match the draft text words.

```json
{"format": "salieri-score/0.1", "title": "Morning Song", "tempo": 92, "meter": "4/4", "key": "G major",
 "parts": [{"id": "gtr", "instrument": "steel_guitar", "tuning": "standard"},
           {"id": "bass", "instrument": "bass", "tuning": "standard"},
           {"id": "keys", "instrument": "piano", "name": "Piano"}],
 "form": [{"repeat": ["verse"]}, "tag"],
 "sections": [{"id": "verse", "name": "Verse", "bars": 8,
               "chords": [{"at": "1:1", "symbol": "G"}],
               "notes": [{"at": "1:1", "part": "gtr", "string": 3, "fret": 0, "pitch": "G3", "dur": "1/4",
                          "dyn": "mf", "let_ring": true}]},
              {"id": "tag", "name": "Tag", "bars": 1,
               "notes": [{"at": "1:1", "part": "keys", "pitch": "G4", "dur": "1"}]}]}
```

Numbers that may be fractions (`dur`, `bend`, `swing`, beats inside `at`) are strings such as `"3/8"`; floats are
refused because they are not exact.

## Findings

Every check result is a finding: `code`, `severity` (`error`, `warning`, `fact`), `at` (section, bar, beat,
part, or a draft line), `message`, `hint`, and for invariants the `rule` text. Codes are stable:
`INV_*` errors break an invariant; `W_*` warnings often signal a slip; `F_*` facts are plain measurements such as
`F_LENGTH`, `F_REACH` (per fretted part: sounding range, notes per string, frets used, open strings, the
widest fret spans among notes that sound together, held notes included; shown in summary), `F_VOICING` (fret span, open strings), `F_CHORD_TONES` (what a chord symbol implies versus what
sounds), `F_PLACED`, `F_EMPTY_SECTION`, `F_DYNAMICS` (first 12 written changes), `F_NOT_RENDERED`.

## Instruments

{instruments}
