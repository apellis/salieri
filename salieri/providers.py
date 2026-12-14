"""Model providers: which company's models compose, which model, and how hard it reasons.

The user picks a provider (Anthropic, OpenAI, or any OpenAI-compatible server), a model from that provider's own
model list, and a reasoning level. Those choices are a ceiling, not a floor (owner decision, 2026-12-11): the composer may
use a cheaper model or less reasoning where that fits (the fast first take), never more.

API keys are secrets: they live in the store's secrets table, are never sent back to the page (only whether one is
set and its last four characters), and fall back to the server's environment (ANTHROPIC_API_KEY, OPENAI_API_KEY).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

import httpx

PROVIDERS = {
    "anthropic": {"name": "Anthropic", "env": "ANTHROPIC_API_KEY", "base_url": "https://api.anthropic.com/v1"},
    "openai": {"name": "OpenAI", "env": "OPENAI_API_KEY", "base_url": "https://api.openai.com/v1"},
    "openai_compatible": {"name": "OpenAI-compatible", "env": None, "base_url": None},
}
DEFAULT = {"provider": "anthropic", "model": "claude-opus-5-5", "reasoning": "medium"}

# One reasoning scale for every provider, weakest first. Anthropic calls it effort (low..max; "off" is thinking
# disabled); OpenAI calls it reasoning_effort (none, minimal, low..max). A model supports a subset.
LEVELS = ["off", "minimal", "low", "medium", "high", "xhigh", "max"]
OPENAI_EFFORT = {"off": "none"}  # the rest share names
# OpenAI's model list says nothing about reasoning. Its reasoning models are the o-series and GPT-5 onward; every
# one of them takes low, medium and high, so those are the levels offered. If a request is refused anyway, the
# runner retries without the setting rather than failing the turn.
OPENAI_REASONING = re.compile(r"^(o\d|gpt-[5-9]|gpt-\d{2})")
OPENAI_LEVELS = ["low", "medium", "high"]
# Models in an OpenAI model list that can't hold a tool-using conversation.
OPENAI_NOT_CHAT = re.compile(r"embed|whisper|tts|dall-e|image|audio|realtime|moderation|transcribe|search|sora|"
                             r"davinci|babbage|computer-use|-instruct", re.I)
# Anthropic's ladder of model lines, cheapest first: the fast lane only ever steps down it.
ANTHROPIC_LINES = ["haiku", "sonnet", "opus", "fable", "mythos"]
MODEL_LIST_TTL = 6 * 3600


class ProviderError(Exception):
    """Something the user can fix (a missing key, a wrong URL); the message says what to do."""


# What a real secret key starts with, per provider. The classic first-run mistake is pasting
# a key *identifier* (or the wrong provider's key); catching the shape locally turns a baffling
# "refused (401)" into an instruction. OpenAI-compatible servers mint their own shapes: unchecked.
KEY_PREFIX = {"openai": ("sk-", "OpenAI keys start with sk- (usually sk-proj-). A key ID from "
                          "the dashboard is not the secret: create a secret key and paste the "
                          "value shown once, in full."),
              "anthropic": ("sk-ant-", "Anthropic keys start with sk-ant-. Paste the full "
                            "secret shown when the key was created.")}


def key_shape_problem(provider: str, api_key: str | None) -> str | None:
    if not api_key or provider not in KEY_PREFIX:
        return None
    prefix, hint = KEY_PREFIX[provider]
    if api_key.startswith(prefix):
        return None
    return f"That doesn't look like a {PROVIDERS[provider]['name']} API key. {hint}"


@dataclass(frozen=True)
class Choice:
    provider: str
    model: str
    reasoning: str | None  # a level from LEVELS, or None when the model doesn't reason
    base_url: str | None
    api_key: str | None


def key_hint(key: str | None) -> str | None:
    return None if not key else ("…" + key[-4:] if len(key) > 8 else "set")


def clamp(level: str, supported: list[str] | None) -> str | None:
    """The strongest supported level at or below `level` (a ceiling), else the weakest supported one."""
    if not supported:
        return None
    rank = LEVELS.index(level) if level in LEVELS else LEVELS.index("medium")
    below = [lv for lv in supported if LEVELS.index(lv) <= rank]
    return max(below, key=LEVELS.index) if below else min(supported, key=LEVELS.index)


def _anthropic_levels(caps: dict | None, line: str | None) -> list[str] | None:
    if not caps:  # an older API answer without capabilities: every current Claude model takes these
        return ["low", "medium", "high"] if line else None
    eff = caps.get("effort") or {}
    levels = [lv for lv in LEVELS[2:] if (eff.get(lv) or {}).get("supported")] if eff.get("supported") else []
    disabled = (((caps.get("thinking") or {}).get("types") or {}).get("disabled") or {}).get("supported")
    if levels and disabled:
        levels = ["off"] + levels
    return levels or None


def fetch_models(provider: str, base_url: str | None, api_key: str | None, client: httpx.Client | None = None) -> list[dict]:
    """The provider's current model list: [{id, name, reasoning: [levels] | None, line?}], best-known first."""
    if provider not in PROVIDERS:
        raise ProviderError(f"unknown provider {provider!r}")
    if provider != "openai_compatible" and not api_key:
        raise ProviderError(f"Add an {PROVIDERS[provider]['name']} API key above, then refresh the list.")
    shape = key_shape_problem(provider, api_key)
    if shape:
        raise ProviderError(shape)
    if provider == "openai_compatible" and not base_url:
        raise ProviderError("Add the server's base URL above (for example http://host:11434/v1), then refresh.")
    url = (base_url or PROVIDERS[provider]["base_url"]).rstrip("/") + "/models"
    headers = ({"x-api-key": api_key, "anthropic-version": "2023-06-01"} if provider == "anthropic"
               else {"Authorization": f"Bearer {api_key}"} if api_key else {})
    params = {"limit": 1000} if provider == "anthropic" else None
    own = client is None
    client = client or httpx.Client(timeout=15)
    try:
        r = client.get(url, headers=headers, params=params)
    except httpx.HTTPError as e:
        raise ProviderError(f"Couldn't reach {url}: {type(e).__name__}. Check the base URL and that the server is "
                            "running.") from e
    finally:
        if own:
            client.close()
    if r.status_code in (401, 403):
        raise ProviderError(f"{PROVIDERS[provider]['name']} refused the API key ({r.status_code}). Check it and "
                            "save it again.")
    if r.status_code >= 400:
        raise ProviderError(f"{url} answered {r.status_code}. Check the base URL (it usually ends in /v1).")
    try:
        data = r.json().get("data") or []
    except (ValueError, AttributeError):
        raise ProviderError(f"{url} didn't answer with a model list. Check the base URL (it usually ends in /v1).")
    out = []
    for m in data:
        mid = str(m.get("id") or "")
        if not mid:
            continue
        if provider == "anthropic":
            if m.get("lifecycle") == "retired":
                continue
            out.append({"id": mid, "name": m.get("display_name") or mid, "line": m.get("line"),
                        "reasoning": _anthropic_levels(m.get("capabilities"), m.get("line"))})
        elif provider == "openai":
            if OPENAI_NOT_CHAT.search(mid):
                continue
            out.append({"id": mid, "name": mid, "created": m.get("created") or 0,
                        "reasoning": OPENAI_LEVELS if OPENAI_REASONING.match(mid) else None})
        else:  # the server doesn't say; offer the common levels and let the runner drop them if refused
            out.append({"id": mid, "name": mid, "reasoning": ["off", "low", "medium", "high"], "unsure": True})
    if provider == "openai":
        out.sort(key=lambda m: -m.pop("created"))
    return out


# ---- reading the user's choice from settings ----------------------------------------------------------------------

def api_key(store, user: str, provider: str) -> str | None:
    saved = store.secret(user, f"api_key:{provider}")
    if saved:
        return saved
    env = PROVIDERS.get(provider, {}).get("env")
    return os.environ.get(env) if env else None


def key_status(store, user: str) -> dict:
    out = {}
    for p, info in PROVIDERS.items():
        saved = store.secret(user, f"api_key:{p}")
        env = bool(info["env"] and os.environ.get(info["env"]))
        out[p] = {"saved": bool(saved), "hint": key_hint(saved), "server": env}
    return out


def cached_models(store, user: str, provider: str) -> dict:
    """{"models": [...], "fetched": epoch seconds or 0}"""
    return store.settings(user).get(f"models:{provider}") or {"models": [], "fetched": 0}


def refresh_models(store, user: str, provider: str, client: httpx.Client | None = None) -> dict:
    s = store.settings(user)
    got = {"models": fetch_models(provider, s.get("base_url") if provider == "openai_compatible" else None,
                                  api_key(store, user, provider), client), "fetched": time.time()}
    store.set_setting(user, f"models:{provider}", got)
    return got


def model_info(store, user: str, provider: str, model: str) -> dict | None:
    return next((m for m in cached_models(store, user, provider)["models"] if m["id"] == model), None)


def guess_levels(provider: str, model: str) -> list[str] | None:
    """Reasoning levels for a model not in the cached list (the list was never fetched, e.g. the default)."""
    if provider == "anthropic":
        return ["off", "low", "medium", "high", "xhigh", "max"] if model.startswith("claude-") else ["low", "medium", "high"]
    if provider == "openai":
        return OPENAI_LEVELS if OPENAI_REASONING.match(model) else None
    return ["off", "low", "medium", "high"]


def choice(store, user: str) -> Choice:
    s = store.settings(user)
    provider = s.get("provider") or DEFAULT["provider"]
    model, reasoning = s.get(f"model@{provider}"), s.get("reasoning")
    if not model and provider == "anthropic":  # never chose one: keep what the old cost slider picked
        from salieri.composer import tier_for
        legacy = tier_for(int(s.get("cost", 50)))
        model, reasoning = legacy.model, reasoning or legacy.effort
    if not model:  # a provider just switched to: its newest model, once the list is loaded
        model = next(iter(cached_models(store, user, provider)["models"]), {}).get("id") or ""
    info = model_info(store, user, provider, model)
    levels = info["reasoning"] if info else guess_levels(provider, model)
    return Choice(provider, model, clamp(reasoning or DEFAULT["reasoning"], levels),
                  s.get("base_url") if provider == "openai_compatible" else None, api_key(store, user, provider))


def runner_for(c: Choice):
    from salieri.runner import ClaudeAgentRunner, OpenAIAgentRunner
    if c.provider == "anthropic":  # None: the composer's default runner, on the server's own key
        return None if c.api_key == os.environ.get("ANTHROPIC_API_KEY") else ClaudeAgentRunner(c.api_key)
    return OpenAIAgentRunner(c.api_key, c.base_url, "responses" if c.provider == "openai" else "chat")


def problem(c: Choice) -> str | None:
    """Why a turn can't start with this choice, in words that say what to do; None when it can."""
    name = PROVIDERS[c.provider]["name"]
    if c.provider != "openai_compatible" and not c.api_key:
        # Provider-neutral: on a first run the "selected" provider is just the default, and
        # naming it reads as if the user had chosen (or should choose) that provider.
        return "No API key is set. Add one in Settings, or choose another provider there."
    shape = key_shape_problem(c.provider, c.api_key)
    if shape:
        return shape + " Fix it in Settings."
    if c.provider == "openai_compatible" and not c.base_url:
        return "The OpenAI-compatible provider needs a base URL. Add it in Settings, or switch provider."
    if not c.model:
        return f"No {name} model is chosen. Open Settings, refresh the model list and pick one."
    return None


def fast_choice(store, user: str, main: Choice) -> Choice | None:
    """A cheaper, quicker lane for the first take, never above the user's ceiling; None when the chosen model is the
    quick one already. Anthropic: a Sonnet at medium reasoning (or less) under an Opus or Fable. Other providers: the
    same model at its lowest reasoning level, since their model lists don't say which model is cheaper."""
    if os.environ.get("SALIERI_FAST_LANE", "1") == "0":
        return None
    if main.provider == "anthropic":
        models = cached_models(store, user, "anthropic")["models"]
        line = (model_info(store, user, "anthropic", main.model) or {}).get("line") or next(
            (ln for ln in ANTHROPIC_LINES if ln in main.model), None)
        if line not in ANTHROPIC_LINES or ANTHROPIC_LINES.index(line) <= ANTHROPIC_LINES.index("sonnet"):
            return None
        sonnet = next((m for m in models if m.get("line") == "sonnet"), None)  # the API lists newest first
        mid = sonnet["id"] if sonnet else "claude-sonnet-5-5"
        levels = sonnet["reasoning"] if sonnet else guess_levels("anthropic", mid)
        return Choice("anthropic", mid, clamp(min(main.reasoning or "medium", "medium", key=LEVELS.index), levels),
                      None, main.api_key)
    if not main.reasoning:
        return None
    info = model_info(store, user, main.provider, main.model)
    levels = info["reasoning"] if info else guess_levels(main.provider, main.model)
    low = min((lv for lv in levels or [] if lv != "off"), key=LEVELS.index, default=None)
    if low is None or LEVELS.index(low) >= LEVELS.index(main.reasoning):
        return None
    return Choice(main.provider, main.model, low, main.base_url, main.api_key)
