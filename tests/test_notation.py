"""Standard notation for unfretted parts: exact rhythm spelling, ties, triplets, key signature, and the engraving."""
from salieri.music.pitch import Pitch
from salieri.music.score import canonicalize
from salieri.notation import _split, _voices, key_fifths, musicxml, notation_svg
from salieri.views import page_views

PIANO = {
    "tempo_bpm": 72, "meter": "4/4",
    "parts": [{"id": "rh", "instrument": "piano"}, {"id": "lh", "instrument": "piano"}],
    "sections": [{"name": "A", "bars": 2}],
    "events": [
        {"part": "rh", "sec": "A", "t": 0, "d": 1.5, "chord": "G", "notes": [{"p": "D5"}]},
        {"part": "rh", "sec": "A", "t": 1.5, "d": 0.5, "notes": [{"p": "F#5"}]},
        {"part": "rh", "sec": "A", "t": 3, "d": 2, "notes": [{"p": "G5"}]},  # crosses the bar line
        {"part": "rh", "sec": "A", "t": 5, "d": "1/3", "notes": [{"p": "A5"}]},
        {"part": "rh", "sec": "A", "t": "16/3", "d": "1/3", "notes": [{"p": "B5"}]},
        {"part": "rh", "sec": "A", "t": "17/3", "d": "1/3", "notes": [{"p": "C6"}]},
        {"part": "lh", "sec": "A", "t": 0, "d": 4, "notes": [{"p": "G2"}, {"p": "D3"}]},
    ],
}


def test_rhythm_spelling():
    q = 24
    assert [(d, t) for _, d, t, _, _ in _split(0, 36)] == [(36, "quarter")]  # dotted quarter on the beat
    assert [(d, t) for _, d, t, _, _ in _split(12, 48)] == [(12, "eighth"), (24, "quarter")]  # never off the beat
    assert [(d, tri) for _, d, _, _, tri in _split(0, q)] == [(q, False)]
    assert all(tri for *_, tri in _split(0, 8))  # a triplet eighth


def test_key_signature_fewest_accidentals():
    g = [Pitch.parse(x) for x in ("G4", "F#4", "B4", "D5")]
    assert key_fifths(g) == 1
    assert key_fifths([Pitch.parse(x) for x in ("Bb3", "Eb4", "F4")]) == -2
    assert key_fifths([]) == 0


def test_voices_make_chords_and_a_second_voice():
    p = Pitch.parse
    v = _voices([(0, 24, p("C4")), (0, 24, p("E4")), (0, 48, p("G3")), (24, 48, p("D4"))])
    assert [(e.start, e.end, [str(x) for x in e.pitches]) for e in v[0]] == [(0, 24, ["C4", "E4"]), (24, 48, ["D4"])]
    assert [(e.start, e.end) for e in v[1]] == [(0, 48)]


def test_musicxml_has_ties_triplets_and_chords():
    s, rep = canonicalize(PIANO)
    assert not rep.errors, rep.errors
    xml = musicxml(s)
    assert xml.count("<score-part ") == 2 and "<group-symbol>brace</group-symbol>" in xml
    assert '<tie type="start"/>' in xml and '<tie type="stop"/>' in xml
    assert xml.count("<actual-notes>3</actual-notes>") == 3 and '<tuplet type="start"' in xml
    assert "<chord/>" in xml and "<fifths>1</fifths>" in xml
    assert "<root-step>G</root-step>" in xml and "<sign>F</sign>" in xml


def test_engraved_svg_and_page_views():
    s, _ = canonicalize(PIANO)
    pages = notation_svg(s, 1600)
    assert len(pages) == 1 and pages[0].lstrip().startswith("<svg") and "Verovio" in pages[0]
    v = page_views(s)
    assert v["notation"] is True and v["tab"] is None


def test_guitar_keeps_tab_and_gets_no_notation():
    raw = {"tempo_bpm": 90, "meter": "4/4", "parts": [{"id": "g", "instrument": "steel_guitar"}],
           "events": [{"part": "g", "t": 0, "d": 1, "notes": [{"s": 1, "f": 0}]}]}
    s, _ = canonicalize(raw)
    assert musicxml(s) is None and notation_svg(s) == []
    v = page_views(s)
    assert v["notation"] is False and [p["id"] for p in v["tab"]["parts"]] == ["g"]


def test_mixed_band_splits_tab_and_notation():
    raw = {"tempo_bpm": 90, "meter": "4/4",
           "parts": [{"id": "g", "instrument": "steel_guitar"}, {"id": "p", "instrument": "piano"}],
           "events": [{"part": "g", "t": 0, "d": 1, "notes": [{"s": 1, "f": 0}]},
                      {"part": "p", "t": 0, "d": 1, "notes": [{"p": "C4"}]}]}
    s, _ = canonicalize(raw)
    v = page_views(s)
    assert v["notation"] and [p["id"] for p in v["tab"]["parts"]] == ["g"]
    assert musicxml(s).count("<score-part ") == 1


def test_lone_piano_part_gets_a_grand_staff():
    from salieri.api.scoredoc import check_text
    from salieri import scores
    text = ("salieri-score 0.1\ntempo 70\nmeter 4/4\npart pno piano\nform a\n\nsection a bars=1\n"
            "a 1:1 pno D2 1\na 1:1 pno A5 1/2\na 1:3 pno F#4 1/2\n")
    doc, _, _ = check_text(text)
    s, _ = scores.load(doc)
    x = musicxml(s)
    assert "<staves>2</staves>" in x and '<clef number="2"><sign>F</sign>' in x
    assert x.count("<staff>1</staff>") == 2 and x.count("<staff>2</staff>") == 1


def test_notation_follows_the_form_with_repeats():
    from salieri.api.scoredoc import check

    def sec(i, bars, pitch):
        return {"id": i, "bars": bars, "notes": [{"at": f"{b}:1", "part": "p", "pitch": pitch, "dur": "3/4"}
                                                 for b in range(1, bars + 1)]}
    doc = {"format": "salieri-score/0.1", "title": "T", "tempo": 120, "meter": "3/4", "key": "A minor",
           "parts": [{"id": "p", "instrument": "piano"}],
           "sections": [sec("a", 2, "A4"), sec("b", 2, "C5"), sec("end", 1, "A3")],
           "form": [{"repeat": ["a"], "times": 3}, "b", {"repeat": ["a"]}, "end"]}
    _, score, _ = check(doc)
    xml = musicxml(score)
    assert xml.count("<measure ") == 2 + 2 + 2 + 1  # a, b, a again (written out), end
    assert xml.count('<repeat direction="forward"/>') == 2
    assert '<repeat direction="backward" times="3"/>' in xml and '<repeat direction="backward" times="2"/>' in xml
    assert "3×</words>" in xml and "2×</words>" not in xml  # twice is what the sign already says


def test_section_labels_stay_on_the_page():
    import re
    from salieri.api.scoredoc import check
    secs = [{"id": f"s{i}", "name": f"Song over the wheel {i}", "bars": 1,
             "notes": [{"at": "1:1", "part": "p", "pitch": "C5", "dur": "3/4"}]} for i in range(14)]
    doc = {"format": "salieri-score/0.1", "title": "T", "tempo": 144, "meter": "3/4", "key": "A minor",
           "parts": [{"id": "p", "instrument": "piano"}], "sections": secs, "form": [s["id"] for s in secs]}
    _, score, _ = check(doc)
    for svg in notation_svg(score):
        width = int(re.search(r'class="definition-scale"[^>]*viewBox="0 0 (\d+)', svg).group(1))
        boxes = [(int(x), int(w)) for x, w in
                 re.findall(r'class="reh"[^>]*>\s*<rect [^>]*?x="(-?\d+)"[^>]*?width="(\d+)"', svg)]
        assert boxes and all(-400 <= x and x + w <= width - 800 for x, w in boxes)


def test_comp_with_a_bass_line_gets_a_grand_staff_with_chords_kept_together():
    from salieri.music.pitch import Pitch
    from salieri.notation import _staffing
    chords = [["D2", "B3", "D4", "F#4", "A4"], ["C2", "C4", "E4", "G4"], ["D2", "C#4", "E4", "G4", "B4"]]
    notes = [(i * 24, i * 24 + 24, Pitch.parse(p)) for i, ch in enumerate(chords) for p in ch]
    kind, split = _staffing(notes, keyed=True)
    assert kind == "grand" and 37 < split <= 59  # bass notes below, every chord whole on the treble staff
    assert _staffing(notes, keyed=False)[0] in ("treble", "bass")  # only keyboard parts get two staves
    tune = [(i * 24, i * 24 + 24, Pitch.parse(p)) for i, p in enumerate(["E4", "G4", "B4", "D5"])]
    assert _staffing(tune, keyed=True) == ("treble", None)
    low = [(i * 24, i * 24 + 24, Pitch.parse(p)) for i, p in enumerate(["E2", "G2", "B2", "D3"])]
    assert _staffing(low, keyed=False) == ("bass", None)
