"""Blind listening test of the composer's model tiers: the same requests answered by each tier (one candidate each),
rendered and shuffled so the listener can't tell which is which. The key (tier, cost, seconds per clip) is kept
outside the served media folder until the listener asks for the results."""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import random
import secrets
import tempfile
import time

from salieri.composer import Tier

REQUESTS = [
    "A gentle fingerpicked steel-string guitar piece in D, 16 bars, with a verse and a chorus.",
    "A solo piano ballad intro in Eb, 8 bars, with a singing melody over a flowing left hand.",
    "A bossa nova on nylon guitar in A minor, 8 bars, chord comping with a short melody on top.",
    "A funky bass line with guitar chord stabs in E, 4 bars, played twice.",
    "A jazz reharmonization of the first 8 bars of 'Twinkle Twinkle Little Star' for solo piano.",
    "An ambient piece for synth pad and piano that slowly builds over 16 bars.",
    "A Celtic-style reel for steel-string guitar in G, AABB form, 4 bars per part.",
    "A 12-bar fingerstyle blues in E on acoustic guitar, with a turnaround at the end.",
]

TIERS = {
    "sonnet-medium": Tier("claude-sonnet-5-5", "medium", 1, 128000),
    "opus-medium": Tier("claude-opus-5-5", "medium", 1, 128000),
    "opus-high": Tier("claude-opus-5-5", "high", 1, 128000),
    "fable-high": Tier("claude-fable-5-2", "high", 1, 128000),
}


def paths(media: pathlib.Path, var: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """(served clip folder, served manifest, private key)."""
    clips = media / "lab" / "tiers"
    return clips, clips / "manifest.json", var / "lab" / "tiers_key.json"


def build(media: pathlib.Path, var: pathlib.Path, requests: list[str], tiers: dict[str, Tier],
          max_usd: float, log=print) -> dict:
    """Make every missing (request, tier) clip, stopping before max_usd is spent. Safe to run again: clips already
    made are kept, so a round can be spread over several days."""
    from salieri import scores
    from salieri.agent_composer import compose_agent
    from salieri.api.workspace import Workspace
    from salieri.music.score import performed
    from salieri.render import encode, render

    clips_dir, manifest_path, key_path = paths(media, var)
    clips_dir.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key = json.loads(key_path.read_text()) if key_path.exists() else {"clips": {}}
    spent = 0.0
    for ri, ask in enumerate(requests):
        for name, tier in tiers.items():
            if any(c["request"] == ri and c["tier"] == name for c in key["clips"].values()):
                continue
            if spent >= max_usd:
                log(f"stopping: ${spent:.2f} spent, cap ${max_usd:g}")
                return _write_manifest(key, requests, manifest_path, key_path)
            with tempfile.TemporaryDirectory() as d:
                db = os.path.join(d, "mcp.db")
                ws = Workspace(db)
                pid = ws.create_piece("Listening test", None)["piece"]
                t0 = time.time()
                res = compose_agent("Session: listening test. No kept version yet.", ask,
                                    dataclasses.replace(tier, candidates=1), "", ws, pid, "t1",
                                    {"SALIERI_MCP_DB": db, "SALIERI_MCP_RENDERS": os.path.join(d, "r")},
                                    budget_usd=3.0, on_present=lambda c: None)
                seconds, cost = round(time.time() - t0, 1), round(res.usage.cost_usd, 4)
                ws_text = {c["ref"]: ws.resolve(c["ref"]).text for c in res.candidates}  # kept for the audit
            spent += cost
            entry = {"request": ri, "tier": name, "cost_usd": cost, "seconds": seconds, "audio": None,
                     "title": "", "idea": "", "reply": res.reply}
            if res.candidates:
                c = res.candidates[0]
                score, _ = scores.load(c["score"])
                cid = secrets.token_hex(4)
                if score is not None and score.notes:
                    entry["audio"] = encode(render(performed(score)), clips_dir / cid).name
                entry.update(title=c.get("title", ""), idea=c.get("idea", ""), score=c["score"],
                             text=ws_text.get(c["ref"], ""))
            else:
                cid = secrets.token_hex(4)
            key["clips"][cid] = entry
            log(f"request {ri + 1} {name}: {seconds}s ${cost:.3f} {'ok' if entry['audio'] else 'no audio'}")
            _write_manifest(key, requests, manifest_path, key_path)
    return _write_manifest(key, requests, manifest_path, key_path)


def _write_manifest(key: dict, requests: list[str], manifest_path: pathlib.Path, key_path: pathlib.Path) -> dict:
    """The served manifest: per request, its clips in a fixed random order, with nothing that names the tier."""
    key_path.write_text(json.dumps(key, indent=1))
    rng = random.Random(7)
    items = []
    for ri, ask in enumerate(requests):
        clips = [{"id": cid, "audio": f"lab/tiers/{c['audio']}" if c["audio"] else None}
                 for cid, c in sorted(key["clips"].items()) if c["request"] == ri]
        rng.shuffle(clips)
        if clips:
            items.append({"request": ask, "clips": clips})
    manifest = {"items": items}
    manifest_path.write_text(json.dumps(manifest, indent=1))
    return manifest


def results(var: pathlib.Path, answers: list[dict]) -> dict:
    """Per tier: mean rating, how often it was the favourite, mean cost and time. Uses the latest saved answers."""
    key_path = var / "lab" / "tiers_key.json"
    key = json.loads(key_path.read_text())["clips"] if key_path.exists() else {}
    latest = answers[-1] if answers else {"ratings": {}, "favourites": {}}
    out: dict[str, dict] = {}
    for cid, c in key.items():
        t = out.setdefault(c["tier"], {"ratings": [], "favourites": 0, "cost": [], "seconds": []})
        if cid in latest.get("ratings", {}):
            t["ratings"].append(latest["ratings"][cid])
        t["favourites"] += sum(1 for v in latest.get("favourites", {}).values() if v == cid)
        t["cost"].append(c["cost_usd"])
        t["seconds"].append(c["seconds"])
    mean = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
    return {"tiers": {k: {"mean_rating": mean(v["ratings"]), "rated": len(v["ratings"]),
                          "favourite": v["favourites"], "mean_cost_usd": mean(v["cost"]),
                          "mean_seconds": mean(v["seconds"])} for k, v in sorted(out.items())},
            "clips": {cid: {"tier": c["tier"], "title": c["title"]} for cid, c in key.items()}}
