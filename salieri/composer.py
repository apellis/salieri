"""The Composer: a strong model with exact-fact tools. Musical judgment lives here, in the model."""
from __future__ import annotations

import copy
import json
import os
import time
from dataclasses import dataclass, field
from typing import Callable

import anthropic

from salieri.api.instruments import instrument_catalog_text
from salieri.music.score import canonicalize

# Admin-only cost bookkeeping. USD per million tokens (input, output, cache read, 5-minute cache write),
# from platform.claude.com/docs/en/about-claude/pricing, read 2026-12-09.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.50),
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-fable-5-2": (8.0, 40.0, 0.20, 10.0),
    # OpenAI (input, output, cached input; no cache-write premium), from benchlm.ai/openai/api-pricing, read
    # 2026-12-11; check platform.openai.com/docs/pricing before relying on these for anything but caps.
    "gpt-6.2-astra": (8.0, 40.0, 0.40, 8.0),
    "gpt-6.2-sol": (2.0, 10.0, 0.10, 2.0),
    "gpt-6-astra": (10.0, 50.0, 1.0, 10.0),
    "gpt-6.1-sol": (2.0, 10.0, 0.10, 2.0),
    "gpt-6-sol": (2.0, 10.0, 0.20, 2.0),
    "gpt-6.1-terra": (1.0, 5.0, 0.05, 1.0),
    "gpt-6-luna": (0.10, 0.50, 0.01, 0.10),
    "gpt-5.6-sol": (5.0, 30.0, 0.50, 5.0),
    "gpt-5.6-terra": (2.0, 12.0, 0.20, 2.0),
    "gpt-5.6-luna": (0.20, 1.20, 0.02, 0.20),
    "gpt-5.5": (5.0, 30.0, 0.50, 5.0),
    "gpt-5.4": (2.50, 15.0, 0.25, 2.50),
    "gpt-5.4-mini": (0.75, 4.50, 0.075, 0.75),
    "gpt-5.4-nano": (0.20, 1.25, 0.02, 0.20),
}
# A model with no known price (a new release, another provider's server) is priced like Opus, so the turn and daily
# spending caps err on the side of stopping early rather than overspending.
UNKNOWN_PRICE = PRICES["claude-opus-5-5"]


def price_for(model: str) -> tuple[float, float, float, float]:
    if model in PRICES:
        return PRICES[model]
    base = max((k for k in PRICES if model.startswith(k + "-")), key=len, default=None)  # dated snapshots
    return PRICES[base] if base else UNKNOWN_PRICE


@dataclass(frozen=True)
class Tier:
    model: str
    effort: str | None  # a reasoning level (providers.LEVELS), or None for a model that doesn't reason
    candidates: int
    max_tokens: int


def tier_for(cost: int) -> Tier:
    """Map the user's qualitative cost slider (0-100) to a routing policy. Users never see this. Two takes by
    default (owner decision, 2026-12-10): three took ~105 s and ~$0.53 at the midpoint, each extra take adding 35-45 s."""
    if cost < 15:
        return Tier("claude-haiku-5-5", "low", 2, 128000)
    if cost < 35:
        return Tier("claude-sonnet-5-5", "medium", 2, 128000)
    if cost < 65:
        return Tier("claude-opus-5-5", "medium", 2, 128000)
    if cost < 85:
        return Tier("claude-opus-5-5", "high", 2, 128000)
    return Tier("claude-fable-5-2", "high", 2, 128000)


def fast_tier_for(cost: int) -> Tier | None:
    """The fast lane that writes candidate A while the main tier writes the rest; None when the main tier is fast
    already. Sonnet medium starts writing in seconds (blind lab, 2026-12-10: ~22 s per turn vs Opus ~85 s)."""
    if cost < 35 or os.environ.get("SALIERI_FAST_LANE", "1") == "0":
        return None
    return Tier("claude-sonnet-5-5", "medium", 1, 128000)


SCORE_FORMAT = """\
Score JSON (what you write; code turns it into exact notes):
{
  "tempo_bpm": 66, "meter": "4/4", "bars": 2,            # "bars" optional; code checks it
  "parts": [{"id": "gtr", "instrument": "steel_guitar", "tuning": "FACGCE"}],
  "events": [
    {"part": "gtr", "t": "0", "d": "4", "chord": "Fmaj9", "shape": "0 0 0 0 0 0", "strum": "down", "vel": 2},
    {"part": "gtr", "t": "4", "d": "1/2", "notes": [{"s": 1, "f": 3, "p": "G4"}]},
    {"part": "gtr", "t": "9/2", "d": "7/2", "notes": [{"s": 4, "f": 0}, {"s": 2, "f": 2, "p": "D4"}], "ring": true}
  ]
}
- t and d are in quarter-note beats from the start of the excerpt, as integers or fractions ("3/2").
- Use instrument IDs from the installed palette below. Score the instruments the user asks for; for broad terms
  such as "horns", choose the actual brass or reeds that fit the idiom. Use playable concert pitches and say so
  if you substitute for a sound that isn't installed. Use piano for an unspecified keyboard part.
- tunings by name (E standard, Drop D, DADGAD, FACGCE, EAEABE, Open E, Bass EADG, Baritone A standard)
  or as a list of open strings low to high, e.g. ["D2","A2","D3","F#3","A3","D4"]. capo: integer, optional.
- Fretted parts: "shape" is frets low string to high string, space-separated, x = not played (and damped).
  Single notes use {"s": string, "f": fret} with string 1 = the HIGHEST-pitched string. Add "p" (the pitch you
  intend, e.g. "Bb3") whenever you can: code checks that the fret really produces it. Spell pitches as you mean them.
- Open strings ring until struck again or damped; fretted notes stop when their duration ends unless "ring": true.
- Non-fretted parts: notes are {"p": "E4"}; a note may carry its own "d" or offset "dt".
- strum: none | down | up. vel: 1 soft, 2 medium, 3 hard. Arpeggiate by writing separate events.
- For requested dynamics write "dyn" on the event or note at each change (ppp, pp, p, mp, mf, f, ff, fff).
  A mark sets that part's level until the next mark, across sections and repeats. Use "dyn" for visible marks,
  including explicit "mf". A p–mf–p arc needs all three changes. Check the submitted score before claiming it.
- For a crescendo or diminuendo add a top-level "hairpins" list. Each item sets both ends of a gradual
  change, e.g. {"part":"keys","t":0,"d":4,"from":"p","to":"mf"} in quarter-note beats. Include "sec" for
  sectioned scores. Keep each span within its section. Avoid overlapping or conflicting dynamics in one part.
- Form: for anything with more than one section, add "sections" (written once each, in order) and "form" (the
  order they are played, repeats included), and give every event "sec" with t counted from that section's start:
  "sections": [{"name": "Intro", "bars": 4}, {"name": "A", "bars": 8, "label": "head"}, {"name": "B", "bars": 8}],
  "form": ["Intro", "A", "A", "B", "A"],
  {"part": "gtr", "sec": "B", "t": "0", "d": "4", "chord": "Cmaj7", "shape": "..."}
  Code plays the form in full, and shows a chord chart per section plus the tab or notes for each section once.
  Write a repeated section once; write a variant (last A with a different ending) as its own section.
"""

SYSTEM = """\
You are Salieri, a musical assistant. You are the user's ear: they describe ideas in words (or hum them), and you
answer mostly with music they can hear. Assume they may not be able to imagine sound from a description.
Who they are (instruments, tunings, tastes, needs) is in personal memory below, when they have it turned on.

How you work:
- Think like a fine composer, arranger and guitarist. Taste and judgment are yours; there is no rulebook.
- Answer with playable, concrete music: real voicings, real lines, real rhythm. For a local question (a chord, a
  voicing, a fill, a transition), a short excerpt that isolates the idea. For a song, a section or a form, write the
  whole thing at full length with sections and a form.
- Candidates are alternative answers to the same request, never pieces of one answer. If they ask for a song with
  a verse, chorus and bridge, every candidate is a complete song with all of them.
- When offering alternatives, make them genuinely different in approach, not inversions or respellings of one idea.
  Give each a short label and a one-line idea in plain words.
- Think about form and construction the way a songwriter does: what each section is for (statement, contrast,
  return, release), where the high point is, proportions, how sections hand over to each other (pickups,
  turnarounds, cadences, a held breath), and how a melody or harmony develops when a section comes back. In a
  piece that already exists, new material fits what is there (key, tempo, existing sections) unless they ask
  otherwise, and you say where in the form it goes.
- Respect the instrument. When a part is for an instrument, it should be playable on it in that tuning. Playability
  is your judgment: code reports exact facts (the pitches frets really produce, fret spans, open strings) and only
  rejects the physically impossible. "Playable but hard" is fine if you say so.
- In open and alternate tunings, open strings ringing against fretted notes is a resource, not a requirement.
- Spoken replies are short and concrete (one to three sentences), because they are spoken aloud. Never claim to play
  or change something you did not put in the submitted candidates.
- Use the tools: call check_scores on your draft candidates, read the facts and fix real mistakes, then submit.
  In submit, point to checked scores with score_ref instead of writing them out again.
- Long pieces (full songs, several sections, several parts): check one candidate's score per check_scores call,
  so each reply stays a manageable size, then submit all of them by score_ref.

What you know about the user (personal memory, piece memory) is background for understanding them, not a brief:
- Answer the current request. If it names a style, artist or reference, use it. If it doesn't, choose freely from
  the whole of music and vary your approaches across turns. Don't steer toward favourites listed in memory.
- Tastes in memory are examples the user gave, not a complete list or a target.
- Don't name artists, genres or remembered facts in replies or ideas unless the user brought them up in this request
  or the conversation is already about them. Describe the music itself.
- No single fact about the user (an artist, a tuning, an instrument, a habit) should shape every answer.

{format}
{profile}"""


TOOLS = [
    {
        "name": "check_scores",
        "description": "Turn draft scores into exact notes and get back errors (impossible or inconsistent) and facts "
                       "(sounding pitches per event, fret spans, open strings, chord-label vs sounding pitch classes, "
                       "length). Call this before submit. Each checked score gets a ref, numbered across the whole "
                       "turn; submit can point to any of them with score_ref.",
        "input_schema": {"type": "object", "properties": {"scores": {"type": "array", "items": {"type": "object"}}},
                         "required": ["scores"]},
    },
    {
        "name": "submit",
        "description": "Finish the turn. Candidates are played to the user, labelled A, B, C in order.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reply": {"type": "string", "description": (
                    "Said aloud before any music plays: plain speech, no tab or fret-number strings, no symbols or "
                    "markup. With several candidates, one or two short sentences on what they share and how they "
                    "differ; don't describe each one, since each candidate's idea is spoken just before it plays. "
                    "With one candidate or none, up to three sentences.")},
                "candidates": {
                    "type": "array",
                    "items": {"type": "object", "properties": {
                        "title": {"type": "string", "description": "2-5 words"},
                        "idea": {"type": "string", "description": (
                            "One plain spoken sentence, said aloud just before this candidate plays: what to listen "
                            "for in it. Don't start with its letter; the app announces that.")},
                        "playing": {"type": "string", "description": (
                            "Your judgment of how it plays on the instrument at this tempo: one short plain sentence, "
                            "e.g. 'Easy, all in first position' or 'The bar 2 stretch is hard on a wide neck at this "
                            "tempo'. Omit for instruments with no physical part (pads).")},
                        "score": {"type": "object"},
                        "score_ref": {"type": "integer", "description": (
                            "Instead of 'score': the ref of a score you checked earlier in this turn. "
                            "Use it whenever the score is exactly what you checked; it saves rewriting it.")}},
                        "required": ["title", "idea"]},
                },
                "adopt": {"type": "string", "description": "Proposal id the user chose to keep, if they chose one."},
                "piece": {
                    "type": "object",
                    "description": "Updates to the piece's memory. Only include what changed.",
                    "properties": {
                        "intent": {"type": "string", "description": "What the user wants the piece to be, in their words"},
                        "add_ideas": {"type": "array", "items": {"type": "string"}},
                        "add_rejected": {"type": "array", "items": {"type": "string"},
                                         "description": "Rejected ideas with the reason"},
                    },
                },
                "remember": {"type": "array", "items": {"type": "string"},
                             "description": "Durable facts about the user that generalize beyond this piece "
                                            "(preferences, instruments, habits). Only when clearly stated or repeated."},
            },
            "required": ["reply", "candidates"],
        },
    },
]


@dataclass
class Usage:
    model: str
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    extra_usd: float = 0.0  # spend the harness reported beyond what these token counts price (reconciliation)

    def add(self, u) -> None:
        self.input += u.input_tokens or 0
        self.output += u.output_tokens or 0
        self.cache_read += getattr(u, "cache_read_input_tokens", 0) or 0
        self.cache_write += getattr(u, "cache_creation_input_tokens", 0) or 0

    @property
    def cost_usd(self) -> float:
        pi, po, pr, pw = price_for(self.model)
        return (self.input * pi + self.output * po + self.cache_read * pr + self.cache_write * pw) / 1e6 + self.extra_usd


@dataclass
class ComposerResult:
    reply: str
    candidates: list[dict]
    adopt: str | None
    piece: dict
    remember: list[str]
    usage: Usage
    rounds: int
    log: list[dict] = field(default_factory=list)


def _check(scores: list[dict]) -> list[dict]:
    out = []
    for i, s in enumerate(scores):
        _score, rep = canonicalize(s if isinstance(s, dict) else {})
        out.append({"index": i, **rep.as_dict()})
    return out


TOO_LONG = ("That was more music than I could write out in one go, even in pieces. Ask for one version at a time, "
            "or one section at a time, and I'll build it up from there.")
CUT_OFF = ("Your last reply hit the output limit before it finished, so it was discarded. Work in smaller pieces: "
           "call check_scores with one score at a time, then submit every candidate by score_ref, and keep the "
           "spoken text short. If it still won't fit, offer fewer candidates.")
MAX_CUT_OFFS = 2
REFUSED = "I can't help with that one."
OVER_BUDGET = "That was taking more work than one turn's budget allows, so I stopped. Try a narrower ask."


def compose(context: str, user_text: str, cost: int, profile: str, progress=lambda s: None,
            client: anthropic.Anthropic | None = None, max_rounds: int = 8, tier: Tier | None = None,
            on_usage: Callable[[Usage], None] = lambda u: None, budget_usd: float | None = None) -> ComposerResult:
    """Run the composer loop. on_usage gets each round's usage as soon as it is billed, so a cancel or an error
    later in the turn never loses what was already spent. budget_usd stops the turn once it has spent that much."""
    tier = tier or tier_for(cost)  # an explicit tier is for experiments (e.g. effort comparisons)
    client = client or anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    score_format = SCORE_FORMAT + "\nInstalled instruments:\n" + instrument_catalog_text(audio_only=True)
    system = SYSTEM.replace("{format}", score_format).replace(
        "{profile}", ("About the user (personal memory):\n" + profile) if profile else "")
    usage = Usage(tier.model)
    messages: list[dict] = [{"role": "user", "content": [
        {"type": "text", "text": context, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": f"User says: {user_text}\n\nOffer up to {tier.candidates} candidates "
                                 f"(fewer if one answer is clearly right, or none if no music is needed)."},
    ]}]
    log: list[dict] = []
    checked_scores: list = []  # every score checked this turn; a score's ref is its index here
    cut_offs = 0
    for rnd in range(1, max_rounds + 1):
        progress("thinking" if rnd == 1 else "revising")
        t0 = time.time()
        with client.messages.stream(
            model=tier.model, max_tokens=tier.max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            tools=TOOLS, messages=messages, output_config={"effort": tier.effort},
        ) as stream:
            resp = stream.get_final_message()
        usage.add(resp.usage)
        this_round = Usage(tier.model)
        this_round.add(resp.usage)
        on_usage(this_round)
        log.append({"round": rnd, "stop": resp.stop_reason, "secs": round(time.time() - t0, 1),
                    "usage": resp.usage.model_dump() if hasattr(resp.usage, "model_dump") else str(resp.usage)})
        if resp.stop_reason == "refusal":
            return ComposerResult(REFUSED, [], None, {}, [], usage, rnd, log)
        if resp.stop_reason == "max_tokens":
            # the last block (often a tool call) is cut off, so nothing in it is usable. Drop the reply and ask
            # again for the same step in smaller pieces; give up with advice only after repeated cut-offs.
            cut_offs += 1
            if cut_offs > MAX_CUT_OFFS:
                return ComposerResult(TOO_LONG, [], None, {}, [], usage, rnd, log)
            last = messages[-1]
            if isinstance(last["content"], str):
                last["content"] = [{"type": "text", "text": last["content"]}]
            last["content"] = [*last["content"], {"type": "text", "text": CUT_OFF}]
            log.append({"round": rnd, "cut_off": cut_offs})
            continue
        messages.append({"role": "assistant", "content": resp.content})
        tool_uses = [b for b in resp.content if b.type == "tool_use"]
        if not tool_uses:
            text = " ".join(b.text for b in resp.content if b.type == "text").strip()
            return ComposerResult(text or "…", [], None, {}, [], usage, rnd, log)
        results = []
        final = None
        for tu in tool_uses:
            if tu.name == "check_scores":
                progress("checking")
                batch = list(tu.input.get("scores", []) or [])
                base = len(checked_scores)
                checked_scores.extend(batch)
                res = [{**r, "index": base + r["index"]} for r in _check(batch)]
                log.append({"round": rnd, "check": res})
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": json.dumps(res)})
            elif tu.name == "submit":
                # work on a copy: resp.content is replayed to the model next round and must stay as it was sent
                cands = copy.deepcopy(tu.input.get("candidates", []) or [])
                bad_refs = []
                for i, c in enumerate(cands):
                    ref = c.pop("score_ref", None)
                    if not c.get("score") and ref is not None:
                        if isinstance(ref, int) and 0 <= ref < len(checked_scores):
                            c["score"] = checked_scores[ref]
                        else:
                            bad_refs.append({"index": i, "errors": [f"score_ref {ref!r} is not the ref of a score "
                                                                      f"checked this turn (0-{len(checked_scores) - 1})"]})
                checked = _check([c.get("score", {}) for c in cands])
                errs = bad_refs + [c for c in checked if c["errors"]]
                if errs and rnd < max_rounds:
                    log.append({"round": rnd, "submit_rejected": errs})
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "is_error": True,
                                    "content": "Not submitted; fix these errors and submit again: " + json.dumps(errs)})
                else:
                    final = {**tu.input, "candidates": cands}
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "content": "ok"})
            else:
                results.append({"type": "tool_result", "tool_use_id": tu.id, "is_error": True, "content": "unknown tool"})
        if final is not None:
            return ComposerResult(final.get("reply", ""), final.get("candidates", []) or [], final.get("adopt"),
                                  final.get("piece", {}) or {}, final.get("remember", []) or [], usage, rnd, log)
        messages.append({"role": "user", "content": results})
        if budget_usd is not None and usage.cost_usd >= budget_usd:
            log.append({"round": rnd, "over_budget": round(usage.cost_usd, 4)})
            return ComposerResult(OVER_BUDGET, [], None, {}, [], usage, rnd, log)
    return ComposerResult("I couldn't get that right; try asking again.", [], None, {}, [], usage, max_rounds, log)
