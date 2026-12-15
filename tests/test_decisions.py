"""Each answer is a proposed change on top of the kept version: accept one version, reject the answer, or undo."""
import asyncio
import importlib
import json

import pytest

from salieri.api.scoredoc import check_text
from salieri.composer import ComposerResult, Usage


def _doc(note: str) -> dict:
    return check_text(f"""salieri-score 0.1
title "T"
tempo 66
meter 4/4
part keys piano

section a bars=1
a 1:1 keys {note} 1
""")[0]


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


class Req:
    def __init__(self, body):
        self.data = body

    async def body(self):
        return json.dumps(self.data).encode()


def decide(mod, mid, body):
    return asyncio.run(mod.decide(mid, Req(body)))["decision"]


def answer(mod, sid, *labels):
    mid = mod.store.add_message(sid, "assistant", "x")
    cids = [mod.store.add_proposal(sid, mid, lab, f"t{lab}", "i", {"n": f"{mid}{lab}"}, {}, None, None)
            for lab in labels]
    mod.store.x("update messages set data=? where id=?", json.dumps({"candidates": cids}), mid)
    return mid, cids


def head(mod, sid):
    return mod.store.piece_for_session(sid, mod.USER)["head_score"]


def test_accept_then_undo_restores_the_version_before(app_mod):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    m1, (a,) = answer(app_mod, sid, "A")
    assert decide(app_mod, m1, {"accept": a})["status"] == "accepted"
    m2, (b, c) = answer(app_mod, sid, "A", "B")
    decide(app_mod, m2, {"accept": c})
    assert app_mod.get_session(sid)["current"] == c
    decide(app_mod, m2, {"accept": b})  # changing one's mind within an answer
    assert app_mod.get_session(sid)["current"] == b
    assert decide(app_mod, m2, {"undo": True}) is None
    assert app_mod.get_session(sid)["current"] == a and head(app_mod, sid) == {"n": f"{m1}A"}
    decide(app_mod, m1, {"undo": True})
    assert head(app_mod, sid) is None and app_mod.get_session(sid)["current"] is None


def test_current_recording_follows_revision_even_when_scores_match(app_mod):
    store = app_mod.store
    sid = store.new_session(app_mod.USER)["id"]
    first, (a,) = answer(app_mod, sid, "A")
    second, (b,) = answer(app_mod, sid, "A")
    for cid in (a, b):
        store.x("update proposals set score=?, audio=? where id=?", json.dumps(_doc("D4")), cid + ".mp3", cid)
    decide(app_mod, second, {"accept": b})
    decide(app_mod, first, {"accept": a})  # earlier proposal, same label and score, newer acceptance
    d = app_mod.get_session(sid)
    assert d["current"] == a
    assert f"{b} A [accepted earlier]" in app_mod._context(sid)
    other = store.new_session(app_mod.USER)["id"]
    store.open_piece(other, d["piece"]["id"])
    reopened = app_mod.get_session(other)
    assert reopened["current"] == a and list(reopened["proposals"]) == [a]
    assert reopened["proposals"][a]["audio"] == a + ".mp3" and not reopened["messages"]
    decide(app_mod, first, {"undo": True})
    assert app_mod.get_session(other)["current"] == b
    # A workspace version with no linked recording must not borrow an earlier take of the same notes.
    store.commit(d["piece"]["id"], _doc("D4"), "saved by the composer")
    assert app_mod.get_session(sid)["current"] is None
    assert not app_mod.get_session(other)["proposals"]


def test_reopened_piece_cannot_borrow_another_users_recording(app_mod):
    store = app_mod.store
    sid = store.new_session(app_mod.USER)["id"]
    mid, (a,) = answer(app_mod, sid, "A")
    decide(app_mod, mid, {"accept": a})
    other = store.new_session(app_mod.USER)["id"]
    store.open_piece(other, store.session(sid)["piece_id"])
    store.x("update sessions set user_id=? where id=?", "another-user", sid)
    assert app_mod.get_session(other)["current"] is None
    assert not app_mod.get_session(other)["proposals"]


def test_reject_remembers_what_was_turned_down(app_mod):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    m1, (a,) = answer(app_mod, sid, "A")
    decide(app_mod, m1, {"accept": a})
    assert decide(app_mod, m1, {"reject": True})["status"] == "rejected"  # reject after accept takes it back
    assert head(app_mod, sid) is None
    mem = app_mod.store.piece_for_session(sid, app_mod.USER)["memory"]
    assert mem["rejected"] == ["tA: i"]
    ctx = app_mod._context(sid)
    assert "[rejected]" in ctx


def test_context_tags_each_candidate(app_mod):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    m1, (a, b) = answer(app_mod, sid, "A", "B")
    decide(app_mod, m1, {"accept": a})
    m2, (c,) = answer(app_mod, sid, "A")
    ctx = app_mod._context(sid)
    assert f"{a} A [current]" in ctx and f"{b} B [not chosen]" in ctx and f"{c} A [pending]" in ctx


def _turn(mod, sid, cands, monkeypatch):
    import salieri.agent_composer as ac
    res = ComposerResult("ok", cands, None, {}, [], Usage("claude-opus-5-5"), 1)
    monkeypatch.setattr(ac, "compose_agent", lambda *a, **k: res)
    mod._run_turn(mod.store.new_job(sid), sid, "make it")
    return mod.get_session(sid)


def test_auto_accept_takes_a_single_change_only(app_mod, monkeypatch):
    app_mod.store.set_setting(app_mod.USER, "auto_accept", True)
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    d = _turn(app_mod, sid, [{"title": "One", "idea": "i", "score": _doc("D4")}], monkeypatch)
    assert d["current"] and d["messages"][-1]["data"]["decision"]["auto"] is True
    d = _turn(app_mod, sid, [{"title": "A", "idea": "i", "score": _doc("E4")},
                             {"title": "B", "idea": "i", "score": _doc("F4")}], monkeypatch)
    assert "decision" not in d["messages"][-1]["data"]  # a choice still asks
    d = _turn(app_mod, sid, [{"title": "Ex", "idea": "i", "score": _doc("G4"), "kind": "example"}], monkeypatch)
    assert "decision" not in d["messages"][-1]["data"]  # an illustration is never a version of the piece
    assert d["proposals"][d["messages"][-1]["data"]["candidates"][0]]["report"]["kind"] == "example"


def test_without_auto_accept_a_single_change_waits(app_mod, monkeypatch):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    d = _turn(app_mod, sid, [{"title": "One", "idea": "i", "score": _doc("D4")}], monkeypatch)
    assert d["current"] is None and "decision" not in d["messages"][-1]["data"]
