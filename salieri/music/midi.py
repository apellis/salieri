"""Standard MIDI file export from a canonical score."""
from __future__ import annotations

import io

import mido

from .instrument_presets import SOUNDFONT_PRESETS
from .score import Note, Score

TPB = 480
PROGRAMS = {"piano": 0, "electric_piano": 4, "steel_guitar": 25, "nylon_guitar": 24, "electric_guitar": 27,
            "baritone_guitar": 25, "guitar": 25, "bass": 32, "synth_pad": 89,
            **{id_: preset.program for id_, preset in SOUNDFONT_PRESETS.items()}}
VEL = {1: 50, 2: 75, 3: 105}
DYNAMIC_VELOCITY = {"ppp": 26, "pp": 38, "p": 50, "mp": 63, "mf": 75, "f": 105, "ff": 116, "fff": 127}


def note_velocity(n: Note) -> int:
    """Shared by the MIDI export and FluidSynth. Keep the original three levels for velocity-only notes."""
    return DYNAMIC_VELOCITY.get(n.sounding_dyn, VEL.get(n.vel, 75))


def to_midi_bytes(score: Score) -> bytes:
    mf = mido.MidiFile(ticks_per_beat=TPB)
    meta = mido.MidiTrack()
    meta.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(score.tempo_bpm), time=0))
    meta.append(mido.MetaMessage("time_signature", numerator=score.meter[0], denominator=score.meter[1], time=0))
    mf.tracks.append(meta)
    for ch, (pid, part) in enumerate(score.parts.items()):
        ch = ch if ch < 9 else ch + 1
        tr = mido.MidiTrack()
        tr.append(mido.MetaMessage("track_name", name=part.name or pid, time=0))
        tr.append(mido.Message("program_change", program=PROGRAMS.get(part.instrument, 0), channel=ch, time=0))
        evs = []
        for n in score.notes:
            if n.part != pid:
                continue
            on = round(n.t * TPB)
            evs.append((on, 1, mido.Message("note_on", note=n.pitch.midi, velocity=note_velocity(n), channel=ch)))
            evs.append((on + max(1, round(n.d * TPB)), 0, mido.Message("note_off", note=n.pitch.midi, velocity=0, channel=ch)))
        evs.sort(key=lambda e: (e[0], e[1]))
        now = 0
        for tick, _, msg in evs:
            tr.append(msg.copy(time=tick - now))
            now = tick
        mf.tracks.append(tr)
    buf = io.BytesIO()
    mf.save(file=buf)
    return buf.getvalue()
