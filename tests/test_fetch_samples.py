"""The sample downloader's containment and pinning rules (no network in tests)."""
import importlib.util
import pathlib

_spec = importlib.util.spec_from_file_location(
    "fetch_samples", pathlib.Path(__file__).parent.parent / "scripts" / "fetch_samples.py")
assert _spec and _spec.loader
fetch_samples = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetch_samples)


def test_manifest_paths_cannot_escape(tmp_path):
    assert fetch_samples.sample_path(tmp_path, "ogg/C4_01.ogg") == tmp_path / "ogg" / "C4_01.ogg"
    assert fetch_samples.sample_path(tmp_path, "../evil.ogg") is None
    assert fetch_samples.sample_path(tmp_path, "/abs/evil.ogg") is None
    assert fetch_samples.sample_path(tmp_path, "ogg/../../evil.ogg") is None
    assert fetch_samples.sample_path(tmp_path, "ogg/not-audio.txt") is None


def test_meta_upstream_is_pinned_not_main():
    assert fetch_samples.META_COMMIT in fetch_samples.REPO
    assert "/main/" not in fetch_samples.REPO
    assert set(fetch_samples.META_SUMS_SHA256) == set(fetch_samples.INSTRUMENTS)
