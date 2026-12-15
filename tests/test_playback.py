"""The playhead belongs to the audio on one card, even when the same section or piece comes back."""
import importlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from salieri.music.score import canonicalize
from salieri.notation import measure_boxes, notation_svg
from salieri.views import page_views, playback_map
from tests.test_autoplay import CHROME, WEB
from tests.test_form import SONG


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_media_time_to_printed_bar():
    # 6/8 at 120 has 1.5-second bars. A half-bar pickup recurs, including a consecutive repeat.
    raw = {"tempo_bpm": 120, "meter": "6/8", "parts": [{"id": "p", "instrument": "piano"}],
           "sections": [{"name": "main", "bars": 2}, {"name": "up", "bars": "1/2"}],
           "form": ["up", "main", "main", "up"],
           "events": [{"part": "p", "sec": s, "t": 0, "d": 1, "notes": [{"p": "C4"}]} for s in ("up", "main")]}
    score, report = canonicalize(raw)
    assert not report.errors
    flat, _ = canonicalize({"tempo_bpm": 60, "meter": "3/4", "parts": raw["parts"],
                            "events": [{"part": "p", "t": 0, "d": 4, "notes": [{"p": "C4"}]}]})
    cases = [(playback_map(score), [-1, 0, .749, .75, 2.25, 3.75, 5.25, 6.75, 7.5, 8]),
             (playback_map(flat), [0, 2.99, 3, 3.99, 4])]
    script = """
    const {barAt} = require('./playback.js');
    const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
    console.log(JSON.stringify(cases.map(([map, times]) => times.map(t => {
      const pos = barAt(map, t);
      return pos && [pos.bar, pos.chart];
    }))));
    """
    result = subprocess.run(["node", "-e", script], cwd=WEB, input=json.dumps(cases), capture_output=True,
                            text=True, check=True)
    assert json.loads(result.stdout) == [
        [None, [0, 2], [0, 2], [1, 0], [2, 1], [1, 0], [2, 1], [3, 2], None, None],
        [[0, 0], [0, 0], [1, 1], [1, 1], None]]


def test_engraved_box_positions_and_stacked_pages():
    score = canonicalize(SONG)[0]
    narrow = notation_svg(score, 1000)
    boxes = measure_boxes(narrow)
    assert len(boxes) == 5  # A twice between repeat signs, B, then A written again
    assert all(0 <= x < x + w <= 1 and 0 <= y < y + h <= 1 for x, y, w, h in boxes)
    x, y, w, h = boxes[0]
    assert boxes[1][0] == pytest.approx(x + w)
    assert boxes[-1][1] > y + h
    stacked = measure_boxes(narrow * 2)
    assert stacked[0] == pytest.approx([x, y / 2, w, h / 2])
    assert stacked[5] == pytest.approx([x, .5 + y / 2, w, h / 2])


def test_proposal_score_and_geometry_match(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import salieri.app as mod
    client = TestClient(importlib.reload(mod).app)
    sid = mod.store.new_session(mod.USER)["id"]
    mid = mod.store.add_message(sid, "assistant", "Two takes")
    for tempo in (120, 60):
        cid = mod.store.add_proposal(sid, mid, "A", "Title", "Idea", dict(SONG, tempo_bpm=tempo), {}, "a.mp3", None)
        report = client.get(f"/api/sessions/{sid}").json()["proposals"][cid]["report"]
        assert report["playback"]["duration"] == 28 * 60 / tempo
        path = f"/api/proposals/{cid}/notation.svg?w=1600"
        assert client.get(path).headers["content-type"] == "image/svg+xml"
        boxes = client.get(path + "&boxes=true").json()
        assert len(boxes) == sum(len(s["bars"]) for s in report["tab"]["sections"])
        assert all(len(box) == 4 for box in boxes)
    assert client.get("/api/proposals/missing/notation.svg?boxes=true").status_code == 404
    assert 'src="playback.js?v=' in client.get("/").text
    assert client.get("/playback.js").is_success


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="Chrome or Chromium not installed")
def test_marker_follows_one_player_in_browser(tmp_path):
    # Real page, layout and event listeners. Drive the media clock explicitly without playing any sound.
    for script in WEB.glob("*.js"):
        shutil.copy(script, tmp_path)
    score = canonicalize(dict(SONG, tempo_bpm=120))[0]
    report = page_views(score)
    setup = """
    const report = REPORT;
    const boxes = BOXES;
    const slower = SLOWER;
    window.fetch = async path => {
      if (path.includes('boxes=true')) return {ok:true, json: async () => boxes};
      if (path === 'api/sessions/current') return new Promise(() => {});
      return Response.json({});
    };
    """.replace("REPORT", json.dumps(report)).replace("BOXES", json.dumps(measure_boxes(notation_svg(score, 1000))))
    setup = setup.replace("SLOWER", json.dumps(playback_map(canonicalize(dict(SONG, tempo_bpm=60))[0])))
    exercise = """
    window.onload = async () => {
      const a = {id:'a', label:'A', audio:'a.mp3', report};
      const b = {id:'b', label:'B', audio:'b.mp3', report:structuredClone(report)};
      b.report.playback = slower;
      b.report.tab = b.report.notation = null; // exercise the text-grid fallback
      lastSession = {proposals:{a,b}};
      $('#log').innerHTML = candHTML(a) + candHTML(b);
      const first = $('#cand-a audio'), second = $('#cand-b audio');
      for (const el of [first,second]) {
        el.removeAttribute('src');
        for (const [prop,value] of Object.entries({paused:true, ended:false, currentTime:0, duration:17}))
          Object.defineProperty(el, prop, {value, writable:true});
        el.pause = () => { el.paused = true; };
      }
      let scrolls = 0, frame;
      window.requestAnimationFrame = callback => { frame = callback; return 1; };
      Element.prototype.scrollIntoView = () => scrolls++;
      const emit = (el, name, time) => {
        el.currentTime = time;
        if (name === 'play') el.paused = false;
        if (name === 'pause') el.paused = true;
        el.dispatchEvent(new Event(name));
      };
      const states = [];
      function record() {
        const tab = $('#cand-a .tab .sounding');
        const chart = $('.chart .sounding');
        const grid = $('#cand-b .grid .sounding');
        states.push([tab?.dataset.bar, chart?.dataset.chartBar, grid?.dataset.bar]);
      }
      layoutGrids();
      record();
      emit(first,'play',0); record();
      first.playbackRate = 0.5;
      first.currentTime = 2; frame(); record(); // no timeupdate yet
      emit(first,'pause',2.1); record();
      emit(first,'seeking',10.2); record();
      layoutGrids(); record();
      await new Promise(r => setTimeout(r, 0));
      const mark = $('#cand-a .bar-mark.sounding');
      const correctBox = mark && Math.abs(parseFloat(mark.style.left)/100 - boxes[3][0]) < .0001;
      emit(first,'play',10.2);
      first.loop = true;
      emit(first,'timeupdate',14.1); record(); // reverb tail
      emit(first,'seeked',0); record();
      emit(second,'play',2.5); record();
      emit(first,'pause',0); record(); // late event from old player
      emit(second,'timeupdate',4.1); record();
      second.ended = true;
      emit(second,'ended',17); record();
      emit(first,'play',5); record();
      emit(first,'emptied',0); record(); // plain ↔ piano-comp source swap
      emit(first,'play',5); record();
      userStop(); record();
      document.body.replaceChildren(document.createElement('output'));
      $('output').textContent = JSON.stringify({states, correctBox, scrolls});
    };
    """
    page = (WEB / "index.html").read_text().replace("<script>", f"<script>{setup}</script><script>", 1)
    path = tmp_path / "index.html"
    path.write_text(page.replace("</body>", f"<script>{exercise}</script></body>"))
    result = subprocess.run([CHROME, "--headless", "--disable-background-networking", "--mute-audio",
                             f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=5000", "--dump-dom",
                             path.as_uri()], capture_output=True, text=True, check=True, timeout=30)
    out = result.stdout.partition("<output>")[2].partition("</output>")[0]
    assert out, "Browser did not finish the marker scenario"
    data = json.loads(out)
    none, start, next_bar, reprise = [None] * 3, ["0", "0", None], ["1", "1", None], ["3", "0", None]
    grid = [None, "0", "0"]
    assert data["states"] == [none, start, next_bar, next_bar, reprise, reprise, none, start,
                              grid, grid, [None, "1", "1"], none, start, none, start, none]
    assert data["correctBox"] and data["scrolls"] == 0
