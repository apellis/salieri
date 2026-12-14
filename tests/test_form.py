"""Form: sections written once, played in form order; views align parts like a score and wrap long lines."""
from salieri.composer import compose
from salieri.music.score import canonicalize, performed
from salieri.views import MAX_WIDTH, grid

SONG = {
    "tempo_bpm": 90, "meter": "4/4",
    "parts": [{"id": "mel", "instrument": "piano"}, {"id": "gtr", "instrument": "steel_guitar", "tuning": "DADGAD"}],
    "sections": [{"name": "A", "bars": 2}, {"name": "B", "bars": 1, "label": "bridge"}],
    "form": ["A", "A", "B", "A"],
    "events": [
        {"part": "gtr", "sec": "A", "t": 0, "d": 4, "chord": "D5", "shape": "0 0 0 0 0 0"},
        {"part": "mel", "sec": "A", "t": 0, "d": 2, "notes": [{"p": "F#5"}]},
        {"part": "gtr", "sec": "A", "t": 4, "d": 4, "chord": "G", "shape": "x 5 4 0 0 0"},
        {"part": "gtr", "sec": "B", "t": 0, "d": 4, "chord": "A", "shape": "x 0 2 2 0 0"},
        {"part": "mel", "sec": "B", "t": 2, "d": 2, "notes": [{"p": "E5"}]},
    ],
}


def test_sections_and_form_expand_for_playback():
    s, rep = canonicalize(SONG)
    assert not rep.errors, rep.errors
    assert rep.facts[0].startswith("sections: A 2 bars, B 1 bars; form A A B A = 7 bars played")
    heard = performed(s)
    assert heard.length_beats == 28
    mel = [(n.t, str(n.pitch)) for n in heard.notes if n.part == "mel"]
    assert mel == [(0, "F#5"), (8, "F#5"), (18, "E5"), (20, "F#5")]


def test_section_errors():
    bad = {**SONG, "form": ["A", "C"], "events": SONG["events"] + [{"part": "gtr", "t": 0, "d": 1, "shape": "0 0 0 0 0 0"},
                                                                    {"part": "gtr", "sec": "B", "t": 4, "d": 1, "shape": "0 0 0 0 0 0"}]}
    _, rep = canonicalize(bad)
    text = " ".join(rep.errors)
    assert "'C', which is not defined" in text and "needs 'sec'" in text and "past the end of section B" in text


def test_grid_aligns_bar_lines_across_parts():
    s, _ = canonicalize(SONG)
    g = grid(s)
    staff = [ln for ln in g.splitlines() if "|" in ln]
    first_system = staff[: 1 + 1 + 1 + 6]  # mel header, mel row, gtr header, 6 strings
    bars = {tuple(i for i, ch in enumerate(ln) if ch == "|") for ln in first_system}
    assert len(bars) == 1, g  # every row's bar lines sit in the same columns


def test_long_music_wraps():
    events = [{"part": "g", "t": i, "d": 1, "notes": [{"s": 1, "f": 10 + i % 5}]} for i in range(64)]
    s, rep = canonicalize({"tempo_bpm": 120, "meter": "4/4",
                           "parts": [{"id": "g", "instrument": "steel_guitar"}], "events": events})
    text = grid(s)
    lines = text.splitlines()
    assert max(len(x) for x in lines) <= MAX_WIDTH + 8
    assert text.count("\n\n") >= 1  # more than one system
    assert not any(x.startswith("bar ") for x in lines)  # systems are not labelled with bar numbers


class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Usage:
    input_tokens = output_tokens = cache_read_input_tokens = cache_creation_input_tokens = 1

    def model_dump(self):
        return {}


class _FakeClient:
    """Two rounds: check one score, then submit referencing it by index."""
    def __init__(self):
        self.round = 0
        self.messages = self

    def stream(self, **kw):
        self.round += 1
        if self.round == 1:
            content = [_Block(type="tool_use", id="t1", name="check_scores", input={"scores": [SONG]})]
        else:
            content = [_Block(type="tool_use", id="t2", name="submit", input={
                "reply": "One song.", "candidates": [{"title": "Song", "idea": "Listen for the bridge.", "score_ref": 0}]})]
        msg = _Block(content=content, usage=_Usage(), stop_reason="tool_use")

        class _S:
            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False

            def get_final_message(s):
                return msg
        return _S()


def test_submit_can_reference_checked_score():
    res = compose("ctx", "write a song", 50, "", client=_FakeClient())
    assert res.candidates[0]["score"] == SONG
    assert "score_ref" not in res.candidates[0]
