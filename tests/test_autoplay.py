"""New music can wait for Play. Exercise the page without a live instance, provider, mic or sound."""
import importlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

WEB = Path(__file__).resolve().parents[1] / "salieri" / "web"
CHROME = (shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("chromium-browser")
          or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def test_autoplay_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("SALIERI_VAR", str(tmp_path))
    import salieri.app as appmod
    client = TestClient(importlib.reload(appmod).app)
    assert client.get("/api/settings").json()["autoplay"] is True
    assert client.put("/api/settings", json={"autoplay": False}).json()["autoplay"] is False
    assert client.put("/api/settings", json={"autoplay": "false"}).status_code == 400

    client = TestClient(importlib.reload(appmod).app)
    assert client.get("/api/settings").json()["autoplay"] is False
    assert client.put("/api/settings", json={"autoplay": True}).is_success
    assert client.get("/api/settings").json()["autoplay"] is True


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="Chrome or Chromium not installed")
@pytest.mark.parametrize("enabled", [True, False])
def test_result_playback(tmp_path, enabled):
    # Load the actual page with a fake settings endpoint. No settings tab visit before the first turn.
    for script in WEB.glob("*.js"):
        shutil.copy(script, tmp_path)
    setup = """
    const settings = {providers: {}, keys: {test: {}}, provider: 'test'};
    if (location.hash === '#off') settings.autoplay = false;
    window.fetch = async (path, opts) => {
      const data = {'api/settings': settings, 'api/sessions/current': {id: 's'},
        'api/sessions/s': {session: {}, messages: []}};
      if (path === 'api/settings' && opts.method === 'PUT') Object.assign(settings, JSON.parse(opts.body));
      return Response.json(data[path] || []);
    };
    """
    exercise = """
    window.onload = async () => {
      // A second load can finish after the first candidate and erase the turn under test.
      while (!lastSession) await new Promise(resolve => setTimeout(resolve, 10));
      const calls = [];
      const makePlayer = arrivalPlayer;
      let player;
      arrivalPlayer = () => player = makePlayer();
      HTMLMediaElement.prototype.play = async function() {
        calls.push(this.closest('.cand').id);
        if (this.onended) this.onended();
      };
      speak = async (_, text) => calls.push(text);
      const a = {id: 'a', label: 'A', title: 'First', audio: 'a.mp3'};
      const b = {id: 'b', label: 'B', title: 'Second', audio: 'b.mp3'};
      runTurn = async (_, ready) => {
        lastSession = {proposals: {a, b}};
        $('#log').innerHTML = '<div class="msg">' + candHTML(a) + candHTML(b) + '</div>';
        ready(a);  // A arrives early. The final message repeats A and adds B.
        return {id: 'm', text: 'Results', data: {candidates: ['a', 'b']}};
      };
      $('#input').value = 'Write a melody';
      await send();
      await player.done();
      noteSpeech('user', 'Give me two more');
      await onDelegation('voice');
      $('#cand-b .play').click();
      await localCommand('play A').act();
      await openTab('settings');
      const toggle = $('#autoplay');
      calls.push(toggle.checked);
      toggle.click();
      await new Promise(resolve => setTimeout(resolve, 0));
      calls.push(settings.autoplay);
      noteSpeech('user', 'Write a new melody');
      await onDelegation('voice');
      document.body.replaceChildren(document.createElement('output'));
      document.querySelector('output').textContent = JSON.stringify(calls);
    };
    """
    page = (WEB / "index.html").read_text().replace("<script>", f"<script>{setup}</script><script>", 1)
    path = tmp_path / "index.html"
    path.write_text(page.replace("</body>", f"<script>{exercise}</script></body>"))
    result = subprocess.run([CHROME, "--headless", "--disable-background-networking", "--mute-audio",
                             f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=8000", "--dump-dom",
                             path.as_uri() + ("#on" if enabled else "#off")],
                            capture_output=True, text=True, check=True, timeout=30)
    typed = ["cand-a", "cand-b"]
    voice = ["A: First", "cand-a", "B: Second", "cand-b"]
    manual = ["cand-b", "cand-a"]
    expected = (typed + voice if enabled else []) + manual + [enabled, not enabled] + ([] if enabled else voice)
    output = result.stdout.partition("<output>")[2].partition("</output>")[0]
    assert output, "The browser didn't finish the playback scenario"
    assert json.loads(output) == expected
