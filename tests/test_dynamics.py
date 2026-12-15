"""Explicit dynamics from a written draft to the displayed score and the rendered samples."""
import importlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
from xml.etree import ElementTree

import mido
import numpy as np
import pytest

from salieri import render as audio, scores
from salieri.api.findings import errors
from salieri.api.scoredoc import check, check_text, from_score, to_text
from salieri.api.server import check_score
from salieri.api.workspace import Workspace
from salieri.music.midi import note_velocity, to_midi_bytes
from salieri.music.score import DYNAMICS, canonicalize, performed
from salieri.notation import DIV, musicxml, notation_svg
from salieri.views import grid, page_views
from tests import test_agent_composer as agent

ARC = """salieri-score 0.1
tempo 120
meter 4/4
part keys synth_pad
section tune bars=3
tune 1:1 keys C4 1 p
tune 2:1 keys C4 1 mf
tune 3:1 keys C4 1 p
"""


def _velocities(data):
    return [msg.velocity for track in mido.MidiFile(file=io.BytesIO(data)).tracks for msg in track
            if msg.type == "note_on"]


def _assert_arc(samples):
    # Same pitch, duration and instrument. Measure the body of each note after mixing and mastering.
    def level(t):
        body = samples[int((t + .7) * audio.SR):int((t + 1.7) * audio.SR)]
        return 20 * np.log10(np.sqrt(np.mean(body ** 2)))
    soft, middle, back = map(level, (0, 2, 4))
    assert middle > max(soft, back) + 3
    assert abs(soft - back) < 2


def test_saved_candidate_to_audio_midi_and_engraving(monkeypatch, tmp_path):
    # Script only the model's draft and intercept the final MP3 encoder. Use the real workspace,
    # agent submission, proposal store, synth, mix, MIDI and notation pipeline.
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import salieri.app as app
    importlib.reload(app)
    monkeypatch.setattr(agent, "DRAFT", ARC)
    ws = Workspace(tmp_path / "workspace.db")
    pid = ws.create_piece("Arc", None)["piece"]
    runner = agent.ScriptedRunner(ws, pid, "t1")
    result = agent.compose_agent("ctx", "p–mf–p", agent.TIER, "", ws, pid, "t1", {}, runner=runner)
    assert "F_DYNAMICS" in runner.spec.system
    samples = []

    def capture(data, stem):
        samples.append(data)
        stem.parent.mkdir(parents=True, exist_ok=True)
        return stem.with_suffix(".mp3")

    monkeypatch.setattr(app, "encode", capture)
    sid = app.store.new_session(app.USER)["id"]
    mid = app.store.add_message(sid, "assistant", "Arc")
    cid = app._make_proposal(sid, mid, "A", result.candidates[0])
    proposal = app.store.proposal(cid)
    assert [n.get("dyn") for n in proposal["score"]["sections"][0]["notes"]] == ["p", "mf", "p"]
    assert not proposal["report"]["errors"]
    _assert_arc(samples[0])
    assert _velocities((app.MEDIA / proposal["midi"]).read_bytes()) == [50, 75, 50]
    svg = app.proposal_notation(cid).body.decode()
    assert svg.count('class="dynam"') == 3
    boxes = json.loads(app.proposal_notation(cid, boxes=True).body)
    assert len(boxes) == 3 and all(boxes)


def test_changes_at_beats_chords_and_repeats():
    doc, score, findings = check_text("""salieri-score 0.1
tempo 100
meter 4/4
part keys piano
part bass bass
form |: a :| b a
section a bars=1
a 1:1 keys E4 1/4
a 1:1 keys C4 1/4 p
a 1:1 keys G4 1/4 p
a 1:1 bass E2 1
a 1:2 keys C4 1/4 p
a 1:3 keys C4 1/4 mf
a 1:4 keys C4 1/4 p
section b bars=1
b 1:1 keys C4 1
""")
    assert not errors(findings)
    assert check_text(to_text(doc))[0] == doc
    # Canonicalize both sides: the draft sorts simultaneous pitches, the internal score keeps input order.
    saved, restored, findings = check(from_score(score))
    assert not errors(findings)
    assert saved["sections"] == doc["sections"]
    assert restored.form == score.form == ["a", "a", "b", "a"]
    summary = check_score(score=doc).structured_content["facts"]
    fact = next(f for f in summary if f["code"] == "F_DYNAMICS")
    assert "a 1:1 keys p, a 1:3 keys mf, a 1:4 keys p" in fact["message"]
    heard = performed(score)
    arc = [50] * 4 + [75, 50]
    assert [note_velocity(n) for n in heard.notes if n.part == "keys"] == arc * 2 + [50] + arc
    assert all(n.sounding_dyn is None for n in heard.notes if n.part == "bass")
    root = ElementTree.fromstring(musicxml(score, all_parts=True))
    marks = [(d.find("direction-type/dynamics")[0].tag, int(d.findtext("offset")))
             for d in root.iter("direction") if d.find("direction-type/dynamics") is not None]
    assert marks == [("p", 0), ("mf", DIV * 2), ("p", DIV * 3)] * 2
    assert notation_svg(score)[0].count('class="dynam"') == 6
    rows = [row for row in grid(score).splitlines() if row.startswith("dyn")]
    assert len(rows) == 1 and rows[0].split("|")[1].split() == ["p", "mf", "p"]


def test_unmarked_section_follows_play_order_without_writing_inherited_marks():
    # The very same bar first plays unmarked, then after p (twice), then after mf, then after p.
    doc, score, findings = check_text("""salieri-score 0.1
tempo 120
meter 4/4
part keys synth_pad
form b a |: b :| c b a b
section a bars=1
a 1:1 keys C4 1 p
section b bars=1
b 1:1 keys C4 1
section c bars=1
c 1:1 keys C4 1 mf
""")
    assert not errors(findings)
    heard = performed(score)
    levels = [None, "p", "p", "p", "mf", "mf", "p", "p"]
    assert [n.sounding_dyn for n in heard.notes] == levels
    assert _velocities(to_midi_bytes(heard)) == [75, 50, 50, 50, 75, 75, 50, 50]
    assert "dyn" not in from_score(score)["sections"][1]["notes"][0]
    assert check_text(to_text(doc))[0] == doc
    measures = ElementTree.fromstring(musicxml(score)).findall("./part/measure")
    assert [[d[0].tag for d in m.iter("dynamics")] for m in measures] == [[], ["p"], [], ["mf"], [], ["p"], []]
    # Compare the actual mix against the same eight bars with every sounding level explicitly written.
    expanded = ARC.split("section")[0] + "section tune bars=8\n" + "".join(
        f"tune {i}:1 keys C4 1 {level or ''}\n" for i, level in enumerate(levels, 1))
    reference = performed(check_text(expanded)[1])
    np.testing.assert_array_equal(audio.render(heard), audio.render(reference))


def test_late_mark_carries_back_to_start_on_second_pass():
    draft = ARC.replace("section tune", "form |: tune :|\nsection tune").replace("C4 1 p", "C4 1", 1)
    _, score, findings = check_text(draft)
    assert not errors(findings)
    assert _velocities(to_midi_bytes(performed(score))) == [75, 75, 50, 50, 75, 50]
    assert notation_svg(score)[0].count('class="dynam"') == 2


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_fretted_tab():
    draft = ARC.replace("synth_pad", "nylon_guitar").replace("C4", "s1f0")
    draft = draft.replace("section tune", "form |: tune :| rest tune\nsection tune") + "section rest bars=1\n"
    _, score, findings = check_text(draft)
    assert not errors(findings)
    tab = page_views(score)["tab"]
    script = "const {renderTab}=require('./tab.js'); console.log(renderTab(JSON.parse(require('fs').readFileSync(0)), 800));"
    result = subprocess.run(["node", "-e", script], cwd=Path(__file__).parents[1] / "salieri/web",
                            input=json.dumps(tab), capture_output=True, text=True, check=True)
    assert [s["times"] for s in tab["sections"]] == [2, 1, 1]
    assert re.findall(r'class="dynamic"[^>]*>([^<]+)</text>', result.stdout) == ["p", "mf", "p"] * 2


def test_single_layer_audio(monkeypatch):
    draft = ARC.replace("synth_pad", "nylon_guitar").replace("C4", "s1f0")
    _, score, findings = check_text(draft)
    assert not errors(findings)
    # Give every attack exactly the same sample. A layer selection alone cannot produce this arc.
    sample = .1 * np.sin(np.arange(3 * audio.SR) * (2 * np.pi * 330 / audio.SR)).astype(np.float32)
    monkeypatch.setattr(audio, "_guitar_sample", lambda *args: ("one-layer", 0))
    monkeypatch.setattr(audio, "_shifted", lambda *args: sample)
    _assert_arc(audio.render(performed(score)))


def test_legacy_velocities_stay_unmarked_including_after_draft_conversion():
    old = {"tempo_bpm": 120, "meter": "4/4", "parts": [{"id": "k", "instrument": "synth_pad"}],
           "events": [{"part": "k", "t": i * 4, "d": 4, "notes": [{"p": "C4"}], **v}
                      for i, v in enumerate([{"vel": 1}, {}, {"vel": 3}])]}
    first, report = canonicalize(old)
    assert not report.errors
    draft = scores.as_text(old)
    doc, migrated, findings = check_text(draft)
    assert not errors(findings) and not any(f.code == "F_DYNAMICS" for f in findings)
    assert all("dyn" not in n for n in doc["sections"][0]["notes"])
    for score in (first, migrated):
        assert all(n.dyn is n.sounding_dyn is None for n in score.notes)
        assert "<dynamics>" not in musicxml(score)
        assert 'class="dynam"' not in notation_svg(score)[0]
        assert "dyn" not in grid(score)
        assert _velocities(to_midi_bytes(score)) == [50, 75, 105]
    np.testing.assert_array_equal(audio.render(first), audio.render(performed(migrated)))


def test_classic_event_and_note_dynamics_and_invalid_values():
    old = {"parts": [{"id": "g", "instrument": "steel_guitar"}],
           "events": [{"part": "g", "t": 0, "d": 1, "shape": "x x x x 1 0", "dyn": "p"},
                      {"part": "g", "t": 1, "d": 1, "notes": [{"s": 1, "f": 1}]},
                      {"part": "g", "t": 2, "d": 1, "notes": [{"s": 1, "f": 1, "dyn": "mf"}]}]}
    score, report = canonicalize(old)
    assert not report.errors
    assert [n.dyn for n in score.notes] == ["p", "p", None, "mf"]
    assert [n.sounding_dyn for n in score.notes] == ["p", "p", "p", "mf"]
    doc = from_score(score)
    for invalid in ("<script>", [], 5):
        doc["sections"][0]["notes"][0]["dyn"] = invalid
        assert errors(check(doc)[2])
        old["events"][0]["dyn"] = invalid
        assert canonicalize(old)[1].errors


def test_all_eight_dynamics_survive_text_and_have_distinct_velocities():
    doc = check_text(ARC)[0]
    doc["sections"][0]["notes"] = [{"at": f"{i // 4 + 1}:{i % 4 + 1}", "part": "keys",
                                   "pitch": "C4", "dur": "1/4", "dyn": mark}
                                  for i, mark in enumerate(DYNAMICS)]
    _, score, findings = check_text(to_text(doc))
    assert not errors(findings)
    assert [n.dyn for n in score.notes] == list(DYNAMICS)
    velocities = _velocities(to_midi_bytes(score))
    assert len(velocities) == 8 and velocities == sorted(set(velocities))
