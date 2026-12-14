"""Findings: the one shape every check result and every refusal takes.

Codes are stable. A new check gets a new code; an old code never changes meaning.
  INV_*  error    an invariant is broken; saving, forking, rendering and exporting refuse
  W_*    warning  a fact that often signals a slip; never blocks
  F_*    fact     a plain measurement; never blocks
  other  error    a request problem (stale revision, missing anchor, ...), not about the score
"""
from __future__ import annotations

from dataclasses import dataclass

# The invariants, word for word as models see them in the format guide and in tool descriptions.
INVARIANTS: dict[str, str] = {
    "INV_PARSE": "The draft text parses, and the JSON matches the schema of its declared format version. "
                 "Unknown fields and words are refused, never dropped.",
    "INV_IDS": "Section and part ids are unique and match [a-z][a-z0-9_-]{0,31}; they may not be a reserved word "
               "(chord, or a form marker such as segno).",
    "INV_REFS": "Every note names an existing part, every part an instrument in the registry, every form entry an "
                "existing section.",
    "INV_METER": "Meter numerator is 1 to 32 and denominator is 1, 2, 4, 8, 16 or 32. Tempo is 20 to 400 BPM. "
                 "In 0.1 every section uses the score's meter.",
    "INV_POSITION": "Every position is inside its section: bar 1 to the section's bar count, beat from 1 up to (not "
                    "including) one past the bar's last beat. At most one chord symbol per position.",
    "INV_DURATION": "Every duration is a positive exact fraction of a whole note. A note may cross bar lines but not "
                    "the end of its section.",
    "INV_PITCH": "Every pitch is inside its instrument's sounding range, and its spelling names that pitch. A part "
                 "plays a given pitch at most once per onset.",
    "INV_FRET": "Fretted notes use a string the instrument has (1 = highest) and a fret from 0 to its fret count; "
                "capo is below the last fret. Unfretted instruments take no string or fret.",
    "INV_AGREE": "When a note gives both string/fret and pitch, they sound the same pitch under the part's tuning "
                 "and capo (frets count from the capo).",
    "INV_STRING": "In one part, one string starts at most one note at any onset.",
    "INV_FORM": "Repeats are non-empty and play 2 to 16 times, with no more endings than passes; markers sit at the "
                "top level; every D.S. has a segno, every 'al coda' a to_coda and a coda, every 'al fine' a fine.",
    "INV_LIMITS": "At most 64 sections, 2,000 written bars, 50,000 notes and 2 MB of draft text per score.",
}

REQUEST_CODES = ("STALE_REVISION", "ANCHOR_MISSING", "ANCHOR_NOT_UNIQUE", "NOT_FOUND", "FORBIDDEN", "TOO_LARGE",
                 "RATE_LIMITED", "INVALID_SCORE", "BAD_REQUEST")


@dataclass
class Finding:
    code: str
    message: str
    at: dict | None = None
    hint: str | None = None

    @property
    def severity(self) -> str:
        if self.code.startswith("F_"):
            return "fact"
        if self.code.startswith("W_"):
            return "warning"
        return "error"

    def as_dict(self) -> dict:
        d = {"code": self.code, "severity": self.severity}
        if self.at:
            d["at"] = self.at
        d["message"] = self.message
        if self.hint:
            d["hint"] = self.hint
        if self.code in INVARIANTS:
            d["rule"] = INVARIANTS[self.code]
        return d


def errors(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.severity == "error"]
