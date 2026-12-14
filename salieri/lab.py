"""Listening lab: blind comparisons judged by ear.

E2: open strings versus the same notes fretted. Effort: the same real request answered at two reasoning levels.
"""
from __future__ import annotations

import json
import pathlib
import random

import numpy as np
from fractions import Fraction

from salieri.music.score import canonicalize, performed
from salieri.render import encode, render

# Same pitches, same rhythm: once on open strings, once fretted on lower strings.
E2_PAIRS = {
    "FACGCE": (["F2", "A2", "C3", "G3", "C4", "E4"],
               [(6, 0), (5, 0), (4, 0), (3, 0), (2, 0), (1, 0)],
               [(6, 0), (6, 4), (5, 3), (4, 7), (3, 5), (2, 4)]),
    "Open E": (["E2", "B2", "E3", "G#3", "B3", "E4"],
               [(6, 0), (5, 0), (4, 0), (3, 0), (2, 0), (1, 0)],
               [(6, 0), (6, 7), (5, 5), (4, 4), (3, 3), (2, 5)]),
    "DADGAD": (["D2", "A2", "D3", "G3", "A3", "D4"],
               [(6, 0), (5, 0), (4, 0), (3, 0), (2, 0), (1, 0)],
               [(6, 0), (6, 7), (5, 5), (4, 5), (3, 2), (2, 5)]),
}


def _arpeggio(tuning: str, pitches: list[str], frets: list[tuple[int, int]]) -> dict:
    # every note is held and left to ring, as a player would let an arpeggio sustain; notes sharing a string
    # cut each other off. Timbre and those cut-offs are the difference between the two versions.
    events = []
    order = list(range(6)) + [4, 3]  # up the chord, then back down two notes
    for k, i in enumerate(order):
        s, f = frets[i]
        t = Fraction(k, 2)
        events.append({"part": "g", "t": str(t), "d": str(8 - t), "ring": True,
                       "notes": [{"s": s, "f": f, "p": pitches[i]}]})
    return {"tempo_bpm": 72, "meter": "4/4",
            "parts": [{"id": "g", "instrument": "steel_guitar", "tuning": tuning}], "events": events}


def build(media: pathlib.Path) -> dict:
    out_dir = media / "lab" / "e2"
    manifest = out_dir / "manifest.json"
    if manifest.exists():
        return json.loads(manifest.read_text())
    rng = random.Random()
    pairs = []
    for tuning, (pitches, open_frets, fretted) in E2_PAIRS.items():
        files, audio, stems = {}, {}, {}
        for kind, frets in (("open", open_frets), ("fretted", fretted)):
            score, rep = canonicalize(_arpeggio(tuning, pitches, frets))
            assert not rep.errors, rep.errors
            stem = out_dir / f"{rng.randrange(1 << 40):010x}"  # names must not reveal the answer
            audio[kind], stems[kind] = render(score), stem
        n = max(len(a) for a in audio.values())  # equal length, so duration gives nothing away
        for kind in audio:
            padded = np.zeros(n, dtype=np.float32)
            padded[: len(audio[kind])] = audio[kind]
            files[kind] = str(encode(padded, stems[kind]).relative_to(media))
        first = rng.choice(["open", "fretted"])
        second = "fretted" if first == "open" else "open"
        pairs.append({"tuning": tuning, "notes": " ".join(pitches),
                      "X": files[first], "Y": files[second], "answer": {"X": first, "Y": second}})
    data = {"test": "E2 open versus fretted", "pairs": pairs}
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(data, indent=1))
    return data


def build_effort(media: pathlib.Path, runs: list[dict]) -> dict:
    """Blind pairs of whole answers to the same request (reply plus every version), from a recorded benchmark.

    runs: [{"prompt", "config", "reply", "cands": [{"title", "idea", "score"}]}], two configs per prompt.
    Audio file names are random and X/Y order is random per prompt, so nothing on the page gives the answer.
    """
    out_dir = media / "lab" / "effort"
    manifest = out_dir / "manifest.json"
    if manifest.exists():
        return json.loads(manifest.read_text())
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random()
    by_prompt: dict[str, list[dict]] = {}
    for r in runs:
        by_prompt.setdefault(r["prompt"], []).append(r)
    pairs = []
    # balanced, shuffled orientation: X is not always the same config (a pattern you could learn)
    flips = [k % 2 == 0 for k in range(len(by_prompt))]
    rng.shuffle(flips)
    for (prompt, rs), flip in zip(by_prompt.items(), flips):
        rs = sorted(rs, key=lambda r: r["config"], reverse=flip)
        sides = {}
        for side, r in zip("XY", rs):
            versions = []
            for c in r["cands"]:
                score, rep = canonicalize(c.get("score") or {})
                audio = None
                if score is not None and score.notes:
                    stem = out_dir / f"{rng.randrange(1 << 40):010x}"
                    audio = str(encode(render(performed(score)), stem).relative_to(media))
                versions.append({"title": c.get("title", ""), "idea": c.get("idea", ""), "audio": audio})
            sides[side] = {"reply": r["reply"], "versions": versions}
        pairs.append({"prompt": prompt, **sides, "answer": {s: r["config"] for s, r in zip("XY", rs)}})
    data = {"test": "effort: same request, two reasoning levels", "pairs": pairs}
    manifest.write_text(json.dumps(data, indent=1))
    return data
