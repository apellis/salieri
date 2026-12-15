"""Exercise real reloads in a private Chrome profile with an isolated session API."""
from pathlib import Path

import pytest

from tests.test_autoplay import CHROME
from tests.test_playback import _browser


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="Chrome or Chromium not installed")
def test_refresh_keeps_selection_and_new_session_but_skips_archived_and_deleted(tmp_path):
    setup = """
    const step = Number(sessionStorage.step || 0);
    const requests = [];
    window.fetch = async (path, opts) => {
      if (path === 'api/sessions/current') {
        requests.push('current');
        return Response.json({id:'s_recent'});
      }
      if (path === 'api/sessions' && opts.method === 'POST') {
        requests.push('new');
        return Response.json({id:'s_empty'});
      }
      if (path.startsWith('api/sessions/')) {
        const id = path.split('/').at(-1);
        requests.push(id);
        if (step === 4 && id === 's_gone') return new Response('', {status:404});
        const archived = step === 3 && id === 's_old' ? 100 : null;
        return Response.json({session:{id, archived}, proposals:{},
          messages:id === 's_empty' ? [] : [{role:'user',id:'m',text:id,data:{}}]});
      }
      return Response.json([]);
    };
    """
    exercise = """
    window.onload = async () => {
      while (!lastSession) await new Promise(r => setTimeout(r,10));
      const rows = JSON.parse(sessionStorage.rows || '[]');
      rows.push([sid, $('#log .b')?.textContent, [...requests]]);
      if (step === 0) await loadSession('s_old');  // choose an older session
      if (step === 1) await $('#newbtn').onclick();
      if (step === 2) await loadSession('s_old');  // archived elsewhere before reload
      if (step === 3) await loadSession('s_gone'); // deleted elsewhere before reload
      if (step < 4) {
        sessionStorage.rows = JSON.stringify(rows);
        sessionStorage.step = step + 1;
        location.reload();
      } else {
        document.body.replaceChildren(document.createElement('output'));
        $('output').textContent = JSON.stringify(rows);
      }
    };
    """
    assert _browser(tmp_path, setup, exercise) == [
        ["s_recent", "s_recent", ["current", "s_recent"]],
        ["s_old", "s_old", ["s_old"]],
        ["s_empty", None, ["s_empty"]],
        ["s_recent", "s_recent", ["s_old", "current", "s_recent"]],
        ["s_recent", "s_recent", ["s_gone", "current", "s_recent"]],
    ]


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="Chrome or Chromium not installed")
def test_late_refresh_cannot_replace_intentional_new_session(tmp_path):
    setup = """
    history.replaceState({salieriSession:'s_previous'}, '');
    let finish;
    const opened = [];
    window.fetch = async (path, opts) => {
      if (path === 'api/sessions/s_previous') return new Promise(resolve => { finish = resolve; });
      if (path === 'api/sessions' && opts.method === 'POST') {
        opened.push('new');
        return Response.json({id:'s_empty'});
      }
      if (path === 'api/sessions/s_empty')
        return Response.json({session:{id:'s_empty'}, messages:[], proposals:{}});
      if (path === 'api/sessions/current') opened.push('fallback');
      return Response.json([]);
    };
    """
    exercise = """
    window.onload = async () => {
      await $('#newbtn').onclick();
      finish(new Response('', {status:404}));
      await new Promise(r => setTimeout(r, 0));
      const result = [sid, history.state.salieriSession, !!$('#log .empty'), opened];
      document.body.replaceChildren(document.createElement('output'));
      $('output').textContent = JSON.stringify(result);
    };
    """
    assert _browser(tmp_path, setup, exercise) == ["s_empty", "s_empty", True, ["new"]]
