"""The agent composer: candidates are saved workspace versions, submitted by ref; the app turns them into
proposals. The harness is replaced by a scripted runner that makes the same workspace calls an agent would."""
import importlib

import pytest

from salieri.agent_composer import NO_SUBMIT, compose_agent
from salieri.api.workspace import Workspace
from salieri.composer import Tier
from salieri.runner import RunResult

TIER = Tier("claude-opus-5-5", "medium", 3, 128000)
DRAFT = """salieri-score 0.1
title "Song"
tempo 90
meter 4/4
part keys piano

section a bars=1
a 1:1 keys C4 1/2
a 1:3 keys E4 1/2
"""


class ScriptedRunner:
    """Forks a variant, writes it, saves it, submits a bad ref (refused), then a good one."""

    def __init__(self, ws, pid, tag, submit=True, usage=True):
        self.ws, self.pid, self.tag, self.do_submit, self.usage = ws, pid, tag, submit, usage
        self.spec, self.answers = None, []

    def run(self, spec, on_event):
        self.spec = spec
        if self.usage:
            on_event("usage", {"model": "claude-opus-5-5", "usage": {"input_tokens": 1000, "output_tokens": 500},
                               "id": "m1"})
        on_event("tool", {"name": "fork_variant"})
        r = self.ws.fork_variant(self.pid, None, f"{self.tag}a")
        self.ws.write_draft(self.pid, f"{self.tag}a", r["revision"], DRAFT, None)
        self.ws.save_version(self.pid, f"{self.tag}a", "first", None)
        if self.do_submit:
            submit = spec.app_tools[0].handler
            self.answers.append(submit({"reply": "Here.", "candidates": [
                {"ref": f"{self.pid}/{self.tag}a", "title": "T", "idea": "I"}]}))
            self.answers.append(submit({"reply": "Here.", "candidates": [
                {"ref": f"{self.pid}/{self.tag}a@1", "title": "T", "idea": "I", "playing": "Easy."}]}))
        return RunResult("done", 0.02, 5, "completed")


@pytest.fixture
def ws(tmp_path):
    return Workspace(tmp_path / "mcp.db")


def test_submit_takes_saved_valid_versions_only(ws):
    pid = ws.create_piece("Song", None)["piece"]
    runner = ScriptedRunner(ws, pid, "t1")
    logged, steps = [], []
    res = compose_agent("ctx", "write a tune", TIER, "", ws, pid, "t1", {}, progress=steps.append,
                        on_usage=logged.append, runner=runner)
    assert runner.answers[0][1] is True and "saved version" in runner.answers[0][0]
    assert runner.answers[1] == ("Submitted. The turn is done; stop here.", False)
    assert res.reply == "Here." and len(res.candidates) == 1
    cand = res.candidates[0]
    assert cand["ref"] == f"{pid}/t1a@1" and cand["score"]["format"] == "salieri-score/0.1"
    assert logged[0].input == 1000 and res.usage.output == 500 and "Starting…" in steps
    assert "t1a, t1b, t1c" in runner.spec.prompt and "Draft text" in runner.spec.system


def test_no_submit_gives_an_honest_reply(ws):
    pid = ws.create_piece("Song", None)["piece"]
    res = compose_agent("ctx", "x", TIER, "", ws, pid, "t1", {}, runner=ScriptedRunner(ws, pid, "t1", submit=False))
    assert res.reply == NO_SUBMIT and res.candidates == []


def test_app_turn_with_agent_composer(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.setenv("SALIERI_COMPOSER", "agent")
    monkeypatch.setenv("SALIERI_FAST_LANE", "0")  # one lane here; the two-lane turn has its own test
    import salieri.app as app_mod
    app_mod = importlib.reload(app_mod)
    monkeypatch.setattr(app_mod, "render", lambda score: __import__("numpy").zeros(10, dtype="float32"))
    monkeypatch.setattr(app_mod, "encode", lambda audio, stem: (stem.parent.mkdir(parents=True, exist_ok=True),
                                                                 stem.with_suffix(".mp3").write_bytes(b"x"),
                                                                 stem.with_suffix(".mp3"))[2])
    sess = app_mod.store.new_session(app_mod.USER)
    made = {}

    def fake_runner_factory():
        class R:
            def run(self, spec, on_event):
                ws = Workspace(app_mod.MCP_DB)
                pid = spec.prompt.split("Workspace piece: ")[1].split(".")[0]
                tag = spec.prompt.split("variant names: ")[1].split("a,")[0]
                made["pid"] = pid
                return ScriptedRunner(ws, pid, tag).run(spec, on_event)
        return R()
    import salieri.agent_composer as ac
    monkeypatch.setattr(ac, "ClaudeAgentRunner", fake_runner_factory)
    jid = app_mod.store.new_job(sess["id"])
    app_mod._run_turn(jid, sess["id"], "write a tune")
    assert app_mod.store.job(jid)["status"] == "done"
    props = app_mod.store.proposals(sess["id"])
    assert len(props) == 1 and props[0]["report"]["ref"] == f"{made['pid']}/t1a@1"
    assert props[0]["audio"] and props[0]["midi"]
    d = app_mod.get_session(sess["id"])
    rep = d["proposals"][props[0]["id"]]["report"]
    assert rep["notation"] is True and rep["tab"] is None
    # keeping it, then the next turn: the kept version is saved as main's newest version and given by ref
    app_mod.keep(props[0]["id"])
    ws, mcp_piece, kept, tag = app_mod._prepare_workspace(sess["id"])
    assert kept == 1 and tag == "t2" and mcp_piece == made["pid"]
    assert f"Kept version: {mcp_piece}/main@1" in app_mod._context(sess["id"], mcp=(mcp_piece, kept))
    importlib.reload(app_mod)


def test_harness_cost_gap_is_logged(ws):
    pid = ws.create_piece("Reach", None)["piece"]
    logged = []
    res = compose_agent("ctx", "x", TIER, "", ws, pid, "t1", {}, on_usage=logged.append,
                        runner=ScriptedRunner(ws, pid, "t1"))
    assert abs(sum(u.cost_usd for u in logged) - 0.02) < 1e-9
    assert abs(res.usage.cost_usd - 0.02) < 1e-9


def test_app_turn_streams_a_presented_candidate(tmp_path, monkeypatch):
    """A presented candidate is rendered and on the page before the composer finishes; submit reuses it."""
    import time as _time
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.setenv("SALIERI_COMPOSER", "agent")
    monkeypatch.setenv("SALIERI_FAST_LANE", "0")  # one lane here; the two-lane turn has its own test
    import salieri.app as app_mod
    app_mod = importlib.reload(app_mod)
    monkeypatch.setattr(app_mod, "render", lambda score: __import__("numpy").zeros(10, dtype="float32"))
    monkeypatch.setattr(app_mod, "encode", lambda audio, stem: (stem.parent.mkdir(parents=True, exist_ok=True),
                                                                 stem.with_suffix(".mp3").write_bytes(b"x"),
                                                                 stem.with_suffix(".mp3"))[2])
    sess = app_mod.store.new_session(app_mod.USER)
    seen = {}

    def fake_runner_factory():
        class R:
            def run(self, spec, on_event):
                ws = Workspace(app_mod.MCP_DB)
                pid = spec.prompt.split("Workspace piece: ")[1].split(".")[0]
                tag = spec.prompt.split("variant names: ")[1].split("a,")[0]
                assert "present" in spec.system
                r = ws.fork_variant(pid, None, f"{tag}a")
                ws.write_draft(pid, f"{tag}a", r["revision"], DRAFT, None)
                ws.save_version(pid, f"{tag}a", "first", None)
                present = next(t for t in spec.app_tools if t.name == "present").handler
                on_event("tool", {"name": "present", "input": {"ref": f"{pid}/{tag}a@1"}})
                seen["present"] = present({"ref": f"{pid}/{tag}a@1", "title": "Early", "idea": "I"})
                for _ in range(100):  # the page can see it while the composer is still working
                    res = (app_mod.store.job(jid) or {}).get("result") or {}
                    if res.get("ready") == 1:
                        break
                    _time.sleep(0.02)
                seen["result"] = res
                submit = next(t for t in spec.app_tools if t.name == "submit").handler
                seen["submit"] = submit({"reply": "Here.", "candidates": [
                    {"ref": f"{pid}/{tag}a@1", "title": "Final title", "idea": "I"}]})
                return RunResult("done", 0.01, 3, "completed")
        return R()
    import salieri.agent_composer as ac
    monkeypatch.setattr(ac, "ClaudeAgentRunner", fake_runner_factory)
    jid = app_mod.store.new_job(sess["id"])
    app_mod._run_turn(jid, sess["id"], "write a tune")
    assert seen["present"][1] is False and seen["result"]["ready"] == 1 and seen["result"]["message_id"]
    assert seen["result"]["detail"] == "A is ready"
    props = app_mod.store.proposals(sess["id"])
    assert len(props) == 1 and props[0]["label"] == "A" and props[0]["title"] == "Early"
    msg = [m for m in app_mod.store.messages(sess["id"]) if m["role"] == "assistant"][0]
    assert msg["text"] == "Here." and msg["data"]["pending"] is False and msg["data"]["candidates"] == [props[0]["id"]]
    timing = msg["data"]["timing"]
    assert timing["present A"] <= timing["audio A"] <= timing["done"]
    assert app_mod.store.job(jid)["status"] == "done"
    importlib.reload(app_mod)


class LaneRunner:
    """Writes one candidate in the given variant, presents it (optionally), and submits it."""

    def __init__(self, ws, pid, variant, reply, present=True, delay=0.0):
        self.ws, self.pid, self.variant, self.reply, self.present, self.delay = ws, pid, variant, reply, present, delay
        self.spec = None

    def run(self, spec, on_event):
        import time as _time
        self.spec = spec
        _time.sleep(self.delay)
        on_event("usage", {"model": spec.model, "usage": {"input_tokens": 100, "output_tokens": 50}, "id": "m"})
        r = self.ws.fork_variant(self.pid, None, self.variant)
        tempo = 90 + ord(self.variant[-1]) - ord("a")  # each lane's candidate is different music
        self.ws.write_draft(self.pid, self.variant, r["revision"], DRAFT.replace("tempo 90", f"tempo {tempo}"), None)
        self.ws.save_version(self.pid, self.variant, "v", None)
        cand = {"ref": f"{self.pid}/{self.variant}@1", "title": self.variant, "idea": "I"}
        tools = {t.name: t.handler for t in spec.app_tools}
        if self.present:
            assert tools["present"](cand)[1] is False
        assert tools["submit"]({"reply": self.reply, "candidates": [cand]})[1] is False
        return RunResult("done", 0.0, 3, "completed")


def test_fast_lane_writes_a_while_main_writes_the_rest(ws):
    pid = ws.create_piece("Song", None)["piece"]
    fast = Tier("claude-sonnet-5-5", "medium", 1, 128000)
    main_r = LaneRunner(ws, pid, "t1b", "Main reply.", present=True, delay=0.2)
    fast_r = LaneRunner(ws, pid, "t1a", "Fast reply.", present=True)
    shown = []
    res = compose_agent("ctx", "write a tune", TIER, "", ws, pid, "t1", {}, runner=main_r, fast_runner=fast_r,
                        fast=fast, on_present=lambda c: shown.append(c["ref"]))
    assert shown == [f"{pid}/t1a@1", f"{pid}/t1b@1"]  # the fast lane is heard first
    assert [c["ref"] for c in res.candidates] == [f"{pid}/t1a@1", f"{pid}/t1b@1"]
    assert res.reply == "Main reply."  # the main lane speaks for the turn
    assert fast_r.spec.model == "claude-sonnet-5-5" and "variant t1a" in fast_r.spec.prompt
    assert "t1b, t1c" in main_r.spec.prompt and "t1a" in main_r.spec.prompt
    assert res.usage.input == 200 and res.rounds == 6


def test_fast_lane_keeps_its_candidate_when_main_fails(ws):
    pid = ws.create_piece("Song", None)["piece"]
    fast = Tier("claude-sonnet-5-5", "medium", 1, 128000)

    class Fails:
        def run(self, spec, on_event):
            return RunResult("", 0.0, 1, "error", "boom")
    res = compose_agent("ctx", "x", TIER, "", ws, pid, "t1", {}, runner=Fails(),
                        fast_runner=LaneRunner(ws, pid, "t1a", "F"), fast=fast, on_present=lambda c: None)
    assert len(res.candidates) == 1 and res.reply.startswith("Here's a first idea")


def test_fast_tier_only_above_sonnet(monkeypatch):
    from salieri.composer import fast_tier_for
    assert fast_tier_for(20) is None and fast_tier_for(50).model == "claude-sonnet-5-5"
    monkeypatch.setenv("SALIERI_FAST_LANE", "0")
    assert fast_tier_for(50) is None


def test_submit_presents_unpresented_candidates_at_once(ws):
    pid = ws.create_piece("Song", None)["piece"]
    shown = []
    r = LaneRunner(ws, pid, "t1a", "R", present=False)
    res = compose_agent("ctx", "x", TIER, "", ws, pid, "t1", {}, runner=r, on_present=lambda c: shown.append(c["ref"]))
    assert shown == [f"{pid}/t1a@1"] and len(res.candidates) == 1


def test_harness_total_wins_when_it_is_lower(ws):
    pid = ws.create_piece("Song", None)["piece"]

    class Cheap(LaneRunner):
        def run(self, spec, on_event):
            on_event("usage", {"model": spec.model, "usage": {"input_tokens": 0, "output_tokens": 100000},
                               "id": "x"})
            super().run(spec, on_event)
            return RunResult("done", 0.5, 3, "completed")
    res = compose_agent("ctx", "x", TIER, "", ws, pid, "t1", {}, runner=Cheap(ws, pid, "t1a", "R", present=False))
    assert abs(res.usage.cost_usd - 0.5) < 1e-9


def test_explain_reaches_the_user_first_and_heads_the_reply(ws):
    pid = ws.create_piece("Song", None)["piece"]
    said, order = [], []

    class Explains(LaneRunner):
        def run(self, spec, on_event):
            tools = {t.name: t.handler for t in spec.app_tools}
            assert tools["explain"]({"text": "It moves from D minor to F major."})[1] is False
            assert tools["explain"]({"text": "again"})[1] is True  # once only
            return super().run(spec, on_event)
    res = compose_agent("ctx", "how does it work?", TIER, "", ws, pid, "t1", {},
                        runner=Explains(ws, pid, "t1a", "Here are two ways to hear it."),
                        on_present=lambda c: order.append("music"), on_say=lambda t: (said.append(t), order.append("said")))
    assert order[0] == "said" and said == ["It moves from D minor to F major."]
    assert res.reply == "It moves from D minor to F major.\n\nHere are two ways to hear it."


def test_bass_defaults_to_the_soft_layer():
    from salieri.render import _KF_DYN
    assert _KF_DYN["bass"][2] == "pp"


def test_the_same_music_is_never_offered_twice(ws):
    """Saved-piece duplication, 2026-12-10: both candidates were exact copies of the saved piece."""
    pid = ws.create_piece("Song", None)["piece"]
    out = {}

    class R:
        def run(self, spec, on_event):
            tools = {t.name: t.handler for t in spec.app_tools}
            for v in ("t1a", "t1b"):
                r = ws.fork_variant(pid, None, v)
                ws.write_draft(pid, v, r["revision"], DRAFT.replace('"Song"', f'"{v}"'), None)
                ws.save_version(pid, v, "copy", None)
            out["a"] = tools["present"]({"ref": f"{pid}/t1a@1", "title": "A", "idea": "I"})
            out["b"] = tools["present"]({"ref": f"{pid}/t1b@1", "title": "B", "idea": "I"})
            out["sub_dup"] = tools["submit"]({"reply": "x", "candidates": [
                {"ref": f"{pid}/t1a@1", "title": "A", "idea": "I"}, {"ref": f"{pid}/t1b@1", "title": "B", "idea": "I"}]})
            out["sub"] = tools["submit"]({"reply": "Here it is.", "candidates": [
                {"ref": f"{pid}/t1a@1", "title": "A", "idea": "I"}]})
            return RunResult("done", 0.0, 3, "completed")
    shown = []
    res = compose_agent("ctx", "play my saved piece", TIER, "", ws, pid, "t1", {}, runner=R(), on_present=shown.append)
    assert out["a"][1] is False and out["b"][1] is True and "same music" in out["b"][0]
    assert out["sub_dup"][1] is True and out["sub"][1] is False
    assert [c["ref"] for c in shown] == [f"{pid}/t1a@1"] and len(res.candidates) == 1


def test_a_simple_change_can_be_answered_by_a_alone(ws):
    """When A is the one right answer, the main lane adds nothing and A's words become the turn's reply."""
    pid = ws.create_piece("Song", None)["piece"]
    fast = Tier("claude-sonnet-5-5", "medium", 1, 128000)

    class StandsDown:
        def run(self, spec, on_event):
            assert "one clearly right answer" in spec.prompt
            submit = next(t for t in spec.app_tools if t.name == "submit").handler
            assert submit({"reply": "", "candidates": []})[1] is False
            return RunResult("done", 0.0, 1, "completed")
    res = compose_agent("ctx", "transpose it up a tone", TIER, "", ws, pid, "t1", {}, runner=StandsDown(),
                        fast_runner=LaneRunner(ws, pid, "t1a", "Up a whole step."), fast=fast,
                        on_present=lambda c: None)
    assert len(res.candidates) == 1 and res.reply == "Up a whole step."
