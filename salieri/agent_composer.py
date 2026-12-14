"""The composer as an agent: it writes each candidate as a variant in the MCP workspace, editing a persistent draft
section by section, and finishes by submitting refs to saved versions. The harness is behind salieri.runner, the
instructions are in composer_prompt.md, and the music tools are the public salieri MCP server."""
from __future__ import annotations

import json
import pathlib
import re
import threading
from typing import Callable

from salieri.api.scoredoc import check_text
from salieri.api.findings import errors
from salieri.api.workspace import REF_RE, Workspace, WorkspaceError
from salieri.composer import OVER_BUDGET, REFUSED, ComposerResult, Tier, Usage
from salieri.runner import AppTool, ClaudeAgentRunner, Runner, RunSpec

PROMPT_FILE = pathlib.Path(__file__).resolve().parent / "composer_prompt.md"
FAST_ONLY = "Here's a first idea. I couldn't finish the others this time; ask again for more."
NO_SUBMIT = "I worked on it but didn't finish an answer this time. Try again, or ask for something smaller."

SUBMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string", "description": (
            "Said aloud before any music plays: plain speech, no tab or fret-number strings, no symbols or markup. "
            "With several candidates, one or two short sentences on what they share and how they differ; don't "
            "describe each one, since each candidate's idea is spoken just before it plays. With one candidate or "
            "none, up to three sentences. When the user asked to understand something (how a piece works, why), "
            "the reply is the explanation: up to about two short spoken paragraphs.")},
        "candidates": {"type": "array", "items": {"type": "object", "properties": {
            "ref": {"type": "string", "description": "A saved version, e.g. p_1a2b3c4d/t7a@1."},
            "title": {"type": "string", "description": "2-5 words"},
            "idea": {"type": "string", "description": "One plain spoken sentence: what to listen for. Don't start "
                                                      "with its letter; the app announces that."},
            "playing": {"type": "string", "description": "Your judgment of how it plays on the instrument at this "
                                                         "tempo, one short plain sentence. Omit for pads."},
            "kind": {"type": "string", "enum": ["proposal", "example"], "description": (
                "proposal (default): a version of the piece the user can accept as the new current version. "
                "example: music that only illustrates an answer (a comparison, a demonstration of a concept, a "
                "reference), never a version of their piece; the user isn't asked to accept it.")}},
            "required": ["ref", "title", "idea"]}},
        "adopt": {"type": "string", "description": "Proposal id the user chose to keep, if they chose one."},
        "piece": {"type": "object", "description": "Updates to the piece's memory. Only include what changed.",
                  "properties": {"intent": {"type": "string"},
                                 "add_ideas": {"type": "array", "items": {"type": "string"}},
                                 "add_rejected": {"type": "array", "items": {"type": "string"}}}},
        "remember": {"type": "array", "items": {"type": "string"},
                     "description": "Durable facts about the user that generalize beyond this piece. Only when "
                                    "clearly stated or repeated."},
    },
    "required": ["reply", "candidates"],
}

PRESENT_SCHEMA = {
    "type": "object",
    "properties": {k: SUBMIT_SCHEMA["properties"]["candidates"]["items"]["properties"][k]
                   for k in ("ref", "title", "idea", "playing", "kind")},
    "required": ["ref", "title", "idea"],
}
PRESENT_DESCRIPTION = ("Play one finished candidate to the user right away, while you work on the others. Give a "
                       "saved, valid version of this turn's variant. Candidates are lettered A, B, C in the order "
                       "you present them.")
LIVE_NOTE = """
Time to first sound matters most: the user is waiting to hear something.
- Decide only candidate A before you start: plan the others after A is presented, not up front. Keep the first
  plan short; you can refine A once the user is listening to it.
- Write your first candidate completely, save_version it and call present before starting any other candidate.
  Then the next one, present it, and so on. Finish with submit listing every candidate (presented ones included).
- When they ask to understand something, call explain with the explanation before you write any music: they
  read it while the music is being written. Your submit reply then only introduces the candidates.
- Write a whole section per write_draft call rather than a few lines at a time.
- Don't try ideas out with check_score first: fork A's variant and write straight into it. Every edit and write
  returns the check report, so errors show up as you go.
"""

OPEN_SCHEMA = {"type": "object", "properties": {"piece": {"type": "string", "description": (
    "The id of one of the user's saved pieces, from the saved pieces list in the context (e.g. p_20261210_abc123).")}},
    "required": ["piece"]}
OPEN_DESCRIPTION = ("Open one of the user's saved pieces in this session, when they ask to work on it. Only in a "
                    "session with no work of its own yet. Returns the piece's workspace id, its kept version and "
                    "this turn's variant names in it; write this turn's candidates there.")

EXPLAIN_SCHEMA = {"type": "object", "properties": {"text": {"type": "string", "description": (
    "The explanation, in plain spoken sentences: big picture first, then telling details, then other ways it has "
    "been heard or played. Up to about two short paragraphs; no symbol strings or tab.")}}, "required": ["text"]}
EXPLAIN_DESCRIPTION = ("Show the user your explanation right away, when they asked to understand something (how a "
                       "song or progression works, why). Call it once, before writing music.")

_WHAT = {"edit_draft": "Writing", "write_draft": "Writing", "transform_draft": "Reworking", "fork_variant": "Starting",
         "save_version": "Saving", "check_score": "Checking", "read_draft": "Reading", "render_audio": "Listening to",
         "present": "Ready:", "submit": "Finishing",
         "explain": "Explaining"}


def describe(tool: str, args: dict) -> str:
    """Plain words for what the composer is doing, e.g. 'Writing the chorus of B'."""
    what = _WHAT.get(tool)
    if what is None:
        return "Thinking"
    if tool == "submit":
        return what
    variant = str(args.get("variant") or args.get("name") or "")
    ref = str(args.get("ref") or args.get("piece") or "")
    m = re.search(r"/t\d+([a-z])", ref) or re.fullmatch(r"t\d+([a-z])", variant)
    letter = m.group(1).upper() if m else ""
    if tool == "present":
        return f"{letter} is ready" if letter else "One is ready"
    section = args.get("section")
    if what == "Writing" and section and letter:
        return f"Writing {'section ' + section if len(section) <= 2 else 'the ' + section} of {letter}"
    return f"{what} {letter}".strip() if letter else f"{what}…" if what != "Checking" else "Checking the notes"


def system_prompt(profile: str, live: bool = False) -> str:
    from salieri.api.server import guide_text  # the same text the MCP resource serves
    base = PROMPT_FILE.read_text() + (LIVE_NOTE if live else "")
    base += "\n\n" + guide_text(audio_only=True)  # cached across turns; only instruments this install can play
    return base + (("\nAbout the user (personal memory):\n" + profile) if profile else "")


def _usage(model: str, u: dict, fallback: str) -> Usage:
    out = Usage(model or fallback)
    out.input = int(u.get("input_tokens") or 0)
    out.output = int(u.get("output_tokens") or 0)
    out.cache_read = int(u.get("cache_read_input_tokens") or 0)
    out.cache_write = int(u.get("cache_creation_input_tokens") or 0)
    return out


FAST_NOTE = """
You are the fast lane this turn: the user hears your candidate first, while a slower composer writes the others in
parallel. Write exactly one candidate, in variant {a}: a clear, sure, faithful answer to the request, finished
quickly. save_version it, present it, then submit it. If the user's message doesn't ask for new or changed music (a
question, choosing a candidate to keep, small talk), submit with no candidates at once: the other composer answers.
Also submit with no candidates at once when they ask for a saved piece that isn't this session's piece, or one you
can't find: the other composer opens it or asks them which one they mean.
If they ask to understand a piece or progression, A is the plain, standard version of it, so they can hear what the
other composer's explanation describes; mark it kind "example".
"""

MAIN_NOTE = """
A faster composer is writing candidate A in variant {a} right now, from the same request; the user hears it first.
You write the rest: up to {n} candidate(s) in {names}, each a different and more considered take. Don't write to
{a}. You may read_draft {a} once it exists if you want yours to contrast with it, but don't wait for it. Present each of
your candidates as soon as it is saved, the last one too, then submit. The user is already listening to A when your
reply is spoken: one or two sentences on how your candidates differ from each other and from a plain take, naming
them by letter ("B ..., C ..."), without claiming what A does. Your reply sits under all the candidates, A included,
so don't count them ("two more takes") or speak as if something came before. If they asked to understand something, your reply is the full explanation in words (see
above) and A is the plain illustration. If no music is needed, submit with no candidates and answer in words.
If they only asked to hear something as it is (a saved piece, the kept version, an earlier candidate), A is that:
offer nothing more unless they asked for changes too. The app refuses a candidate that is the same music as another.
Add candidates only when the request is open: new material, a direction to explore, several good ways to answer. For a
simple, specific change with one clearly right answer (transpose, a new tempo, fix a note or a chord, swap an
instrument, lengthen an ending), A is the answer: decide that first, then submit at once with no candidates and an
empty reply.
"""


def compose_agent(context: str, user_text: str, tier: Tier, profile: str, ws: Workspace, mcp_piece: str,
                  turn_tag: str, mcp_env: dict[str, str], progress: Callable[[str], None] = lambda s: None,
                  on_usage: Callable[[Usage], None] = lambda u: None, budget_usd: float | None = None,
                  runner: Runner | None = None,
                  on_present: Callable[[dict], None] | None = None, fast: Tier | None = None,
                  fast_runner: Runner | None = None, on_say: Callable[[str], None] | None = None,
                  on_open: Callable[[str], tuple[str, str, int | None, str]] | None = None) -> ComposerResult:
    """on_present, when given, adds a `present` tool: the app plays each candidate as soon as it is saved.
    fast, with on_present, adds a fast lane: that tier writes candidate A alone while `tier` writes the others in
    parallel, so the first sound comes at the fast model's speed.
    on_open, when given, adds an `open_piece` tool: it opens a saved piece in the session and returns (name,
    workspace piece, kept version, variant tag); the turn's candidates are then refs in that piece."""
    runner = runner or ClaudeAgentRunner()
    total = Usage(tier.model)
    lock = threading.Lock()
    ready_said: set[str] = set()

    cur = {"piece": mcp_piece, "tag": turn_tag}  # open_piece moves the turn to another piece

    def resolve(c: dict, i: int) -> tuple[dict | None, str | None]:
        ref = str(c.get("ref", ""))
        m = REF_RE.match(ref)
        if not m or m.group(1) != cur["piece"] or m.group(3) is None:
            return None, (f"candidate {i + 1}: ref {ref!r} must be a saved version of this piece, like "
                          f"{cur['piece']}/{cur['tag']}a@1")
        try:
            text = ws.resolve(ref).text
        except WorkspaceError as e:
            return None, f"candidate {i + 1}: {e.message}"
        doc, score, f = check_text(text)
        if score is None or errors(f):
            return None, f"candidate {i + 1}: {ref} has {len(errors(f))} error(s)"
        return {**{k: v for k, v in c.items() if k != "ref"}, "ref": ref, "score": doc,
                "_music": json.dumps({k: v for k, v in doc.items() if k != "title"}, sort_keys=True)}, None

    offered: dict[str, str] = {}  # the music (score without its title) -> ref, across both lanes: the user never gets the same music twice

    def claim(cand: dict) -> str | None:
        """Reserve a candidate's music for this turn. Returns a problem when another candidate already has it."""
        text = cand.pop("_music")
        with lock:
            other = offered.get(text)
            if other is not None and other != cand["ref"]:
                return (f"{cand['ref']} is the same music as {other}, which the user already has this turn. Each "
                        "candidate must sound different; offer a different take, or leave this one out.")
            offered[text] = cand["ref"]
        return None

    explained: list[str] = []

    def explain(args: dict) -> tuple[str, bool]:
        text = str(args.get("text") or "").strip()
        if not text:
            return "Not shown: give the explanation as text.", True
        if explained:
            return "Already shown; put anything more in your submit reply.", True
        explained.append(text)
        on_say(text)
        return "Shown to the user. Now write the music; keep the submit reply to introducing the candidates.", False

    def open_piece(args: dict) -> tuple[str, bool]:
        try:
            name, piece, kept, tag = on_open(str(args.get("piece") or ""))
        except ValueError as e:
            return f"Not opened: {e}", True
        with lock:
            cur.update(piece=piece, tag=tag)
        kept_line = (f"Its kept version is {piece}/main@{kept}; read it with read_draft before you build on it. If "
                     "they only asked to work on it, present that version itself first so they hear where it stands."
                     if kept else "It has no kept version.")
        return (f"Opened \"{name}\": this session now works on workspace piece {piece}. {kept_line} Write this "
                f"turn's candidates in variants {tag}a, {tag}b, {tag}c of {piece}, and tell the user you opened "
                "it."), False

    def lane(t: Tier, run: Runner, prompt: str, budget: float | None, limit: int | None = None,
             main: bool = True) -> tuple:
        """One agent run. Returns (submitted args or {}, RunResult)."""
        submitted: dict = {}
        presented: set[str] = set()
        mine = Usage(t.model)

        def present(args: dict) -> tuple[str, bool]:
            cand, problem = resolve(args, 0)
            if problem:
                return "Not presented: " + problem.removeprefix("candidate 1: "), True
            if cand["ref"] in presented:
                return "Already presented; it is playing for the user.", False
            problem = claim(cand)
            if problem:
                return "Not presented: " + problem, True
            presented.add(cand["ref"])
            on_present(cand)
            return ("Presented: the user can hear it now. Go on with the next candidate, then submit all of them "
                    "(this one included) at the end."), False

        def submit(args: dict) -> tuple[str, bool]:
            problems, cands = [], []
            for i, c in enumerate((args.get("candidates") or [])[:limit]):
                cand, problem = resolve(c, i)
                if problem is None:
                    problem = claim(cand)
                    problem = problem and f"candidate {i + 1}: {problem}"
                if problem:
                    problems.append(problem)
                else:
                    cands.append(cand)
            if problems:
                return "Not submitted; fix these and submit again:\n" + "\n".join(problems), True
            submitted.update({**args, "candidates": cands})
            if on_present is not None:  # the app starts rendering now, not when the harness has wound down
                for c in cands:
                    if c["ref"] not in presented:
                        presented.add(c["ref"])
                        on_present(c)
            return "Submitted. The turn is done; stop here.", False

        def on_event(kind: str, data: dict) -> None:
            if kind == "usage":
                u = _usage(data["model"], data["usage"], t.model)
                with lock:
                    for k in ("input", "output", "cache_read", "cache_write"):
                        setattr(mine, k, getattr(mine, k) + getattr(u, k))
                        setattr(total, k, getattr(total, k) + getattr(u, k))
                on_usage(u)
            elif kind == "tool":
                said = describe(data["name"], data.get("input") or {})
                if said.endswith("is ready"):  # say it once, even when present is called again
                    with lock:
                        if said in ready_said:
                            return
                        ready_said.add(said)
                progress(said)

        tools = [AppTool("submit", "Finish the turn. Candidates are played to the user, labelled A, B, C in order "
                                  "(presented ones keep the letter they were given).", SUBMIT_SCHEMA, submit)]
        if on_present is not None:
            tools.append(AppTool("present", PRESENT_DESCRIPTION, PRESENT_SCHEMA, present))
        if on_say is not None and main:
            tools.append(AppTool("explain", EXPLAIN_DESCRIPTION, EXPLAIN_SCHEMA, explain))
        if on_open is not None and main:
            tools.append(AppTool("open_piece", OPEN_DESCRIPTION, OPEN_SCHEMA, open_piece))
        spec = RunSpec(system=system_prompt(profile, live=on_present is not None), prompt=prompt, model=t.model,
                       effort=t.effort, mcp_env=mcp_env, app_tools=tools, budget_usd=budget)
        res = run.run(spec, on_event)
        # the harness's own total is authoritative; log whatever our per-message pricing missed so caps stay honest
        # (either way: per-message usage can repeat across content blocks, and the harness total is the bill)
        gap = res.cost_usd - mine.cost_usd if res.cost_usd > 0 else 0.0
        if abs(gap) > 1e-6:
            with lock:
                total.extra_usd += gap
            on_usage(Usage(t.model, extra_usd=gap))
        return submitted, res

    head = f"{context}\n\nWorkspace piece: {mcp_piece}.\n\nUser says: {user_text}\n"
    names = [f"{turn_tag}{c}" for c in "abc"][:max(tier.candidates, 1)]
    progress("thinking")
    fast_out: list = []
    fast_thread = None
    if fast is not None and on_present is not None and tier.candidates > 1:
        fast_budget = None if budget_usd is None else min(1.0, budget_usd / 4)
        budget_usd = None if budget_usd is None else budget_usd - fast_budget
        fast_prompt = head + FAST_NOTE.format(a=names[0])

        def go() -> None:
            try:
                fast_out.append(lane(fast, fast_runner or ClaudeAgentRunner(), fast_prompt, fast_budget, limit=1,
                                     main=False))
                if fast_out[0][0].get("candidates"):
                    progress(f"Writing {len(names) - 1} more")
            except BaseException as e:  # noqa: BLE001  re-raised after the main lane, e.g. Cancelled
                fast_out.append(e)
        fast_thread = threading.Thread(target=go, daemon=True)
        fast_thread.start()
        rest = names[1:]
        prompt = (head + MAIN_NOTE.format(a=names[0], n=len(rest), names=", ".join(rest))
                  + f"\nThis turn's variant names for you: {', '.join(rest)}.")
    else:
        prompt = (f"{context}\n\nThis turn's variant names: {turn_tag}a, {turn_tag}b, {turn_tag}c (one per "
                  f"candidate). Workspace piece: {mcp_piece}.\n\nUser says: {user_text}\n\nOffer up to "
                  f"{tier.candidates} candidates (fewer if one answer is clearly right, or none if no music is "
                  "needed).")
    submitted, res = lane(tier, runner, prompt, budget_usd)
    runs = [res]
    cands = list(submitted.get("candidates") or [])
    if fast_thread is not None:
        fast_thread.join()
        got = fast_out[0] if fast_out else None
        if isinstance(got, BaseException):
            raise got
        if got:
            fsub, fres = got
            runs.insert(0, fres)
            cands = list(fsub.get("candidates") or []) + cands
            if submitted and fsub.get("candidates") and not submitted.get("candidates") and \
                    not str(submitted.get("reply") or "").strip() and fsub.get("reply"):
                submitted = {**submitted, "reply": fsub["reply"]}  # A alone answers: its words are the reply
    log = [{"stop": r.stop, "turns": r.turns, "cost_usd": r.cost_usd, "error": r.error} for r in runs]
    turns = sum(r.turns for r in runs)
    if explained:  # the explanation stays at the head of the turn's text, as it was first shown
        head_text = explained[0]
        reply_text = str(submitted.get("reply", "")).strip()
        submitted = {**submitted, "reply": head_text if not reply_text or reply_text in head_text
                     else head_text + "\n\n" + reply_text} if submitted else submitted
    if submitted:
        return ComposerResult(submitted.get("reply", ""), cands, submitted.get("adopt"),
                              submitted.get("piece") or {}, submitted.get("remember") or [], total, turns, log)
    if res.stop == "budget":
        reply = OVER_BUDGET
    elif res.error and re.search(r"refus", res.error, re.I):
        reply = REFUSED
    else:
        reply = NO_SUBMIT
    if cands:
        reply = FAST_ONLY
    if explained:
        reply = explained[0] + "\n\n" + reply
    return ComposerResult(reply, cands, None, {}, [], total, turns, log)


def dumps(x) -> str:
    return json.dumps(x, ensure_ascii=False)
