"""Self-hosted install plumbing: the doctor runs and reports, and encode fails clearly
without ffmpeg instead of pointing at a machine-specific fallback path."""
import salieri.doctor as doctor
import salieri.render as render


def test_doctor_runs_clean_here(capsys):
    # On a dev machine with samples + ffmpeg this must be green; the lines are the contract
    # an installing agent reads, so assert the shape, not just the exit code.
    assert doctor.main() == 0
    out = capsys.readouterr().out
    assert "PASS python" in out
    assert "PASS expanded instruments" in out
    assert "PASS render encode" in out
    assert out.strip().endswith("all required checks passed")


def test_encode_without_ffmpeg_says_how_to_fix(monkeypatch, tmp_path):
    monkeypatch.setattr(render, "FFMPEG", None)
    try:
        render.encode(render.np.zeros((16, 2), dtype=render.np.float32), tmp_path / "x")
        raise AssertionError("encode should refuse without ffmpeg")
    except RuntimeError as e:
        assert "ffmpeg" in str(e) and "doctor" in str(e)
