"""SQLite store. Multi-user-ready (every row carries user_id); one user for now.

Pieces hold structured music as truth (immutable revisions with parents, so branches are possible) plus their
own memory: intent in the user's words, ideas to try, rejected ideas with reasons. Sessions reference pieces.
"""
from __future__ import annotations

import json
import pathlib
import sqlite3
import threading
import time
import uuid

SCHEMA = """
create table if not exists sessions (id text primary key, user_id text, created real, updated real,
  title text, piece_id text, settings text default '{}');
create table if not exists messages (id text primary key, session_id text, role text, text text,
  data text default '{}', created real);
create table if not exists pieces (id text primary key, user_id text, name text, created real, updated real,
  memory text default '{}', head text);
create table if not exists revisions (id text primary key, piece_id text, parent text, score text,
  note text, created real);
create table if not exists proposals (id text primary key, session_id text, message_id text, label text,
  title text, idea text, score text, report text, audio text, midi text, created real, kept integer default 0);
create table if not exists usage (id integer primary key autoincrement, user_id text, session_id text,
  model text, input integer, output integer, cache_read integer, cache_write integer, cost_usd real, created real);
create table if not exists voice_usage (id integer primary key autoincrement, user_id text, session_id text,
  voice_session_id text, usage text, created real);
create table if not exists memory (id text primary key, user_id text, text text, source text, created real);
create table if not exists settings (user_id text, key text, value text, primary key (user_id, key));
create table if not exists secrets (user_id text, name text, value text, primary key (user_id, name));
create table if not exists mcp_links (piece_id text primary key, mcp_piece text);
create table if not exists jobs (id text primary key, session_id text, status text, error text, result text,
  created real, updated real);
create table if not exists folders (id text primary key, user_id text, name text, created real);
"""


def _voice_seconds(raw: str | None) -> dict:
    """The seconds a stored voice-usage row reports; a row that isn't the expected shape counts as zero, so one bad
    row can't break the usage page."""
    try:
        u = json.loads(raw or "null")
    except ValueError:
        u = None
    u = u if isinstance(u, dict) else {}
    out = {}
    for k in ("seconds", "active_seconds", "paused_seconds"):
        v = u.get(k, 0)
        out[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and 0 <= v < 1e7 else 0
    return out


def new_id(prefix: str) -> str:
    return f"{prefix}_{time.strftime('%Y%m%d')}_{uuid.uuid4().hex[:6]}"


class Store:
    def __init__(self, path: pathlib.Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.execute("pragma journal_mode=wal")
            cols = {r[1] for r in self.db.execute("pragma table_info(jobs)")}
            for col, decl in (("text", "text"), ("attempts", "integer default 0")):
                if col not in cols:  # databases made before the column existed
                    self.db.execute(f"alter table jobs add column {col} {decl}")
            cols = {r[1] for r in self.db.execute("pragma table_info(sessions)")}
            for col, decl in (("folder_id", "text"), ("archived", "real")):
                if col not in cols:  # sessions made before folders and archive existed: no folder, not archived
                    self.db.execute(f"alter table sessions add column {col} {decl}")

    def q(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def x(self, sql: str, *args) -> int:
        """Run a write; returns the number of rows it changed."""
        with self.lock:
            return self.db.execute(sql, args).rowcount

    USER_TABLES = ("sessions", "pieces", "memory", "settings", "secrets", "usage", "voice_usage", "folders")

    def adopt_legacy_user(self, current: str) -> str | None:
        """Rename the data of a sole legacy user id to `current`, once.

        Older builds hardcoded a personal user id; the shipped id is neutral. If this
        database has data for exactly one other user and none for `current`, that data
        is the same person's — move it rather than orphaning their sessions and keys.
        Returns the legacy id adopted, or None."""
        with self.lock:
            have_current = any(self.db.execute(
                f"select 1 from {t} where user_id=? limit 1", (current,)).fetchone()
                for t in self.USER_TABLES)
            if have_current:
                return None
            others = set()
            for t in self.USER_TABLES:
                others |= {r[0] for r in self.db.execute(f"select distinct user_id from {t}")}
            others.discard(current)
            if len(others) != 1:
                return None
            legacy = others.pop()
            for t in self.USER_TABLES:
                self.db.execute(f"update {t} set user_id=? where user_id=?", (current, legacy))
            return legacy

    # sessions -------------------------------------------------------------------------------
    def new_session(self, user: str) -> dict:
        sid, now = new_id("s"), time.time()
        self.x("insert into sessions (id, user_id, created, updated, title, piece_id, settings) values (?,?,?,?,?,?,?)",
               sid, user, now, now, None, None, "{}")
        return self.session(sid)

    def session(self, sid: str) -> dict | None:
        r = self.q("select * from sessions where id=?", sid)
        return r[0] if r else None

    def sessions(self, user: str, query: str | None = None, limit: int = 50, archived: bool | None = False
                 ) -> list[dict]:
        """Newest first. archived=False (the default) leaves archived sessions out, True gives only those, None
        gives both."""
        where = {False: " and s.archived is null", True: " and s.archived is not null", None: ""}[archived]
        if query:
            like = f"%{query}%"
            return self.q(f"""select distinct s.* from sessions s left join messages m on m.session_id=s.id
                left join pieces p on p.id=s.piece_id
                where s.user_id=?{where} and (m.text like ? or s.title like ? or p.name like ?)
                order by s.updated desc limit ?""", user, like, like, like, limit)
        return self.q(f"select * from sessions s where user_id=?{where} order by updated desc limit ?", user, limit)

    def set_session_title(self, sid: str, title: str) -> None:
        self.x("update sessions set title=? where id=?", title, sid)

    def set_session_folder(self, sid: str, folder_id: str | None) -> None:
        self.x("update sessions set folder_id=? where id=?", folder_id, sid)

    def set_archived(self, sid: str, archived: bool) -> None:
        self.x("update sessions set archived=? where id=?", time.time() if archived else None, sid)

    def delete_session(self, sid: str) -> list[str]:
        """Delete a session with its messages, proposals and jobs. Spend records stay (they count toward caps).
        Its piece goes too when nothing was kept in it and no other session uses it; a piece with a kept version
        stays, so it can be opened from another session. Returns the media paths its proposals used."""
        s = self.session(sid)
        if not s:
            return []
        media = [m for r in self.q("select audio, midi from proposals where session_id=?", sid)
                 for m in (r["audio"], r["midi"]) if m]
        with self.lock:
            for table, col in (("messages", "session_id"), ("proposals", "session_id"), ("jobs", "session_id"),
                               ("sessions", "id")):
                self.x(f"delete from {table} where {col}=?", sid)
            pid = s["piece_id"]
            if pid:
                p = self.piece(pid)
                if p and not p["head"] and not self.q("select 1 from sessions where piece_id=?", pid):
                    self.x("delete from pieces where id=?", pid)
                    self.x("delete from revisions where piece_id=?", pid)
                    self.x("delete from mcp_links where piece_id=?", pid)
        return media

    # folders: flat, one level; a session is in at most one -----------------------------------
    def folders(self, user: str) -> list[dict]:
        return self.q("select id, name, created from folders where user_id=? order by name collate nocase, created",
                      user)

    def folder(self, fid: str) -> dict | None:
        r = self.q("select * from folders where id=?", fid)
        return r[0] if r else None

    def new_folder(self, user: str, name: str) -> dict:
        fid = new_id("f")
        self.x("insert into folders values (?,?,?,?)", fid, user, name, time.time())
        return self.folder(fid)

    def rename_folder(self, fid: str, name: str) -> None:
        self.x("update folders set name=? where id=?", name, fid)

    def delete_folder(self, fid: str) -> None:
        """Remove a folder; its sessions move back to the main list (or stay archived), never deleted."""
        with self.lock:
            self.x("update sessions set folder_id=null where folder_id=?", fid)
            self.x("delete from folders where id=?", fid)

    def touch(self, sid: str, title: str | None = None) -> None:
        if title:
            self.x("update sessions set updated=?, title=coalesce(title, ?) where id=?", time.time(), title, sid)
        else:
            self.x("update sessions set updated=? where id=?", time.time(), sid)

    def add_message(self, sid: str, role: str, text: str, data: dict | None = None) -> str:
        mid = new_id("m")
        self.x("insert into messages values (?,?,?,?,?,?)", mid, sid, role, text, json.dumps(data or {}), time.time())
        self.touch(sid)
        return mid

    def messages(self, sid: str) -> list[dict]:
        rows = self.q("select * from messages where session_id=? order by created", sid)
        for r in rows:
            r["data"] = json.loads(r["data"] or "{}")
        return rows

    # pieces ---------------------------------------------------------------------------------
    def piece_for_session(self, sid: str, user: str) -> dict:
        s = self.session(sid)
        if s["piece_id"]:
            return self.piece(s["piece_id"])
        # untitled pieces are labelled by the session they came from; promotion renames in place
        pid = self.new_piece(user, f"Untitled ({sid})")
        self.x("update sessions set piece_id=? where id=?", pid, sid)
        return self.piece(pid)

    def new_piece(self, user: str, name: str) -> str:
        pid, now = new_id("p"), time.time()
        self.x("insert into pieces values (?,?,?,?,?,?,?)", pid, user, name, now, now,
               json.dumps({"intent": "", "ideas": [], "rejected": []}), None)
        return pid

    def saved_pieces(self, user: str, limit: int = 30) -> list[dict]:
        """Pieces with a kept version, newest first: what the user can come back to from any session."""
        return self.q("select id, name, updated from pieces where user_id=? and head is not null "
                      "order by updated desc limit ?", user, limit)

    def open_piece(self, sid: str, pid: str) -> str | None:
        """Point a session at an existing piece. Returns the piece it worked on before; that one is deleted when
        nothing was kept in it and no other session uses it."""
        old = self.session(sid)["piece_id"]
        self.x("update sessions set piece_id=?, updated=? where id=?", pid, time.time(), sid)
        if old and old != pid:
            p = self.piece(old)
            if p and not p["head"] and not self.q("select 1 from sessions where piece_id=?", old):
                self.x("delete from pieces where id=?", old)
                self.x("delete from mcp_links where piece_id=?", old)
        return old

    def piece_by_mcp(self, mcp_piece: str) -> str | None:
        r = self.q("select piece_id from mcp_links where mcp_piece=?", mcp_piece)
        return r[0]["piece_id"] if r else None

    def piece(self, pid: str) -> dict | None:
        r = self.q("select * from pieces where id=?", pid)
        if not r:
            return None
        p = r[0]
        p["memory"] = json.loads(p["memory"] or "{}")
        p["head_score"] = None
        if p["head"]:
            rev = self.q("select score from revisions where id=?", p["head"])
            p["head_score"] = json.loads(rev[0]["score"]) if rev else None
        return p

    def update_piece_memory(self, pid: str, upd: dict) -> None:
        """Apply a memory update. Only text is kept: anything else in it (from a model's answer) is dropped."""
        p = self.piece(pid)
        mem = p["memory"]
        upd = upd if isinstance(upd, dict) else {}
        if isinstance(upd.get("intent"), str) and upd["intent"].strip():
            mem["intent"] = upd["intent"].strip()

        def texts(v) -> list[str]:
            v = [v] if isinstance(v, str) else v if isinstance(v, list) else []
            return [x.strip() for x in v if isinstance(x, str) and x.strip()]
        mem.setdefault("ideas", []).extend(texts(upd.get("add_ideas")))
        mem.setdefault("rejected", []).extend(texts(upd.get("add_rejected")))
        self.x("update pieces set memory=?, updated=? where id=?", json.dumps(mem), time.time(), pid)

    def mcp_piece(self, pid: str) -> str | None:
        r = self.q("select mcp_piece from mcp_links where piece_id=?", pid)
        return r[0]["mcp_piece"] if r else None

    def link_mcp(self, pid: str, mcp_piece: str) -> None:
        self.x("insert or replace into mcp_links values (?,?)", pid, mcp_piece)

    def rename_piece(self, pid: str, name: str) -> None:
        self.x("update pieces set name=?, updated=? where id=?", name, time.time(), pid)

    def commit(self, pid: str, score: dict, note: str) -> str:
        p = self.piece(pid)
        rid = new_id("r")
        self.x("insert into revisions values (?,?,?,?,?,?)", rid, pid, p["head"], json.dumps(score), note, time.time())
        self.x("update pieces set head=?, updated=? where id=?", rid, time.time(), pid)
        return rid

    def revisions(self, pid: str) -> list[dict]:
        return self.q("select id, parent, note, created from revisions where piece_id=? order by created", pid)

    # proposals ------------------------------------------------------------------------------
    def accepted_proposal(self, user: str, pid: str, rid: str) -> str | None:
        """Resolve a revision to its actual acceptance, including in another session of this piece."""
        rows = self.q("""select c.id from proposals c
                         join messages m on m.id=c.message_id and m.session_id=c.session_id
                         join sessions s on s.id=c.session_id
                         where s.user_id=? and s.piece_id=? and c.kept=1
                           and json_extract(m.data, '$.decision.status')='accepted'
                           and json_extract(m.data, '$.decision.cid')=c.id
                           and json_extract(m.data, '$.decision.rid')=?""", user, pid, rid)
        return rows[0]["id"] if len(rows) == 1 else None

    def add_proposal(self, sid: str, mid: str, label: str, title: str, idea: str, score: dict, report: dict,
                     audio: str | None, midi: str | None) -> str:
        pid = new_id("c")
        self.x("insert into proposals values (?,?,?,?,?,?,?,?,?,?,?,?)", pid, sid, mid, label, title, idea,
               json.dumps(score), json.dumps(report), audio, midi, time.time(), 0)
        return pid

    def proposals(self, sid: str) -> list[dict]:
        rows = self.q("select * from proposals where session_id=? order by created", sid)
        for r in rows:
            r["score"] = json.loads(r["score"])
            r["report"] = json.loads(r["report"])
        return rows

    def proposal(self, cid: str) -> dict | None:
        r = self.q("select * from proposals where id=?", cid)
        if not r:
            return None
        r[0]["score"] = json.loads(r[0]["score"])
        r[0]["report"] = json.loads(r[0]["report"] or "{}")
        return r[0]

    # memory, settings, usage ----------------------------------------------------------------
    def memories(self, user: str) -> list[dict]:
        return self.q("select * from memory where user_id=? order by created", user)

    def add_memory(self, user: str, text: str, source: str) -> str:
        mid = new_id("k")
        self.x("insert into memory values (?,?,?,?,?)", mid, user, text, source, time.time())
        return mid

    def edit_memory(self, mid: str, text: str) -> None:
        self.x("update memory set text=? where id=?", text, mid)

    def delete_memory(self, mid: str) -> None:
        self.x("delete from memory where id=?", mid)

    def settings(self, user: str) -> dict:
        out = {"cost": 50, "personal_memory": True, "proactivity": "medium", "new_session_minutes": 30,
               "autoplay": True}
        for r in self.q("select key, value from settings where user_id=?", user):
            out[r["key"]] = json.loads(r["value"])
        return out

    def set_setting(self, user: str, key: str, value) -> None:
        self.x("insert or replace into settings values (?,?,?)", user, key, json.dumps(value))

    def secret(self, user: str, name: str) -> str | None:
        """API keys and the like: kept apart from settings so they never reach the page with them."""
        rows = self.q("select value from secrets where user_id=? and name=?", user, name)
        return rows[0]["value"] if rows else None

    def set_secret(self, user: str, name: str, value: str | None) -> None:
        if value:
            self.x("insert or replace into secrets values (?,?,?)", user, name, value)
        else:
            self.x("delete from secrets where user_id=? and name=?", user, name)

    def log_usage(self, user: str, sid: str, u) -> None:
        self.x("insert into usage (user_id, session_id, model, input, output, cache_read, cache_write, cost_usd, created)"
               " values (?,?,?,?,?,?,?,?,?)", user, sid, u.model, u.input, u.output, u.cache_read, u.cache_write,
               u.cost_usd, time.time())

    def spent_since(self, user: str, since: float) -> float:
        """Composer spend (USD) logged for this user since a unix time."""
        rows = self.q("select coalesce(sum(cost_usd), 0) c from usage where user_id=? and created>=?", user, since)
        return float(rows[0]["c"])

    def log_voice_usage(self, user: str, sid: str | None, vsid: str | None, usage) -> None:
        self.x("insert into voice_usage (user_id, session_id, voice_session_id, usage, created) values (?,?,?,?,?)",
               user, sid, vsid, json.dumps(usage), time.time())

    def usage_summary(self) -> dict:
        return {
            "by_user": self.q("select user_id, count(*) calls, sum(cost_usd) cost from usage group by user_id"),
            "by_model": self.q("select model, count(*) calls, sum(input) input, sum(output) output, "
                               "sum(cache_read) cache_read, sum(cost_usd) cost from usage group by model"),
            "by_day": self.q("select date(created,'unixepoch') day, sum(cost_usd) cost, count(*) calls "
                             "from usage group by day order by day desc limit 30"),
            "recent": self.q("select * from usage order by created desc limit 30"),
            "voice": [dict(v, **_voice_seconds(v["usage"]))
                      for v in self.q("select * from voice_usage order by created desc limit 30")],
        }

    # jobs -----------------------------------------------------------------------------------
    FINAL = ("done", "error", "cancelled")

    def new_job(self, sid: str, text: str | None = None) -> str:
        jid, now = new_id("j"), time.time()
        self.x("insert into jobs (id, session_id, status, error, result, created, updated, text, attempts) "
               "values (?,?,?,?,?,?,?,?,0)", jid, sid, "queued", None, None, now, now, text)
        return jid

    def set_job(self, jid: str, status: str, error: str | None = None, result: dict | None = None,
                unless: tuple[str, ...] = FINAL) -> bool:
        """Move a job to a status, unless it is already in one of `unless` (by default a final status, so a late
        progress write can never undo a cancel or a finished turn). Without result, the job keeps the result it has
        (live turns keep their message id and progress). Returns whether the job changed."""
        marks = ",".join("?" * len(unless))
        return self.x(f"update jobs set status=?, error=?, result=coalesce(?, result), updated=? where id=?"
                      f"{f' and status not in ({marks})' if unless else ''}", status, error,
                      json.dumps(result) if result is not None else None, time.time(), jid, *unless) > 0

    def start_attempt(self, jid: str) -> int:
        """Record that a job is about to spend money on the composer; returns how many times that has happened."""
        self.x("update jobs set attempts=coalesce(attempts, 0)+1, updated=? where id=?", time.time(), jid)
        return int(self.q("select attempts from jobs where id=?", jid)[0]["attempts"])

    def running_jobs(self, sid: str | None = None) -> list[dict]:
        """Turns still in flight (started in the last hour), newest first; for one session or for all."""
        sql = "select * from jobs where status not in ('done', 'error', 'cancelled') and created > ?"
        args: list = [time.time() - 3600]
        if sid:
            sql += " and session_id=?"
            args.append(sid)
        rows = self.q(sql + " order by created desc", *args)
        for r in rows:
            r["result"] = json.loads(r["result"]) if r.get("result") else None
        return rows

    def job(self, jid: str) -> dict | None:
        r = self.q("select * from jobs where id=?", jid)
        if not r:
            return None
        r[0]["result"] = json.loads(r[0]["result"]) if r[0]["result"] else None
        return r[0]
