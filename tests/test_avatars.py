"""Speaker avatars: drawn defaults, uploaded raster pictures, reset."""
import base64
import importlib

import pytest
from fastapi.testclient import TestClient

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import salieri.app as app_mod
    return TestClient(importlib.reload(app_mod).app)


def test_defaults_are_drawn_svgs(client):
    for role in ("user", "assistant"):
        r = client.get(f"/api/avatar/{role}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert b"<svg" in r.content
    assert client.get("/api/avatar/system").status_code == 404
    assert client.get("/api/settings").json()["avatars"] == {"user": False, "assistant": False}


def test_upload_then_reset(client):
    url = "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert client.put("/api/avatar/assistant", json={"image": url}).json() == {"custom": True}
    r = client.get("/api/avatar/assistant")
    assert r.headers["content-type"] == "image/png" and r.content == PNG
    assert client.get("/api/settings").json()["avatars"] == {"user": False, "assistant": True}
    # the avatar never leaks into the settings payload itself
    assert "avatar:assistant" not in client.get("/api/settings").json()
    assert client.put("/api/avatar/assistant", json={"image": ""}).json() == {"custom": False}
    assert client.get("/api/avatar/assistant").headers["content-type"].startswith("image/svg+xml")


def test_bad_uploads_are_refused(client):
    svg = "data:image/svg+xml;base64," + base64.b64encode(b"<svg onload='x()'/>").decode()
    big = "data:image/png;base64," + base64.b64encode(b"\0" * 400_000).decode()
    for body in ({"image": svg}, {"image": big}, {"image": "http://x/y.png"}, {"image": 3}, {}):
        assert client.put("/api/avatar/user", json=body).status_code == 400, body
    assert client.put("/api/avatar/nobody", json={"image": ""}).status_code == 404
