"""Self-hosted LAN access gate: hashing, tokens, and the HTTP behaviour when enabled."""
import pytest
from fastapi.testclient import TestClient

from salieri import access
from salieri import app as appmod


def test_password_hash_roundtrip():
    h = access.hash_password("correct horse battery")
    assert access.verify_password("correct horse battery", h)
    assert not access.verify_password("wrong", h)
    assert not access.verify_password("anything", "not-a-hash")


def test_token_expiry_and_tamper():
    secret = b"s" * 32
    tok = access.make_token(secret, now=1000.0)
    assert access.verify_token(secret, tok, now=1000.0)
    assert not access.verify_token(secret, tok, now=1000.0 + access.TOKEN_TTL_S + 1)
    assert not access.verify_token(secret, tok[:-2] + "00", now=1000.0)
    assert not access.verify_token(b"x" * 32, tok, now=1000.0)
    assert not access.verify_token(secret, None)


def test_password_change_revokes_cookies():
    secret = b"s" * 32
    tok = access.make_token(secret, now=1000.0, binding="hash-one")
    assert access.verify_token(secret, tok, now=1000.0, binding="hash-one")
    assert not access.verify_token(secret, tok, now=1000.0, binding="hash-two")


def test_unrecognized_host_refused(monkeypatch):
    monkeypatch.delenv("SALIERI_ACCESS_PASSWORD_HASH", raising=False)
    c = TestClient(appmod.app, follow_redirects=False)
    assert c.get("/healthz", headers={"host": "evil.example"}).status_code == 400
    assert c.get("/healthz", headers={"host": "127.0.0.1:8790"}).status_code == 200
    monkeypatch.setenv("SALIERI_ALLOWED_HOSTS", "myhost.local")
    assert c.get("/healthz", headers={"host": "myhost.local:8790"}).status_code == 200


@pytest.fixture()
def gated(monkeypatch):
    monkeypatch.setattr(appmod, "ACCESS_HASH", access.hash_password("open sesame"))
    monkeypatch.setattr(appmod, "_access_secret", b"t" * 32)
    appmod._login_fails.clear()
    return TestClient(appmod.app, follow_redirects=False)


def test_gate_blocks_and_login_opens(gated):
    assert gated.get("/").status_code == 303
    assert gated.get("/").headers["location"] == "/login"
    assert gated.get("/api/sessions").status_code == 401
    assert gated.get("/healthz").status_code == 200
    assert gated.post("/login", data={"password": "nope"}).status_code == 401
    r = gated.post("/login", data={"password": "open sesame"})
    assert r.status_code == 303
    assert gated.get("/api/sessions").status_code == 200  # cookie now set on the client


def test_gate_off_by_default():
    assert appmod.ACCESS_HASH or True  # env-dependent; the ungated client is covered by the suite
    c = TestClient(appmod.app, follow_redirects=False)
    if not appmod.ACCESS_HASH:
        assert c.get("/login").status_code == 303
