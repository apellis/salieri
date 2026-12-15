"""The `salieri` MCP server, API 0.1: the stateless core.

Every tool takes a score either as `score` (salieri-score/0.1 JSON) or as `text` (draft text), never both. Tools
that need a valid score refuse an invalid one with `INVALID_SCORE` and the findings that say exactly what to fix;
`check_score` never refuses for invalid music, since reporting is its job.

Run: `salieri-mcp` (stdio) or `salieri-mcp --http --port 8791` (streamable HTTP).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import time
from typing import Annotated, Any, Literal

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, ResourceLink, TextContent, ToolAnnotations
from pydantic import Field

from salieri.api import transform as tf
from salieri.api.findings import INVARIANTS, Finding, errors
from salieri.api.instruments import REGISTRY, instrument_catalog_text, sampled_palette_available
from salieri.api.scoredoc import FORMAT, check, check_text, to_text
from salieri.api.workspace import Workspace, WorkspaceError
from salieri.music.instrument_presets import SOUNDFONT_PRESETS
from salieri.music.score import Score, performed

API_VERSION = "0.1.0"
GUIDE_URI = "salieri://guide/format"
ROOT = pathlib.Path(__file__).resolve().parent
RENDERS = pathlib.Path(os.environ.get("SALIERI_MCP_RENDERS", ROOT.parent.parent / "var" / "mcp-renders"))
RENDER_TTL_S = 7 * 24 * 3600
MIME = {"wav": "audio/wav", "mp3": "audio/mpeg", "mid": "audio/midi", "svg": "image/svg+xml",
        "musicxml": "application/vnd.recordare.musicxml+xml", "txt": "text/plain"}

INSTRUCTIONS = f"""Salieri: exact music tools for scores in salieri-score/0.1. Read {GUIDE_URI} once before writing
a score; it is short and states every rule. Tools report exact facts (pitches, frets, lengths, what a chord symbol
implies) and never judge the music. Pass a score as `score` (JSON) or `text` (draft text). Positions are
section + "bar:beat" counted from 1 in the meter's beat unit; durations are fractions of a whole note ("1/4" is a
quarter). Invalid scores are refused with stable INV_* codes, each with the location, the rule and a hint, so
check_score your work and fix every error before rendering or exporting. API {API_VERSION}, pre-1.0: it may
change."""

SCORE_ARG = Annotated[dict[str, Any] | None, Field(
    description=f"The score as {FORMAT} JSON. Give this or text, not both.")]
TEXT_ARG = Annotated[str | None, Field(
    description="The score as draft text starting with 'salieri-score 0.1'. Give this or score, not both.")]
REF_ARG = Annotated[str | None, Field(
    description="Instead of score/text, a workspace score: 'p_1a2b3c4d/main' (a draft), 'p_1a2b3c4d/main@3' "
                "(version 3) or 'p_1a2b3c4d' (the canonical version).")]
DB = pathlib.Path(os.environ.get("SALIERI_MCP_DB", ROOT.parent.parent / "var" / "mcp.db"))
_ws: Workspace | None = None


def workspace() -> Workspace:
    global _ws
    if _ws is None:
        DB.parent.mkdir(parents=True, exist_ok=True)
        _ws = Workspace(DB)
    return _ws

mcp = MCPServer("salieri", title="Salieri music tools", version=API_VERSION, instructions=INSTRUCTIONS)


# ---- plumbing ---------------------------------------------------------------------------------------------------

def _refuse(code: str, message: str, findings: list[Finding] | None = None, hint: str | None = None) -> CallToolResult:
    payload: dict[str, Any] = {"code": code, "message": message}
    if hint:
        payload["hint"] = hint
    if findings:
        payload["findings"] = [f.as_dict() for f in findings]
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
                          structured_content=payload, is_error=True)


def _load(score: dict | None, text: str | None, ref: str | None = None
          ) -> tuple[dict | None, Score | None, list[Finding], str | None]:
    """(canonical doc, Score, findings, input kind) or a refusal reason in findings."""
    if sum(x is not None for x in (score, text, ref)) != 1:
        return None, None, [Finding("BAD_REQUEST", "give exactly one of score (JSON), text (draft text) or ref")], None
    if ref is not None:
        try:
            text = workspace().resolve(ref).text
        except WorkspaceError as e:
            return None, None, [Finding(e.code, e.message, hint=e.hint)], None
    if text is not None:
        doc, sc, f = check_text(text)
        return doc, sc, f, "text"
    doc, sc, f = check(score)
    return doc, sc, f, "json"


def _valid(score: dict | None, text: str | None, ref: str | None = None):
    doc, sc, f, kind = _load(score, text, ref)
    if kind is None:
        return _refuse(f[0].code, f[0].message, hint=f[0].hint)
    errs = errors(f)
    if errs or sc is None:
        return _refuse("INVALID_SCORE", f"the score breaks {len(errs)} invariant(s); fix them and call again",
                       errs or f, hint="check_score lists every error with its location and a hint.")
    return doc, sc, f, kind


def _report(findings: list[Finding], detail: str) -> CallToolResult:
    errs = [f.as_dict() for f in findings if f.severity == "error"]
    warns = [f.as_dict() for f in findings if f.severity == "warning"]
    facts = [f for f in findings if f.severity == "fact"]
    if detail == "summary":
        keep = {"F_LENGTH", "F_DYNAMICS", "F_NOT_RENDERED", "F_EMPTY_SECTION", "F_REACH"}
        shown = [f.as_dict() for f in facts if f.code in keep]
        counts: dict[str, int] = {}
        for f in facts:
            if f.code not in keep:
                counts[f.code] = counts.get(f.code, 0) + 1
        out = {"valid": not errs, "errors": errs, "warnings": warns, "facts": shown}
        if counts:
            out["more_facts"] = counts
        return out
    return {"valid": not errs, "errors": errs, "warnings": warns, "facts": [f.as_dict() for f in facts]}


def _ok(payload: dict, *extra) -> CallToolResult:
    """A successful result: the payload as structured content and as JSON text, plus any links."""
    text = TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))
    return CallToolResult(content=[*extra, text], structured_content=payload)


def _store(data: bytes, ext: str) -> tuple[str, int]:
    """Keep a rendered file for RENDER_TTL_S and return its resource URI."""
    RENDERS.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in RENDERS.iterdir():
        try:
            if now - old.stat().st_mtime > RENDER_TTL_S:
                old.unlink()
        except OSError:
            pass
    name = hashlib.sha256(data).hexdigest()[:20] + "." + ext
    (RENDERS / name).write_bytes(data)
    return f"salieri://renders/{name}", len(data)


def _link(uri: str, size: int, ext: str, description: str) -> ResourceLink:
    return ResourceLink(type="resource_link", uri=uri, name=uri.rsplit("/", 1)[1], mime_type=MIME[ext], size=size,
                        description=description)


# ---- tools ------------------------------------------------------------------------------------------------------

@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def check_score(score: SCORE_ARG = None, text: TEXT_ARG = None, ref: REF_ARG = None,
                detail: Annotated[Literal["summary", "full"], Field(
                    description="summary: every error and warning, key facts, counts of the rest. full: every fact "
                                "(voicings, chord tones, placements).")] = "summary",
                canonical: Annotated[bool, Field(
                    description="Also return the canonical draft text (string/fret and pitch both filled in).")] = False,
                ) -> CallToolResult:
    """Check a score against every invariant and report exact facts. Never refuses for invalid music: errors come
    back as findings (code INV_*, location, message, hint, rule) so you can fix them all in one pass. Facts include
    length, fret spans, what each chord symbol implies versus what sounds, and which expressive marks are not yet
    heard. valid=true means saving, rendering and exporting will accept it."""
    doc, sc, f, kind = _load(score, text, ref)
    if kind is None:
        return _refuse(f[0].code, f[0].message, hint=f[0].hint)
    out = _report(f, detail)
    if canonical and doc is not None and sc is not None and not errors(f):
        out["text"] = to_text(doc)
    return _ok(out)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def transform_score(
        op: Annotated[Literal["transpose", "insert_bars", "delete_bars", "shift_time", "retune", "change_capo"], Field(
            description="transpose: every note (or only `parts`) by `interval` (keeps spelling: +M2, -m3, P5, -P8) or "
                        "`semitones`; chord symbols move too when all parts move. insert_bars: `count` empty bars "
                        "before bar `at_bar` of `section` (at_bar = bars+1 appends). delete_bars: `count` bars of "
                        "`section` from `from_bar`; notes sounding into them stop where they begin. shift_time: move "
                        "events in `section` (optionally only `parts`, bars `from_bar`..`to_bar`) by `by` counted "
                        "beats, e.g. \"1/2\" or \"-1\". retune: give `part` a new `tuning`, keeping pitches. "
                        "change_capo: move `part` to `capo`, keeping pitches. Fretted notes that cannot keep their "
                        "string and fret are re-placed by the exact rule (open string, else lowest fret).")],
        score: SCORE_ARG = None, text: TEXT_ARG = None,
        interval: str | None = None, semitones: int | None = None, parts: list[str] | None = None,
        section: str | None = None, at_bar: int | None = None, count: int | None = None,
        from_bar: int | None = None, to_bar: int | None = None, by: str | None = None,
        part: str | None = None, tuning: str | list[str] | None = None, capo: int | None = None) -> CallToolResult:
    """Apply one exact mechanical transform and return the new score in the same form you sent (score or text),
    with a check report. Refuses with INVALID_SCORE if the input is invalid, and with INVALID_RESULT (plus the
    findings) if the result would break an invariant, e.g. a shift past the section end.
    Refuses with INVALID_SCORE when the score breaks an invariant (INV_* codes, each with location, rule and hint;
    see salieri://guide/format)."""
    got = _valid(score, text)
    if isinstance(got, CallToolResult):
        return got
    doc, _, _, kind = got
    try:
        new = tf.apply(doc, op, interval=interval, semitones=semitones, parts=parts, section=section, at_bar=at_bar,
                       count=count, by=by, from_bar=from_bar, to_bar=to_bar, part=part, tuning=tuning, capo=capo)
    except (tf.TransformError, ValueError, KeyError) as e:
        return _refuse("BAD_REQUEST", str(e))
    out_doc, sc, f = check(new)
    if errors(f) or sc is None:
        return _refuse("INVALID_RESULT", f"{op} would break {len(errors(f))} invariant(s); nothing was changed",
                       errors(f))
    out = {"op": op, "report": _report(f, "summary")}
    if kind == "text":
        out["text"] = to_text(out_doc)
    else:
        out["score"] = out_doc
    return _ok(out)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
async def render_audio(score: SCORE_ARG = None, text: TEXT_ARG = None, ref: REF_ARG = None,
                       format: Annotated[Literal["mp3", "wav", "midi"], Field(
                           description="mp3 to listen, wav for lossless audio, midi for a DAW or notation app. "
                                       "midi needs no samples and always works.")] = "mp3",
                       ctx: Context | None = None) -> CallToolResult:
    """Render the score as played (form expanded: repeats, endings, D.S./D.C.) and return a resource link to the
    file, kept for 7 days. Audio uses the score's named instruments; check list_instruments for availability
    and check_score for which expressive marks are heard.
    Refuses with INVALID_SCORE when the score breaks an invariant (INV_* codes, each with location, rule and hint;
    see salieri://guide/format)."""
    got = _valid(score, text, ref)
    if isinstance(got, CallToolResult):
        return got
    _, sc, _, _ = got
    heard = performed(sc)
    seconds = float(heard.length_beats) * 60 / heard.tempo_bpm
    if ctx:
        await ctx.report_progress(0, 1, "rendering")
    if format == "midi":
        from salieri.music.midi import to_midi_bytes
        data, ext = to_midi_bytes(heard), "mid"
    else:
        from salieri import render as rd, soundfont
        if (any(heard.parts[n.part].instrument not in SOUNDFONT_PRESETS for n in heard.notes)
                and not any(rd.SAMPLES.glob("*/ogg/*.ogg"))):
            return _refuse("RENDER_UNAVAILABLE", "this server has no instrument samples installed, so it can render "
                           "MIDI but not audio", hint="Call render_audio with format=midi, or install the sample "
                           "pack (scripts/fetch_samples.py).")
        try:
            audio = await anyio.to_thread.run_sync(rd.render, heard)
        except soundfont.SoundfontUnavailable as e:
            return _refuse("RENDER_UNAVAILABLE", str(e), hint="Install the sample bank and FluidSynth, or export MIDI.")
        data, ext = await anyio.to_thread.run_sync(_encode, audio, format)
    uri, size = _store(data, ext)
    if ctx:
        await ctx.report_progress(1, 1, "done")
    info = {"uri": uri, "format": format, "seconds": round(seconds, 2), "bytes": size}
    return _ok(info, _link(uri, size, ext, f"{format.upper()}, {seconds:.0f} s"))


def _encode(audio, fmt: str) -> tuple[bytes, str]:
    import tempfile

    import soundfile as sf

    from salieri import render as rd
    with tempfile.TemporaryDirectory() as d:
        dest = pathlib.Path(d) / "out.wav"
        if fmt == "wav":
            sf.write(str(dest), audio, rd.SR, subtype="PCM_16")
            return dest.read_bytes(), "wav"
        return rd.encode(audio, dest).read_bytes(), "mp3"


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def render_view(view: Annotated[Literal["grid", "chart", "notation"], Field(
                    description="grid: aligned text score, fretted parts as tab, others as pitch names, bars wrapped "
                                "to `width` characters. chart: chord symbols bar by bar per section with the form. "
                                "notation: standard notation of the unfretted parts as SVG (linked, not inline).")],
                score: SCORE_ARG = None, text: TEXT_ARG = None, ref: REF_ARG = None,
                width: Annotated[int, Field(ge=40, le=200, description="grid only: characters per line")] = 100,
                ) -> CallToolResult:
    """Draw one view of the score as written (each section once).
    Refuses with INVALID_SCORE when the score breaks an invariant (INV_* codes, each with location, rule and hint;
    see salieri://guide/format)."""
    got = _valid(score, text, ref)
    if isinstance(got, CallToolResult):
        return got
    _, sc, _, _ = got
    from salieri import views
    if view == "grid":
        return _ok({"view": "grid", "text": views.grid(sc, width)})
    if view == "chart":
        return _ok({"view": "chart", "text": views.chart(sc) if sc.chords else views.form_line(sc)})
    from salieri.notation import notation_svg
    pages = notation_svg(sc)
    if not pages:
        return _refuse("NOT_APPLICABLE", "this score has only fretted parts; standard notation covers unfretted parts",
                       hint="Use view=grid for tab, or convert_score to musicxml for every part as notation.")
    uri, size = _store(pages[0].encode(), "svg")
    info = {"view": "notation", "uri": uri, "bytes": size}
    return _ok(info, _link(uri, size, "svg", "standard notation"))


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def convert_score(to: Annotated[Literal["json", "text", "musicxml", "midi"], Field(
                      description="json or text: the canonical score inline. musicxml: every part as standard "
                                  "notation (guitar and bass with string and fret), linked. midi: as played, linked.")],
                  score: SCORE_ARG = None, text: TEXT_ARG = None, ref: REF_ARG = None) -> CallToolResult:
    """Convert a score to another form. In API 0.1 this exports; importing MusicXML, MEI, ABC and MIDI comes
    later.
    Refuses with INVALID_SCORE when the score breaks an invariant (INV_* codes, each with location, rule and hint;
    see salieri://guide/format)."""
    got = _valid(score, text, ref)
    if isinstance(got, CallToolResult):
        return got
    doc, sc, _, _ = got
    if to == "json":
        return _ok({"score": doc})
    if to == "text":
        return _ok({"text": to_text(doc)})
    if to == "musicxml":
        from salieri.notation import musicxml
        data, ext = musicxml(sc, all_parts=True).encode(), "musicxml"
    else:
        from salieri.music.midi import to_midi_bytes
        data, ext = to_midi_bytes(performed(sc)), "mid"
    uri, size = _store(data, ext)
    info = {"to": to, "uri": uri, "bytes": size}
    return _ok(info, _link(uri, size, ext, to))


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def list_instruments() -> CallToolResult:
    """Instruments: score id, family, tunings and fret count or MIDI key range, and rendered expression.
    For extended SoundFont instruments, audio_available says whether they can play on this install."""
    installed = sampled_palette_available()
    return _ok({"instruments": [dict(i.record(), audio_available=installed) if i.family else i.record()
                                for i in REGISTRY.values()]})


# ---- workspace --------------------------------------------------------------------------------------------------

PIECE_ARG = Annotated[str, Field(description="Piece id, e.g. p_1a2b3c4d (from list_pieces or create_piece).")]
VARIANT_ARG = Annotated[str, Field(description="Variant name, e.g. main.")]
BASE_ARG = Annotated[int, Field(description="The draft revision your change is based on (from read_draft or your "
                                            "last write). A stale revision is refused with STALE_REVISION and the "
                                            "lines that changed since, so nothing is overwritten.")]
WRITE_NOTE = ("Returns the new revision, the lines added and removed, and a check report. The draft may hold "
              "invariant errors between edits (they are reported, not refused); it is refused only if it would not "
              "parse. When the draft is valid it is stored in canonical form (sorted, string/fret and pitch filled "
              "in) and canonicalized=true says so.")


def _ws_call(fn, *args, report: bool = False, detail: str = "summary"):
    try:
        out = fn(*args)
    except WorkspaceError as e:
        res = _refuse(e.code, e.message, e.findings, e.hint)
        if e.extra:
            res.structured_content.update(e.extra)
            res.content[0].text = json.dumps(res.structured_content, ensure_ascii=False)
        return res
    if report:
        out, findings = out
        out["report"] = _report(findings, detail)
    return _ok(out)


RW = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
RO = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)


@mcp.tool(annotations=RO)
def list_pieces(include_archived: bool = False) -> CallToolResult:
    """List your pieces, newest change first: id, title, variants, canonical version."""
    return _ws_call(lambda: {"pieces": workspace().list_pieces(include_archived)})


@mcp.tool(annotations=RW)
def create_piece(title: str, text: TEXT_ARG = None, score: SCORE_ARG = None) -> CallToolResult:
    """Create a piece with one variant, main, whose draft starts from text or score (or a nearly empty draft).
    The start may hold invariant errors, but must parse. Returns the piece id and draft revision."""
    if text is not None and score is not None:
        return _refuse("BAD_REQUEST", "give text or score, not both")
    if score is not None:
        doc, _, f = check(score)
        if doc is None:
            return _refuse("INVALID_SCORE", "the score is not a JSON object", f)
        text = to_text(doc)
    return _ws_call(workspace().create_piece, title, text)


@mcp.tool(annotations=RO)
def get_piece(piece: PIECE_ARG) -> CallToolResult:
    """A piece's title, canonical version, and each variant's draft revision, latest version and error count."""
    return _ws_call(workspace().get_piece, piece)


@mcp.tool(annotations=RW)
def archive_piece(piece: PIECE_ARG, archived: bool = True) -> CallToolResult:
    """Hide a piece from list_pieces (archived=false brings it back). Nothing is deleted."""
    return _ws_call(workspace().archive_piece, piece, archived)


@mcp.tool(annotations=RW)
def rename(piece: PIECE_ARG, title: str | None = None, variant: str | None = None,
           new_name: str | None = None) -> CallToolResult:
    """Rename a piece (title) or one of its variants (variant -> new_name). Section ids are part of the draft and
    stay stable; change a section's display name with edit_draft."""
    return _ws_call(workspace().rename, piece, title, variant, new_name)


@mcp.tool(annotations=RO)
def read_draft(piece: PIECE_ARG, variant: VARIANT_ARG = "main",
               section: Annotated[str | None, Field(description="Only this section's block (its section line and "
                                                                "events).")] = None) -> CallToolResult:
    """Read a variant's draft as draft text, with its revision. Copy lines exactly from here when editing."""
    return _ws_call(workspace().read_draft, piece, variant, section)


@mcp.tool(annotations=RW, description="Edit a draft with exact-text replacements. " + WRITE_NOTE)
def edit_draft(piece: PIECE_ARG, base_revision: BASE_ARG,
               edits: Annotated[list[dict[str, str]], Field(
                   description="Exact-text replacements applied in order, all or nothing: [{\"old\": \"...\", "
                               "\"new\": \"...\"}]. Each old must appear exactly once in the draft at that point "
                               "(else ANCHOR_MISSING or ANCHOR_NOT_UNIQUE with the nearest lines). Use whole lines; "
                               "new may be several lines, or empty to delete.")],
               variant: VARIANT_ARG = "main") -> CallToolResult:
    return _ws_call(workspace().edit_draft, piece, variant, base_revision, edits, report=True)


@mcp.tool(annotations=RW, description="Replace the whole draft, or one section's block. " + WRITE_NOTE)
def write_draft(piece: PIECE_ARG, base_revision: BASE_ARG,
                text: Annotated[str, Field(description="The whole draft, or with section, that section's block "
                                                       "starting with its 'section <id> ...' line.")],
                variant: VARIANT_ARG = "main", section: str | None = None) -> CallToolResult:
    return _ws_call(workspace().write_draft, piece, variant, base_revision, text, section, report=True)


@mcp.tool(annotations=RW)
def transform_draft(piece: PIECE_ARG, base_revision: BASE_ARG,
                    op: Literal["transpose", "insert_bars", "delete_bars", "shift_time", "retune", "change_capo"],
                    variant: VARIANT_ARG = "main", interval: str | None = None, semitones: int | None = None,
                    parts: list[str] | None = None, section: str | None = None, at_bar: int | None = None,
                    count: int | None = None, from_bar: int | None = None, to_bar: int | None = None,
                    by: str | None = None, part: str | None = None, tuning: str | list[str] | None = None,
                    capo: int | None = None) -> CallToolResult:
    """Apply one exact mechanical transform to the draft; arguments as in transform_score. Needs a valid draft
    (INVALID_SCORE otherwise) and refuses a result that would break an invariant (INVALID_RESULT)."""
    args = {k: v for k, v in dict(interval=interval, semitones=semitones, parts=parts, section=section,
                                  at_bar=at_bar, count=count, from_bar=from_bar, to_bar=to_bar, by=by, part=part,
                                  tuning=tuning, capo=capo).items() if v is not None}
    return _ws_call(workspace().transform_draft, piece, variant, base_revision, op, args, report=True)


@mcp.tool(annotations=RW)
def save_version(piece: PIECE_ARG, message: str, variant: VARIANT_ARG = "main",
                 base_revision: Annotated[int | None, Field(description="If given, save only if the draft is still "
                                                                        "at this revision.")] = None) -> CallToolResult:
    """Save the draft as the variant's next version (1, 2, 3 ...). Refused with INVALID_SCORE and the findings
    while the draft breaks any invariant: a version is always valid. Returns its ref, e.g. p_1a2b3c4d/main@4."""
    return _ws_call(workspace().save_version, piece, variant, message, base_revision)


@mcp.tool(annotations=RO)
def list_versions(piece: PIECE_ARG, variant: VARIANT_ARG = "main") -> CallToolResult:
    """A variant's saved versions, newest first, with message and time, and where the variant was forked from."""
    return _ws_call(workspace().list_versions, piece, variant)


@mcp.tool(annotations=RW)
def restore_version(piece: PIECE_ARG, version: int, base_revision: BASE_ARG,
                    variant: VARIANT_ARG = "main") -> CallToolResult:
    """Make the draft equal to an earlier version of the same variant. History is kept; save to record it."""
    return _ws_call(workspace().restore_version, piece, variant, version, base_revision, report=True)


@mcp.tool(annotations=RW)
def fork_variant(piece: PIECE_ARG,
                 name: Annotated[str, Field(description="The new variant's name, e.g. acoustic or drop-d.")],
                 source: Annotated[str | None, Field(description="A saved version to start from, e.g. main@3. "
                                                                 "Omit to start from an empty draft.")] = None,
                 ) -> CallToolResult:
    """Start a new variant (an alternative arrangement) from a saved version, or empty. It gets its own draft and
    history; the original is untouched."""
    return _ws_call(workspace().fork_variant, piece, source, name)


@mcp.tool(annotations=RO)
def compare_versions(a: Annotated[str, Field(description="A ref: p_x/main, p_x/main@3 or p_x.")],
                     b: Annotated[str, Field(description="Another ref.")]) -> CallToolResult:
    """Exactly what differs between two drafts or versions: per section, the lines only in a and only in b. Reports
    differences, never which is better."""
    return _ws_call(workspace().compare, a, b)


@mcp.tool(annotations=RW)
def set_canonical(piece: PIECE_ARG, version: int, variant: VARIANT_ARG = "main") -> CallToolResult:
    """Mark one saved version as the piece's official one; the bare piece id then refers to it."""
    return _ws_call(workspace().set_canonical, piece, variant, version)


# ---- prompts ----------------------------------------------------------------------------------------------------

_PROMPT_HEAD = (f"Read {GUIDE_URI} first. Work in a draft: create_piece (or read_draft), then edit_draft one "
                "section at a time, reading each check report and fixing every INV_* error before moving on. "
                "When the draft is valid, save_version with a short message and render_audio with ref to listen. ")


@mcp.prompt(name="compose", title="Compose a piece", description="Write a new piece from a description.")
def compose_prompt(description: str) -> str:
    return _PROMPT_HEAD + ("Compose a new piece: " + description + ". Set up parts, tempo, meter and the sections "
                           "and form first, then write each section.")


@mcp.prompt(name="arrange", title="Arrange a piece", description="Make a new arrangement of an existing piece.")
def arrange_prompt(piece: str, arrangement: str) -> str:
    return _PROMPT_HEAD + (f"Arrange piece {piece} as: {arrangement}. Fork a new variant from its latest saved "
                           "version with fork_variant, then rework the parts in that variant's draft. Leave the "
                           "original variant untouched.")


@mcp.prompt(name="reharmonize", title="Reharmonize a piece", description="New chords under an existing melody.")
def reharmonize_prompt(piece: str, direction: str = "") -> str:
    return _PROMPT_HEAD + (f"Reharmonize piece {piece}{': ' + direction if direction else ''}. Fork a variant, keep "
                           "the melody lines exactly, change chord symbols and accompaniment, and use check_score "
                           "facts (F_CHORD_TONES) to confirm what each chord sounds against the melody.")


# ---- resources --------------------------------------------------------------------------------------------------

def guide_text(*, audio_only: bool = False) -> str:
    inv = "| Code | Invariant |\n| --- | --- |\n" + "\n".join(f"| `{k}` | {v} |" for k, v in INVARIANTS.items())
    inst = instrument_catalog_text(audio_only=audio_only)
    return (ROOT / "guide.md").read_text().replace("{invariants}", inv).replace("{instruments}", inst)


@mcp.resource(GUIDE_URI, name="format-guide", title="salieri-score 0.1 format guide", mime_type="text/markdown",
              description="Read first: conventions, every invariant, draft-text grammar, JSON shape, findings.")
def guide_resource() -> str:
    return guide_text()


@mcp.resource("salieri://instruments/{instrument_id}", name="instrument", mime_type="application/json",
              description="One instrument record from the registry.")
def instrument_resource(instrument_id: str) -> str:
    inst = REGISTRY.get(instrument_id)
    if inst is None:
        raise ValueError(f"no instrument {instrument_id!r}")
    rec = inst.record()
    if inst.family:
        rec["audio_available"] = sampled_palette_available()
    return json.dumps(rec)


@mcp.resource("salieri://renders/{name}", name="render", description="A rendered or exported file (kept 7 days).")
def render_resource(name: str) -> bytes | str:
    path = RENDERS / pathlib.Path(name).name
    if not path.is_file():
        raise ValueError(f"no render {name!r}; renders are kept for 7 days")
    if path.suffix in (".svg", ".musicxml", ".txt"):
        return path.read_text()
    return path.read_bytes()


def main() -> None:
    ap = argparse.ArgumentParser(description="Salieri MCP server (stdio by default)")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8791)
    a = ap.parse_args()
    if a.http:
        mcp.run("streamable-http", host=a.host, port=a.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
