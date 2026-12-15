"""Offline SoundFont playback; no audio/MIDI device, file output, or subprocess.

FluidSynth reads only the installer's pinned sample bank. The score supplies note events
and a program number from our catalog, never a path or other FluidSynth configuration.
"""
from __future__ import annotations

import ctypes as C
import functools
import os
import pathlib
import sys
from collections.abc import Iterable
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from salieri.music.score import Note

BANK_FILE = pathlib.Path("musescore-general/MuseScore_General.sf3")


class SoundfontUnavailable(RuntimeError):
    pass


@functools.cache
def library() -> C.CDLL | None:
    """Load FluidSynth 2.x (ABI 3) lazily so existing instruments and MIDI need no library."""
    if sys.platform == "darwin":
        names = ("libfluidsynth.3.dylib", "/opt/homebrew/lib/libfluidsynth.3.dylib",
                 "/usr/local/lib/libfluidsynth.3.dylib")
    else:
        names = ("libfluidsynth.so.3",)
    for name in names:
        try:
            lib = C.CDLL(name)
        except OSError:
            continue
        ptr, num, text = C.c_void_p, C.c_int, C.c_char_p
        for symbol, result, args in (
            ("new_fluid_settings", ptr, ()), ("delete_fluid_settings", None, (ptr,)),
            ("fluid_settings_setnum", num, (ptr, text, C.c_double)),
            ("fluid_settings_setint", num, (ptr, text, num)),
            ("new_fluid_synth", ptr, (ptr,)), ("delete_fluid_synth", None, (ptr,)),
            ("fluid_synth_sfload", num, (ptr, text, num)),
            ("fluid_synth_program_select", num, (ptr, num, num, num, num)),
            ("fluid_synth_noteon", num, (ptr, num, num, num)),
            ("fluid_synth_noteoff", num, (ptr, num, num)),
            ("fluid_synth_all_sounds_off", num, (ptr, num)),
            ("fluid_synth_get_internal_bufsize", num, (ptr,)),
            ("fluid_synth_write_float", num, (ptr, num, ptr, num, num, ptr, num, num)),
        ):
            fn = getattr(lib, symbol)
            fn.restype, fn.argtypes = result, args
        return lib
    return None


@contextmanager
def _open_bank(bank: pathlib.Path, sr: int):
    if not bank.is_file():
        raise SoundfontUnavailable("Instrument sample bank is missing; run uv run python scripts/fetch_samples.py.")
    lib = library()
    if lib is None:
        raise SoundfontUnavailable("FluidSynth is not installed; see the native install guide and run salieri-doctor.")
    settings = lib.new_fluid_settings()
    if not settings:
        raise SoundfontUnavailable("Could not allocate FluidSynth settings.")
    try:
        lib.fluid_settings_setnum(settings, b"synth.sample-rate", sr)
        lib.fluid_settings_setint(settings, b"synth.reverb.active", 0)  # Salieri applies its own room
        lib.fluid_settings_setint(settings, b"synth.chorus.active", 0)
        lib.fluid_settings_setint(settings, b"synth.dynamic-sample-loading", 1)  # only the selected preset's samples
        synth = lib.new_fluid_synth(settings)
        if not synth:
            raise SoundfontUnavailable("Could not initialize FluidSynth.")
        try:
            sfid = lib.fluid_synth_sfload(synth, os.fsencode(bank), 0)
            if sfid < 0:
                raise SoundfontUnavailable("FluidSynth could not read the instrument bank; rerun fetch_samples.py.")
            yield lib, synth, sfid
        finally:
            lib.delete_fluid_synth(synth)
    finally:
        lib.delete_fluid_settings(settings)


def render_parts(bank: pathlib.Path, tracks: Iterable[tuple[int, list[Note], np.ndarray]],
                 sr: int, seconds_per_beat: float) -> None:
    """Fill existing interleaved float32 stereo buses, one preset at a time on one synth."""
    from salieri.music.midi import note_velocity

    with _open_bank(bank, sr) as (lib, synth, sfid):
        def write(address: int, frames: int) -> None:
            if frames and lib.fluid_synth_write_float(synth, frames, address, 0, 2, address, 1, 2) != 0:
                raise RuntimeError("FluidSynth could not render audio.")

        scratch = (C.c_float * (2 * lib.fluid_synth_get_internal_bufsize(synth)))()
        for program, notes, bus in tracks:
            if not notes:
                continue
            if lib.fluid_synth_program_select(synth, 0, sfid, 0, program) != 0:
                raise SoundfontUnavailable(f"Instrument bank has no program {program}; rerun fetch_samples.py.")
            events = []
            for token, n in enumerate(notes):
                start = max(0, int(float(n.t) * seconds_per_beat * sr))
                if start >= len(bus):
                    continue
                end = min(len(bus), max(start + 1, int(float(n.t + n.d) * seconds_per_beat * sr)))
                events.extend(((start, note_velocity(n), n.pitch.midi, token), (end, 0, n.pitch.midi, token)))
            # MIDI retriggers a key rather than layering it on one channel. Ignore any older note-off
            # after a new attack on that key. At a shared timestamp note-offs precede note-ons.
            active = {}
            current = min((e[0] for e in events), default=len(bus))
            for frame, vel, pitch, token in sorted(events):
                write(bus.ctypes.data + current * bus.strides[0], frame - current)
                current = frame
                if vel:
                    lib.fluid_synth_noteon(synth, 0, pitch, vel)
                    active[pitch] = token
                elif active.get(pitch) == token:
                    lib.fluid_synth_noteoff(synth, 0, pitch)
                    del active[pitch]
            write(bus.ctypes.data + current * bus.strides[0], len(bus) - current)
            lib.fluid_synth_all_sounds_off(synth, 0)
            # Discard the last partially delivered internal block, so it can't leak into the next bus.
            write(C.addressof(scratch), len(scratch) // 2)
