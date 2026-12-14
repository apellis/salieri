"""The page lays out score grids itself from `layout` data; its JS must match views.render, and wide screens
get more bars per system."""
import json
import pathlib
import shutil
import subprocess

import pytest

from salieri.music.score import canonicalize
from salieri.views import layout, render
from tests.test_form import SONG

JS = pathlib.Path(__file__).resolve().parent.parent / "salieri" / "web" / "grid.js"


def _long():
    events = [{"part": "g", "t": i, "d": 1, "chord": "Cmaj7" if i % 4 == 0 else None,
               "notes": [{"s": 1 + i % 3, "f": 10 + i % 5}]} for i in range(48)]
    events = [{k: v for k, v in e.items() if v is not None} for e in events]
    events += [{"part": "p", "t": i, "d": 2, "notes": [{"p": "C4"}, {"p": "E4"}]} for i in range(0, 48, 2)]
    s, rep = canonicalize({"tempo_bpm": 120, "meter": "4/4", "events": events,
                           "parts": [{"id": "g", "instrument": "steel_guitar"}, {"id": "p", "instrument": "piano"}]})
    assert not rep.errors, rep.errors
    return s


def _systems(text):
    return [c for c in text.split("\n\n") if "|" in c]


def test_wider_means_fewer_systems_and_lines_stay_aligned():
    lay = layout(_long())
    narrow, wide = render(lay, 60), render(lay, 200)
    assert len(_systems(wide)) < len(_systems(narrow))
    for text in (narrow, wide):
        for system in _systems(text):
            staff = [ln for ln in system.splitlines() if "|" in ln]
            cols = {tuple(i for i, ch in enumerate(ln) if ch == "|") for ln in staff}
            assert len(cols) == 1, system
            assert max(len(ln) for ln in system.splitlines()) <= 200 + 8


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("score", ["song", "long"])
def test_page_layout_matches_python(score):
    s = canonicalize(SONG)[0] if score == "song" else _long()
    lay = layout(s)
    gutter = max(len(lbl) for sec in lay["sections"] for p in sec["parts"] for lbl in p["labels"] + [p["name"] or ""])
    widths = [40, 80, 150]
    script = ("const {renderGrid} = require(%s); const [lay, ws, g] = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
              "console.log(JSON.stringify(ws.map(w => renderGrid(lay, w + g + 1))));") % json.dumps(str(JS))
    out = subprocess.run(["node", "-e", script], input=json.dumps([lay, widths, gutter]), capture_output=True,
                         text=True, check=True).stdout
    assert json.loads(out) == [render(lay, w) for w in widths]


def test_session_proposals_carry_layout(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import importlib
    import salieri.app as appmod
    importlib.reload(appmod)
    from fastapi.testclient import TestClient
    st = appmod.store
    sid = st.new_session(appmod.USER)["id"]
    mid = st.add_message(sid, "assistant", "here", {})
    cid = st.add_proposal(sid, mid, "A", "t", "i", SONG, {"views": ["old"]}, None, None)
    c = TestClient(appmod.app)
    rep = c.get(f"/api/sessions/{sid}").json()["proposals"][cid]["report"]
    assert rep["layout"]["sections"][0]["heading"].startswith("[A]")
    assert rep["chart"].startswith("Chords")
    assert rep["tab"]["sections"][0]["bars"]
    assert c.get("/grid.js").status_code == 200 and c.get("/tab.js").status_code == 200 and c.get("/nope.js").status_code == 404


def test_tab_data_offsets_and_frets():
    from salieri.views import tab_data
    tab = tab_data(canonicalize(SONG)[0])
    assert tab["beats"] == 4 and tab["tempo"] == 90
    gtr = next(p for p in tab["parts"] if p["id"] == "gtr")
    assert gtr["fretted"] and gtr["strings"] == ["D", "A", "G", "D", "A", "D"]  # high to low
    a_bar2 = tab["sections"][0]["bars"][1]
    assert a_bar2["chords"] == [[0.0, "G"]]
    assert {(n["s"], n["f"]) for n in a_bar2["parts"]["gtr"]["notes"]} == {(5, 5), (4, 4), (3, 0), (2, 0), (1, 0)}
    assert a_bar2["parts"]["gtr"]["damps"] == [{"o": 0.0, "s": 6}]
    b_bar = tab["sections"][1]["bars"][0]
    assert b_bar["parts"]["mel"]["notes"][0]["o"] == 2.0  # offsets count from the bar start, not the piece


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("width", [300, 900, 1600])
def test_drawn_tab_has_every_note(width):
    from salieri.views import tab_data
    s = _long()
    tab = tab_data(s)
    tab_js = JS.parent / "tab.js"
    script = ("const {renderTab} = require(%s); const [t, w] = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
              "console.log(renderTab(t, w));") % json.dumps(str(tab_js))
    svg = subprocess.run(["node", "-e", script], input=json.dumps([tab, width]), capture_output=True, text=True,
                         check=True).stdout
    import re
    texts = re.findall(r">([^<>]+)</text>", svg)
    frets = [t for t in texts if t.isdigit()]
    assert len(frets) == sum(1 for n in s.notes if n.string is not None)
    assert sum(1 for t in texts if t in ("C4", "E4")) == sum(1 for n in s.notes if n.string is None)
    assert "NaN" not in svg and "undefined" not in svg
    widths = [int(w) for w in re.findall(r'<svg[^>]* width="(\d+)"', svg)]
    assert widths and all(w == width for w in widths)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_drawn_tab_draws_rests_where_nothing_sounds():
    from salieri.views import tab_data
    g = lambda t, d: {"part": "g", "t": t, "d": d, "notes": [{"s": 5, "f": 0}]}  # noqa: E731
    # bar 1: eighth, eighth rest, quarter, half rest; bar 2 empty; bar 3: a note from beat 2 held two beats into
    # bar 4, which then rests.
    s, rep = canonicalize({"tempo_bpm": 90, "meter": "4/4", "parts": [{"id": "g", "instrument": "steel_guitar"}],
                           "events": [g(0, .5), g(1, 1), g(9, 5)]})
    assert not rep.errors, rep.errors
    tab = tab_data(s)
    script = ("const {renderTab} = require(%s); const t = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
              "console.log(renderTab(t, 900));") % json.dumps(str(JS.parent / "tab.js"))
    svg = subprocess.run(["node", "-e", script], input=json.dumps(tab), capture_output=True, text=True, check=True).stdout
    # bar 1: eighth rest at .5, half rest at 2; bar 2: bar rest; bar 3: quarter rest at 0; bar 4: half rest at 2
    assert svg.count('class="rest"') == 5, svg.count('class="rest"')
    assert "NaN" not in svg


def test_page_scripts_are_versioned(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import importlib
    import salieri.app as app_mod
    importlib.reload(app_mod)
    from fastapi.testclient import TestClient
    c = TestClient(app_mod.app)
    page = c.get("/").text
    assert 'src="tab.js?v=' in page and 'src="tab.js"' not in page
    r = c.get("/tab.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_session_reports_a_running_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import importlib
    import salieri.app as app_mod
    importlib.reload(app_mod)
    from fastapi.testclient import TestClient
    c = TestClient(app_mod.app)
    sid = c.post("/api/sessions").json()["id"]
    assert c.get(f"/api/sessions/{sid}").json()["job"] is None
    jid = app_mod.store.new_job(sid)
    app_mod.store.set_job(jid, "thinking", result={"detail": "Writing", "ready": 0})
    d = c.get(f"/api/sessions/{sid}").json()
    assert d["job"]["id"] == jid and d["job"]["result"]["detail"] == "Writing"
    assert next(s for s in c.get("/api/sessions").json() if s["id"] == sid)["running"] is True
    app_mod.store.set_job(jid, "done")
    assert c.get(f"/api/sessions/{sid}").json()["job"] is None
    assert next(s for s in c.get("/api/sessions").json() if s["id"] == sid)["running"] is False


def test_tab_follows_the_form_not_the_written_order():
    """The drawn tab lays sections out as the audio plays them: a section written last but played second is drawn
    second, a run played several times is drawn once and says so, a section that comes back is drawn again, and a
    section the form never plays is not drawn."""
    from salieri.api.scoredoc import check
    from salieri.views import tab_data

    def sec(i, bars, fret):
        return {"id": i, "name": i.upper(), "bars": bars,
                "notes": [{"at": f"{b}:1", "part": "g", "string": 1, "fret": fret, "dur": "1"}
                          for b in range(1, bars + 1)]}
    doc = {"format": "salieri-score/0.1", "title": "T", "tempo": 114, "meter": "4/4", "key": "B major",
           "parts": [{"id": "g", "instrument": "electric_guitar", "tuning": "standard"}],
           "sections": [sec("sun", 4, 7), sec("hinge", 1, 2), sec("shade", 4, 3), sec("glow", 5, 5), sec("cut", 2, 9)],
           "form": ["sun", "hinge", {"repeat": ["glow"]}, "shade", "hinge"]}
    _, score, findings = check(doc)
    assert score is not None, findings
    tab = tab_data(score, fretted_only=True)
    heads = [s["heading"] for s in tab["sections"]]
    assert [h.split("]")[0] + "]" for h in heads] == ["[sun]", "[hinge]", "[glow]", "[shade]", "[hinge]"]
    assert heads[2].endswith("played 2×") and "played" not in heads[1]
    assert [len(s["bars"]) for s in tab["sections"]] == [4, 1, 5, 4, 1]
    frets = [{n["f"] for b in s["bars"] for n in b["parts"]["g"]["notes"]} for s in tab["sections"]]
    assert frets == [{7}, {2}, {5}, {3}, {2}]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_drawn_tab_marks_repeats_and_draws_every_played_bar():
    """A run played three times is drawn once between repeat signs with "3×" above its end; the rest of the form
    is drawn in playing order, and every note of every run appears."""
    from salieri.views import tab_data
    g = lambda sec, t, f: {"part": "g", "sec": sec, "t": t, "d": 1, "notes": [{"s": 1, "f": f}]}  # noqa: E731
    s, rep = canonicalize({"tempo_bpm": 100, "meter": "4/4", "parts": [{"id": "g", "instrument": "electric_guitar"}],
                           "sections": [{"name": "a", "bars": 2}, {"name": "pick", "bars": 1}, {"name": "dor", "bars": 2}],
                           "form": ["a", "pick", "dor", "dor", "dor", "a"],
                           "events": [g("a", 0, 7), g("a", 4, 7), g("pick", 0, 2), g("dor", 0, 5), g("dor", 4, 5)]})
    assert not rep.errors, rep.errors
    tab = tab_data(s)
    assert [x["times"] for x in tab["sections"]] == [1, 1, 3, 1]
    script = ("const {renderTab} = require(%s); const t = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
              "console.log(renderTab(t, 900));") % json.dumps(str(JS.parent / "tab.js"))
    svg = subprocess.run(["node", "-e", script], input=json.dumps(tab), capture_output=True, text=True, check=True).stdout
    import re
    assert svg.count('class="repeat"') == 2 and svg.count("3×</text>") == 1
    frets = [t for t in re.findall(r">([^<>]+)</text>", svg) if t.isdigit()]
    assert frets == ["7", "7", "2", "5", "5", "7", "7"]
    assert "NaN" not in svg
