"""Request hygiene (cross-site requests, bodies, headers), the admin page, and the job lifecycle around cancel and
restart: a turn is never applied after it was cancelled, and a restart never runs a billed turn a second time."""
import importlib
import json
import pathlib
import re
import time

import pytest
from fastapi.testclient import TestClient

from salieri.composer import ComposerResult, Usage

HOST = "testserver"


@pytest.fixture
def app_mod(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.setenv("SALIERI_COMPOSER", "agent")
    monkeypatch.setenv("SALIERI_FAST_LANE", "0")
    import salieri.app as mod
    mod = importlib.reload(mod)
    yield mod
    importlib.reload(mod)


@pytest.fixture
def client(app_mod):
    return TestClient(app_mod.app)


# ---- cross-site requests -------------------------------------------------------------------------

def test_same_origin_json_post_is_accepted(client):
    r = client.post("/api/memory", json={"text": "likes fifths"}, headers={"origin": f"http://{HOST}",
                                                                           "sec-fetch-site": "same-origin"})
    assert r.status_code == 200


def test_cross_site_requests_are_refused(client, app_mod):
    before = len(app_mod.store.memories(app_mod.USER))
    for headers in ({"sec-fetch-site": "cross-site"}, {"origin": "https://evil.example"}, {"origin": "null"}):
        r = client.post("/api/memory", json={"text": "planted"}, headers=headers)
        assert r.status_code == 403, headers
    assert len(app_mod.store.memories(app_mod.USER)) == before


def test_form_and_text_bodies_are_refused(client, app_mod):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    for ctype in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"):
        r = client.post(f"/api/sessions/{sid}/messages", content=b'{"text": "spend money"}',
                        headers={"content-type": ctype})
        assert r.status_code == 415, ctype
    # a form with no fields still says it is a form
    assert client.post("/api/sessions", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 415
    assert app_mod.store.running_jobs(sid) == []


def test_forwarded_host_counts_only_behind_a_trusted_proxy(client, monkeypatch):
    h = {"origin": "https://dragon.example", "x-forwarded-host": "dragon.example"}
    assert client.post("/api/memory", json={"text": "a"}, headers=h).status_code == 403  # untrusted: ignored
    monkeypatch.setenv("SALIERI_TRUST_PROXY", "1")
    assert client.post("/api/memory", json={"text": "a"}, headers=h).status_code == 200
    monkeypatch.setenv("SALIERI_ALLOWED_HOSTS", "testserver,phone.example:8443")
    assert client.post("/api/memory", json={"text": "b"}, headers={"origin": "https://phone.example:8443"}).status_code == 200


def test_bodyless_post_and_reads_still_work(client):
    assert client.post("/api/sessions").status_code == 200
    assert client.get("/api/settings").status_code == 200


def test_security_headers(client):
    r = client.get("/healthz")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"


def test_claude_subprocess_env_is_scrubbed(monkeypatch):
    from salieri.runner import _claude_env
    monkeypatch.setenv("OPENAI_API_KEY", "other-provider-secret")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = _claude_env("sk-ant-turn-key", "/tmp/turn")
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-turn-key"
    assert env["OPENAI_API_KEY"] == "" and env["SSH_AUTH_SOCK"] == ""
    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/tmp/turn"
    assert env["CLAUDE_CONFIG_DIR"].startswith("/tmp/turn")


def test_claude_runner_options_disable_builtin_tools(monkeypatch):
    """Invariant 1: an SDK upgrade must not silently re-enable built-in tools."""
    import sys
    import types

    from salieri.runner import ClaudeAgentRunner, RunSpec

    captured = {}

    class Opts:
        def __init__(self, **kw):
            captured.update(kw)

    async def empty_query(prompt, options):
        captured["prompt"] = prompt
        return
        yield  # async generator

    fake = types.ModuleType("claude_agent_sdk")
    for attr, value in {
        "AssistantMessage": type("AssistantMessage", (), {}),
        "ResultMessage": type("ResultMessage", (), {}),
        "ToolUseBlock": type("ToolUseBlock", (), {}),
        "ClaudeAgentOptions": Opts,
        "create_sdk_mcp_server": lambda name, tools: {"name": name},
        "tool": lambda *a, **k: (lambda fn: fn),
        "query": empty_query,
    }.items():
        setattr(fake, attr, value)
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)

    spec = RunSpec(system="s", prompt="p", model="m", effort="low", mcp_env={})
    ClaudeAgentRunner("sk-ant-x").run(spec, lambda kind, data: None)
    assert captured["tools"] == []
    assert captured["allowed_tools"] == ["mcp__salieri", "mcp__app"]
    assert captured["strict_mcp_config"] is True and captured["setting_sources"] == []
    assert captured["permission_mode"] == "dontAsk"
    assert set(captured["mcp_servers"]) == {"salieri", "app"}


def test_non_object_bodies_are_400_not_500(client, app_mod):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    for path, method in ((f"/api/sessions/{sid}/messages", "post"), ("/api/settings", "put"), ("/api/memory", "post"),
                         ("/api/voice/usage", "post"), ("/api/lab/effort/answers", "post")):
        for body in (b"[1, 2]", b"not json", b'"text"'):
            r = client.request(method, path, content=body, headers={"content-type": "application/json"})
            assert r.status_code == 400, (path, body)


# ---- settings and voice usage --------------------------------------------------------------------

def test_settings_are_validated(client):
    assert client.put("/api/settings", json={"new_session_minutes": "45"}).json()["new_session_minutes"] == 45
    assert client.put("/api/settings", json={"auto_accept": "yes"}).status_code == 400
    assert client.put("/api/settings", json={"proactivity": "<b>"}).status_code == 400
    assert client.put("/api/settings", json={"cost": 500}).json()["cost"] == 100
    # one bad value changes nothing
    assert client.put("/api/settings", json={"cost": 10, "personal_memory": 3}).status_code == 400
    assert client.get("/api/settings").json()["cost"] == 100


def test_session_settings_unknown_session_is_404(client):
    assert client.put("/api/sessions/nope/settings", json={"personal_memory": False}).status_code == 404


def test_bad_voice_usage_cannot_break_the_usage_page(client, app_mod):
    assert client.post("/api/voice/usage", json={"usage": [1, 2]}).status_code == 400
    assert client.post("/api/voice/usage", json={"session_id": "<img src=x onerror=alert(1)>",
                                                 "usage": {"active_seconds": "lots"}}).status_code == 200
    # rows written before validation existed
    for raw in ('"just a string"', "[1]", "{not json", '{"active_seconds": null}', None):
        app_mod.store.x("insert into voice_usage (user_id, session_id, voice_session_id, usage, created) "
                        "values (?,?,?,?,?)", app_mod.USER, "s", "v", raw, time.time())
    r = client.get("/api/admin/usage")
    assert r.status_code == 200
    assert all(isinstance(v["active_seconds"], (int, float)) for v in r.json()["voice"])


def test_admin_page_escapes_every_cell():
    html = (pathlib.Path(__file__).resolve().parent.parent / "salieri" / "web" / "admin.html").read_text()
    assert "innerHTML" in html
    # every table cell goes through esc(); no raw interpolation of stored values
    assert re.search(r"<td>\$\{esc\(c\[1\]\(r\)\)\}</td>", html)
    assert "<th>${esc(c[0])}</th>" in html


def test_media_route_stays_inside_media(client, app_mod, tmp_path):
    (tmp_path / "media").mkdir(exist_ok=True)
    (tmp_path / "media2").mkdir()
    (tmp_path / "media2" / "secret.txt").write_text("x")
    assert client.get("/media/../media2/secret.txt").status_code == 404
    assert client.get("/media/%2e%2e/salieri.db").status_code == 404


# ---- model output ---------------------------------------------------------------------------------

def test_odd_model_output_is_cleaned_not_fatal(app_mod):
    res = ComposerResult(None, ["junk", {"title": 3, "idea": None, "score": "x"}], 7, ["not", "a dict"],
                         "one fact, not one per letter", Usage("m"), 1)
    res = app_mod._clean_result(res)
    assert res.reply == "" and res.adopt is None and res.piece == {}
    assert res.remember == ["one fact, not one per letter"]
    assert res.candidates == [{"title": "", "idea": "", "playing": "", "score": {}}]


def test_piece_memory_keeps_only_text(app_mod):
    pid = app_mod.store.new_piece(app_mod.USER, "P")
    app_mod.store.update_piece_memory(pid, {"intent": 5, "add_ideas": "slower", "add_rejected": [1, None, "loud"]})
    mem = app_mod.store.piece(pid)["memory"]
    assert not mem.get("intent") and mem["ideas"] == ["slower"] and mem["rejected"] == ["loud"]


# ---- job lifecycle --------------------------------------------------------------------------------

def _fake_turn(app_mod, monkeypatch, res, during=lambda: None):
    import salieri.agent_composer as ac

    def fake(*a, **k):
        during()
        return res
    monkeypatch.setattr(ac, "compose_agent", fake)


def test_a_cancel_cannot_be_overwritten(app_mod):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    jid = app_mod.store.new_job(sid)
    app_mod.store.set_job(jid, "cancelled")
    assert app_mod.store.set_job(jid, "thinking") is False
    assert app_mod.store.set_job(jid, "done") is False
    assert app_mod.store.job(jid)["status"] == "cancelled"


def test_a_turn_cancelled_while_composing_applies_nothing(app_mod, monkeypatch):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    jid = app_mod.store.new_job(sid, "remember this")
    before = len(app_mod.store.memories(app_mod.USER))
    res = ComposerResult("ok", [], None, {"intent": "changed"}, ["a new fact"], Usage("m"), 1)
    _fake_turn(app_mod, monkeypatch, res, during=lambda: app_mod.cancel_job(jid))
    app_mod._run_turn(jid, sid, "remember this")
    assert app_mod.store.job(jid)["status"] == "cancelled"
    assert len(app_mod.store.memories(app_mod.USER)) == before
    piece = app_mod.store.piece_for_session(sid, app_mod.USER)
    assert piece["memory"].get("intent") != "changed"


def test_cancel_is_refused_once_the_answer_is_being_applied(app_mod):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    jid = app_mod.store.new_job(sid)
    app_mod.store.set_job(jid, "rendering")
    assert app_mod.cancel_job(jid) == {"ok": False}
    assert app_mod.store.job(jid)["status"] == "rendering"


def test_a_new_message_supersedes_the_turn_in_flight(client, app_mod, monkeypatch):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    old = app_mod.store.new_job(sid, "first")
    app_mod.store.set_job(old, "thinking")
    started = []
    monkeypatch.setattr(app_mod, "_run_turn", lambda *a, **k: started.append(a))
    r = client.post(f"/api/sessions/{sid}/messages", json={"text": "second"})
    assert r.status_code == 200
    assert app_mod.store.job(old)["status"] == "cancelled"
    assert app_mod.store.job(r.json()["job"])["text"] == "second"


def test_restart_resumes_a_turn_that_never_reached_the_composer(app_mod, monkeypatch):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    jid = app_mod.store.new_job(sid, "write a waltz")
    ran = []
    monkeypatch.setattr(app_mod, "_run_turn", lambda *a: ran.append(a))
    app_mod._resume_interrupted_jobs()
    for _ in range(50):
        if ran:
            break
        time.sleep(0.01)
    assert ran and ran[0][:3] == (jid, sid, "write a waltz")


def test_restart_never_reruns_a_billed_turn(app_mod, monkeypatch):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    jid = app_mod.store.new_job(sid, "write a waltz")
    app_mod.store.add_message(sid, "user", "write a waltz")
    mid = app_mod.store.add_message(sid, "assistant", "", {"candidates": ["c1"], "pending": True})
    app_mod.store.start_attempt(jid)
    app_mod.store.set_job(jid, "thinking", result={"message_id": mid, "ready": 1})
    ran = []
    monkeypatch.setattr(app_mod, "_run_turn", lambda *a: ran.append(a))
    app_mod._resume_interrupted_jobs()
    time.sleep(0.05)
    assert ran == []
    assert app_mod.store.job(jid)["status"] == "error"
    msgs = app_mod.store.messages(sid)
    answer = next(m for m in msgs if m["id"] == mid)
    assert answer["data"]["pending"] is False and answer["text"]
    assert "Send your message again" in msgs[-1]["text"]
    app_mod._resume_interrupted_jobs()  # a second restart adds nothing
    assert len(app_mod.store.messages(sid)) == len(msgs)


def test_restart_skips_stale_turns(app_mod, monkeypatch):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    jid = app_mod.store.new_job(sid, "old ask")
    app_mod.store.x("update jobs set created=? where id=?", time.time() - 3600, jid)
    ran = []
    monkeypatch.setattr(app_mod, "_run_turn", lambda *a: ran.append(a))
    app_mod._resume_interrupted_jobs()
    time.sleep(0.05)
    assert ran == [] and app_mod.store.job(jid)["status"] == "error"


def test_one_job_is_never_billed_twice(app_mod, monkeypatch):
    sid = app_mod.store.new_session(app_mod.USER)["id"]
    jid = app_mod.store.new_job(sid, "hi")
    app_mod.store.start_attempt(jid)
    called = []
    _fake_turn(app_mod, monkeypatch, None, during=lambda: called.append(1))
    app_mod._run_turn(jid, sid, "hi")
    assert called == [] and app_mod.store.job(jid)["status"] == "error"


def test_old_jobs_table_gains_its_columns(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("create table jobs (id text primary key, session_id text, status text, error text, result text, "
                "created real, updated real)")
    con.execute("insert into jobs values ('j', 's', 'thinking', null, null, 0, 0)")
    con.commit()
    con.close()
    from salieri.store import Store
    st = Store(db)
    assert st.job("j")["attempts"] == 0 and st.start_attempt("j") == 1
    assert json.loads(json.dumps(st.job("j")))["text"] is None
