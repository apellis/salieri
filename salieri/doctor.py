"""`salieri doctor`: install smoke check for the self-hosted edition.

Prints one PASS/FAIL/WARN line per check and exits 1 if anything FAILs, so a human or
an installing agent can act on the output without improvising. No network, no API keys,
nothing written outside a temp file that is deleted afterwards.
"""
from __future__ import annotations

import importlib
import pathlib
import shutil
import sys
import tempfile
from fractions import Fraction

ROOT = pathlib.Path(__file__).resolve().parent.parent
SAMPLE_SETS = ["meta-piano", "meta-steel-guitar", "meta-nylon-guitar",
               "karoryfer-growlybass", "karoryfer-green-guitar", "jrhodes3d"]
MODULES = ["numpy", "soundfile", "soxr", "verovio", "mido", "fastapi", "httpx",
           "anthropic", "agents"]  # `agents` is the OpenAI Agents SDK


def main() -> int:
    failures = 0

    def _line(status: str, name: str, detail: str = "") -> None:
        nonlocal failures
        if status == "FAIL":
            failures += 1
        print(f"{status} {name}" + (f" — {detail}" if detail else ""), flush=True)

    print("Salieri doctor (self-hosted install check)")

    if sys.version_info >= (3, 13):
        v = ".".join(str(x) for x in sys.version_info[:3])
        _line("PASS", "python", v)
    else:
        _line("FAIL", "python", f"need >= 3.13, found {sys.version.split()[0]}; "
                                "run via `uv run` so the pinned interpreter is used")

    for mod in MODULES:
        try:
            importlib.import_module(mod)
            _line("PASS", f"module {mod}")
        except Exception as e:  # noqa: BLE001 - report, don't crash the checklist
            _line("FAIL", f"module {mod}", f"{type(e).__name__}: {e}; try `uv sync`")

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        _line("PASS", "ffmpeg", ffmpeg)
    else:
        _line("FAIL", "ffmpeg", "not on PATH; MP3 encoding needs it. Install ffmpeg "
                                "(or use the Docker install, which ships it)")

    samples = ROOT / "assets" / "samples"
    missing = []
    for name in SAMPLE_SETS:
        oggs = list((samples / name / "ogg").glob("*.ogg")) if (samples / name).is_dir() else []
        if oggs:
            _line("PASS", f"samples {name}", f"{len(oggs)} files")
        else:
            missing.append(name)
            _line("FAIL", f"samples {name}", "not installed")
    if missing:
        print("     fix: uv run python scripts/fetch_samples.py", flush=True)

    # Loading the library alone does not prove that this FluidSynth build can decode SF3.
    try:
        import numpy as np
        from salieri import soundfont
        from salieri.music.instrument_presets import SOUNDFONT_PRESETS
        from salieri.music.pitch import Pitch
        from salieri.music.score import Note
        from salieri.render import SR

        bus = np.zeros((SR, 2), dtype=np.float32)
        notes = [Note("horn", Fraction(0), Fraction(1, 2), Pitch.parse("G4"))]
        soundfont.render_parts(samples / soundfont.BANK_FILE,
                               [(SOUNDFONT_PRESETS["french_horn"].program, notes, bus)], SR, 1.0)
        if not np.isfinite(bus).all() or not np.any(bus):
            raise RuntimeError("French horn produced no usable audio")
    except (ImportError, RuntimeError, OSError) as e:
        _line("FAIL", "expanded instruments", str(e))
    else:
        _line("PASS", "expanded instruments", "FluidSynth rendered a French horn note from the sample bank")

    import claude_agent_sdk
    bundled = pathlib.Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    if bundled.is_file() or shutil.which("claude"):
        _line("PASS", "claude CLI", "needed only for the Anthropic composer")
    else:
        _line("WARN", "claude CLI", "not found; the Anthropic composer needs it "
                                    "(OpenAI-key use does not). Install Claude Code or use an OpenAI key")

    # One real encode through the same path the app uses (render.encode -> ffmpeg MP3).
    try:
        import numpy as np

        from salieri.render import encode
        with tempfile.TemporaryDirectory() as td:
            out = encode(np.zeros((4800, 2), dtype=np.float32), pathlib.Path(td) / "doctor")
            if out.is_file() and out.stat().st_size > 0:
                _line("PASS", "render encode", "0.1 s of silence encoded to MP3")
            else:
                _line("FAIL", "render encode", "encode produced no file")
    except Exception as e:  # noqa: BLE001
        _line("FAIL", "render encode", f"{type(e).__name__}: {e}")

    var = pathlib.Path(__import__("os").environ.get("SALIERI_VAR", ROOT / "var"))
    try:
        var.mkdir(parents=True, exist_ok=True)
        # Test creation and writing here, not crash durability. On POSIX the file
        # is anonymous or unlinked on open, so closing never removes a replacement.
        with tempfile.TemporaryFile(dir=var, prefix=".doctor-write-test-") as probe:
            probe.write(b"ok")
            probe.flush()
        _line("PASS", "data dir writable", str(var))
    except Exception as e:  # noqa: BLE001
        _line("FAIL", "data dir writable", f"{var}: {type(e).__name__}: {e}")

    print("doctor: " + ("all required checks passed" if not failures else
                        f"{failures} required check(s) failed"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
