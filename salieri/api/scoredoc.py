"""salieri-score/0.1: the public score format, as JSON and as canonical draft text, plus its invariant checks.

`check(doc)` validates a JSON document against every invariant and returns the canonical document, the internal
Score the renderers and views use, and findings. `to_text` / `parse_text` convert between the JSON and the
line-oriented draft text losslessly. `from_score` turns an internal Score (for example an older proposal) into a
document.

Conventions (all stated in the format guide):
  * positions are "bar:beat" inside a section, both counted from 1; the beat unit is the meter's denominator
    (a quarter in 4/4, an eighth in 6/8); fractions are exact: "2+1/2" is halfway through beat 2
  * durations are fractions of a whole note: "1/4" is a quarter note, "3/8" a dotted quarter, "1/12" a triplet eighth
  * fret numbers count from the capo
"""
from __future__ import annotations

import math
import re
import shlex
from fractions import Fraction
from typing import Any

from salieri.api.findings import Finding, errors
from salieri.api.instruments import REGISTRY
from salieri.music.pitch import (
    Pitch,
    chord_pitch_classes,
    chord_tone_names,
    resolve_tuning,
)
from salieri.music.score import (DYNAMICS, Hairpin, Note, Part, Score, Section, dynamic_marks,
                                 hairpin_errors, resolve_dynamics)

FORMAT = "salieri-score/0.1"
TEXT_HEADER = "salieri-score 0.1"
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
MARKERS = ("segno", "coda", "to_coda", "fine", "ds_al_coda", "ds_al_fine", "dc_al_coda", "dc_al_fine")
RESERVED = set(MARKERS) | {"chord", "section", "part", "form", "title", "tempo", "meter", "key"}
FLAGS = ("let_ring", "palm_mute", "hammer", "pull", "harmonic", "vibrato", "accent", "staccato")
VALUED = {"slide": ("up", "down", "in", "out"), "strum": ("down", "up"), "bend": None}
DOC_KEYS = {"format", "title", "tempo", "meter", "key", "parts", "sections", "form"}
PART_KEYS = {"id", "instrument", "tuning", "capo", "name"}
SECTION_KEYS = {"id", "name", "bars", "tempo", "meter", "swing", "chords", "notes", "hairpins"}
NOTE_KEYS = {"at", "part", "string", "fret", "pitch", "dur", "dyn", "vel", *FLAGS, *VALUED}
CHORD_KEYS = {"at", "symbol"}
LIMITS = {"sections": 64, "bars": 2000, "notes": 50000, "text_bytes": 2_000_000}
FRACTION_RE = re.compile(r"^\d+(?:/\d+)?$")
SF_RE = re.compile(r"^s(\d+)f(\d+)$")
PITCH_RE = re.compile(r"^[A-G](?:#|b|x|bb)?-?\d$")


# ---- small exact helpers ---------------------------------------------------------------------------------------

def fmt_frac(x: Fraction) -> str:
    return str(x.numerator) if x.denominator == 1 else f"{x.numerator}/{x.denominator}"


def parse_frac(x: Any) -> Fraction:
    """An exact fraction from 3, "3/8", "0.375" or "1+1/2". Floats are refused: they are not exact."""
    if isinstance(x, bool) or isinstance(x, float):
        raise ValueError(f"{x!r} is not exact; write a fraction such as \"3/8\"")
    if isinstance(x, int):
        return Fraction(x)
    if not isinstance(x, str):
        raise ValueError(f"{x!r} is not a number")
    s = x.strip()
    if "+" in s:
        whole, part = s.split("+", 1)
        return Fraction(int(whole)) + Fraction(part.strip())
    return Fraction(s)


def fmt_beat(b: Fraction) -> str:
    whole = math.floor(b)
    rest = b - whole
    return str(whole) if rest == 0 else f"{whole}+{fmt_frac(rest)}"


def fmt_at(bar: int, beat: Fraction) -> str:
    return f"{bar}:{fmt_beat(beat)}"


def parse_at(s: Any) -> tuple[int, Fraction]:
    if not isinstance(s, str) or ":" not in s:
        raise ValueError(f"position {s!r} must look like \"bar:beat\", e.g. \"3:2+1/2\"")
    bar, beat = s.split(":", 1)
    return int(bar), parse_frac(beat)


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _beat_unit(meter: tuple[int, int]) -> Fraction:
    """Length of one counted beat, in quarter notes."""
    return Fraction(4, meter[1])


# ---- form --------------------------------------------------------------------------------------------------------

def _form_ids(items: list) -> list[str]:
    out = []
    for it in items:
        if isinstance(it, str):
            if it not in MARKERS:
                out.append(it)
        elif isinstance(it, dict):
            out += _form_ids(it.get("repeat") or [])
            for e in it.get("endings") or []:
                out += _form_ids(e)
    return out


def _check_form(items: Any, ids: set[str], f: list[Finding], top: bool = True) -> None:
    if not isinstance(items, list):
        f.append(Finding("INV_PARSE", "form must be a list of section ids, repeats and markers"))
        return
    for it in items:
        if isinstance(it, str):
            if it in MARKERS:
                if not top:
                    f.append(Finding("INV_FORM", f"marker {it!r} sits inside a repeat",
                                     hint="Put segno, coda, to_coda, fine and D.S./D.C. at the top level of the form."))
            elif it not in ids:
                f.append(Finding("INV_REFS", f"form names section {it!r}, which does not exist",
                                 hint=f"Sections: {', '.join(sorted(ids)) or 'none'}."))
        elif isinstance(it, dict):
            extra = set(it) - {"repeat", "times", "endings"}
            if extra:
                f.append(Finding("INV_PARSE", f"unknown repeat field(s) {sorted(extra)}",
                                 hint="A repeat has 'repeat', optional 'times' (default 2) and optional 'endings'."))
            body = it.get("repeat")
            if not isinstance(body, list) or not body:
                f.append(Finding("INV_FORM", "a repeat needs a non-empty 'repeat' list"))
                continue
            times = it.get("times", 2)
            if not isinstance(times, int) or isinstance(times, bool) or not 2 <= times <= 16:
                f.append(Finding("INV_FORM", f"repeat times {times!r} must be a whole number from 2 to 16"))
                times = 2
            endings = it.get("endings") or []
            if not isinstance(endings, list) or any(not isinstance(e, list) or not e for e in endings):
                f.append(Finding("INV_FORM", "endings must be a list of non-empty lists"))
                endings = []
            if len(endings) > times:
                f.append(Finding("INV_FORM", f"{len(endings)} endings but the repeat plays only {times} times"))
            _check_form(body, ids, f, top=False)
            for e in endings:
                _check_form(e, ids, f, top=False)
        else:
            f.append(Finding("INV_PARSE", f"form item {it!r} must be a section id, a marker or a repeat object"))
    if top:
        flat = [x for x in items if isinstance(x, str) and x in MARKERS]
        for m in ("segno", "coda", "to_coda", "fine"):
            if flat.count(m) > 1:
                f.append(Finding("INV_FORM", f"marker {m!r} appears {flat.count(m)} times; at most once"))
        jumps = [x for x in flat if x.startswith(("ds_", "dc_"))]
        if len(jumps) > 1:
            f.append(Finding("INV_FORM", "at most one D.S. or D.C. per form"))
        for j in jumps:
            idx = items.index(j)
            if j.startswith("ds_") and "segno" not in items[:idx]:
                f.append(Finding("INV_FORM", f"{j} has no segno before it"))
            if j.endswith("al_coda") and ("to_coda" not in items or "coda" not in items):
                f.append(Finding("INV_FORM", f"{j} needs both to_coda and coda in the form"))
            if j.endswith("al_coda") and "coda" in items and items.index("coda") < idx:
                f.append(Finding("INV_FORM", "the coda must come after the D.S./D.C. that jumps to it"))
            if j.endswith("al_fine") and "fine" not in items:
                f.append(Finding("INV_FORM", f"{j} needs a fine in the form"))


def _expand_repeat(it: dict, taken: bool) -> list[str]:
    body, times, endings = it["repeat"], it.get("times", 2), it.get("endings") or []
    if not taken:  # after a D.S./D.C. repeats are not taken: body once, then the last ending
        return _expand(body, False) + (_expand(endings[-1], False) if endings else [])
    out: list[str] = []
    for i in range(times):
        out += _expand(body, True)
        if endings:
            out += _expand(endings[min(i, len(endings) - 1)], True)
    return out


def _expand(items: list, taken: bool = True) -> list[str]:
    out: list[str] = []
    for it in items:
        if isinstance(it, str) and it not in MARKERS:
            out.append(it)
        elif isinstance(it, dict):
            out += _expand_repeat(it, taken)
    return out


def expand_form(items: list) -> list[str]:
    """The sections in the order they are played, repeats and D.S./D.C. jumps taken."""
    out: list[str] = []
    i, jumped, mode = 0, False, ""
    while i < len(items):
        it = items[i]
        if isinstance(it, str) and it in MARKERS:
            if it.startswith(("ds_", "dc_")) and not jumped:
                jumped, mode = True, it.split("_al_")[1]
                i = items.index("segno") if it.startswith("ds_") else 0
                continue
            if jumped and mode == "coda" and it == "to_coda":
                i = items.index("coda")
                continue
            if jumped and mode == "fine" and it == "fine":
                break
        elif isinstance(it, str):
            out.append(it)
        else:
            out += _expand_repeat(it, not jumped)
        i += 1
    return out


def _form_text(items: list) -> str:
    out = []
    for it in items:
        if isinstance(it, str):
            out.append(it)
        else:
            times = it.get("times", 2)
            out.append("|: " + _form_text(it["repeat"]) + " :|" + (f"x{times}" if times != 2 else ""))
            for k, e in enumerate(it.get("endings") or []):
                out.append(f"[{k + 1} " + _form_text(e) + "]")
    return " ".join(out)


_FORM_TOK = re.compile(r"\|:|:\|(?:x\d+)?|\[\d+|\]|[^\s\[\]|:]+")


def _parse_form(s: str) -> list:
    toks = _FORM_TOK.findall(s)
    pos = 0

    def items(stop: set[str]) -> list:
        nonlocal pos
        out: list = []
        while pos < len(toks) and not any(toks[pos].startswith(x) for x in stop):
            t = toks[pos]
            if t == "|:":
                pos += 1
                body = items({":|"})
                if pos >= len(toks):
                    raise ValueError("a repeat opened with |: is never closed with :|")
                close = toks[pos]
                pos += 1
                rep: dict = {"repeat": body}
                if close != ":|":
                    rep["times"] = int(close[3:])
                endings = []
                while pos < len(toks) and toks[pos].startswith("["):
                    if int(toks[pos][1:]) != len(endings) + 1:
                        raise ValueError(f"ending {toks[pos]} is out of order")
                    pos += 1
                    endings.append(items({"]"}))
                    if pos >= len(toks):
                        raise ValueError("an ending opened with [n is never closed with ]")
                    pos += 1
                if endings:
                    rep["endings"] = endings
                out.append(rep)
            elif t.startswith((":|", "[", "]")):
                raise ValueError(f"unexpected {t!r} in form")
            else:
                out.append(t)
                pos += 1
        return out

    result = items(set())
    return result


# ---- the check ------------------------------------------------------------------------------------------------

def _part_tuning(inst, tuning: Any) -> tuple[str, list[Pitch]]:
    if tuning in (None, "standard"):
        tuning = inst.standard
    return resolve_tuning(tuning)


def check(doc: Any) -> tuple[dict | None, Score | None, list[Finding]]:
    """Validate a salieri-score/0.1 JSON document. Returns (canonical doc, Score, findings). The doc and Score are
    None only when the document is too broken to read at all; otherwise they come back even with errors, so the
    caller can show the findings in place."""
    f: list[Finding] = []
    if not isinstance(doc, dict):
        return None, None, [Finding("INV_PARSE", "a score must be a JSON object")]
    if doc.get("format", FORMAT) != FORMAT:
        f.append(Finding("INV_PARSE", f"format {doc.get('format')!r} is not supported",
                         hint=f"This server reads {FORMAT!r}."))
    for k in sorted(set(doc) - DOC_KEYS):
        f.append(Finding("INV_PARSE", f"unknown top-level field {k!r}", hint=f"Known: {', '.join(sorted(DOC_KEYS))}."))

    # tempo and meter
    tempo, meter = Fraction(90), (4, 4)
    try:
        raw_tempo = doc.get("tempo", 90)
        tempo = Fraction(raw_tempo).limit_denominator(100) if isinstance(raw_tempo, float) else parse_frac(raw_tempo)
        if not 20 <= tempo <= 400:
            f.append(Finding("INV_METER", f"tempo {fmt_frac(tempo)} is outside 20 to 400 BPM"))
            tempo = min(max(tempo, Fraction(20)), Fraction(400))
    except (ValueError, ZeroDivisionError) as e:
        f.append(Finding("INV_PARSE", f"tempo: {e}"))
    m = re.match(r"^\s*(\d+)\s*/\s*(\d+)\s*$", str(doc.get("meter", "4/4")))
    if not m:
        f.append(Finding("INV_PARSE", f"meter {doc.get('meter')!r} must look like \"4/4\" or \"6/8\""))
    else:
        mn, md = int(m.group(1)), int(m.group(2))
        if not 1 <= mn <= 32 or md not in (1, 2, 4, 8, 16, 32):
            f.append(Finding("INV_METER", f"meter {mn}/{md}: numerator 1 to 32 over 1, 2, 4, 8, 16 or 32"))
        else:
            meter = (mn, md)
    unit = _beat_unit(meter)
    bar_q = unit * meter[0]  # quarter notes per bar
    title = doc.get("title")
    if title is not None and not isinstance(title, str):
        f.append(Finding("INV_PARSE", "title must be text"))
        title = None
    key = doc.get("key")
    if key is not None and not isinstance(key, str):
        f.append(Finding("INV_PARSE", "key must be text, such as \"G major\""))
        key = None

    # parts
    parts: dict[str, Part] = {}
    out_parts = []
    raw_parts = doc.get("parts")
    if not isinstance(raw_parts, list) or not raw_parts:
        f.append(Finding("INV_PARSE", "parts must be a non-empty list"))
        raw_parts = []
    for k, p in enumerate(raw_parts):
        if not isinstance(p, dict):
            f.append(Finding("INV_PARSE", f"part {k + 1} must be an object"))
            continue
        for x in sorted(set(p) - PART_KEYS):
            f.append(Finding("INV_PARSE", f"part {p.get('id')!r}: unknown field {x!r}",
                             hint=f"Known: {', '.join(sorted(PART_KEYS))}."))
        pid = p.get("id")
        if not isinstance(pid, str) or not ID_RE.match(pid) or pid in RESERVED:
            f.append(Finding("INV_IDS", f"part id {pid!r} must match [a-z][a-z0-9_-]{{0,31}} and not be reserved"))
            continue
        if pid in parts:
            f.append(Finding("INV_IDS", f"part id {pid!r} is used twice"))
            continue
        inst = REGISTRY.get(p.get("instrument"))
        if inst is None:
            f.append(Finding("INV_REFS", f"part {pid!r}: unknown instrument {p.get('instrument')!r}",
                             hint=f"Instruments: {', '.join(REGISTRY)}."))
            continue
        part = Part(pid, inst.id, name=p.get("name") if isinstance(p.get("name"), str) else None)
        rec = {"id": pid, "instrument": inst.id}
        if inst.fretted:
            try:
                part.tuning_name, part.tuning = _part_tuning(inst, p.get("tuning"))
            except (ValueError, TypeError, AttributeError) as e:
                f.append(Finding("INV_PARSE", f"part {pid!r}: tuning {p.get('tuning')!r}: {e}"))
                continue
            capo = p.get("capo", 0)
            if not isinstance(capo, int) or isinstance(capo, bool) or not 0 <= capo < inst.frets:
                f.append(Finding("INV_FRET", f"part {pid!r}: capo {capo!r} must be a fret from 0 to {inst.frets - 1}"))
                capo = 0
            part.capo = capo
            rec["tuning"] = p.get("tuning") if p.get("tuning") is not None else "standard"
            if capo:
                rec["capo"] = capo
        else:
            for x in ("tuning", "capo"):
                if p.get(x) not in (None, 0):
                    f.append(Finding("INV_FRET", f"part {pid!r}: {inst.name} takes no {x}"))
        if part.name:
            rec["name"] = part.name
        parts[pid] = part
        out_parts.append(rec)

    # sections
    raw_secs = doc.get("sections")
    if not isinstance(raw_secs, list) or not raw_secs:
        f.append(Finding("INV_PARSE", "sections must be a non-empty list"))
        raw_secs = []
    if len(raw_secs) > LIMITS["sections"]:
        f.append(Finding("INV_LIMITS", f"{len(raw_secs)} sections; at most {LIMITS['sections']}"))
    sections: list[Section] = []
    hairpins: list[Hairpin] = []
    out_secs: list[dict] = []
    notes: list[Note] = []
    chords: list[tuple[Fraction, str]] = []
    facts: list[Finding] = []
    unrendered: dict[str, int] = {}
    cursor = Fraction(0)
    total_bars = 0
    for k, s in enumerate(raw_secs):
        if not isinstance(s, dict):
            f.append(Finding("INV_PARSE", f"section {k + 1} must be an object"))
            continue
        sid = s.get("id")
        for x in sorted(set(s) - SECTION_KEYS):
            f.append(Finding("INV_PARSE", f"section {sid!r}: unknown field {x!r}",
                             hint=f"Known: {', '.join(sorted(SECTION_KEYS))}."))
        if not isinstance(sid, str) or not ID_RE.match(sid) or sid in RESERVED:
            f.append(Finding("INV_IDS", f"section id {sid!r} must match [a-z][a-z0-9_-]{{0,31}} and not be reserved"))
            continue
        if any(x.name == sid for x in sections):
            f.append(Finding("INV_IDS", f"section id {sid!r} is used twice"))
            continue
        bars = s.get("bars")
        if not isinstance(bars, int) or isinstance(bars, bool) or bars < 1:
            f.append(Finding("INV_PARSE", f"section {sid!r}: bars must be a whole number of at least 1"))
            continue
        total_bars += bars
        sec = Section(sid, cursor, bars * bar_q, s.get("name") if isinstance(s.get("name"), str) else None)
        rec: dict = {"id": sid}
        if sec.label:
            rec["name"] = sec.label
        rec["bars"] = bars
        if s.get("meter") is not None and str(s.get("meter")).replace(" ", "") != f"{meter[0]}/{meter[1]}":
            f.append(Finding("INV_METER", f"section {sid!r}: meter {s.get('meter')} differs from the score's "
                                          f"{meter[0]}/{meter[1]}", at={"section": sid},
                             hint="Meter changes between sections arrive after 0.1; split the piece or keep one meter."))
        if s.get("tempo") is not None:
            try:
                st = parse_frac(s["tempo"])
                if not 20 <= st <= 400:
                    raise ValueError("outside 20 to 400 BPM")
                rec["tempo"] = int(st) if st.denominator == 1 else fmt_frac(st)
                unrendered["section tempo"] = unrendered.get("section tempo", 0) + 1
            except (ValueError, ZeroDivisionError) as e:
                f.append(Finding("INV_METER", f"section {sid!r}: tempo {s['tempo']!r}: {e}", at={"section": sid}))
        if s.get("swing") is not None:
            try:
                sw = parse_frac(s["swing"])
                if not 0 <= sw < 1:
                    raise ValueError("must be from 0 up to 1 (0 straight, 1/3 triplet swing)")
                rec["swing"] = fmt_frac(sw)
                unrendered["swing"] = unrendered.get("swing", 0) + 1
            except (ValueError, ZeroDivisionError) as e:
                f.append(Finding("INV_PARSE", f"section {sid!r}: swing {s['swing']!r}: {e}", at={"section": sid}))
        sections.append(sec)
        sec_end = cursor + sec.length

        def where(bar: int, beat: Fraction, part: str | None = None) -> dict:
            d = {"section": sid, "bar": bar, "beat": fmt_beat(beat)}
            if part:
                d["part"] = part
            return d

        def position(at: Any, what: str) -> tuple[int, Fraction, Fraction] | None:
            try:
                bar, beat = parse_at(at)
            except (ValueError, ZeroDivisionError) as e:
                f.append(Finding("INV_PARSE", f"section {sid!r}: {what}: {e}", at={"section": sid}))
                return None
            if not 1 <= bar <= bars or not 1 <= beat < meter[0] + 1:
                f.append(Finding("INV_POSITION", f"{what} at {at} is outside section {sid!r} ({bars} bars of "
                                                 f"{meter[0]} beats)", at=where(bar, beat),
                                 hint=f"Bars run 1 to {bars}; beats run from 1 up to but not including {meter[0] + 1}."))
                return None
            return bar, beat, cursor + (bar - 1) * bar_q + (beat - 1) * unit

        # Independent of note attacks: a single held note can contain a whole swell.
        pins = s.get("hairpins", [])
        if not isinstance(pins, list):
            f.append(Finding("INV_PARSE", f"section {sid!r}: hairpins must be a list"))
            pins = []
        for pin in pins:
            if not isinstance(pin, dict) or set(pin) != {"at", "part", "from", "to", "dur"}:
                f.append(Finding("INV_PARSE", f"section {sid!r}: a hairpin takes at, part, from, to, dur"))
                continue
            pos = position(pin["at"], "hairpin")
            if pos is None:
                continue
            bar, beat, t = pos
            pid, opening, target = pin["part"], pin["from"], pin["to"]
            if not isinstance(pid, str) or pid not in parts:
                f.append(Finding("INV_REFS", "unknown hairpin part", at=where(bar, beat)))
                continue
            if opening == target or not all(isinstance(x, str) and x in DYNAMICS for x in (opening, target)):
                f.append(Finding("INV_PARSE", "a hairpin needs two different dynamics", at=where(bar, beat, pid)))
                continue
            try:
                dur = parse_frac(pin["dur"])
                if dur <= 0 or t + dur * 4 > sec_end:
                    raise ValueError
            except (ValueError, ZeroDivisionError):
                f.append(Finding("INV_DURATION", "hairpin must have positive duration within its section",
                                 at=where(bar, beat, pid)))
                continue
            hairpins.append(Hairpin(pid, t, t + dur * 4, opening, target))
            rec.setdefault("hairpins", []).append(dict(pin, at=fmt_at(bar, beat), dur=fmt_frac(dur)))
        if "hairpins" in rec:
            rec["hairpins"].sort(key=lambda h: (parse_at(h["at"]), h["part"]))

        # chords
        out_chords = []
        seen_chord: set[tuple[int, Fraction]] = set()
        raw_chords = s.get("chords") or []
        if not isinstance(raw_chords, list):
            f.append(Finding("INV_PARSE", f"section {sid!r}: chords must be a list"))
            raw_chords = []
        for c in raw_chords:
            if not isinstance(c, dict) or not isinstance(c.get("symbol"), str) or not c["symbol"].strip():
                f.append(Finding("INV_PARSE", f"section {sid!r}: a chord needs 'at' and a text 'symbol'"))
                continue
            for x in sorted(set(c) - CHORD_KEYS):
                f.append(Finding("INV_PARSE", f"section {sid!r}: chord field {x!r} is unknown"))
            pos = position(c.get("at"), f"chord {c['symbol']}")
            if pos is None:
                continue
            bar, beat, t = pos
            if (bar, beat) in seen_chord:
                f.append(Finding("INV_POSITION", f"two chord symbols at {fmt_at(bar, beat)}", at=where(bar, beat)))
                continue
            seen_chord.add((bar, beat))
            sym = c["symbol"].strip()
            if " " in sym:
                f.append(Finding("INV_PARSE", f"chord symbol {sym!r} contains a space", at=where(bar, beat)))
                continue
            chords.append((t, sym))
            out_chords.append({"at": fmt_at(bar, beat), "symbol": sym})
            if chord_pitch_classes(sym) is None:
                facts.append(Finding("W_CHORD_UNREAD", f"chord symbol {sym!r} could not be read, so it is shown but "
                                                       "not checked against the notes", at=where(bar, beat)))

        # notes
        out_notes = []
        raw_notes = s.get("notes") or []
        if not isinstance(raw_notes, list):
            f.append(Finding("INV_PARSE", f"section {sid!r}: notes must be a list"))
            raw_notes = []
        onset_strings: dict[tuple[str, int, Fraction], Note] = {}
        onset_pitches: set[tuple[str, Fraction, int]] = set()
        strum_groups: dict[tuple[str, Fraction], list[tuple[Note, str]]] = {}
        for n in raw_notes:
            if not isinstance(n, dict):
                f.append(Finding("INV_PARSE", f"section {sid!r}: each note must be an object"))
                continue
            bad = sorted(set(n) - NOTE_KEYS)
            if bad:
                f.append(Finding("INV_PARSE", f"section {sid!r}: unknown note field(s) {bad}",
                                 hint=f"Known: {', '.join(sorted(NOTE_KEYS))}."))
                continue
            pos = position(n.get("at"), "note")
            if pos is None:
                continue
            bar, beat, t = pos
            pid = n.get("part")
            part = parts.get(pid)
            at = where(bar, beat, pid if isinstance(pid, str) else None)
            if part is None:
                f.append(Finding("INV_REFS", f"note names part {pid!r}, which does not exist", at=at,
                                 hint=f"Parts: {', '.join(parts) or 'none'}."))
                continue
            inst = REGISTRY[part.instrument]
            try:
                dur = parse_frac(n.get("dur"))
                if dur <= 0:
                    raise ValueError("must be above 0")
            except (ValueError, ZeroDivisionError, TypeError) as e:
                f.append(Finding("INV_DURATION", f"duration {n.get('dur')!r}: {e}", at=at,
                                 hint="Durations are fractions of a whole note: 1/4 quarter, 3/8 dotted quarter."))
                continue
            d = dur * 4
            if t + d > sec_end:
                f.append(Finding("INV_DURATION", f"note lasting {fmt_frac(dur)} runs past the end of section {sid!r}",
                                 at=at, hint=f"Shorten it to at most {fmt_frac((sec_end - t) / 4)}."))
                continue
            written = None
            if n.get("pitch") is not None:
                try:
                    written = Pitch.parse(str(n["pitch"]))
                except ValueError as e:
                    f.append(Finding("INV_PITCH", str(e), at=at))
                    continue
                if not -2 <= written.accidental <= 2:
                    f.append(Finding("INV_PITCH", f"{n['pitch']} has more than two accidentals", at=at))
                    continue
            string, fret = n.get("string"), n.get("fret")
            rec_n: dict = {"at": fmt_at(bar, beat), "part": pid}
            if inst.fretted:
                if (string is None) != (fret is None):
                    f.append(Finding("INV_FRET", "give string and fret together, or neither", at=at))
                    continue
                if string is not None:
                    if not isinstance(string, int) or isinstance(string, bool) \
                            or not 1 <= string <= len(part.tuning):
                        f.append(Finding("INV_FRET", f"string {string!r} does not exist", at=at,
                                         hint=f"This {part.tuning_name} {inst.name.lower()} has strings 1 to "
                                              f"{len(part.tuning)}, 1 the highest."))
                        continue
                    if not isinstance(fret, int) or isinstance(fret, bool) or not 0 <= fret <= inst.frets - part.capo:
                        f.append(Finding("INV_FRET", f"fret {fret!r} is out of range", at=at,
                                         hint=f"Frets run 0 to {inst.frets - part.capo} above the capo."))
                        continue
                    sounding = part.open_pitch(string).midi + part.capo + fret
                    if written is not None and written.midi != sounding:
                        right = _assign(part, inst, written)
                        f.append(Finding("INV_AGREE", f"string {string} fret {fret} sounds "
                                                      f"{Pitch.from_midi(sounding)}, but the note says {written}",
                                         at=at, hint=(f"Use s{right[0]}f{right[1]} for {written}, " if right else "")
                                         + f"or write {Pitch.from_midi(sounding)}."))
                        continue
                    if written is None:
                        written = Pitch.from_midi(sounding)
                else:
                    if written is None:
                        f.append(Finding("INV_PARSE", "a note needs a pitch, or a string and fret", at=at))
                        continue
                    sf = _assign(part, inst, written)
                    if sf is None:
                        f.append(Finding("INV_FRET", f"{written} is not reachable on any string", at=at,
                                         hint=f"{part.tuning_name} with capo {part.capo} reaches "
                                              f"{Pitch.from_midi(part.tuning[0].midi + part.capo)} to "
                                              f"{Pitch.from_midi(part.tuning[-1].midi + inst.frets)}."))
                        continue
                    string, fret = sf
                    facts.append(Finding("F_PLACED", f"{written} placed on string {string} fret {fret}", at=at))
                rec_n.update({"string": string, "fret": fret})
            else:
                if string is not None or fret is not None:
                    f.append(Finding("INV_FRET", f"{inst.name} takes no string or fret", at=at))
                    continue
                if written is None:
                    f.append(Finding("INV_PARSE", "a note needs a pitch", at=at))
                    continue
                lo, hi = inst.range_midi
                if not lo <= written.midi <= hi:
                    f.append(Finding("INV_PITCH", f"{written} is outside the {inst.name.lower()} range", at=at,
                                     hint=f"{inst.name} accepts pitches from {Pitch.from_midi(lo)} to {Pitch.from_midi(hi)}."))
                    continue
            rec_n["pitch"] = str(written)
            rec_n["dur"] = fmt_frac(dur)
            # expressive fields
            vel, ring, strum = 2, (False if inst.fretted else None), None  # sounds for its duration unless let_ring
            ok = True
            if n.get("dyn") is not None:
                if not isinstance(n["dyn"], str) or n["dyn"] not in DYNAMICS:
                    f.append(Finding("INV_PARSE", f"dyn {n['dyn']!r} is unknown", at=at,
                                     hint=f"Dynamics: {', '.join(DYNAMICS)}."))
                    ok = False
                else:
                    rec_n["dyn"] = n["dyn"]
            # Older event scores used velocity alone. Keep it through draft migration without
            # turning a sample layer into a printed p or f.
            if "vel" in n:
                if type(n["vel"]) is not int or n["vel"] not in (1, 2, 3):
                    f.append(Finding("INV_PARSE", "vel must be 1, 2 or 3", at=at))
                    ok = False
                else:
                    rec_n["vel"] = vel = n["vel"]
            for flag in FLAGS:
                if n.get(flag) is None or n.get(flag) is False:
                    continue
                if n[flag] is not True:
                    f.append(Finding("INV_PARSE", f"{flag} must be true or absent", at=at))
                    ok = False
                    continue
                rec_n[flag] = True
                if flag == "let_ring" and inst.fretted:
                    ring = True
                elif flag not in inst.renders:
                    unrendered[flag] = unrendered.get(flag, 0) + 1
            for name, allowed in VALUED.items():
                v = n.get(name)
                if v is None:
                    continue
                if name == "bend":
                    try:
                        b = parse_frac(v)
                        if not 0 < b <= 3:
                            raise ValueError("bends run above 0 up to 3 tones")
                        rec_n["bend"] = fmt_frac(b)
                    except (ValueError, ZeroDivisionError) as e:
                        f.append(Finding("INV_PARSE", f"bend {v!r}: {e}", at=at))
                        ok = False
                        continue
                elif v not in allowed:
                    f.append(Finding("INV_PARSE", f"{name} {v!r} is unknown", at=at,
                                     hint=f"{name}: {', '.join(allowed)}."))
                    ok = False
                    continue
                else:
                    rec_n[name] = v
                if name == "strum" and inst.fretted:
                    strum = v
                elif name not in inst.renders:
                    unrendered[name] = unrendered.get(name, 0) + 1
            if not ok:
                continue
            if inst.fretted:
                k2 = (pid, string, t)
                if k2 in onset_strings:
                    f.append(Finding("INV_STRING", f"string {string} starts two notes at once", at=at,
                                     hint="Move one note to another string, or drop it."))
                    continue
            k3 = (pid, t, written.midi)
            if k3 in onset_pitches:
                f.append(Finding("INV_PITCH", f"{written} is played twice at once by part {pid!r}", at=at))
                continue
            onset_pitches.add(k3)
            note = Note(pid, t, d, written, vel, string if inst.fretted else None, fret if inst.fretted else None,
                        ring, dyn=rec_n.get("dyn"))
            if inst.fretted:
                onset_strings[(pid, string, t)] = note
            if strum:
                strum_groups.setdefault((pid, t), []).append((note, strum))
            notes.append(note)
            out_notes.append(rec_n)
        for group in strum_groups.values():
            direction = group[0][1]
            ordered = sorted((g[0] for g in group), key=lambda x: x.pitch.midi, reverse=direction == "up")
            for i, nn in enumerate(ordered):
                nn.strum_order, nn.strum = i, direction
        order = {p: i for i, p in enumerate(parts)}
        out_chords.sort(key=lambda c: parse_at(c["at"]))
        out_notes.sort(key=lambda n: (parse_at(n["at"]), order.get(n["part"], 99), n.get("string", 0),
                                      Pitch.parse(n["pitch"]).midi))
        if out_chords:
            rec["chords"] = out_chords
        if out_notes:
            rec["notes"] = out_notes
        out_secs.append(rec)
        cursor = sec_end

    if total_bars > LIMITS["bars"]:
        f.append(Finding("INV_LIMITS", f"{total_bars} written bars; at most {LIMITS['bars']}"))
    if len(notes) > LIMITS["notes"]:
        f.append(Finding("INV_LIMITS", f"{len(notes)} notes; at most {LIMITS['notes']}"))

    ids = {s.name for s in sections}
    form_items = doc.get("form")
    if form_items is None:
        form_items = [s.name for s in sections]
    form_findings: list[Finding] = []
    _check_form(form_items, ids, form_findings)
    f += form_findings
    played = expand_form(form_items) if not errors(form_findings) else [s.name for s in sections]
    played = [x for x in played if x in ids]

    out_doc: dict = {"format": FORMAT}
    if title:
        out_doc["title"] = title
    out_doc["tempo"] = int(tempo) if tempo.denominator == 1 else fmt_frac(tempo)
    out_doc["meter"] = f"{meter[0]}/{meter[1]}"
    if key:
        out_doc["key"] = key
    out_doc["parts"] = out_parts
    out_doc["sections"] = out_secs
    if doc.get("form") is not None:
        out_doc["form"] = form_items

    if not parts or not sections:
        return out_doc, None, f + facts
    score = Score(float(tempo), meter, parts, sorted(notes, key=lambda n: (n.t, n.strum_order)), [], sorted(chords),
                  {}, sections, played, cursor, hairpins)
    f.extend(Finding("INV_POSITION", problem) for problem in hairpin_errors(score))
    resolve_dynamics(score)
    facts = _facts(score, unrendered) + facts
    return out_doc, score, f + facts


def _assign(part: Part, inst, p: Pitch) -> tuple[int, int] | None:
    """The open string if the pitch is one, else the string giving the lowest fret (an exact rule, not taste)."""
    best = None
    for s in range(1, len(part.tuning) + 1):
        fr = p.midi - part.open_pitch(s).midi - part.capo
        if 0 <= fr <= inst.frets - part.capo:
            cost = (fr != 0, fr)
            if best is None or cost < best[0]:
                best = (cost, s, fr)
    return None if best is None else (best[1], best[2])


def restrike_times(score: Score, n: Note) -> list[Fraction]:
    """When n's string is struck again or damped (sorted), which is when a ringing note stops."""
    ts = [m.t for m in score.notes if m.part == n.part and m.string == n.string and m is not n]
    ts += [d.t for d in score.damps if d.part == n.part and d.string == n.string]
    return sorted(ts)


def _locate(score: Score, t: Fraction) -> dict:
    unit = _beat_unit(score.meter)
    for s in score.sections:
        if s.start <= t < s.start + s.length:
            off = t - s.start
            bar = int(off // score.beats_per_bar)
            return {"section": s.name, "bar": bar + 1, "beat": fmt_beat((off - bar * score.beats_per_bar) / unit + 1)}
    return {}


def _facts(score: Score, unrendered: dict[str, int]) -> list[Finding]:
    out: list[Finding] = []
    bpb = score.beats_per_bar
    written = score.length_beats / bpb
    played = sum((s.length for name in score.form for s in score.sections if s.name == name), Fraction(0))
    secs = float(played) * 60 / score.tempo_bpm
    out.append(Finding("F_LENGTH", f"{fmt_frac(written)} bars written; the form plays {fmt_frac(played / bpb)} bars "
                                   f"({' '.join(score.form)}), {secs:.0f} s at {score.tempo_bpm:g} BPM"))
    marked = [n for n in score.notes if n.dyn]
    if marked or score.hairpins:
        labels = []
        for s in score.sections:
            pins = [h for h in score.hairpins if s.start <= h.t < s.start + s.length]
            changes = dynamic_marks([n for n in marked if s.start <= n.t < s.start + s.length], pins)
            starts = {(h.part, h.t): h for h in pins}
            ends = {(h.part, h.end) for h in pins}
            for (pid, t), values in changes.items():
                if h := starts.get((pid, t)):
                    label = f"{h.direction} {h.opening} to {h.target} over {fmt_frac((h.end - h.t) / 4)}"
                elif (pid, t) in ends:
                    continue  # included in the hairpin description
                else:
                    label = "/".join(values)
                at = _locate(score, t)
                labels.append(f"{s.name} {at['bar']}:{at['beat']} {pid} {label}")
                if len(labels) > 12:
                    break
            if len(labels) > 12:
                break
        out.append(Finding("F_DYNAMICS", "Written dynamics: " + ", ".join(labels[:12])
                           + (", … (see draft for the rest)" if len(labels) > 12 else "")))
    for s in score.sections:
        if not any(s.start <= n.t < s.start + s.length for n in score.notes):
            out.append(Finding("F_EMPTY_SECTION", f"section {s.name!r} has no notes", at={"section": s.name}))
        if s.name not in score.form:
            out.append(Finding("W_UNPLAYED_SECTION", f"section {s.name!r} is written but the form never plays it",
                               at={"section": s.name}))
    for what, count in sorted(unrendered.items()):
        out.append(Finding("F_NOT_RENDERED", f"{what} appears {count} time{'s' * (count != 1)}; it is kept and shown "
                                             "but the audio does not play it yet"))
    # fretted voicings: what each onset sounds, the fret span, open strings
    groups: dict[tuple[str, Fraction], list[Note]] = {}
    for n in score.notes:
        if n.string is not None:
            groups.setdefault((n.part, n.t), []).append(n)
    for (pid, t), ns in sorted(groups.items(), key=lambda x: (x[0][1], x[0][0])):
        if len(ns) < 2:
            continue
        frets = [n.fret for n in ns if n.fret]
        desc = " ".join(f"{n.pitch}(s{n.string}f{n.fret})" for n in sorted(ns, key=lambda n: -n.string))
        bits = [f"sounds {desc}"]
        if frets:
            bits.append(f"frets {min(frets)}-{max(frets)} (span {max(frets) - min(frets)})")
        opens = sorted((n.string for n in ns if n.fret == 0), reverse=True)
        if opens:
            bits.append(f"open strings {opens}")
        out.append(Finding("F_VOICING", "; ".join(bits), at={**_locate(score, t), "part": pid}))
    # left-hand reach per fretted part: fretted notes that sound together (held notes included), fret range
    by_part: dict[str, list[Note]] = {}
    for n in score.notes:
        if n.string is not None:
            by_part.setdefault(n.part, []).append(n)
    for pid, ns in by_part.items():
        fretted = [n.fret for n in ns if n.fret]
        opens = sum(1 for n in ns if n.fret == 0)
        widest: dict[int, list[tuple[Fraction, list[Note]]]] = {}
        for t in sorted({n.t for n in ns}):
            sounding = [n for n in ns if n.t <= t < n.t + n.d and n.fret]
            if len(sounding) < 2:
                continue
            span = max(n.fret for n in sounding) - min(n.fret for n in sounding)
            if span > 0:
                widest.setdefault(span, []).append((t, sounding))
        low, high = min(ns, key=lambda n: n.pitch.midi), max(ns, key=lambda n: n.pitch.midi)
        per_string: dict[int, int] = {}
        for n in ns:
            per_string[n.string] = per_string.get(n.string, 0) + 1
        bits = [f"sounds {low.pitch}-{high.pitch}",
                "notes per string " + " ".join(f"s{k}:{v}" for k, v in sorted(per_string.items())),
                f"frets used {min(fretted)}-{max(fretted)}" if fretted else "no fretted notes",
                f"{opens} open-string note{'s' * (opens != 1)} of {len(ns)}"]
        top = sorted(widest, reverse=True)[:3]
        if top:
            t0, snd = widest[top[0]][0]
            lo, hi = min(snd, key=lambda n: n.fret), max(snd, key=lambda n: n.fret)
            where = lambda t: "{section} {bar}:{beat}".format(**_locate(score, t)) if _locate(score, t) else str(t)
            bits.append(f"widest span among fretted notes sounding together: {top[0]} frets at {where(t0)} "
                        f"({hi.pitch} s{hi.string}f{hi.fret} with {lo.pitch} s{lo.string}f{lo.fret})")
            bits.append("widest spans: " + "; ".join(
                f"{sp} at " + ", ".join(where(t) for t, _ in widest[sp][:6])
                + (f" (+{len(widest[sp]) - 6} more)" if len(widest[sp]) > 6 else "") for sp in top))
        else:
            bits.append("no two fretted notes sound together on different frets")
        out.append(Finding("F_REACH", f"{pid}: " + "; ".join(bits), at={"part": pid}))
    # let_ring open strings ring until the string is struck again: say when that carries through chord changes
    changes = sorted((t, sym) for t, sym in score.chords)
    for n in score.notes:
        if not (n.ring and n.is_open):
            continue
        later = [t for t in restrike_times(score, n) if t > n.t]
        end = later[0] if later else score.length_beats
        crossed = [(t, sym) for t, sym in changes if n.t < t < end]
        if not crossed:
            continue
        here = _locate(score, n.t)
        where = lambda t: "{section} {bar}:{beat}".format(**_locate(score, t)) if _locate(score, t) else fmt_frac(t)
        out.append(Finding("W_RINGS_ON", f"open {n.pitch} (string {n.string}) struck at {where(n.t)} rings "
                                         f"{fmt_frac(end - n.t)} beats, to {where(end) if later else 'the end'}, "
                                         "through " + ", ".join(f"{sym} at {where(t)}" for t, sym in crossed[:4])
                                         + (" and more" if len(crossed) > 4 else ""),
                           at={**here, "part": n.part},
                           hint="let_ring keeps an open string sounding until it is struck again. If it should "
                                "stop at the chord change, drop let_ring and write the duration it should last."))
    # chord symbols against what sounds at that moment, in every part
    for t, sym in score.chords:
        parsed = chord_pitch_classes(sym)
        if parsed is None:
            continue
        implied, bass, _ = parsed
        sounding = [n for n in score.notes if n.t <= t < n.t + n.d]
        if not sounding:
            continue
        pcs = {n.pitch.pc for n in sounding}
        bits = []
        if pcs - implied:
            bits.append("also sounds " + ",".join(chord_tone_names(sym, pcs - implied, [n.pitch for n in sounding])))
        if implied - pcs:
            bits.append("omits " + ",".join(chord_tone_names(sym, implied - pcs)))
        lowest = min(sounding, key=lambda n: n.pitch.midi).pitch
        if bass is not None and lowest.pc != bass:
            bits.append(f"lowest note is {lowest}, not the slash bass")
        if bits:
            out.append(Finding("F_CHORD_TONES", f"{sym}: " + "; ".join(bits), at=_locate(score, t)))
    return out


# ---- draft text -----------------------------------------------------------------------------------------------

def to_text(doc: dict) -> str:
    """The canonical draft text of a canonical document (as returned by `check`)."""
    lines = [TEXT_HEADER]
    if doc.get("title"):
        lines.append(f"title {_quote(doc['title'])}")
    lines.append(f"tempo {doc.get('tempo', 90)}")
    lines.append(f"meter {doc.get('meter', '4/4')}")
    if doc.get("key"):
        lines.append(f"key {doc['key']}")
    for p in doc.get("parts", []):
        bits = [f"part {p['id']} {p['instrument']}"]
        if "tuning" in p:
            t = p["tuning"]
            bits.append("tuning=" + (",".join(t) if isinstance(t, list) else (t if " " not in t else _quote(t))))
        if p.get("capo"):
            bits.append(f"capo={p['capo']}")
        if p.get("name"):
            bits.append(f"name={_quote(p['name'])}")
        lines.append(" ".join(bits))
    if doc.get("form") is not None:
        lines.append("form " + _form_text(doc["form"]))
    for s in doc.get("sections", []):
        lines.append("")
        bits = [f"section {s['id']}"]
        if s.get("name"):
            bits.append(_quote(s["name"]))
        bits.append(f"bars={s['bars']}")
        for k in ("tempo", "swing"):
            if s.get(k) is not None:
                bits.append(f"{k}={s[k]}")
        lines.append(" ".join(bits))
        events = [(parse_at(c["at"]), 0, f"{s['id']} {c['at']} chord {c['symbol']}") for c in s.get("chords", [])]
        for h in s.get("hairpins", []):
            events.append((parse_at(h["at"]), 0, f"{s['id']} {h['at']} {h['part']} hairpin "
                           f"{h['from']} {h['to']} {h['dur']}"))
        for i, n in enumerate(s.get("notes", [])):
            events.append((parse_at(n["at"]), 1 + i, _note_line(s["id"], n)))
        for _, _, line in sorted(events, key=lambda e: (e[0], e[1])):
            lines.append(line)
    return "\n".join(lines) + "\n"


def _note_line(sid: str, n: dict) -> str:
    bits = [sid, n["at"], n["part"]]
    if n.get("string") is not None:
        bits.append(f"s{n['string']}f{n['fret']}")
    bits += [n["pitch"], n["dur"]]
    if n.get("dyn"):
        bits.append(n["dyn"])
    if "vel" in n:
        bits.append(f"vel={n['vel']}")
    bits += [flag for flag in FLAGS if n.get(flag)]
    bits += [f"{k}={n[k]}" for k in VALUED if n.get(k) is not None]
    return " ".join(bits)


def parse_text(text: str) -> tuple[dict | None, list[Finding]]:
    """Draft text to a JSON document (not yet checked). Findings here are INV_PARSE / INV_LIMITS with a line."""
    f: list[Finding] = []
    if len(text.encode()) > LIMITS["text_bytes"]:
        return None, [Finding("INV_LIMITS", f"draft text is over {LIMITS['text_bytes']:,} bytes")]
    doc: dict = {"format": FORMAT, "parts": [], "sections": []}
    lines = text.splitlines()
    first = next((i for i, x in enumerate(lines) if x.strip()), None)
    if first is None or lines[first].strip() != TEXT_HEADER:
        return None, [Finding("INV_PARSE", f"the draft must start with the line {TEXT_HEADER!r}", at={"line": 1})]
    by_id: dict[str, dict] = {}
    for ln, raw in enumerate(lines, 1):
        line = raw.strip()
        if ln <= first + 1 or not line:
            continue
        at = {"line": ln}
        try:
            toks = shlex.split(line)
        except ValueError as e:
            f.append(Finding("INV_PARSE", f"line {ln}: {e}", at=at, hint="Check the quotes on this line."))
            continue
        head = toks[0]
        try:
            if head == "title":
                doc["title"] = " ".join(toks[1:])
            elif head == "tempo":
                doc["tempo"] = _num(toks[1])
            elif head == "meter":
                doc["meter"] = toks[1]
            elif head == "key":
                doc["key"] = line[3:].strip()
            elif head == "part":
                p: dict = {"id": toks[1], "instrument": toks[2]}
                for kv in toks[3:]:
                    k, v = _kv(kv)
                    if k == "tuning":
                        p["tuning"] = v.split(",") if "," in v else v
                    elif k == "capo":
                        p["capo"] = int(v)
                    elif k == "name":
                        p["name"] = v
                    else:
                        raise ValueError(f"unknown part setting {k!r}; known: tuning, capo, name")
                doc["parts"].append(p)
            elif head == "form":
                doc["form"] = _parse_form(line[4:])
            elif head == "section":
                s: dict = {"id": toks[1]}
                for tok in toks[2:]:
                    if "=" in tok:
                        k, v = _kv(tok)
                        if k == "bars":
                            s["bars"] = int(v)
                        elif k in ("tempo", "swing", "meter"):
                            s[k] = v
                        else:
                            raise ValueError(f"unknown section setting {k!r}; known: bars, tempo, swing")
                    else:
                        s["name"] = tok
                if toks[1] in by_id:
                    raise ValueError(f"section {toks[1]!r} is declared twice")
                by_id[toks[1]] = s
                doc["sections"].append(s)
            elif head in by_id:
                s = by_id[head]
                if len(toks) < 3:
                    raise ValueError("an event line is: section bar:beat part ... or section bar:beat chord SYMBOL")
                if toks[2] == "chord":
                    if len(toks) != 4:
                        raise ValueError("a chord line is: section bar:beat chord SYMBOL (no spaces in the symbol)")
                    s.setdefault("chords", []).append({"at": toks[1], "symbol": toks[3]})
                elif toks[3:4] == ["hairpin"]:
                    if len(toks) != 7:
                        raise ValueError("a hairpin line is: section bar:beat part hairpin FROM TO DURATION")
                    s.setdefault("hairpins", []).append({"at": toks[1], "part": toks[2], "from": toks[4],
                                                          "to": toks[5], "dur": toks[6]})
                else:
                    s.setdefault("notes", []).append(_parse_note(toks))
            else:
                known = ", ".join(by_id) or "none yet"
                raise ValueError(f"{head!r} is not a keyword or a declared section (sections so far: {known}); "
                                 "a section line must come before its events")
        except (ValueError, IndexError) as e:
            f.append(Finding("INV_PARSE", f"line {ln}: {e}", at=at))
    return doc, f


def _num(s: str) -> Any:
    v = parse_frac(s)
    return int(v) if v.denominator == 1 else s


def _kv(tok: str) -> tuple[str, str]:
    if "=" not in tok:
        raise ValueError(f"expected key=value, got {tok!r}")
    k, v = tok.split("=", 1)
    return k, v


def _parse_note(toks: list[str]) -> dict:
    n: dict = {"at": toks[1], "part": toks[2]}
    for tok in toks[3:]:
        m = SF_RE.match(tok)
        if m:
            n["string"], n["fret"] = int(m.group(1)), int(m.group(2))
        elif PITCH_RE.match(tok) and "pitch" not in n:
            n["pitch"] = tok
        elif FRACTION_RE.match(tok) and "dur" not in n:
            n["dur"] = tok
        elif tok in DYNAMICS:
            n["dyn"] = tok
        elif tok in FLAGS:
            n[tok] = True
        elif tok in ("vel=1", "vel=2", "vel=3"):
            n["vel"] = int(tok[-1])
        elif "=" in tok:
            k, v = _kv(tok)
            if k not in VALUED:
                raise ValueError(f"unknown setting {k!r}; known: {', '.join(VALUED)}")
            n[k] = v
        else:
            raise ValueError(f"unknown word {tok!r}; a note line is: section bar:beat part [sNfM] [pitch] duration "
                             f"[dynamic] [flags] [key=value]; flags: {', '.join(FLAGS)}; "
                             f"dynamics: {', '.join(DYNAMICS)}; settings: {', '.join(VALUED)}")
    if "dur" not in n:
        raise ValueError("the note has no duration (a fraction of a whole note, e.g. 1/4)")
    return n


def check_text(text: str) -> tuple[dict | None, Score | None, list[Finding]]:
    doc, f = parse_text(text)
    if doc is None or errors(f):
        return doc, None, f
    out, score, g = check(doc)
    return out, score, f + g


# ---- from the internal model ------------------------------------------------------------------------------------

def _slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-") or "s"
    if not base[0].isalpha():
        base = "s" + base
    base = base[:28]
    if base in RESERVED:
        base += "-1"
    out, k = base, 2
    while out in taken:
        out, k = f"{base}-{k}", k + 1
    taken.add(out)
    return out


def from_score(score: Score, title: str | None = None) -> dict:
    """An internal Score (e.g. an older proposal) as a salieri-score/0.1 document."""
    unit = _beat_unit(score.meter)
    bpb = score.beats_per_bar
    taken: set[str] = set()
    pid = {p: _slug(p, taken) for p in score.parts}
    parts = []
    for p in score.parts.values():
        rec: dict = {"id": pid[p.id], "instrument": p.instrument}
        if p.fretted:
            rec["tuning"] = p.tuning_name
            if p.capo:
                rec["capo"] = p.capo
        if p.name:
            rec["name"] = p.name
        parts.append(rec)
    if score.sections:
        spans = [(s.name, s.label, s.start, s.length) for s in score.sections]
    else:
        spans = [("main", None, Fraction(0), max(bpb, Fraction(math.ceil(score.length_beats / bpb)) * bpb))]
    secs, sid = [], {}
    for name, label, start, length in spans:
        sid[name] = _slug(name, taken)
        rec = {"id": sid[name]}
        full = f"{name} {label}".strip() if label else name
        if full != sid[name]:
            rec["name"] = full
        rec["bars"] = max(1, math.ceil(length / bpb))

        def at(t: Fraction) -> str:
            off = t - start
            bar = int(off // bpb)
            return fmt_at(bar + 1, (off - bar * bpb) / unit + 1)

        inside = lambda t: start <= t < start + length
        for h in score.hairpins:
            if inside(h.t):
                rec.setdefault("hairpins", []).append({"at": at(h.t), "part": pid[h.part], "from": h.opening,
                                                       "to": h.target, "dur": fmt_frac((h.end - h.t) / 4)})
        rec["chords"] = [{"at": at(t), "symbol": c.replace(" ", "")} for t, c in score.chords if inside(t)]
        notes = []
        for n in score.notes:
            if not inside(n.t):
                continue
            nn: dict = {"at": at(n.t), "part": pid[n.part]}
            if n.string is not None:
                nn["string"], nn["fret"] = n.string, n.fret
            nn["pitch"] = str(n.pitch)
            nn["dur"] = fmt_frac(min(n.d, start + length - n.t) / 4)
            if n.dyn:
                nn["dyn"] = n.dyn
            elif n.vel != 2:
                nn["vel"] = n.vel
            if n.ring:
                nn["let_ring"] = True
            if n.strum in ("down", "up"):
                nn["strum"] = n.strum
            notes.append(nn)
        rec["notes"] = notes
        secs.append(rec)
    doc: dict = {"format": FORMAT}
    if title:
        doc["title"] = title
    tempo = Fraction(score.tempo_bpm).limit_denominator(100)
    doc.update({"tempo": int(tempo) if tempo.denominator == 1 else fmt_frac(tempo),
                "meter": f"{score.meter[0]}/{score.meter[1]}", "parts": parts, "sections": secs})
    if score.sections and score.form != [s.name for s in score.sections]:
        doc["form"] = [sid[x] for x in score.form]
    return doc
