"""Renderer checks: right pitches come out, and open strings outlast fretted notes. Needs fetched samples."""
import numpy as np
import pytest

from salieri.render import SAMPLES, SR, render
from salieri.music.score import canonicalize

pytestmark = pytest.mark.skipif(not (SAMPLES / "meta-steel-guitar").exists(), reason="samples not fetched")


def _peaks(a, t0, t1, k=12):
    a = a.mean(axis=1) if a.ndim == 2 else a
    n = int((t1 - t0) * SR)
    seg = a[int(t0 * SR): int(t0 * SR) + n] * np.hanning(n)
    sp = np.abs(np.fft.rfft(seg, n=1 << 19))
    f = np.fft.rfftfreq(1 << 19, 1 / SR)
    sp[f < 60] = 0
    out = []
    for _ in range(k):
        i = int(np.argmax(sp))
        out.append(round(69 + 12 * np.log2(f[i] / 440)))
        sp[max(0, i - 40): i + 40] = 0
    return set(out)


def _explained(peaks, notes):
    harmonics = {n + h for n in notes for h in (0, 12, 19, 24, 28, 31, 34, 36)}
    return peaks <= harmonics


def test_facgce_open_chord_pitches():
    raw = {"tempo_bpm": 60, "meter": "4/4", "parts": [{"id": "g", "instrument": "steel_guitar", "tuning": "FACGCE"}],
           "events": [{"part": "g", "t": 0, "d": 4, "shape": "0 0 0 0 0 0"}]}
    score, rep = canonicalize(raw)
    a = render(score)
    want = [41, 45, 48, 55, 60, 64]
    pk = _peaks(a, 0.3, 1.3)
    assert _explained(pk, want), pk
    assert {45, 48, 55, 60, 64} <= pk


def test_piano_pitches():
    raw = {"tempo_bpm": 60, "meter": "4/4", "parts": [{"id": "p", "instrument": "piano"}],
           "events": [{"part": "p", "t": 0, "d": 2, "notes": [{"p": "F2"}, {"p": "A3"}, {"p": "E4"}, {"p": "G4"}]}]}
    score, _ = canonicalize(raw)
    pk = _peaks(render(score), 0.2, 1.2)
    assert _explained(pk, [41, 57, 64, 67]), pk


def test_open_string_rings_past_fretted_note():
    # same pitch, A3: open string 3 in EAEABE vs string 4 fret 5 in E standard? keep one tuning: E standard,
    # open A2 (string 5) versus A2 fretted on string 6 fret 5, both written as one beat.
    def level_after(shape):
        raw = {"tempo_bpm": 60, "meter": "4/4",
               "parts": [{"id": "g", "instrument": "steel_guitar", "tuning": "E standard"}],
               "events": [{"part": "g", "t": 0, "d": 1, "shape": shape, "x_damps": False}]}
        score, _ = canonicalize(raw)
        a = render(score, tail_s=3)
        a = a / np.max(np.abs(a))
        return float(np.sqrt(np.mean(a[int(2.0 * SR): int(2.5 * SR)] ** 2))) if len(a) > 2.5 * SR else 0.0
    assert level_after("x 0 x x x x") > 10 * level_after("5 x x x x x")


def test_render_budget_refuses_before_allocating():
    from fractions import Fraction

    from salieri.music.score import Part, Score
    from salieri.render import render_budget_problem
    huge = Score(60, (4, 4), {"p": Part("p", "piano")}, [], [], [], {}, length=Fraction(10**9))
    problem = render_budget_problem(huge)
    assert problem is not None and "too big to render" in problem
    small = Score(120, (4, 4), {"p": Part("p", "piano")}, [], [], [], {}, length=Fraction(4))
    assert render_budget_problem(small) is None
