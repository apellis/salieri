"""Standard notation for the parts that are not fretted: the score as MusicXML, engraved to
SVG by Verovio. Guitar and bass keep the drawn tab; a score with only fretted parts gets no notation.

This is display, not judgment: rhythms are spelled with the usual conventions (no dotted value starting off the
beat, beams by beat, ties across bar lines), the key signature is the one that needs the fewest accidentals for
the spellings the composer wrote, and spellings are kept exactly as written.
"""
from __future__ import annotations

import pathlib
import re
import threading
from dataclasses import dataclass, field, replace
from fractions import Fraction
from functools import lru_cache
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from salieri.music.instrument_presets import SOUNDFONT_PRESETS
from salieri.music.pitch import Pitch
from salieri.music.score import Part, Score, dynamic_marks, runs

DIV = 24  # MusicXML divisions per quarter note: 32nds (3) and triplet 16ths (4) both land on whole numbers
PLAIN = [(96, "whole", 0), (72, "half", 1), (48, "half", 0), (36, "quarter", 1), (24, "quarter", 0),
         (18, "eighth", 1), (12, "eighth", 0), (9, "16th", 1), (6, "16th", 0), (3, "32nd", 0)]
TRIPLET = [(32, "half"), (16, "quarter"), (8, "eighth"), (4, "16th")]  # three in the time of two
KEYED = {"piano", "electric_piano", "synth_pad", "celesta"} | {
    id_ for id_, preset in SOUNDFONT_PRESETS.items() if preset.family == "Keys and organs"
}
SHARP_ORDER, FLAT_ORDER = "FCGDAEB", "BEADGCF"
FLAGGED = {"eighth", "16th", "32nd"}


def _q(x: Fraction) -> int:
    return round(x * DIV)


@dataclass
class Event:  # one chord (or single note) in one voice, in divisions from the start of the score
    start: int
    end: int
    pitches: list[Pitch]
    tech: dict[int, tuple[int, int]] = field(default_factory=dict)  # midi -> (string, fret), fretted parts only


@dataclass
class Piece:  # what one <note> group prints: part of an event (or a rest) inside one measure
    start: int  # within the measure
    dur: int
    typ: str
    dots: int = 0
    triplet: bool = False
    pitches: list[Pitch] = field(default_factory=list)  # empty = rest
    tie_start: bool = False
    tie_stop: bool = False
    hidden: bool = False
    beams: dict[int, str] = field(default_factory=dict)
    tuplet: str | None = None  # "start" / "stop"
    shown_acc: list[str | None] = field(default_factory=list)
    tech: dict[int, tuple[int, int]] = field(default_factory=dict)


def _key_alters(fifths: int) -> dict[str, int]:
    if fifths >= 0:
        return {letter: 1 for letter in SHARP_ORDER[:fifths]}
    return {letter: -1 for letter in FLAT_ORDER[:-fifths]}


def key_fifths(pitches: list[Pitch]) -> int:
    """The key signature (-6..6) under which the written spellings need the fewest accidentals."""
    def cost(f: int) -> tuple[int, int]:
        alters = _key_alters(f)
        return sum(p.accidental != alters.get(p.letter, 0) for p in pitches), abs(f)
    return min(range(-6, 7), key=cost) if pitches else 0


def _split(start: int, end: int) -> list[tuple[int, int, str, int, bool]]:
    """Spell the span [start, end) inside one measure as note values: (start, dur, type, dots, triplet)."""
    out, t = [], start
    while t < end:
        rem = end - t
        pick = None
        if t % 3 or rem % 3:  # off the plain grid: triplet values
            for v, typ in TRIPLET:
                if v <= rem and t % v == 0:
                    pick = (v, typ, 0, True)
                    break
        if pick is None:
            for v, typ, dots in PLAIN:
                if v <= rem and t % min(v, DIV) == 0:
                    pick = (v, typ, dots, False)
                    break
        if pick is None:  # a leftover too short or too oddly placed to spell: print the nearest short value
            v = min(rem, 3 if t % 3 == 0 else (4 if t % 4 == 0 else rem))
            pick = (v, "32nd", 0, False)
        out.append((t, *pick))
        t += pick[0]
    return out


def _voices(notes: list[tuple[int, int, Pitch]], tech: dict | None = None) -> list[list[Event]]:
    """Chords where onset and length match; a second voice for overlaps; past two voices, the earlier note is
    shortened to end where the new one starts (what an engraver does with held broken chords)."""
    voices: list[list[Event]] = []
    tech = tech or {}
    for s, e, p in sorted(notes, key=lambda n: (n[0], -n[2].midi)):  # higher notes first: voice 1 is the top
        placed = False
        for v in voices:
            if v and v[-1].start == s and v[-1].end == e:
                v[-1].pitches.append(p)
                if (s, p.midi) in tech:
                    v[-1].tech[p.midi] = tech[(s, p.midi)]
                placed = True
                break
        if placed:
            continue
        for v in voices:
            if v[-1].end <= s:
                v.append(Event(s, e, [p]))
                placed = True
                break
        if placed:
            continue
        if len(voices) < 2:
            voices.append([Event(s, e, [p])])
            continue
        v = min(voices, key=lambda v: v[-1].end)
        if v[-1].start < s:
            v[-1].end = s
            v.append(Event(s, e, [p]))
        else:  # same onset, different length: print it with the chord already there
            v[-1].pitches.append(p)
    for v in voices:
        for ev in v:
            ev.pitches.sort(key=lambda p: p.midi)
            for p in ev.pitches:
                if (ev.start, p.midi) in tech:
                    ev.tech[p.midi] = tech[(ev.start, p.midi)]
    return voices


def _measure_pieces(voice: list[Event], m0: int, m1: int, hide_rests: bool) -> list[Piece]:
    out: list[Piece] = []
    t = m0
    for ev in voice:
        if ev.end <= m0 or ev.start >= m1:
            continue
        s, e = max(ev.start, m0), min(ev.end, m1)
        if s > t:
            out += [Piece(a - m0, d, typ, dots, tri, hidden=hide_rests) for a, d, typ, dots, tri in _split(t, s)]
        spans = _split(s, e)
        for i, (a, d, typ, dots, tri) in enumerate(spans):
            out.append(Piece(a - m0, d, typ, dots, tri, list(ev.pitches),
                             tie_stop=a > ev.start, tie_start=a + d < ev.end, tech=ev.tech))
        t = e
    if t < m1:
        out += [Piece(a - m0, d, typ, dots, tri, hidden=hide_rests) for a, d, typ, dots, tri in _split(t, m1)]
    return out


def _beam(pieces: list[Piece], beat: int) -> None:
    groups: list[list[Piece]] = []
    cur: list[Piece] = []
    for p in pieces:
        if p.pitches and p.typ in FLAGGED and (not cur or cur[-1].start // beat == p.start // beat):
            cur.append(p)
            continue
        if len(cur) > 1:
            groups.append(cur)
        cur = [p] if p.pitches and p.typ in FLAGGED else []
    if len(cur) > 1:
        groups.append(cur)
    for g in groups:
        for i, p in enumerate(g):
            p.beams[1] = "begin" if i == 0 else ("end" if i == len(g) - 1 else "continue")
        for level, short in ((2, {"16th", "32nd"}), (3, {"32nd"})):
            for i, p in enumerate(g):
                if p.typ not in short:
                    continue
                prev = i > 0 and g[i - 1].typ in short
                nxt = i < len(g) - 1 and g[i + 1].typ in short
                if prev and nxt:
                    p.beams[level] = "continue"
                elif nxt:
                    p.beams[level] = "begin"
                elif prev:
                    p.beams[level] = "end"
                else:
                    p.beams[level] = "forward hook" if i == 0 else "backward hook"


def _tuplets(pieces: list[Piece]) -> None:
    """Bracket triplets in groups that fill one beat (or three of the value, if longer)."""
    span = run = 0
    first: Piece | None = None
    for i, p in enumerate(pieces):
        if not p.triplet:
            span = 0
            continue
        if span == 0:
            span, run, first = max(DIV, p.dur * 3), 0, p
            p.tuplet = "start"
        run += p.dur
        nxt = pieces[i + 1] if i + 1 < len(pieces) else None
        if run >= span or nxt is None or not nxt.triplet:
            p.tuplet = "start stop" if p is first else "stop"
            span = 0


def _accidentals(voices: list[list[Piece]], fifths: int) -> None:
    """Show an accidental where the written alteration differs from what the key and earlier notes in the bar
    imply; a tied continuation shows none."""
    state = {}
    key = _key_alters(fifths)
    for p in sorted((p for v in voices for p in v if p.pitches), key=lambda p: p.start):
        p.shown_acc = []
        for pitch in p.pitches:
            slot = (pitch.letter, pitch.octave)
            implied = state.get(slot, key.get(pitch.letter, 0))
            if p.tie_stop:
                p.shown_acc.append(None)
            elif pitch.accidental != implied:
                p.shown_acc.append({-2: "flat-flat", -1: "flat", 0: "natural", 1: "sharp", 2: "double-sharp"}
                                   .get(pitch.accidental))
            else:
                p.shown_acc.append(None)
            state[slot] = pitch.accidental


def _harmony(symbol: str, offset: int) -> str:
    m = re.match(r"^([A-G])([#b♯♭]?)(.*?)(?:/([A-G])([#b♯♭]?))?$", symbol.strip())
    off = f"<offset>{offset}</offset>" if offset else ""
    if not m:
        return (f'<direction placement="above"><direction-type><words>{escape(symbol)}</words></direction-type>'
                f"{off}</direction>")
    alter = lambda a: {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(a, 0)
    root = f"<root><root-step>{m.group(1)}</root-step>" + (
        f"<root-alter>{alter(m.group(2))}</root-alter>" if m.group(2) else "") + "</root>"
    kind = f'<kind text="{escape(m.group(3), {chr(34): "&quot;"})}">{"major" if not m.group(3) else "other"}</kind>'
    bass = ""
    if m.group(4):
        bass = f"<bass><bass-step>{m.group(4)}</bass-step>" + (
            f"<bass-alter>{alter(m.group(5))}</bass-alter>" if m.group(5) else "") + "</bass>"
    return f"<harmony>{root}{kind}{bass}{off}</harmony>"


def _note_xml(p: Piece, voice: int, stem: str | None, staff: int | None = None) -> str:
    out = []
    tm = ("<time-modification><actual-notes>3</actual-notes><normal-notes>2</normal-notes></time-modification>"
          if p.triplet else "")
    dots = "<dot/>" * p.dots
    beams = "".join(f'<beam number="{n}">{v}</beam>' for n, v in sorted(p.beams.items()))
    tup = "".join(f'<tuplet type="{t}" bracket="yes"/>' for t in (p.tuplet or "").split())
    st = f"<staff>{staff}</staff>" if staff else ""
    if not p.pitches:
        hide = ' print-object="no"' if p.hidden else ""
        return (f"<note{hide}><rest/><duration>{p.dur}</duration><voice>{voice}</voice><type>{p.typ}</type>{dots}"
                f"{tm}{st}{f'<notations>{tup}</notations>' if tup else ''}</note>")
    for i, pitch in enumerate(p.pitches):
        alter = f"<alter>{pitch.accidental}</alter>" if pitch.accidental else ""
        ties = ('<tie type="stop"/>' if p.tie_stop else "") + ('<tie type="start"/>' if p.tie_start else "")
        tied = ('<tied type="stop"/>' if p.tie_stop else "") + ('<tied type="start"/>' if p.tie_start else "")
        acc = p.shown_acc[i] if i < len(p.shown_acc) else None
        sf = p.tech.get(pitch.midi)
        technical = f"<technical><string>{sf[0]}</string><fret>{sf[1]}</fret></technical>" if sf else ""
        notations = tied + (tup if i == 0 else "") + technical
        out.append(
            f"<note>{'<chord/>' if i else ''}<pitch><step>{pitch.letter}</step>{alter}<octave>{pitch.octave}</octave>"
            f"</pitch><duration>{p.dur}</duration>{ties}<voice>{voice}</voice><type>{p.typ}</type>{dots}"
            f"{f'<accidental>{acc}</accidental>' if acc else ''}{tm}{f'<stem>{stem}</stem>' if stem else ''}{st}"
            f"{beams}{f'<notations>{notations}</notations>' if notations else ''}</note>")
    return "".join(out)


def _name(p: Part, parts: list[Part]) -> str:
    """What a musician reads at the start of the staff: the part's own name, else its instrument ("Piano", not the
    part's id "p"), numbered when several unnamed parts play the same instrument."""
    if p.name:
        return p.name
    preset = SOUNDFONT_PRESETS.get(p.instrument)
    label = preset.name if preset else p.instrument.replace("_", " ").capitalize()
    same = [q for q in parts if not q.name and q.instrument == p.instrument]
    return f"{label} {same.index(p) + 1}" if len(same) > 1 else label


def _layout(score: Score) -> tuple[list, list, list[tuple]]:
    """Notes, chords and (section, start, end, times) spans as notated: the form's runs, each written once."""
    if not score.sections:
        return score.notes, score.chords, [(None, Fraction(0), score.length_beats, 1)]
    notes, chords, spans, cursor = [], [], [], Fraction(0)
    for s, times in runs(score):
        end = s.start + s.length
        shift = cursor - s.start
        notes += [replace(n, t=n.t + shift) for n in score.notes if s.start <= n.t < end]
        chords += [(t + shift, c) for t, c in score.chords if s.start <= t < end]
        spans.append((s, cursor, cursor + s.length, times))
        cursor += s.length
    return notes, chords, spans


# Staff positions in diatonic steps (C0 = 0): treble lines run E4..F5, bass lines G2..A3.
_STEP = {"C": 0, "D": 1, "E": 2, "F": 3, "G": 4, "A": 5, "B": 6}
_TREBLE, _BASS = (4 * 7 + 2, 5 * 7 + 3), (2 * 7 + 4, 3 * 7 + 5)


def _ledgers(p: Pitch, staff: tuple[int, int]) -> int:
    """Ledger lines a note needs on a staff (as spelled: the letter and octave decide the position)."""
    step, (lo, hi) = p.octave * 7 + _STEP[p.letter], staff
    return (lo - step) // 2 if step < lo else (step - hi) // 2 if step > hi else 0


def _staffing(notes: list[tuple[int, int, Pitch]], keyed: bool) -> tuple[str, int | None]:
    """How to lay out one part's notes: ("treble"|"bass", None) for one staff, or ("grand", split) for treble over
    bass with notes from MIDI `split` up on the treble staff. Display only: one staff in the clef with the fewest
    ledger lines, unless the part is a keyboard part and a grand staff at least halves them. The split keeps each
    chord together on one staff where it can (its lowest note may go below, as a bass line under the chord)."""
    pitches = [p for _, _, p in notes]
    treble = sum(_ledgers(p, _TREBLE) for p in pitches)
    bass = sum(_ledgers(p, _BASS) for p in pitches)
    single = ("treble", None) if treble <= bass else ("bass", None)
    one = min(treble, bass)
    if not keyed or one < 4:
        return single
    chords: dict[int, list[int]] = {}
    for s, _, p in notes:
        chords.setdefault(s, []).append(p.midi)
    uppers = [sorted(c)[1:] for c in chords.values() if len(c) > 2]

    def ledgers(split: int) -> int:
        return sum(_ledgers(p, _TREBLE if p.midi >= split else _BASS) for p in pitches)

    def cost(split: int) -> int:  # a chord broken across the staves reads worse than a ledger line or two
        return ledgers(split) + 3 * sum(1 for u in uppers if u[0] < split <= u[-1])
    best = min(range(48, 68), key=lambda k: (cost(k), abs(k - 60)))  # nearest middle C among the cheapest
    return ("grand", best) if ledgers(best) * 2 <= one else single


def notated_parts(score: Score) -> list[Part]:
    return [p for p in score.parts.values() if not p.fretted]


def musicxml(score: Score, all_parts: bool = False) -> str | None:
    """MusicXML 4.0 (partwise) for the score's non-fretted parts (every part with all_parts, for export: fretted
    parts as octave-transposing treble or bass staves with string and fret marked), or None when there are none."""
    parts = list(score.parts.values()) if all_parts else notated_parts(score)
    if not parts:
        return None
    bpb = score.beats_per_bar
    beat = 36 if score.meter[1] == 8 and score.meter[0] % 3 == 0 and score.meter[0] > 3 else DIV
    # Measures, in the order the sections are played: each run of a section played several times in a row is
    # written once between repeat signs, and a section that comes back later is written out again, so the page
    # shows exactly what the audio plays (performed() lays the same form end to end).
    notes_all, chords_all, spans = _layout(score)
    measures: list[tuple[int, int, str | None, bool]] = []  # (start, end, section label at its start, last in section)
    directions = {}
    repeats: dict[int, int] = {}  # measure index -> times, on the first and last measure of a repeated run
    for sec, a, b, times in spans:
        nb = max(1, int(-(-(b - a) // bpb)))
        first = len(measures)
        origin = sec.start if sec else a
        end = origin + (b - a)
        pins = [h for h in score.hairpins if origin <= h.t < end]

        def direction(pid, t, order, element):
            # Anchor a section-end stop to its last measure, before a possible backward repeat.
            bar = min(int((t - origin) // bpb), nb - 1)
            offset = _q(a + t - origin) - _q(a + bar * bpb)
            directions.setdefault((pid, first + bar), []).append((offset, order, element))

        marks = dynamic_marks([n for n in score.notes if origin <= n.t < end], pins)
        for (pid, t), levels in marks.items():
            # Otherwise Verovio places the endpoint glyph directly on the final barline.
            align = ' halign="right"' if t == end else ''
            for level in levels:
                direction(pid, t, 1, f'<dynamics{align}><{level}/></dynamics>')
        for h in pins:
            direction(h.part, h.t, 2, f'<wedge type="{h.direction}"/>')
            direction(h.part, h.end, 0, '<wedge type="stop"/>')
        for i in range(nb):
            m0, m1 = _q(a + i * bpb), min(_q(a + (i + 1) * bpb), _q(b))
            label = None
            if sec is not None and i == 0:
                label = sec.label or sec.name  # the section's display name; the id only when it has none
            measures.append((m0, m1, label, i == nb - 1))
        if times > 1:
            repeats[first] = repeats[len(measures) - 1] = times
    if not measures:
        return None
    end_all = measures[-1][1]
    fifths = key_fifths([n.pitch for n in notes_all if n.part in {p.id for p in parts}])
    chords = sorted((_q(t), c) for t, c in chords_all)

    head = ['<?xml version="1.0" encoding="UTF-8"?>',
            ('<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
             '"http://www.musicxml.org/dtds/partwise.dtd">'),
            '<score-partwise version="4.0"><part-list>']
    keyed = [p for p in parts if p.instrument in KEYED]
    if len(keyed) >= 2:
        head.append('<part-group type="start" number="1"><group-symbol>brace</group-symbol></part-group>')
    for i, p in enumerate(parts):
        head.append(f'<score-part id="P{i + 1}"><part-name>{escape(_name(p, parts))}</part-name></score-part>')
        if len(keyed) >= 2 and p is keyed[-1]:
            head.append('<part-group type="stop" number="1"/>')
    head.append("</part-list>")

    body = []
    for pi, part in enumerate(parts):
        notes = []
        tech = {}
        for n in notes_all:
            if n.part != part.id:
                continue
            s, e = _q(n.t), min(_q(n.t + n.d), end_all)
            # keep inside the measure-span of its section: a note may cross bar lines but not the section end
            sec_end = next((m1 for m0, m1, _, last in measures if last and m0 <= s < m1), None)
            if sec_end is None:
                sec_end = next((m1 for m0, m1, _, last in measures if m1 > s and last), end_all)
            e = min(e, sec_end)
            if e > s:
                notes.append((s, e, n.pitch))
                if n.string is not None:
                    tech[(s, n.pitch.midi)] = (n.string, n.fret)
        midis = sorted(p.midi for _, _, p in notes)
        split = 60
        if part.fretted:  # export only: written an octave up, clef by the middle of the range
            treble = not midis or midis[len(midis) // 2] + 12 >= 60
            grand = False
        else:
            # one staff in the clef that needs the fewest ledger lines; a keyboard part whose range would pile
            # ledger lines on one staff (a comp with its bass line under the chords) gets a grand staff instead
            kind, at = _staffing(notes, part.instrument in KEYED)
            treble, grand = kind != "bass", kind == "grand"
            if grand and at is not None:
                split = at
            # a lone keyboard part always reads as a piano part: grand staff, hands split at middle C
            if part.instrument in KEYED and len(keyed) < 2 and notes:
                grand, split = True, 60
        if grand:
            staves = [_voices([n for n in notes if n[2].midi >= split], tech),
                      _voices([n for n in notes if n[2].midi < split], tech)]
        else:
            staves = [_voices(notes, tech)]
        body.append(f'<part id="P{pi + 1}">')
        for mi, (m0, m1, label, last) in enumerate(measures):
            attrs = ""
            if mi == 0:
                if grand:
                    clefs = ('<staves>2</staves><clef number="1"><sign>G</sign><line>2</line></clef>'
                             '<clef number="2"><sign>F</sign><line>4</line></clef>')
                else:
                    clef = "<sign>G</sign><line>2</line>" if treble else "<sign>F</sign><line>4</line>"
                    if part.fretted:  # guitar and bass are written an octave above how they sound
                        clef += "<clef-octave-change>-1</clef-octave-change>"
                    clefs = f"<clef>{clef}</clef>"
                attrs = (f"<attributes><divisions>{DIV}</divisions><key><fifths>{fifths}</fifths></key>"
                         f"<time><beats>{score.meter[0]}</beats><beat-type>{score.meter[1]}</beat-type></time>"
                         f"{clefs}</attributes>")
            xml = [f'<measure number="{mi + 1}">', attrs]
            if mi in repeats and (mi == 0 or measures[mi - 1][3]):
                xml.append('<barline location="left"><bar-style>heavy-light</bar-style>'
                           '<repeat direction="forward"/></barline>')
            if pi == 0 and mi == 0:
                xml.append(f'<direction placement="above"><direction-type><metronome><beat-unit>quarter</beat-unit>'
                           f"<per-minute>{score.tempo_bpm:g}</per-minute></metronome></direction-type>"
                           f'<sound tempo="{score.tempo_bpm:g}"/></direction>')
            if pi == 0 and label:
                xml.append(f'<direction placement="above"><direction-type><rehearsal halign="left" enclosure="rectangle">{escape(label)}</rehearsal>'
                           f"</direction-type></direction>")
            if pi == 0:
                xml += [_harmony(c, t - m0) for t, c in chords if m0 <= t < m1]
            for offset, _, element in sorted(directions.get((part.id, mi), [])):
                staff = "<staff>1</staff>" if grand else ""
                xml.append(f'<direction placement="below"><direction-type>{element}</direction-type>'
                           f'<offset>{offset}</offset>{staff}</direction>')
            for si, voices in enumerate(staves):
                staff = si + 1 if grand else None
                base = 4 * si  # voices 1-4 on the upper staff, 5-8 on the lower
                if si:
                    xml.append(f"<backup><duration>{m1 - m0}</duration></backup>")
                in_measure = [v for v in voices if any(ev.start < m1 and ev.end > m0 for ev in v)]
                if not in_measure:
                    full = m1 - m0
                    st = f"<staff>{staff}</staff>" if staff else ""
                    xml.append(f'<note><rest measure="yes"/><duration>{full}</duration><voice>{base + 1}</voice>'
                               f"{st}</note>")
                    continue
                printed = [_measure_pieces(v, m0, m1, hide_rests=vi > 0) for vi, v in enumerate(in_measure)]
                _accidentals(printed, fifths)
                two = len(printed) > 1
                for vi, pcs in enumerate(printed):
                    _beam(pcs, beat)
                    _tuplets(pcs)
                    if vi:
                        xml.append(f"<backup><duration>{m1 - m0}</duration></backup>")
                    stem = ("up" if vi == 0 else "down") if two else None
                    xml += [_note_xml(p, base + vi + 1, stem, staff) for p in pcs]
            if last and mi in repeats:
                n_times = repeats[mi]
                if pi == 0 and n_times > 2:  # twice is what a repeat sign means; more is written above it
                    xml.append(f'<direction placement="above"><direction-type><words halign="right">'
                               f'{n_times}\u00d7</words></direction-type>' + ("<staff>1</staff>" if grand else "")
                               + '</direction>')
                xml.append(f'<barline location="right"><bar-style>light-heavy</bar-style>'
                           f'<repeat direction="backward" times="{n_times}"/></barline>')
            elif mi == len(measures) - 1:
                xml.append('<barline location="right"><bar-style>light-heavy</bar-style></barline>')
            elif last:
                xml.append('<barline location="right"><bar-style>light-light</bar-style></barline>')
            xml.append("</measure>")
            body.append("".join(xml))
        body.append("</part>")
    return "".join(head) + "".join(body) + "</score-partwise>"


_ENGRAVE_LOCK = threading.Lock()  # Verovio's font resources are process-wide and not safe to load concurrently


@lru_cache(maxsize=256)
def _engrave(xml: str, page_width: int) -> tuple[str, ...]:
    with _ENGRAVE_LOCK:
        return _engrave_locked(xml, page_width)


def _engrave_locked(xml: str, page_width: int) -> tuple[str, ...]:
    import verovio
    tk = verovio.toolkit(False)
    tk.setResourcePath(str(pathlib.Path(verovio.__file__).parent / "data"))
    tk.setOptions({"pageWidth": page_width, "pageHeight": 60000, "adjustPageHeight": True, "breaks": "auto",
                   "scale": 40, "svgViewBox": True, "header": "none", "footer": "none",
                   "pageMarginTop": 40, "pageMarginBottom": 40, "pageMarginLeft": 40, "pageMarginRight": 40,
                   "spacingSystem": 12, "justifyVertically": False})
    if not tk.loadData(xml):
        raise ValueError("Verovio could not read the generated MusicXML")
    return tuple(_labels_inside(tk.renderToSVG(i)) for i in range(1, tk.getPageCount() + 1))


_REH = re.compile(r'(<g [^>]*class="reh"[^>]*>\s*<rect [^>]*?x=")(-?\d+)(" y=")(-?\d+)(" height=")(\d+)(" width=")(\d+)'
                  r'("[^>]*/>\s*<text x=")(-?\d+)(" y=")(-?\d+)')


def _labels_inside(svg: str) -> str:
    """A section label starts at its bar's left edge, so one on a bar near the end of a line runs past the page
    edge and is cut off. Slide such a label left (right, at the left edge) until it fits, and up past any label it
    would then cover; the music keeps the full width. Every label also sits a little higher than Verovio puts it,
    so it doesn't crowd the chord symbol below."""
    m = re.search(r'class="definition-scale"[^>]*viewBox="0 0 (\d+) \d+"', svg)
    t = re.search(r'class="page-margin" transform="translate\((\d+), ', svg)
    if not m or not t:
        return svg
    left = int(t.group(1))
    limit = int(m.group(1)) - 2 * left  # right edge of the music, in the page-margin group's coordinates
    boxes = [[int(g.group(2)), int(g.group(4)), int(g.group(8)), int(g.group(6))] for g in _REH.finditer(svg)]
    moved: dict[int, tuple[int, int]] = {}
    for i, (x, y, w, h) in enumerate(boxes):
        lift = -(h * 2 // 5)  # clear air between the label and the chord symbols under it
        dx = limit - (x + w) if x + w > limit else (-left - x if x < -left else 0)
        if not dx:
            boxes[i] = [x, y + lift, w, h]
            moved[i] = (0, lift)
            continue
        x += dx
        dy = lift
        while any(j != i and x < bx + bw and bx < x + w and y + dy < by + bh and by < y + dy + h
                  for j, (bx, by, bw, bh) in enumerate(boxes)):
            dy -= h + h // 10
        boxes[i] = [x, y + dy, w, h]
        moved[i] = (dx, dy)
    k = iter(range(len(boxes)))

    def fit(g: re.Match) -> str:
        dx, dy = moved.get(next(k), (0, 0))
        out = list(g.groups())
        for idx, d in ((1, dx), (3, dy), (9, dx), (11, dy)):
            out[idx] = str(int(out[idx]) + d)
        return "".join(out)
    return _REH.sub(fit, svg)


def notation_svg(score: Score, page_width: int = 2400) -> list[str]:
    """The engraved pages as SVG strings (usually one), or [] when there is nothing to notate."""
    xml = musicxml(score)
    if xml is None:
        return []
    return list(_engrave(xml, page_width))


def measure_boxes(pages: list[str]) -> list[list[float] | None]:
    """Staff bounds in fractions of the displayed image, including stacked pages.

    Read only our own Verovio output. Each measure has horizontal staff lines spanning its actual
    width. Keep a missing box in its slot so it cannot shift the following highlights.
    """
    boxes, width, height = [], 0.0, 0.0
    for page in pages:
        root = ElementTree.fromstring(page)
        scale = root.find('.//*[@class="definition-scale"]')
        margin = root.find('.//*[@class="page-margin"]')
        if scale is None or margin is None:
            return []
        move = re.fullmatch(r"translate\(([-\d.]+),\s*([-\d.]+)\)", margin.get("transform", ""))
        if not move:
            return []
        dx, dy = map(float, move.groups())
        _, _, w, h = map(float, root.attrib["viewBox"].split())
        _, _, sw, sh = map(float, scale.attrib["viewBox"].split())
        # The inner SVG is centred with its aspect ratio preserved inside the rounded page size.
        k = min(w / sw, h / sh)
        left = (w - sw * k) / 2 + dx * k
        top = height + (h - sh * k) / 2 + dy * k
        for measure in margin.findall('.//*[@class="measure"]'):
            lines = []
            for path in measure.findall('./*[@class="staff"]/{*}path'):
                m = re.fullmatch(r"M(-?\d+) (-?\d+) L(-?\d+) \2", path.get("d", ""))
                if m:
                    lines.append(tuple(map(int, m.groups())))
            if not lines:
                boxes.append(None)
                continue
            xs, ys, ends = zip(*lines)
            # One staff space of breathing room above and below the outer lines.
            pad = abs(ys[1] - ys[0]) if len(ys) > 1 else 0
            boxes.append((left + min(xs) * k, top + (min(ys) - pad) * k,
                          (max(ends) - min(xs)) * k, (max(ys) - min(ys) + 2 * pad) * k))
        height += h
        width = max(width, w)
    return [[box[0] / width, box[1] / height, box[2] / width, box[3] / height] if box else None
            for box in boxes]
