"""Run a local page scenario in a disposable, muted Chrome profile."""
import json
from pathlib import Path
import shutil
import subprocess

WEB = Path(__file__).resolve().parents[1] / "salieri" / "web"
CHROME = (shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("chromium-browser")
          or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def run_browser(tmp_path, setup, exercise, *, fragment="", budget=5000):
    for script in WEB.glob("*.js"):
        shutil.copy(script, tmp_path)
    page = (WEB / "index.html").read_text().replace("<script>", f"<script>{setup}</script><script>", 1)
    path = tmp_path / "index.html"
    path.write_text(page.replace("</body>", f"<script>{exercise}</script></body>"))
    # A disposable profile alone still lets Chrome prompt for the macOS login keychain.
    result = subprocess.run(
        [CHROME, "--headless", "--disable-background-networking", "--mute-audio",
         "--use-mock-keychain", "--password-store=basic", "--no-first-run", "--no-default-browser-check",
         f"--user-data-dir={tmp_path / 'profile'}", f"--virtual-time-budget={budget}", "--dump-dom",
         path.as_uri() + fragment],
        capture_output=True, text=True, check=True, timeout=30,
    )
    out = result.stdout.partition("<output>")[2].partition("</output>")[0]
    assert out, "Browser did not finish the playback scenario"
    return json.loads(out)
