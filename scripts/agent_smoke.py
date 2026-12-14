"""Live check of the agent composer: one short turn in a throwaway workspace. Spends real money (well under $1 at
the default tier).

Usage: uv run python scripts/agent_smoke.py [cost-slider 0-100] [request]
       uv run python scripts/agent_smoke.py --provider openai --model gpt-6.2-sol --reasoning low [request]
       (--provider openai_compatible also needs --base-url; keys come from ANTHROPIC_API_KEY / OPENAI_API_KEY /
       OPENAI_COMPATIBLE_API_KEY)"""
import argparse
import json
import os
import tempfile
import time

from salieri import providers
from salieri.agent_composer import compose_agent
from salieri.api.workspace import Workspace
from salieri.composer import Tier, fast_tier_for, tier_for

ap = argparse.ArgumentParser()
ap.add_argument("cost", nargs="?", type=int, default=20)
ap.add_argument("ask", nargs="?", default="A four-bar fingerpicked guitar figure in D, E standard, gentle.")
ap.add_argument("--provider", choices=list(providers.PROVIDERS))
ap.add_argument("--model")
ap.add_argument("--reasoning", choices=providers.LEVELS)
ap.add_argument("--base-url")
ap.add_argument("--max-usd", type=float, default=2.0)
ap.add_argument("--no-fast", action="store_true")
a = ap.parse_args()

runner = fast_runner = None
if a.provider:
    env = providers.PROVIDERS[a.provider]["env"] or "OPENAI_COMPATIBLE_API_KEY"
    c = providers.Choice(a.provider, a.model, a.reasoning, a.base_url, os.environ.get(env))
    tier, runner = Tier(c.model, c.reasoning, 2, 128000), providers.runner_for(c)
    fast = None
    if not a.no_fast and c.provider != "anthropic" and c.reasoning:  # same model, least reasoning
        levels = providers.guess_levels(c.provider, c.model) or []
        low = min((lv for lv in levels if lv != "off"), key=providers.LEVELS.index, default=None)
        if low and providers.LEVELS.index(low) < providers.LEVELS.index(c.reasoning):
            fast, fast_runner = Tier(c.model, low, 1, 128000), runner
else:
    tier, fast = tier_for(a.cost), (None if a.no_fast else fast_tier_for(a.cost))

with tempfile.TemporaryDirectory() as d:
    db = os.path.join(d, "mcp.db")
    ws = Workspace(db)
    pid = ws.create_piece("Smoke test", None)["piece"]
    t0 = time.time()
    first: list[float] = []

    def on_present(c: dict) -> None:
        first.append(round(time.time() - t0, 1))
        print(f"  >> presented {c['ref']} at {first[-1]}s", flush=True)

    res = compose_agent("Session smoke. No kept version yet.", a.ask, tier, "", ws, pid, "t1",
                        {"SALIERI_MCP_DB": db, "SALIERI_MCP_RENDERS": os.path.join(d, "renders")},
                        progress=lambda s: print(f"  .. {time.time() - t0:5.1f}s {s}", flush=True),
                        budget_usd=a.max_usd, on_present=on_present, fast=fast, runner=runner,
                        fast_runner=fast_runner)
    print(json.dumps({"model": tier.model, "reasoning": tier.effort, "seconds": round(time.time() - t0, 1),
                      "presented_at": first, "reply": res.reply, "log": res.log,
                      "cost_usd": round(res.usage.cost_usd, 4),
                      "candidates": [{k: c[k] for k in ("ref", "title", "idea")} for c in res.candidates]}, indent=1))
    for c in res.candidates:
        print(ws.resolve(c["ref"]).text)
