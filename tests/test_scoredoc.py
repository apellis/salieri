"""salieri-score/0.1: every invariant is enforced with its code, text and JSON round-trip exactly, form expands."""
import copy

import pytest

from salieri.api.findings import INVARIANTS, errors
from salieri.api.scoredoc import (
    check,
    check_text,
    expand_form,
    from_score,
    parse_text,
    to_text,
)
from salieri.music.score import canonicalize

DOC = {
    "format": "salieri-score/0.1", "title": "Morning Song", "tempo": 92, "meter": "4/4", "key": "G major",
    "parts": [{"id": "gtr", "instrument": "steel_guitar", "tuning": "standard"},
              {"id": "bass", "instrument": "bass"}, {"id": "keys", "instrument": "piano", "name": "Piano"}],
    "sections": [
        {"id": "verse", "name": "Verse", "bars": 2, "chords": [{"at": "1:1", "symbol": "G"}],
         "notes": [{"at": "1:1", "part": "gtr", "string": 3, "fret": 0, "pitch": "G3", "dur": "1/4", "dyn": "mf",
                    "let_ring": True},
                   {"at": "1:1+1/2", "part": "gtr", "string": 2, "fret": 1, "pitch": "C4", "dur": "1/8",
                    "hammer": True},
                   {"at": "1:1", "part": "bass", "pitch": "G1", "dur": "1/2"},
                   {"at": "2:3", "part": "keys", "pitch": "B4", "dur": "1/2"}]},
        {"id": "chorus", "bars": 1, "notes": [{"at": "1:1", "part": "keys", "pitch": "C5", "dur": "1"}]},
        {"id": "turn", "bars": 1}, {"id": "bridge", "bars": 1}],
    "form": ["verse", {"repeat": ["chorus"], "endings": [["turn"], ["bridge"]]}],
}


def codes(doc):
    _, _, f = check(doc)
    return {x.code for x in errors(f)}


def mutate(fn):
    d = copy.deepcopy(DOC)
    fn(d)
    return codes(d)


def test_valid_doc_has_no_errors_and_fills_in_frets():
    out, score, f = check(DOC)
    assert not errors(f), [x.as_dict() for x in errors(f)]
    bass = next(n for n in out["sections"][0]["notes"] if n["part"] == "bass")
    assert (bass["string"], bass["fret"]) == (4, 3)
    assert any(x.code == "F_PLACED" for x in f) and any(x.code == "F_NOT_RENDERED" for x in f)
    assert score.form == ["verse", "chorus", "turn", "chorus", "bridge"]
    assert [round(float(n.t), 3) for n in score.notes][:3] == [0, 0, 0.5]


def test_text_round_trip_is_exact():
    out, _, _ = check(DOC)
    text = to_text(out)
    assert "verse 1:1 gtr s3f0 G3 1/4 mf let_ring" in text
    assert "form verse |: chorus :| [1 turn] [2 bridge]" in text
    doc2, f = parse_text(text)
    assert not f
    out2, _, _ = check(doc2)
    assert out2 == out and to_text(out2) == text


@pytest.mark.parametrize("fn,code", [
    (lambda d: d.update(colour="red"), "INV_PARSE"),
    (lambda d: d["sections"][0]["notes"][0].update(sparkle=True), "INV_PARSE"),
    (lambda d: d["sections"][1].update(id="verse"), "INV_IDS"),
    (lambda d: d["parts"][0].update(id="Gtr"), "INV_IDS"),
    (lambda d: d["sections"][1].update(id="segno"), "INV_IDS"),
    (lambda d: d["sections"][0]["notes"][0].update(part="sax"), "INV_REFS"),
    (lambda d: d["parts"][0].update(instrument="banjo"), "INV_REFS"),
    (lambda d: d["form"].append("outro"), "INV_REFS"),
    (lambda d: d.update(tempo=500), "INV_METER"),
    (lambda d: d.update(meter="4/3"), "INV_METER"),
    (lambda d: d["sections"][0].update(meter="3/4"), "INV_METER"),
    (lambda d: d["sections"][0]["notes"][0].update(at="3:1"), "INV_POSITION"),
    (lambda d: d["sections"][0]["notes"][0].update(at="1:5"), "INV_POSITION"),
    (lambda d: d["sections"][0]["chords"].append({"at": "1:1", "symbol": "C"}), "INV_POSITION"),
    (lambda d: d["sections"][0]["notes"][0].update(dur="0"), "INV_DURATION"),
    (lambda d: d["sections"][1]["notes"][0].update(dur="2"), "INV_DURATION"),
    (lambda d: d["sections"][1]["notes"][0].update(pitch="C9"), "INV_PITCH"),
    (lambda d: d["sections"][1]["notes"].append({"at": "1:1", "part": "keys", "pitch": "C5", "dur": "1/4"}),
     "INV_PITCH"),
    (lambda d: d["sections"][0]["notes"][0].update(string=7), "INV_FRET"),
    (lambda d: d["sections"][0]["notes"][0].update(fret=30), "INV_FRET"),
    (lambda d: d["sections"][1]["notes"][0].update(string=1, fret=1), "INV_FRET"),
    (lambda d: d["sections"][0]["notes"][0].update(pitch="A3"), "INV_AGREE"),
    (lambda d: d["sections"][0]["notes"].append({"at": "1:1", "part": "gtr", "string": 3, "fret": 2, "dur": "1/4"}),
     "INV_STRING"),
    (lambda d: d.update(form=[{"repeat": []}]), "INV_FORM"),
    (lambda d: d.update(form=["verse", "ds_al_coda"]), "INV_FORM"),
    (lambda d: d.update(form=[{"repeat": ["verse", "segno"]}]), "INV_FORM"),
    (lambda d: d.update(form=[{"repeat": ["verse"], "times": 2, "endings": [["turn"], ["turn"], ["bridge"]]}]),
     "INV_FORM"),
    (lambda d: d["sections"].extend({"id": f"s{i}", "bars": 1} for i in range(70)), "INV_LIMITS"),
])
def test_each_invariant_has_its_code(fn, code):
    assert code in mutate(fn)


def test_every_invariant_is_documented():
    assert set(INVARIANTS) == {"INV_PARSE", "INV_IDS", "INV_REFS", "INV_METER", "INV_POSITION", "INV_DURATION",
                               "INV_PITCH", "INV_FRET", "INV_AGREE", "INV_STRING", "INV_FORM", "INV_LIMITS"}
    _, _, f = check({**DOC, "tempo": 999})
    d = errors(f)[0].as_dict()
    assert d["rule"] == INVARIANTS["INV_METER"] and d["severity"] == "error"


def test_refusal_hints_are_actionable():
    d = copy.deepcopy(DOC)
    d["sections"][0]["notes"][0]["pitch"] = "A3"
    _, _, f = check(d)
    e = next(x for x in f if x.code == "INV_AGREE")
    assert e.at == {"section": "verse", "bar": 1, "beat": "1", "part": "gtr"}
    assert "s3f2" in e.hint


def test_form_expansion():
    assert expand_form(["a", {"repeat": ["b"], "times": 3}, "c"]) == ["a", "b", "b", "b", "c"]
    assert expand_form(["a", "segno", "b", "to_coda", "c", "ds_al_coda", "coda", "d"]) == \
        ["a", "b", "c", "b", "d"]
    assert expand_form(["a", "b", "fine", "c", "dc_al_fine"]) == ["a", "b", "c", "a", "b"]
    assert expand_form(["segno", {"repeat": ["a"], "endings": [["x"], ["y"]]}, "ds_al_fine", "fine"]) == \
        ["a", "x", "a", "y", "a", "y"]


def test_text_errors_name_the_line():
    doc, f = parse_text("salieri-score 0.1\ntempo 90\npart p piano\nsection a bars=1\na 1:1 p C4 1/4 loud\n")
    assert f[0].code == "INV_PARSE" and f[0].at == {"line": 5} and "loud" in f[0].message
    _, _, f = check_text("tempo 90\n")
    assert f[0].code == "INV_PARSE"


def test_meter_beats_follow_the_denominator():
    d = {"tempo": 90, "meter": "6/8", "parts": [{"id": "p", "instrument": "piano"}],
         "sections": [{"id": "a", "bars": 1, "notes": [{"at": "1:4", "part": "p", "pitch": "C4", "dur": "3/8"}]}]}
    _, score, f = check(d)
    assert not errors(f) and score.notes[0].t == 1.5 and score.notes[0].d == 1.5


def test_from_older_scores():
    legacy = {"tempo_bpm": 90, "meter": "4/4",
              "parts": [{"id": "mel", "instrument": "piano"}, {"id": "gtr", "instrument": "steel_guitar"}],
              "sections": [{"name": "A", "bars": 2}, {"name": "B", "bars": 1, "label": "bridge"}],
              "form": ["A", "A", "B", "A"],
              "events": [{"part": "gtr", "sec": "A", "t": 0, "d": 4, "chord": "D", "shape": "x x 0 2 3 2"},
                         {"part": "mel", "sec": "B", "t": 2, "d": 2, "notes": [{"p": "E5"}]}]}
    score, rep = canonicalize(legacy)
    assert not rep.errors
    doc = from_score(score, "Old")
    out, s2, f = check(doc)
    assert not errors(f), [x.as_dict() for x in errors(f)]
    assert [x["id"] for x in out["sections"]] == ["a", "b"] and out["sections"][1]["name"] == "B bridge"
    assert s2.form == ["a", "a", "b", "a"] and len(s2.notes) == len(score.notes)


def test_reach_counts_held_notes_and_is_in_summary():
    text = ("salieri-score 0.1\ntempo 90\nmeter 4/4\nkey G\npart gtr steel_guitar tuning=standard\nform a\n\n"
            "section a bars=1\na 1:1 gtr s5f3 C3 1/2\na 1:1 gtr s1f8 C5 1/4\na 1:2 gtr s1f12 E5 1/4\n"
            "a 1:3 gtr s3f0 G3 1/2\n")
    _, sc, f = check_text(text)
    reach = [x for x in f if x.code == "F_REACH"]
    assert sc is not None and len(reach) == 1
    msg = reach[0].message
    assert "sounds C3-E5" in msg and "notes per string s1:2 s3:1 s5:1" in msg
    assert "frets used 3-12" in msg and "1 open-string note of 4" in msg
    assert "9 frets at a 1:2" in msg and "E5 s1f12 with C3 s5f3" in msg


def test_let_ring_open_string_through_chord_change_is_reported():
    d = copy.deepcopy(DOC)
    d["sections"][0]["chords"].append({"at": "2:1", "symbol": "C"})
    _, score, f = check(d)
    warn = [x for x in f if x.code == "W_RINGS_ON"]
    assert len(warn) == 1 and "open G3" in warn[0].message and "C at verse 2:1" in warn[0].message
    assert not [x for x in errors(f) if x.code == "W_RINGS_ON"]
    # without let_ring a fretted-instrument note sounds for its written duration and nothing is reported
    d["sections"][0]["notes"][0].pop("let_ring")
    _, score, f = check(d)
    assert not [x for x in f if x.code == "W_RINGS_ON"]
    assert next(n for n in score.notes if n.part == "gtr").ring is False
