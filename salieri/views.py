"""Plain-text score views: a chord chart per section, and an aligned grid where every part shares bar lines.

The grid is laid out like a score: each line ("system") covers a few bars, with the chord symbols on top and
every part stacked beneath, so bar lines and beats line up vertically across parts. Fretted parts are shown as
tab (one row per string, fret numbers). Other parts show the pitch names struck at each onset, highest on top.
Long material wraps into several systems instead of scrolling sideways.
"""
from __future__ import annotations

from fractions import Fraction

from salieri.music.score import Part, Score, Section, dynamic_marks, runs

MAX_WIDTH = 100  # characters of music per system in plain text, after the row labels


def _fmt(x: Fraction) -> str:
    return str(x.numerator) if x.denominator == 1 else f"{x.numerator}/{x.denominator}"


def _spans(score: Score) -> list[tuple[Section | None, Fraction, Fraction]]:
    """Each section once, as written (what the composer edits)."""
    if score.sections:
        return [(s, s.start, s.start + s.length) for s in score.sections]
    return [(None, Fraction(0), score.length_beats)]


def _played(score: Score) -> list[tuple[Section | None, Fraction, Fraction, int]]:
    """What the page shows: the form's runs in playing order, each written once with how many times it plays in a
    row, and a section that comes back later written out again. Matches performed(), so no bar the audio plays is
    missing from the tab or grid."""
    if score.sections:
        return [(s, s.start, s.start + s.length, n) for s, n in runs(score)]
    return [(None, Fraction(0), score.length_beats, 1)]


def _heading(sec: Section | None, score: Score, times: int = 1) -> str:
    if sec is None:
        return ""
    n = sec.length / score.beats_per_bar
    return (f"[{sec.name}]" + (f" {sec.label}," if sec.label else "") + f" {_fmt(n)} bar{'' if n == 1 else 's'}"
            + (f", played {times}\u00d7" if times > 1 else ""))


def form_line(score: Score) -> str:
    if not score.sections:
        return ""
    by = {s.name: s for s in score.sections}
    played = sum((by[x].length for x in score.form), Fraction(0)) / score.beats_per_bar
    return f"Form: {' '.join(score.form)} ({_fmt(played)} bars)"


def chart(score: Score) -> str:
    """Chord symbols bar by bar, grouped by section: a lead-sheet skeleton."""
    bpb = score.beats_per_bar
    chords = sorted(score.chords)
    out = ["Chords"] + ([form_line(score)] if score.sections else [])
    for sec, start, end in _spans(score):
        if sec:
            out.append(_heading(sec, score))
        nbars = int(-(-(end - start) // bpb))
        cells, held = [], None
        for b in range(nbars):
            t0, t1 = start + b * bpb, min(start + (b + 1) * bpb, end)
            here = [c for t, c in chords if t0 <= t < t1]
            if here:
                cells.append(" ".join(dict.fromkeys(here)))
                held = here[-1]
            else:
                cells.append("%" if held else "-")
        for i in range(0, len(cells), 4):
            out.append("| " + " | ".join(f"{c:<9}" for c in cells[i:i + 4]) + " |")
    return "\n".join(out)


def _name(p: Part) -> str:
    return p.name or p.id


def _part_rows(score: Score, part: Part, start: Fraction, end: Fraction) -> tuple[list[str], int]:
    """Row labels for a part and its row count within [start, end)."""
    if part.fretted:
        return [p.name for p in reversed(part.tuning)], len(part.tuning)
    depth = max([sum(1 for n in score.notes if n.part == part.id and n.t == t)
                 for t in {n.t for n in score.notes if n.part == part.id and start <= n.t < end}] or [1])
    return [""] * depth, depth


def _cells(score: Score, part: Part, t: Fraction, nrows: int) -> list[str]:
    notes = [n for n in score.notes if n.part == part.id and n.t == t]
    if part.fretted:
        cells = ["-"] * nrows
        for n in notes:
            cells[n.string - 1] = str(n.fret)
        for d in score.damps:
            if d.part == part.id and d.t == t and cells[d.string - 1] == "-":
                cells[d.string - 1] = "x"
        return cells
    names = [str(n.pitch) for n in sorted(notes, key=lambda n: -n.pitch.midi)]
    return (names + ["-"] * nrows)[:nrows]


def layout(score: Score, played: bool = False) -> dict:
    """The grid as data: per section, the row labels and one block per bar (a chord line plus every part's rows,
    all the same width). The page packs bars into systems to fit its own width; `render` does the same for text.
    With `played`, sections follow the form (repeats marked, returns written out) instead of each once."""
    bpb = score.beats_per_bar
    chords = dict(score.chords)
    parts = list(score.parts.values())
    multi = len(parts) > 1
    head = []
    for p in parts:
        desc = p.instrument + (f", {p.tuning_name}" if p.fretted else "") + (f", capo {p.capo}" if p.capo else "")
        head.append(f"{_name(p)}: {desc}" if multi else desc)
    sections = []
    spans = _played(score) if played else [(*sp, 1) for sp in _spans(score)]
    for sec, start, end, times in spans:
        marks = dynamic_marks([n for n in score.notes if start <= n.t < end])
        for h in score.hairpins:
            if start <= h.t < end:
                symbol = "<" if h.direction == "crescendo" else ">"
                marks[h.part, h.t] = [f"{h.opening}{symbol}{h.target}"]
        marked_parts = {pid for pid, _ in marks}
        rows_of = {p.id: _part_rows(score, p, start, end) for p in parts}
        nbars = max(1, int(-(-(end - start) // bpb)))
        bars = []
        for b in range(nbars):
            t0, t1 = start + b * bpb, min(start + (b + 1) * bpb, end)
            onsets = sorted({n.t for n in score.notes if t0 <= n.t < t1}
                            | {d.t for d in score.damps if t0 <= d.t < t1}
                            | {t for _, t in marks if t0 <= t < t1})
            top = ""
            rows = {p.id: [""] * rows_of[p.id][1] for p in parts}
            dynamics = {pid: "" for pid in marked_parts}
            for t in onsets:
                cells = {p.id: _cells(score, p, t, rows_of[p.id][1]) for p in parts}
                label = chords.get(t, "")
                levels = {pid: "/".join(marks.get((pid, t), [])) for pid in marked_parts}
                contents = [label, *levels.values()] + [c for cs in cells.values() for c in cs]
                w = max(map(len, contents)) + 1
                top += " " + f"{label:<{w}}"
                for pid, level in levels.items():
                    dynamics[pid] += " " + f"{level:<{w}}"
                for p in parts:
                    rows[p.id] = [r + "-" + f"{c:-<{w}}" for r, c in zip(rows[p.id], cells[p.id])]
            if not onsets:
                top = " " * 4
                rows = {p.id: ["-" * 4] * rows_of[p.id][1] for p in parts}
            block = [[r + "-" for r in rows[p.id]] for p in parts]
            for i, p in enumerate(parts):
                if p.id in marked_parts:
                    block[i].append(dynamics[p.id].ljust(len(top) + 1))
            bars.append({"top": top + " ", "rows": block})
        sections.append({
            "heading": _heading(sec, score, times),
            "times": times,
            "parts": [{"name": _name(p) if multi else None,
                       "labels": rows_of[p.id][0] + (["dyn"] if p.id in marked_parts else [])} for p in parts],
            "bars": bars,
        })
    return {"head": head, "sections": sections}


def render(lay: dict, width: int = MAX_WIDTH) -> str:
    """Lay bars out in systems of at most `width` characters of music, bar lines aligned across every part."""
    out: list[str] = list(lay["head"])
    for sec in lay["sections"]:
        if sec["heading"]:
            out += ([""] if out and out[-1] else []) + [sec["heading"]]
        elif out and out[-1]:
            out.append("")
        parts = sec["parts"]
        gutter = max([len(lbl) for p in parts for lbl in p["labels"]] + [len(p["name"] or "") for p in parts])
        systems = _pack(sec["bars"], width)
        for k, line in enumerate(systems):
            if k:
                out.append("")
            top = " " * (gutter + 1) + "".join(b["top"] + " " for b in line)
            if top.strip():
                out.append(top.rstrip())
            for i, p in enumerate(parts):
                if p["name"] is not None:  # a header row naming the part, bar lines running through it
                    out.append(f"{p['name']:<{gutter}}|" + "".join(" " * len(b["top"]) + "|" for b in line))
                for r, lbl in enumerate(p["labels"]):
                    out.append(f"{lbl:<{gutter}}|" + "".join(b["rows"][i][r] + "|" for b in line))
    return "\n".join(out).rstrip()


def _pack(bars: list[dict], width: int) -> list[list[dict]]:
    """Fill systems greedily, then even them out: the narrowest width that needs no more systems, so the last
    line isn't left with a lone bar."""
    def fill(limit: int) -> list[list[dict]]:
        systems: list[list[dict]] = [[]]
        used = 0
        for bar in bars:
            bw = len(bar["top"]) + 1  # plus its closing bar line
            if systems[-1] and used + bw > limit:
                systems.append([])
                used = 0
            systems[-1].append(bar)
            used += bw
        return systems

    best = fill(width)
    limit = width - 1
    while limit > 0 and len(nxt := fill(limit)) == len(best):
        best, limit = nxt, limit - 1
    return best


def grid(score: Score, width: int = MAX_WIDTH) -> str:
    return render(layout(score), width)


def tab_data(score: Score, fretted_only: bool = False) -> dict:
    """Notes bar by bar for the drawn tab view: offsets and durations in beats from the bar start, strings and
    frets for fretted parts, pitch names for the rest. The page decides spacing, rhythm marks and line breaks."""
    bpb = score.beats_per_bar
    parts = [p for p in score.parts.values() if p.fretted or not fretted_only]
    out_parts = [{"id": p.id, "name": _name(p), "fretted": p.fretted,
                  "desc": p.instrument.replace("_", " ") + (f", {p.tuning_name}" if p.fretted else "")
                          + (f", capo {p.capo}" if p.capo else ""),
                  "strings": [x.name for x in reversed(p.tuning)] if p.fretted else []} for p in parts]
    sections = []
    for sec, start, end, times in _played(score):
        pins = [h for h in score.hairpins if start <= h.t < end]
        marks = dynamic_marks([n for n in score.notes if start <= n.t < end], pins)
        nbars = max(1, int(-(-(end - start) // bpb)))
        bars = []
        for b in range(nbars):
            t0, t1 = start + b * bpb, min(start + (b + 1) * bpb, end)
            bar = {"chords": [[float(t - t0), c] for t, c in score.chords if t0 <= t < t1], "parts": {}}
            for p in parts:
                notes = [{"o": float(n.t - t0), "d": float(n.d), "s": n.string, "f": n.fret, "p": str(n.pitch),
                          "m": n.pitch.midi}
                         for n in score.notes if n.part == p.id and t0 <= n.t < t1]
                damps = [{"o": float(d.t - t0), "s": d.string} for d in score.damps if d.part == p.id and t0 <= d.t < t1]
                bar["parts"][p.id] = {"notes": notes, "damps": damps}
                labels = [[float(t - t0), "/".join(values)] for (pid, t), values in marks.items()
                          if pid == p.id and (t0 <= t < t1 or t == t1 == end)]
                if labels:
                    bar["parts"][p.id]["dynamics"] = labels
                for h in pins:
                    if h.part != p.id or h.end <= t0 or h.t >= t1:
                        continue
                    # Clip at bar lines, keeping the aperture continuous through system breaks.
                    left, right = max(t0, h.t), min(t1, h.end)
                    a, b = (float((t - h.t) / (h.end - h.t)) for t in (left, right))
                    if h.direction == "diminuendo":
                        a, b = 1 - a, 1 - b
                    bar["parts"][p.id].setdefault("hairpins", []).append(
                        [float(left - t0), float(right - t0), a, b])
            bars.append(bar)
        sections.append({"heading": _heading(sec, score, times), "times": times, "bars": bars})
    return {"beats": float(bpb), "meter": list(score.meter), "tempo": score.tempo_bpm, "parts": out_parts, "sections": sections}


def playback_map(score: Score) -> dict:
    """Map media seconds to zero-based bars. Tab and notation show runs, the chart shows each section once.
    Keep one entry per section visit, even for a long repeated section. Match render()'s quarter-note clock.
    """
    spb = 60.0 / score.tempo_bpm
    bpb = score.beats_per_bar
    chart_start, offset = {}, 0
    for section in score.sections:
        chart_start[section.name] = offset
        offset += -(-section.length // bpb)
    cursor, written = Fraction(0), 0
    visits = []
    for section, start, end, times in _played(score):
        length = end - start
        for _ in range(times):
            visits.append({"start": float(cursor) * spb, "bar": written,
                           "chart": chart_start[section.name] if section else 0})
            cursor += length
        written += -(-length // bpb)
    return {"barSeconds": float(bpb) * spb, "duration": float(cursor) * spb, "visits": visits}


def page_views(score: Score) -> dict:
    """What the page draws: the chord chart (or form line) as text, the drawn tab's note data for fretted parts,
    whether there is standard notation to fetch (parts that are not fretted), and the text grid as data it lays
    out itself. Piano music gets notation, never tab; a score with both shows each part in its own form."""
    head = (chart(score) if score.chords else form_line(score)) if score.sections else ""
    fretted = any(p.fretted for p in score.parts.values())
    notation = any(not p.fretted for p in score.parts.values())
    return {"chart": head, "layout": layout(score, played=True), "tab": tab_data(score, fretted_only=True) if fretted else None,
            "notation": notation, "playback": playback_map(score)}


def views(score: Score) -> list[str]:
    out = []
    if score.sections:
        out.append(chart(score) if score.chords else form_line(score))
    out.append(grid(score))
    return out
