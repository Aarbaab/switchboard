"""Plain-language daily summary for the team, from the call log.

    python -m scripts.daily_summary                        # yesterday's live calls
    python -m scripts.daily_summary --source synthetic --date 2026-10-20

Deterministic on purpose: every sentence comes from a computed number, so the
summary can't invent anything. Pipe it into Slack or email from a scheduled job.
"""
import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from switchboard.catalog import load_catalog  # noqa: E402
from switchboard.experiment import OUTCOME_LABELS  # noqa: E402
from switchboard.settings import get_settings  # noqa: E402
from switchboard.store import Store  # noqa: E402


def rate(calls):
    exposed = [c for c in calls if c["outcome"] not in ("pre_exposure_hangup", "rejected", None)]
    return (sum(c["outcome"] == "transferred_buyer" for c in exposed) / len(exposed)) if exposed else None, len(exposed)


def summarize(calls_today, calls_prior, day, catalog):
    if not calls_today:
        return f"# Calls summary for {day}\n\nNo calls on {day}."
    r, n = rate(calls_today)
    r_prev, n_prev = rate(calls_prior)
    out = Counter(c["outcome"] for c in calls_today)
    verts = Counter(c["vertical"] for c in calls_today if c["vertical"])
    buyers = Counter(c["buyer_name"] for c in calls_today if c["outcome"] == "transferred_buyer")
    revenue = sum(c["payout"] or 0 for c in calls_today if c["outcome"] == "transferred_buyer" and c["billable"] != 0)
    flags = Counter(f for c in calls_today for f in (c["flags"] or []))
    lines = [f"# Calls summary for {day}", ""]
    trend = ""
    if r is not None and r_prev is not None and n_prev >= 30:
        delta = (r - r_prev) * 100
        trend = (f", {'up' if delta > 0 else 'down'} {abs(delta):.1f} points on the prior 7-day average "
                 f"({r_prev * 100:.1f}%)") if abs(delta) >= 0.5 else ", in line with the prior 7 days"
    spend = sum(c.get("cost") or 0 for c in calls_today)
    lines.append(f"**{len(calls_today)} calls; {r * 100:.1f}% of the {n} that heard the greeting became a qualified "
                 f"transfer{trend}.** Buyer revenue ${revenue:,.0f}, media spend ${spend:,.0f}, "
                 f"margin ${revenue - spend:,.0f}.")
    lines.append("")
    if verts:
        top = ", ".join(f"{catalog.verticals[v].label.split(' (')[0].lower()} ({k})" for v, k in verts.most_common(3))
        lines.append(f"- Most callers wanted: {top}.")
    if buyers:
        lines.append("- Top buyers: " + ", ".join(f"{b} ({k})" for b, k in buyers.most_common(3)) + ".")
    by_src = {}
    for c in calls_today:
        src = c.get("source") or "Unknown"
        rev = (c["payout"] or 0) if c["outcome"] == "transferred_buyer" and c["billable"] != 0 else 0
        by_src[src] = by_src.get(src, 0) + rev - (c.get("cost") or 0)
    losers = sorted((m, s) for s, m in by_src.items() if m < 0)
    if losers:
        lines.append("- Losing money: " + ", ".join(f"{s} (−${-m:,.0f})" for m, s in losers) + ". Review before tomorrow's spend.")
    missed = out["no_buyer"]
    if missed:
        lines.append(f"- {missed} qualified caller(s) had no buyer available: a coverage or hours gap worth a look.")
    abandoned = out["caller_hung_up"] + out["ended_silence"]
    if abandoned:
        lines.append(f"- {abandoned} caller(s) hung up or went silent after the greeting.")
    unmet = Counter(u.get("service") or u.get("category", "other") for c in calls_today for u in (c.get("unmet") or []))
    if unmet:
        lines.append("- Asked for services we don't offer: " + ", ".join(f"{k} ({v})" for k, v in unmet.most_common(3)) + ".")
    langs = Counter(c.get("language") for c in calls_today if c.get("language") and c.get("language") != "en")
    if langs:
        names = {"fr": "French", "es": "Spanish", "other": "other languages"}
        lines.append("- Not in English: " + ", ".join(f"{names.get(k, k)} {v}" for k, v in langs.most_common()) + ".")
    if flags:
        lines.append("- Flags: " + ", ".join(f"{k.replace('_', ' ')} ({v})" for k, v in flags.items()) + ".")
    lines += ["", "| Outcome | Calls |", "|---|---|"]
    lines += [f"| {OUTCOME_LABELS.get(k, k)} | {v} |" for k, v in out.most_common()]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--source", choices=["live", "synthetic"], default="live")
    a = ap.parse_args()
    s = get_settings()
    store = Store(s.db_path, s.timezone)
    day = a.date or (datetime.now(ZoneInfo(s.timezone)).date() - timedelta(days=1)).isoformat()
    d = datetime.fromisoformat(day).date()
    prior_days = {(d - timedelta(days=i)).isoformat() for i in range(1, 8)}
    calls = [c for c in store.list_calls(synthetic=a.source == "synthetic") if c["outcome"] != "rejected"]
    print(summarize([c for c in calls if c["local_date"] == day],
                    [c for c in calls if c["local_date"] in prior_days], day, load_catalog()))
