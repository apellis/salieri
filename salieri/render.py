"""Server-side audio rendering from a canonical score.

Piano: Meta Piano samples (CC0), every key at four velocity layers. Bass and electric guitar: Karoryfer
Growlybass (a Jazz bass, DI) and the green Gretsch from Black And Green Guitars (both CC0), four round robins.
Rhodes uses jRhodes3d with an FM fallback, and the synth pad is synthesized. Winds, brass, strings, mallets and
other presets use the MuseScore General SoundFont. Every part has its own bus and shares one room.
Guitar: string-aware. Each note is played from samples recorded on the physical string it is fingered on.
Open strings use that string's own open-string recording (pitch-shifted to the tuning) and ring on until the
string is struck again or damped; fretted notes stop shortly after their written duration, as when the finger
lifts. That difference is much of what open tunings sound like.
"""
from __future__ import annotations

import functools
import pathlib
import re
import subprocess
import shutil
from dataclasses import replace

import numpy as np
import soundfile as sf
import soxr

from salieri import soundfont
from salieri.music.instrument_presets import SOUNDFONT_PRESETS
from salieri.music.pitch import Pitch
from salieri.music.score import Note, Score, hairpin_controls

SR = 48000
# Sample layers change timbre, but some instruments have only one. Scale the attack and its tail
# together, relative to mf. Leave the original gain untouched when the score has no marking.
_DYNAMIC_GAIN = {"ppp": 0.25, "pp": 0.35, "p": 0.50, "mp": 0.71, "mf": 1.0, "f": 1.26, "ff": 1.58, "fff": 2.0}
SAMPLES = pathlib.Path(__file__).resolve().parent.parent / "assets" / "samples"
STD_STRINGS = ["LowE", "A", "D", "G", "B", "HighE"]  # low -> high, standard-tuning open pitches below
STD_OPEN = [40, 45, 50, 55, 59, 64]
_NOTE_RE = re.compile(r"_([A-G]s?)(-?\d)_01\.ogg$")
_PC = {"C": 0, "Cs": 1, "D": 2, "Ds": 3, "E": 4, "F": 5, "Fs": 6, "G": 7, "Gs": 8, "A": 9, "As": 10, "B": 11}
# ffmpeg is an external dependency (not pip-installable): the Docker image ships it, native
# installs are told by `salieri doctor`. No machine-specific fallback paths.
FFMPEG = shutil.which("ffmpeg")


def _midi_of(fname: str) -> int:
    m = _NOTE_RE.search(fname)
    return 12 * (int(m.group(2)) + 1) + _PC[m.group(1)]


@functools.cache
def _index(instrument: str) -> dict:
    """(string or None, layer, midi) -> path."""
    out: dict = {}
    if instrument == "piano":
        for p in (SAMPLES / "meta-piano" / "ogg").glob("*.ogg"):
            layer = int(re.search(r"Vel0(\d)", p.name).group(1))
            out[(None, layer, _midi_of(p.name))] = p
    else:
        folder, prefix = (("meta-nylon-guitar", "INSGuitarNylon") if instrument == "nylon_guitar"
                          else ("meta-steel-guitar", "INSGuitarSteel"))
        for p in (SAMPLES / folder / "ogg").glob("*.ogg"):
            if instrument == "nylon_guitar" and "Finger" not in p.name:
                continue  # fingerstyle layers only
            s = re.search(r"_String(LowE|A|D|G|B|HighE)_", p.name).group(1)
            layer = int(re.search(r"Vel0(\d)", p.name).group(1))
            out[(s, layer, _midi_of(p.name))] = p
    return out


@functools.lru_cache(maxsize=512)
def _load(path: pathlib.Path) -> np.ndarray:
    data, sr = sf.read(str(path), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != SR:
        data = soxr.resample(data, sr, SR)
    return data


@functools.lru_cache(maxsize=1024)
def _shifted(path: pathlib.Path, semitones: float) -> np.ndarray:
    data = _voiced_bass(path) if path.parent.parent.name == KF_SETS["bass"] else _load(path)
    if abs(semitones) < 1e-6:
        return data
    ratio = 2 ** (semitones / 12)
    # play faster to go up: resample from SR*ratio down to SR
    return soxr.resample(data, SR * ratio, SR).astype(np.float32)


def _guitar_sample(instrument: str, n: Note, part_tuning: list[Pitch], vel: int) -> tuple[pathlib.Path, float]:
    idx = _index(instrument)
    nstr = len(part_tuning)
    low_to_high = nstr - n.string  # 0 = lowest
    # map the part's strings onto the six recorded strings: a bass uses the lowest four (an octave up, shifted
    # down); extra low strings on a 7- or 8-string share the recorded low E
    phys = min(max(low_to_high - max(nstr - 6, 0), 0), 5)
    sname = STD_STRINGS[phys]
    target = n.pitch.midi
    have = sorted({k[1] for k in idx if k[0] == sname})  # nylon has one velocity layer, steel three
    want = {1: 1, 2: 2, 3: 3}.get(vel, 2)
    layer = min(have, key=lambda lay: abs(lay - want))
    candidates = [(k[2], p) for k, p in idx.items() if k[0] == sname and k[1] == layer]
    if n.is_open:
        # the open-string recording of this physical string carries the open timbre
        base = STD_OPEN[phys]
        path = next(p for m, p in candidates if m == base)
        return path, target - base
    # never use the open-string recording for a fretted note
    m, path = min(candidates, key=lambda c: abs(c[0] - target) + (1.5 if c[0] == STD_OPEN[phys] else 0))
    return path, target - m


def _piano_sample(n: Note) -> tuple[pathlib.Path, float]:
    idx = _index("piano")
    layer = {1: 1, 2: 2, 3: 4}.get(n.sample_layer, 2)
    target = n.pitch.midi
    m, path = min(((k[2], p) for k, p in idx.items() if k[1] == layer), key=lambda c: abs(c[0] - target))
    return path, target - m


# ---- sampled electric instruments (Karoryfer, CC0) -----------------------------------------------------------
# File names carry the note an octave above how it sounds (their "e2" is the bass's low E1), velocity and round robin.
_KF_RE = re.compile(r"(?:twang_)?([a-g]b?)(\d)_(pp|p|mf|f|ff)_rr(\d)\.ogg$")
_KF_PC = {"c": 0, "db": 1, "d": 2, "eb": 3, "e": 4, "f": 5, "gb": 6, "g": 7, "ab": 8, "a": 9, "bb": 10, "b": 11}
KF_SETS = {"bass": "karoryfer-growlybass", "electric_guitar": "karoryfer-green-guitar"}
# Growlybass is a deliberately gritty DI bass. Measured on the set (sustain energy above 500 Hz): its f and ff
# layers growl everywhere, and even p buzzes on some notes (the C2 sample, used for B1-C#2, has 9% of its sustain
# above 500 Hz; pp has under 5% on every note). So unmarked and soft notes use pp, accents p; the bus filter below
# rounds off what's left, the way a bass amp's tone control would.
_KF_DYN = {"bass": {1: "pp", 2: "pp", 3: "p"}, "electric_guitar": {1: "p", 2: "mf", 3: "f"}}


@functools.cache
def _kf_index(instrument: str) -> dict:
    """(dynamic, midi) -> [paths, one per round robin]; empty when the set is not installed."""
    out: dict = {}
    folder = SAMPLES / KF_SETS[instrument] / "ogg"
    for p in sorted(folder.glob("*.ogg")) if folder.exists() else []:
        m = _KF_RE.search(p.name)
        if m:
            midi = 12 * (int(m.group(2)) + 1) + _KF_PC[m.group(1)] - 12
            out.setdefault((m.group(3), midi), []).append(p)
    return out


def _kf_sample(instrument: str, n: Note, rr: int) -> tuple[pathlib.Path, float] | None:
    idx = _kf_index(instrument)
    if not idx:
        return None
    dyn = _KF_DYN[instrument].get(n.sample_layer, "pp" if instrument == "bass" else "mf")
    keys = [k for k in idx if k[0] == dyn] or list(idx)
    (_, m) = min(keys, key=lambda k: abs(k[1] - n.pitch.midi))
    paths = idx[(dyn, m)] if (dyn, m) in idx else idx[min(keys, key=lambda k: abs(k[1] - n.pitch.midi))]
    return paths[rr % len(paths)], n.pitch.midi - m


# Growlybass was recorded DI with both pickups and every knob on 10, and its sampled notes are uneven: the ones from
# A1 to C#2 (and a few others) are thin and twangy, with most of their sound above 800 Hz and a weak fundamental,
# while their neighbours are round. Played in a line, those notes jump out as a clank and then drop in level.
# Each sample is evened out once, when first used: a tone control (a 12 dB/octave low-pass, like rolling the bass's
# tone knob back) set just low enough that at most _BASS_BRIGHT of the note's body lies above 800 Hz (samples
# already darker than that are left alone), then a gain that puts its level on the smooth trend of its layer's
# levels across the range (so the register's natural balance stays, and only the odd notes move).
_BASS_BRIGHT = 0.04


def _body(data: np.ndarray) -> np.ndarray:
    """The first half second of a plucked note, attack included: where its tone is heard."""
    a = int(np.argmax(np.abs(data) > 0.1 * float(np.abs(data).max()))) if len(data) else 0
    return data[a: a + int(0.5 * SR)]


def _above_800(body: np.ndarray) -> float:
    spec = np.abs(np.fft.rfft(body * np.hanning(len(body)))) ** 2
    f = np.fft.rfftfreq(len(body), 1 / SR)
    band = (f > 30) & (f < 8000)
    total = float(spec[band].sum())
    return float(spec[band & (f > 800)].sum()) / total if total > 0 else 0.0


@functools.cache
def _bass_tone(path: pathlib.Path) -> tuple[float | None, float]:
    """(tone cutoff in Hz or None, body RMS after it) for one Growlybass sample."""
    head, sr = sf.read(str(path), frames=96000, dtype="float32", always_2d=True)  # 2 s is plenty; no cache
    head = head.mean(axis=1)
    body = _body(head if sr == SR else soxr.resample(head, sr, SR).astype(np.float32))
    if _above_800(body) <= _BASS_BRIGHT:
        return None, float(np.sqrt(np.mean(body ** 2)))
    lo, hi = 400.0, 8000.0
    for _ in range(12):  # bisect on a log scale: ~1% of the cutoff
        mid = float(np.sqrt(lo * hi))
        lo, hi = (lo, mid) if _above_800(_lowpass(body, mid)) > _BASS_BRIGHT else (mid, hi)
    return lo, float(np.sqrt(np.mean(_lowpass(body, lo) ** 2)))


@functools.cache
def _bass_trend(dyn: str) -> tuple[float, float]:
    """Straight-line fit of log body level against pitch over every sample in one dynamic layer."""
    pts = [(m, np.log(_bass_tone(p)[1])) for (d, m), paths in _kf_index("bass").items() if d == dyn for p in paths]
    if len(pts) < 2:
        return 0.0, float(pts[0][1]) if pts else 0.0
    slope, icept = np.polyfit([m for m, _ in pts], [v for _, v in pts], 1)
    return float(slope), float(icept)


@functools.lru_cache(maxsize=256)
def _voiced_bass(path: pathlib.Path) -> np.ndarray:
    m = _KF_RE.search(path.name)
    if not m:
        return _load(path)
    fc, rms = _bass_tone(path)
    data = _load(path) if fc is None else _lowpass(_load(path), fc)
    slope, icept = _bass_trend(m.group(3))
    midi = 12 * int(m.group(2)) + _KF_PC[m.group(1)]
    gain = np.exp(slope * midi + icept) / rms if rms > 0 else 1.0
    return (data * float(np.clip(gain, 0.5, 2.0))).astype(np.float32)


# ---- sampled electric piano (jRhodes3d by Jeff Learman, CC BY 4.0) ----------------------------------------------
# A 1977 Rhodes Mark I Stage 73, every 4th white key F1-C7, recorded from the harp; layer 5 is the softest. Only
# layers 5-3 are fetched (the harder ones bark), and 3 stops at C4 (above it the set itself reuses 4).
_JR_RE = re.compile(r"A_(\d{3})__\w+?_(\d)\.ogg$")
_JR_LAYER = {1: 5, 2: 4, 3: 3}


@functools.cache
def _jr_index() -> dict:
    """(layer, midi) -> path; empty when the set is not installed."""
    folder = SAMPLES / "jrhodes3d" / "ogg"
    out = {}
    for p in sorted(folder.glob("*.ogg")) if folder.exists() else []:
        m = _JR_RE.search(p.name)
        if m:
            out[(int(m.group(2)), int(m.group(1)))] = p
    return out


def _jr_sample(n: Note) -> tuple[pathlib.Path, float] | None:
    idx = _jr_index()
    if not idx:
        return None
    want = _JR_LAYER.get(n.sample_layer, 4)
    near = min({m for _, m in idx}, key=lambda m: abs(m - n.pitch.midi))
    layer = min((lay for lay, m in idx if m == near), key=lambda lay: abs(lay - want))
    return idx[(layer, near)], n.pitch.midi - near


# ---- synthesized keyboards ------------------------------------------------------------------------------------

def _hz(midi: int) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


@functools.lru_cache(maxsize=512)
def _epiano(midi: int, vel: int, seconds: float) -> np.ndarray:
    """A tine electric piano by two-operator FM: a bright, bell-like attack that mellows as the index decays."""
    f = _hz(midi)
    t = np.arange(int(seconds * SR)) / SR
    v = {1: 0.55, 2: 0.8, 3: 1.0}.get(vel, 0.8)
    index = (1.2 + 2.6 * v) * np.exp(-t / 0.35) + 0.35
    tine = 0.18 * v * np.exp(-t / 0.05) * np.sin(2 * np.pi * f * 14 * t)  # the short metallic "bark"
    tau = 2.8 * (261.6 / f) ** 0.45
    amp = np.exp(-t / tau) * np.minimum(1, t / 0.003)
    y = amp * (np.sin(2 * np.pi * f * t + index * np.sin(2 * np.pi * f * t)) + tine)
    return (0.55 * v * y).astype(np.float32)


@functools.cache
def _saw_table(octave: int, cutoff: float, size: int = 2048) -> np.ndarray:
    """One cycle of a sawtooth for fundamentals in [55 * 2**octave, 110 * 2**octave) Hz: only harmonics that stay
    under 18 kHz at the top of that octave (no aliasing), each rolled off by a soft low-pass at cutoff Hz for a
    fundamental at the octave's middle."""
    f0 = 55.0 * 2 ** octave * 1.41
    x = np.arange(size) / size
    y = np.zeros(size)
    for h in range(1, max(2, int(18000 / (f0 * 1.42)))):
        y += (1 / h) / (1 + (h * f0 / cutoff) ** 2) * np.sin(2 * np.pi * h * x)
    return y.astype(np.float32)


@functools.lru_cache(maxsize=512)
def _pad(midi: int, vel: int, seconds: float, attack: float, release: float, side: int) -> np.ndarray:
    """A warm analog-style pad: three detuned sawtooth oscillators read from a soft, low-passed wavetable, a slow
    swell and long release, and a slow drift in the detune so it breathes. side (-1/+1) detunes the left and right
    channels differently so the pad is wide. Wavetable lookup keeps it fast (a whole pad chord in well under 0.1 s)."""
    f = _hz(midi)
    total = seconds + release
    t = np.arange(int(total * SR)) / SR
    table = _saw_table(int(np.clip(np.floor(np.log2(f / 55.0)), 0, 7)), 1400.0 + 500.0 * vel)
    rng = np.random.default_rng(midi * 3 + side)
    y = np.zeros_like(t, dtype=np.float32)
    for cents, rate in ((-8 * side, 0.13), (0, 0.0), (6 * side, 0.21)):
        drift = 2.5 * np.sin(2 * np.pi * rate * t + rng.uniform(0, 6.28)) if rate else 0.0
        inc = f * 2 ** ((cents + drift) / 1200) / SR
        phase = (np.cumsum(inc) + rng.uniform(0, 1)) % 1.0
        y += table[(phase * len(table)).astype(np.int32)]
    y += 0.35 * np.sin(2 * np.pi * f / 2 * t).astype(np.float32) if midi > 48 else 0  # a little body underneath
    env = np.minimum(1, t / max(attack, 0.01)) ** 2
    rel = t > seconds
    env[rel] *= np.exp(-(t[rel] - seconds) / (release / 4))
    return (0.16 * {1: 0.6, 2: 0.8, 3: 1.0}.get(vel, 0.8) * env * y).astype(np.float32)


# ---- mix: per-part buses, stereo placement, a shared room ------------------------------------------------------

def _room_ir(seconds: float = 2.0) -> np.ndarray:
    """A stereo room impulse response: early reflections and a smooth, darkening exponential tail."""
    n = int(seconds * SR)
    rng = np.random.default_rng(11)
    t = np.arange(n) / SR
    ir = np.zeros((n, 2), dtype=np.float32)
    for ch in range(2):
        noise = rng.standard_normal(n)
        # darken over time: blend toward a smoothed copy as the tail ages
        k = np.ones(24) / 24
        smooth = np.convolve(noise, k, mode="same")
        mix = np.clip(t / 0.8, 0, 1)
        tail = ((1 - mix) * noise + mix * smooth * 3) * np.exp(-6.9 * t / 1.9)  # RT60 about 1.9 s
        tail[: int(0.018 * SR)] = 0  # pre-delay
        for d, g in ((0.011, 0.5), (0.017, 0.35), (0.023 + 0.004 * ch, 0.3), (0.031, 0.22)):
            tail[int(d * SR)] += g
        ir[:, ch] = tail
    return ir / np.sqrt(np.sum(ir ** 2) / 2)


_IR = None


def _reverb(send: np.ndarray) -> np.ndarray:
    global _IR
    if _IR is None:
        _IR = _room_ir()
    n = len(send) + len(_IR) - 1
    size = 1 << (n - 1).bit_length()
    out = np.zeros((n, 2), dtype=np.float32)
    s = np.fft.rfft(send, size)
    for ch in range(2):
        out[:, ch] = np.fft.irfft(s * np.fft.rfft(_IR[:, ch], size), size)[:n]
    return out


# instrument: (pan -1..1 when it is not the only part, reverb send)
# Instrument trims so one mf note of each comes out about as loud as the same note on the piano. Measured
# 2026-12-10 (RMS of a mf half note, before levelling): electric piano +18 dB, pad +13.4 dB, bass +5.2 dB, the
# guitars within 1.5 dB. Without this, a one-note piano melody over an electric-piano comp sat 17 dB under it.
# The pad is set a little further back (it sustains under everything); bass keeps ~2 dB of its weight, since low
# notes sound quieter than their RMS says.
_JR_GAIN = 0.5  # with the bus trim below, a mf A4 comes out about as loud as on the piano
_TRIM = {"electric_piano": 10 ** (-18.0 / 20), "synth_pad": 10 ** (-15.0 / 20), "bass": 10 ** (-3.0 / 20)}
_PLACE = {"bass": (0.0, 0.04), "piano": (0.0, 0.22), "electric_piano": (0.25, 0.25), "synth_pad": (0.0, 0.42),
          "steel_guitar": (-0.3, 0.17), "nylon_guitar": (-0.3, 0.19), "electric_guitar": (0.35, 0.2),
          "baritone_guitar": (-0.2, 0.15), "guitar": (-0.3, 0.17)}


def render_budget_problem(score: Score, tail_s: float = 3.0) -> str | None:
    """Predict the render's memory before allocating any of it.

    One stereo float32 bus is 8 bytes a frame; the render holds one per part plus the
    mix, the reverb's FFT arrays and the output. Refusing here keeps a very long or
    many-part score (a model can write one by mistake) from stalling the process.
    The limit is a memory budget, not a musical one: SALIERI_RENDER_LIMIT_GB raises it."""
    import os

    frames = int((float(score.length_beats) * (60.0 / score.tempo_bpm) + tail_s + 1.0) * SR)
    arrays = len(score.parts) + 5  # buses + mix + reverb FFT pair + output + workspace
    predicted = frames * 8 * arrays
    limit = float(os.environ.get("SALIERI_RENDER_LIMIT_GB", "2")) * 1e9
    if predicted > limit:
        return (f"too big to render here: about {predicted / 1e9:.1f} GB of audio buffers "
                f"({len(score.parts)} parts, {frames / SR / 60:.1f} minutes), limit {limit / 1e9:.1f} GB. "
                "Shorten it, use fewer parts, or raise SALIERI_RENDER_LIMIT_GB.")
    return None


def _apply_expression(bus, points, spb):
    """Ride the part's gain in dB, including held notes, before reverb and mastering."""
    start, gain = 0, 1.0
    for t, level, ramp in points:
        end = min(len(bus), round(float(t) * spb * SR))
        target = _DYNAMIC_GAIN[level]
        if ramp and end > start:
            # Bound scratch space even for a very long crescendo.
            for i in range(start, end, SR):
                j = min(i + SR, end)
                fraction = (np.arange(i, j) - start) / (end - start)
                bus[i:j] *= (gain * (target / gain) ** fraction)[:, None]
        else:
            bus[start:end] *= gain
        start, gain = end, target
    bus[start:] *= gain


def render(score: Score, tail_s: float = 3.0) -> np.ndarray:
    """The score as stereo audio (frames x 2) at SR: each part on its own bus, placed in the stereo field, all
    sharing one room."""
    if (problem := render_budget_problem(score, tail_s)) is not None:
        raise ValueError(problem)
    spb = 60.0 / score.tempo_bpm
    end_s = float(score.length_beats) * spb + tail_s
    total = int(end_s * SR) + SR
    buses = {pid: np.zeros((total, 2), dtype=np.float32) for pid in score.parts}
    controls = hairpin_controls(score)
    sampled_parts = {pid: [] for pid, part in score.parts.items() if part.instrument in SOUNDFONT_PRESETS}
    rng = np.random.default_rng(7)
    rr: dict[tuple[str, int], int] = {}

    # when does each guitar string get struck again or damped? that ends the previous note on it
    restrikes: dict[tuple[str, int], list[float]] = {}
    for n in score.notes:
        if n.string is not None:
            restrikes.setdefault((n.part, n.string), []).append(float(n.t) * spb)
    for d in score.damps:
        restrikes.setdefault((d.part, d.string), []).append(float(d.t) * spb)
    for k in restrikes:
        restrikes[k].sort()

    def place(bus: np.ndarray, data: np.ndarray, i0: int, length: int, release_s: float, cut: bool, gain: float):
        if length <= 0 or i0 >= total:
            return
        seg = data[:length].copy()
        r = min(int(release_s * SR), length)
        if cut and r:
            seg[length - r:] *= (np.linspace(1, 0, r, dtype=np.float32) ** 2)[:, None] if seg.ndim == 2 else \
                np.linspace(1, 0, r, dtype=np.float32) ** 2
        seg *= gain
        j1 = min(total, i0 + length)
        bus[i0:j1] += seg[: j1 - i0] if seg.ndim == 2 else seg[: j1 - i0, None]

    for n in score.notes:
        # One continuous envelope for the whole part. A second per-attack gain or sample
        # layer change would double the marking and introduce steps inside the ramp.
        if n.part in controls and n.sounding_dyn and n.sounding_dyn == n.inherited_dyn:
            n = replace(n, dyn=None, inherited_dyn=None, vel=2)
        if n.part in sampled_parts:
            sampled_parts[n.part].append(n)
            continue
        part = score.parts[n.part]
        inst = part.instrument
        bus = buses[n.part]
        dynamic_gain = _DYNAMIC_GAIN.get(n.sounding_dyn, 1.0)
        start = float(n.t) * spb
        written_end = start + float(n.d) * spb
        i0 = int(start * SR)
        if part.fretted:
            start += n.strum_order * (0.014 if n.strum == "down" else 0.011)
            i0 = int(start * SR)
            nxt = [t for t in restrikes[(n.part, n.string)] if t > float(n.t) * spb + 1e-6]
            next_hit = nxt[0] if nxt else end_s
            lets_ring = n.ring if n.ring is not None else n.is_open
            if lets_ring and not n.is_open:
                # a fretted note rings only while the finger stays: the hand moves at the next chord change
                moves = [float(t) * spb for t, _ in score.chords if t > n.t]
                if moves:
                    next_hit = min(next_hit, max(written_end, moves[0]))
            stop = next_hit if lets_ring else min(written_end, next_hit)
            k = (n.part, n.pitch.midi)
            rr[k] = rr.get(k, -1) + 1
            sampled = _kf_sample(inst, n, rr[k]) if inst in KF_SETS else None
            if sampled is not None:
                path, shift = sampled
                release = 0.03 if (nxt and stop == next_hit) else (0.07 if inst == "bass" else 0.06)
                gain = (0.95 if inst == "bass" else 0.8) * (10 ** (rng.uniform(-0.8, 0.8) / 20))
            else:
                src = inst if inst == "nylon_guitar" else "steel_guitar"
                path, shift = _guitar_sample(src, n, part.tuning, n.sample_layer)
                release = 0.035 if (nxt and stop == next_hit) else 0.09
                gain = 0.9 * (10 ** (rng.uniform(-1.2, 1.2) / 20)) * (1.0 if n.is_open else 0.92)
            data = _shifted(path, round(shift, 4))
            length = min(len(data), int((stop - start + release) * SR))
            place(bus, data, i0, length, release, stop - start + release < len(data) / SR, gain * dynamic_gain)
        elif inst == "electric_piano" and (sampled := _jr_sample(n)) is not None:
            hold = written_end - start
            path, shift = sampled
            data = _shifted(path, round(shift, 4))
            release = 0.3 if n.pitch.midi < 62 else 0.2  # the damper: lower tines take longer to stop
            length = min(len(data), int((hold + release) * SR))
            place(bus, data, i0, length, release, hold + release < len(data) / SR, _JR_GAIN * dynamic_gain)
        elif inst == "electric_piano":
            hold = written_end - start
            data = _epiano(n.pitch.midi, n.sample_layer, round(min(hold + 0.3, 12.0), 2))
            length = min(len(data), int((hold + 0.15) * SR))
            place(bus, data, i0, length, 0.15, True, dynamic_gain)
        elif inst == "synth_pad":
            hold = written_end - start
            attack, release = min(0.9, max(0.06, 0.4 * hold)), min(2.5, 0.6 + 0.3 * hold)
            stereo = np.stack([_pad(n.pitch.midi, n.sample_layer, round(hold, 3), attack, release, s) for s in (-1, 1)], 1)
            place(bus, stereo, i0, len(stereo), 0, False, dynamic_gain)
        else:
            path, shift = _piano_sample(n)
            data = _shifted(path, round(shift, 4))
            length = min(len(data), int((written_end - start + 0.28) * SR))
            place(bus, data, i0, length, 0.28, written_end - start + 0.28 < len(data) / SR, 0.75 * dynamic_gain)

    if any(sampled_parts.values()):
        soundfont.render_parts(SAMPLES / soundfont.BANK_FILE,
                               ((SOUNDFONT_PRESETS[score.parts[pid].instrument].program, notes, buses[pid])
                                for pid, notes in sampled_parts.items() if notes), SR, spb)

    for pid, points in controls.items():
        _apply_expression(buses[pid], points, spb)

    dry = np.zeros((total, 2), dtype=np.float32)
    send = np.zeros(total, dtype=np.float32)
    _balance(score, buses)
    several = len(buses) > 1
    for pid, bus in buses.items():
        pan, wet = _PLACE.get(score.parts[pid].instrument, (0.0, 0.18))
        bus = bus * _TRIM.get(score.parts[pid].instrument, 1.0)
        if score.parts[pid].instrument == "bass":
            bus = _lowpass(bus, 900.0)  # string buzz and pick clack live above this; the note's body doesn't
        if several and pan:
            theta = (pan + 1) * np.pi / 4  # constant-power pan
            bus = bus * np.array([np.cos(theta), np.sin(theta)], dtype=np.float32) * np.sqrt(2)
        dry += bus
        send += bus.mean(axis=1) * wet
    out = dry
    if np.any(send):
        out = out + _reverb(send)[:total]
    out = out.astype(np.float32)

    # trim trailing silence; bring every render to about the same loudness (-15 dBFS RMS while it plays, close to
    # how loud the speaking voice comes out, so neither needs the volume changed), and let a look-ahead limiter
    # a soft ceiling round off the few peaks that would go over, rather than turning quiet, punchy music down
    nz = np.nonzero(np.max(np.abs(out), axis=1) > 1e-4)[0]
    if len(nz):
        out = out[: min(len(out), nz[-1] + int(0.2 * SR))]
    # Ride the master less aggressively when the score calls for contrasting levels.
    levels = {n.sounding_dyn for n in score.notes if n.sounding_dyn}
    out = _highpass(out)
    out = _level(out, ratio=1.35) if controls or len(levels) > 1 else _level(out)
    if len(out):
        level = np.max(np.abs(out), axis=1)
        active = out[level > 0.02 * float(level.max())] if level.max() > 0 else out
        rms = float(np.sqrt(np.mean(active ** 2))) if len(active) else 0.0
        if rms > 0:
            out = _limit(out * min(0.18 / rms, 0.89 / float(level.max()) * 5))
    return out


_MELODY_WORDS = ("mel", "lead", "tune", "voice", "vocal", "solo", "theme", "head", "line", "top")
_COMP_UNDER_MELODY_DB = 4.0   # comping, pads and inner parts sit at least this far under the melody
_BASS_UNDER_MELODY_DB = 2.0
_FLOOR_UNDER_MELODY_DB = 14.0  # and no part disappears: none more than this far under it


def _roles(score: Score) -> dict[str, str]:
    """melody | bass | comp for each part. A part whose name or id says it (melody, lead, tune, solo...) is the
    melody; otherwise the highest mostly-single-line part is. Bass instruments, and a low single line under a
    melody, are bass. Everything else accompanies."""
    parts = list(score.parts.values())
    by = {p.id: [n for n in score.notes if n.part == p.id] for p in parts}
    by = {k: v for k, v in by.items() if v}
    if len(by) < 2:
        return {k: "melody" for k in by}

    def label(p) -> str:
        return f"{p.id} {p.name or ''}".lower()

    def poly(ns) -> float:  # mean number of this part's notes starting together
        starts: dict = {}
        for n in ns:
            starts[n.t] = starts.get(n.t, 0) + 1
        return sum(starts.values()) / len(starts)

    def median(ns) -> float:
        ms = sorted(n.pitch.midi for n in ns)
        return ms[len(ms) // 2]

    roles = {pid: ("bass" if score.parts[pid].instrument == "bass" else "comp") for pid in by}
    named = [pid for pid in by if roles[pid] != "bass"
             and any(w in label(score.parts[pid]) for w in _MELODY_WORDS)
             and not any(w in label(score.parts[pid]) for w in ("comp", "chord", "pad", "rhythm", "accomp"))]
    if named:
        for pid in named:
            roles[pid] = "melody"
        return roles
    lines = [pid for pid in by if roles[pid] != "bass" and poly(by[pid]) <= 1.5]
    pool = lines or [pid for pid in by if roles[pid] != "bass"]
    if pool:
        roles[max(pool, key=lambda pid: median(by[pid]))] = "melody"
    return roles


def _active_db(bus: np.ndarray) -> float | None:
    """Level of a part while it plays (frames within 40 dB of its loudest), in dB."""
    mono = bus.mean(axis=1) if bus.ndim == 2 else bus
    hop = int(0.2 * SR)
    n = len(mono) // hop
    if n < 1:
        return None
    rms = np.sqrt(np.mean(mono[: n * hop].reshape(n, hop) ** 2, axis=1))
    if rms.max() <= 0:
        return None
    act = rms[rms > rms.max() * 0.01]
    return float(20 * np.log10(np.sqrt(np.mean(act ** 2))))


def _balance(score: Score, buses: dict) -> None:
    """Mix rule: the melody is heard. Comping parts sit under it, the bass a little under, and nothing drops out
    of hearing. Parts are only turned down to sit under the melody, or up to the floor; the melody itself is the
    reference. Code makes the mix audible; how loud each part feels within that is still the written dynamics."""
    roles = _roles(score)
    mel = [pid for pid, r in roles.items() if r == "melody" and pid in buses]
    if not mel or len(buses) < 2:
        return
    levels = {pid: _active_db(buses[pid]) for pid in buses}
    ref = max(levels[pid] for pid in mel if levels[pid] is not None) if any(levels[p] is not None for p in mel) else None
    if ref is None:
        return
    for pid, bus in buses.items():
        lv = levels.get(pid)
        if lv is None or roles.get(pid) == "melody":
            continue
        ceiling = ref - (_BASS_UNDER_MELODY_DB if roles.get(pid) == "bass" else _COMP_UNDER_MELODY_DB)
        floor = ref - _FLOOR_UNDER_MELODY_DB
        target = min(max(lv, floor), ceiling)
        if abs(target - lv) > 0.05:
            buses[pid] = (bus * 10 ** ((target - lv) / 20)).astype(np.float32)


def _lowpass(out: np.ndarray, hz: float) -> np.ndarray:
    """Zero-phase 12 dB/octave low-pass (second-order Butterworth magnitude), applied in the frequency domain."""
    if len(out) < 2:
        return out
    n = len(out)
    f = np.fft.rfftfreq(n, 1 / SR)
    resp = 1 / np.sqrt(1 + (f / hz) ** 4)
    spec = np.fft.rfft(out, axis=0)
    return np.fft.irfft(spec * (resp[:, None] if out.ndim == 2 else resp), n=n, axis=0).astype(np.float32)


def _highpass(out: np.ndarray, hz: float = 38.0) -> np.ndarray:
    """Zero-phase 12 dB/octave high-pass at ~38 Hz: below the lowest bass note's fundamental (E1, 41 Hz) only
    rumble lives there, and on small speakers it is what makes the cone rattle and buzz."""
    if len(out) < 2:
        return out
    n = len(out)
    f = np.fft.rfftfreq(n, 1 / SR)
    resp = (f / hz) ** 2 / np.sqrt(1 + (f / hz) ** 4)  # second-order Butterworth magnitude
    spec = np.fft.rfft(out, axis=0)
    return np.fft.irfft(spec * (resp[:, None] if out.ndim == 2 else resp), n=n, axis=0).astype(np.float32)


def _limit(out: np.ndarray, ceiling: float = 0.89, block: int = 96, release_s: float = 0.08) -> np.ndarray:
    """Look-ahead peak limiter: turns the few peaks that would go over the ceiling down for a moment (2 ms ahead,
    80 ms release) instead of clipping or saturating them, which on a bass note sounds like a buzzing string."""
    peak = np.max(np.abs(out), axis=1) if out.ndim == 2 else np.abs(out)
    n = -(-len(peak) // block)
    blocks = np.pad(peak, (0, n * block - len(peak))).reshape(n, block).max(axis=1)
    need = np.minimum(1.0, ceiling / np.maximum(blocks, 1e-9))
    need = np.minimum(need, np.minimum(np.concatenate([need[1:], [1.0]]), np.concatenate([[1.0], need[:-1]])))
    rel = np.exp(-block / (release_s * SR))
    g = np.empty(n)
    cur = 1.0
    for i, v in enumerate(need):
        cur = v if v < cur else v + (cur - v) * rel
        g[i] = cur
    gs = np.repeat(g, block)[: len(peak)]
    # smooth the block steps (a 2 ms ramp); each block's gain already covers its neighbours, so the ramp never
    # lets a peak through
    h = block // 2
    k = np.hanning(2 * h + 1)
    k /= k.sum()
    gs = np.convolve(np.pad(gs, h, mode="edge"), k, mode="valid")
    y = out * (gs[:, None] if out.ndim == 2 else gs)
    return np.clip(y, -ceiling, ceiling).astype(np.float32)


def _level(out: np.ndarray, window_s: float = 0.4, smooth_s: float = 1.5, max_boost_db: float = 12.0,
           ratio: float = 3.0) -> np.ndarray:
    """A slow, gentle leveler, like a mastering engineer riding the fader: passages much quieter or louder than the
    piece's usual level (its 75th percentile) are brought two thirds of the way back toward it (3:1), by at most
    +12 dB, smoothly over ~1.5 s. Written dynamics still read as louder and softer, but a whole section no longer
    drops out of hearing on a phone speaker. Silence stays silent."""
    if len(out) < SR:
        return out
    hop = int(window_s * SR / 2)
    mono = out.mean(axis=1) if out.ndim == 2 else out
    n = len(mono) // hop
    if n < 3:
        return out
    frames = mono[: n * hop].reshape(n, hop)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    loud = rms > rms.max() * 10 ** (-40 / 20)  # ignore near-silence (tails, rests)
    if loud.sum() < 3:
        return out
    db = 20 * np.log10(rms)
    ref = float(np.percentile(db[loud], 75))
    gain_db = np.where(loud, (ref - db) * (1 - 1 / ratio), 0.0)
    gain_db = np.clip(gain_db, -12.0, max_boost_db)
    k = max(1, int(smooth_s * SR / hop))
    kernel = np.hanning(2 * k + 1)
    kernel /= kernel.sum()
    gain_db = np.convolve(np.pad(gain_db, k, mode="edge"), kernel, mode="valid")
    t = (np.arange(n) + 0.5) * hop
    g = 10 ** (np.interp(np.arange(len(mono)), t, gain_db) / 20)
    return (out * (g[:, None] if out.ndim == 2 else g)).astype(np.float32)


def encode(audio: np.ndarray, dest: pathlib.Path) -> pathlib.Path:
    """Write MP3 (browser-universal). Returns the path."""
    if not FFMPEG:
        raise RuntimeError("ffmpeg not found on PATH; install ffmpeg (or use the Docker "
                           "install) — `uv run salieri doctor` checks this")
    dest.parent.mkdir(parents=True, exist_ok=True)
    wav = dest.with_suffix(".wav")
    sf.write(str(wav), audio, SR, subtype="PCM_16")
    mp3 = dest.with_suffix(".mp3")
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(wav), "-codec:a", "libmp3lame", "-q:a", "2", str(mp3)],
                   check=True)
    wav.unlink()
    return mp3
