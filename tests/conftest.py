import os

import pytest

os.environ.setdefault("SALIERI_ALLOWED_HOSTS", "testserver")  # Starlette's TestClient host name


@pytest.fixture(autouse=True)
def _provider_key(monkeypatch):
    """Turns need a provider key to start; tests fake every runner, so any value will do."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
