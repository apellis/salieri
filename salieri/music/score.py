"""Canonical score model plus the exact-fact checker the Composer gets back.

The Composer writes a compact JSON score. `canonicalize` turns it into exact notes (pitch, onset, duration,
string/fret) and returns two kinds of findings:
  * errors: physically impossible or internally inconsistent (a fret giving a different pitch than written,
    two notes on one string at once, notes outside an instrument's range). These go back to the Composer.
  * facts: things the Composer should weigh but code does not judge (fret span, position, open strings,
    chord-symbol versus sounding pitch classes, total length in bars).
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any

from .instrument_presets import MIDI_PITCH_RANGE, SOUNDFONT_PRESETS
from .pitch import Pitch, chord_pitch_classes, chord_tone_names, resolve_tuning

FRETTED = {"steel_guitar", "nylon_guitar", "electric_guitar", "bass", "baritone_guitar", "guitar"}
RANGES = {"piano": (21, 108), "electric_piano": (28, 103), "synth_pad": (24, 108),
          **dict.fromkeys(SOUNDFONT_PRESETS, MIDI_PITCH_RANGE)}
INSTRUMENTS = FRETTED | RANGES.keys()
MAX_FRET = 22
# Recorded sample layers. Keep the written word separately: mf and an unmarked note share a layer.
DYNAMICS = {"ppp": 1, "pp": 1, "p": 1, "mp": 2, "mf": 2, "f": 3, "ff": 3, "fff": 3}


def frac(x: Any) -> Fraction:
    if isinstance(x, (int, Fraction)):
        return Fraction(x)
    if isinstance(x, float):
        return Fraction(x).limit_denominator(96)
    s = str(x).strip()
    if " " in s:  # "1 1/2"
        whole, part = s.split(None, 1)
        return Fraction(whole) + Fraction(part)
    return Fraction(s).limit_denominator(96)


@dataclass
class Part:
    id: str
    instrument: str
    tuning_name: str | None = None
    tuning: list[Pitch] | None = None  # low -> high
    capo: int = 0
    name: str | None = None

    @property
    def fretted(self) -> bool:
        return self.instrument in FRETTED

    def string_index(self, s: int) -> int:
        """Conventional numbering: string 1 is the highest-pitched; returns index into low->high list."""
        return len(self.tuning) - s

    def open_pitch(self, s: int) -> Pitch:
        return self.tuning[self.string_index(s)]


@dataclass
class Note:
    part: str
    t: Fraction
    d: Fraction
    pitch: Pitch
    vel: int = 2  # 1 soft, 2 medium, 3 hard
    string: int | None = None
    fret: int | None = None
    ring: bool | None = None  # None = default (open strings ring, fretted notes stop at d)
    strum_order: int = 0
    strum: str = "none"
    dyn: str | None = None  # only what the author put on this note
    inherited_dyn: str | None = None

    @property
    def sounding_dyn(self) -> str | None:
        return self.dyn or self.inherited_dyn

    @property
    def sample_layer(self) -> int:
        # Keep the original velocity intact. An unmarked note can have different dynamics on each visit.
        return DYNAMICS.get(self.sounding_dyn, self.vel)

    @property
    def is_open(self) -> bool:
        return self.fret == 0


@dataclass
class Damp:
    part: str
    t: Fraction
    string: int


@dataclass
class Section:
    """A named stretch of the written score. Written once; the form says how often and in what order it is played."""
    name: str
    start: Fraction  # beats, in the written (each section once) timeline
    length: Fraction
    label: str | None = None


@dataclass(frozen=True)
class Hairpin:
    """Part-wide change between two written levels, in quarter-note beats."""
    part: str
    t: Fraction
    end: Fraction
    opening: str
    target: str

    @property
    def direction(self) -> str:
        levels = list(DYNAMICS)
        return "crescendo" if levels.index(self.opening) < levels.index(self.target) else "diminuendo"


@dataclass
class Score:
    tempo_bpm: float
    meter: tuple[int, int]
    parts: dict[str, Part]
    notes: list[Note]
    damps: list[Damp] = field(default_factory=list)
    chords: list[tuple[Fraction, str]] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    sections: list[Section] = field(default_factory=list)
    form: list[str] = field(default_factory=list)
    length: Fraction | None = None  # explicit length (sections, or a performed form); else last note end
    hairpins: list[Hairpin] = field(default_factory=list)

    @property
    def beats_per_bar(self) -> Fraction:
        n, d = self.meter
        return Fraction(n * 4, d)

    @property
    def length_beats(self) -> Fraction:
        if self.length is not None:
            return self.length
        return max((n.t + n.d for n in self.notes), default=Fraction(0))

    def section_at(self, t: Fraction) -> Section | None:
        for s in self.sections:
            if s.start <= t < s.start + s.length:
                return s
        return None


def hairpin_errors(score: Score) -> list[str]:
    """Check one section at a time. Two successive sections may reset at their shared barline."""
    if not score.hairpins:
        return []
    errors = []
    by_part = {}
    for h in sorted(score.hairpins, key=lambda h: h.t):
        pins = by_part.setdefault(h.part, [])
        if pins:
            prev = pins[-1]
            if prev.end > h.t or (prev.end == h.t and prev.target != h.opening
                                  and score.section_at(prev.t) == score.section_at(h.t)):
                errors.append(f"{h.part}: overlapping hairpins or conflicting levels at beat {h.t}")
        pins.append(h)
    for n in score.notes:
        if not n.dyn or n.part not in by_part:
            continue
        pins = by_part[n.part]
        i = bisect_right(pins, n.t, key=lambda h: h.t) - 1
        if i < 0 or n.t > pins[i].end:
            continue
        h = pins[i]
        if n.t == h.end and score.section_at(h.t) != score.section_at(n.t):
            continue
        if not (n.t == h.t and n.dyn == h.opening or n.t == h.end and n.dyn == h.target):
            errors.append(f"{n.part}: written {n.dyn} at beat {n.t} conflicts with a hairpin")
    return errors


def _written_levels(notes: list[Note]) -> dict[tuple[str, Fraction], list[str]]:
    marks = {}
    for n in notes:
        if n.dyn in DYNAMICS:
            group = marks.setdefault((n.part, n.t), [])
            if n.dyn not in group:
                group.append(n.dyn)
    return marks


def dynamic_controls(score: Score) -> dict[str, list[tuple[Fraction, str, bool]]]:
    """Part-wide (time, level, ramp from previous point) in playback order."""
    controls = {}
    # Stable sorting puts the old target before any new level at a repeat boundary.
    for h in score.hairpins:
        controls.setdefault(h.part, []).append((h.end, h.target, True))
    for h in score.hairpins:
        controls[h.part].append((h.t, h.opening, False))
    for (part, t), levels in _written_levels(score.notes).items():
        if len(levels) == 1:  # distinct simultaneous marks are note-specific
            controls.setdefault(part, []).append((t, levels[0], False))
    for points in controls.values():
        points.sort(key=lambda point: point[0])
    return controls


def hairpin_controls(score: Score) -> dict[str, list[tuple[Fraction, str, bool]]]:
    """Only automate parts that need a continuous curve. Others keep their per-note rendering."""
    if not score.hairpins:
        return {}
    controls = dynamic_controls(score)
    return {pid: controls[pid] for pid in {h.part for h in score.hairpins}}


def resolve_dynamics(score: Score) -> None:
    """Resolve again on performed copies: repeats may enter at a different level."""
    controls = dynamic_controls(score)
    for n in score.notes:
        points = controls.get(n.part, ())
        i = bisect_right(points, n.t, key=lambda point: point[0]) - 1
        n.inherited_dyn = points[i][1] if i >= 0 else None


def dynamic_marks(notes: list[Note], hairpins=()) -> dict[tuple[str, Fraction], list[str]]:
    """One label per change per part, including both endpoints even across a held note."""
    marks = _written_levels(notes)
    endpoints = {}
    for h in hairpins:
        endpoints[h.part, h.t] = [h.opening]
        endpoints[h.part, h.end] = [h.target]
    marks.update(endpoints)
    changes, previous = {}, {}
    for (pid, t), values in sorted(marks.items(), key=lambda item: item[0][1]):
        if (pid, t) in endpoints or values != previous.get(pid):
            changes[pid, t] = values
        previous[pid] = values
    return changes


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"errors": self.errors, "facts": self.facts}


def _parse_shape(shape: str) -> list[int | None]:
    toks = shape.split() if (" " in shape.strip() or "," in shape) else list(shape.strip())
    toks = [t for tok in toks for t in tok.split(",") if t]
    out: list[int | None] = []
    for tok in toks:
        if tok.lower() in ("x", "-", "m"):
            out.append(None)
        else:
            out.append(int(tok))
    return out


def canonicalize(raw: dict) -> tuple[Score | None, Report]:
    rep = Report()
    if not isinstance(raw, dict):
        rep.errors.append("score must be a JSON object")
        return None, rep
    try:
        tempo = float(raw.get("tempo_bpm", 80))
        meter_s = str(raw.get("meter", "4/4"))
        mn, md = (int(x) for x in meter_s.split("/"))
    except Exception as e:  # noqa: BLE001
        rep.errors.append(f"bad tempo/meter: {e}")
        return None, rep
    if not 0 < tempo <= 1000:
        rep.errors.append(f"tempo_bpm {tempo:g} must be above 0 and at most 1000")
        return None, rep
    if mn <= 0 or md <= 0 or md & (md - 1):
        rep.errors.append(f"meter {meter_s!r}: needs a positive count over a power-of-two note value, like 4/4 or 6/8")
        return None, rep

    parts: dict[str, Part] = {}
    raw_parts = raw.get("parts") or []
    for k, p in enumerate(raw_parts if isinstance(raw_parts, list) else []):
        if not isinstance(p, dict):
            rep.errors.append(f"part {k}: must be an object")
            continue
        inst = p.get("instrument", "piano")
        if not isinstance(inst, str) or inst not in INSTRUMENTS:
            rep.errors.append(f"part {p.get('id')}: unknown instrument {inst!r}; use one of {sorted(INSTRUMENTS)}")
            continue
        try:
            capo = int(p.get("capo") or 0)
        except (TypeError, ValueError):
            rep.errors.append(f"part {p.get('id')}: capo must be a fret number, not {p.get('capo')!r}")
            continue
        if not 0 <= capo < MAX_FRET:
            rep.errors.append(f"part {p.get('id')}: capo {capo} out of range 0-{MAX_FRET - 1}")
            continue
        part = Part(id=str(p.get("id", inst)), instrument=inst, capo=capo, name=p.get("name"))
        if part.fretted:
            try:
                default = "Bass EADG" if inst == "bass" else "E standard"
                part.tuning_name, part.tuning = resolve_tuning(p.get("tuning") or default)
            except (ValueError, TypeError, AttributeError) as e:
                rep.errors.append(f"part {part.id}: unreadable tuning {p.get('tuning')!r} ({e})")
                continue
        parts[part.id] = part
    if not parts:
        rep.errors.append("score has no valid parts")
        return None, rep

    bpb = Fraction(mn * 4, md)
    sections: list[Section] = []
    cursor = Fraction(0)
    raw_sections = raw.get("sections") or []
    if not isinstance(raw_sections, list):
        rep.errors.append("'sections' must be a list")
        raw_sections = []
    for k, s in enumerate(raw_sections):
        try:
            name, bars = str(s["name"]), frac(s["bars"])
        except Exception:  # noqa: BLE001
            rep.errors.append(f"section {k}: needs 'name' and 'bars'")
            continue
        if bars <= 0 or any(x.name == name for x in sections):
            rep.errors.append(f"section {name!r}: bars must be > 0 and names unique")
            continue
        sections.append(Section(name, cursor, bars * bpb, s.get("label")))
        cursor += bars * bpb
    by_name = {s.name: s for s in sections}
    raw_form = raw.get("form")
    if raw_form and not isinstance(raw_form, list):
        rep.errors.append("'form' must be a list of section names")
        raw_form = None
    form = [str(x) for x in (raw_form or [s.name for s in sections])]
    if raw_form and not sections:
        rep.errors.append("'form' needs 'sections'")
    for x in form:
        if sections and x not in by_name:
            rep.errors.append(f"form names section {x!r}, which is not defined")

    notes: list[Note] = []
    damps: list[Damp] = []
    chords: list[tuple[Fraction, str]] = []
    def one_event(i: int, ev: dict) -> None:
        where = f"event {i}"
        pid = str(ev.get("part", next(iter(parts))))
        part = parts.get(pid)
        if part is None:
            rep.errors.append(f"{where}: unknown part {pid!r}")
            return
        try:
            t, d = frac(ev.get("t", 0)), frac(ev.get("d", 1))
        except Exception as e:  # noqa: BLE001
            rep.errors.append(f"{where}: bad t/d: {e}")
            return
        if d <= 0 or t < 0:
            rep.errors.append(f"{where}: onset must be >= 0 and duration > 0")
            return
        if sections:
            sec = by_name.get(str(ev.get("sec")))
            if sec is None:
                rep.errors.append(f"{where}: needs 'sec' naming one of {list(by_name)} (the score has sections)")
                return
            if t >= sec.length:
                rep.errors.append(f"{where}: beat {_fmt(t)} is past the end of section {sec.name} "
                                  f"({_fmt(sec.length / bpb)} bars)")
                return
            where = f"event {i} (section {sec.name} bar {int(t // bpb) + 1} beat {_fmt(t % bpb + 1)}" \
                    f"{', ' + ev['chord'] if ev.get('chord') else ''})"
            t += sec.start
        else:
            where = f"event {i} (beat {_fmt(t)}{', ' + ev['chord'] if ev.get('chord') else ''})"
        vel = _vel(ev.get("vel", 2))
        dyn = ev.get("dyn")
        if dyn is not None and (not isinstance(dyn, str) or dyn not in DYNAMICS):
            rep.errors.append(f"{where}: dyn must be one of {', '.join(DYNAMICS)}")
            return
        if vel is None:
            rep.errors.append(f"{where}: vel must be 1 (soft), 2 (medium) or 3 (hard), not {ev.get('vel')!r}")
            return
        strum = str(ev.get("strum", "none"))
        if ev.get("chord"):
            chords.append((t, str(ev["chord"])))
        ev_notes: list[Note] = []

        if ev.get("shape") is not None:
            if not part.fretted:
                rep.errors.append(f"{where}: 'shape' only applies to fretted parts")
                return
            try:
                frets = _parse_shape(str(ev["shape"]))
            except ValueError:
                rep.errors.append(f"{where}: unreadable shape {ev['shape']!r}; use low-to-high frets like 'x 0 2 2 1 0'")
                return
            if len(frets) != len(part.tuning):
                rep.errors.append(f"{where}: shape {ev['shape']!r} has {len(frets)} strings but {part.tuning_name} has {len(part.tuning)}")
                return
            for idx, f in enumerate(frets):  # low -> high
                s = len(part.tuning) - idx
                if f is not None and not 0 <= f <= MAX_FRET:
                    rep.errors.append(f"{where}: shape {ev['shape']!r} has fret {f}, out of range 0-{MAX_FRET}")
                    return
            for idx, f in enumerate(frets):  # low -> high
                s = len(part.tuning) - idx
                if f is None:
                    if ev.get("x_damps", True):
                        damps.append(Damp(part.id, t, s))
                    continue
                ev_notes.append(Note(pid, t, d, _fret_pitch(part, s, f), vel, s, f, ev.get("ring"), dyn=dyn))

        for j, n in enumerate(ev.get("notes", []) or []):
            if not isinstance(n, dict):
                rep.errors.append(f"{where}: note {j} must be an object")
                continue
            nd = frac(n["d"]) if "d" in n else d
            nt = t + frac(n.get("dt", 0))
            if nd <= 0 or nt < 0:
                rep.errors.append(f"{where}: note {j} needs d > 0 and must not start before beat 0")
                continue
            if sections and nt >= sec.start + sec.length:
                rep.errors.append(f"{where}: note {j} starts past the end of section {sec.name}")
                continue
            nvel = _vel(n.get("vel", vel))
            ndyn = n.get("dyn", dyn)
            if ndyn is not None and (not isinstance(ndyn, str) or ndyn not in DYNAMICS):
                rep.errors.append(f"{where}: note {j} dyn must be one of {', '.join(DYNAMICS)}")
                continue
            if nvel is None:
                rep.errors.append(f"{where}: note {j} vel must be 1, 2 or 3, not {n.get('vel')!r}")
                continue
            written = None
            if n.get("p"):
                try:
                    written = Pitch.parse(str(n["p"]))
                except ValueError as e:
                    rep.errors.append(f"{where}: {e}")
                    continue
            if part.fretted:
                if "s" in n and "f" in n:
                    s, f = int(n["s"]), int(n["f"])
                    if not 1 <= s <= len(part.tuning):
                        rep.errors.append(f"{where}: string {s} does not exist ({len(part.tuning)} strings; 1 = highest)")
                        continue
                    if f < 0 or f > MAX_FRET:
                        rep.errors.append(f"{where}: fret {f} out of range 0-{MAX_FRET}")
                        continue
                    actual = _fret_pitch(part, s, f)
                    if written is not None and written.midi != actual.midi:
                        rep.errors.append(
                            f"{where}: string {s} fret {f} in {part.tuning_name} sounds {actual}, not {written}")
                        continue
                    ev_notes.append(Note(pid, nt, nd, written or actual, nvel, s, f, n.get("ring", ev.get("ring")), dyn=ndyn))
                elif written is not None:
                    sf = _assign_string(part, written)
                    if sf is None:
                        rep.errors.append(f"{where}: {written} is not reachable on {part.instrument} in {part.tuning_name}")
                        continue
                    rep.facts.append(f"{where}: {written} had no string/fret; placed on string {sf[0]} fret {sf[1]}")
                    ev_notes.append(Note(pid, nt, nd, written, nvel, sf[0], sf[1], n.get("ring", ev.get("ring")), dyn=ndyn))
                else:
                    rep.errors.append(f"{where}: note needs 'p' or 's'+'f'")
            else:
                if written is None:
                    rep.errors.append(f"{where}: piano-type notes need 'p'")
                    continue
                lo, hi = RANGES.get(part.instrument, (21, 108))
                if not lo <= written.midi <= hi:
                    rep.errors.append(f"{where}: {written} is outside the {part.instrument} range")
                    continue
                ev_notes.append(Note(pid, nt, nd, written, nvel, ring=n.get("ring", ev.get("ring")), dyn=ndyn))

        if part.fretted:
            _check_fretted_event(part, ev_notes, where, rep)
        if strum in ("down", "up") and len(ev_notes) > 1:
            ordered = sorted(ev_notes, key=lambda x: x.pitch.midi, reverse=(strum == "up"))
            for k, nn in enumerate(ordered):
                nn.strum_order, nn.strum = k, strum
        if ev.get("chord"):
            _check_chord(str(ev["chord"]), ev_notes, where, rep)
        notes.extend(ev_notes)

    events = raw.get("events") or []
    if not isinstance(events, list):
        rep.errors.append("'events' must be a list")
        events = []
    for i, ev in enumerate(events):
        if not isinstance(ev, dict):
            rep.errors.append(f"event {i}: must be an object")
            continue
        try:
            one_event(i, ev)
        except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as e:
            rep.errors.append(f"event {i}: unreadable value ({type(e).__name__}: {e})")

    # same string struck twice while the first is still held is fine (it just re-strikes); simultaneous is not
    seen: dict[tuple[str, int, Fraction], Note] = {}
    for n in notes:
        if n.string is None:
            continue
        key = (n.part, n.string, n.t)
        if key in seen and seen[key].pitch.midi != n.pitch.midi:
            rep.errors.append(
                f"beat {_fmt(n.t)}: string {n.string} asked to play {seen[key].pitch} and {n.pitch} at once")
        seen[key] = n

    score = Score(tempo, (mn, md), parts, sorted(notes, key=lambda n: (n.t, n.strum_order)), damps, chords, raw,
                  sections, form if sections else [], cursor if sections else None)
    pins = raw.get("hairpins", [])
    if not isinstance(pins, list):
        rep.errors.append("hairpins must be a list")
        pins = []
    for pin in pins:
        try:
            sec = by_name[pin["sec"]] if sections else None
            start, duration = frac(pin["t"]), frac(pin["d"])
            pid, opening, target = pin["part"], pin["from"], pin["to"]
            if (pid not in parts or opening not in DYNAMICS or target not in DYNAMICS or opening == target
                    or start < 0 or duration <= 0 or start + duration > (sec.length if sec else score.length_beats)):
                raise ValueError
            start += sec.start if sec else 0
            score.hairpins.append(Hairpin(pid, start, start + duration, opening, target))
        except (KeyError, ValueError, TypeError, ZeroDivisionError):
            rep.errors.append("hairpin needs a known part, two different dynamics and a positive span inside the section")
    rep.errors.extend(hairpin_errors(score))
    resolve_dynamics(score)
    bars = score.length_beats / score.beats_per_bar
    if sections:
        played = sum((by_name[x].length for x in form if x in by_name), Fraction(0))
        rep.facts.insert(0, "sections: " + ", ".join(f"{s.name} {_fmt(s.length / bpb)} bars" for s in sections)
                         + f"; form {' '.join(form)} = {_fmt(played / bpb)} bars played "
                           f"({float(played) * 60 / tempo:.0f} s at {tempo:g} bpm)")
        for s in sections:
            if not any(s.start <= n.t < s.start + s.length for n in notes):
                rep.facts.append(f"section {s.name} has no notes")
    else:
        rep.facts.insert(0, f"length: {_fmt(score.length_beats)} beats = {_fmt(bars)} bars of {meter_s} at {tempo:g} bpm "
                            f"({float(score.length_beats) * 60 / tempo:.1f} s)")
    try:
        declared = frac(raw["bars"]) if raw.get("bars") is not None else None
    except (ValueError, TypeError, ZeroDivisionError):
        rep.errors.append(f"'bars' must be a number, not {raw['bars']!r}")
        declared = None
    if declared is not None and declared != bars:
        rep.errors.append(f"score says {raw['bars']} bars but its notes span {_fmt(bars)} bars")
    return score, rep


def performed(score: Score) -> Score:
    """The score as heard: sections laid end to end in form order (repeats included). Used for audio and MIDI."""
    if not score.sections:
        return score
    by_name = {s.name: s for s in score.sections}
    notes: list[Note] = []
    damps: list[Damp] = []
    chords: list[tuple[Fraction, str]] = []
    pins = []
    cursor = Fraction(0)
    for name in score.form:
        s = by_name[name]
        inside = lambda t: s.start <= t < s.start + s.length  # noqa: E731
        shift = cursor - s.start
        notes += [replace(n, t=n.t + shift) for n in score.notes if inside(n.t)]
        damps += [replace(d, t=d.t + shift) for d in score.damps if inside(d.t)]
        chords += [(t + shift, c) for t, c in score.chords if inside(t)]
        pins += [replace(h, t=h.t + shift, end=h.end + shift) for h in score.hairpins if inside(h.t)]
        cursor += s.length
    heard = Score(score.tempo_bpm, score.meter, score.parts, sorted(notes, key=lambda n: (n.t, n.strum_order)),
                  damps, chords, score.raw, length=cursor, hairpins=pins)
    resolve_dynamics(heard)
    return heard


def is_lead_sheet(score: Score) -> bool:
    """Chord symbols over at least one fretted part, and no piano already written: the shape
    that gets the optional piano-comp playback variant."""
    return bool(score.chords) and any(p.fretted for p in score.parts.values()) \
        and not any(p.instrument == "piano" for p in score.parts.values())


def with_piano_comp(score: Score) -> Score:
    """The performed score plus a simple piano comping part under the chord symbols.

    A playback aid the user asks for, not a composition choice offered to them: each chord
    is struck once per bar while it lasts, as its exact chord tones (from the symbol) in a
    fixed register — root/slash-bass low, the remaining tones above. Returns the score
    unchanged when it is not a lead sheet (see is_lead_sheet)."""
    if not is_lead_sheet(score):
        return score
    part = Part(id="piano_comp", instrument="piano", name="Piano comp")
    parts = dict(score.parts)
    parts[part.id] = part
    bar = score.beats_per_bar
    total = score.length_beats
    notes: list[Note] = list(score.notes)
    changes = sorted(dict.fromkeys(t for t, _ in score.chords))
    by_time = dict(score.chords)
    for i, start in enumerate(changes):
        parsed = chord_pitch_classes(by_time[start])
        if parsed is None:
            continue
        pcs, bass_pc, root_pc = parsed
        end = changes[i + 1] if i + 1 < len(changes) else total
        bass = bass_pc if bass_pc is not None else root_pc
        bass_midi = 48 + ((bass - 48) % 12)
        tones = sorted(60 + ((pc - 60) % 12) for pc in pcs)
        t = start
        while t < end:  # one strike per bar while the chord lasts
            d = min(bar, end - t)
            notes.append(Note(part.id, t, d, Pitch.from_midi(bass_midi), vel=1))
            for m in tones:
                notes.append(Note(part.id, t, d, Pitch.from_midi(m), vel=1))
            t += bar
    return Score(score.tempo_bpm, score.meter, parts, sorted(notes, key=lambda n: (n.t, n.strum_order)),
                 score.damps, score.chords, score.raw, length=score.length, hairpins=score.hairpins)


def runs(score: Score) -> list[tuple[Section, int]]:
    """The form as notated: each run of a section played several times in a row once, with its count. A section
    that comes back later is a new run (written out again); one the form never plays is left out. Every view of
    the music (drawn tab, text grid, notation) walks these, so it shows exactly what performed() plays."""
    by_name = {s.name: s for s in score.sections}
    out: list[list] = []
    for name in score.form:
        if out and out[-1][0].name == name:
            out[-1][1] += 1
        else:
            out.append([by_name[name], 1])
    return [(s, n) for s, n in out]


def _fret_pitch(part: Part, s: int, f: int) -> Pitch:
    op = part.open_pitch(s)
    return Pitch.from_midi(op.midi + part.capo + f, prefer_flats=False)


def _assign_string(part: Part, p: Pitch) -> tuple[int, int] | None:
    best = None
    for s in range(1, len(part.tuning) + 1):
        f = p.midi - part.open_pitch(s).midi - part.capo
        if 0 <= f <= MAX_FRET:
            cost = 0 if f == 0 else f + 1  # open string if exact, else lowest position
            if best is None or cost < best[0]:
                best = (cost, s, f)
    return None if best is None else (best[1], best[2])


def _check_fretted_event(part: Part, notes: list[Note], where: str, rep: Report) -> None:
    if not notes:
        return
    fretted = [n.fret for n in notes if n.fret]
    opens = [n.string for n in notes if n.fret == 0]
    desc = " ".join(f"{n.pitch}(s{n.string}f{n.fret})" for n in sorted(notes, key=lambda n: -n.string))
    bits = [f"{where}: sounds {desc}"]
    if fretted:
        span = max(fretted) - min(fretted)
        bits.append(f"frets {min(fretted)}-{max(fretted)} (span {span})")
    if opens:
        bits.append(f"open strings {sorted(opens, reverse=True)}")
    rep.facts.append("; ".join(bits))


def _check_chord(symbol: str, notes: list[Note], where: str, rep: Report) -> None:
    parsed = chord_pitch_classes(symbol)
    if parsed is None or not notes:
        return
    implied, bass, _root = parsed
    sounding = {n.pitch.pc for n in notes}
    lowest = min(notes, key=lambda n: n.pitch.midi).pitch
    extra = sounding - implied
    missing = implied - sounding
    msg = []
    if extra:
        msg.append("sounds " + ",".join(chord_tone_names(symbol, extra, [n.pitch for n in notes])) + f" not in {symbol}")
    if missing:
        msg.append(f"omits " + ",".join(chord_tone_names(symbol, missing)))
    if bass is not None and lowest.pc != bass:
        msg.append(f"lowest note is {lowest}, not the slash bass")
    if msg:
        rep.facts.append(f"{where}: label check: " + "; ".join(msg))


def _vel(v: Any) -> int | None:
    """Velocity layer 1-3, or None if it is not one."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f in (1, 2, 3) else None


def _fmt(x: Fraction) -> str:
    return str(x.numerator) if x.denominator == 1 else f"{x.numerator}/{x.denominator}"
