from fractions import Fraction

import mido
import io

from salieri.music.pitch import Pitch, chord_pitch_classes, resolve_tuning
from salieri.music.score import canonicalize
from salieri.music.midi import to_midi_bytes


def test_pitch_midi_and_spelling():
    assert Pitch.parse("C4").midi == 60
    assert Pitch.parse("A4").midi == 69
    assert Pitch.parse("Cb4").midi == 59  # octave follows the letter
    assert Pitch.parse("B#3").midi == 60
    assert Pitch.parse("F##2").midi == Pitch.parse("G2").midi
    assert str(Pitch.parse("Bb3")) == "Bb3"


def test_tunings():
    name, ps = resolve_tuning("facgce")
    assert name == "FACGCE" and [str(p) for p in ps] == ["F2", "A2", "C3", "G3", "C4", "E4"]
    assert [str(p) for p in resolve_tuning("open E")[1]] == ["E2", "B2", "E3", "G#3", "B3", "E4"]
    assert [str(p) for p in resolve_tuning(["D2", "A2", "D3", "G3", "A3", "D4"])[1]][0] == "D2"


def test_chord_symbols():
    pcs, bass, root = chord_pitch_classes("Fmaj7")
    assert pcs == {5, 9, 0, 4} and bass is None and root == 5
    pcs, bass, _ = chord_pitch_classes("C/G")
    assert pcs == {0, 4, 7} and bass == 7
    assert chord_pitch_classes("Am7b5")[0] == {9, 0, 3, 7}
    assert chord_pitch_classes("Gadd9")[0] == {7, 11, 2, 9}
    assert chord_pitch_classes("Bbm9")[0] == {10, 1, 5, 8, 0}
    assert chord_pitch_classes("C13#11")[0] == {0, 4, 7, 10, 2, 6, 9}
    assert chord_pitch_classes("nonsense") is None


def _gtr(events, tuning="FACGCE"):
    return {"tempo_bpm": 60, "meter": "4/4", "parts": [{"id": "g", "instrument": "steel_guitar", "tuning": tuning}],
            "events": events}


def test_open_facgce_shape_is_fmaj7_and_facts():
    score, rep = canonicalize(_gtr([{"part": "g", "t": 0, "d": 4, "shape": "000000", "chord": "Fmaj7"}]))
    assert not rep.errors
    assert [str(n.pitch) for n in sorted(score.notes, key=lambda n: n.pitch.midi)] == ["F2", "A2", "C3", "G3", "C4", "E4"]
    # G is a 9th, not in Fmaj7: reported as a fact, not an error
    assert any("sounds G not in Fmaj7" in f for f in rep.facts)
    assert all(n.is_open for n in score.notes)
    assert rep.facts[0].startswith("length: 4 beats = 1 bars")


def test_piano_comp_under_a_lead_sheet():
    from salieri.music.score import is_lead_sheet, with_piano_comp
    score, rep = canonicalize(_gtr([
        {"part": "g", "t": 0, "d": 4, "shape": "000000", "chord": "Fmaj7"},
        {"part": "g", "t": 4, "d": 4, "shape": "000000", "chord": "G7"}]))
    assert not rep.errors and score is not None and is_lead_sheet(score)
    comped = with_piano_comp(score)
    piano = [n for n in comped.notes if n.part == "piano_comp"]
    assert comped.parts["piano_comp"].instrument == "piano"
    # one strike per bar, at each chord change
    assert sorted({n.t for n in piano}) == [0, 4]
    bar1 = {n.pitch.pc for n in piano if n.t == 0}
    bar2 = {n.pitch.pc for n in piano if n.t == 4}
    assert bar1 == {5, 9, 0, 4} and bar2 == {7, 11, 2, 5}  # F A C E, then G B D F
    assert all(n.pitch.midi >= 48 for n in piano)
    # the original score is untouched, and a piano score gets no comp variant
    assert "piano_comp" not in score.parts
    plain, _ = canonicalize({"tempo_bpm": 60, "meter": "4/4",
                             "parts": [{"id": "p", "instrument": "piano"}],
                             "events": [{"part": "p", "t": 0, "d": 1, "notes": [{"p": "C4"}]}]})
    assert plain is not None and not is_lead_sheet(plain) and with_piano_comp(plain) is plain


def test_fret_pitch_mismatch_is_an_error():
    # string 3 in FACGCE is G3; fret 2 is A3, not B3
    _, rep = canonicalize(_gtr([{"part": "g", "t": 0, "d": 1, "notes": [{"s": 3, "f": 2, "p": "B3"}]}]))
    assert any("sounds A3, not B3" in e for e in rep.errors)
    _, rep = canonicalize(_gtr([{"part": "g", "t": 0, "d": 1, "notes": [{"s": 3, "f": 2, "p": "A3"}]}]))
    assert not rep.errors


def test_enharmonic_spelling_kept():
    score, rep = canonicalize(_gtr([{"part": "g", "t": 0, "d": 1, "notes": [{"s": 3, "f": 3, "p": "Bb3"}]}]))
    assert not rep.errors and str(score.notes[0].pitch) == "Bb3"


def test_two_notes_one_string_is_impossible():
    _, rep = canonicalize(_gtr([{"part": "g", "t": 0, "d": 1, "notes": [{"s": 2, "f": 0}, {"s": 2, "f": 3}]}]))
    assert any("at once" in e for e in rep.errors)


def test_span_reported_not_rejected():
    _, rep = canonicalize(_gtr([{"part": "g", "t": 0, "d": 1, "shape": "1 x x x x 9"}], tuning="E standard"))
    assert not rep.errors
    assert any("span 8" in f for f in rep.facts)


def test_bars_claim_checked_and_fractional_onsets():
    raw = _gtr([{"part": "g", "t": "0", "d": "3/2", "notes": [{"s": 1, "f": 0}]},
                {"part": "g", "t": "3/2", "d": "5/2", "notes": [{"s": 1, "f": 2}]}])
    raw["bars"] = 2
    score, rep = canonicalize(raw)
    assert score.length_beats == Fraction(4)
    assert any("notes span 1 bars" in e for e in rep.errors)


def test_piano_and_midi_roundtrip():
    raw = {"tempo_bpm": 90, "meter": "3/4", "parts": [{"id": "p", "instrument": "piano"}],
           "events": [{"part": "p", "t": 0, "d": 3, "notes": [{"p": "C3"}, {"p": "E4"}, {"p": "G4"}], "chord": "C"}]}
    score, rep = canonicalize(raw)
    assert not rep.errors
    mf = mido.MidiFile(file=io.BytesIO(to_midi_bytes(score)))
    ons = [m.note for t in mf.tracks for m in t if m.type == "note_on"]
    assert sorted(ons) == [48, 64, 67]


def test_pitch_only_guitar_note_gets_placed_and_reported():
    score, rep = canonicalize(_gtr([{"part": "g", "t": 0, "d": 1, "notes": [{"p": "C4"}]}]))
    assert not rep.errors
    assert score.notes[0].fret == 0 and score.notes[0].string == 2
    assert any("placed on string 2 fret 0" in f for f in rep.facts)


def test_chord_quality_spellings():
    # alternate spellings of the same quality give the same pitch classes; "maj" is never read as "m"
    same = {
        "Cmaj": {0, 4, 7}, "CM": {0, 4, 7}, "Cmaj6": {0, 4, 7, 9},
        "Cm9": {0, 3, 7, 10, 2}, "Cmin9": {0, 3, 7, 10, 2}, "C-9": {0, 3, 7, 10, 2},
        "Cmin11": {0, 3, 7, 10, 2, 5}, "C-11": {0, 3, 7, 10, 2, 5}, "Cmin13": {0, 3, 7, 10, 2, 9},
        "Cmaj9": {0, 4, 7, 11, 2}, "CM9": {0, 4, 7, 11, 2}, "CM13": {0, 4, 7, 11, 2, 9},
        "Cmin7b5": {0, 3, 6, 10}, "C-7b5": {0, 3, 6, 10}, "Cm7b5": {0, 3, 6, 10},
        "Cmmaj7": {0, 3, 7, 11}, "C-maj7": {0, 3, 7, 11}, "Cm(maj7)": {0, 3, 7, 11},
        "Cmin6": {0, 3, 7, 9}, "Cm6/9": {0, 3, 7, 9, 2}, "C6/9": {0, 4, 7, 9, 2},
        "Cmaj7#11": {0, 4, 7, 11, 6}, "C7b9": {0, 4, 7, 10, 1}, "Cdim7": {0, 3, 6, 9},
    }
    for sym, pcs in same.items():
        parsed = chord_pitch_classes(sym)
        assert parsed is not None, sym
        assert parsed[0] == pcs, sym


def test_chord_tone_names_follow_the_chord_spelling():
    from salieri.music.pitch import Pitch, chord_tone_names
    assert chord_tone_names("Bbmaj9", {10}) == ["Bb"]
    assert chord_tone_names("F7b9", {5, 6}) == ["F", "Gb"]
    assert chord_tone_names("Ebm7b5", {9}) == ["Bbb"]
    assert chord_tone_names("Bdim7", {8}) == ["Ab"]
    assert chord_tone_names("C7#9", {3}) == ["D#"]
    assert chord_tone_names("D/F#", {6}) == ["F#"]
    # not in the chord: the sounding note's own spelling, else the root's side
    assert chord_tone_names("Abmaj7", {1}, [Pitch.parse("C#4")]) == ["C#"]
    assert chord_tone_names("Abmaj7", {1}) == ["Db"]
