# Salieri — Voice layer & mobile platform research (as of 2026-12-09)

All sources accessed **2026-12-09**. Citations: `[V#]` voice/models, `[A#]` Android/iOS platform, `[B#]` Bluetooth (source lists at the end).
Tags: **UNVERIFIED** = not confirmed by a primary source (or is my inference); **[anecdotal]** = forum/issue reports; ***calc*** = my arithmetic from published unit prices, not a vendor quote.
Spot-rechecked by the editor: GPT-Live 1.1 pricing and delegation [V2][V3], and the Chromium 5 s background-mic issue [A20].

---

## 0. Summary

| Question | Answer |
|---|---|
| Best voice front-end fit | **OpenAI GPT-Live 1.1** (new in 2026). It's a full-duplex voice model that *delegates* reasoning and tools to your backend over a server sideband. Price is $0.05/min active and $0.02/min standby, so **≈$2.10–3.00/hr** plus backend [V1][V2][V3][V4]. |
| Cheapest close-to-v0 | `gpt-realtime-2.1-mini` over WebRTC with a `?call_id=` server sideband and async function calls. **≈$0.9–1.1/hr if prompt caching holds**, $9–18/hr if it doesn't [V1][V5][V6][V8] *calc* |
| Cheapest overall | Cascade (Deepgram Flux / AssemblyAI STT, then router, then ElevenLabs / Deepgram Aura / Cartesia TTS) on LiveKit Agents or Pipecat: **≈$0.3–1.2/hr** before backend costs, but turn-taking quality is your problem [V20][V21][V23][V28][V36] *calc* |
| Pitch/rhythm from humming via speech models | **No.** Use CREPE/pYIN/Basic Pitch on raw PCM [V30][V31][V32][V34] |
| Native shell needed? | **Yes.** Chrome mutes background mic input to zeros ~5 s after lock/background, and Chromium triaged it as working as intended [A19][A20]. A TWA inherits this. |
| Car | No third-party assistant category in Android Auto. "Conversational templates" (I/O May 2026) **not shipped** as of Car App 1.9.0-alpha03 (2026-10-07) [A15][A16][A17]. Use the phone-call path instead: Core-Telecom VoIP call over BT HFP [A12][A13]. |
| AirPods on Android | No LE Audio listed [B5][B6]. Opening the earbud mic drops to mono HFP [B2]. Whether AirPods negotiate mSBC or CVSD with Android is **UNVERIFIED**. |
| Platform stack | Native Kotlin audio/voice core in a foreground service, plus one web UI (desktop browser, and on Android a Capacitor WebView). Later: a Swift/CallKit core on iOS behind the same UI. |

---

## 1. Voice architectures

### 1.1 Speech-to-speech / voice front-ends — prices

| Model | Audio in / cached / out (per 1M tok) | Notes | Src |
|---|---|---|---|
| `gpt-realtime-2.1` | $32 / $0.40 / $64 (text $4/$24) | Current flagship. Reasoning effort minimal→xhigh, 128k context. | [V1][V10][V38] |
| `gpt-realtime-2.1-mini` | $10 / $0.30 / $20 (text $0.60/$2.40) | | [V1][V11] |
| `gpt-realtime-2`, `gpt-realtime` | same audio rates | Model pages marked *Deprecated*. v0 used 2.1, which is still current. | [V1][V38] |
| **`gpt-live-1.1`** | **$0.05/min active, $0.02/min standby**, billed per second; backend models billed separately | Full duplex. Standby rate applies to WebRTC only. | [V1][V2] |
| `gemini-4-live` (Dec 2026), `gemini-3.8-live` | $3 / no caching / $12 (text $0.75/$4.50) | ~25 audio tok/s. **Context re-billed every turn.** Audio sessions are capped at 15 min unless context-window compression is on. | [V12][V13][V14][V15][V16][V17] |
| Amazon Nova 2/2.5 Sonic | $3 / – / $12 | Tokens/s not published (UNVERIFIED cost/hr) | [V18] |
| xAI Grok Voice | $0.08/min (launched at $0.05) | OpenAI-Realtime-compatible WebSocket, SIP | [V19][V37] |
| Ultravox | $0.05/min | | [V22] |
| ElevenLabs Realtime v1 Mini | $0.08/min + LLM | Vendor claims 620 ms time-to-first-audio | [V23] |
| Hume EVI | **UNVERIFIED**: pricing URL redirects, no rate card found | | [V24] |

**Billing mechanics that matter for an open mic**
- **OpenAI Realtime:**
  - "The entire conversation is sent to the model for each Response."
  - Caching is automatic but "best-effort and not guaranteed".
  - With server VAD, "empty audio doesn't count as input tokens" [V5].
  - User audio is 10 tok/s; assistant audio is 20 tok/s [V5].
- **GPT-Live:**
  - Silence is billed as *active* until `idle_timeout_s` (5–60 s). After that a WebRTC session drops to standby and wakes on speech (`wake_policy`, `vad_threshold`) [V7][V9].
  - Waiting on backend work bills as active. The docs suggest closing the session during long tasks and reseeding it afterwards [V9].
- **Gemini 3.8/4 Live:**
  - "Input tokens are charged the entire time the Live API is listening" (proactive audio).
  - Past tokens are re-processed in each turn [V14].

### 1.2 Per-hour estimates
Scenario: a 1 h session with 15 min user speech, 15 min assistant speech and 30 min silence, assuming 60 turns. *calc*.

| Option | ≈ $/hr (voice layer only) | Assumption sensitivity |
|---|---|---|
| gpt-realtime-2.1 | **2.45** (2.83 at 120 turns) | With no cache hits: $28–54 |
| gpt-realtime-2.1-mini | **0.88** (1.13 at 120 turns) | With no cache hits: $9–18 |
| GPT-Live 1.1 | **2.10–3.00** | 2.10 = 30 min active + 30 min standby; 3.00 = always active |
| Gemini 4/3.8 Live | **1.8–3.5** (120 turns: 3.1–6.5) | The naive per-minute view (~$0.35) understates cost because context compounds [V14] |
| Grok Voice / Ultravox | 4.80 / 3.00 | Whether silence is billed: UNVERIFIED for Grok |
| Cascade | **0.3–1.2** | STT $0.10–0.45, TTS $0.15–0.70 (~900 chars/min assumed, UNVERIFIED), router LLM costs cents. LiveKit Cloud adds $0.60/hr per agent session [V35]. |

These figures exclude strong-model backend costs, which apply to every option.

### 1.3 Cascade components

| Component | Price | Billing / notes | Src |
|---|---|---|---|
| Deepgram Flux STT | $0.0065/min | Billed per second of audio *sent*, so gate the stream with on-device VAD. Built-in end-of-turn detection. | [V20][V28] |
| Deepgram Nova-3 | $0.0048/min (promo) | same | [V20] |
| AssemblyAI STT-3.7-Realtime(-Agent) | $0.30 / $0.45 per hr | Billed per **session time including idle**. Close connections when idle. | [V21] |
| OpenAI `gpt-realtime-whisper` | $0.017/min | | [V1] |
| Google `gemini-3.5-transcribe-live` | ≈$0.009/min | vendor-reported WER 4.0% | [V17][V39] |
| ElevenLabs Flash v2.5 / v4 Turbo TTS | $0.04 per 1k chars | vendor latency claims "~75 ms" / "~100 ms" | [V23] |
| Deepgram Aura-2 TTS | $0.03 per 1k chars | | [V20] |
| Cartesia Sonic-3.6 | ≈$37–50 per 1M chars | | [V29] |
| Gemini 3.8 Flash TTS | $0.00225 per 10 s; **doubles 2027-01-01** | | [V17] |
| LiveKit Agents | Turn detector is multimodal (audio + context); `v1` free on LiveKit Cloud, `v1-mini` runs locally on CPU | | [V28][V35] |
| Pipecat | Smart Turn v3.2: BSD-2, 8 MB CPU model, used with Silero VAD | | [V36] |

### 1.4 Capability matrix

| | OpenAI Realtime 2.1 | OpenAI GPT-Live 1.1 | Gemini 4 / 3.8 Live | Cascade (LiveKit / Pipecat) |
|---|---|---|---|---|
| Transport | WebRTC (ephemeral client secret or server-brokered), WebSocket, SIP [V6][V11] | WebRTC, WebSocket, SIP [V4][V7] | WebSocket. Client-direct via ephemeral tokens [V26]. Native WebRTC: not found (UNVERIFIED). | WebRTC to your own server (LiveKit) or any transport (Pipecat) |
| **Server in loop** | **Sideband:** the server opens `wss://…/v1/realtime?call_id=…` on a client WebRTC call and can `session.update`, receive events and run tools [V6] | **Sideband** `…/v1/live/sessions/{id}/attach`: event replay, **reflected PCM16 24 kHz audio**, append instructions, mute, close [V4] | Proxy through your server, or client-direct. No documented sideband (UNVERIFIED). | Native: the server *is* the agent |
| Long async tool (10–60 s) | Yes. Async function calling: the session continues while a call is pending, then you inject `function_call_output` + `response.create` [V8] | Designed for this. Backend gets `session.delegation.created` and returns via `session.commentary.append` (spoken) or `session.thinking.append` (silent), **≤500 tokens each** [V3] | `NON_BLOCKING` functions with `scheduling` = `INTERRUPT` / `WHEN_IDLE` / `SILENT`. Caveat: on Gemini 4 Live with thinking levels, scheduling is unsupported. `3.1-flash-live-preview` is blocking-only [V12][V16]. | Your code. Framework async-tool APIs not checked (UNVERIFIED). |
| Turn-taking / barge-in | `server_vad` or `semantic_vad` (eagerness), `interrupt_response`. 2.1 claims improved noise and interruption handling [V25][V10] | Full duplex ("can listen while it speaks"), standby wake-on-speech [V2][V7] | Automatic VAD (sensitivity, padding, silence). Client must flush its buffer on `interrupted` [V13][V27] | LiveKit turn detector / Smart Turn + Silero. Quality depends on tuning. |
| Raw audio for pitch tracking | Client tees the mic. Sideband audio not documented (UNVERIFIED). | Sideband reflects PCM [V4] | Proxy mode only | Yes |
| Published latency | No official TTFA number found (UNVERIFIED) | Slower first reply after standby [V7] | "3x faster TTFA" than 3.8 (relative claim) [V16] | Depends on components |

Context: ChatGPT's own Advanced/Standard voice retires 2026-12-11 and moves to GPT-Live [A23][A24]. So OpenAI is dogfooding GPT-Live at scale.

---

## 2. Can speech models hear pitch/rhythm? — No

- No OpenAI or Google doc claims note-level pitch or rhythm transcription. This rests on an absence of evidence, so it is technically UNVERIFIED [V38].
- **PitchBench** (arXiv 2605.26176v2, Nov 2026; synthetic/instrument stimuli, not humming) [V30]:
  - Mean scores: Gemini 3.1 Pro 19.8%, best audio-LLM (Qwen-3.5 Omni Plus) 53.9%, DSP baseline 73.2%, Basic Pitch 75.2%.
  - Pitch identification: Gemini 14.9% vs Basic Pitch 98.7%.
  - Note-timing tasks: Gemini 0–2.5%.
- **MusicListenBench** (arXiv 2611.29375, Nov 2026) [V31]:
  - "Both GPT-Audio models are at chance" on same/different melody judgements.
  - Best commercial model: Gemini 2.5 Pro at 74.2% vs humans at 87%.
- **Design implication:** capture raw PCM (phone-side tee or GPT-Live sideband). Run CREPE [V32] / pYIN [V33] for f0 and Basic Pitch [V34] for notes plus onset segmentation, then pass the result to the strong model as text/MIDI.
- Humming in a pocket over HFP at 8–16 kHz mono is a further degradation. Its effect on f0 accuracy is UNVERIFIED but probably tolerable, since f0 sits well below 4 kHz.

---

## 3. Android screen-off operation

### 3.1 Requirements (primary docs)
- **Foreground service (FGS) types** [A2][A3]. Android 14+ requires a declared type and matching permission, or the app gets a `SecurityException` [A3].
  - `microphone`: needs `FOREGROUND_SERVICE_MICROPHONE` and `RECORD_AUDIO`.
  - `mediaPlayback`.
  - `phoneCall`: needs `MANAGE_OWN_CALLS`.
- **Start conditions:**
  - Android 11+: an FGS started from the background gets **no mic access** [A4].
  - Android 14+: creating a `microphone` FGS from the background throws `SecurityException` [A1].
  - Exemptions: started from a visible activity, a notification/widget tap, a system component, or the `VoiceInteractionService` holder [A1].
  - Disabling battery optimisation does **not** grant mic access [A1].
  - Whether a Quick Settings tile counts as an exemption: UNVERIFIED.
  - → Start the session from a user action and keep the FGS alive for the whole session.
- **Android 15:** audio focus requests fail unless the app is the top app or has an FGS [A5].
- **Android 17** (stable on Pixel 2026-06-16) [A6][A7][A8]:
  - Background playback, focus and volume calls need a non-short FGS.
  - Apps targeting API 37 need that FGS to have while-in-use capability.
  - Failures are **silent**.
  - Telecom VoIP apps are "unlikely to be impacted" [A6].
- **New in Android 17: `MODE_ASSISTANT_CONVERSATION`.** It prioritises `USAGE_ASSISTANT` and needs a user-granted `MANAGE_ASSISTANT_AUDIO` [A9][A39]. Routing to AirPods and eligibility for non-default assistants are UNVERIFIED, but it's worth a spike.
- **Modes and usages:**
  - `MODE_IN_COMMUNICATION` plus `USAGE_VOICE_COMMUNICATION` routes over BT HFP and enables platform AEC.
  - `MODE_NORMAL` plus `USAGE_MEDIA`/`USAGE_ASSISTANT` routes over A2DP [A9][A10][B10].
- **Core-Telecom** (`androidx.core:core-telecom`) [A12]:
  - Setup: `registerAppWithTelecom` → `addCall`; FGS type `phoneCall`; a `CallStyle` notification.
  - Route with `requestEndpointChange()`. **Don't** call `setCommunicationDevice` while using Telecom.
  - BT headsets and Android Auto can answer and hang up.
  - Android Auto shows an in-call view "powered by your app's telecom integration". The templated CALLING category is beta, internal/closed Play tracks only [A13].
  - Caveat: a long-lived self-managed "call" can conflict with real calls. A 2023 ChatGPT report says it blocked normal calls over car BT [A26] [anecdotal].

### 3.2 ChatGPT Android reference behaviour
- **Background conversations** (Settings → Voice): voice continues "while using other apps or while your phone is locked" [A23].
- Since 2026-08-07, ChatGPT detects inactive background sessions and ends them [A24].
- Lock-screen Live Activity is iOS-only [A24].
- **Car:** CarPlay supported since 2026-04-02. **No Android Auto app** [A24][A25].
- Whether Android presents it as a call (Telecom/CallStyle) is undocumented (**UNVERIFIED**). Reports [anecdotal]:
  - car BT treated it as a phone call [A26]
  - "phone-call sound" / muffled buds over headphones, and music not resuming [B20]
  - Together these suggest communication mode/HFP.

### 3.3 Browser / PWA
- **Microsoft ACS WebJS known issue:** on Android 14, outgoing audio disappears ~5 s after the browser is backgrounded or the screen locks [A19].
- **Chromium 40282141:**
  - Reproduced on Android 14/16 with Chrome 143 (Jan 2026).
  - Background `getUserMedia` records zeros and output dies after ~5 s.
  - Triaged as working as intended [A20].
- I found no Twilio/LiveKit/Daily page stating the 5 s figure. The claim's "2026 SDK page" is most likely the ACS page (UNVERIFIED match).
- A TWA is Chrome-rendered, so the same behaviour applies [A28] (inference).
- WebView `getUserMedia` while the host app holds an FGS: **UNVERIFIED**. Treat it as unsupported and keep audio native.

### 3.4 Hybrid stacks

| Stack | Android core | iOS later | Desktop web | Verdict |
|---|---|---|---|---|
| **Kotlin FGS core + web UI (Capacitor WebView)** | Kotlin: Telecom, mic, WebRTC, playback | Swift core (CallKit, AVAudioSession) + same web UI | same UI, free | **Recommended.** UI shared 3×, audio core written twice (small, platform-specific anyway). A Capacitor FGS plugin exists [A27]. Core-Telecom needs a custom plugin (no existing wrapper found, UNVERIFIED). |
| TWA + native service in the same APK | native | n/a | PWA | Weaker native↔web bridge, no iOS path |
| React Native | native modules / WebRTC SDKs (e.g. Stream uses an FGS on Android, CallKit on iOS [A37]) | yes | RN-web | More UI rework for desktop |
| Flutter | platform channels | yes | Flutter web | Same native-core requirement |
| KMP / Compose MP | Kotlin | shared logic via Kotlin/Native | Compose web (Wasm) is **Beta** [A30][A31] | Good for sharing the voice state machine between the two native cores. UI on web is riskier. |

### 3.5 iOS (brief)
- **Background modes:** `UIBackgroundModes` `audio` + `voip` [A32].
- **Audio session:** `AVAudioSession` `.playAndRecord` + `.voiceChat` turns on Bluetooth HFP and voice processing (AEC/AGC) [A33].
- **CallKit:** use `CXStartCallAction`. Activate audio only in `didActivate` [A34][A36].
- **Recording when locked:**
  - Recording started in the foreground continues when locked.
  - Starting it from the background fails with `cannotStartRecording` [A35] (developer forum report; Apple's normative statement UNVERIFIED).
  - So start the session in the foreground or via CallKit.
- **AirPods on iPhone:** they use AAC-ELD voice and can keep high-quality output [B9][B10] [secondary/anecdotal]. iOS may be *easier* than Android for audio quality.

---

## 4. Bluetooth: open mic + good music over AirPods on Android

### 4.1 Facts
- **Profile switch:** opening the earbud mic moves classic BT from A2DP (stereo AAC) to HFP/SCO (mono). Discord calls it "a known limitation of the Bluetooth standard that affects all apps with voice call support" [B2][B1].
- **HFP codecs:** CVSD (8 kHz), mSBC (16 kHz, HFP 1.6), LC3-SWB (32 kHz, HFP 1.9) [B3][B4]. Android 17 prefers LC3 > mSBC > CVSD [B7].
- **AirPods Pro 3 / AirPods 4:** spec pages list only "Bluetooth 5.3", with no LE Audio, LC3 or Auracast [B5][B6]. So assume no LE Audio and no LC3-SWB.
- **AirPods HFP codec with Android (mSBC vs CVSD): UNVERIFIED.** Only anecdotes say the mic sounds much worse than on iPhone [B8].
  - How to settle it: enable the HCI snoop log, capture the eSCO setup, and read the air mode in Wireshark [B11].
- **Pixel 10 Pro Fold:** Bluetooth 6 [B17]. LE Audio-capable by inference (Pixel 8+) [B18], which doesn't matter with AirPods.

### 4.2 APIs and switching
- `setCommunicationDevice` / `clearCommunicationDevice` (API 31). `startBluetoothSco` is deprecated since **API 34**. The SCO broadcasts and `setBluetoothScoOn` are deprecated in API 37 [A9][B10].
- **Flow** [B12]:
  1. `setCommunicationDevice`
  2. wait for `OnCommunicationDeviceChangedListener` (a `true` return only means the request was accepted)
  3. `clearCommunicationDevice`
- Android 17 "Audio Managed SCO": SCO starts as a side effect of a stream routed to SCO plus the mode. It blocks a concurrent A2DP patch [B7].
- **Switch latency:**
  - HFP↔A2DP ≈ **0.8–1.2 s** on good buds, **>2 s** on cheap ones [B13] [anecdotal].
  - The BT mic can then deliver zeros for **2.5–3 s** [B14] [anecdotal].
  - Fast Pair certification allows ≤3 s in ≥75% of cases [B15].
  - AirPods-on-Fold figures are unmeasured.
- **Phone mic + A2DP output works only outside communication mode.** Once `MODE_IN_COMMUNICATION` is set, `AudioRecord` gets moved to the SCO headset. Google marked this working as intended [B16] [issue-tracker report].
- **Echo cancellation:**
  - Platform AEC is only guaranteed on the `VOICE_COMMUNICATION` path [B19].
  - A2DP latency is long and variable (369 ms average for AAC on Android in one test) [B21], so do in-app AEC against your own rendered output reference (e.g. WebRTC AEC3).
  - Sealed earbuds produce little acoustic echo. Open-fit AirPods 4 leak more [B22].

### 4.3 Strategies

| Strategy | Music | Barge-in during music | Mic in pocket | Switch cost |
|---|---|---|---|---|
| A. HFP always | Mono 8/16 kHz: **unacceptable** | full duplex, platform AEC | good (earbud beamforming) | 0 |
| B. HFP to talk, A2DP for examples | full | half-duplex (stem press or phone mic) | good while talking | ~1–3 s each way + mic warm-up |
| **C. Phone built-in mic + A2DP always** | full | full duplex with in-app AEC | **unknown: muffling, rustle, wind** | 0 |
| D. AirPods mic via Apple AAP channel (LibrePods, reverse-engineered) | full | full | good (AAC-ELD) | 0, but fragile; firmware has broken it [B23] |
| Car: Telecom/HFP call | HFP mono unless the call is held for examples | per car | car mic, good | ~1–3 s |

**Recommendation:**
1. **Default to C.** Output is always `USAGE_MEDIA`/`USAGE_ASSISTANT` over A2DP. Never set comm mode. Capture with `AudioRecord` + `setPreferredDevice(BUILTIN_MIC)`, run in-app AEC/noise suppression, and duck playback while the user speaks.
2. **Automatic fallback to B** when phone-mic SNR or ASR confidence stays low.
3. **In the car, use B/Telecom by design.**
4. **Track D as R&D.**

Both the platform researcher and the BT researcher flagged the same thing: whether a pocketed phone mic is good enough is *the* open question. It decides between C and B.

---

## 5. Recommended stacks

All three share the same platform layer:
- a native Kotlin core in a user-started FGS (`microphone|mediaPlayback`, plus `phoneCall` via Core-Telecom for car mode)
- a web UI shared by desktop and a Capacitor WebView
- on-device or server pitch tracking on raw PCM
- a strong-model harness in the cloud backend

| # | Voice layer | Cost (voice only) | Pros | Cons |
|---|---|---|---|---|
| **1** | **GPT-Live 1.1 + client delegation + server sideband**. Phone talks WebRTC; the server mints the session, attaches a sideband, runs 10–60 s music reasoning, and returns via `commentary.append`. | $2.10–3.00/hr | Built for "cheap voice in front, your own models behind". Full duplex. Standby billing. Reflected PCM on the sideband. Same tech ChatGPT voice now uses. | Billed by duration (noise wakes it). 500-token append cap means results must be summarised for speech. New product with little field evidence. OpenAI lock-in. |
| **2** | **gpt-realtime-2.1-mini** (escalate to 2.1 if needed) over WebRTC + `?call_id=` sideband + async function calls | ≈$0.9–1.1/hr with caching; $9–18 without | Closest to v0 (minimal rewrite). Cheapest S2S. Semantic VAD. | Cost depends on best-effort caching. Every false VAD trigger re-reads context. Needs session-length / context-truncation management. |
| **3** | **Cascade on LiveKit Agents (or Pipecat)**: Deepgram Flux STT → small router LLM → ElevenLabs Flash / Aura-2 TTS; server-hosted agent | ≈$0.3–1.2/hr (+$0.60 on LiveKit Cloud) | Vendor-neutral. Server natively in the loop. Raw audio available. Swap any part. Billing friendly to multiple users later. | You own turn-taking and barge-in quality. More engineering. Extra hop of latency. |

Gemini 4 Live is a credible alternative for #2 because of its explicit async scheduling. But it has no caching, context compounds every turn, sessions cap at 15 min without compression, and it is WebSocket-only, so it's second choice.

**Suggested path:** build the native core transport-agnostic, so the voice provider is swappable. Spike #1 against #2 on device. Keep #3 as the fallback / cost floor.

## 6. Riskiest assumptions — on-device spikes (Pixel 10 Pro Fold + AirPods)
1. **Pocket phone-mic quality** while walking and in wind (ASR WER, VAD false triggers, pitch-tracker accuracy) vs the AirPods HFP mic. This decides C vs B.
2. **HFP↔A2DP switch latency and glitches with AirPods on the Fold.** Also which HFP codec gets negotiated (HCI snoop).
3. **Screen-off survival for 60+ min:** FGS + WebRTC with the screen off, Doze, Android 17 background-audio hardening, behaviour after a phone call interrupts.
4. **In-app AEC** with A2DP's variable ~150–400 ms latency: can the user barge in over music or TTS without self-triggering?
5. **Car:** a Core-Telecom self-managed call on a car head unit. Does it show as a call, and can the call go inactive or on hold so examples play over A2DP? Also interaction with real incoming calls, and a sideloaded APK (no Play track).
6. **GPT-Live standby economics with an open mic** (does ambient noise keep it active?) and the 500-token result-injection UX. For #2: real cache-hit rate over a 1 h session.
7. **`MODE_ASSISTANT_CONVERSATION` (Android 17):** is it grantable to Salieri, and how does it route to AirPods?
8. **WebView getUserMedia under an FGS** (expected to fail; confirms audio must stay native).

---

## Sources (all accessed 2026-12-09)

**Voice [V]**
- V1 OpenAI pricing — https://developers.openai.com/api/docs/pricing.md
- V2 gpt-live-1.1 model page — https://developers.openai.com/api/docs/models/gpt-live-1.1.md
- V3 GPT-Live delegation — https://developers.openai.com/api/docs/guides/live-delegation.md
- V4 GPT-Live server controls / sideband — https://developers.openai.com/api/docs/guides/voice-server-controls
- V5 Realtime cost guide — https://developers.openai.com/api/docs/guides/voice-latency-cost.md?api=realtime
- V6 Realtime sideband (`call_id`) — https://developers.openai.com/api/docs/guides/voice-server-controls.md?api=realtime
- V7 GPT-Live sessions/standby — https://developers.openai.com/api/docs/guides/live-conversations.md
- V8 Realtime async function calling — https://developers.openai.com/blog/realtime-api
- V9 GPT-Live cost guide — https://developers.openai.com/api/docs/guides/voice-latency-cost.md?api=live
- V10 gpt-realtime-2.1 — https://developers.openai.com/api/docs/models/gpt-realtime-2.1
- V11 gpt-realtime-2.1-mini — https://developers.openai.com/api/docs/models/gpt-realtime-2.1-mini.md ; WebRTC guide https://developers.openai.com/api/docs/guides/voice-webrtc.md
- V12 Gemini Live tools — https://ai.google.dev/gemini-api/docs/live-api/tools ; https://ai.google.dev/gemini-api/docs/models/gemini-3.8-live
- V13/V14 Gemini Live best practices & billing — https://ai.google.dev/gemini-api/docs/live-api/best-practices
- V15 Gemini session management — https://ai.google.dev/gemini-api/docs/live-api/session-management
- V16 Gemini 4 Live — https://ai.google.dev/gemini-api/docs/models/gemini-4-live
- V17 Gemini pricing — https://ai.google.dev/gemini-api/docs/pricing
- V18 Bedrock pricing — https://aws.amazon.com/bedrock/pricing/
- V19 Grok Voice launch — https://grok.com/news/grok-voice-agent-api
- V20 Deepgram pricing — https://deepgram.com/pricing
- V21 AssemblyAI pricing — https://www.assemblyai.com/pricing.md
- V22 Ultravox pricing — https://www.ultravox.ai/pricing
- V23 ElevenLabs API pricing — https://elevenlabs.io/pricing/api
- V24 Hume pricing (redirect) — https://www.hume.ai/pricing
- V25 Realtime VAD — https://developers.openai.com/api/docs/guides/realtime-vad.md
- V26 Gemini ephemeral tokens — https://ai.google.dev/gemini-api/docs/live-api/ephemeral-tokens
- V27 Gemini Live capabilities — https://ai.google.dev/gemini-api/docs/live-api/capabilities
- V28 LiveKit turn detector — https://docs.livekit.io/agents/logic/turns/turn-detector.md
- V29 Cartesia pricing — https://www.cartesia.ai/pricing
- V30 PitchBench — https://arxiv.org/html/2605.26176v2
- V31 MusicListenBench — https://arxiv.org/html/2611.29375v1
- V32 CREPE — https://arxiv.org/abs/1802.06182
- V33 pYIN — https://ieeexplore.ieee.org/document/6853678
- V34 Basic Pitch — https://github.com/spotify/basic-pitch
- V35 LiveKit pricing — https://livekit.com/pricing
- V36 Pipecat Smart Turn — https://github.com/pipecat-ai/smart-turn
- V37 xAI models / S2S docs — https://docs.grok.com/developers/models ; https://docs.grok.com/developers/model-capabilities/audio/speech-to-speech
- V38 OpenAI GPT-Realtime-2 post (2026-05-07) — https://openai.com/index/advancing-voice-intelligence-with-new-models-in-the-api/
- V39 Google blog, Gemini 3.8 Live (2026-09-15) — https://blog.google/innovation-and-ai/technology/developers-tools/build-real-time-voice-applications-gemini-audio/

**Android/iOS [A]**
- A1 https://developer.android.com/develop/background-work/services/fgs/restrictions-bg-start
- A2 https://developer.android.com/develop/background-work/services/fgs/service-types
- A3 https://developer.android.com/develop/background-work/services/fgs/changes
- A4 https://developer.android.com/about/versions/11/privacy/foreground-services
- A5 https://developer.android.com/about/versions/15/behavior-changes-15
- A6 https://developer.android.com/about/versions/17/changes/bg-audio
- A7 https://developer.android.com/about/versions/17/behavior-changes-17
- A8 https://android-developers.googleblog.com/2026/06/Android-17.html (search snippet)
- A9 https://developer.android.com/reference/android/media/AudioManager
- A10 https://developer.android.com/reference/android/media/AudioAttributes
- A12 https://developer.android.com/develop/connectivity/telecom/voip-app/telecom
- A13 https://developer.android.com/training/cars/communication/calling
- A15 https://developer.android.com/jetpack/androidx/releases/car-app
- A16 https://android-developers.googleblog.com/2026/05/android-for-cars-unifying-platforms-premium-experiences.html
- A17 https://developer.android.com/training/cars/whats-new
- A19 https://learn.microsoft.com/en-us/azure/communication-services/concepts/voice-video-calling/known-issues-webjs
- A20 https://issues.chromium.org/issues/40282141
- A23 https://help.openai.com/en/articles/20001274-voice-mode-faq
- A24 https://help.openai.com/en/articles/6825453-chatgpt-release-notes
- A25 https://www.androidauthority.com/chatgpt-apple-carplay-vs-android-auto-3653922/
- A26 https://community.openai.com/t/android-app-bug-when-connecting-to-chevy-bolt-using-bluetooth-and-the-new-voice-feature/402876
- A27 https://capawesome.io/docs/sdks/capacitor/android-foreground-service/
- A28 https://developer.chrome.com/docs/android/trusted-web-activity
- A30 https://kotlinlang.org/docs/multiplatform/supported-platforms.html
- A31 https://kotlinlang.org/docs/multiplatform/faq.html
- A32 https://developer.apple.com/documentation/xcode/configuring-background-execution-modes
- A33 https://developer.apple.com/documentation/avfaudio/avaudiosession/mode-swift.struct/voicechat
- A34 https://developer.apple.com/documentation/callkit/making-and-receiving-voip-calls
- A35 https://developer.apple.com/forums/thread/725361
- A36 https://github.com/livekit-examples/swift-example-collection/blob/main/callkit/README.md
- A37 https://getstream.io/video/docs/react-native/guides/keeping-call-alive/
- A39 https://developer.android.com/reference/android/Manifest.permission

**Bluetooth [B]**
- B1 Vivox profile comparison — https://docs.vivox.com/v5/general/core/5_19_0/en-us/Core/developer-guide/android/bluetooth-profile-comparison.htm
- B2 Discord known issue — https://support.discord.com/hc/en-us/articles/19850083499159--Known-Issue-Audio-Quality-Drops-When-Joining-A-Call
- B3 AOSP internals book (BT) — https://aospbooks.github.io/aosp-internal-book/37-bluetooth/
- B4 Espressif HFP-AG README — https://github.com/espressif/esp-idf/blob/master/examples/bluetooth/bluedroid/classic_bt/hfp_ag/README.md
- B5 AirPods Pro 3 specs — https://apple.com/airpods-pro/specs/
- B6 AirPods 4 specs — https://support.apple.com/en-gb/121204 ; https://support.apple.com/en-gb/121203
- B7 AOSP SCO audio management (Android 17) — https://source.android.google.cn/docs/core/audio/sco-audio-mgmt
- B8 Anecdotes — https://www.reddit.com/r/airpods/comments/yv5ayr/ ; https://arstechnica.com/civis/threads/airpods-pro-2-2-way-audio-quality.1495747/
- B9 AAC-ELD on AirPods — https://www.ithinkdiff.com/apple-upgraded-airpods-pro-speech-codec-aac-eld/
- B10 LibrePods — https://github.com/librepods-org/librepods ; AudioManager ref https://developer.android.com/reference/android/media/AudioManager
- B11 Dev options / HCI snoop — https://developer.android.com/studio/debug/dev-options.html
- B12 BLE audio AudioManager guide — https://developer.android.com/develop/connectivity/bluetooth/ble-audio/audio-manager
- B13 SCO handshake timing — https://www.procrastinator.fyi/en/writings/android-bt-sco-handshake
- B14 BT mic recipe — https://github.com/jooray/android-bluetooth-microphone/blob/main/SKILL.md
- B15 Fast Pair audio switch certification — https://developers.google.com/nearby/fast-pair/audio-switch-certification-guideline
- B16 Issue tracker (mic moved to SCO in comm mode) — https://issuetracker.google.com/issues/562108909
- B17 Pixel 10 Pro Fold specs — https://store.google.com/product/pixel_10_pro_fold_specs?hl=en-US
- B18 Google LE Audio/Auracast blog — https://blog.google/products-and-platforms/platforms/android/le-audio-auracast-support/
- B19 AOSP pre-processing — https://source.android.com/docs/core/audio/implement-pre-processing ; https://developer.android.com/reference/android/media/audiofx/AcousticEchoCanceler
- B20 ChatGPT/Gemini audio anecdotes — https://xdaforums.com/t/chatgpt-audio-quality-bluetooth-on-android-12.4696167/ ; https://community.openai.com/t/feature-request-improve-android-voice-mode-audio-focus-handling/1424355 ; https://discuss.ai.google.dev/t/gemini-a-constant-slew-of-current-issues-and-bugs-thoughts/60571
- B21 A2DP AAC latency test — https://lab.blafili.com/codecs/aac
- B22 AEC & AirPods — https://www.forasoft.com/learn/audio-for-video/articles-audio/aec-on-bluetooth-speakerphone-airpods
- B23 LibrePods Android / firmware breakage — https://github.com/librepods-org/librepods/tree/main/android ; https://github.com/librepods-org/librepods/issues/782
