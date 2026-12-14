"""The MCP server's stateless core, called through a real MCP client in-process."""
import asyncio
import json

import pytest
from mcp import Client

from salieri.api import server
from salieri.api.findings import INVARIANTS
from salieri.api.transform import parse_interval, transpose_chord

TEXT = """salieri-score 0.1
title "Test"
tempo 90
meter 4/4
part gtr steel_guitar tuning=standard
part keys piano
form |: a :| b

section a bars=2
a 1:1 chord G
a 1:1 gtr s3f0 G3 1/4
a 1:1 keys B4 1/2
a 2:1 gtr s2f1 C4 1/2

section b bars=1
b 1:1 keys D5 1
"""


def call(name, args):
    async def go():
        async with Client(server.mcp) as c:
            return await c.call_tool(name, args)
    return asyncio.run(go())


@pytest.fixture(autouse=True)
def renders(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RENDERS", tmp_path)


def test_tools_are_listed_with_self_sufficient_descriptions():
    async def go():
        async with Client(server.mcp) as c:
            return (await c.list_tools()).tools, (await c.read_resource(server.GUIDE_URI)).contents[0].text
    tools, guide = asyncio.run(go())
    assert {"check_score", "transform_score", "render_audio", "render_view", "convert_score",
            "list_instruments"} <= {t.name for t in tools}
    for t in tools:
        if t.name in ("transform_score", "render_audio", "render_view", "convert_score"):
            assert "INVALID_SCORE" in t.description and "salieri://guide/format" in t.description
    for code, rule in INVARIANTS.items():
        assert code in guide and rule in guide


def test_check_reports_and_never_refuses():
    r = call("check_score", {"text": TEXT, "canonical": True})
    assert not r.is_error and r.structured_content["valid"] and r.structured_content["text"] == TEXT
    bad = TEXT.replace("s3f0 G3", "s3f0 A3")
    r = call("check_score", {"text": bad})
    assert not r.is_error and not r.structured_content["valid"]
    e = r.structured_content["errors"][0]
    assert e["code"] == "INV_AGREE" and e["at"]["bar"] == 1 and e["hint"] and e["rule"]


def test_invalid_scores_are_refused_with_findings():
    r = call("render_view", {"text": TEXT.replace("bars=1", "bars=0"), "view": "grid"})
    assert r.is_error and r.structured_content["code"] == "INVALID_SCORE"
    r = call("render_view", {"view": "grid"})
    assert r.is_error and r.structured_content["code"] == "BAD_REQUEST"


def test_transform_keeps_the_input_form():
    r = call("transform_score", {"text": TEXT, "op": "transpose", "interval": "+M2"})
    t = r.structured_content["text"]
    assert "a 1:1 chord A" in t and "a 1:1 gtr s3f2 A3 1/4" in t and "a 1:1 keys C#5 1/2" in t
    r = call("transform_score", {"text": TEXT, "op": "insert_bars", "section": "a", "at_bar": 2, "count": 1})
    assert "section a bars=3" in r.structured_content["text"] and "a 3:1 gtr s2f1 C4 1/2" in r.structured_content["text"]
    r = call("transform_score", {"text": TEXT, "op": "delete_bars", "section": "a", "from_bar": 1, "count": 1})
    assert "a 1:1 gtr s2f1 C4 1/2" in r.structured_content["text"]
    r = call("transform_score", {"text": TEXT, "op": "shift_time", "section": "b", "by": "4"})
    assert r.is_error and r.structured_content["code"] == "INVALID_RESULT"
    r = call("transform_score", {"text": TEXT, "op": "change_capo", "part": "gtr", "capo": 2})
    assert "part gtr steel_guitar tuning=standard capo=2" in r.structured_content["text"]
    assert "a 2:1 gtr s3f3 C4 1/2" in r.structured_content["text"]  # fret 1 - 2 < 0: re-placed, pitch kept


def test_intervals_keep_spelling():
    assert parse_interval("+M3") == (2, 4) and parse_interval("-P8") == (-7, -12) and parse_interval("A4") == (3, 6)
    assert transpose_chord("Bm7b5/F", 2, 3) == "Dm7b5/Ab"


def test_views_and_exports():
    r = call("render_view", {"text": TEXT, "view": "chart"})
    assert "Form:" in r.structured_content["text"]
    r = call("render_view", {"text": TEXT, "view": "notation"})
    assert r.structured_content["uri"].endswith(".svg") and r.content[0].type == "resource_link"
    r = call("convert_score", {"text": TEXT, "to": "musicxml"})
    assert (server.RENDERS / r.structured_content["uri"].rsplit("/", 1)[1]).read_text().count("<score-part ") == 2
    r = call("convert_score", {"text": TEXT, "to": "json"})
    assert r.structured_content["score"]["format"] == "salieri-score/0.1"
    r = call("render_audio", {"text": TEXT, "format": "midi"})
    assert r.structured_content["seconds"] == pytest.approx(20 * 60 / 90, abs=0.01)  # a a b = 5 bars of 4 beats


def test_instruments():
    r = call("list_instruments", {})
    ids = {i["id"] for i in r.structured_content["instruments"]}
    assert {"steel_guitar", "bass", "piano"} <= ids
    json.dumps(r.structured_content)
