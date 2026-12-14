"""Voice plumbing: the server exchanges SDP with GPT-Live using client delegation, and never exposes the key."""
import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    import importlib
    import salieri.app as appmod
    importlib.reload(appmod)
    return appmod, TestClient(appmod.app)


def test_rejects_empty_offer(client):
    _, c = client
    assert c.post("/api/voice/session", json={"sdp": ""}).status_code == 400


def test_session_config_and_answer(client, monkeypatch):
    appmod, c = client
    sent = {}

    class FakeResp:
        status_code = 200
        def json(self):
            return {"session": {"id": "live_123"}, "transport": {"type": "webrtc", "sdp": "v=0 answer"}}

    class FakeClient:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, headers, json):
            sent.update(url=url, headers=headers, body=json)
            return FakeResp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    appmod.store.add_memory(appmod.USER, "Plays fingerpicked guitar", "test")
    r = c.post("/api/voice/session", json={"sdp": "v=0 offer"})
    assert r.status_code == 200
    assert r.json() == {"id": "live_123", "sdp": "v=0 answer"}
    assert "«redacted:sk-…»" not in r.text
    body = sent["body"]
    assert sent["url"].endswith("/v1/live/sessions")
    assert body["transport"] == {"type": "webrtc", "sdp": "v=0 offer"}
    assert body["session"]["model"] == "gpt-live-1.1"
    assert body["session"]["delegation"]["type"] == "client"
    # personal memory reaches the voice layer so it understands the user's own words
    assert "Plays fingerpicked guitar" in body["session"]["instructions"]


def test_voice_usage_logged(client):
    appmod, c = client
    c.post("/api/voice/usage", json={"session_id": "s1", "voice_session_id": "live_1",
                                     "usage": {"seconds": 90, "active_seconds": 60, "paused_seconds": 30}})
    v = c.get("/api/admin/usage").json()["voice"][0]
    assert (v["active_seconds"], v["paused_seconds"]) == (60, 30)
