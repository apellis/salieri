"""Scripted playtest: play a multi-turn scenario against a running Salieri and print what a user would get.

Run it against a scratch instance (its own SALIERI_VAR), never the owner's dev service:

    SALIERI_VAR=/tmp/salieri-playtest SALIERI_PORT=8791 uv run salieri-dev &
    uv run python scripts/playtest.py http://127.0.0.1:8791 scenarios.json [name ...] --db /tmp/salieri-playtest/salieri.db

A scenario file is {"name": {"cost": 50, "steps": [...]}, ...}. Steps: {"say": "..."} sends a turn;
{"keep": "A"} accepts that candidate of the last turn; {"reject": true} turns the last answer down;
{"auto_accept": true|false} sets that setting; {"new": true} starts a new session. Spends real money.
"""
import argparse
import json
import sqlite3
import sys
import time
import urllib.request


def call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


def spent(db: str | None, sid: str) -> float:
    if not db:
        return 0.0
    with sqlite3.connect(db) as c:
        return float(c.execute("select coalesce(sum(cost_usd),0) from usage where session_id=?", (sid,)).fetchone()[0])


def print_current(base: str, sid: str) -> None:
    s = call(base, "GET", f"/api/sessions/{sid}")
    c = s["proposals"].get(s["current"]) if s.get("current") else None
    print(f"  (current version: {c['label'] + ' ' + c['title'] + ' from ' + c['message_id'] if c else 'none'})")


def run(base: str, name: str, sc: dict, db: str | None, show_scores: bool) -> float:
    print(f"\n######## {name} ########", flush=True)
    if "cost" in sc:
        call(base, "PUT", "/api/settings", {"cost": sc["cost"]})
    sid = call(base, "POST", "/api/sessions")["id"]
    total, last = 0.0, {}
    for step in sc["steps"]:
        if step.get("new"):
            sid = call(base, "POST", "/api/sessions")["id"]
            print("\n--- new session ---")
            continue
        if "auto_accept" in step:
            call(base, "PUT", "/api/settings", {"auto_accept": step["auto_accept"]})
            print(f"\n[auto-accept {'on' if step['auto_accept'] else 'off'}]")
            continue
        if step.get("reject"):
            print("\n[rejects the last answer]")
            if last:
                mid = call(base, "GET", f"/api/sessions/{sid}")["proposals"][next(iter(last.values()))]["message_id"]
                call(base, "POST", f"/api/messages/{mid}/decision", {"reject": True})
            print_current(base, sid)
            continue
        if "keep" in step:
            cid = last.get(step["keep"])
            print(f"\n[keeps {step['keep']}]" + ("" if cid else " (no such candidate!)"))
            if cid:
                call(base, "POST", f"/api/proposals/{cid}/keep")
            continue
        text = step["say"]
        print(f"\n> USER: {text}", flush=True)
        before, t0 = spent(db, sid), time.time()
        jid = call(base, "POST", f"/api/sessions/{sid}/messages", {"text": text})["job"]
        first_audio = None
        while True:
            time.sleep(1.5)
            j = call(base, "GET", f"/api/jobs/{jid}")
            if first_audio is None:
                s = call(base, "GET", f"/api/sessions/{sid}")
                if any(p.get("audio") and p["created"] >= t0 for p in s["proposals"].values()):
                    first_audio = round(time.time() - t0, 1)
            if j["status"] in ("done", "error", "cancelled"):
                break
            if time.time() - t0 > 600:
                print("!! gave up waiting after 10 minutes")
                break
        s = call(base, "GET", f"/api/sessions/{sid}")
        msgs = [m for m in s["messages"] if m["created"] >= t0 - 1 and m["role"] != "user"]
        cost = spent(db, sid) - before
        total += cost
        print(f"< status={j['status']} turn={time.time() - t0:.0f}s first_audio={first_audio}s cost=${cost:.3f}"
              + (f" error={j.get('error')}" if j.get("error") else ""))
        for m in msgs:
            print(f"< {m['role'].upper()}: {m['text']}")
            data = m.get("data") or {}
            if data.get("decision"):
                print(f"  (decision: {data['decision'].get('status')}{' automatically' if data['decision'].get('auto') else ''})")
            for r in data.get("remembered", []):
                print(f"  (remembered: {r['text']})")
        last = {}
        for p in sorted((p for p in s["proposals"].values() if p["created"] >= t0), key=lambda p: p["label"]):
            last[p["label"]] = p["id"]
            rep = p.get("report") or {}
            sc_ = p.get("score") or {}
            parts = ", ".join(f"{q.get('name') or q.get('instrument')}({q.get('instrument')})"
                              for q in sc_.get("parts", []))
            kind = " (example)" if rep.get("kind") == "example" else ""
            print(f"  [{p['label']}]{kind} {p['title']} | {p['idea']}")
            print(f"      tempo={sc_.get('tempo') or sc_.get('tempo_bpm')} meter={sc_.get('meter')} key={sc_.get('key')} "
                  f"bars={[s_.get('bars') for s_ in sc_.get('sections', [])] or sc_.get('bars')}"
                  f" form={sc_.get('form')} parts: {parts} audio={'yes' if p.get('audio') else 'NO'}")
            for k in ("errors", "warnings"):
                if rep.get(k):
                    print(f"      {k}: {rep[k][:6]}")
            if rep.get("playing"):
                print(f"      playing: {rep['playing']}")
            if show_scores:
                print("      score: " + json.dumps(sc_)[:3000])
        print(f"  (job timing: {(j.get('result') or {}).get('timing')})")
        print_current(base, sid)
    print(f"\n== {name}: ${total:.3f} ==")
    return total


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("scenarios")
    ap.add_argument("names", nargs="*")
    ap.add_argument("--db")
    ap.add_argument("--scores", action="store_true", help="print each candidate's score JSON (truncated)")
    ap.add_argument("--budget", type=float, default=3.0, help="stop starting scenarios past this spend")
    a = ap.parse_args()
    scs = json.load(open(a.scenarios))
    total = 0.0
    for name in a.names or list(scs):
        if total >= a.budget:
            print(f"\nbudget ${a.budget} reached; skipping {name}")
            continue
        total += run(a.base.rstrip("/"), name, scs[name], a.db, a.scores)
    print(f"\nTOTAL ${total:.3f}")
    sys.exit(0)


if __name__ == "__main__":
    main()
