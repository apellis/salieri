"""Spelled pitches, tunings and chord symbols. Exact facts only; no musical judgment."""
from __future__ import annotations

import re
from dataclasses import dataclass

LETTER_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
LETTERS = "CDEFGAB"
_PITCH_RE = re.compile(r"^\s*([A-Ga-g])((?:#|x|b|♯|♭|s)*)(-?\d)\s*$")
_NAME_RE = re.compile(r"^\s*([A-Ga-g])((?:#|x|b|♯|♭|s)*)\s*$")


def _acc_value(acc: str) -> int:
    v = 0
    for ch in acc:
        if ch in "#♯s":
            v += 1
        elif ch == "x":
            v += 2
        elif ch in "b♭":
            v -= 1
    return v


@dataclass(frozen=True)
class Pitch:
    letter: str
    accidental: int  # -2..2
    octave: int  # scientific: C4 = middle C

    @classmethod
    def parse(cls, s: str) -> "Pitch":
        m = _PITCH_RE.match(s)
        if not m:
            raise ValueError(f"not a pitch: {s!r} (expected e.g. C4, F#3, Bb2)")
        return cls(m.group(1).upper(), _acc_value(m.group(2)), int(m.group(3)))

    @classmethod
    def from_midi(cls, midi: int, prefer_flats: bool = False) -> "Pitch":
        pc, octave = midi % 12, midi // 12 - 1
        sharps = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        flats = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
        name = (flats if prefer_flats else sharps)[pc]
        return cls.parse(f"{name}{octave}")

    @property
    def midi(self) -> int:
        # Octave belongs to the letter: Cb4 is B3 in sound, B#3 is C4.
        return 12 * (self.octave + 1) + LETTER_PC[self.letter] + self.accidental

    @property
    def pc(self) -> int:
        return self.midi % 12

    @property
    def name(self) -> str:
        acc = {-2: "bb", -1: "b", 0: "", 1: "#", 2: "x"}.get(self.accidental)
        if acc is None:
            acc = "#" * self.accidental if self.accidental > 0 else "b" * -self.accidental
        return f"{self.letter}{acc}"

    def __str__(self) -> str:
        return f"{self.name}{self.octave}"

    def hz(self, a4: float = 440.0) -> float:
        return a4 * 2 ** ((self.midi - 69) / 12)


def pitch_class_name(s: str) -> int:
    m = _NAME_RE.match(s)
    if not m:
        raise ValueError(f"not a note name: {s!r}")
    return (LETTER_PC[m.group(1).upper()] + _acc_value(m.group(2))) % 12


# Tunings: open strings low to high. FACGCE octave placement is an agent assumption (F2 A2 C3 G3 C4 E4).
TUNINGS: dict[str, list[str]] = {
    "E standard": ["E2", "A2", "D3", "G3", "B3", "E4"],
    "Drop D": ["D2", "A2", "D3", "G3", "B3", "E4"],
    "DADGAD": ["D2", "A2", "D3", "G3", "A3", "D4"],
    "FACGCE": ["F2", "A2", "C3", "G3", "C4", "E4"],
    "EAEABE": ["E2", "A2", "E3", "A3", "B3", "E4"],
    "Open E": ["E2", "B2", "E3", "G#3", "B3", "E4"],
    "Bass EADG": ["E1", "A1", "D2", "G2"],
    "Baritone A standard": ["A1", "D2", "G2", "C3", "E3", "A3"],
}
_TUNING_ALIASES = {re.sub(r"[^a-z0-9#]", "", k.lower()): k for k in TUNINGS}
_TUNING_ALIASES.update({"standard": "E standard", "estandard": "E standard", "dropd": "Drop D",
                        "opene": "Open E", "bass": "Bass EADG", "baritone": "Baritone A standard",
                        "eadgbe": "E standard", "dadgbe": "Drop D", "ebegbe": "Open E"})


def resolve_tuning(t: str | list[str]) -> tuple[str, list[Pitch]]:
    """Return (display name, open-string pitches low to high)."""
    if isinstance(t, list):
        ps = [Pitch.parse(x) for x in t]
        return " ".join(p.name for p in ps), ps
    key = re.sub(r"[^a-z0-9#]", "", t.lower())
    if key in _TUNING_ALIASES:
        name = _TUNING_ALIASES[key]
        return name, [Pitch.parse(x) for x in TUNINGS[name]]
    parts = t.replace(",", " ").split()
    if len(parts) >= 4:
        return t, [Pitch.parse(x) for x in parts]
    raise ValueError(f"unknown tuning {t!r}; give open strings low to high, e.g. ['D2','A2','D3','G3','A3','D4']")


# ---- chord symbols --------------------------------------------------------------------------
# Intervals in semitones from the root. Parsing a symbol gives the pitch classes it implies, so code can
# report the exact fact "labelled X, sounding Y". It never judges whether a voicing is good.

_QUALITIES: list[tuple[str, list[int]]] = [
    ("maj13", [0, 4, 7, 11, 14, 21]), ("maj11", [0, 4, 7, 11, 14, 17]), ("maj9", [0, 4, 7, 11, 14]),
    ("maj7", [0, 4, 7, 11]), ("Δ7", [0, 4, 7, 11]), ("Δ", [0, 4, 7, 11]), ("M7", [0, 4, 7, 11]),
    ("mMaj7", [0, 3, 7, 11]), ("m(maj7)", [0, 3, 7, 11]), ("minmaj7", [0, 3, 7, 11]),
    ("M13", [0, 4, 7, 11, 14, 21]), ("M11", [0, 4, 7, 11, 14, 17]), ("M9", [0, 4, 7, 11, 14]),
    ("mmaj7", [0, 3, 7, 11]), ("-maj7", [0, 3, 7, 11]), ("min7b5", [0, 3, 6, 10]), ("-7b5", [0, 3, 6, 10]),
    ("min13", [0, 3, 7, 10, 14, 21]), ("min11", [0, 3, 7, 10, 14, 17]), ("min9", [0, 3, 7, 10, 14]),
    ("-13", [0, 3, 7, 10, 14, 21]), ("-11", [0, 3, 7, 10, 14, 17]), ("-9", [0, 3, 7, 10, 14]),
    ("m13", [0, 3, 7, 10, 14, 21]), ("m11", [0, 3, 7, 10, 14, 17]), ("m9", [0, 3, 7, 10, 14]),
    ("m7b5", [0, 3, 6, 10]), ("ø7", [0, 3, 6, 10]), ("ø", [0, 3, 6, 10]),
    ("m7", [0, 3, 7, 10]), ("m6", [0, 3, 7, 9]), ("min7", [0, 3, 7, 10]), ("min", [0, 3, 7]), ("m", [0, 3, 7]),
    ("-7", [0, 3, 7, 10]), ("-", [0, 3, 7]),
    ("dim7", [0, 3, 6, 9]), ("°7", [0, 3, 6, 9]), ("dim", [0, 3, 6]), ("°", [0, 3, 6]),
    ("aug7", [0, 4, 8, 10]), ("+7", [0, 4, 8, 10]), ("aug", [0, 4, 8]), ("+", [0, 4, 8]),
    ("13", [0, 4, 7, 10, 14, 21]), ("11", [0, 4, 7, 10, 14, 17]), ("9", [0, 4, 7, 10, 14]),
    ("7sus4", [0, 5, 7, 10]), ("7sus2", [0, 2, 7, 10]), ("7", [0, 4, 7, 10]),
    ("6/9", [0, 4, 7, 9, 14]), ("69", [0, 4, 7, 9, 14]), ("6", [0, 4, 7, 9]),
    ("sus4", [0, 5, 7]), ("sus2", [0, 2, 7]), ("sus", [0, 5, 7]), ("5", [0, 7]),
    ("maj", [0, 4, 7]), ("M", [0, 4, 7]), ("", [0, 4, 7]),
]
_QUAL = dict(_QUALITIES)
_EXT = {"b9": 13, "9": 14, "#9": 15, "11": 17, "#11": 18, "b13": 20, "13": 21, "b5": 6, "#5": 8, "6": 9,
        "add9": 14, "add11": 17, "add2": 2, "add4": 5, "add13": 21}
_CHORD_RE = re.compile(r"^\s*([A-G](?:#|b|♯|♭)?)(.*?)(?:/([A-G](?:#|b|♯|♭)?))?\s*$")


def _parse_chord(symbol: str) -> tuple[str, str, list[int], str | None] | None:
    """(root name, quality, intervals from the root, slash-bass name) or None if unparseable."""
    m = _CHORD_RE.match(symbol.replace("♯", "#").replace("♭", "b"))
    if not m:
        return None
    rest = re.sub(r"/(?=\d)", "", m.group(2).replace(" ", ""))  # "6/9" and "m6/9" read as 69, m69
    # longest matching quality wins, so "maj" is not read as "m" and "min9" is not "min" plus a bare 9
    match = max((q for q, _ in _QUALITIES if rest.startswith(q)), key=len, default=None)
    if match is None:
        return None
    base, rest = list(_QUAL[match]), rest[len(match):]
    for tok in re.findall(r"\(?(add\d+|[b#]?\d+|no3|no5|omit3|omit5)\)?", rest):
        if tok in ("no3", "omit3"):
            base = [i for i in base if i % 12 not in (3, 4)]
        elif tok in ("no5", "omit5"):
            base = [i for i in base if i % 12 != 7]
        elif tok in _EXT:
            iv = _EXT[tok]
            if tok in ("b5", "#5"):
                base = [i for i in base if i != 7]
            base.append(iv)
        else:
            return None
    if re.sub(r"\(?(add\d+|[b#]?\d+|no3|no5|omit3|omit5)\)?", "", rest):
        return None
    return m.group(1), match, base, m.group(3)


def chord_pitch_classes(symbol: str) -> tuple[set[int], int | None, int] | None:
    """Parse a chord symbol. Returns (pitch classes, slash-bass pc or None, root pc), or None if unparseable."""
    parsed = _parse_chord(symbol)
    if parsed is None:
        return None
    root_name, _, base, bass_name = parsed
    root = pitch_class_name(root_name)
    pcs = {(root + i) % 12 for i in base}
    bass = pitch_class_name(bass_name) if bass_name else None
    if bass is not None:
        pcs.add(bass)
    return pcs, bass, root


# Which scale degree an interval above the root is, as chord symbols use it (b9 is a ninth, #5 a fifth).
_DEGREE = {0: 1, 2: 2, 3: 3, 4: 3, 5: 4, 6: 5, 7: 5, 8: 5, 9: 6, 10: 7, 11: 7,
           13: 9, 14: 9, 15: 9, 17: 11, 18: 11, 20: 13, 21: 13}


def _spell(root_name: str, degree: int, pc: int) -> str:
    """The note `degree` letters above the root (1 = the root itself) that has pitch class pc."""
    letter = LETTERS[(LETTERS.index(root_name[0].upper()) + degree - 1) % 7]
    acc = (pc - LETTER_PC[letter] + 6) % 12 - 6
    return letter + {-2: "bb", -1: "b", 0: "", 1: "#", 2: "x"}.get(acc, "?")


def chord_tone_names(symbol: str, pcs, heard=()) -> list[str]:
    """Pitch classes named the way the chord spells them (Bbmaj9 omits Bb, not A#; F7b9 has Gb). A pitch class the
    chord doesn't contain takes the spelling of a sounding note (`heard`: Pitches) with it, else follows the root:
    flats under a flat root or F, sharps otherwise."""
    parsed = _parse_chord(symbol)
    names: dict[int, str] = {p.pc: p.name for p in heard}
    flats = False
    if parsed:
        root_name, qual, base, bass_name = parsed
        root = pitch_class_name(root_name)
        flats = "b" in root_name or root_name == "F"
        for iv in base:
            degree = 7 if (iv == 9 and qual in ("dim7", "°7")) else _DEGREE.get(iv)
            if degree:
                names[(root + iv) % 12] = _spell(root_name, degree, (root + iv) % 12)
        if bass_name:
            names[pitch_class_name(bass_name)] = bass_name
    other = PC_NAMES_FLAT if flats else PC_NAMES_SHARP
    return [names.get(p) or other[p] for p in sorted(pcs)]


PC_NAMES_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
PC_NAMES_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
