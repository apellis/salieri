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
    const {barAt, barStart} = require('./playback.js');
    const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
    const positions = cases.map(([map, times]) => times.map(t => {
      const pos = barAt(map, t);
      return pos && [pos.bar, pos.chart];
    }));
    const starts = [false,true].map(chart => [-1,0,1,2,3,4].map(i => barStart(cases[0][0], i, chart)));
    console.log(JSON.stringify({positions,starts}));
    """
    result = subprocess.run(["node", "-e", script], cwd=WEB, input=json.dumps(cases), capture_output=True,
                            text=True, check=True)
    data = json.loads(result.stdout)
    assert data["positions"] == [
        [None, [0, 2], [0, 2], [1, 0], [2, 1], [1, 0], [2, 1], [3, 2], None, None],
        [[0, 0], [0, 0], [1, 1], [1, 1], None]]
    assert data["starts"] == [
        [None, 0, .75, 2.25, 6.75, None],  # pickup, repeated main, separately printed return
        [None, .75, 2.25, 0, None, None]]  # chart in definition order, first occurrence of each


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
    data = _browser(tmp_path, setup, exercise)
    none, start, next_bar, reprise = [None] * 3, ["0", "0", None], ["1", "1", None], ["3", "0", None]
    grid = [None, "0", "0"]
    assert data["states"] == [none, start, next_bar, next_bar, reprise, reprise, none, start,
                              grid, grid, [None, "1", "1"], none, start, none, start, none]
    assert data["correctBox"] and data["scrolls"] == 0


def _browser(tmp_path, setup, exercise):
    for script in WEB.glob("*.js"):
        shutil.copy(script, tmp_path)
    page = (WEB / "index.html").read_text().replace("<script>", f"<script>{setup}</script><script>", 1)
    path = tmp_path / "index.html"
    path.write_text(page.replace("</body>", f"<script>{exercise}</script></body>"))
    result = subprocess.run([CHROME, "--headless", "--disable-background-networking", "--mute-audio",
                             f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=5000", "--dump-dom",
                             path.as_uri()], capture_output=True, text=True, check=True, timeout=30)
    out = result.stdout.partition("<output>")[2].partition("</output>")[0]
    assert out, "Browser did not finish the playback scenario"
    return json.loads(out)


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="Chrome or Chromium not installed")
def test_quick_play_and_stop_follow_the_right_recording(tmp_path):
    # The two answers deliberately reuse A. Only the server's current id should choose a player.
    setup = """
    const playback = {duration:12, barSeconds:4, visits:[{start:0, bar:0, chart:0}]};
    const a = {id:'a', label:'A', title:'Quiet river', audio:'a.mp3', report:{playback}};
    const b = {id:'b', label:'A', title:'Another idea', audio:'b.mp3', report:{playback}};
    const piece = {id:'p', name:'River', memory:{}};
    const d = {session:{id:'s'}, piece, proposals:{a,b}, current:null, revisions:[],
      messages:[a,b].map(c => ({id:'m'+c.id, role:'assistant', text:'A take', data:{candidates:[c.id]}}))};
    function select(c) {
      d.current = c?.id;
      piece.head = c ? 'r' + c.id : null;
      if (c && !d.revisions.some(r => r.id === piece.head)) d.revisions.push({id:piece.head});
      if (c) c.kept = true;
    }
    window.fetch = async path => {
      if (path === 'api/sessions/current') return new Promise(() => {});
      if (path === 'api/sessions/s') return Response.json(d);
      if (path === 'api/sessions/other') return Response.json({session:{id:'other'},messages:[], proposals:{}});
      return Response.json([]);
    };
    const emit = (el, kind) => el.dispatchEvent(new Event(kind));
    function mockAudio(el) {
      el.removeAttribute('src');
      for (const [prop,value] of Object.entries({paused:true, ended:false, currentTime:0, duration:12, error:null}))
        Object.defineProperty(el, prop, {value, writable:true});
      el.play = async () => { el.paused = false; emit(el,'play'); };
      el.pause = () => { if (!el.paused) { el.paused = true; emit(el,'pause'); } };
    }
    """
    exercise = """
    window.onload = async () => {
      const checks = {};
      await loadSession('s');
      const first = $('#cand-a audio'), latest = $('#cand-b audio'), quick = $('#quickplay');
      const label = () => $('#curbtn').textContent;
      mockAudio(first); mockAudio(latest);
      $('#cand-a .views').innerHTML = '<i data-bar="0"></i><i data-bar="1"></i><i data-bar="2"></i>';
      const bar = () => $('#cand-a .sounding')?.dataset.bar;
      checks.pending = quick.disabled && quick.hidden && label() === 'No current version';
      select(a);
      await refreshDecisions();
      checks.selected = !quick.disabled && !quick.hidden && label().includes('v1 · A · Quiet river')
        && $('#cand-a').classList.contains('current') && quick.type === 'button';
      let scrolls = 0;
      Element.prototype.scrollIntoView = () => scrolls++;
      $('#cand-b .play').click();
      latest.currentTime = 3;
      checks.preview = !latest.paused && label().includes('Quiet river') && $('#nowbar .what').textContent.startsWith('Preview');
      quick.click();
      checks.switch = latest.paused && !first.paused && bar() === '0' && quick.getAttribute('aria-label').startsWith('Pause');
      $('#cand-a .speed').click();
      const scrub = $('#cand-a .scrub');
      scrub.setPointerCapture = () => {};
      const rect = scrub.getBoundingClientRect();
      scrub.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:rect.left + rect.width / 2}));
      emit(first, 'seeking');
      const at = first.currentTime;
      quick.click();
      checks.paused = at > 5 && at < 7 && first.paused && bar() === '1';
      $('#cand-a .play').click();
      checks.resumed = !first.paused && first.currentTime === at && first.playbackRate === .75;
      localCommand('pause').act();
      checks.commandPause = first.paused && first.currentTime === at;
      quick.click();
      checks.commandResume = !first.paused && first.currentTime === at;
      $('#cand-a [data-loop]').click();
      first.currentTime = 0; emit(first, 'seeking'); emit(first, 'seeked');
      checks.loop = first.loop && !first.paused && bar() === '0';
      first.currentTime = 9; emit(first,'timeupdate');
      $('#nowstop').click();
      // Browsers enqueue these after currentTime = 0. They must not restore the marker.
      emit(first,'seeking'); emit(first,'timeupdate'); emit(first,'seeked');
      checks.stopped = !bar() && first.paused && first.currentTime === 0 && latest.currentTime === 3
        && !first.loop && $('#cand-a [data-loop]').getAttribute('aria-pressed') === 'false'
        && $('#cand-a .tm').textContent.startsWith('0:00') && $('#cand-a .scrub b').style.width === '0%';
      quick.click();
      checks.restarted = !first.paused && first.currentTime === 0 && first.playbackRate === .75 && bar() === '0';
      select(b);
      await refreshDecisions();
      checks.newHead = label().includes('v2 · A · Another idea') && !first.paused
        && $('#nowbar .what').textContent.startsWith('Preview') && quick.getAttribute('aria-label').startsWith('Play');
      quick.click();
      checks.newTarget = first.paused && !latest.paused && latest.currentTime === 3;
      localCommand('stop').act();
      checks.commandStop = latest.paused && latest.currentTime === 0;
      select(a);
      await refreshDecisions();
      quick.click();
      checks.undo = !first.paused && label().includes('v1 · A · Quiet river') && scrolls === 0;
      select(null);
      await refreshDecisions();
      checks.noHead = quick.hidden && quick.disabled && !$('.cand.current');
      piece.head = 'workspace';
      d.revisions.push({id:piece.head});
      await refreshDecisions();
      checks.noRecording = quick.disabled && label().includes('No audio');
      select(a);
      d.messages = []; d.proposals = {a};
      await loadSession('s');
      const saved = $('#log > .saved audio');
      mockAudio(saved);
      quick.click();
      checks.reopened = !saved.paused && !lastAudios().length;
      let resolve;
      const original = window.fetch;
      window.fetch = path => path === 'api/sessions/s' ? new Promise(r => resolve = r) : original(path);
      const stale = refreshDecisions();
      await loadSession('other');
      resolve(Response.json(d)); await stale;
      checks.changedSession = saved.paused && quick.hidden && quick.disabled && !$('#log audio');
      document.body.replaceChildren(document.createElement('output'));
      $('output').textContent = JSON.stringify(checks);
    };
    """
    checks = _browser(tmp_path, setup, exercise)
    assert checks and all(checks.values()), [name for name, passed in checks.items() if not passed]


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="Chrome or Chromium not installed")
@pytest.mark.parametrize("width", [420, 850, 1400])
def test_seek_written_bars_in_browser(tmp_path, width):
    score = canonicalize(dict(SONG, tempo_bpm=120))[0]
    report = page_views(score)
    pages = notation_svg(score, 1000 if width < 700 else 1600 if width < 1200 else 2400)
    folder = tmp_path / "api/proposals/a"
    folder.mkdir(parents=True)
    (folder / "notation.svg").write_text(pages[0])
    setup = """
    const report = REPORT, boxes = BOXES;
    window.fetch = async path => {
      if (path.includes('boxes=true')) return Response.json(boxes);
      if (path === 'api/sessions/current') return new Promise(() => {});
      if (path === 'api/sessions/other') return Response.json({session:{id:'other'}, messages:[], proposals:{}});
      return Response.json([]);
    };
    """.replace("REPORT", json.dumps(report)).replace("BOXES", json.dumps(measure_boxes(pages)))
    exercise = """
    window.onload = async () => {
      const checks = {};
      $('#main').style.width = 'WIDTHpx';
      const a = {id:'a',label:'A',audio:'a.mp3',report};
      const b = {id:'b',label:'B',audio:'b.mp3',report:{...report,tab:null,notation:false,playback:SLOW}};
      const c = {id:'c',label:'C',report};
      sid = 's';
      lastSession = {proposals:{a,b,c},current:'a',piece:{head:'r'},revisions:[{id:'r'}]};
      $('#log').innerHTML = [a,b,c].map(candHTML).join('');
      const first = $('#cand-a audio'), other = $('#cand-b audio');
      const emit = (el,name) => el.dispatchEvent(new Event(name));
      for (const el of [first,other]) {
        el.removeAttribute('src');
        for (const [prop,value] of Object.entries({paused:true, ended:false, currentTime:0, duration:30, error:null}))
          Object.defineProperty(el, prop, {value, writable:true});
        el.play = async () => { el.paused = false; emit(el,'play'); };
        el.pause = () => { el.paused = true; emit(el,'pause'); };
      }
      const img = $('#cand-a img[data-notation]');
      img.loading = 'eager';
      syncCurrent(); layoutGrids();
      while (!$('#cand-a .paper .seekable')) await new Promise(r => setTimeout(r,10));
      const cells = [...document.querySelectorAll('#cand-a .paper [role=button]')];
      const rect = img.getBoundingClientRect();
      checks.geometry = img.naturalWidth > 0 && cells.length === boxes.length && cells.every((cell,i) => {
        const r = cell.getBoundingClientRect(), [x,y,w,h] = boxes[i];
        return Math.abs(r.left-rect.left-x*rect.width)<1 && Math.abs(r.top-rect.top-y*rect.height)<1
          && Math.abs(r.width-w*rect.width)<1 && Math.abs(r.height-h*rect.height)<1;
      });
      checks.hint = $('#cand-a .seek-hint').textContent.includes('first pass') && cells[0].tabIndex===0;
      const marked = () => $('#cand-a .bar-mark.sounding')?.dataset.bar;
      cells.at(-1).click();
      checks.stopped = first.paused && first.currentTime === 12 && marked()==='4' && other.currentTime===0;
      $('#quickplay').click();
      $('#cand-a .speed').click();
      $('#cand-a [data-loop]').click();
      cells[1].click();
      checks.repeated = !first.paused && first.currentTime === 2 && first.loop && first.playbackRate===.75 && marked()==='1';
      const key = k => document.activeElement.dispatchEvent(new KeyboardEvent('keydown',
        {key:k,code:k===' '?'Space':k,bubbles:true,cancelable:true}));
      cells[1].focus(); key('ArrowRight'); key(' ');
      checks.space = !first.paused && first.loop && first.currentTime===8 && marked()==='2';
      $('#quickplay').click();
      key('Home'); key('Enter');
      checks.first = first.paused && first.currentTime===0 && marked()==='0';
      key('End'); key('Enter');
      checks.last = first.paused && first.currentTime===12 && marked()==='4';
      const tab = $('#cand-a .tab [data-bar="3"]');
      tab.dispatchEvent(new PointerEvent('click',{pointerType:'touch',bubbles:true}));
      checks.touch = first.paused && first.currentTime===10 && marked()==='3' && getComputedStyle(tab).pointerEvents==='all';
      $('#cand-a [data-chart-bar="0"]').click();
      checks.chart = first.paused && first.currentTime===0 && marked()==='0';
      $('#quickplay').click();
      $('#cand-b .grid [data-bar="2"]').click();
      checks.other = other.paused && other.currentTime===16 && !first.paused && first.currentTime===0 && marked()==='0';
      cells[1].click(); $('#nowstop').click();
      emit(first,'seeking');emit(first,'seeked');
      checks.stop = first.paused && first.currentTime===0 && !marked() && other.currentTime===16;
      first.duration = NaN; emit(first,'durationchange'); cells[1].click();
      checks.unavailable = !$('#cand-c .seekable') && !$('#cand-a .seekable') && first.currentTime===0;
      first.duration = 14; emit(first,'loadedmetadata');
      first.error = {}; emit(first,'error'); cells[2].click();
      checks.broken = first.currentTime===0 && !$('#cand-a .seekable') && $('#quickplay').disabled;
      first.error = null; emit(first,'loadedmetadata');
      // Resize twice before the first request finishes. Neither detached targets nor late boxes may win.
      let finish;
      const original = window.fetch;
      window.fetch = path => path.includes('boxes=true') ? new Promise(r => finish = r) : original(path);
      $('#main').style.width = WIDTH < 700 ? '850px' : '420px';
      layoutGrids();
      cells[1].click();
      checks.resizing = !$('#cand-a .paper .seekable') && first.currentTime===0;
      while (!finish) await new Promise(r => setTimeout(r,10));
      window.fetch = path => path.includes('boxes=true')
        ? Response.json([null,boxes[1],[0,0,2,1]]) : original(path);
      $('#main').style.width = 'WIDTHpx';
      layoutGrids();
      while (!$('#cand-a .paper .seekable')) await new Promise(r => setTimeout(r,10));
      finish(Response.json(boxes));
      await new Promise(r => setTimeout(r,0));
      const valid = $('#cand-a .paper .seekable');
      valid.click();
      checks.partial = document.querySelectorAll('#cand-a .paper .seekable').length===1
        && first.currentTime===2 && marked()==='1';
      emit(img,'error');
      const lastTab = $('#cand-a .tab .seekable[data-bar="3"]');
      checks.failedImage = !$('#cand-a .paper .seekable') && !!lastTab;
      await loadSession('other');
      lastTab.dispatchEvent(new Event('click',{bubbles:true}));
      checks.detached = first.currentTime===0 && !$('#log audio');
      document.body.replaceChildren(document.createElement('output'));
      $('output').textContent = JSON.stringify(checks);
    };
    """.replace("WIDTH", str(width)).replace("SLOW", json.dumps(playback_map(canonicalize(dict(SONG, tempo_bpm=60))[0])))
    checks = _browser(tmp_path, setup, exercise)
    assert checks and all(checks.values()), [name for name, passed in checks.items() if not passed]
