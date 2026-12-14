"""Build (or finish) the blind tier listening test. Spends real money: one composer turn per request and tier.
Usage: uv run python scripts/lab_tiers.py MAX_USD [n_requests] [tier,tier,...]
Then listen at /salieri-app/lab-tiers. Already-made clips are kept, so it can be run again to continue."""
import sys

from salieri.app import MEDIA, VAR
from salieri.lab_tiers import REQUESTS, TIERS, build

max_usd = float(sys.argv[1])
n = int(sys.argv[2]) if len(sys.argv) > 2 else len(REQUESTS)
names = sys.argv[3].split(",") if len(sys.argv) > 3 else list(TIERS)
m = build(MEDIA, VAR, REQUESTS[:n], {k: TIERS[k] for k in names}, max_usd, log=lambda s: print(s, flush=True))
print(f"{sum(len(i['clips']) for i in m['items'])} clips over {len(m['items'])} requests")
