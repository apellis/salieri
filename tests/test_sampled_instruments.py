"""Instrument discovery, score validation, and audible output through the real MCP tools."""
import asyncio

import mido
import numpy as np
import soundfile as sf
from mcp import Client

from salieri.agent_composer import system_prompt
from salieri.api import instruments, server
from salieri.music.score import canonicalize

WALTZ = """salieri-score 0.1
meter 3/4
tempo 120
part lead french_horn
part answer trumpet
form a
section a bars=2
a 1:1 lead G4 3/4
a 2:1 answer G4 3/4
"""


def _assert_composer_palette():
    for live in (False, True):
        prompt = system_prompt("", live=live)
        assert "`french_horn`: French horn" in prompt
        assert "`alto_sax`: Alto saxophone" in prompt
        assert "`cello`: Cello" in prompt
        assert "`vibraphone`: Vibraphone" in prompt


def test_composer_sees_instrument_palette_and_waltz_is_a_valid_score(monkeypatch):
    # Exercise prompt construction and score validation even on a MIDI-only install.
    monkeypatch.setattr(instruments, "sampled_palette_available", lambda: True)
    _assert_composer_palette()
    score, report = canonicalize({"meter": "3/4", "parts": [{"id": "lead", "instrument": "french_horn"}],
                                  "events": [{"part": "lead", "t": 0, "d": 3, "notes": [{"p": "G4"}]}]})
    assert not report.errors and score is not None and score.parts["lead"].instrument == "french_horn"


def test_mcp_horn_waltz_preserves_programs(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RENDERS", tmp_path)

    async def run():
        async with Client(server.mcp) as client:
            return await client.call_tool("render_audio", {"text": WALTZ, "format": "midi"})

    midi = asyncio.run(run())
    assert not midi.is_error, midi.structured_content
    file = mido.MidiFile(tmp_path / midi.structured_content["uri"].rsplit("/", 1)[1])
    assert [(m.numerator, m.denominator) for m in file.tracks[0] if m.type == "time_signature"] == [(3, 4)]
    assert [m.program for track in file.tracks for m in track if m.type == "program_change"] == [60, 56]


def test_mcp_horn_waltz_renders_distinct_timbres(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RENDERS", tmp_path)

    async def run():
        async with Client(server.mcp) as client:
            catalog = await client.call_tool("list_instruments", {})
            audio = await client.call_tool("render_audio", {"text": WALTZ, "format": "wav"})
            return catalog, audio

    catalog, audio = asyncio.run(run())
    by_id = {i["id"]: i for i in catalog.structured_content["instruments"]}
    assert by_id["french_horn"]["family"] == "Brass"
    assert by_id["french_horn"]["audio_available"], "Requires the MuseScore General SF3 bank and FluidSynth"
    _assert_composer_palette()  # Actual installed capability, for both prompt modes.
    assert not audio.is_error, audio.structured_content

    samples, sr = sf.read(tmp_path / audio.structured_content["uri"].rsplit("/", 1)[1])
    assert sr == 48000 and samples.shape[1] == 2 and np.isfinite(samples).all()
    # Same pitch on both instruments. Their normalized spectra must differ, and both must sustain late in the bar.
    windows = [samples[int(s * sr):int((s + 0.25) * sr)].mean(axis=1) for s in (1.15, 2.65)]
    assert all(np.sqrt(np.mean(w ** 2)) > 0.01 for w in windows)
    spectra = [np.abs(np.fft.rfft(w * np.hanning(len(w)))) for w in windows]
    assert np.linalg.norm(spectra[0] / np.linalg.norm(spectra[0]) - spectra[1] / np.linalg.norm(spectra[1])) > 0.1


def test_missing_soundfont_is_not_reported_as_available_or_played_as_piano(tmp_path, monkeypatch):
    from salieri import render

    monkeypatch.setattr(render, "SAMPLES", tmp_path)
    assert "`french_horn`: French horn" not in system_prompt("")

    async def run():
        async with Client(server.mcp) as client:
            catalog = await client.call_tool("list_instruments", {})
            midi = await client.call_tool("render_audio", {"text": WALTZ, "format": "midi"})
            audio = await client.call_tool("render_audio", {"text": WALTZ, "format": "wav"})
            return catalog, midi, audio

    monkeypatch.setattr(server, "RENDERS", tmp_path / "renders")
    catalog, midi, result = asyncio.run(run())
    assert not next(i for i in catalog.structured_content["instruments"] if i["id"] == "french_horn")["audio_available"]
    assert not midi.is_error
    assert result.is_error and result.structured_content["code"] == "RENDER_UNAVAILABLE"
    assert "fetch_samples.py" in str(result.structured_content)
