"""The instrument registry: every instrument is data, so adding one is adding a record, not code paths."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from salieri.music.instrument_presets import SOUNDFONT_PRESETS
from salieri.music.pitch import TUNINGS
from salieri.music.score import MAX_FRET, RANGES

# Expressive fields the renderer plays today; the rest are kept and shown but not yet heard.
RENDERED_ALL = ("dyn",)
RENDERED_FRETTED = ("strum", "let_ring")


@dataclass(frozen=True)
class Instrument:
    id: str
    name: str
    fretted: bool
    default_tuning: str | None = None  # a key of TUNINGS
    standard: str | None = None  # what tuning "standard" means for this instrument
    frets: int | None = None
    range_midi: tuple[int, int] | None = None  # accepted sounding MIDI keys, not a claim about acoustic playability
    renders: tuple[str, ...] = field(default=())
    family: str | None = None

    def record(self) -> dict:
        d = asdict(self)
        d["range_midi"] = list(self.range_midi) if self.range_midi else None
        d["renders"] = list(self.renders)
        if self.fretted:
            d["tunings"] = {k: v for k, v in TUNINGS.items() if len(v) == len(TUNINGS[self.default_tuning])}
        return d


def _guitar(id_: str, name: str, default: str = "E standard") -> Instrument:
    return Instrument(id_, name, True, default, default, MAX_FRET, None, RENDERED_ALL + RENDERED_FRETTED)


REGISTRY: dict[str, Instrument] = {i.id: i for i in [
    _guitar("steel_guitar", "Steel-string acoustic guitar"),
    _guitar("nylon_guitar", "Nylon-string classical guitar"),
    _guitar("electric_guitar", "Electric guitar"),
    _guitar("guitar", "Guitar"),
    _guitar("baritone_guitar", "Baritone guitar", "Baritone A standard"),
    _guitar("bass", "Electric bass", "Bass EADG"),
    Instrument("piano", "Piano", False, range_midi=RANGES["piano"], renders=RENDERED_ALL),
    Instrument("electric_piano", "Electric piano (Rhodes)", False, range_midi=RANGES["electric_piano"], renders=RENDERED_ALL),
    Instrument("synth_pad", "Synth pad", False, range_midi=RANGES["synth_pad"], renders=RENDERED_ALL),
    *(Instrument(id_, preset.name, False, range_midi=RANGES[id_], renders=RENDERED_ALL, family=preset.family)
      for id_, preset in SOUNDFONT_PRESETS.items()),
]}


def sampled_palette_available() -> bool:
    from salieri import render, soundfont

    return (render.SAMPLES / soundfont.BANK_FILE).is_file() and soundfont.library() is not None


def instrument_catalog_text(*, audio_only: bool = False) -> str:
    """Generate the shared format guide and composer palette from the score registry."""
    installed = sampled_palette_available()
    lines = []
    family = None
    for inst in REGISTRY.values():
        if inst.family:
            if audio_only and not installed:
                continue
            if inst.family != family:
                family = inst.family
                lines.extend(("", f"**{family}**" + (" (MIDI/export only on this install)" if not installed else "")))
            detail = ""
        elif inst.fretted:
            detail = f", fretted, default tuning {inst.default_tuning}, {inst.frets} frets"
        else:
            detail = f", sounds MIDI {inst.range_midi[0]} to {inst.range_midi[1]}" if inst.range_midi else ""
        lines.append(f"- `{inst.id}`: {inst.name}{detail}")
    if audio_only and not installed:
        lines.extend(("", "The expanded sample bank is not installed. Do not promise other instrument sounds."))
    return "\n".join(lines)
