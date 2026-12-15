"""Self-hosted install plumbing: the doctor runs and reports, and encode fails clearly
without ffmpeg instead of pointing at a machine-specific fallback path."""
import io
import os
from pathlib import Path

import pytest

import salieri.doctor as doctor
import salieri.render as render
from salieri import soundfont


def test_doctor_runs_clean_here(capsys, monkeypatch, tmp_path):
    # On a dev machine with samples + ffmpeg this must be green; the lines are the contract
    # an installing agent reads, so assert the shape, not just the exit code.
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    status = doctor.main()
    out = capsys.readouterr().out
    assert status == 0, out
    assert "PASS python" in out
    assert "PASS expanded instruments" in out
    assert "PASS render encode" in out
    assert out.strip().endswith("all required checks passed")


def test_doctor_counts_only_failures_from_this_run(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    monkeypatch.setattr(doctor, "ROOT", tmp_path)  # No installed sample sets, even on a full install.
    for _ in range(2):
        assert doctor.main() == 1
        lines = capsys.readouterr().out.splitlines()
        failures = [line for line in lines if line.startswith("FAIL ")]
        assert any(line.startswith("FAIL samples meta-piano ") for line in failures)
        assert lines[-1] == f"doctor: {len(failures)} required check(s) failed"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Keep the real directory check and isolate it from the machine's audio and SDK setup."""
    var = tmp_path / "data"
    monkeypatch.setenv("SALIERI_VAR", str(var))
    monkeypatch.setattr(doctor, "ROOT", tmp_path)
    monkeypatch.setattr(doctor, "MODULES", [])
    monkeypatch.setattr(doctor, "SAMPLE_SETS", [])
    monkeypatch.setattr(doctor.shutil, "which", lambda name: name)

    def render_note(bank, tracks, sr, seconds_per_beat):
        for _, _, bus in tracks:
            bus.fill(0.1)

    def encode(audio, dest):
        dest.write_bytes(b"stub")
        return dest

    monkeypatch.setattr(soundfont, "render_parts", render_note)
    monkeypatch.setattr(render, "encode", encode)
    return var


def test_doctor_preserves_existing_probe_name(data_dir):
    data_dir.mkdir()
    existing = data_dir / ".doctor-write-test"
    existing.write_bytes(b"keep this")
    assert doctor.main() == 0
    assert list(data_dir.iterdir()) == [existing]
    assert existing.read_bytes() == b"keep this"


def _observe_probe(monkeypatch, data_dir, observe):
    # CPython's Path.open and both tempfile factories use io.open. Keep the real
    # opener, file and context manager, including their actual cleanup behavior.
    real_open = io.open

    def watched(path, *args, **kwargs):
        stream = real_open(path, *args, **kwargs)
        if stream.writable() and isinstance(path, (str, os.PathLike)):
            # tempfile passes the directory and an opener; Path.open passes the filename.
            if Path(path) == data_dir or Path(path).parent == data_dir:
                observe(stream)
        return stream

    monkeypatch.setattr(io, "open", watched)


def test_doctor_overlapping_probes(data_dir, monkeypatch):
    # Run the second check while the first file is open, without timing a race.
    opened, nested = [], []

    def overlap(stream):
        opened.append(os.fstat(stream.fileno()))
        if len(opened) == 1:
            nested.append(doctor.main())
            assert os.path.samestat(opened[0], os.fstat(stream.fileno()))

    _observe_probe(monkeypatch, data_dir, overlap)
    assert doctor.main() == 0
    assert nested == [0]
    assert len(opened) == 2 and not os.path.samestat(*opened)
    assert not list(data_dir.iterdir())


def test_doctor_flushes_data_in_selected_directory(data_dir, monkeypatch):
    sizes = []

    def observe_close(stream):
        close = stream.close

        def record_size():
            stream.close = close
            sizes.append(os.fstat(stream.fileno()).st_size)
            close()

        stream.close = record_size

    _observe_probe(monkeypatch, data_dir, observe_close)
    assert doctor.main() == 0
    assert len(sizes) == 1 and sizes[0] > 0  # Already written to the file before close.
    assert not list(data_dir.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX unlinked file semantics")
def test_doctor_has_no_replaceable_path_during_io(data_dir, monkeypatch):
    links = []

    def inspect_open_file(stream):
        links.append(os.fstat(stream.fileno()).st_nlink)

    _observe_probe(monkeypatch, data_dir, inspect_open_file)
    assert doctor.main() == 0
    assert links == [0]
    assert not list(data_dir.iterdir())


@pytest.mark.parametrize("operation", ["write", "flush", "close"])
def test_doctor_cleans_up_after_io_error(data_dir, monkeypatch, capsys, operation):
    data_dir.mkdir()
    other = data_dir / ".doctor-write-test-other"
    other.write_bytes(b"another probe")
    streams, errors = [], []

    def inject_failure(stream):
        streams.append(stream)
        original = getattr(stream, operation)

        def fail_once(*args):
            setattr(stream, operation, original)
            if operation == "write":
                original(args[0][:1])
            elif operation == "close":
                original()  # Even a late close error must not defer cleanup to GC.
            error = OSError(f"simulated {operation} failure")
            errors.append(error)
            raise error

        setattr(stream, operation, fail_once)

    _observe_probe(monkeypatch, data_dir, inject_failure)
    assert doctor.main() == 1
    out = capsys.readouterr().out
    assert "FAIL data dir writable" in out and f"simulated {operation} failure" in out
    assert len(errors) == 1 and errors[0].__traceback__ is not None
    assert len(streams) == 1 and streams[0].closed
    assert list(data_dir.iterdir()) == [other]
    assert other.read_bytes() == b"another probe"


def test_doctor_recovers_after_data_dir_failure(data_dir, capsys):
    data_dir.write_bytes(b"not a directory")
    assert doctor.main() == 1
    out = capsys.readouterr().out
    assert "FAIL data dir writable" in out and "doctor: 1 required check(s) failed" in out
    data_dir.unlink()
    assert doctor.main() == 0
    out = capsys.readouterr().out
    assert "PASS data dir writable" in out and "FAIL " not in out
    assert out.strip().endswith("all required checks passed")
    assert not list(data_dir.iterdir())


def test_encode_without_ffmpeg_says_how_to_fix(monkeypatch, tmp_path):
    monkeypatch.setattr(render, "FFMPEG", None)
    try:
        render.encode(render.np.zeros((16, 2), dtype=render.np.float32), tmp_path / "x")
        raise AssertionError("encode should refuse without ffmpeg")
    except RuntimeError as e:
        assert "ffmpeg" in str(e) and "doctor" in str(e)
