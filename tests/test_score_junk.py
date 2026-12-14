"""Whatever the model writes, canonicalize must return a report the model can act on, never raise."""
import copy
import itertools

import pytest

from salieri.music.score import canonicalize

VALID = {
    "tempo_bpm": 90, "meter": "4/4", "bars": 2,
    "parts": [{"id": "g", "instrument": "steel_guitar", "tuning": "standard", "capo": 0},
              {"id": "p", "instrument": "piano"}],
    "sections": [{"name": "A", "bars": 2}], "form": ["A"],
    "events": [
        {"part": "g", "sec": "A", "t": 0, "d": 4, "shape": "x 3 2 0 1 0", "chord": "C", "vel": 2, "strum": "down"},
        {"part": "g", "sec": "A", "t": 4, "d": 2, "notes": [{"s": 1, "f": 3, "p": "G4", "d": 1, "dt": 0, "vel": 3}]},
        {"part": "p", "sec": "A", "t": 6, "d": 2, "notes": [{"p": "C4"}, {"p": "E4", "dt": "1/2"}]},
    ],
}
JUNK = [None, "soft", -1, 0, 1e9, float("nan"), [], {}, "x", "1/0", "B", True]


def _leaves(obj, path=()):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _leaves(v, path + (k,))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _leaves(v, path + (i,))
    yield path


def _set(obj, path, value):
    obj = copy.deepcopy(obj)
    if not path:
        return value
    cur = obj
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    return obj


def test_valid_score_is_clean():
    score, rep = canonicalize(VALID)
    assert score is not None and not rep.errors, rep.errors


@pytest.mark.parametrize("path,value", list(itertools.product(list(_leaves(VALID)), JUNK)))
def test_junk_value_never_raises(path, value):
    score, rep = canonicalize(_set(VALID, path, value))
    assert isinstance(rep.errors, list) and isinstance(rep.facts, list)
    assert score is not None or rep.errors


@pytest.mark.parametrize("raw,needle", [
    ({"tempo_bpm": 0}, "tempo_bpm"),
    ({"meter": "4/0"}, "meter"),
    ({"meter": "7/6"}, "meter"),
    ({"parts": [{"id": "g", "instrument": "steel_guitar", "capo": "high"}]}, "capo"),
    ({"parts": [{"id": "g", "instrument": "steel_guitar", "capo": 30}]}, "capo"),
])
def test_bad_header_values_are_errors(raw, needle):
    base = {"parts": [{"id": "p", "instrument": "piano"}], "events": [{"part": "p", "notes": [{"p": "C4"}]}]}
    _, rep = canonicalize({**base, **raw})
    assert any(needle in e for e in rep.errors), rep.errors


def test_capo_null_means_no_capo():
    score, rep = canonicalize({"parts": [{"id": "g", "instrument": "steel_guitar", "capo": None}],
                               "events": [{"part": "g", "notes": [{"s": 1, "f": 0}]}]})
    assert not rep.errors and score.parts["g"].capo == 0


@pytest.mark.parametrize("event,needle", [
    ({"shape": "0 0 0 0 0 30"}, "out of range"),
    ({"shape": "0 0 0 0 0 -1"}, "out of range"),
    ({"vel": "soft", "notes": [{"s": 1, "f": 0}]}, "vel"),
    ({"notes": [{"s": 1, "f": 0, "vel": 7}]}, "vel"),
    ({"notes": [{"s": 1, "f": 0, "d": 0}]}, "d > 0"),
    ({"t": 0, "notes": [{"s": 1, "f": 0, "dt": -1}]}, "before beat 0"),
    ({"notes": [{"s": "B", "f": 0}]}, "unreadable"),
    ({"notes": [{"s": 1, "f": 0, "d": None}]}, "unreadable"),
    ({"notes": ["C4"]}, "must be an object"),
])
def test_bad_event_values_are_errors(event, needle):
    raw = {"parts": [{"id": "g", "instrument": "steel_guitar"}], "events": [{"part": "g", "t": 0, "d": 1, **event}]}
    _, rep = canonicalize(raw)
    assert any(needle in e for e in rep.errors), rep.errors


def test_note_pushed_past_its_section_is_an_error():
    raw = {"parts": [{"id": "p", "instrument": "piano"}], "sections": [{"name": "A", "bars": 1}, {"name": "B", "bars": 1}],
           "events": [{"part": "p", "sec": "A", "t": 3, "d": 1, "notes": [{"p": "C4", "dt": 2}]}]}
    _, rep = canonicalize(raw)
    assert any("past the end of section A" in e for e in rep.errors), rep.errors
