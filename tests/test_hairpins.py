"""Hairpins follow exact score time, including where there is no attack to carry a mark."""
from fractions import Fraction
import io
import json
from pathlib import Path
import shutil
import subprocess
from xml.etree import ElementTree

import mido
import numpy as np
import pytest

from salieri import render as audio, scores
from salieri.api.findings import errors
from salieri.api.scoredoc import check, check_text, from_score, to_text
from salieri.api.transform import apply
from salieri.music.midi import TPB, to_midi_bytes
from salieri.music.score import hairpin_controls, performed
from salieri.notation import DIV, musicxml, notation_svg
from salieri.views import grid, page_views, playback_map

SWELL = """salieri-score 0.1
tempo 120
meter 4/4
part keys synth_pad
form |: tune :| tag tune
section tune bars=2
tune 1:1 keys C4 2
tune 1:1 keys hairpin p mf 1
tune 2:1 keys hairpin mf p 1
section tag bars=1
tag 1:1 keys D4 1
"""


def read(text=SWELL):
    doc, score, findings = check_text(text)
    assert not errors(findings)
    return doc, score


def test_hairpin_roundtrip_repeats_and_visible_engraving():
    doc, score = read()
    assert read(to_text(doc))[0] == doc
    assert check(from_score(score))[0]["sections"] == doc["sections"]
    stored, report = scores.load(json.loads(json.dumps(doc)))
    assert not report.errors
    assert any("crescendo p to mf" in f and "diminuendo mf to p" in f for f in report.facts)
    assert "p<mf" in grid(stored) and "mf>p" in grid(stored)
    # Two passes share the same written hairpins. A later return prints them again.
    xml = ElementTree.fromstring(musicxml(stored))
    assert [w.get("type") for w in xml.iter("wedge")] == ["crescendo", "stop", "diminuendo", "stop"] * 2
    assert [d[0].tag for d in xml.iter("dynamics")] == ["p", "mf", "p"] * 2
    for width in (1000, 2400):
        svg = "".join(notation_svg(stored, width))
        assert svg.count('class="hairpin"') == 4 and svg.count('class="dynam"') == 6
    heard = performed(stored)
    assert [(h.t, h.end) for h in heard.hairpins] == [(0, 4), (4, 8), (8, 12), (12, 16), (20, 24), (24, 28)]
    assert playback_map(stored)["duration"] == 14
    assert heard.notes[2].sounding_dyn == "p"  # tag inherits the target even with no attack at that endpoint


def test_sustained_note_ramps_in_real_mix_and_midi_on_every_visit():
    _, written = read()
    heard = performed(written)
    assert len(heard.notes) == 4  # no retriggers to fake an envelope
    dry = "\n".join(line for line in SWELL.splitlines() if "hairpin" not in line)
    plain = audio.render(performed(read(dry)[1]))
    ramped = audio.render(heard)

    def db(samples, t):
        window = samples[round(t * audio.SR):round((t + .25) * audio.SR)]
        return 10 * np.log10(np.mean(window ** 2))

    # Compare the same synth waveform to cancel its own attack, release and beating.
    for start in (0, 4, 10):
        delta = [db(ramped, t) - db(plain, t) for t in np.arange(start + .25, start + 4, .5)]
        assert np.all(np.diff(delta[:4]) > 0) and np.all(np.diff(delta[4:]) < 0)
        assert delta[3] - delta[0] > 3 and delta[4] - delta[-1] > 1.8

    track = mido.MidiFile(file=io.BytesIO(to_midi_bytes(heard))).tracks[1]
    tick, expression = 0, {}
    for event in track:
        tick += event.time
        if event.type == "control_change" and event.control == 11:
            expression[tick] = event.value
    for beat in (0, 8, 20):
        assert [expression[(beat + i) * TPB] for i in (0, 4, 8)] == [50, 75, 50]
        assert any(50 < v < 75 for t, v in expression.items() if beat * TPB < t < (beat + 4) * TPB)


def test_partial_beat_hairpin_uses_meter_and_does_not_change_other_parts():
    text = """salieri-score 0.1
tempo 120
meter 6/8
part keys synth_pad
part bass bass
section a bars=2
a 1:1 keys C4 3/2 p
a 1:1 bass E2 3/4 f
a 1:2+1/2 keys hairpin p mf 3/4
a 2:4 keys hairpin mf p 1/4
"""
    doc, score = read(text)
    controls = hairpin_controls(score)
    assert set(controls) == {"keys"}
    assert [(h.t, h.end) for h in score.hairpins] == [(Fraction(3, 4), Fraction(15, 4)), (Fraction(9, 2), Fraction(11, 2))]
    xml = ElementTree.fromstring(musicxml(score))
    offsets = [int(d.findtext("offset")) for d in xml.iter("direction") if d.find("direction-type/wedge") is not None]
    assert offsets == [DIV * 3 // 4, DIV * 3 // 4, DIV * 3 // 2, DIV * 5 // 2]
    bus = np.ones((3 * audio.SR, 2), dtype=np.float32)
    audio._apply_expression(bus, controls["keys"], .5)
    # 6/8 beat 2+1/2 is 0.375 s. A 3/4 whole-note hairpin takes 1.5 s here.
    assert bus[0, 0] == bus[round(.375 * audio.SR), 0] == .5
    assert bus[round(1.125 * audio.SR), 0] == pytest.approx(np.sqrt(.5))
    assert bus[round(1.875 * audio.SR), 0] == bus[2 * audio.SR, 0] == 1
    assert bus[-1, 0] == .5
    shifted = apply(doc, "insert_bars", section="a", at_bar=1, count=1)
    assert shifted["sections"][0]["hairpins"][0]["at"] == "2:2+1/2"


def test_classic_hairpin_on_repeated_notes_and_section_reset():
    raw = {"tempo_bpm": 120, "parts": [{"id": "k", "instrument": "synth_pad"}],
           "sections": [{"name": "a", "bars": 1}, {"name": "b", "bars": 1}], "form": ["a", "a", "b"],
           "events": [{"part": "k", "sec": "a", "t": i, "d": 1, "notes": [{"p": "C4"}]} for i in range(4)]
           + [{"part": "k", "sec": "b", "t": 0, "d": 4, "notes": [{"p": "D4"}]}],
           "hairpins": [{"part": "k", "sec": "a", "t": 0, "d": 4, "from": "p", "to": "mf"}]}
    source, report = scores.load(raw)
    assert not report.errors
    assert read(scores.as_text(raw))[1].hairpins == source.hairpins
    heard = performed(source)
    assert [n.sounding_dyn for n in heard.notes] == ["p"] * 8 + ["mf"]
    bus = np.ones((6 * audio.SR, 2), dtype=np.float32)
    audio._apply_expression(bus, hairpin_controls(heard)["k"], .5)
    np.testing.assert_array_equal(bus[:2 * audio.SR], bus[2 * audio.SR:4 * audio.SR])
    assert np.all(np.diff(bus[:2 * audio.SR, 0]) > 0)
    assert np.all(bus[4 * audio.SR:] == 1)
    raw["hairpins"][0]["d"] = 5
    assert scores.load(raw)[1].errors


@pytest.mark.parametrize("change", ["p p 1", "p louder 1", "p f 0", "p mf 3", "p mf 3/2", "p f 1"])
def test_bad_or_conflicting_spans_are_rejected(change):
    assert errors(check_text(SWELL.replace("p mf 1", change))[2])


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_tab_hairpin_continues_over_line_break():
    _, score = read(SWELL.replace("synth_pad", "nylon_guitar").replace("C4", "s1f0").replace("D4", "s1f2")
                    .replace("p mf 1", "p mf 2").replace("tune 2:1 keys hairpin mf p 1", ""))
    tab = page_views(score)["tab"]
    bars = tab["sections"][0]["bars"]
    assert [b["parts"]["keys"]["hairpins"] for b in bars] == [[[0, 4, 0, .5]], [[0, 4, .5, 1]]]
    js = "const {renderTab}=require('./tab.js'); console.log(renderTab(JSON.parse(require('fs').readFileSync(0)), 300));"
    svg = subprocess.run(["node", "-e", js], cwd=Path(__file__).parents[1] / "salieri/web",
                         input=json.dumps(tab), text=True, capture_output=True, check=True).stdout
    assert svg.count('class="hairpin"') == 4 and "NaN" not in svg


def test_soundfont_bus_changes_during_a_single_held_note(monkeypatch):
    raw = {"tempo_bpm": 60, "parts": [{"id": "v", "instrument": "violin"}],
           "events": [{"part": "v", "t": 0, "d": 4, "dyn": "p", "notes": [{"p": "C4"}]}],
           "hairpins": [{"part": "v", "t": 0, "d": 2, "from": "p", "to": "f"},
                        {"part": "v", "t": 2, "d": 2, "from": "f", "to": "p"}]}
    score, report = scores.load(raw)
    assert not report.errors
    assert [d[0].tag for d in ElementTree.fromstring(musicxml(score)).iter("dynamics")] == ["p", "f", "p"]

    def constant_tone(bank, parts, sr, spb):
        (_, notes, bus), = parts
        assert len(notes) == 1 and notes[0].sounding_dyn is None
        bus[:4 * sr] = .1 * np.sin(np.arange(4 * sr)[:, None] * (2 * np.pi * 440 / sr))

    monkeypatch.setattr(audio.soundfont, "render_parts", constant_tone)
    out = audio.render(score)
    rms = [np.sqrt(np.mean(window ** 2)) for window in np.split(out[:4 * audio.SR], 8)]
    assert np.all(np.diff(rms[:4]) > 0) and np.all(np.diff(rms[4:]) < 0)
