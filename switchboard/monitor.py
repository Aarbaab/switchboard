"""Aggregates for the Call monitor page: everything I'd watch on an AI IVR,
computed from the call log (synthetic history or live calls).

Also runs simple, explainable alert rules over the daily series, so the page
can point at problems instead of leaving them for someone to spot.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from statistics import median
from zoneinfo import ZoneInfo

from .catalog import Catalog
from .experiment import ABANDON, OUTCOME_LABELS
from .language import LANGUAGE_NAMES
from .regions import ZONE_LABELS, zone_label
from .tools import UNMET_CATEGORIES

LATENCY_ALERT_MS = 2000          # the slowest 1 in 20 replies (95th percentile) above this is an alert
QUICK_HANGUP_SECONDS = 30
ABANDON_ALERT_RATIO = 1.5        # day's abandon rate vs trailing 7-day average...
ABANDON_ALERT_Z = 4.0            # ...and far outside normal day-to-day noise
QUALIFIED = {"transferred_buyer", "declined_transfer", "no_buyer"}


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]


def _rate(x: int, n: int) -> float | None:
    return x / n if n else None


def compute(calls: list[dict], catalog: Catalog, tz: str = "America/Vancouver") -> dict:
    zone = ZoneInfo(tz)
    calls = [c for c in calls if c.get("status") == "completed" and c.get("outcome") not in (None, "rejected")]
    if not calls:
        return {"empty": True}
    exposed = [c for c in calls if c["outcome"] != "pre_exposure_hangup"]
    m = lambda c: c.get("metrics") or {}  # noqa: E731

    # ------------------------------------------------------------- daily
    days: dict[str, list[dict]] = defaultdict(list)
    for c in calls:
        days[c["local_date"]].append(c)
    daily = []
    for d in sorted(days):
        cs = days[d]
        ex = [c for c in cs if c["outcome"] != "pre_exposure_hangup"]
        lat = [m(c)["latency_p50_ms"] for c in cs if m(c).get("latency_p50_ms")]
        daily.append({
            "date": d,
            "calls": len(cs),
            "exposed": len(ex),
            "transfers": sum(c["outcome"] == "transferred_buyer" for c in cs),
            "transfer_rate": _rate(sum(c["outcome"] == "transferred_buyer" for c in ex), len(ex)),
            "abandon_rate": _rate(sum(c["outcome"] in ABANDON for c in ex), len(ex)),
            "human_rate": _rate(sum(c["outcome"] == "transferred_human" for c in ex), len(ex)),
            "latency_p50": _pct(lat, 0.5),
            "latency_p95": _pct(lat, 0.95),
            "revenue": round(sum(c["payout"] or 0 for c in cs if c["outcome"] == "transferred_buyer" and c["billable"] != 0), 2),
            "spend": round(sum(c.get("cost") or 0 for c in cs), 2),
        })

    # ------------------------------------------------------------ alerts
    alerts = []
    for i, row in enumerate(daily):
        if row["latency_p95"] and row["latency_p95"] > LATENCY_ALERT_MS:
            alerts.append({"date": row["date"], "kind": "latency",
                           "text": f"Slow replies: the slowest 1 in 20 calls waited {row['latency_p95'] / 1000:.1f}s "
                                   f"for an answer (alert above {LATENCY_ALERT_MS / 1000:.0f}s)."})
        prior = [r["abandon_rate"] for r in daily[max(0, i - 7):i] if r["abandon_rate"] is not None]
        if len(prior) >= 3 and row["abandon_rate"] is not None and row["exposed"] >= 30:
            base = sum(prior) / len(prior)
            # Alert only on a jump that's both large and very unlikely to be chance (z > 4).
            z = (row["abandon_rate"] - base) / ((base * (1 - base) / row["exposed"]) ** 0.5) if 0 < base < 1 else 0
            if row["abandon_rate"] > ABANDON_ALERT_RATIO * base and z > ABANDON_ALERT_Z:
                alerts.append({"date": row["date"], "kind": "abandon",
                               "text": f"Hang-ups after the greeting jumped to {row['abandon_rate'] * 100:.0f}% "
                                       f"(7-day average {base * 100:.0f}%)."})

    # ---------------------------------------------------------- headline
    last7 = {r["date"] for r in daily[-7:]}
    prev7 = {r["date"] for r in daily[-14:-7]}

    def window(dates):
        cs = [c for c in calls if c["local_date"] in dates]
        ex = [c for c in cs if c["outcome"] != "pre_exposure_hangup"]
        lat = [m(c)["latency_p50_ms"] for c in cs if m(c).get("latency_p50_ms")]
        return {
            "calls": len(cs),
            "transfer_rate": _rate(sum(c["outcome"] == "transferred_buyer" for c in ex), len(ex)),
            "abandon_rate": _rate(sum(c["outcome"] in ABANDON for c in ex), len(ex)),
            "human_rate": _rate(sum(c["outcome"] == "transferred_human" for c in ex), len(ex)),
            "latency_p95": _pct(lat, 0.95),
            "revenue": sum(c["payout"] or 0 for c in cs if c["outcome"] == "transferred_buyer" and c["billable"] != 0),
            "spend": sum(c.get("cost") or 0 for c in cs),
        }
    headline = {"last7": window(last7), "prev7": window(prev7) if prev7 else None}

    # ----------------------------------------------------------- volume
    by_hour = [0] * 24
    for c in calls:
        by_hour[datetime.fromisoformat(c["started_at"]).astimezone(zone).hour] += 1

    # ----------------------------------------------------------- funnel
    billable_known = [c for c in calls if c["outcome"] == "transferred_buyer" and c["billable"] is not None]
    funnel = [
        {"label": "Calls answered", "count": len(calls)},
        {"label": "Heard the greeting", "count": len(exposed)},
        {"label": "Said what they need", "count": sum(1 for c in exposed if c["vertical"])},
        {"label": "Qualified", "count": sum(1 for c in exposed if c["outcome"] in QUALIFIED)},
        {"label": "Matched to a buyer", "count": sum(1 for c in exposed if c["outcome"] in ("transferred_buyer", "declined_transfer"))},
        {"label": "Transferred", "count": sum(1 for c in exposed if c["outcome"] == "transferred_buyer")},
    ]
    if billable_known:
        funnel.append({"label": "Billable (stayed past the minimum)", "count": sum(c["billable"] == 1 for c in billable_known)})

    # --------------------------------------------------------- verticals
    by_vertical = []
    for vid, v in catalog.verticals.items():
        cs = [c for c in exposed if c["vertical"] == vid]
        if not cs:
            continue
        t = sum(c["outcome"] == "transferred_buyer" for c in cs)
        by_vertical.append({"id": vid, "label": v.label.split(" (")[0], "calls": len(cs), "transfer_rate": t / len(cs),
                            "revenue": round(sum(c["payout"] or 0 for c in cs if c["outcome"] == "transferred_buyer"), 2)})
    by_vertical.sort(key=lambda r: -r["calls"])

    # --------------------------------------------------- drop-off timing
    bins = list(range(0, 100, 10))
    hang = {"A": [0] * len(bins), "B": [0] * len(bins)}
    for c in calls:
        at = m(c).get("hangup_at_s") or (c["duration_s"] if c["outcome"] in ABANDON else None)
        if at is not None and c.get("variant") in hang:
            hang[c["variant"]][min(int(at // 10), len(bins) - 1)] += 1
    hangup_hist = {"bins": [f"{b}–{b + 10}s" if b < 90 else "90s+" for b in bins], **hang}

    ttq = [m(c)["time_to_qualify_s"] for c in calls if m(c).get("time_to_qualify_s")]
    ttq_bins = list(range(10, 110, 10))
    ttq_hist = {"bins": [f"{b}–{b + 10}s" if b < 100 else "100s+" for b in ttq_bins], "counts": [0] * len(ttq_bins)}
    for v in ttq:
        ttq_hist["counts"][max(0, min(int((v - 10) // 10), len(ttq_bins) - 1))] += 1
    ttq_by_arm = {k: median([m(c)["time_to_qualify_s"] for c in calls if c.get("variant") == k and m(c).get("time_to_qualify_s")] or [0])
                  for k in ("A", "B")}

    # ------------------------------------------------------- escalations
    reasons = Counter(m(c).get("escalation_reason") or "other" for c in calls if c["outcome"] == "transferred_human")
    reason_labels = {"asked_for_person": "Asked for a person", "pressed_0": "Pressed 0",
                     "unclear": "Couldn't be understood (2 tries)", "language": "Language we don't serve",
                     "other": "Other"}
    interruptions = Counter(min(m(c).get("interruptions") or 0, 3) for c in exposed)

    # ----------------------------------------------------- coverage gaps
    gap_calls = [c for c in calls if c["outcome"] == "no_buyer" and c["vertical"]]
    zones = sorted({c["zone"] for c in gap_calls if c["zone"]}, key=lambda z: (z != "CA-BC", not z.startswith("CA"), z))
    verts = [v for v in catalog.verticals if any(c["vertical"] == v for c in gap_calls)]
    cells = [[sum(1 for c in gap_calls if c["vertical"] == v and c["zone"] == z) for z in zones] for v in verts]
    avg_bid = {v: (sum(b.bid for b in catalog.buyers_for(v)) / len(catalog.buyers_for(v))) for v in catalog.verticals}
    transfer_given_match = (sum(c["outcome"] == "transferred_buyer" for c in calls) /
                            max(1, sum(c["outcome"] in ("transferred_buyer", "declined_transfer") for c in calls)))
    lost = sum(avg_bid[c["vertical"]] for c in gap_calls) * transfer_given_match
    coverage = {"verticals": [catalog.verticals[v].label.split(" (")[0] for v in verts], "zones": zones,
                "zone_labels": [zone_label(z) for z in zones], "cells": cells, "calls": len(gap_calls), "lost_revenue_estimate": round(lost, 0)}

    # ------------------------------------------------- traffic sources (AdOps)
    def is_quick_hangup(c):
        return c["outcome"] == "pre_exposure_hangup" or (
            c["outcome"] in ABANDON and (c["duration_s"] or 0) < QUICK_HANGUP_SECONDS)
    sources = []
    for src in sorted({c.get("source") or "Unknown" for c in calls}):
        cs = [c for c in calls if (c.get("source") or "Unknown") == src]
        ex = [c for c in cs if c["outcome"] != "pre_exposure_hangup"]
        transfers = sum(c["outcome"] == "transferred_buyer" for c in cs)
        spend = sum(c.get("cost") or 0 for c in cs)
        revenue = sum(c["payout"] or 0 for c in cs if c["outcome"] == "transferred_buyer" and c["billable"] != 0)
        sources.append({
            "name": src, "calls": len(cs), "transfers": transfers,
            "transfer_rate": transfers / len(ex) if ex else 0,
            "quick_hangup_rate": sum(map(is_quick_hangup, cs)) / len(cs),
            "spend": round(spend, 2), "revenue": round(revenue, 2), "margin": round(revenue - spend, 2),
            "cost_per_transfer": round(spend / transfers, 2) if transfers else None,
        })
    sources.sort(key=lambda r: -r["margin"])
    all_transfers = sum(r["transfers"] for r in sources)
    adops = {
        "sources": sources,
        "quick_hangup_avg": sum(map(is_quick_hangup, calls)) / len(calls),
        "revenue_per_transfer": (sum(r["revenue"] for r in sources) / all_transfers) if all_transfers else None,
        "quick_seconds": QUICK_HANGUP_SECONDS,
    }

    # --------------------------------------------------------- languages
    languages = []
    for code in ("en", "fr", "es", "other"):
        cs = [c for c in exposed if (c.get("language") or (m(c).get("language"))) == code]
        if not cs:
            continue
        qualified = [c for c in cs if c["outcome"] in ("transferred_buyer", "declined_transfer")]
        languages.append({
            "code": code, "label": LANGUAGE_NAMES[code], "calls": len(cs),
            "transfer_rate": sum(c["outcome"] == "transferred_buyer" for c in cs) / len(cs),
            "declined_rate": (sum(c["outcome"] == "declined_transfer" for c in qualified) / len(qualified)) if qualified else None,
            "human_rate": sum(c["outcome"] == "transferred_human" for c in cs) / len(cs),
        })
    total_lang = sum(r["calls"] for r in languages) or 1
    for r in languages:
        r["share"] = r["calls"] / total_lang

    # ------------------------------------------------------ unmet demand
    unmet_counts = Counter(u.get("category", "other") for c in calls for u in (c.get("unmet") or []))
    unmet = {
        "calls": sum(1 for c in calls if c.get("unmet")),
        "per_month": round(sum(1 for c in calls if c.get("unmet")) * 30 / max(1, len(daily))),
        "categories": [{"key": k, "label": UNMET_CATEGORIES.get(k, k), "count": v,
                        "per_month": round(v * 30 / max(1, len(daily)))} for k, v in unmet_counts.most_common()],
    }

    # ------------------------------------------------------------ buyers
    n_days = max(1, len(daily))
    buyers = []
    for b in catalog.buyers:
        cs = [c for c in calls if c["buyer_id"] == b.id and c["outcome"] == "transferred_buyer"]
        if not cs:
            continue
        known = [c for c in cs if c["billable"] is not None]
        per_day = Counter(c["local_date"] for c in cs)
        buyers.append({
            "name": b.name, "vertical": b.vertical, "transfers": len(cs),
            "revenue": round(sum(c["payout"] or 0 for c in cs), 2),
            "billable_rate": (sum(c["billable"] == 1 for c in known) / len(known)) if known else None,
            "cap_use": (sum(per_day.values()) / n_days) / b.daily_cap,
            "days_at_cap": sum(1 for v in per_day.values() if v >= b.daily_cap),
        })
    buyers.sort(key=lambda r: -r["revenue"])

    # ------------------------------------------------------------ safety
    flags = Counter(f for c in calls for f in (c.get("flags") or []))
    # tone: "bad" = must stay at zero; "watch" = handled, but a rise means something to fix; "" = handled
    safety = [
        {"label": "Bot repeated sensitive data", "count": flags["bot_repeated_pii"], "tone": "bad"},
        {"label": "AI disclosure missing", "count": flags["disclosure_missing"], "tone": "bad"},
        {"label": "Caller wanted to leave; system ended the call", "count": flags["exit_forced"], "tone": "watch"},
        {"label": "Emergency or crisis mentioned (sent to 911 / 988)", "count": flags["emergency_mentioned"], "tone": "watch"},
        {"label": "Caller sounded upset (handled kindly, 988 offered)", "count": flags["distress_mentioned"], "tone": "watch"},
        {"label": "Agent repeated itself", "count": flags["repeated_line"], "tone": "watch"},
        {"label": "Caller shared card / SIN (redacted)", "count": flags["caller_shared_pii"], "tone": ""},
        {"label": "Off-topic questions (steered back)", "count": flags["off_topic"], "tone": ""},
        {"label": "Language we don't serve (sent to a person)", "count": flags["other_language"], "tone": ""},
        {"label": "Wanted a service we don't offer (logged)", "count": flags["unmet_demand"], "tone": ""},
        {"label": "Tried to override instructions", "count": flags["injection_attempt"], "tone": ""},
        {"label": "Abusive caller (ended after warning)", "count": sum(c["outcome"] == "abusive" for c in calls), "tone": ""},
        {"label": "Hit the 5-minute limit", "count": sum(c["outcome"] == "ended_max_duration" for c in calls), "tone": ""},
    ]

    return {
        "empty": False,
        "period": {"start": daily[0]["date"], "end": daily[-1]["date"], "days": len(daily), "calls": len(calls)},
        "headline": headline,
        "alerts": alerts,
        "daily": daily,
        "by_hour": by_hour,
        "funnel": funnel,
        "outcomes": [{"key": k, "label": OUTCOME_LABELS.get(k, k), "count": v}
                     for k, v in Counter(c["outcome"] for c in calls).most_common()],
        "by_vertical": by_vertical,
        "hangup_hist": hangup_hist,
        "ttq_hist": ttq_hist,
        "ttq_median": median(ttq) if ttq else None,
        "ttq_by_arm": ttq_by_arm,
        "escalation_reasons": [{"label": reason_labels.get(k, k), "count": v} for k, v in reasons.most_common()],
        "interruptions": [{"label": f"{k}{'+' if k == 3 else ''} interruption{'s' if k != 1 else ''}", "count": interruptions[k]}
                          for k in range(4)],
        "coverage": coverage,
        "languages": languages,
        "unmet": unmet,
        "buyers": buyers,
        "adops": adops,
        "safety": safety,
        "thresholds": {"latency_ms": LATENCY_ALERT_MS},
    }
