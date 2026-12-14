"""Pieces saved in one session can be found and opened from another (saved-piece lookup bug, 2026-12-10)."""
import importlib

import pytest

from salieri.agent_composer import compose_agent
from salieri.api.workspace import Workspace
from salieri.composer import Tier
from salieri.runner import RunResult

TIER = Tier("claude-opus-5-5", "medium", 3, 128000)
DRAFT = """salieri-score 0.1
title "Harbour Lights"
tempo 66
meter 4/4
part keys piano

section a bars=1
a 1:1 keys D4 1/2
a 1:3 keys F#4 1/2
"""


@pytest.fixture
def app_mod(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.setenv("SALIERI_COMPOSER", "agent")
    monkeypatch.setenv("SALIERI_FAST_LANE", "0")
    import salieri.app as mod
    mod = importlib.reload(mod)
    monkeypatch.setattr(mod, "render", lambda score: __import__("numpy").zeros(10, dtype="float32"))
    monkeypatch.setattr(mod, "encode", lambda audio, stem: (stem.parent.mkdir(parents=True, exist_ok=True),
                                                             stem.with_suffix(".mp3").write_bytes(b"x"),
                                                             stem.with_suffix(".mp3"))[2])
    yield mod
    importlib.reload(mod)


def _fork_in_workspace(mod):
    """What session 1's composer did: create_piece with candidate B's text, straight in the workspace."""
    ws = Workspace(mod.MCP_DB)
    wp = ws.create_piece("Harbour Lights", DRAFT)["piece"]
    ws.save_version(wp, "main", "Forked from session 1, candidate B", None)
    return ws, wp


def test_a_piece_the_composer_made_becomes_a_saved_piece(app_mod):
    ws, wp = _fork_in_workspace(app_mod)
    ws.create_piece("Nothing saved yet", None)  # no version: not something to come back to
    adopted = app_mod._adopt_workspace_pieces(ws)
    assert len(adopted) == 1
    p = app_mod.store.piece(adopted[0])
    assert p["name"] == "Harbour Lights" and p["head_score"]["format"] == "salieri-score/0.1"
    assert app_mod.store.mcp_piece(p["id"]) == wp
    assert app_mod._adopt_workspace_pieces(ws) == []  # once only
    sess = app_mod.store.new_session(app_mod.USER)
    app_mod._prepare_workspace(sess["id"])
    ctx = app_mod._context(sess["id"], mcp=("p_x", None))
    assert f'{p["id"]} "Harbour Lights"' in ctx and "open_piece" in ctx


def test_naming_a_saved_piece_in_a_new_session_opens_it(app_mod):
    _, wp = _fork_in_workspace(app_mod)
    sess = app_mod.store.new_session(app_mod.USER)
    seen = {}

    def factory():
        class R:
            def run(self, spec, on_event):
                seen["prompt"] = spec.prompt
                return RunResult("done", 0.0, 1, "completed")
        return R()
    import salieri.agent_composer as ac
    importlib.reload(ac)
    ac.ClaudeAgentRunner = factory
    try:
        jid = app_mod.store.new_job(sess["id"])
        app_mod._run_turn(jid, sess["id"], 'Let\'s work on the tune "Harbour Lights" together.')
    finally:
        importlib.reload(ac)
    s = app_mod.store.session(sess["id"])
    assert app_mod.store.mcp_piece(s["piece_id"]) == wp
    assert f"Workspace piece: {wp}." in seen["prompt"] and f"Kept version: {wp}/main@" in seen["prompt"]
    assert 'has opened it' in seen["prompt"]
    # the empty piece the session started with is gone, not left as clutter
    assert len(app_mod.store.q("select * from pieces")) == 1


def test_title_match_only_in_a_fresh_session(app_mod):
    _fork_in_workspace(app_mod)
    app_mod._adopt_workspace_pieces(Workspace(app_mod.MCP_DB))
    sess = app_mod.store.new_session(app_mod.USER)
    assert app_mod._named_piece(sess["id"], "harbour lights, please")["name"] == "Harbour Lights"
    assert app_mod._named_piece(sess["id"], "a dusky tune") is None
    app_mod.store.add_message(sess["id"], "user", "hi")
    assert app_mod._named_piece(sess["id"], "harbour lights") is None


def test_open_piece_tool_moves_the_turn_to_that_piece(tmp_path):
    ws = Workspace(tmp_path / "mcp.db")
    here = ws.create_piece("Untitled", None)["piece"]
    there = ws.create_piece("Harbour Lights", DRAFT)["piece"]
    ws.save_version(there, "main", "fork", None)
    answers = {}

    def on_open(pid):
        if pid != "p_app":
            raise ValueError("no saved piece")
        return "Harbour Lights", there, 1, "t1"

    class R:
        def run(self, spec, on_event):
            tools = {t.name: t.handler for t in spec.app_tools}
            answers["bad"] = tools["open_piece"]({"piece": "p_nope"})
            answers["open"] = tools["open_piece"]({"piece": "p_app"})
            r = ws.fork_variant(there, f"{there}/main@1", "t1a")
            ws.save_version(there, "t1a", "v", None)
            answers["submit"] = tools["submit"]({"reply": "Opened it.", "candidates": [
                {"ref": f"{there}/t1a@1", "title": "Harbour", "idea": "I"}]})
            return RunResult("done", 0.0, 3, "completed")
    res = compose_agent("ctx", "the Debussy-ish ballad from before", TIER, "", ws, here, "t1", {}, runner=R(),
                        on_open=on_open)
    assert answers["bad"][1] is True and "no saved piece" in answers["bad"][0]
    assert answers["open"][1] is False and f"{there}/main@1" in answers["open"][0]
    assert answers["submit"][1] is False and res.candidates[0]["ref"] == f"{there}/t1a@1"


def test_open_piece_refuses_in_a_session_with_work(app_mod):
    _fork_in_workspace(app_mod)
    saved = app_mod._adopt_workspace_pieces(Workspace(app_mod.MCP_DB))[0]
    sess = app_mod.store.new_session(app_mod.USER)
    piece = app_mod.store.piece_for_session(sess["id"], app_mod.USER)
    app_mod.store.commit(piece["id"], {"format": "x"}, "kept")
    captured = {}

    def fake_compose(*a, on_open=None, **k):
        try:
            on_open(saved)
        except ValueError as e:
            captured["err"] = str(e)
        raise RuntimeError("stop")
    import salieri.agent_composer as ac
    orig = ac.compose_agent
    ac.compose_agent = fake_compose
    try:
        app_mod._run_turn(app_mod.store.new_job(sess["id"]), sess["id"], "open the other one")
    finally:
        ac.compose_agent = orig
    assert "start a new session" in captured["err"] and "Harbour Lights" in captured["err"]


def test_the_current_version_is_marked_for_the_page(app_mod):
    """Reverie bug: the kept lead sheet must stay findable after later turns offer new candidates."""
    sess = app_mod.store.new_session(app_mod.USER)
    sid = sess["id"]
    mid = app_mod.store.add_message(sid, "assistant", "x")
    a = app_mod.store.add_proposal(sid, mid, "A", "Lead sheet", "i", {"format": "a"}, {}, None, None)
    b = app_mod.store.add_proposal(sid, mid, "B", "Other", "i", {"format": "b"}, {}, None, None)
    assert app_mod.get_session(sid)["current"] is None
    app_mod.keep(a)
    later = app_mod.store.add_message(sid, "assistant", "more ideas")
    app_mod.store.add_proposal(sid, later, "A", "Planed", "i", {"format": "c"}, {}, None, None)
    assert app_mod.get_session(sid)["current"] == a
    app_mod.keep(b)
    assert app_mod.get_session(sid)["current"] == b
