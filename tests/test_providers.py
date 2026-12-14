"""Provider, model and reasoning settings: keys never reach the page, the old cost slider's choice carries over,
the model list comes from the provider, and the chosen model and reasoning are a ceiling the fast lane stays under."""
import importlib

import httpx
import pytest
from fastapi.testclient import TestClient

from salieri import providers
from salieri.store import Store


@pytest.fixture
def app_mod(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    import salieri.app as mod
    mod = importlib.reload(mod)
    yield mod
    importlib.reload(mod)


@pytest.fixture
def client(app_mod):
    return TestClient(app_mod.app)


ANTHROPIC_LIST = {"data": [
    {"id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "line": "opus", "lifecycle": "active",
     "capabilities": {"effort": {"supported": True, **{lv: {"supported": True} for lv in
                                                         ("low", "medium", "high", "xhigh", "max")}},
                      "thinking": {"supported": True, "types": {"disabled": {"supported": True}}}}},
    {"id": "claude-sonnet-5-5", "display_name": "Claude Sonnet 5.5", "line": "sonnet", "lifecycle": "active",
     "capabilities": {"effort": {"supported": True, **{lv: {"supported": lv != "max"} for lv in
                                                         ("low", "medium", "high", "xhigh", "max")}},
                      "thinking": {"supported": True, "types": {"disabled": {"supported": True}}}}},
    {"id": "claude-haiku-4-5", "display_name": "Old", "line": "haiku", "lifecycle": "retired", "capabilities": None},
]}
OPENAI_LIST = {"data": [{"id": "gpt-4.1", "created": 1}, {"id": "gpt-6.2-sol", "created": 3},
                        {"id": "text-embedding-3-large", "created": 2}, {"id": "gpt-realtime-2.1", "created": 4}]}


def mock(answer, status=200, seen=None):
    def handle(req):
        if seen is not None:
            seen.append(req)
        return httpx.Response(status, json=answer)
    return httpx.Client(transport=httpx.MockTransport(handle))


def test_defaults_keep_opus_medium(client):
    s = client.get("/api/settings").json()
    assert (s["provider"], s["model"], s["effective_reasoning"]) == ("anthropic", "claude-opus-5-5", "medium")


def test_old_cost_slider_choice_carries_over(client, app_mod):
    app_mod.store.set_setting(app_mod.USER, "cost", 80)  # Opus high under the old slider
    s = client.get("/api/settings").json()
    assert (s["model"], s["effective_reasoning"]) == ("claude-opus-5-5", "high")
    app_mod.store.set_setting(app_mod.USER, "cost", 5)
    assert client.get("/api/settings").json()["model"] == "claude-haiku-5-5"


def test_keys_never_come_back(client, app_mod):
    secret = "sk-ant-abcdefghijklmnop1234"
    s = client.put("/api/settings", json={"api_keys": {"anthropic": secret}}).json()
    assert secret not in str(s) and s["keys"]["anthropic"] == {"saved": True, "hint": "…1234", "server": True}
    assert secret not in client.get("/api/settings").text
    assert app_mod.store.secret(app_mod.USER, "api_key:anthropic") == secret
    assert providers.choice(app_mod.store, app_mod.USER).api_key == secret
    client.put("/api/settings", json={"api_keys": {"anthropic": ""}})
    assert client.get("/api/settings").json()["keys"]["anthropic"]["saved"] is False


def test_settings_validation(client):
    assert client.put("/api/settings", json={"provider": "gemini"}).status_code == 400
    assert client.put("/api/settings", json={"reasoning": "ultra"}).status_code == 400
    assert client.put("/api/settings", json={"base_url": "file:///etc/passwd"}).status_code == 400
    assert client.put("/api/settings", json={"api_keys": {"nope": "x"}}).status_code == 400
    assert client.put("/api/settings", json={"api_keys": "x"}).status_code == 400
    r = client.put("/api/settings", json={"base_url": "http://box:11434/v1/"})
    assert r.json()["base_url"] == "http://box:11434/v1"


def test_new_endpoints_refuse_cross_site(client):
    for path, body in (("/api/settings", {"api_keys": {"openai": "sk-x"}}), ("/api/models/refresh",
                                                                              {"provider": "openai"})):
        method = client.put if path == "/api/settings" else client.post
        assert method(path, json=body, headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert method(path, json=body, headers={"origin": "https://evil.example"}).status_code == 403
        assert method(path, content="provider=openai",
                      headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 415


def test_anthropic_model_list_and_levels():
    seen = []
    ms = providers.fetch_models("anthropic", None, "sk-ant-k", mock(ANTHROPIC_LIST, seen=seen))
    assert [m["id"] for m in ms] == ["claude-opus-5-5", "claude-sonnet-5-5"]  # retired ones left out
    assert ms[0]["reasoning"] == ["off", "low", "medium", "high", "xhigh", "max"]
    assert ms[1]["reasoning"] == ["off", "low", "medium", "high", "xhigh"]
    assert seen[0].headers["x-api-key"] == "sk-ant-k"


def test_openai_model_list_filters_and_marks_reasoning():
    ms = providers.fetch_models("openai", None, "sk-k", mock(OPENAI_LIST))
    assert [m["id"] for m in ms] == ["gpt-6.2-sol", "gpt-4.1"]  # newest first, no embeddings or realtime
    assert ms[0]["reasoning"] == ["low", "medium", "high"] and ms[1]["reasoning"] is None


def test_model_list_problems_say_what_to_do():
    with pytest.raises(providers.ProviderError, match="Add an OpenAI API key"):
        providers.fetch_models("openai", None, None)
    with pytest.raises(providers.ProviderError, match="base URL"):
        providers.fetch_models("openai_compatible", None, None)
    with pytest.raises(providers.ProviderError, match="refused the API key"):
        providers.fetch_models("openai", None, "sk-bad", mock({}, status=401))
    with pytest.raises(providers.ProviderError, match="/v1"):
        providers.fetch_models("openai_compatible", "http://box", None, mock({}, status=404))


def test_refresh_endpoint_reports_the_problem(client):
    client.put("/api/settings", json={"provider": "openai"})
    r = client.post("/api/models/refresh", json={"provider": "openai"})
    assert r.status_code == 400 and "Add an OpenAI API key" in r.json()["detail"]
    got = client.get("/api/models", params={"provider": "openai"}).json()
    assert got["models"] == [] and "API key" in got["problem"]


def test_switching_provider_remembers_each_model(client, app_mod, monkeypatch):
    real = providers.fetch_models
    monkeypatch.setattr(providers, "fetch_models", lambda p, b, k, c=None: real(p, b, k, mock(OPENAI_LIST))[:1])
    client.put("/api/settings", json={"api_keys": {"openai": "sk-test-0000000000"}})
    s = client.put("/api/settings", json={"provider": "openai"}).json()
    assert s["model"] == ""  # until the list is loaded
    client.post("/api/models/refresh", json={"provider": "openai"})
    s = client.get("/api/settings").json()
    assert s["model"] == "gpt-6.2-sol" and s["levels"] == ["low", "medium", "high"]
    s = client.put("/api/settings", json={"reasoning": "max"}).json()
    assert s["effective_reasoning"] == "high"  # a ceiling: the most this model has under it
    s = client.put("/api/settings", json={"provider": "anthropic"}).json()
    assert s["model"] == "claude-opus-5-5" and s["effective_reasoning"] == "max"


def test_turn_without_key_says_what_to_do(app_mod):
    app_mod.store.set_setting(app_mod.USER, "provider", "openai")
    sess = app_mod.store.new_session(app_mod.USER)
    jid = app_mod.store.new_job(sess["id"])
    app_mod._run_turn(jid, sess["id"], "write a tune")
    assert app_mod.store.job(jid)["status"] == "error"
    text = app_mod.store.messages(sess["id"])[-1]["text"]
    assert "No API key is set. Add one in Settings" in text
    assert "OpenAI" not in text and "Anthropic" not in text  # doesn't presume a provider


def test_key_shape_catches_a_key_id_pasted_as_the_secret():
    # The classic first-run mistake: a dashboard key identifier instead of the secret.
    for provider, bad in (("openai", "key_BVebxxxxxxxxMtjq"), ("anthropic", "sk-proj-abc")):
        problem = providers.key_shape_problem(provider, bad)
        assert problem is not None and "doesn't look like a" in problem
    assert providers.key_shape_problem("openai", "sk-proj-abc") is None
    assert providers.key_shape_problem("anthropic", "sk-ant-abc") is None
    assert providers.key_shape_problem("openai_compatible", "anything") is None
    try:
        providers.fetch_models("openai", None, "key_BVebxxxxxxxxMtjq")
        raise AssertionError("fetch_models should refuse a misshapen key before any request")
    except providers.ProviderError as e:
        assert "doesn't look like a" in str(e)


def test_changing_compatible_base_url_clears_its_key(app_mod):
    c = TestClient(app_mod.app)
    c.put("/api/settings", json={"base_url": "https://one.example/v1",
                                 "api_keys": {"openai_compatible": "key-for-one"}})
    assert app_mod.store.secret(app_mod.USER, "api_key:openai_compatible") == "key-for-one"
    c.put("/api/settings", json={"base_url": "https://two.example/v1"})
    assert app_mod.store.secret(app_mod.USER, "api_key:openai_compatible") is None
    # supplying a key for the new address in the same request keeps it
    c.put("/api/settings", json={"base_url": "https://three.example/v1",
                                 "api_keys": {"openai_compatible": "key-for-three"}})
    assert app_mod.store.secret(app_mod.USER, "api_key:openai_compatible") == "key-for-three"


def test_clamp_is_a_ceiling():
    assert providers.clamp("max", ["low", "medium", "high"]) == "high"
    assert providers.clamp("medium", ["low", "medium", "high"]) == "medium"
    assert providers.clamp("off", ["low", "medium"]) == "low"  # nothing below: the least it has
    assert providers.clamp("high", None) is None


def test_fast_lane_never_exceeds_the_ceiling(tmp_path):
    store = Store(tmp_path / "s.db")
    c = providers.Choice("anthropic", "claude-opus-5-5", "high", None, "k")
    assert providers.fast_choice(store, "u", c).model == "claude-sonnet-5-5"
    assert providers.fast_choice(store, "u", c).reasoning == "medium"
    low = providers.Choice("anthropic", "claude-opus-5-5", "low", None, "k")
    assert providers.fast_choice(store, "u", low).reasoning == "low"
    assert providers.fast_choice(store, "u", providers.Choice("anthropic", "claude-sonnet-5-5", "high", None, "k")) is None
    o = providers.Choice("openai", "gpt-6.2-sol", "high", None, "k")
    f = providers.fast_choice(store, "u", o)
    assert (f.model, f.reasoning) == ("gpt-6.2-sol", "low")
    assert providers.fast_choice(store, "u", providers.Choice("openai", "gpt-6.2-sol", "low", None, "k")) is None
    assert providers.fast_choice(store, "u", providers.Choice("openai", "gpt-4.1", None, None, "k")) is None


def test_runner_for_each_provider():
    from salieri.runner import ClaudeAgentRunner, OpenAIAgentRunner
    r = providers.runner_for(providers.Choice("openai_compatible", "m", None, "http://box/v1", None))
    assert isinstance(r, OpenAIAgentRunner) and r.api == "chat" and r.base_url == "http://box/v1"
    assert providers.runner_for(providers.Choice("openai", "m", None, None, "k")).api == "responses"
    assert isinstance(providers.runner_for(providers.Choice("anthropic", "m", None, None, "saved")), ClaudeAgentRunner)
