"""Exact mechanical transforms on a canonical salieri-score/0.1 document. Each returns a new document; the caller
re-checks it. Nothing here makes a musical choice: where a fretted note can no longer keep its string and fret,
its string and fret are dropped and the checker places it by its exact rule (open string, else lowest fret)."""
from __future__ import annotations

import copy
import re
from fractions import Fraction

from salieri.api.scoredoc import fmt_at, parse_at, parse_frac
from salieri.music.pitch import LETTER_PC, LETTERS, Pitch

OPS = ("transpose", "insert_bars", "delete_bars", "shift_time", "retune", "change_capo")
_INTERVAL_RE = re.compile(r"^([+-]?)(P|M|m|A|d)(\d+)$")
_BASE = {1: 0, 2: 2, 3: 4, 4: 5, 5: 7, 6: 9, 7: 11}
_PERFECT = {1, 4, 5}


class TransformError(ValueError):
    pass


def parse_interval(s: str) -> tuple[int, int]:
    """'+M3' -> (letter steps, semitones). Qualities: P perfect, M major, m minor, A augmented, d diminished."""
    m = _INTERVAL_RE.match(s.strip())
    if not m:
        raise TransformError(f"interval {s!r} must look like +M2, -m3, P5, +P8 or -A4")
    sign = -1 if m.group(1) == "-" else 1
    q, n = m.group(2), int(m.group(3))
    if n < 1:
        raise TransformError("interval number starts at 1 (unison)")
    octaves, simple = divmod(n - 1, 7)
    simple += 1
    base = _BASE[simple]
    if simple in _PERFECT:
        if q in ("M", "m"):
            raise TransformError(f"a {simple}th/unison/octave is perfect, augmented or diminished, not {q}")
        semis = base + {"P": 0, "A": 1, "d": -1}[q]
    else:
        if q == "P":
            raise TransformError(f"a {simple}th is major, minor, augmented or diminished, not perfect")
        semis = base + {"M": 0, "m": -1, "A": 1, "d": -2}[q]
    return sign * (n - 1), sign * (semis + 12 * octaves)


def transpose_pitch(p: Pitch, steps: int, semis: int) -> Pitch:
    idx = LETTERS.index(p.letter) + steps
    letter = LETTERS[idx % 7]
    octave = p.octave + idx // 7
    natural = 12 * (octave + 1) + LETTER_PC[letter]
    acc = p.midi + semis - natural
    if not -2 <= acc <= 2:
        raise TransformError(f"{p} moved by this interval would need {abs(acc)} accidentals")
    return Pitch(letter, acc, octave)


_ROOT_RE = re.compile(r"^([A-G](?:#|b)?)(.*?)(?:/([A-G](?:#|b)?))?$")


def _transpose_name(name: str, steps: int, semis: int) -> str:
    return transpose_pitch(Pitch.parse(name + "4"), steps, semis).name


def transpose_chord(sym: str, steps: int, semis: int) -> str:
    m = _ROOT_RE.match(sym.replace("♯", "#").replace("♭", "b"))
    if not m:
        raise TransformError(f"chord symbol {sym!r} has no readable root to transpose")
    out = _transpose_name(m.group(1), steps, semis) + m.group(2)
    if m.group(3):
        out += "/" + _transpose_name(m.group(3), steps, semis)
    return out


def _section(doc: dict, sid: str | None) -> dict:
    for s in doc.get("sections", []):
        if s["id"] == sid:
            return s
    raise TransformError(f"no section {sid!r}; sections: {', '.join(s['id'] for s in doc.get('sections', []))}")


def _part(doc: dict, pid: str | None) -> dict:
    for p in doc.get("parts", []):
        if p["id"] == pid:
            return p
    raise TransformError(f"no part {pid!r}; parts: {', '.join(p['id'] for p in doc.get('parts', []))}")


def _beats(doc: dict) -> int:
    return int(doc["meter"].split("/")[0])


def apply(doc: dict, op: str, *, interval: str | None = None, semitones: int | None = None,
          parts: list[str] | None = None, section: str | None = None, at_bar: int | None = None,
          count: int | None = None, by: str | None = None, from_bar: int | None = None, to_bar: int | None = None,
          part: str | None = None, tuning: str | list[str] | None = None, capo: int | None = None) -> dict:
    doc = copy.deepcopy(doc)
    if op == "transpose":
        if (interval is None) == (semitones is None):
            raise TransformError("transpose takes exactly one of interval (keeps spelling, e.g. +M2) or semitones")
        if interval is not None:
            steps, semis = parse_interval(interval)
        else:
            # semitones alone: the nearest interval by letter steps (exact pitch; spelling follows the letters)
            semis = semitones
            steps = round(semis * 7 / 12)
        chosen = set(parts) if parts else {p["id"] for p in doc["parts"]}
        for pid in chosen:
            _part(doc, pid)
        for s in doc["sections"]:
            for n in s.get("notes", []):
                if n["part"] not in chosen:
                    continue
                n["pitch"] = str(transpose_pitch(Pitch.parse(n["pitch"]), steps, semis))
                if "fret" in n:
                    nf = n["fret"] + semis
                    if 0 <= nf <= 22:
                        n["fret"] = nf
                    else:
                        n.pop("string")
                        n.pop("fret")
            if not parts:
                for c in s.get("chords", []):
                    c["symbol"] = transpose_chord(c["symbol"], steps, semis)
        return doc
    if op == "insert_bars":
        s = _section(doc, section)
        if count is None or count < 1:
            raise TransformError("insert_bars needs count of at least 1")
        if at_bar is None or not 1 <= at_bar <= s["bars"] + 1:
            raise TransformError(f"insert_bars needs at_bar from 1 to {s['bars'] + 1} (bars go in before it)")
        for ev in s.get("notes", []) + s.get("chords", []) + s.get("hairpins", []):
            bar, beat = parse_at(ev["at"])
            if bar >= at_bar:
                ev["at"] = fmt_at(bar + count, beat)
        s["bars"] += count
        return doc
    if op == "delete_bars":
        s = _section(doc, section)
        if count is None or count < 1 or from_bar is None or not 1 <= from_bar or from_bar + count - 1 > s["bars"]:
            raise TransformError(f"delete_bars needs from_bar and count inside bars 1 to {s['bars']}")
        if count >= s["bars"]:
            raise TransformError("a section keeps at least one bar; delete the section from the form instead")
        beats = _beats(doc)
        unit = Fraction(4, int(doc["meter"].split("/")[1]))
        cut0 = Fraction((from_bar - 1) * beats)
        cut1 = Fraction((from_bar - 1 + count) * beats)
        for key in ("notes", "chords", "hairpins"):
            kept = []
            for ev in s.get(key, []):
                bar, beat = parse_at(ev["at"])
                pos = (bar - 1) * beats + beat - 1
                if cut0 <= pos < cut1:
                    continue
                if pos >= cut1:
                    pos -= cut1 - cut0
                elif key in ("notes", "hairpins"):
                    end = pos + parse_frac(ev["dur"]) * 4 / unit
                    if end > cut0:  # a note sounding into the deleted bars stops where they began
                        ev["dur"] = _fmt((cut0 - pos) * unit / 4)
                ev["at"] = fmt_at(int(pos // beats) + 1, pos % beats + 1)
                kept.append(ev)
            if key in s:
                s[key] = kept
        s["bars"] -= count
        return doc
    if op == "shift_time":
        s = _section(doc, section)
        if by is None:
            raise TransformError("shift_time needs by: counted beats, e.g. \"1/2\" or \"-1\"")
        delta = parse_frac(by.lstrip("+")) if not by.startswith("-") else -parse_frac(by[1:])
        beats = _beats(doc)
        lo, hi = from_bar or 1, to_bar or s["bars"]
        chosen = set(parts) if parts else None
        for key in ("notes", "chords", "hairpins"):
            if key == "chords" and chosen is not None:
                continue
            for ev in s.get(key, []):
                if chosen is not None and ev.get("part") not in chosen:
                    continue
                bar, beat = parse_at(ev["at"])
                if not lo <= bar <= hi:
                    continue
                pos = (bar - 1) * beats + beat - 1 + delta
                ev["at"] = fmt_at(int(pos // beats) + 1, pos % beats + 1)
        return doc
    if op in ("retune", "change_capo"):
        p = _part(doc, part)
        if "tuning" not in p:
            raise TransformError(f"part {part!r} is not fretted")
        if op == "retune":
            if tuning is None:
                raise TransformError("retune needs tuning (a name such as \"Drop D\", or open strings low to high)")
            p["tuning"] = tuning
            for s in doc["sections"]:
                for n in s.get("notes", []):
                    if n["part"] == part:
                        n.pop("string", None)
                        n.pop("fret", None)
        else:
            if capo is None or capo < 0:
                raise TransformError("change_capo needs capo, a fret number (0 for none)")
            delta = capo - p.get("capo", 0)
            if capo:
                p["capo"] = capo
            else:
                p.pop("capo", None)
            for s in doc["sections"]:
                for n in s.get("notes", []):
                    if n["part"] == part and "fret" in n:
                        nf = n["fret"] - delta
                        if 0 <= nf <= 22 - capo:
                            n["fret"] = nf
                        else:
                            n.pop("string")
                            n.pop("fret")
        return doc
    raise TransformError(f"unknown op {op!r}; ops: {', '.join(OPS)}")


def _fmt(x: Fraction) -> str:
    return str(x.numerator) if x.denominator == 1 else f"{x.numerator}/{x.denominator}"
