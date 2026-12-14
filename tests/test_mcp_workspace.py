"""Workspace tools through a real MCP client: drafts with optimistic locking, versions, forks, refs."""
import asyncio

import pytest
from mcp import Client

from salieri.api import server
from salieri.api.workspace import Workspace

START = """salieri-score 0.1
title "Etude"
tempo 80
meter 3/4
part gtr nylon_guitar tuning=standard

section a bars=2
a 1:1 gtr s1f0 E4 1/4
a 1:2 gtr s2f1 C4 1/4
"""


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RENDERS", tmp_path / "r")
    monkeypatch.setattr(server, "_ws", Workspace(tmp_path / "ws.db"))


def run(*calls):
    async def go():
        out = []
        async with Client(server.mcp) as c:
            for name, args in calls:
                r = await c.call_tool(name, args)
                out.append(r)
        return out
    return asyncio.run(go())


def one(name, args):
    r = run((name, args))[0]
    return r.is_error, r.structured_content


def test_tool_list_is_the_designed_21():
    async def go():
        async with Client(server.mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}, {p.name for p in (await c.list_prompts()).prompts}
    tools, prompts = asyncio.run(go())
    assert len(tools) == 21 and {"edit_draft", "fork_variant", "compare_versions", "set_canonical"} <= tools
    assert prompts == {"compose", "arrange", "reharmonize"}


def test_draft_edit_save_fork_compare():
    err, p = one("create_piece", {"title": "Etude", "text": START})
    assert not err and p["revision"] == 1
    pid = p["piece"]
    # an edit that breaks an invariant is kept in the draft and reported, not refused
    err, r = one("edit_draft", {"piece": pid, "base_revision": 1,
                                "edits": [{"old": "a 1:2 gtr s2f1 C4 1/4", "new": "a 1:2 gtr s2f1 D4 1/4"}]})
    assert not err and r["revision"] == 2 and not r["report"]["valid"]
    assert r["report"]["errors"][0]["code"] == "INV_AGREE"
    # saving is refused while the draft is invalid
    err, r = one("save_version", {"piece": pid, "message": "first"})
    assert err and r["code"] == "INVALID_SCORE" and r["findings"][0]["code"] == "INV_AGREE"
    # a stale writer is refused and told what changed
    err, r = one("edit_draft", {"piece": pid, "base_revision": 1,
                                "edits": [{"old": "a 1:1 gtr s1f0 E4 1/4", "new": "a 1:1 gtr s1f0 E4 1/2"}]})
    assert err and r["code"] == "STALE_REVISION" and r["revision"] == 2
    assert "a 1:2 gtr s2f1 D4 1/4" in r["changed_since"]["added"]
    # fix it with a pitch-only line: the server fills in string and fret
    err, r = one("edit_draft", {"piece": pid, "base_revision": 2,
                                "edits": [{"old": "a 1:2 gtr s2f1 D4 1/4", "new": "a 1:2 gtr D4 1/4"}]})
    assert not err and r["report"]["valid"] and r["canonicalized"]
    assert "a 1:2 gtr s2f3 D4 1/4" in r["changes"]["added"]
    err, r = one("save_version", {"piece": pid, "message": "first"})
    assert not err and r["ref"] == f"{pid}/main@1"
    err, r = one("fork_variant", {"piece": pid, "source": "main@1", "name": "high"})
    assert not err and r["forked_from"] == "main@1"
    err, r = one("transform_draft", {"piece": pid, "variant": "high", "base_revision": r["revision"],
                                     "op": "transpose", "interval": "+P4"})
    assert not err and r["report"]["valid"]
    one("save_version", {"piece": pid, "variant": "high", "message": "up a fourth"})
    err, r = one("compare_versions", {"a": f"{pid}/main@1", "b": f"{pid}/high@1"})
    assert not err and not r["identical"] and r["sections"][0]["section"] == "a"
    err, r = one("set_canonical", {"piece": pid, "variant": "high", "version": 1})
    assert r["canonical"] == "high@1"
    err, r = one("check_score", {"ref": pid, "canonical": True})
    assert not err and "a 1:1 gtr s1f5 A4 1/4" in r["text"]
    err, r = one("render_audio", {"ref": f"{pid}/main@1", "format": "midi"})
    assert not err and r["seconds"] == pytest.approx(2 * 3 * 60 / 80, abs=0.01)
    err, r = one("get_piece", {"piece": pid})
    assert [v["variant"] for v in r["variants"]] == ["main", "high"] and r["canonical"] == "high@1"


def test_anchors_must_be_unique_and_present():
    _, p = one("create_piece", {"title": "x", "text": START})
    err, r = one("edit_draft", {"piece": p["piece"], "base_revision": 1,
                                "edits": [{"old": "gtr", "new": "guitar"}]})
    assert err and r["code"] == "ANCHOR_NOT_UNIQUE"
    err, r = one("edit_draft", {"piece": p["piece"], "base_revision": 1,
                                "edits": [{"old": "a 1:3 gtr s1f0 E4 1/4", "new": ""}]})
    assert err and r["code"] == "ANCHOR_MISSING" and r["nearest_lines"]
    err, r = one("edit_draft", {"piece": p["piece"], "base_revision": 1,
                                "edits": [{"old": "a 1:1 gtr s1f0 E4 1/4", "new": "a 1:1 gtr s1f0 E4 quarter"}]})
    assert err and r["code"] == "INVALID_SCORE" and r["findings"][0]["code"] == "INV_PARSE"
    err, r = one("read_draft", {"piece": p["piece"]})
    assert r["revision"] == 1  # nothing changed


def test_section_write_and_restore():
    _, p = one("create_piece", {"title": "x", "text": START})
    pid = p["piece"]
    one("save_version", {"piece": pid, "message": "v1"})
    err, r = one("write_draft", {"piece": pid, "base_revision": 1, "section": "a",
                                 "text": "section a bars=1\na 1:1 gtr s1f0 E4 3/4\n"})
    assert not err and r["report"]["valid"]
    err, r = one("read_draft", {"piece": pid, "section": "a"})
    assert r["text"] == "section a bars=1\na 1:1 gtr s1f0 E4 3/4\n"
    err, r = one("restore_version", {"piece": pid, "version": 1, "base_revision": 2})
    assert not err and r["revision"] == 3
    err, r = one("read_draft", {"piece": pid})
    assert r["text"] == START
