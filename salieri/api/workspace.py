"""The workspace: pieces, variants (branches), drafts and versions, kept in SQLite.

A piece has one or more variants ("main", "acoustic", ...). Each variant has a draft, edited in place with a
revision number for optimistic locking, and a history of saved versions numbered 1, 2, 3 ... per variant. A draft
may hold invariant errors between edits; a version never does. A piece may point at one version as canonical.

References, used by every tool that reads a score:
  "p_xxxx"            the piece's canonical version (or the main variant's newest version)
  "p_xxxx/main"       the draft of variant main
  "p_xxxx/main@3"     version 3 of variant main
"""
from __future__ import annotations

import difflib
import json
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field

from salieri.api import transform as tf
from salieri.api.findings import Finding, errors
from salieri.api.scoredoc import (
    ID_RE,
    TEXT_HEADER,
    check,
    check_text,
    parse_text,
    to_text,
)

DRAFT_HISTORY = 50  # draft revisions kept, so a stale writer can be shown what changed since its base
SCHEMA = """
create table if not exists pieces (id text primary key, owner text not null, title text not null,
  archived integer not null default 0, canonical text, created real not null, updated real not null);
create table if not exists variants (id integer primary key, piece text not null, name text not null,
  draft text not null, revision integer not null, forked_from text, created real not null, updated real not null,
  unique (piece, name));
create table if not exists drafts (variant integer not null, revision integer not null, text text not null,
  primary key (variant, revision));
create table if not exists versions (variant integer not null, n integer not null, text text not null,
  message text not null, created real not null, primary key (variant, n));
"""
REF_RE = re.compile(r"^(p_[0-9a-f]{8})(?:/([a-z][a-z0-9_-]{0,31})(?:@(\d+))?)?$")


class WorkspaceError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None, findings: list[Finding] | None = None,
                 extra: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.hint, self.findings, self.extra = code, message, hint, findings or [], extra or {}


@dataclass
class Resolved:
    text: str
    piece: str
    variant: str | None
    version: int | None  # None = the draft
    revision: int | None = None
    meta: dict = field(default_factory=dict)


def empty_draft(title: str) -> str:
    return f'{TEXT_HEADER}\ntitle "{title}"\ntempo 90\nmeter 4/4\n'


def changed_lines(old: str, new: str) -> dict:
    """Lines added and removed between two texts (order-insensitive sets, in the new text's order)."""
    a, b = old.splitlines(), new.splitlines()
    sa, sb = set(a), set(b)
    return {"added": [x for x in b if x not in sa and x.strip()], "removed": [x for x in a if x not in sb and x.strip()]}


class Workspace:
    def __init__(self, path, owner: str = "local"):
        self.path, self.owner = str(path), owner
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---- low level ------------------------------------------------------------------------------------------
    def _q(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.db.execute(sql, args).fetchall()

    def _x(self, sql: str, *args) -> None:
        self.db.execute(sql, args)

    def _piece(self, pid: str) -> sqlite3.Row:
        rows = self._q("select * from pieces where id=? and owner=?", pid, self.owner)
        if not rows:
            raise WorkspaceError("NOT_FOUND", f"no piece {pid!r}", hint="list_pieces shows your pieces and their ids.")
        return rows[0]

    def _variant(self, pid: str, name: str) -> sqlite3.Row:
        self._piece(pid)
        rows = self._q("select * from variants where piece=? and name=?", pid, name)
        if not rows:
            names = [r["name"] for r in self._q("select name from variants where piece=? order by id", pid)]
            raise WorkspaceError("NOT_FOUND", f"piece {pid} has no variant {name!r}",
                                 hint=f"Variants: {', '.join(names)}.")
        return rows[0]

    def _version(self, var: sqlite3.Row, n: int) -> sqlite3.Row:
        rows = self._q("select * from versions where variant=? and n=?", var["id"], n)
        if not rows:
            last = self._q("select max(n) m from versions where variant=?", var["id"])[0]["m"]
            raise WorkspaceError("NOT_FOUND", f"variant {var['name']} has no version {n}",
                                 hint=f"Versions run 1 to {last}." if last else "It has no saved versions yet.")
        return rows[0]

    def _touch(self, pid: str) -> None:
        self._x("update pieces set updated=? where id=?", time.time(), pid)

    def _set_draft(self, var: sqlite3.Row, text: str) -> int:
        rev = var["revision"] + 1
        self._x("update variants set draft=?, revision=?, updated=? where id=?", text, rev, time.time(),
                        var["id"])
        self._x("insert into drafts values (?,?,?)", var["id"], rev, text)
        self._x("delete from drafts where variant=? and revision<=?", var["id"], rev - DRAFT_HISTORY)
        self._touch(var["piece"])
        self.db.commit()
        return rev

    def _check_base(self, var: sqlite3.Row, base_revision: int) -> None:
        if base_revision == var["revision"]:
            return
        old = self._q("select text from drafts where variant=? and revision=?", var["id"], base_revision)
        extra = {"revision": var["revision"]}
        if old:
            extra["changed_since"] = changed_lines(old[0]["text"], var["draft"])
        raise WorkspaceError("STALE_REVISION", f"the draft is at revision {var['revision']}, not {base_revision}; "
                             "nothing was changed", hint="Re-apply your change to the current draft "
                             "(changed_since shows what moved) and send base_revision=" + str(var["revision"]) + ".",
                             extra=extra)

    # ---- references -----------------------------------------------------------------------------------------
    def resolve(self, ref: str) -> Resolved:
        m = REF_RE.match(ref.strip())
        if not m:
            raise WorkspaceError("BAD_REQUEST", f"ref {ref!r} must look like p_1a2b3c4d, p_1a2b3c4d/main or "
                                                "p_1a2b3c4d/main@3")
        pid, vname, n = m.group(1), m.group(2), m.group(3)
        piece = self._piece(pid)
        if vname is None:
            if piece["canonical"]:
                vname, n = piece["canonical"].split("@")
            else:
                vname = "main"
                var = self._variant(pid, vname)
                last = self._q("select max(n) m from versions where variant=?", var["id"])[0]["m"]
                if not last:
                    raise WorkspaceError("NOT_FOUND", f"piece {pid} has no canonical or saved version",
                                         hint=f"Use {pid}/main for its draft, or save_version first.")
                n = last
        var = self._variant(pid, vname)
        if n is None:
            return Resolved(var["draft"], pid, vname, None, var["revision"])
        v = self._version(var, int(n))
        return Resolved(v["text"], pid, vname, int(n), meta={"message": v["message"], "created": v["created"]})

    # ---- pieces ---------------------------------------------------------------------------------------------
    def create_piece(self, title: str, text: str | None) -> dict:
        title = title.strip() or "Untitled"
        text = text if text is not None else empty_draft(title)
        doc, f = parse_text(text)
        if doc is None or errors(f):
            raise WorkspaceError("INVALID_SCORE", "the starting draft does not parse", findings=errors(f))
        with self._lock:
            pid = "p_" + secrets.token_hex(4)
            now = time.time()
            self._x("insert into pieces values (?,?,?,?,?,?,?)", pid, self.owner, title, 0, None, now, now)
            self._x("insert into variants (piece,name,draft,revision,forked_from,created,updated) "
                            "values (?,?,?,?,?,?,?)", pid, "main", "", 0, None, now, now)
            var = self._variant(pid, "main")
            stored = _canonical_or_same(text)
            rev = self._set_draft(var, stored)
        return {"piece": pid, "variant": "main", "revision": rev}

    def list_pieces(self, include_archived: bool = False) -> list[dict]:
        rows = self._q("select * from pieces where owner=? " + ("" if include_archived else "and archived=0 ")
                       + "order by updated desc", self.owner)
        out = []
        for p in rows:
            vs = [r["name"] for r in self._q("select name from variants where piece=? order by id", p["id"])]
            out.append({"piece": p["id"], "title": p["title"], "variants": vs, "canonical": p["canonical"],
                        "archived": bool(p["archived"]), "updated": p["updated"]})
        return out

    def get_piece(self, pid: str) -> dict:
        p = self._piece(pid)
        variants = []
        for v in self._q("select * from variants where piece=? order by id", pid):
            last = self._q("select max(n) m from versions where variant=?", v["id"])[0]["m"]
            _, _, f = check_text(v["draft"])
            variants.append({"variant": v["name"], "draft_revision": v["revision"], "latest_version": last,
                             "draft_errors": len(errors(f)), "forked_from": v["forked_from"]})
        return {"piece": pid, "title": p["title"], "canonical": p["canonical"], "archived": bool(p["archived"]),
                "variants": variants}

    def archive_piece(self, pid: str, archived: bool) -> dict:
        self._piece(pid)
        with self._lock:
            self._x("update pieces set archived=? where id=?", int(archived), pid)
            self.db.commit()
        return {"piece": pid, "archived": archived}

    def rename(self, pid: str, title: str | None, variant: str | None, new_name: str | None) -> dict:
        self._piece(pid)
        with self._lock:
            if title is not None:
                if not title.strip():
                    raise WorkspaceError("BAD_REQUEST", "a title cannot be empty")
                self._x("update pieces set title=? where id=?", title.strip(), pid)
            if variant is not None:
                var = self._variant(pid, variant)
                if not new_name or not ID_RE.match(new_name):
                    raise WorkspaceError("BAD_REQUEST", "new_name must match [a-z][a-z0-9_-]{0,31}")
                if self._q("select 1 from variants where piece=? and name=?", pid, new_name):
                    raise WorkspaceError("BAD_REQUEST", f"variant {new_name!r} already exists")
                self._x("update variants set name=? where id=?", new_name, var["id"])
                p = self._piece(pid)
                if p["canonical"] and p["canonical"].split("@")[0] == variant:
                    self._x("update pieces set canonical=? where id=?",
                                    new_name + "@" + p["canonical"].split("@")[1], pid)
            self._touch(pid)
            self.db.commit()
        return self.get_piece(pid)

    # ---- drafts ---------------------------------------------------------------------------------------------
    def read_draft(self, pid: str, variant: str, section: str | None) -> dict:
        var = self._variant(pid, variant)
        text = var["draft"]
        if section:
            text = _section_block(text, section)
            if text is None:
                raise WorkspaceError("NOT_FOUND", f"the draft has no section {section!r}")
        return {"piece": pid, "variant": variant, "revision": var["revision"], "text": text}

    def edit_draft(self, pid: str, variant: str, base_revision: int, edits: list[dict]) -> tuple[dict, list]:
        with self._lock:
            var = self._variant(pid, variant)
            self._check_base(var, base_revision)
            text = var["draft"]
            for i, e in enumerate(edits):
                old, new = e.get("old"), e.get("new")
                if not isinstance(old, str) or not isinstance(new, str) or not old:
                    raise WorkspaceError("BAD_REQUEST", f"edit {i + 1}: needs non-empty text 'old' and text 'new'")
                count = text.count(old)
                if count != 1:
                    near = difflib.get_close_matches(old.splitlines()[0] if old.strip() else old,
                                                     text.splitlines(), n=3, cutoff=0.5)
                    code = "ANCHOR_MISSING" if count == 0 else "ANCHOR_NOT_UNIQUE"
                    raise WorkspaceError(code, f"edit {i + 1}: 'old' appears {count} times in the draft; it must "
                                         "appear exactly once. Nothing was changed.",
                                         hint="Copy 'old' exactly from read_draft, or add a neighbouring line to "
                                              "make it unique.", extra={"edit": i + 1, "nearest_lines": near})
                text = text.replace(old, new, 1)
            return self._commit_text(var, text)

    def write_draft(self, pid: str, variant: str, base_revision: int, text: str, section: str | None) -> tuple:
        with self._lock:
            var = self._variant(pid, variant)
            self._check_base(var, base_revision)
            if section:
                if not text.lstrip().startswith(f"section {section}"):
                    raise WorkspaceError("BAD_REQUEST", f"to replace section {section!r}, text must start with its "
                                                        f"'section {section} ...' line, followed by its events")
                full = _replace_section(var["draft"], section, text)
                if full is None:
                    raise WorkspaceError("NOT_FOUND", f"the draft has no section {section!r}",
                                         hint="To add a section, write the whole draft or use edit_draft.")
                text = full
            return self._commit_text(var, text)

    def transform_draft(self, pid: str, variant: str, base_revision: int, op: str, args: dict) -> tuple:
        with self._lock:
            var = self._variant(pid, variant)
            self._check_base(var, base_revision)
            doc, sc, f = check_text(var["draft"])
            if doc is None or sc is None or errors(f):
                raise WorkspaceError("INVALID_SCORE", "transforms need a valid draft; fix these errors first",
                                     findings=errors(f))
            try:
                new = tf.apply(doc, op, **args)
            except (tf.TransformError, ValueError, KeyError) as e:
                raise WorkspaceError("BAD_REQUEST", str(e)) from None
            out, sc2, f2 = check(new)
            if errors(f2) or sc2 is None:
                raise WorkspaceError("INVALID_RESULT", f"{op} would break {len(errors(f2))} invariant(s); nothing "
                                     "was changed", findings=errors(f2))
            return self._commit_text(var, to_text(out))

    def _commit_text(self, var: sqlite3.Row, text: str) -> tuple[dict, list[Finding]]:
        doc, f = parse_text(text)
        if doc is None or errors(f):
            raise WorkspaceError("INVALID_SCORE", "the draft would not parse; nothing was changed",
                                 hint="Every line must follow the draft-text grammar (salieri://guide/format).",
                                 findings=errors(f))
        stored = _canonical_or_same(text)
        old = var["draft"]
        rev = self._set_draft(var, stored)
        _, _, findings = check_text(stored)
        out = {"piece": var["piece"], "variant": var["name"], "revision": rev,
               "changes": changed_lines(old, stored), "canonicalized": stored != text}
        return out, findings

    # ---- versions -------------------------------------------------------------------------------------------
    def save_version(self, pid: str, variant: str, message: str, base_revision: int | None) -> dict:
        with self._lock:
            var = self._variant(pid, variant)
            if base_revision is not None:
                self._check_base(var, base_revision)
            _, sc, f = check_text(var["draft"])
            if sc is None or errors(f):
                raise WorkspaceError("INVALID_SCORE", f"the draft has {len(errors(f)) or 'unreadable'} error(s); a "
                                     "version never holds an invalid score", findings=errors(f),
                                     hint="Fix the errors in the draft (edit_draft), then save again.")
            last = self._q("select max(n) m from versions where variant=?", var["id"])[0]["m"] or 0
            self._x("insert into versions values (?,?,?,?,?)", var["id"], last + 1, var["draft"],
                            message.strip() or f"version {last + 1}", time.time())
            self._touch(pid)
            self.db.commit()
        return {"piece": pid, "variant": variant, "version": last + 1, "ref": f"{pid}/{variant}@{last + 1}"}

    def list_versions(self, pid: str, variant: str) -> dict:
        var = self._variant(pid, variant)
        rows = self._q("select n, message, created, length(text) size from versions where variant=? order by n desc",
                       var["id"])
        return {"piece": pid, "variant": variant, "forked_from": var["forked_from"],
                "versions": [dict(r) for r in rows]}

    def restore_version(self, pid: str, variant: str, version: int, base_revision: int) -> tuple:
        with self._lock:
            var = self._variant(pid, variant)
            self._check_base(var, base_revision)
            v = self._version(var, version)
            return self._commit_text(var, v["text"])

    def fork_variant(self, pid: str, source: str | None, name: str) -> dict:
        with self._lock:
            if source is None:  # a fresh variant with a nearly empty draft
                src = Resolved(empty_draft(self._piece(pid)["title"]), pid, None, None)
            else:
                src = self.resolve(source if source.startswith("p_") else f"{pid}/{source}")
                if src.piece != pid:
                    raise WorkspaceError("BAD_REQUEST", "fork from a version of the same piece")
                if src.version is None:
                    raise WorkspaceError("BAD_REQUEST", "fork from a saved version, e.g. main@3",
                                         hint="save_version first if the draft holds what you want to fork.")
            if not ID_RE.match(name):
                raise WorkspaceError("BAD_REQUEST", "name must match [a-z][a-z0-9_-]{0,31}")
            if self._q("select 1 from variants where piece=? and name=?", pid, name):
                raise WorkspaceError("BAD_REQUEST", f"variant {name!r} already exists")
            now = time.time()
            origin = f"{src.variant}@{src.version}" if source is not None else None
            self._x("insert into variants (piece,name,draft,revision,forked_from,created,updated) "
                            "values (?,?,?,?,?,?,?)", pid, name, "", 0, origin, now, now)
            var = self._variant(pid, name)
            rev = self._set_draft(var, src.text)
        return {"piece": pid, "variant": name, "forked_from": origin, "revision": rev}

    def set_canonical(self, pid: str, variant: str, version: int) -> dict:
        with self._lock:
            var = self._variant(pid, variant)
            self._version(var, version)
            self._x("update pieces set canonical=? where id=?", f"{variant}@{version}", pid)
            self._touch(pid)
            self.db.commit()
        return {"piece": pid, "canonical": f"{variant}@{version}"}

    def compare(self, a: str, b: str) -> dict:
        ra, rb = self.resolve(a), self.resolve(b)
        return {"a": a, "b": b, **compare_texts(ra.text, rb.text)}


def compare_texts(a: str, b: str) -> dict:
    """Exact differences between two drafts, grouped by section: lines only in a, lines only in b."""
    def blocks(text: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {"(header)": []}
        cur = "(header)"
        for line in text.splitlines():
            if not line.strip():
                continue
            if line.startswith("section "):
                cur = line.split()[1]
                out.setdefault(cur, [])
            out.setdefault(cur, []).append(line)
        return out
    ba, bb = blocks(a), blocks(b)
    sections = []
    for name in list(ba) + [x for x in bb if x not in ba]:
        la, lb = ba.get(name, []), bb.get(name, [])
        only_a = [x for x in la if x not in set(lb)]
        only_b = [x for x in lb if x not in set(la)]
        if only_a or only_b:
            sections.append({"section": name, "only_in_a": only_a, "only_in_b": only_b})
    return {"identical": not sections, "sections": sections}


def _canonical_or_same(text: str) -> str:
    """The canonical text when the draft is valid; otherwise the text as written, so no line is ever dropped."""
    doc, sc, f = check_text(text)
    if doc is not None and sc is not None and not errors(f):
        return to_text(doc)
    return text if text.endswith("\n") else text + "\n"


def _section_bounds(lines: list[str], section: str) -> tuple[int, int] | None:
    start = next((i for i, x in enumerate(lines) if x.split()[:2] == ["section", section]), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("section ")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return start, end


def _section_block(text: str, section: str) -> str | None:
    lines = text.splitlines()
    b = _section_bounds(lines, section)
    return None if b is None else "\n".join(lines[b[0]:b[1]]) + "\n"


def _replace_section(text: str, section: str, block: str) -> str | None:
    lines = text.splitlines()
    b = _section_bounds(lines, section)
    if b is None:
        return None
    return "\n".join(lines[:b[0]] + block.rstrip("\n").splitlines() + lines[b[1]:]) + "\n"


def dumps(x) -> str:
    return json.dumps(x, ensure_ascii=False)
