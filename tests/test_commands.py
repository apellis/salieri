"""Page-side playback commands: only whole-utterance commands are handled locally; everything else is a request."""
import json
import pathlib
import shutil
import subprocess

import pytest

JS = pathlib.Path(__file__).resolve().parent.parent / "salieri" / "web" / "commands.js"

CASES = {
    # commands
    "stop": {"kind": "stop"},
    "Stop.": {"kind": "stop"},
    "okay stop please": {"kind": "stop"},
    "pause": {"kind": "pause"},
    "okay pause please": {"kind": "pause"},
    "stop the music": {"kind": "stop"},
    "again": {"kind": "replay"},
    "play them again": {"kind": "replay"},
    "one more time, please": {"kind": "replay"},
    "play all": {"kind": "replay"},
    "play B": {"kind": "play", "pick": "b"},
    "Play a.": {"kind": "play", "pick": "a"},
    "can you play version C": {"kind": "play", "pick": "c"},
    "let me hear option b again": {"kind": "play", "pick": "b"},
    "loop A please": {"kind": "loop", "pick": "a"},
    "keep B": {"kind": "keep", "pick": "b"},
    "keep that one": {"kind": "keep", "pick": None},
    "Save it.": {"kind": "keep", "pick": None},
    "okay remember that one please": {"kind": "keep", "pick": None},
    "keep version a": {"kind": "keep", "pick": "a"},
    "go with B": {"kind": "keep", "pick": "b"},
    "yes": {"kind": "keep", "pick": None},
    "Sounds good!": {"kind": "keep", "pick": None},
    "thumbs up": {"kind": "keep", "pick": None},
    "no": {"kind": "reject"},
    "none of these": {"kind": "reject"},
    "thumbs down please": {"kind": "reject"},
    "undo": {"kind": "undo"},
    "half speed": {"kind": "speed", "rate": 0.5},
    "play it at three-quarter speed": {"kind": "speed", "rate": 0.75},
    "normal speed please": {"kind": "speed", "rate": 1},
    # requests that merely start like a command go to the composer
    "play a jazzier version": None,
    "can you play a bit slower": None,
    "I want to hear a darker bridge": None,
    "stop using so many open strings": None,
    "pause it": None,
    "pause that": None,
    "pause playing": None,
    "pause the music": None,
    "again but slower": None,
    "play it again in D": None,
    "loop a four bar groove": None,
    "keep the first four bars but change the ending": None,
    "remember that I hate tremolo": None,
    "keep it simple": None,
    "yes but make it slower": None,
    "no, make the bridge darker": None,
    "undo the last two bars": None,
    "half speed but in D": None,
    "": None,
}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_parse_command():
    script = ("const {parseCommand} = require(%s);"
              "const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
              "console.log(JSON.stringify(cases.map(parseCommand)));") % json.dumps(str(JS))
    out = subprocess.run(["node", "-e", script], input=json.dumps(list(CASES)), capture_output=True,
                         text=True, check=True).stdout
    got = dict(zip(CASES, json.loads(out)))
    assert got == CASES


def test_page_loads_commands_module(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import importlib
    import salieri.app as appmod
    importlib.reload(appmod)
    from fastapi.testclient import TestClient
    c = TestClient(appmod.app)
    assert '<script src="commands.js?v=' in c.get("/").text
    r = c.get("/commands.js")
    assert r.status_code == 200 and "parseCommand" in r.text
