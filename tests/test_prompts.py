"""App-wide prompts must stay user-neutral, and shipped code carries no one's personal
facts: no seeded memory, no per-person defaults. Facts about a person belong in that
person's own memory, created from their own use."""
import salieri.app as app_mod
from salieri.app import VOICE_INSTRUCTIONS
from salieri.composer import SYSTEM

PERSONAL = ["the user has", "the user likes", "user's favourite", " he ", " his "]


def test_prompts_are_user_neutral():
    for name, text in {"composer": SYSTEM, "voice": VOICE_INSTRUCTIONS}.items():
        hits = [w for w in PERSONAL if w.lower() in text.lower()]
        assert not hits, f"{name} prompt contains personal facts {hits}; move them to the user's memory"


def test_no_seeded_personal_memory():
    assert not hasattr(app_mod, "SEED_MEMORY"), "shipped code must not seed anyone's personal memory"
    assert app_mod.store.memories("brand-new-user") == []


def test_legacy_user_data_is_adopted_not_orphaned(tmp_path):
    from salieri.store import Store
    store = Store(tmp_path / "s.db")
    store.new_session("legacy-user")
    store.set_secret("legacy-user", "api_key:openai", "sk-x")
    assert store.adopt_legacy_user("local") == "legacy-user"
    assert store.sessions("local") and store.secret("local", "api_key:openai") == "sk-x"
    assert store.adopt_legacy_user("local") is None  # one-time only
