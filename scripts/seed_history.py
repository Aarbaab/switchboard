"""(Re)generate the synthetic call history shown under "Synthetic history".

    python -m scripts.seed_history             # add it if missing
    python -m scripts.seed_history --replace   # regenerate (live calls are untouched)
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from switchboard.catalog import load_catalog  # noqa: E402
from switchboard.settings import get_settings  # noqa: E402
from switchboard.store import Store  # noqa: E402
from switchboard.synthetic import seed_store  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--days", type=int, default=35)
    ap.add_argument("--calls-per-day", type=int, default=180)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    s = get_settings()
    n = seed_store(Store(s.db_path, s.timezone), load_catalog(), replace=a.replace, days=a.days,
                   calls_per_day=a.calls_per_day, seed=a.seed, tz=s.timezone)
    print(f"Inserted {n} synthetic calls" if n else "Synthetic history already present (use --replace)")
