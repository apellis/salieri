"""Stored scores in either format: the original composer JSON, or salieri-score/0.1 documents written through the
MCP workspace. Everything downstream (views, notation, audio, MIDI) works on the internal Score, so it only needs
`load`."""
from __future__ import annotations

from salieri.api.findings import errors
from salieri.api.scoredoc import FORMAT, check, from_score, to_text
from salieri.music.score import Report, Score, canonicalize


def is_doc(stored) -> bool:
    return isinstance(stored, dict) and str(stored.get("format", "")).startswith("salieri-score/")


def load(stored) -> tuple[Score | None, Report]:
    if not is_doc(stored):
        return canonicalize(stored)
    _, score, findings = check(stored)
    rep = Report()
    rep.errors = [f"{f.code} {_where(f.at)}{f.message}" for f in errors(findings)]
    rep.facts = [f"{_where(f.at)}{f.message}" for f in findings if f.severity != "error"]
    return score, rep


def _where(at: dict | None) -> str:
    if not at:
        return ""
    bits = [at.get("section"), f"bar {at['bar']}" if "bar" in at else None,
            f"beat {at['beat']}" if "beat" in at else None, at.get("part")]
    return " ".join(str(b) for b in bits if b) + ": "


def as_text(stored, title: str | None = None) -> str | None:
    """The score as 0.1 draft text, converting an older score if needed; None if it cannot be read."""
    if is_doc(stored):
        doc, _, f = check(stored)
        return to_text(doc) if doc is not None else None
    score, _ = canonicalize(stored)
    if score is None:
        return None
    doc, _, _ = check(from_score(score, title))
    return to_text(doc)


__all__ = ["FORMAT", "as_text", "is_doc", "load"]
