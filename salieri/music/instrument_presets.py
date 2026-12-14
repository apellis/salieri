"""Named score instruments backed by MuseScore General's melodic bank 0.

Programs are zero-based General MIDI numbers, shared by rendering and MIDI export.
IDs are persisted in scores; do not rename them when changing a display label or sample source.
"""
from typing import NamedTuple


class Preset(NamedTuple):
    name: str
    family: str
    program: int


SOUNDFONT_PRESETS = {
    id_: Preset(name, family, program)
    for family, entries in {
        "Brass": (
            ("trumpet", "Trumpet", 56), ("trombone", "Trombone", 57), ("tuba", "Tuba", 58),
            ("muted_trumpet", "Muted trumpet", 59), ("french_horn", "French horn", 60),
            ("brass_section", "Brass section", 61),
        ),
        "Woodwinds": (
            ("piccolo", "Piccolo", 72), ("flute", "Flute", 73), ("recorder", "Recorder", 74),
            ("pan_flute", "Pan flute", 75), ("oboe", "Oboe", 68), ("english_horn", "English horn", 69),
            ("bassoon", "Bassoon", 70), ("clarinet", "Clarinet", 71),
        ),
        "Saxophones": (
            ("soprano_sax", "Soprano saxophone", 64), ("alto_sax", "Alto saxophone", 65),
            ("tenor_sax", "Tenor saxophone", 66), ("baritone_sax", "Baritone saxophone", 67),
        ),
        "Strings": (
            ("violin", "Violin", 40), ("viola", "Viola", 41), ("cello", "Cello", 42),
            ("contrabass", "Bowed double bass", 43), ("pizzicato_strings", "Pizzicato string section", 45),
            ("harp", "Orchestral harp", 46), ("string_ensemble", "String ensemble", 48),
            ("slow_strings", "Slow string ensemble", 49),
        ),
        "Keys and organs": (
            ("harpsichord", "Harpsichord", 6), ("clavinet", "Clavinet", 7),
            ("drawbar_organ", "Drawbar organ", 16), ("pipe_organ", "Pipe organ", 19),
            ("accordion", "Accordion", 21),
        ),
        "Pitched percussion": (
            ("celesta", "Celesta", 8), ("glockenspiel", "Glockenspiel", 9), ("vibraphone", "Vibraphone", 11),
            ("marimba", "Marimba", 12), ("xylophone", "Xylophone", 13), ("tubular_bells", "Tubular bells", 14),
            ("timpani", "Timpani", 47), ("steel_drums", "Steel drums", 114), ("kalimba", "Kalimba", 108),
        ),
        "Other plucked strings": (
            ("dulcimer", "Dulcimer", 15), ("sitar", "Sitar", 104), ("koto", "Koto", 107),
        ),
        "Voices and synths": (
            ("choir", "Choir aahs", 52), ("voice_oohs", "Voice oohs", 53),
            ("square_lead", "Square-wave lead", 80), ("saw_lead", "Sawtooth lead", 81),
        ),
    }.items()
    for id_, name, program in entries
}

MIDI_PITCH_RANGE = (0, 127)  # the sampler's key domain, not a claim about acoustic playability
