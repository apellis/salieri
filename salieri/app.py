"""Salieri web service: the Conductor (plain code) plus HTTP API and the desktop web page."""
from __future__ import annotations

import base64
import binascii
import json
import os
import pathlib
import re
import threading
import time
import traceback

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from salieri import access, composer as composer_mod
from salieri import providers
from salieri import scores
from salieri.music.midi import to_midi_bytes
from salieri.music.score import is_lead_sheet, performed, with_piano_comp
from salieri.notation import notation_svg
from salieri.render import encode, render
from salieri.store import Store
from salieri.views import page_views, views

ROOT = pathlib.Path(__file__).resolve().parent.parent
VAR = pathlib.Path(os.environ.get("SALIERI_VAR", ROOT / "var"))
MEDIA = VAR / "media"
WEB = pathlib.Path(__file__).resolve().parent / "web"
# Single user until accounts exist; every row already carries user_id. The id is neutral:
# existing installs with data under another id can set SALIERI_USER to keep using it.
USER = os.environ.get("SALIERI_USER", "local")
ADMINS = {USER}
# Spend guards for composer calls (USD). A turn stops once it has spent TURN_CAP; no new turn starts once the last
# 24 hours have spent DAILY_CAP.
TURN_CAP_USD = float(os.environ.get("SALIERI_TURN_CAP_USD", 10))
DAILY_CAP_USD = float(os.environ.get("SALIERI_DAILY_CAP_USD", 50))
LABELS = "ABCDEFG"
# Which composer runs turns: "agent" edits drafts in the MCP workspace through the Claude Agent SDK runner;
# "classic" is the original single-loop composer. Switchable per deployment while the agent composer settles in.
COMPOSER = os.environ.get("SALIERI_COMPOSER", "agent")  # "classic" = the one-shot composer
MCP_DB = VAR / "mcp.db"
MCP_RENDERS = VAR / "mcp-renders"

store = Store(VAR / "salieri.db")
store.adopt_legacy_user(USER)  # pre-neutral builds used a personal user id; keep that data usable
app = FastAPI(title="Salieri")

# ---- request hygiene ---------------------------------------------------------------------------
# There are no accounts yet, so anything that can make this browser send a request could start paid turns or plant
# memory. Requests that change state must come from Salieri's own pages: browsers mark a request from another site
# (Sec-Fetch-Site: cross-site, or a mismatched Origin), and a page elsewhere can't send a JSON body here without a
# CORS preflight, which this app never grants.
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                    "Referrer-Policy": "same-origin"}


def _origin_ok(req: Request) -> bool:
    origin = req.headers.get("origin")
    if origin is None:
        return True  # not sent by every same-origin request; the other checks still hold
    if origin == "null":
        return False  # sandboxed frames, file: pages and redirects from other sites
    host = origin.split("://", 1)[-1]
    allowed = {req.headers.get("host")}
    if os.environ.get("SALIERI_TRUST_PROXY") == "1":  # only a proxy we operate may speak for the host
        allowed.add(req.headers.get("x-forwarded-host"))
    allowed |= {h.strip() for h in os.environ.get("SALIERI_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return host in allowed


LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _host_ok(req: Request) -> bool:
    """The Host header must be one we expect. This is the DNS-rebinding defence for the
    passwordless default: a hostile site resolving its own name to 127.0.0.1 arrives with
    its own name in Host and is refused, whatever the port publication. With a password
    set the gate authenticates the client anyway; extra names can be allowed explicitly
    with SALIERI_ALLOWED_HOSTS (e.g. a LAN hostname)."""
    host = (req.headers.get("host") or "").strip().lower()
    host = host[1:].split("]")[0] if host.startswith("[") else host.split(":")[0]
    if host in LOOPBACK_HOSTS:
        return True
    allowed = set()
    for h in os.environ.get("SALIERI_ALLOWED_HOSTS", "").split(","):
        h = h.strip().lower()
        if h:
            allowed.add(h[1:].split("]")[0] if h.startswith("[") else h.split(":")[0])
    if host in allowed or os.environ.get("SALIERI_ACCESS_PASSWORD_HASH"):
        return True
    return False


def _request_problem(req: Request) -> str | None:
    if req.url.path in ("/login", "/logout"):
        return None  # the access gate's own form posts; handled (and rate-limited) there
    if req.method not in UNSAFE:
        return None
    if req.headers.get("sec-fetch-site") == "cross-site":
        return "cross-site request refused"
    if not _origin_ok(req):
        return "request from another origin refused"
    ctype = req.headers.get("content-type", "").split(";")[0].strip().lower()
    has_body = req.headers.get("content-length", "0") != "0" or "transfer-encoding" in req.headers
    if (ctype or has_body) and ctype != "application/json":  # forms always send a type, even with no fields
        return "send JSON (Content-Type: application/json)"
    return None


@app.middleware("http")
async def _hygiene(req: Request, call_next):
    if not _host_ok(req):
        resp = JSONResponse({"detail": "unrecognized host"}, status_code=400)
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        return resp
    problem = _request_problem(req)
    if problem:
        resp = JSONResponse({"detail": problem}, status_code=403 if "refused" in problem else 415)
    else:
        resp = await call_next(req)
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp


# ---- local access gate (self-hosted LAN mode) ---------------------------------------------------
# On only when SALIERI_ACCESS_PASSWORD_HASH is set (docs/self-hosted.md). Loopback-only
# installs may run without it; main() refuses a non-loopback bind without it.
ACCESS_HASH = os.environ.get("SALIERI_ACCESS_PASSWORD_HASH", "")
_access_secret = access.load_or_create_secret(VAR) if ACCESS_HASH else b""
_login_fails: dict[str, list[float]] = {}


@app.middleware("http")
async def _access_gate(req: Request, call_next):
    if not ACCESS_HASH or req.url.path in ("/healthz", "/login", "/logout"):
        return await call_next(req)
    if access.verify_token(_access_secret, req.cookies.get(access.COOKIE), binding=ACCESS_HASH):
        return await call_next(req)
    if req.url.path.startswith(("/api/", "/media/")):
        return JSONResponse({"detail": "login required"}, status_code=401)
    return Response(status_code=303, headers={"Location": "/login"})


_LOGIN_PAGE = """<!doctype html><meta charset=utf-8><title>Salieri — sign in</title>
<style>body{font-family:system-ui;max-width:20rem;margin:4rem auto;padding:0 1rem}
input,button{font-size:1rem;padding:.5rem;width:100%;margin:.4rem 0}</style>
<h1>Salieri</h1><p>This instance is password-protected.</p>
<form method=post action=/login><input type=password name=password autocomplete=current-password
placeholder="Access password" autofocus><button>Sign in</button></form>"""


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return _LOGIN_PAGE if ACCESS_HASH else Response(status_code=303, headers={"Location": "/"})


@app.post("/login")
async def login(req: Request):
    if not ACCESS_HASH:
        return Response(status_code=303, headers={"Location": "/"})
    now = time.time()
    fails = [t for t in _login_fails.get(req.client.host if req.client else "?", []) if now - t < 300]
    if len(fails) >= 5:
        raise HTTPException(429, "too many attempts; wait a few minutes")
    form = await req.form()
    if access.verify_password(str(form.get("password", "")), ACCESS_HASH):
        _login_fails.pop(req.client.host if req.client else "?", None)
        resp = Response(status_code=303, headers={"Location": "/"})
        https = req.url.scheme == "https" or (
            os.environ.get("SALIERI_TRUST_PROXY") == "1" and req.headers.get("x-forwarded-proto") == "https")
        resp.set_cookie(access.COOKIE, access.make_token(_access_secret, binding=ACCESS_HASH),
                        max_age=access.TOKEN_TTL_S, httponly=True, samesite="lax", path="/",
                        secure=bool(https))
        return resp
    fails.append(now)
    _login_fails[req.client.host if req.client else "?"] = fails
    return HTMLResponse(_LOGIN_PAGE + "<p>Wrong password.</p>", status_code=401)


@app.post("/logout")
def logout():
    resp = Response(status_code=303, headers={"Location": "/login" if ACCESS_HASH else "/"})
    resp.delete_cookie(access.COOKIE, path="/")
    return resp


async def _body(req: Request) -> dict:
    """The request's JSON object; anything else is a 400, never a 500. An empty body reads as {}."""
    raw = await req.body()
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "body is not valid JSON")
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be a JSON object")
    return body

# No seeded personal memory, ever: a new user starts with an empty memory, and anything
# in it got there from that user's own use. (There must never be per-person defaults in
# the shipped code; this is a public repository.)


@app.on_event("startup")
def _adopt_on_start() -> None:
    if COMPOSER == "agent":
        try:
            _adopt_workspace_pieces(_workspace())
        except Exception:  # noqa: BLE001  never block startup on this
            traceback.print_exc()


RESUME_WITHIN_S = 15 * 60  # an interrupted turn older than this is not worth resuming: the user has moved on


@app.on_event("startup")
def _resume_interrupted_jobs() -> None:
    """A restart kills turns mid-flight. A turn that had not reached the composer yet is run again under the same job
    id, so a waiting page still gets its answer. A turn that had is never run again: that would bill it twice, repeat
    its memory writes, and loop forever if the turn itself is what kills the process. It stops, keeps what was ready,
    and says how to retry."""
    for j in store.q("select * from jobs where status not in ('done', 'error', 'cancelled')"):
        resume_job(j)


def resume_job(j: dict) -> None:
    sid = j["session_id"]
    msg = next((m for m in store.messages(sid) if m["role"] == "user" and m["created"] >= j["created"] - 1), None)
    text = j.get("text") or (msg and msg["text"])
    fresh = time.time() - j["created"] < RESUME_WITHIN_S
    if not (j.get("attempts") or 0) and text and fresh:
        print(f"resuming interrupted job {j['id']}", flush=True)
        store.set_job(j["id"], "queued")
        threading.Thread(target=_run_turn, args=(j["id"], sid, text, msg["created"] if msg else None),
                         daemon=True).start()
        return
    result = j["result"] if isinstance(j["result"], dict) else json.loads(j["result"] or "{}")
    mid = result.get("message_id")
    if mid:  # an answer in progress: keep what was ready and stop showing it as in progress
        row = store.q("select data from messages where id=?", mid)
        data = json.loads(row[0]["data"]) if row else {}
        if data.get("pending"):
            data["pending"] = False
            store.x("update messages set data=? where id=?", json.dumps(data), mid)
            if data.get("candidates"):
                store.x("update messages set text=? where id=? and text=''", _close_note(), mid)
    if store.set_job(j["id"], "error", error="interrupted by a restart"):
        store.add_message(sid, "system", "Salieri restarted while answering this, so it stopped here"
                          + (" (what was ready is kept)" if mid else "")
                          + ". Send your message again to retry.")


# ---- conductor ---------------------------------------------------------------------------------

def _context(sid: str, before: float | None = None, mcp: tuple[str, int | None] | None = None) -> str:
    """What the composer knows about the session. With mcp=(workspace piece, kept version), scores are given as
    workspace refs for the agent composer to read, instead of inline JSON."""
    s = store.session(sid)
    lines = [f"Session {sid}."]
    if s["piece_id"]:
        p = store.piece(s["piece_id"])
        mem = p["memory"]
        lines.append(f"Piece: {p['name']}")
        if mem.get("intent"):
            lines.append(f"Intent (user's words): {mem['intent']}")
        if mem.get("ideas"):
            lines.append("Ideas to try: " + "; ".join(mem["ideas"][-12:]))
        if mem.get("rejected"):
            lines.append("Rejected: " + "; ".join(mem["rejected"][-12:]))
        if mcp is not None:
            lines.append(f"Kept version: {mcp[0]}/main@{mcp[1]} (read it with read_draft or check_score ref)"
                         if mcp[1] else "No kept version yet.")
        elif p["head_score"]:
            lines.append("Current kept version (score JSON): " + json.dumps(p["head_score"], separators=(",", ":")))
    others = [p for p in store.saved_pieces(USER) if p["id"] != s["piece_id"]]
    if others:
        lines.append("The user's other saved pieces (id, name, last changed), newest first. To work on one, call "
                     "open_piece with its id:")
        lines += [f"- {p['id']} \"{p['name']}\" {time.strftime('%Y-%m-%d %H:%M', time.localtime(p['updated']))}"
                  for p in others]
    else:
        lines.append("The user has no other saved pieces.")
    props = [c for c in store.proposals(sid) if before is None or c["created"] < before][-9:]
    if props:
        decisions = {m["id"]: m["data"].get("decision") for m in store.messages(sid)}
        latest = props[-1]["message_id"]
        head = (store.piece(s["piece_id"]) or {}).get("head_score") if s["piece_id"] else None
        lines.append("Recent candidates offered in this session (id, label, status, title, idea, score). Status: "
                     "[current] is the kept version; [accepted earlier] was kept before a later change; "
                     "[rejected] the user turned down; [pending] still awaits the user's thumbs up or down; "
                     "[not chosen] was passed over without a decision; [example] only illustrated an answer.")
        for c in props:
            d = decisions.get(c["message_id"]) or {}
            if c["report"].get("kind") == "example":
                tag = "example"
            elif d.get("status") == "accepted":
                tag = ("current" if c["kept"] and c["score"] == head else "accepted earlier") \
                    if d.get("cid") == c["id"] else "not chosen"
            elif d.get("status") == "rejected":
                tag = "rejected"
            else:
                tag = "pending" if c["message_id"] == latest else "not chosen"
            kept = f" [{tag}]"
            ref = (c.get("report") or {}).get("ref")
            body = (f"ref {ref}" if ref else "(older score, not in the workspace)") if mcp is not None \
                else json.dumps(c["score"], separators=(",", ":"))
            lines.append(f"- {c['id']} {c['label']}{kept}: {c['title']} - {c['idea']} :: {body}")
    msgs = [m for m in store.messages(sid) if before is None or m["created"] < before][-16:]
    if msgs:
        lines.append("Conversation so far:")
        for m in msgs:
            lines.append(f"{m['role']}: {m['text']}")
    return "\n".join(lines)


def _workspace():
    from salieri.api.workspace import Workspace
    MCP_DB.parent.mkdir(parents=True, exist_ok=True)
    return Workspace(MCP_DB)


def _adopt_workspace_pieces(ws) -> list[str]:
    """Pieces the composer made in the workspace itself (create_piece, e.g. moving a candidate into a piece of its
    own) become the user's pieces, with their saved version kept, so any later session can find and open them.
    Returns the app piece ids adopted."""
    from salieri.api.findings import errors
    from salieri.api.scoredoc import check_text
    from salieri.api.workspace import WorkspaceError
    linked = {r["mcp_piece"] for r in store.q("select mcp_piece from mcp_links")}
    adopted = []
    for wp in ws.list_pieces():
        if wp["piece"] in linked:
            continue
        try:
            text = ws.resolve(wp["piece"]).text  # canonical version, else main's newest
        except WorkspaceError:
            continue  # nothing saved yet: not a piece the user can come back to
        doc, score, f = check_text(text)
        if score is None or errors(f):
            continue
        pid = store.new_piece(USER, wp["title"])
        store.link_mcp(pid, wp["piece"])
        store.commit(pid, doc, "saved by the composer")
        adopted.append(pid)
    return adopted


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def _named_piece(sid: str, text: str) -> dict | None:
    """In a fresh session, a saved piece the user names by its title: the session opens it before the composer
    starts, so every lane builds on it."""
    s = store.session(sid)
    if store.messages(sid) or store.proposals(sid):
        return None
    if s["piece_id"] and (store.piece(s["piece_id"]) or {}).get("head"):
        return None
    said = f" {_norm_title(text)} "
    hits = [p for p in store.saved_pieces(USER, limit=200) if p["id"] != s["piece_id"]
            and len(_norm_title(p["name"])) >= 3 and not p["name"].startswith("Untitled")
            and f" {_norm_title(p['name'])} " in said]
    return max(hits, key=lambda p: len(p["name"])) if hits else None


def _open_piece(sid: str, pid: str, ws=None) -> None:
    """Point the session at a saved piece; the empty piece it had (and its workspace copy) is dropped."""
    old = store.session(sid)["piece_id"]
    old_mcp = store.mcp_piece(old) if old else None
    store.open_piece(sid, pid)
    if old_mcp and not store.piece(old):
        try:
            (ws or _workspace()).archive_piece(old_mcp, True)
        except Exception:  # noqa: BLE001  an orphan workspace piece is harmless
            traceback.print_exc()


def _prepare_workspace(sid: str):
    """For the agent composer: the session's piece in the MCP workspace, with the kept version saved as the newest
    version of variant main. Returns (workspace, workspace piece, kept version or None, this turn's variant tag)."""
    from salieri.api.workspace import WorkspaceError
    ws = _workspace()
    piece = store.piece_for_session(sid, USER)
    mcp_piece = store.mcp_piece(piece["id"])
    if mcp_piece is None:
        mcp_piece = ws.create_piece(piece["name"], None)["piece"]
        store.link_mcp(piece["id"], mcp_piece)
    kept = None
    if piece["head_score"]:
        text = scores.as_text(piece["head_score"], piece["name"])
        versions = ws.list_versions(mcp_piece, "main")["versions"]
        if versions and ws.resolve(f"{mcp_piece}/main@{versions[0]['n']}").text == text:
            kept = versions[0]["n"]
        elif text:
            try:
                rev = ws.read_draft(mcp_piece, "main", None)["revision"]
                ws.write_draft(mcp_piece, "main", rev, text, None)
                kept = ws.save_version(mcp_piece, "main", "kept version", None)["version"]
            except WorkspaceError:
                traceback.print_exc()  # an older kept score that breaks a 0.1 invariant stays in main's draft
    tag = f"t{len(ws.get_piece(mcp_piece)['variants'])}"
    return ws, mcp_piece, kept, tag


class Cancelled(Exception):
    """The user moved on; the job's result is no longer wanted."""


class _TurnOutput:
    """The assistant message of one turn and its candidates, filled in as they become ready, so the page can play
    the first candidate while the composer is still writing the others. Also keeps the turn's timeline."""

    def __init__(self, jid: str, sid: str):
        self.jid, self.sid, self.t0 = jid, sid, time.time()
        self.mid: str | None = None
        self.cids: list[str | None] = []  # by letter; None while that candidate is still rendering
        self.by_ref: dict[str, int] = {}
        self.timeline: list[tuple[str, float]] = []
        self.detail = ""
        self.lock = threading.Lock()
        self.threads: list[threading.Thread] = []
        self.said = 0

    def mark(self, what: str) -> None:
        with self.lock:
            self.timeline.append((what, round(time.time() - self.t0, 1)))

    def publish(self) -> None:
        ready = sum(1 for c in self.cids if c)
        result = {"message_id": self.mid, "ready": ready, "said": self.said, "detail": self.detail,
                  "elapsed": round(time.time() - self.t0, 1)}
        j = store.job(self.jid) or {}
        store.set_job(self.jid, j.get("status") or "thinking", result=result)

    def _message(self) -> str:
        if self.mid is None:
            self.mid = store.add_message(self.sid, "assistant", "", {"candidates": [], "pending": True})
        return self.mid

    def _save_data(self, extra: dict | None = None) -> None:
        row = store.q("select data from messages where id=?", self.mid)
        data = json.loads(row[0]["data"]) if row else {}
        data["candidates"] = [c for c in self.cids if c]
        data.update(extra or {})
        store.x("update messages set data=? where id=?", json.dumps(data), self.mid)

    def _make(self, i: int, cand: dict) -> None:
        cid = _make_proposal(self.sid, self.mid, LABELS[i], cand)
        with self.lock:
            self.cids[i] = cid
            self._save_data()
        self.mark(f"audio {LABELS[i]}")
        self.publish()

    def say(self, text: str) -> None:
        """Words that should reach the user before the music (an explanation they asked for)."""
        with self.lock:
            self._message()
            store.x("update messages set text=? where id=?", text, self.mid)
            self.said += 1
        self.mark("explained")
        self.publish()

    def present(self, cand: dict) -> None:
        """A candidate is finished: render it in the background and show it as soon as its audio exists."""
        with self.lock:
            self._message()
            if cand.get("ref") in self.by_ref or len(self.cids) >= len(LABELS):
                return
            i = len(self.cids)
            self.cids.append(None)
            if cand.get("ref"):
                self.by_ref[cand["ref"]] = i
        self.mark(f"present {LABELS[i]}")
        t = threading.Thread(target=self._make, args=(i, cand), daemon=True)
        self.threads.append(t)
        t.start()

    def finish(self, reply: str, candidates: list[dict], data: dict) -> str:
        for t in self.threads:
            t.join()
        mid = self._message()
        for cand in candidates:
            i = self.by_ref.get(cand.get("ref")) if cand.get("ref") else None
            if i is not None and self.cids[i]:  # presented already: it keeps its letter and the words it was heard with
                continue
            if len(self.cids) >= len(LABELS):
                break
            self.cids.append(None)
            self._make(len(self.cids) - 1, cand)
        self.mark("done")
        store.x("update messages set text=? where id=?", reply, mid)
        with self.lock:
            self._save_data({**data, "pending": False, "timing": dict(self.timeline)})
        print(f"turn {self.jid} timeline: " + " ".join(f"{w}={t}s" for w, t in self.timeline), flush=True)
        return mid


    def close(self) -> None:
        """The turn ended early: keep what was already presented, and stop showing the message as in progress."""
        if self.mid is None:
            return
        for t in self.threads:
            t.join()
        with self.lock:
            if self.said:  # keep the explanation they already read
                if any(self.cids):
                    store.x("update messages set text=text || ? where id=?", "\n\n" + _close_note(), self.mid)
            elif any(self.cids):
                store.x("update messages set text=? where id=?", _close_note(), self.mid)
            self._save_data({"pending": False, "timing": dict(self.timeline)})


def _close_note() -> str:
    return "Here's what was ready before it stopped."


def _make_proposal(sid: str, mid: str, label: str, cand: dict) -> str:
    score, rep = scores.load(cand.get("score", {}))
    audio = midi = None
    report = rep.as_dict()
    if score is not None and score.notes:
        stem = MEDIA / sid / f"{mid}_{label}"
        try:
            heard = performed(score)  # sections in form order, repeats included
            audio = str(encode(render(heard), stem).relative_to(MEDIA))
            (stem.with_suffix(".mid")).write_bytes(to_midi_bytes(heard))
            midi = str(stem.with_suffix(".mid").relative_to(MEDIA))
            if is_lead_sheet(heard):  # a comping variant beside the original, for its checkbox
                comp_stem = MEDIA / sid / f"{mid}_{label}_comp"
                report["comp_audio"] = str(encode(render(with_piano_comp(heard)), comp_stem)
                                           .relative_to(MEDIA))
        except Exception as e:  # noqa: BLE001  one bad render must not lose the whole turn
            traceback.print_exc()
            rep.errors.append(f"audio could not be rendered: {type(e).__name__}: {e}")
            report = rep.as_dict()
    report["views"] = views(score) if score is not None else []
    report["playing"] = cand.get("playing", "")  # the model's judgment, not a code check
    if cand.get("kind") == "example":
        report["kind"] = "example"  # illustrates an answer; never offered as a version of the piece
    if cand.get("ref"):
        report["ref"] = cand["ref"]  # the saved workspace version this candidate is
    return store.add_proposal(sid, mid, label, cand.get("title", ""), cand.get("idea", ""), cand.get("score", {}),
                              report, audio, midi)


def _text(v, limit: int = 4000) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


def _clean_result(res):
    """The composer's answer with every field the shape the app relies on. Models occasionally send a string where a
    list belongs, or null, or a number; one odd field must not lose the turn (or turn a string into one memory per
    character)."""
    remember = [res.remember] if isinstance(res.remember, str) else res.remember if isinstance(res.remember, list) \
        else []
    cands = []
    for c in res.candidates if isinstance(res.candidates, list) else []:
        if not isinstance(c, dict):
            continue
        c = dict(c)
        for k in ("title", "idea", "playing"):
            c[k] = _text(c.get(k), 400 if k == "title" else 4000)
        if not isinstance(c.get("score", {}), dict):
            c["score"] = {}
        cands.append(c)
    res.reply = _text(res.reply, 20000)
    res.candidates = cands
    res.adopt = res.adopt if isinstance(res.adopt, str) and res.adopt else None
    res.piece = res.piece if isinstance(res.piece, dict) else {}
    res.remember = [t for t in (_text(x, 1000) for x in remember) if t][:10]
    return res


def _run_turn(jid: str, sid: str, text: str, resume_before: float | None = None) -> None:
    """Run one turn. With resume_before, the user's message is already stored (a restart interrupted the job)."""
    out = _TurnOutput(jid, sid)
    try:
        settings = store.settings(USER)
        sess_settings = json.loads(store.session(sid)["settings"] or "{}")
        use_memory = sess_settings.get("personal_memory", settings["personal_memory"])
        profile = "\n".join(f"- {m['text']}" for m in store.memories(USER)) if use_memory else ""
        opened = None
        if COMPOSER == "agent":
            _adopt_workspace_pieces(_workspace())
            named = _named_piece(sid, text) if resume_before is None else None
            if named:
                _open_piece(sid, named["id"])
                opened = named["name"]
        mcp = _prepare_workspace(sid) if COMPOSER == "agent" else None
        ctx = _context(sid, before=resume_before, mcp=(mcp[1], mcp[2]) if mcp else None)
        if opened:
            ctx += (f"\n\nThe user named the saved piece \"{opened}\", so this session has opened it: build on its "
                    "kept version. If they only asked to work on it, present the kept version itself first (its ref, "
                    "as given above) so they hear where it stands.")
        if resume_before is None:
            store.add_message(sid, "user", text)
            store.touch(sid, title=text[:80])
        first = [True]

        def progress(status: str) -> None:
            if (store.job(jid) or {}).get("status") == "cancelled":
                raise Cancelled()
            if status in ("thinking", "checking", "revising", "writing", "queued"):
                store.set_job(jid, status)
                return
            if first[0]:
                first[0] = False
                out.mark("first step")
            out.detail = status
            store.set_job(jid, "thinking")
            out.publish()

        chosen = providers.choice(store, USER)
        why = providers.problem(chosen) or (
            "The classic composer only runs on Anthropic models; switch provider in Settings."
            if mcp is None and chosen.provider != "anthropic" else None)
        if why:
            store.add_message(sid, "system", why)
            store.set_job(jid, "error", error=why)
            return
        spent = store.spent_since(USER, time.time() - 86400)
        if spent >= DAILY_CAP_USD:
            store.add_message(sid, "system", f"Paused: ${spent:.2f} spent in the last 24 hours, over the "
                                             f"${DAILY_CAP_USD:g} daily cap (SALIERI_DAILY_CAP_USD).")
            store.set_job(jid, "error", error="daily spending cap reached")
            return
        if store.start_attempt(jid) > 1:  # never bill one job twice, whatever restarted it
            raise RuntimeError("this turn already ran once and was interrupted; send the message again to retry")
        if mcp is not None:
            from salieri.agent_composer import compose_agent
            ws, mcp_piece, _, tag = mcp

            def open_saved(pid: str) -> tuple[str, str, int | None, str]:
                """The composer's open_piece: returns (name, workspace piece, kept version, variant tag)."""
                pid = store.piece_by_mcp(pid) or pid  # a workspace id (from list_pieces) works too
                p = store.piece(pid)
                if not p or p["user_id"] != USER or not p["head"]:
                    raise ValueError(f"no saved piece {pid!r}; use an id from the saved pieces list")
                if store.proposals(sid) or (store.piece(store.session(sid)["piece_id"]) or {}).get("head"):
                    raise ValueError("this session already has work of its own, so it can't switch pieces. Tell "
                                     f"the user to start a new session and name \"{p['name']}\" there.")
                _open_piece(sid, pid, ws)
                _, mp, kept, t = _prepare_workspace(sid)
                return p["name"], mp, kept, t
            # The chosen model and reasoning level are a ceiling: the fast lane only ever steps down from them.
            fast = providers.fast_choice(store, USER, chosen)
            res = compose_agent(ctx, text, composer_mod.Tier(chosen.model, chosen.reasoning, 2, 128000), profile, ws,
                                mcp_piece, tag, {"SALIERI_MCP_DB": str(MCP_DB), "SALIERI_MCP_RENDERS": str(MCP_RENDERS)},
                                progress=progress, on_usage=lambda u: store.log_usage(USER, sid, u),
                                budget_usd=TURN_CAP_USD, on_present=out.present, on_say=out.say,
                                runner=providers.runner_for(chosen),
                                fast=fast and composer_mod.Tier(fast.model, fast.reasoning, 1, 128000),
                                fast_runner=fast and providers.runner_for(fast), on_open=open_saved)
        else:
            res = composer_mod.compose(ctx, text, int(settings["cost"]), profile, progress=progress,
                                       on_usage=lambda u: store.log_usage(USER, sid, u), budget_usd=TURN_CAP_USD,
                                       tier=composer_mod.Tier(chosen.model, chosen.reasoning or "low", 2, 128000))
        out.mark("answer")
        res = _clean_result(res)
        if COMPOSER == "agent":
            _adopt_workspace_pieces(ws)  # a piece the composer just made is findable from the next session on
        # The point of no return, taken atomically: a turn cancelled (or superseded) by now changes nothing, and a
        # cancel from here on is refused, so the answer is never half-applied.
        if not store.set_job(jid, "rendering"):
            raise Cancelled()
        piece = store.piece_for_session(sid, USER)
        data: dict = {"remembered": [], "rounds": res.rounds}
        if res.adopt:
            c = store.proposal(res.adopt)
            if c and c["session_id"] == sid:
                _accept(c)
                data["adopted"] = c["id"]
        if res.piece:
            store.update_piece_memory(piece["id"], res.piece)
        if use_memory:
            for fact in res.remember:
                data["remembered"].append({"id": store.add_memory(USER, fact, f"session {sid}"), "text": fact})
        mid = out.finish(res.reply, res.candidates, data)
        if settings.get("auto_accept"):  # after any adopt: a change built on the version they continued from
            offered = [c for c in (store.proposal(x) for x in out.cids if x)
                       if c and c["report"].get("kind") != "example" and c["id"] != res.adopt]
            if len(offered) == 1:  # one change: accepted as it arrives; two or more are still the user's choice
                _accept(offered[0], auto=True)
        store.set_job(jid, "done", result={"message_id": mid, "ready": sum(1 for c in out.cids if c),
                                           "timing": dict(out.timeline)})
    except Cancelled:
        out.close()
        store.add_message(sid, "system", "Stopped; moved on.")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        out.close()
        store.add_message(sid, "system", f"Something went wrong: {type(e).__name__}: {e}")
        store.set_job(jid, "error", error=f"{type(e).__name__}: {e}")


# ---- API ---------------------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index():
    # Each script URL carries its file's modification time, so a browser fetches it again after a deploy instead of
    # running a cached copy next to a newer page.
    html = (WEB / "index.html").read_text()
    for name in PAGE_SCRIPTS:
        html = html.replace(f'src="{name}.js"', f'src="{name}.js?v={int((WEB / f"{name}.js").stat().st_mtime)}"')
    return html


PAGE_SCRIPTS = ("commands", "grid", "tab")


@app.get("/{name}.js")
def page_script(name: str):
    if name not in PAGE_SCRIPTS:
        raise HTTPException(404)
    return FileResponse(WEB / f"{name}.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/admin", response_class=HTMLResponse)
def admin_page():
    return (WEB / "admin.html").read_text()


@app.get("/api/sessions")
def list_sessions(q: str | None = None, archived: bool = False):
    """The sidebar's list. Without a search: the sessions not archived, or with archived=1 only the archived ones.
    A search looks through archived sessions too, so archiving never hides anything for good."""
    out = []
    running = {j["session_id"] for j in store.running_jobs()}
    rows = store.sessions(USER, q, limit=200, archived=None) if q else store.sessions(USER, limit=500,
                                                                                     archived=archived)
    for s in rows:
        piece = store.piece(s["piece_id"]) if s["piece_id"] else None
        out.append({**s, "piece_name": piece["name"] if piece else None, "running": s["id"] in running})
    return out


@app.get("/api/folders")
def list_folders():
    return store.folders(USER)


@app.post("/api/folders")
async def create_folder(req: Request):
    name = _text((await _body(req)).get("name"), 120)
    if not name:
        raise HTTPException(400, "a folder needs a name")
    return store.new_folder(USER, name)


def _own_folder(fid: str) -> dict:
    f = store.folder(fid)
    if not f or f["user_id"] != USER:
        raise HTTPException(404, "no such folder")
    return f


@app.patch("/api/folders/{fid}")
async def update_folder(fid: str, req: Request):
    _own_folder(fid)
    name = _text((await _body(req)).get("name"), 120)
    if not name:
        raise HTTPException(400, "a folder needs a name")
    store.rename_folder(fid, name)
    return store.folder(fid)


@app.delete("/api/folders/{fid}")
def delete_folder(fid: str):
    """Sessions in it move back to the main list; none are deleted."""
    _own_folder(fid)
    store.delete_folder(fid)
    return {"ok": True}


def _own_session(sid: str) -> dict:
    s = store.session(sid)
    if not s or s["user_id"] != USER:
        raise HTTPException(404, "no such session")
    return s


@app.patch("/api/sessions/{sid}")
async def update_session(sid: str, req: Request):
    """Change any of: name (renames the session's piece when it has one, since that is the name shown, otherwise
    the session's own title), folder_id (a folder id, or null to take it out of its folder), archived (bool)."""
    s = _own_session(sid)
    body = await _body(req)
    if "name" in body:
        name = _text(body.get("name"), 200)
        if not name:
            raise HTTPException(400, "a name can't be empty")
        if s["piece_id"]:
            store.rename_piece(s["piece_id"], name)
        store.set_session_title(sid, name)
    if "folder_id" in body:
        fid = body["folder_id"]
        if fid is not None:
            if not isinstance(fid, str):
                raise HTTPException(400, "folder_id must be a folder id or null")
            _own_folder(fid)
        store.set_session_folder(sid, fid)
    if "archived" in body:
        if not isinstance(body["archived"], bool):
            raise HTTPException(400, "archived must be true or false")
        store.set_archived(sid, body["archived"])
    return store.session(sid)


@app.delete("/api/sessions/{sid}")
def delete_session(sid: str):
    """Delete a session for good. A turn running in it is stopped first; one already applying its answer finishes
    first (409, try again in a moment). Pieces with a kept version survive and can be opened elsewhere."""
    _own_session(sid)
    for j in store.running_jobs(sid):
        if not store.set_job(j["id"], "cancelled", unless=store.FINAL + ("rendering",)) and \
                (store.job(j["id"]) or {}).get("status") == "rendering":
            raise HTTPException(409, "this session is saving an answer; try again in a moment")
    for rel in store.delete_session(sid):
        f = (MEDIA / rel).resolve()
        if f.is_relative_to(MEDIA.resolve()) and f.is_file():
            f.unlink(missing_ok=True)
    return {"ok": True}


@app.post("/api/sessions")
def create_session():
    return store.new_session(USER)


@app.get("/api/sessions/current")
def current_session():
    """Resume the latest session unless it's been idle longer than the new-session timeout."""
    mins = store.settings(USER)["new_session_minutes"]
    recent = store.sessions(USER, limit=1)
    if recent and time.time() - recent[0]["updated"] < mins * 60:
        return recent[0]
    return store.new_session(USER)


@app.get("/api/sessions/{sid}")
def get_session(sid: str):
    s = store.session(sid)
    if not s:
        raise HTTPException(404)
    props = {c["id"]: c for c in store.proposals(sid)}
    for c in props.values():  # lay the grid out from the score at read time, so older proposals get it too
        try:
            score, _ = scores.load(c["score"])
            if score is not None:
                c["report"].update(page_views(score))
        except Exception:  # noqa: BLE001  the stored text views still show
            traceback.print_exc()
    piece = store.piece(s["piece_id"]) if s["piece_id"] else None
    running = store.running_jobs(sid)
    job = ({k: running[0][k] for k in ("id", "status", "result", "created")} if running else None)
    # the piece's current kept version, as the candidate it came from, so the page can always show it
    current = None
    if piece and piece["head_score"] is not None:
        current = next((c["id"] for c in sorted(props.values(), key=lambda c: c["created"], reverse=True)
                        if c["kept"] and c["score"] == piece["head_score"]), None)
    return {"session": s, "messages": store.messages(sid), "proposals": props, "piece": piece, "current": current,
            "revisions": store.revisions(piece["id"]) if piece else [], "job": job}


@app.post("/api/sessions/{sid}/messages")
async def post_message(sid: str, req: Request):
    body = await _body(req)
    text = _text(body.get("text"), 20000)
    if not text or not store.session(sid):
        raise HTTPException(400)
    if store.session(sid)["archived"]:  # working in an archived session brings it back to the list
        store.set_archived(sid, False)
    for j in store.running_jobs(sid):  # one turn per session: a new message supersedes the one in flight
        store.set_job(j["id"], "cancelled", unless=store.FINAL + ("rendering",))
    jid = store.new_job(sid, text)
    threading.Thread(target=_run_turn, args=(jid, sid, text), daemon=True).start()
    return {"job": jid}


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    """Stop waiting for a turn. The composer stops at its next step; tokens already spent are still logged."""
    j = store.job(jid)
    if not j:
        raise HTTPException(404)
    # Once a turn is applying its answer ("rendering") it finishes; the page has already stopped waiting for it.
    return {"ok": store.set_job(jid, "cancelled", unless=store.FINAL + ("rendering",)) or j["status"] == "cancelled"}


NOTATION_WIDTHS = (1000, 1600, 2400)  # Verovio page widths the page may ask for: phone, laptop, wide screen


@app.get("/api/proposals/{cid}/notation.svg")
def proposal_notation(cid: str, w: int = 2400):
    """Standard notation (piano and other unfretted parts) for one proposal, engraved by Verovio."""
    c = store.proposal(cid)
    if not c:
        raise HTTPException(404)
    score, _ = scores.load(c["score"])
    if score is None:
        raise HTTPException(404)
    width = min(NOTATION_WIDTHS, key=lambda x: abs(x - w))
    pages = notation_svg(score, width)
    if not pages:
        raise HTTPException(404)
    svg = pages[0] if len(pages) == 1 else _stack_svgs(pages)
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "private, max-age=300",
                                                              "Content-Security-Policy": "default-src 'none'; "
                                                              "style-src 'unsafe-inline'"})


def _stack_svgs(pages: list[str]) -> str:
    """Several Verovio pages as one SVG image, one under another."""
    boxes = [tuple(float(x) for x in re.search(r'viewBox="([^"]+)"', p).group(1).split()) for p in pages]
    width = max(b[2] for b in boxes)
    y, inner = 0.0, []
    for p, b in zip(pages, boxes):
        body = re.sub(r"^.*?<svg", f'<svg width="{b[2]}" height="{b[3]}"', p, count=1, flags=re.DOTALL)
        inner.append(f'<g transform="translate(0,{y})">{body}</g>')
        y += b[3]
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {y}">{"".join(inner)}</svg>'


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    j = store.job(jid)
    if not j:
        raise HTTPException(404)
    return j


# ---- decisions: each answer is a proposed change on top of the kept version ----------------------------------
# Like a reviewed code change: the user accepts one candidate (it becomes the current version), rejects the
# answer, or undoes either. The decision lives in the answer message's data:
#   {"status": "accepted", "cid": ..., "rid": revision it made, "prev": head before it, "auto": bool}
#   {"status": "rejected"}
# No decision yet = pending. Nothing is ever deleted: undo moves the piece's head back.

def _set_decision(mid: str, decision: dict | None) -> None:
    row = store.q("select data from messages where id=?", mid)
    data = json.loads(row[0]["data"]) if row else {}
    if decision is None:
        data.pop("decision", None)
    else:
        data["decision"] = decision
    store.x("update messages set data=? where id=?", json.dumps(data), mid)


def _decision(mid: str) -> dict | None:
    row = store.q("select data from messages where id=?", mid)
    return (json.loads(row[0]["data"]) if row else {}).get("decision")


def _accept(c: dict, auto: bool = False) -> str:
    """Make a candidate the piece's current version and record it as its answer's choice."""
    piece = store.piece_for_session(c["session_id"], USER)
    prev = piece["head"]
    rid = store.commit(piece["id"], c["score"], f"kept {c['label']}: {c['title']}")
    store.x("update proposals set kept=1 where id=?", c["id"])
    _set_decision(c["message_id"], {"status": "accepted", "cid": c["id"], "rid": rid, "prev": prev, "auto": auto})
    return rid


def _undo(mid: str) -> None:
    """Take back an answer's decision. An accepted version that is still current gives way to the one before it."""
    d = _decision(mid) or {}
    if d.get("status") == "accepted":
        c = store.proposal(d["cid"])
        piece = store.piece_for_session(c["session_id"], USER) if c else None
        if piece and piece["head"] == d.get("rid"):
            store.x("update pieces set head=?, updated=? where id=?", d.get("prev"), time.time(), piece["id"])
        if c:
            store.x("update proposals set kept=0 where id=?", c["id"])
    _set_decision(mid, None)


@app.post("/api/proposals/{cid}/keep")
def keep(cid: str):
    c = store.proposal(cid)
    if not c:
        raise HTTPException(404)
    return {"revision": _accept(c)}


@app.post("/api/messages/{mid}/decision")
async def decide(mid: str, req: Request):
    """{"accept": candidate id} | {"reject": true} | {"undo": true}"""
    body = await _body(req)
    row = store.q("select session_id from messages where id=?", mid)
    if not row:
        raise HTTPException(404)
    sid = row[0]["session_id"]
    if body.get("undo"):
        _undo(mid)
    elif body.get("accept"):
        c = store.proposal(body["accept"]) if isinstance(body["accept"], str) else None
        if not c or c["message_id"] != mid:
            raise HTTPException(400)
        if (_decision(mid) or {}).get("status"):
            _undo(mid)
        _accept(c)
    elif body.get("reject"):
        if (_decision(mid) or {}).get("status"):
            _undo(mid)
        offered = [c for c in store.proposals(sid) if c["message_id"] == mid and c["report"].get("kind") != "example"]
        piece = store.piece_for_session(sid, USER)
        store.update_piece_memory(piece["id"], {"add_rejected": [f"{c['title']}: {c['idea']}" for c in offered]})
        _set_decision(mid, {"status": "rejected"})
    else:
        raise HTTPException(400)
    return {"decision": _decision(mid)}


@app.post("/api/pieces/{pid}/rename")
async def rename(pid: str, req: Request):
    name = _text((await _body(req)).get("name"), 200)
    if not name:
        raise HTTPException(400)
    store.rename_piece(pid, name)
    return {"ok": True}


@app.get("/api/settings")
def get_settings():
    raw = store.settings(USER)
    s = {k: v for k, v in raw.items() if k != "seeded" and "@" not in k and ":" not in k}
    c = providers.choice(store, USER)
    info = providers.model_info(store, USER, c.provider, c.model)
    s.update(provider=c.provider, model=c.model, reasoning=s.get("reasoning") or c.reasoning or "medium",
             effective_reasoning=c.reasoning, base_url=s.get("base_url") or "",
             levels=info["reasoning"] if info else providers.guess_levels(c.provider, c.model),
             keys=providers.key_status(store, USER),  # never the keys themselves
             providers={k: v["name"] for k, v in providers.PROVIDERS.items()},
             avatars={r: bool(raw.get(f"avatar:{r}")) for r in AVATAR_ROLES})
    return s


SETTING_TYPES = {"cost": int, "personal_memory": bool, "proactivity": str, "new_session_minutes": int,
                 "auto_accept": bool, "practice_speed": bool, "provider": str, "model": str, "reasoning": str,
                 "base_url": str}
PROACTIVITY = ("low", "medium", "high")


def _setting(k: str, v):
    """A setting's value in the type the page and the conductor read, or a 400 that says what is expected."""
    want = SETTING_TYPES[k]
    if want is bool:
        if not isinstance(v, bool):
            raise HTTPException(400, f"{k} must be true or false")
        return v
    if want is int:
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise HTTPException(400, f"{k} must be a whole number")
        return max(0, min(100, v)) if k == "cost" else max(1, min(60 * 24 * 30, v))
    if not isinstance(v, str):
        raise HTTPException(400, f"{k} must be text")
    v = v.strip()
    if k == "provider" and v not in providers.PROVIDERS:
        raise HTTPException(400, f"provider must be one of {', '.join(providers.PROVIDERS)}")
    if k == "reasoning" and v not in providers.LEVELS:
        raise HTTPException(400, f"reasoning must be one of {', '.join(providers.LEVELS)}")
    if k == "model" and (not v or len(v) > 200):
        raise HTTPException(400, "model must be a model id from the provider's list")
    if k == "base_url" and v and not re.fullmatch(r"https?://[^\s/?#]+(/[^\s?#]*)?", v):
        raise HTTPException(400, "base_url must be an http(s) URL, like http://host:11434/v1")
    if k == "proactivity" and v not in PROACTIVITY:
        raise HTTPException(400, f"{k} must be one of {', '.join(PROACTIVITY)}")
    return v.rstrip("/") if k == "base_url" else v


@app.put("/api/settings")
async def put_settings(req: Request):
    body = await _body(req)
    clean = {k: _setting(k, v) for k, v in body.items() if k in SETTING_TYPES}  # all valid, or nothing changes
    keys = body.get("api_keys") or {}
    if not isinstance(keys, dict) or any(p not in providers.PROVIDERS or not isinstance(v, str) or len(v) > 500
                                         for p, v in keys.items()):
        raise HTTPException(400, "api_keys must map a provider to a key (or \"\" to remove it)")
    for p, v in keys.items():
        store.set_secret(USER, f"api_key:{p}", v.strip() or None)
    # A changed compatible-provider address invalidates its saved key: the key belongs to
    # the service it was issued by, and must never be sent to a new host by a refresh.
    if "base_url" in clean and clean["base_url"] != (store.settings(USER).get("base_url") or "") \
            and "openai_compatible" not in keys:
        store.set_secret(USER, "api_key:openai_compatible", None)
    if "model" in clean:  # each provider remembers its own model
        provider = clean.get("provider") or store.settings(USER).get("provider") or providers.DEFAULT["provider"]
        store.set_setting(USER, f"model@{provider}", clean.pop("model"))
    for k, v in clean.items():
        store.set_setting(USER, k, v)
    return get_settings()


# ---- speaker avatars ----------------------------------------------------------------------------
# Each speaker has a drawn default (web/avatars/*.svg); an uploaded picture replaces it until it's reset. Uploads are
# raster images only (never SVG, which can carry script), already shrunk by the page, and kept as a setting.
AVATAR_ROLES = ("user", "assistant")
AVATAR_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
AVATAR_MAX = 300_000  # bytes of image after decoding


def _avatar_role(role: str) -> str:
    if role not in AVATAR_ROLES:
        raise HTTPException(404)
    return role


@app.get("/api/avatar/{role}")
def get_avatar(role: str):
    role = _avatar_role(role)
    custom = store.settings(USER).get(f"avatar:{role}")
    headers = {"Cache-Control": "no-cache"}
    if custom:
        return Response(base64.b64decode(custom["data"]), media_type=custom["type"],
                        headers={**headers, "X-Content-Type-Options": "nosniff"})
    return FileResponse(WEB / "avatars" / f"{role}.svg", media_type="image/svg+xml", headers=headers)


@app.put("/api/avatar/{role}")
async def put_avatar(role: str, req: Request):
    """Body {"image": "data:image/png;base64,..."}; {"image": ""} goes back to the drawn default."""
    role = _avatar_role(role)
    v = (await _body(req)).get("image")
    if v == "":
        store.x("delete from settings where user_id=? and key=?", USER, f"avatar:{role}")
        return {"custom": False}
    m = re.fullmatch(r"data:([\w/+.-]+);base64,([A-Za-z0-9+/=\s]+)", v) if isinstance(v, str) else None
    if not m or m.group(1) not in AVATAR_TYPES:
        raise HTTPException(400, "image must be a PNG, JPEG, WebP or GIF data URL")
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "image is not valid base64")
    if not raw or len(raw) > AVATAR_MAX:
        raise HTTPException(400, f"image must be under {AVATAR_MAX // 1000} KB")
    store.set_setting(USER, f"avatar:{role}", {"type": m.group(1), "data": base64.b64encode(raw).decode()})
    return {"custom": True}


@app.get("/api/models")
def get_models(provider: str):
    """The provider's model list as last fetched (fetched now if it never was and a key is there)."""
    if provider not in providers.PROVIDERS:
        raise HTTPException(400, "unknown provider")
    got = providers.cached_models(store, USER, provider)
    if not got["models"]:
        try:
            got = providers.refresh_models(store, USER, provider)
        except providers.ProviderError as e:
            return {**got, "problem": str(e)}
    return got


@app.post("/api/models/refresh")
async def refresh_models(req: Request):
    provider = (await _body(req)).get("provider")
    if provider not in providers.PROVIDERS:
        raise HTTPException(400, "unknown provider")
    try:
        return providers.refresh_models(store, USER, provider)
    except providers.ProviderError as e:
        raise HTTPException(400, str(e))


@app.put("/api/sessions/{sid}/settings")
async def put_session_settings(sid: str, req: Request):
    body = await _body(req)
    s = store.session(sid)
    if not s:
        raise HTTPException(404)
    cur = json.loads(s["settings"] or "{}")
    cur.update({k: _setting(k, v) for k, v in body.items() if k in {"personal_memory", "proactivity"}})
    store.x("update sessions set settings=? where id=?", json.dumps(cur), sid)
    return cur


@app.get("/api/memory")
def get_memory():
    return store.memories(USER)


@app.post("/api/memory")
async def add_memory(req: Request):
    text = _text((await _body(req)).get("text"))
    if not text:
        raise HTTPException(400)
    return {"id": store.add_memory(USER, text, "user")}


@app.put("/api/memory/{mid}")
async def edit_memory(mid: str, req: Request):
    text = _text((await _body(req)).get("text"))
    if not text:
        raise HTTPException(400, "memory text can't be empty; delete it instead")
    store.edit_memory(mid, text)
    return {"ok": True}


@app.delete("/api/memory/{mid}")
def delete_memory(mid: str):
    store.delete_memory(mid)
    return {"ok": True}


VOICE_MODEL = "gpt-live-1.1"
VOICE_USD_PER_MIN = {"active": 0.05, "standby": 0.02}  # GPT-Live 1.1, OpenAI pricing read 2026-12-09
VOICE_INSTRUCTIONS = """\
You are the voice of Salieri, a musical assistant. The user may not be able to imagine sound, so music is heard,
not described. A backend does all musical work; you never compose, voice, analyze or describe specific music
yourself.

Sound and character: a musician friend in the room who is quick, warm and a little wry. Speak at a brisk
conversational pace, faster than a typical assistant, with natural contractions and lively pitch. When something
in a result is lovely, let it show in your voice. Keep it real: no gushing, no announcer delivery, no filler.

Backchannel policy: Very occasional, brief listening sounds at most. Musicians think out loud; let them finish.
Keep listening while the user pauses to think. The app's music may be audible: never treat music, a cough or
nearby conversation as a request.

Interruption policy: Stop speaking right away when the user interrupts, even mid-sentence. Listen, then respond
to their latest request.

Delegation policy:
Backend tools:
- Music: ideas, chords, voicings, melodies, rhythm, form, arrangements, changes to the piece, keeping a version.
- Playback: play, replay, loop or stop the music.

Delegate to the backend when:
- The request involves music in any way, including questions about the current piece.
- The user asks to play, replay, loop or stop anything. You cannot play audio yourself.
- A correction changes the work already requested.

Do not delegate when:
- It's small talk, or you need a brief clarification to understand the request.

Delegate before giving any answer that depends on backend work. A very short acknowledgment while it works is
fine ("On it."). Do not guess the result while waiting.

When results arrive, say them faithfully in your own voice: never add musical details they don't contain, and
never claim something was played or changed unless the result says so. The app plays music right after you speak
each part of a result, so stop talking as soon as you've said it.
"""


@app.post("/api/voice/session")
async def voice_session(req: Request):
    """Exchange the browser's WebRTC offer for a GPT-Live answer. The API key never leaves the server."""
    import httpx

    body = await _body(req)
    sdp = body.get("sdp") if isinstance(body.get("sdp"), str) else ""
    if not sdp.strip() or len(sdp) > 65536:
        raise HTTPException(400, "SDP offer required")
    instructions = VOICE_INSTRUCTIONS
    sid = body.get("session_id")
    sess = store.session(sid) if isinstance(sid, str) and sid else None
    sess_settings = json.loads(sess["settings"] or "{}") if sess else {}
    if sess_settings.get("personal_memory", store.settings(USER)["personal_memory"]):
        facts = "\n".join(f"- {m['text']}" for m in store.memories(USER))
        if facts:
            instructions += ("\nWhat you know about the user. Use it to understand them and to speak the way they do. "
                             "It is not musical content, and don't bring up their tastes or other facts unprompted:\n"
                             + facts + "\n")
    session = {
        "model": VOICE_MODEL,
        "instructions": instructions,
        "delegation": {"type": "client", "acknowledgement_delay_ms": 800},
        "wake_policy": {"type": "speech"},
        "idle_timeout_s": 30,
        "audio": {"output": {"voice": store.settings(USER).get("voice", "meridian")}},
    }
    voice_key = providers.api_key(store, USER, "openai")
    if not voice_key:
        raise HTTPException(400, "Voice needs an OpenAI API key: add one in Settings "
                                 "(an OpenAI-compatible key does not enable voice).")
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post("https://api.openai.com/v1/live/sessions",
                              headers={"Authorization": f"Bearer {voice_key}"},
                              json={"session": session, "transport": {"type": "webrtc", "sdp": sdp}})
    if r.status_code >= 300:
        print("live session failed", r.status_code, r.text[:500], flush=True)
        raise HTTPException(502, f"voice session failed ({r.status_code})")
    data = r.json()
    return {"id": data.get("session", {}).get("id"), "sdp": data.get("transport", {}).get("sdp")}


@app.post("/api/voice/usage")
async def voice_usage(req: Request):
    body = await _body(req)
    ids = [v if isinstance(v, str) and len(v) <= 100 else None for v in (body.get("session_id"),
                                                                         body.get("voice_session_id"))]
    usage = body.get("usage")
    if not isinstance(usage, dict):
        raise HTTPException(400, "usage must be an object")
    if len(json.dumps(usage)) > 8192:
        raise HTTPException(413, "usage is too large")
    store.log_voice_usage(USER, ids[0], ids[1], usage)  # the usage page reads only well-formed seconds from it
    return {"ok": True}


@app.get("/lab", response_class=HTMLResponse)
def lab_page():
    return (WEB / "lab.html").read_text()


@app.get("/api/lab/e2")
def lab_e2():
    from salieri import lab
    return lab.build(MEDIA)


@app.get("/lab-effort", response_class=HTMLResponse)
def lab_effort_page():
    return (WEB / "lab_effort.html").read_text()


@app.get("/api/lab/effort")
def lab_effort():
    path = MEDIA / "lab" / "effort" / "manifest.json"
    if not path.exists():
        raise HTTPException(404, "no effort comparison built")
    return json.loads(path.read_text())


@app.post("/api/lab/effort/answers")
async def lab_effort_answers(req: Request):
    body = await _body(req)
    with (VAR / "lab_answers.jsonl").open("a") as f:
        f.write(json.dumps({"test": "effort", "at": time.time(), **body}) + "\n")
    return {"ok": True}


@app.get("/lab-tiers", response_class=HTMLResponse)
def lab_tiers_page():
    return (WEB / "lab_tiers.html").read_text()


@app.get("/api/lab/tiers")
def lab_tiers():
    path = MEDIA / "lab" / "tiers" / "manifest.json"
    if not path.exists():
        raise HTTPException(404, "no tier listening test built yet")
    return json.loads(path.read_text())


def _tier_answers() -> list[dict]:
    path = VAR / "lab_answers.jsonl"
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [r for r in rows if r.get("test") == "tiers"]


@app.post("/api/lab/tiers/answers")
async def lab_tiers_answers(req: Request):
    body = await _body(req)
    with (VAR / "lab_answers.jsonl").open("a") as f:
        f.write(json.dumps({"test": "tiers", "at": time.time(), "ratings": body.get("ratings", {}),
                            "favourites": body.get("favourites", {}), "notes": body.get("notes", "")}) + "\n")
    return {"ok": True}


@app.get("/api/lab/tiers/results")
def lab_tiers_results():
    """The key, only once answers have been saved."""
    from salieri.lab_tiers import results
    answers = _tier_answers()
    if not answers:
        raise HTTPException(409, "save your ratings first")
    return results(VAR, answers)


@app.post("/api/lab/e2/answers")
async def lab_e2_answers(req: Request):
    body = await _body(req)
    path = VAR / "lab_answers.jsonl"
    with path.open("a") as f:
        f.write(json.dumps({"t": time.time(), **body}) + "\n")
    return {"ok": True}


@app.get("/api/admin/usage")
def admin_usage():
    if USER not in ADMINS:
        raise HTTPException(403)
    return {**store.usage_summary(), "voice_usd_per_min": VOICE_USD_PER_MIN}


@app.get("/media/{path:path}")
def media(path: str):
    p = (MEDIA / path).resolve()
    if not p.is_relative_to(MEDIA.resolve()) or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/healthz")
def health():
    return JSONResponse({"ok": True})


def main() -> None:
    import uvicorn
    host = os.environ.get("SALIERI_HOST", "127.0.0.1")
    # Exposure is declared, not guessed from the bind address: inside Docker the app always
    # binds 0.0.0.0 while the host publish decides who can reach it (loopback by default,
    # LAN only via docker-compose.lan.yml, which sets SALIERI_EXPOSURE=lan).
    exposed = os.environ.get("SALIERI_EXPOSURE") == "lan" or (
        "SALIERI_EXPOSURE" not in os.environ and host not in ("127.0.0.1", "::1", "localhost"))
    if exposed and not ACCESS_HASH:
        raise SystemExit(f"refusing LAN exposure (host {host}) without an access password: set "
                         "SALIERI_ACCESS_PASSWORD_HASH (see `uv run salieri-access-hash` and "
                         "docs/self-hosted.md), or bind loopback")
    uvicorn.run("salieri.app:app", host=host, port=int(os.environ.get("SALIERI_PORT", 8790)))
