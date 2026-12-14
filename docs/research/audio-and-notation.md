# Audio rendering, pitch input and notation/tab tooling — findings

Researched 2026-12-09. Sources were fetched on that date unless noted. License facts for GitHub repos come from the repo's LICENSE file or the GitHub license API, read on 2026-12-09. `[unverified]` marks engineering judgement or claims I could not confirm against a primary source.

## TL;DR

- **Guitar:** use a **hybrid string-aware renderer**:
  - per-string CC0 samples (Meta Steel/Nylon Guitar) for the attack and body;
  - explicit **open vs fretted** rules: open strings ring through chord changes, fretted notes get faster high-frequency damping and are damped at release;
  - a small bank of **Karplus-Strong/waveguide resonators tuned to the current open strings** for sympathetic ring.
  - Keep a pure extended-KS/commuted model as the fallback and for tunings the samples cannot reach (baritone, bass).
- **Piano/keys:**
  - acoustic: SFZ via **sfizz** (BSD-2) with **Salamander Grand** (CC-BY-3.0) or **Meta Piano / Upright KW** (CC0);
  - EP: Greg Sullivan E-Pianos (CC-BY-3.0);
  - I found **no commercially usable free Rhodes sample set** (jRhodes3 is NC);
  - Pianoteq has no public OEM/SDK route.
- **Engine:** one **C++ core** (sfizz plus a custom string model, optionally written in Faust), run **server-side first**. The server renders Opus/AAC files that the client plays and loops. The same core can later be compiled to Android NDK, iOS and WASM for offline/instant playback.
- **Pitch input:**
  - primary: **SwiftF0** (MIT, ONNX, built-in note segmentation, runs in the browser);
  - fallback/ensemble: **RMVPE** (Apache-2.0) or **torchcrepe** (MIT);
  - roadmap (polyphonic): **Basic Pitch** (Apache-2.0).
  - Rhythm quantization must be built in-house.
- **Notation/tab:**
  - **alphaTab** (MPL-2.0) for tab + standard notation + MIDI/GP export on web and Android, cursor-synced to our rendered audio;
  - **music21** (BSD-3) and **mido** (MIT) server-side for MusicXML and MIDI;
  - **svguitar** (MIT) for chord diagrams;
  - ChordPro text format with our own renderer. Avoid GPL ChordSheetJS in a closed client.

---

## 1. Guitar synthesis

### 1.1 What physically distinguishes open from fretted strings (what the renderer must reproduce)

- **Termination loss.** A finger pressing a string to the fret gives near-perfect clamping only normal to the fret. Laterally, the string slides with friction, so the two polarizations decay differently. Direct finger contact "introduces a considerable amount of damping".[4]
  - An open string terminates on the rigid nut, so its upper partials should last longer and sound brighter. The direction is consistent with [4]. The size of the effect for steel strings is `[unverified]`.
- **Fret position matters.** In measured nylon and fluorocarbon strings, attenuation rose further when the string was pressed at the 13th fret rather than the 1st.[5] Phosphor-bronze strings showed less of that increase.[5]
- **Sympathetic resonance.** Undamped open strings are driven through the bridge by the strings that are played. Karjalainen et al. model this explicitly with a coupling matrix between dual-polarization string models.[3]
  - This is the effect that makes open tunings (FACGCE, open E, DADGAD) sound "ringing". It needs an explicit model: samples of isolated notes do not contain it `[unverified]`.

### 1.2 Synthesis options

| Approach | What it gives | Open vs fretted contrast | CPU | Maturity / license |
|---|---|---|---|---|
| **Extended Karplus-Strong (EKS)**: delay line plus pick-direction, pick-position comb, damping, stiffness-allpass, tuning-allpass and dynamic-level filters[1] | Any pitch and any tuning natively; pick position; dynamics | Direct: set a different loop/damping filter per termination (nut vs finger) | Very low: one delay line and a few 1st/2nd-order filters per string `[unverified: no benchmark found]` | Textbook algorithm (Jaffe & Smith via JOS/PASP[1]) |
| **Commuted synthesis**: the body impulse response is folded into the excitation table, then a string loop[2] | Realistic body cheaply; the body filter becomes an "inexpensive lookup table"[2] | As EKS. Body IR can be measured or taken from data sets | Low | JOS/PASP[2]; STK `Guitar` implements commuted synthesis plus basic body coupling[6] |
| **Digital waveguide + sympathetic coupling matrix**[3] | Ringing and sympathetic open strings; two polarizations | Best physically grounded contrast | Low–moderate (12 strings incl. sympathetic) `[unverified]` | Published model;[3] no maintained OSS library found that ships the coupling matrix `[unverified]` |
| **Modal / nonlinear modal** (e.g., 65 measured classical guitars)[10] | Highest physical fidelity | Excellent in principle | High. The authors list a real-time C++/GPU implementation and multi-string coupling as **future work**[10] | Research code;[10] not product-ready |
| **Neural (DDSP) from string-wise MIDI**[11] | Learned realism | Depends on training data | GPU/heavy | Research. Best system MOS 3.38 vs sample-based Ample Guitar 4.08 and natural audio 4.10.[11] Samples beat it |
| **Multisampled per-string libraries** | Most realistic attack/body for standard tuning | Only for the **standard-tuning** open pitches that were recorded (see 1.4) | Low (playback + mixing) | See 1.3 |

Libraries:

- **STK** (Stanford): MIT-style license plus a non-binding request to send back modifications.[7][65] `stk::Guitar` gives N strings, commuted synthesis and body coupling.[6] Its docs warn the waveguide model may be "subject to patents held by Stanford University, Yamaha, and others".[6] The core KS/waveguide patents date from the 1980s–1990s and should have expired by 2026 `[unverified — get a freedom-to-operate check if commercial]`.
- **Faust `physmodels.lib`** has `guitarModel`, `nylonGuitarModel`, `elecGuitarModel`, `openString` (with stiffness and pluck position), `ks` and `modalModel`.[8] Two catches:
  - `guitarModel` is a single string whose pitch changes with string length. It has "no body", and `guitarBody` is marked "not implemented yet".[8]
  - On licensing, Faust-generated code takes the licenses of the input libraries. "When used unmodified, Faust libraries and architecture files are compatible with proprietary, non-open source use".[9]
  - Faust compiles to C++ and WASM, which suits the portable-core goal `[unverified: WASM target not re-checked]`.
- **Commercial SDKs:** I found no off-the-shelf guitar physical-modelling SDK for mobile/web. Applied Acoustics Systems licenses its modelling tech through partnerships (e.g., synth engines for Ableton).[12] Terms, price and availability for a small app are unknown `[unverified]`.

### 1.3 Sample libraries (redistributable in an app)

| Library | Per string / fret? | License | Notes |
|---|---|---|---|
| **Meta Steel Guitar** (Meta Open Sound) | Yes. "Every one of the six strings is captured chromatically across its first 21 frets"; 125 string/note pairs × 3 velocity layers = 375 samples, including the open note of each string (e.g., Low E starts at E2)[14] | **CC0**[13] | 48 kHz/24-bit WAV + OGG; SFZ maps for sfizz.[13] Repo first published Oct 2026[13], so check provenance |
| **Meta Nylon Guitar** | Yes. 6 string zones, 19–20 notes each from the open pitch (E2–B3 on low E … E4–B5 on high E); 3 layers (two picked, one fingerstyle)[15] | **CC0**[13] | No round-robin and no release/muted samples[15] |
| Karoryfer Emilyguitar, Shinyguitar, Black And Green Guitars | Not checked | **CC0**[17] | Electric/archtop; a different tone family |
| FreePats Spanish classical guitar; FreePats clean electric guitars | Not checked | **CC0**[18][19] | Older recordings; filtered for noise[18] |
| Commercial (e.g., Ample Guitar) | Yes | EULA; typically no redistribution inside another app `[unverified]` | Used as the "sample-based baseline" in [11] |

No CC0/CC-BY **bass guitar** or **baritone guitar** per-string set was found in this pass `[gap]`.

### 1.4 Why pure samples cannot do alternate tunings correctly

The Meta sets only contain open strings at **standard** pitches (E2 A2 D3 G3 B3 E4).[14][15] For common alternative tunings:

| Tuning | Open strings not recorded as open | Closest open sample and shift |
|---|---|---|
| Drop D | D2 | low E −2 |
| DADGAD | D2, A3, D4 | E −2, B −2, E −2 |
| FACGCE | F2, C3, C4 | E +1, D −2, B +1 |
| Open E (E B E G# B E) | B2, E3, G#3 | A +2, D +2, G +1 |
| EAEABE | E3, A3 | D +2, G +2 |
| Baritone A standard | all strings | −7 semitones; samples unusable |
| Bass EADG | all strings | needs a bass source |

If the renderer naively picks "any sample at this pitch", an open F2 in FACGCE comes out as a **fretted** E-string fret-1 sample. That erases exactly the contrast that matters. Two ways to keep it:

1. **Retune open-string samples** by resampling within ±2 semitones. This mirrors physical slackening/tightening of the same string `[unverified perceptually; ±1–2 st resampling is commonly acceptable, but timbre and decay-time shift must be tested]`.
2. **Synthesize open strings with EKS/waveguide** at the exact tuning. Optionally excite the model with the sampled attack (a commuted-style hybrid).[2]

### 1.5 Recommendation for guitar

Build a **"string-aware" renderer** whose input is (string, fret, time, velocity, articulation), not MIDI pitch:

1. **Voicing → string/fret assignment** comes from the agent, together with the tuning.
2. **Attack/body** comes from the per-string Meta samples. Open strings use that string's open sample, resampled to the tuning (≤ ±2 semitones). Fretted notes use the sample for that string and fret.
3. **Open/fretted behaviour:**
   - fretted notes get an extra one-pole lowpass with time-varying cutoff, plus damping at note-off or chord change (the finger lifts);
   - open strings ignore chord-change note-offs and ring until re-struck or explicitly muted.
4. **Sympathetic layer:** six EKS resonators tuned to the current open strings. They take a small amount of every played note's output, which approximates the coupling matrix of [3]. This layer sounds the open-tuning "halo" even when the open string isn't picked.
5. **Feel:** strum = per-string onset offsets (≈5–30 ms, direction-dependent) plus velocity taper; fingerpick/arpeggio = pattern templates `[unverified parameter ranges]`.
6. **Fallback/extension:** pure EKS/commuted strings (STK `Guitar` or own code following [1][2]) for baritone, bass and any tuning beyond ±2 semitones.

### 1.6 Server render vs on-device realtime

| | Server render → stream file | On-device realtime |
|---|---|---|
| Latency to first sound | One request round-trip plus render time. A few seconds of plucked-string or sampler audio renders much faster than real time on one server core `[unverified — measure]`. Streaming Opus/AAC adds ~100–300 ms `[unverified]` | Instant once assets are loaded; asset download first (Salamander alone is 394+ MB[21]) |
| Quality | Unlimited sample size and CPU; identical output on every client | Limited by RAM/CPU; varies by device |
| Dev cost | One Linux build; fastest iteration | NDK + iOS + WASM builds, audio-thread work. Oboe (Apache-2.0) on Android[33][66]; AudioWorklet on all browsers including Safari/iOS 14.5+[34] |
| Fit to Salieri's flow | The agent already runs in the cloud and answers in audio; a rendered clip behaves like a TTS chunk. "Play once / loop / compare A vs B" is client-side playback of files with labels | Needed for offline use and live play-along |
| Running cost | CPU-seconds per clip; small next to LLM/STT/TTS cost `[unverified]`. Cache by (voicing, tuning, feel, instrument) hash | None server-side |

**Recommendation:** render on the server for v1. Keep the core in portable C++ so on-device rendering can be added later without a rewrite.

### 1.7 Bluetooth constraint (affects input and output design)

- While a classic Bluetooth headset microphone is active (HFP), audio runs over CVSD (8 kHz) or mSBC (16 kHz). LC3 at 32 kHz is available only with HFP 1.9+ / LE Audio.[36]
- Android's docs say: "Bluetooth classic lowers audio quality when using Bluetooth microphones. With BLE Audio, input and output sampling can reach 32 kHz."[35]
- Whether AirPods use LE Audio on Android is `[unverified; assume not]`.
- **Implication:** do not hold the headset mic open while playing musical examples. Release the mic and let playback return to A2DP media quality, then reopen the mic. If the session must stay in HFP, play a "basic harmony" version (as accepted in testing), e.g., EP/sine-rich timbre without the sympathetic layer `[design suggestion]`.

---

## 2. Piano / EP / Rhodes / synth

### 2.1 Players and engines

| Engine | Format | Platforms | License |
|---|---|---|---|
| **sfizz** | SFZ v1/v2 + ARIA extensions | C++ library; active (commits Dec 2026)[26] | **BSD-2-Clause**. Default deps dr_libs (MIT-0); libsndfile (LGPL-2.1) is optional[26] |
| sfizz-webaudio | sfizz compiled to WASM | Browser demo "requires Chrome or one of its derivatives"[27] | MIT; last updated 2024 — treat as a demo, not a product |
| **FluidSynth** | SF2/SF3 | C; Android builds in CI[28] | **LGPL-2.1**[28]: dynamic linking needed in closed apps; awkward on iOS `[unverified]` |
| **TinySoundFont** | SF2 | Single-header C/C++ | **MIT**[29] |
| js-synthesizer | FluidSynth as WASM | Browser | BSD-3 wrapper[30]; FluidSynth inside stays LGPL `[unverified how this is handled]` |
| SpessaSynth | SF2/DLS/SF3 | Browser/JS | **Apache-2.0**[31] |
| smplr | Own JSON + SF2 | Web Audio | **MIT**.[32] Bundles Splendid Grand and an electric piano (CP80, PianetT, Wurlitzer, TX81Z) built from Greg Sullivan E-Pianos samples[32] |
| WebAudioFont | Own | Browser | **GPL-3.0**[69], so avoid in a closed app |
| Elementary Audio | DSP graph (JS → native/WASM) | Web + native | **MIT** per GitHub[64] (older npm builds were PolyForm/commercial; re-check the version you pin) |

### 2.2 Freely licensed instruments

| Instrument | License | Notes |
|---|---|---|
| **Salamander Grand Piano** (Yamaha C5) | **CC-BY-3.0**[21] | 16 velocity layers, 48 kHz/24-bit, 394+ MB, sampled in minor thirds, with string-resonance releases.[21] Accurate-Salamander (re-tuned) is CC-BY[20] |
| **Meta Piano** (upright) | **CC0**[13] | 88 keys, 4 velocity layers, 352 samples[16] |
| **Upright Piano KW** (FreePats) | **CC0**[23] | SFZ |
| Headroom Piano (Yamaha C3) | CC-BY-4.0[20] | 156 MB |
| VCSL Keys | CC0[20] | Pianos and harpsichords |
| Splendid Grand Piano | listed as "Public Domain"[20] | Provenance not checked `[unverified]` |
| **Greg Sullivan E-Pianos** | **CC-BY-3.0**[20] | 3 EP instruments, 21.5 MB[20] |
| jRhodes3c / jRhodes3d (Rhodes Mark I) | **CC-BY-NC-SA-4.0 / CC-BY-NC-4.0**[20][22] | **Non-commercial: not usable if Salieri is ever commercial** |
| LivingRoom Upright micro | CC-BY-SA-4.0[20] | ShareAlike on the samples |

**Rhodes gap:** no free, commercially usable Rhodes multisample turned up. Options:

- (a) synthesize a tine EP (FM or modal tine+pickup model, e.g., in Faust[8]) `[unverified quality]`;
- (b) license a commercial EP with redistribution rights;
- (c) ask jRhodes' author for a commercial license.

Synth timbres (pads, saw leads) are easy to generate with subtractive/FM DSP in the same core.

### 2.3 Physical-model piano (Pianoteq)

- Pianoteq is ~50 MB and ships for macOS, iOS, Windows and Linux.[24]
- No public SDK/OEM program was found.
- On Modartt's forum, a user (not Modartt staff) says embedding in a commercial device "would require a completely different version of the software" and a separate license.[25] Treat Pianoteq as **negotiation-only and likely prohibitive** `[unverified: no official statement found]`.
- Samples meet the "good sampled piano is enough" requirement.

---

## 3. One portable rendering engine — recommendation

**C++ core = sfizz (BSD-2) + a custom string model (own EKS/waveguide code, STK-derived (MIT-style), or Faust-generated C++).**

- **Now:** run the core as a server renderer. Input is a JSON "performance" (instrument, tuning, string/fret events, feel); output is Opus/AAC/WAV plus MIDI.
- **Later:**
  - Android NDK with Oboe[33];
  - iOS via AVAudioEngine/AUv3 `[unverified fit]`;
  - web via Emscripten → AudioWorklet[34]. sfizz already has an emscripten branch/demo[27], and Faust targets WASM.

Rejected:

- **Web-only (Tone.js/smplr):** fine for a prototype, but iOS/Android background playback with the screen off is weaker in a WebView `[unverified]`, and there is no native path for a custom string model.
- **FluidSynth core:** LGPL-2.1[28], and SF2 is a poorer format than SFZ for articulation scripting.
- **JUCE:** heavy, with a commercial license for revenue above the free tier `[unverified current terms]`.

---

## 4. Monophonic pitch tracking for hummed/sung melodies

### 4.1 Options

| Tracker | Type | Accuracy evidence | Speed / deployment | License |
|---|---|---|---|---|
| **SwiftF0** | Small CNN on STFT | Best overall pitch F1 (0.781) in a 19-tracker, 10-corpus noisy benchmark; tied with RMVPE.[48] On **Vocadito (solo singing)**: 0.847 vs RMVPE 0.862[49] | ~180× real time on one CPU core; streaming needs **176 ms lookahead**; ONNX; in-browser demo via ONNX Runtime Web.[47][48] Parameter counts differ: the Aug 2025 paper reports 95,842 params and ~42× faster than CREPE,[46] while the current README says 14,386 params[47] | **MIT**[47] |
| **RMVPE** | Vocal pitch from mixtures | Vocadito 0.862 (best)[49] | 13.6× real time on one core[48] | Apache-2.0 (reference impl.)[72] |
| **CREPE / torchcrepe** | Supervised CNN on waveform | Overall 0.689/0.691; Vocadito 0.781/0.789[48][49] | 0.4× real time on one core (slow on CPU)[48]; model sizes tiny→full[38]; torchcrepe defaults to Viterbi decoding against octave errors[39] | MIT[38][39] |
| **PESTO** | Self-supervised, 130k params | Overall 0.680; Vocadito 0.759[48][49] | <10 ms latency, streaming VQT[44]; ONNX/JIT export[45] | **LGPL-3.0**[45] |
| **SPICE** | Self-supervised (Google) | Overall 0.602; Vocadito 0.734[48][49] | TF Hub; tutorial converts singing to notes and shows them with OSMD[41][40] | Apache-2.0 code[41] |
| **pYIN** | DSP: probabilistic YIN + HMM[37] | Overall 0.506, last of 18 ranked trackers (noisy conditions); Vocadito 0.653[48][49] | Cheap; librosa implementation (ISC)[68] | Tony (note-level pYIN tool) is **GPL-2.0**[67][50] |
| **Basic Pitch** | Polyphonic notes + pitch bends (Spotify)[42][43] | Overall 0.557 as an F0 tracker[48]; designed for note events, including vocals[43] | TF/CoreML/TFLite/ONNX;[42] JS/TS port for browser[73] | **Apache-2.0**[42] |

Caveats:

- The benchmark[48][49] is maintained by SwiftF0's author, scores averaged noisy/reverberant conditions, and the dataset itself is CC BY-NC-SA.[48]
- **No humming-specific (closed-mouth) benchmark** was found. Vocadito (solo singing) is the closest proxy.[49] Treat humming accuracy as **untested** `[unverified]`.

### 4.2 Note segmentation and rhythm

- SwiftF0 ships `segment_notes`: it holds a pitch for `pitch_hold_ms` (default 80 ms) before splitting off a new note, and splits repeated notes at loudness dips.[47] This is enough for v1 note events.
- pYIN's HMM provides voicing and smoothing.[37] Tony adds note-level HMM segmentation but is GPL.[67]
- **Quantization to rhythm:** no off-the-shelf library found. Proposed in-house pipeline `[design]`:
  1. estimate tempo from a count-in/click or the user's stated tempo;
  2. dynamic-programming alignment of onsets to a metrical grid (prefer simple divisions; penalize tuplets);
  3. snap pitch to the key, and let the agent read back ambiguities ("was that a C or C#?").
- **Placement:** run on the server for v1. The voice audio already goes up for STT, and only one model needs to be maintained. SwiftF0 ONNX can move on-device later.[47]
- Bluetooth: HFP mics capture at 8–16 kHz.[36] F0 of the human voice is well below 2 kHz, but harmonics used for robustness are lost `[unverified impact; test with AirPods]`. Prefer the phone's built-in mic for "hum me the melody" when quality matters.

---

## 5. Notation, tab, chord charts, exports

| Tool | Does | Platforms | License | Fit |
|---|---|---|---|---|
| **alphaTab** | Standard staff + guitar tab + slash + jianpu from one model.[52] Reads GP3–GP8, MusicXML, Capella, alphaTex. Writes GP7+, alphaTex, **MIDI**, audio PCM.[51][52] Built-in SF2/SF3 synth, **or playback synced to an audio file** with a beat-accurate cursor, looping, tempo control[51][52] | JS, .NET, **Kotlin for Android**, from one TypeScript source[51][52] | **MPL-2.0**[52][51] (file-level copyleft: changes to alphaTab files must be published; using it as-is in a closed app is fine `[unverified legal reading]`) | **Primary** for tab + notation. Custom tunings render in tab headers (e.g., "Tune down ½ step") per demo[52] |
| VexFlow | Low-level notation + tab rendering (TS) | Web | **MIT**[53] | Use if alphaTab layout is insufficient; more work |
| Verovio | High-quality engraving; MEI/MusicXML/Humdrum/ABC; tablature support is maturing ("stems and beam for guitar tablature", MEI 5.1 tab features)[55] | C++ / JS / Python / WASM | **LGPL-3.0**[54][70]; usable in commercial closed products if the library terms are met[54] | Second choice for standard notation/lead sheets |
| OpenSheetMusicDisplay | MusicXML in the browser; built on patched VexFlow 1.2.93[56] | Web | **BSD-3**; OSMD Extended (sponsors' build) is closed[56] | Good MusicXML viewer; tab support not checked `[unverified]` |
| LilyPond | Best print engraving (PDF/SVG) | Server CLI | **GPL-3**[57] | Server-side only (no distribution); output files are generally not GPL-encumbered `[unverified legal]` |
| music21 | Build/convert MusicXML, MIDI, analysis | Python server | **BSD-3** (LICENSE file)[62] | Export MusicXML/MIDI from the canonical model |
| mido | MIDI file writing | Python | **MIT**[63] | Lightweight MIDI export |
| MusicXML 4.0 | Interchange format, W3C Community Group report[58] | — | Community Group spec[58] | Lead sheet / notation export |
| ChordPro | Text format for lyrics + chords[61] | — | Format | Chord charts / lead sheets as text |
| ChordSheetJS | Parse/render ChordPro, PDF, chord diagrams[60] | JS | **GPL-2.0**[60] | **Avoid in shipped client code** (browser JS is distributed) |
| svguitar | SVG guitar chord diagrams[59] | JS | **MIT**[71] | Chord boxes. Takes fret/string lists, so it is tuning-agnostic; label the tuning ourselves `[unverified multi-tuning features]` |

**Mobile web performance:** no published benchmarks for alphaTab/OSMD/Verovio on phones `[unverified]`. Test a 32-bar lead sheet + tab on a mid-range Android Chrome. Prefer SVG and render one system at a time.

**Proposed artifact pipeline:**

- canonical server-side model (notes with string/fret, chords, tuning);
- exports: alphaTex/GP7 (alphaTab view), MusicXML (music21), MIDI (mido/alphaTab), ChordPro + svguitar diagrams (chord chart), optional LilyPond PDF.
- Playback in the viewer = alphaTab cursor synced to **our** rendered audio file,[51] not its built-in SoundFont.

---

## 6. Recommendation

### Simplest stack that meets the requirements

1. **Server renderer (C++):**
   - sfizz with Salamander/Meta Piano + Greg Sullivan EPs + Meta Steel/Nylon guitars;
   - a custom string-aware guitar layer (open/fretted rules + EKS sympathetic bank);
   - output: Opus/AAC clips with spoken labels ("A: open FACGCE voicing", "B: same notes fretted"), cached by hash.
2. **Client:** native Android media player (A2DP, screen-off) and web `<audio>`/Web Audio. Loop and compare are client-side.
3. **Pitch input:** SwiftF0 on the server + `segment_notes` + in-house rhythm quantizer.
4. **Artifacts:** alphaTab (web + Android Kotlin) for tab/notation, svguitar + ChordPro for chord charts, music21/mido for MusicXML/MIDI export.

### License risks

| Item | Risk | Action |
|---|---|---|
| Salamander, Headroom, Greg Sullivan | CC-BY: attribution required | Credits screen |
| jRhodes3 | NC: blocks commercial use | Don't ship |
| Meta Open Sound | CC0, but the repo is new (Oct 2026)[13] | Archive a copy and the license |
| alphaTab | MPL-2.0 | Publish any patches to its files |
| Verovio | LGPL-3 | Keep it replaceable/dynamically loaded |
| FluidSynth | LGPL-2.1 | Avoid; use sfizz/TinySoundFont |
| GPL tools (ChordSheetJS, Tony, WebAudioFont, LilyPond) | Copyleft | Server-only or avoid |
| STK waveguide | Old patent notice[6] | Confirm expiry |
| Pianoteq | Not available off the shelf | Skip |

### Riskiest assumptions — test first (in this order)

1. **Can open-tuning voicings sound convincingly different from fretted ones?** Render three pairs, each with identical pitches, as (a) open voicing in the target tuning and (b) the same notes fretted in standard tuning:
   - FACGCE `F2 A2 C3 G3 C4 E4` open;
   - open E `E2 B2 E3 G#3 B3 E4` open;
   - DADGAD `Dsus4` open.

   Run each pair through three renderers: plain samples, hybrid, and pure EKS. A listener judges blind A/B over AirPods (A2DP) and phone speaker. Objective checks per note: T60, spectral-centroid decay and sympathetic energy. **Pass:** the listener reliably picks the open version and prefers the hybrid or EKS output.
2. **Resampling open-string samples by ±2 semitones** (DADGAD, open E) sounds natural, without an obviously "chipmunk/slow" attack.
3. **Humming accuracy:** record ~20 hums and ~20 sung phrases from a user (phone mic and AirPods HFP), run SwiftF0/RMVPE/torchcrepe, and measure note-level accuracy after segmentation and quantization.
4. **Bluetooth mode switching:** after the mic closes, playback returns to A2DP quality quickly on the user's phone, with no clipped first second.
5. **Render latency and cost:** time from request to first audio for a 10 s clip, and CPU-seconds per clip on the target server.
6. **alphaTab on phone:** render time and memory for a 32-bar tab + notation score in Android Chrome and the Kotlin view.

## Sources

[1] https://ccrma.stanford.edu/~jos/pasp/Extended_Karplus_Strong_Algorithm.html
[2] https://ccrma.stanford.edu/~jos/pasp/Commuted_Synthesis.html
[3] https://www.dafx.de/paper-archive/1999/karjalainen2.pdf
[4] https://www.dafx.de/paper-archive/2011/Papers/96_e.pdf
[5] https://www.jstage.jst.go.jp/article/ast/44/3/44_E2244/_pdf
[6] https://ccrma.stanford.edu/software/stk/classstk_1_1Guitar.html
[7] https://ccrma.stanford.edu/software/stk/faq.html
[8] https://faustlibraries.grame.fr/libs/physmodels
[9] https://faustdoc.grame.fr/manual/faq
[10] https://dafx26.mit.edu/assets/papers/DAFx26_paper_40.pdf
[11] https://www.dafx.de/paper-archive/2024/papers/DAFx24_paper_49.pdf
[12] https://www.applied-acoustics.com/industry-partners
[13] https://github.com/facebookincubator/Meta-open-sound
[14] https://github.com/facebookincubator/Meta-open-sound/blob/main/systems/instruments/meta-steel-guitar/README.md
[15] https://github.com/facebookincubator/Meta-open-sound/blob/main/systems/instruments/meta-nylon-guitar/README.md
[16] https://github.com/facebookincubator/Meta-open-sound/blob/main/systems/instruments/meta-piano/README.md
[17] https://sfzinstruments.github.io/guitars
[18] https://freepats.zenvoid.org/Guitar/acoustic-guitar.html
[19] https://freepats.zenvoid.org/ElectricGuitar/clean-electric-guitar.html
[20] https://sfzinstruments.github.io/pianos
[21] https://sfzinstruments.github.io/pianos/salamander
[22] https://sfzinstruments.github.io/pianos/jrhodes3d
[23] https://github.com/freepats/upright-piano-kw
[24] https://www.modartt.com/pianoteq_details
[25] https://forum.modartt.com/viewtopic.php?id=5181
[26] https://github.com/sfztools/sfizz
[27] https://github.com/sfztools/sfizz-webaudio
[28] https://github.com/FluidSynth/fluidsynth
[29] https://github.com/schellingb/TinySoundFont
[30] https://github.com/jet2jet/js-synthesizer
[31] https://github.com/spessasus/SpessaSynth
[32] https://github.com/danigb/smplr
[33] https://developer.android.com/games/sdk/oboe
[34] https://web-platform-dx.github.io/web-features-explorer/features/audio-worklet
[35] https://developer.android.com/develop/connectivity/bluetooth/ble-audio/overview?hl=en
[36] https://aospbooks.github.io/aosp-internal-book/37-bluetooth
[37] https://webspace.eecs.qmul.ac.uk/s.e.dixon/pub/2014/MauchDixon-PYIN-ICASSP2014.pdf
[38] https://github.com/marl/crepe
[39] https://github.com/maxrmorrison/torchcrepe
[40] https://arxiv.org/abs/1910.11664
[41] https://www.tensorflow.org/hub/tutorials/spice
[42] https://github.com/spotify/basic-pitch
[43] https://arxiv.org/abs/2203.09893
[44] https://arxiv.org/html/2508.01488
[45] https://github.com/SonyCSLParis/pesto
[46] https://arxiv.org/pdf/2508.18440v1
[47] https://github.com/lars76/swift-f0
[48] https://github.com/lars76/pitch-benchmark
[49] https://github.com/lars76/pitch-benchmark/blob/main/BENCHMARK.md
[50] https://www.sonicvisualiser.org/tony
[51] https://github.com/CoderLine/alphaTab
[52] https://alphatab.net
[53] https://github.com/vexflow/vexflow
[54] https://book.verovio.org/introduction/licensing.html
[55] https://github.com/rism-digital/verovio/blob/develop/CHANGELOG.md
[56] https://opensheetmusicdisplay.org/about
[57] https://lilypond.org/gpl.html
[58] https://www.w3.org/2021/06/musicxml40
[59] https://omnibrain.github.io/svguitar/docs
[60] https://github.com/martijnversluis/ChordSheetJS
[61] https://www.chordpro.org
[62] https://github.com/cuthbertLab/music21
[63] https://github.com/mido/mido
[64] https://github.com/elemaudio/elementary
[65] https://github.com/thestk/stk
[66] https://github.com/google/oboe
[67] https://github.com/sonic-visualiser/tony
[68] https://github.com/librosa/librosa
[69] https://github.com/surikov/webaudiofont
[70] https://github.com/rism-digital/verovio
[71] https://github.com/omnibrain/svguitar
[72] https://github.com/Dream-High/RMVPE
[73] https://github.com/spotify/basic-pitch-ts
