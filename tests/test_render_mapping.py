"""Sample choice and pitch shift for fretted parts, checked without the sample files: every note must come out at
its written (sounding) pitch, on a recorded string that matches the part's string."""
import pathlib

import numpy as np
import pytest

import salieri.render as render_mod
from salieri.music.score import canonicalize
from salieri.render import SAMPLES, STD_OPEN, STD_STRINGS

_needs_piano = pytest.mark.skipif(not (SAMPLES / "meta-piano").exists(), reason="samples not fetched")


def _fake_index(instrument):
    # each recorded string: open note plus frets 1-19, three velocity layers; the path name carries the midi
    out = {}
    for s, base in zip(STD_STRINGS, STD_OPEN):
        for f in range(20):
            for layer in (1, 2, 3):
                out[(s, layer, base + f)] = pathlib.Path(f"{s}_{layer}_{base + f}.ogg")
    return out


@pytest.fixture
def played(monkeypatch):
    calls = []
    monkeypatch.setattr(render_mod, "_index", _fake_index)
    monkeypatch.setattr(render_mod, "_kf_index", lambda inst: {})  # no bass/electric set: steel-string fallback

    def fake_shifted(path, semitones):
        s, _layer, midi = path.stem.split("_")
        calls.append((s, int(midi) + semitones))
        return np.zeros(100, dtype=np.float32)

    monkeypatch.setattr(render_mod, "_shifted", fake_shifted)
    return calls


def _render(instrument, tuning, notes):
    raw = {"tempo_bpm": 60, "meter": "4/4",
           "parts": [{"id": "p", "instrument": instrument, "tuning": tuning}],
           "events": [{"part": "p", "t": i, "d": 1, "notes": [n]} for i, n in enumerate(notes)]}
    score, rep = canonicalize(raw)
    assert not rep.errors, rep.errors
    render_mod.render(score)
    return score


def test_bass_sounds_at_written_pitch_on_low_strings(played):
    # open E1, A1, D2, G2 and fretted A1 (string 4 fret 5) and C3 (string 1 fret 5)
    notes = [{"s": 4, "f": 0}, {"s": 3, "f": 0}, {"s": 2, "f": 0}, {"s": 1, "f": 0},
             {"s": 4, "f": 5}, {"s": 1, "f": 5}]
    score = _render("bass", "Bass EADG", notes)
    want = [(s, n.pitch.midi) for s, n in zip(["LowE", "A", "D", "G", "LowE", "G"], score.notes)]
    assert [n.pitch.midi for n in score.notes] == [28, 33, 38, 43, 33, 48]
    assert played == want


def test_guitar_sounds_at_written_pitch(played):
    notes = [{"s": 6, "f": 0}, {"s": 6, "f": 3}, {"s": 1, "f": 0}, {"s": 3, "f": 7}]
    score = _render("steel_guitar", "Drop D", notes)
    assert played == [(s, n.pitch.midi) for s, n in zip(["LowE", "LowE", "HighE", "G"], score.notes)]


def test_bass_set_plays_each_note_at_its_pitch(monkeypatch):
    """With the bass samples installed, every note is the nearest sampled note shifted to the written pitch."""
    sampled = {("f", m): [pathlib.Path(f"b_{m}_rr{i}.ogg") for i in range(4)] for m in range(28, 64, 3)}
    monkeypatch.setattr(render_mod, "_kf_index", lambda inst: sampled if inst == "bass" else {})
    calls = []

    def fake_shifted(path, semitones):
        calls.append(int(path.stem.split("_")[1]) + semitones)
        return np.zeros(100, dtype=np.float32)
    monkeypatch.setattr(render_mod, "_shifted", fake_shifted)
    score = _render("bass", "Bass EADG", [{"s": 4, "f": 0}, {"s": 3, "f": 2}, {"s": 1, "f": 7}])
    assert calls == [n.pitch.midi for n in score.notes]


def test_bass_samples_are_evened_out(tmp_path, monkeypatch):
    """A thin, twangy bass sample is toned down and brought up to its neighbours' level; a round one is untouched."""
    import soundfile as sf
    folder = tmp_path / render_mod.KF_SETS["bass"] / "ogg"
    folder.mkdir(parents=True)
    sr = render_mod.SR
    t = np.arange(2 * sr) / sr
    env = np.exp(-t / 1.5)

    def note(midi, bright):
        f0 = 440 * 2 ** ((midi - 69) / 12)
        amps = [1.0, 0.5, 0.3] + ([0.0] * 20 if not bright else [0.4] * 20)
        return 0.3 * env * sum(a * np.sin(2 * np.pi * f0 * (h + 1) * t) for h, a in enumerate(amps)) / 3

    # file names carry the note an octave up: e2 is E1 (28), a2 is A1 (33), c3 is C2 (36)
    for name, midi, bright in (("e2", 28, False), ("a2", 33, True), ("c3", 36, False)):
        sf.write(folder / f"{name}_p_rr1.ogg", note(midi, bright), sr)
    monkeypatch.setattr(render_mod, "SAMPLES", tmp_path)
    for f in (render_mod._kf_index, render_mod._bass_tone, render_mod._bass_trend, render_mod._voiced_bass,
              render_mod._load):
        f.cache_clear()
    try:
        bright = folder / "a2_p_rr1.ogg"
        fc, _ = render_mod._bass_tone(bright)
        assert fc is not None
        assert render_mod._above_800(render_mod._body(render_mod._voiced_bass(bright))) <= render_mod._BASS_BRIGHT + 0.01
        assert render_mod._bass_tone(folder / "e2_p_rr1.ogg")[0] is None
        levels = [np.sqrt(np.mean(render_mod._body(render_mod._voiced_bass(folder / f"{n}_p_rr1.ogg")) ** 2))
                  for n in ("e2", "a2", "c3")]
        assert max(levels) / min(levels) < 1.5
    finally:
        for f in (render_mod._kf_index, render_mod._bass_tone, render_mod._bass_trend, render_mod._voiced_bass,
                  render_mod._load):
            f.cache_clear()


@_needs_piano
def test_one_note_on_each_keyboard_is_about_as_loud_as_on_piano(monkeypatch):
    """A piano melody over an electric-piano comp sat 17 dB under it before instrument trims."""
    import numpy as np
    import salieri.render as R
    from salieri.api.scoredoc import check
    from salieri.music.score import performed
    monkeypatch.setattr(R, "_level", lambda x, **k: x)
    monkeypatch.setattr(R, "_limit", lambda x, **k: x)
    monkeypatch.setattr(R, "_balance", lambda score, buses: None)  # this measures the instruments, not the mix
    for ins in ("electric_piano", "synth_pad"):
        doc = {"format": "salieri-score/0.1", "title": "x", "tempo": 60, "meter": "4/4", "key": "A major",
               "parts": [{"id": "ref", "instrument": "piano"}, {"id": "t", "instrument": ins}],
               "sections": [{"id": "a", "bars": 4, "notes": [
                   {"at": "1:1", "part": "ref", "pitch": "A4", "dur": "1/2", "dyn": "mf"},
                   {"at": "3:1", "part": "t", "pitch": "A4", "dur": "1/2", "dyn": "mf"}]}], "form": ["a"]}
        _, score, _ = check(doc)
        y = R.render(performed(score)).mean(axis=1)
        rms = lambda a, b: np.sqrt(np.mean(y[int(a * R.SR):int(b * R.SR)] ** 2))
        assert abs(20 * np.log10(rms(8, 10) / rms(0, 2))) < 3, ins


def _doc(parts, notes, bars=4):
    return {"format": "salieri-score/0.1", "title": "x", "tempo": 80, "meter": "4/4", "key": "D major",
            "parts": parts, "sections": [{"id": "a", "bars": bars, "notes": notes}], "form": ["a"]}


@_needs_piano
def test_melody_stays_above_the_comping():
    """Requirement: every part audible, and the comping pretty much never louder than the melody."""
    import numpy as np
    import salieri.render as R
    from salieri.api.scoredoc import check
    from salieri.music.score import performed
    mel = [{"at": f"{b}:{q}", "part": "tune", "pitch": p, "dur": "1/4", "dyn": "p"}
           for b in range(1, 5) for q, p in zip((1, 2, 3, 4), ("A4", "B4", "D5", "E5"))]
    comp = [{"at": f"{b}:1", "part": "keys", "pitch": p, "dur": "1", "dyn": "f"}
            for b in range(1, 5) for p in ("D3", "F#3", "A3", "C#4")]
    bass = [{"at": f"{b}:1", "part": "bass", "pitch": "D2", "dur": "1", "dyn": "f"} for b in range(1, 5)]
    doc = _doc([{"id": "tune", "instrument": "piano"}, {"id": "keys", "instrument": "electric_piano"},
                {"id": "bass", "instrument": "bass"}], mel + comp + bass)
    _, score, _ = check(doc)
    s = performed(score)
    assert R._roles(s) == {"tune": "melody", "keys": "comp", "bass": "bass"}
    levels = {}
    for pid in ("tune", "keys", "bass"):  # each part's level in the balanced mix, rendered alone at the same gains
        buses = {}
        orig = R._balance

        def grab(score, b, _orig=orig):
            _orig(score, b)
            buses.update(b)
        R._balance = grab
        try:
            R.render(s)
        finally:
            R._balance = orig
        levels = {k: R._active_db(v) for k, v in buses.items()}
    assert levels["keys"] <= levels["tune"] - 3.9 and levels["bass"] <= levels["tune"] - 1.9
    assert min(levels.values()) >= levels["tune"] - 14.1


def test_unnamed_melody_is_the_high_single_line():
    from salieri.api.scoredoc import check
    import salieri.render as R
    hi = [{"at": f"1:{q}", "part": "p1", "pitch": p, "dur": "1/4"} for q, p in zip((1, 2, 3, 4), ("E5", "D5", "C5", "B4"))]
    lo = [{"at": "1:1", "part": "p2", "pitch": p, "dur": "1"} for p in ("C3", "E3", "G3")]
    _, score, _ = check(_doc([{"id": "p1", "instrument": "piano"}, {"id": "p2", "instrument": "piano"}], hi + lo, 1))
    assert R._roles(score) == {"p1": "melody", "p2": "comp"}


def test_electric_piano_plays_the_nearest_rhodes_sample():
    import pytest
    import salieri.render as R
    from salieri.music.pitch import Pitch
    from salieri.music.score import Note
    if not R._jr_index():
        pytest.skip("jRhodes3d samples not installed")
    from fractions import Fraction
    n = Note(part="k", pitch=Pitch.parse("E4"), t=Fraction(0), d=Fraction(1), vel=2)
    path, shift = R._jr_sample(n)
    assert path.name == "A_065__F4_4.ogg" and shift == -1
    hi = Note(part="k", pitch=Pitch.parse("C6"), t=Fraction(0), d=Fraction(1), vel=3)
    path, shift = R._jr_sample(hi)  # no layer 3 up there: the set itself reuses layer 4
    assert path.name == "A_086__D6_4.ogg" and shift == -2


def test_pad_chord_renders_quickly():
    """The additive pad took ~17 s for 32 s of four-note chords; time to first sound matters."""
    import time
    import salieri.render as R
    R._pad.cache_clear()
    t0 = time.time()
    for m in (48, 55, 64, 71):
        for side in (-1, 1):
            R._pad(m, 2, 8.0, 0.9, 2.5, side)
    assert time.time() - t0 < 2.0
