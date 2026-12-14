"""The instrument registry: every instrument is data, so adding one is adding a record, not code paths."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from salieri.music.pitch import TUNINGS
from salieri.music.score import MAX_FRET, RANGES

# Expressive fields the renderer plays today; the rest are kept and shown but not yet heard.
RENDERED_ALL = ("dyn", "strum")
RENDERED_FRETTED = ("let_ring",)


@dataclass(frozen=True)
class Instrument:
    id: str
    name: str
    fretted: bool
    default_tuning: str | None = None  # a key of TUNINGS
    standard: str | None = None  # what tuning "standard" means for this instrument
    frets: int | None = None
    range_midi: tuple[int, int] | None = None  # sounding range for unfretted instruments
    renders: tuple[str, ...] = field(default=())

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
]}
