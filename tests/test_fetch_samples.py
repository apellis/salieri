"""The sample downloader's containment and pinning rules (no network in tests)."""
import hashlib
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


def test_soundfont_is_installed_only_after_both_hashes_match(tmp_path, monkeypatch):
    bank = tmp_path / "musescore-general" / "MuseScore_General.sf3"
    license_ = bank.with_name("LICENSE.md")
    payloads = {bank.name: b"test soundfont bytes", "MuseScore_General_License.md": b"test notice"}
    monkeypatch.setattr(fetch_samples, "DEST", tmp_path)
    monkeypatch.setattr(fetch_samples, "SOUNDFONT_FILES", {
        bank.relative_to(tmp_path): (bank.name, hashlib.sha256(payloads[bank.name]).hexdigest()),
        license_.relative_to(tmp_path): ("MuseScore_General_License.md",
                                         hashlib.sha256(payloads["MuseScore_General_License.md"]).hexdigest()),
    })
    monkeypatch.setattr(fetch_samples, "get", lambda url: payloads[url.rsplit("/", 1)[1]])
    notice = payloads["MuseScore_General_License.md"]
    payloads["MuseScore_General_License.md"] = b"unexpected replacement"
    assert not fetch_samples.fetch_soundfont()
    assert not bank.exists()
    payloads["MuseScore_General_License.md"] = notice
    assert fetch_samples.fetch_soundfont()
    assert bank.read_bytes() == payloads[bank.name]
    assert license_.read_bytes() == notice
