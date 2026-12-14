"""Composer spend: every round is logged as it is billed, turns stop at their budget, and a daily cap holds."""
import copy
from types import SimpleNamespace as NS

import pytest

from salieri import composer as composer_mod
from salieri.composer import OVER_BUDGET, REFUSED, TOO_LONG, Tier, compose

SCORE = {"parts": [{"id": "p", "instrument": "piano"}], "events": [{"part": "p", "t": 0, "d": 1, "notes": [{"p": "C4"}]}]}
TIER = Tier("claude-opus-5-5", "medium", 3, 32000)


def _usage(inp=1000, out=1000):
    return NS(input_tokens=inp, output_tokens=out, cache_read_input_tokens=0, cache_creation_input_tokens=0,
              model_dump=lambda: {})


class FakeClient:
    """Plays a fixed list of responses, one per round. A response is (content blocks, stop_reason) or an exception."""
    def __init__(self, rounds, usage=None):
        self.rounds, self.usage, self.sent = list(rounds), usage or _usage(), []
        self.messages = self

    def stream(self, **kw):
        self.sent.append(copy.deepcopy(kw["messages"]))  # a snapshot: the loop keeps appending to the list
        r = self.rounds.pop(0)
        if isinstance(r, Exception):
            raise r
        content, stop = r
        msg = NS(content=content, usage=self.usage, stop_reason=stop)

        class S:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def get_final_message(s): return msg
        return S()


def check(id_="c", scores=(SCORE,)):
    return ([NS(type="tool_use", id=id_, name="check_scores", input={"scores": list(scores)})], "tool_use")


def submit(id_="s", **cand):
    return ([NS(type="tool_use", id=id_, name="submit",
                input={"reply": "Here.", "candidates": [{"title": "T", "idea": "I", **cand}]})], "tool_use")


def run(rounds, **kw):
    logged = []
    client = FakeClient(rounds)
    res = compose("ctx", "ask", 50, "", client=client, tier=TIER, on_usage=logged.append, **kw)
    return res, logged, client


def test_each_round_logged_as_billed():
    res, logged, _ = run([check(), submit(score_ref=0)])
    assert len(res.candidates) == 1
    assert len(logged) == 2 and all(u.input == 1000 for u in logged)
    assert sum(u.cost_usd for u in logged) == pytest.approx(res.usage.cost_usd)


def test_usage_survives_an_error_in_a_later_round():
    logged = []
    with pytest.raises(RuntimeError):
        compose("ctx", "ask", 50, "", client=FakeClient([check(), RuntimeError("api down")]), tier=TIER,
                on_usage=logged.append)
    assert len(logged) == 1


def test_turn_stops_at_budget():
    # each round costs 1000*4 + 1000*20 per million = $0.024 on Opus
    res, logged, _ = run([check("a"), check("b"), check("c"), submit(score_ref=0)], budget_usd=0.04)
    assert res.reply == OVER_BUDGET and not res.candidates and len(logged) == 2


def test_refused_reply():
    assert run([([NS(type="text", text="")], "refusal")])[0].reply == REFUSED


def test_cut_off_reply_is_retried_in_smaller_pieces():
    cut = ([NS(type="tool_use", id="x", name="check_scores", input={"scores": []})], "max_tokens")
    res, logged, client = run([cut, check("a"), submit("s", score_ref=0)])
    assert len(res.candidates) == 1 and res.candidates[0]["score"] == SCORE
    assert len(logged) == 3  # the cut-off round is still billed and logged
    # the cut-off reply is never replayed; the model is told to work in smaller pieces instead
    second = client.sent[1]
    assert all(m["role"] == "user" for m in second[:1]) and len(second) == 1
    assert "output limit" in second[0]["content"][-1]["text"]


def test_repeated_cut_offs_end_with_actionable_advice():
    cut = ([NS(type="text", text="partial")], "max_tokens")
    res, _, client = run([cut, cut, cut])
    assert res.reply == TOO_LONG and "one version at a time" in res.reply
    assert len(client.sent) == 3


def test_score_ref_reaches_scores_from_earlier_checks():
    other = {**SCORE, "tempo_bpm": 70}
    res, _, _ = run([check("a", scores=[SCORE]), check("b", scores=[other]),
                     ([NS(type="tool_use", id="s", name="submit", input={"reply": "Two.", "candidates": [
                         {"title": "A", "idea": "I", "score_ref": 0}, {"title": "B", "idea": "I", "score_ref": 1}]})],
                      "tool_use")])
    assert [c["score"].get("tempo_bpm") for c in res.candidates] == [SCORE.get("tempo_bpm"), 70]


def test_submitted_content_is_not_mutated_before_replay():
    bad = {"parts": [{"id": "p", "instrument": "piano"}], "events": [{"part": "p", "notes": [{"p": "C9"}]}]}
    rejected = ([NS(type="tool_use", id="s1", name="submit", input={"reply": "Here.", "candidates": [
        {"title": "A", "idea": "I", "score_ref": 0}, {"title": "B", "idea": "I", "score": bad}]})], "tool_use")
    res, _, client = run([check(), rejected, submit("s2", score_ref=0)])
    assert res.candidates[0]["score"] == SCORE
    # the rejected submit is replayed to the model exactly as it wrote it
    replayed = client.sent[-1][3]["content"][0].input["candidates"][0]
    assert replayed == {"title": "A", "idea": "I", "score_ref": 0}


def test_daily_cap_blocks_new_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.setenv("SALIERI_DAILY_CAP_USD", "1")
    import importlib
    import salieri.app as appmod
    importlib.reload(appmod)
    sid = appmod.store.new_session(appmod.USER)["id"]
    appmod.store.log_usage(appmod.USER, sid, NS(model="claude-opus-5-5", input=0, output=0, cache_read=0,
                                                cache_write=0, cost_usd=1.5))
    called = []
    monkeypatch.setattr(appmod.composer_mod, "compose", lambda *a, **k: called.append(1))
    jid = appmod.store.new_job(sid)
    appmod._run_turn(jid, sid, "hello")
    assert not called
    assert appmod.store.job(jid)["status"] == "error"
    assert "daily cap" in appmod.store.messages(sid)[-1]["text"]
