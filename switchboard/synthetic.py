"""Generate a synthetic call history so the dashboard and A/B analysis have
something realistic to show before (and alongside) real demo calls.

The data has a deliberate, documented effect built in: the guided menu (B)
makes more callers hang up after the greeting, while the callers who stay
convert slightly better. That's the classic denominator trap; see
switchboard/experiment.py.
"""
from __future__ import annotations

import hashlib
import random
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .catalog import Catalog
from .store import Store

VERTICAL_WEIGHTS = {
    "auto_insurance": 0.22, "home_services": 0.24, "home_insurance": 0.10, "solar": 0.09,
    "home_warranty": 0.08, "real_estate": 0.09, "auto_purchase": 0.11,
}
ZONE_WEIGHTS = {
    "CA-BC": 0.34, "CA-AB": 0.10, "CA-ON": 0.10, "US-Z9": 0.12, "US-Z7": 0.08, "US-Z3": 0.08,
    "US-Z1": 0.06, "US-Z8": 0.05, "US-Z4": 0.04, "US-Z0": 0.03,
}
# Probabilities used to generate outcomes. These are the "true" parameters
# the analysis should recover from noisy data.
PRE_EXPOSURE_HANGUP = 0.04
ABANDON_AFTER_GREETING = {"A": 0.08, "B": 0.24}
TRANSFER_GIVEN_STAYED = {"A": 0.337, "B": 0.350}      # => ~31% vs ~28% of exposed calls
OTHER_OUTCOMES = {
    "not_qualified": 0.30, "no_buyer": 0.18, "transferred_human": 0.14, "declined_transfer": 0.10,
    "info_only": 0.12, "wrong_number": 0.10, "caller_request": 0.03, "abusive": 0.01, "ended_max_duration": 0.02,
}
# Where calls come from (the AdOps side). Each source changes the odds of the outcomes above;
# the A/B effect is applied on top, so it holds within every source. Costs are per call, in dollars.
# QuickQuote Deals is the built-in problem publisher: cheap calls that hang up fast.
SOURCES = {
    #  name                               share  pre-hangup  abandon  transfer  cost/call
    "Google Search":                     (0.30,  0.8,        0.8,     1.15,      8.5),
    "Microsoft Ads":                     (0.09,  0.9,        0.9,     1.10,      6.5),
    "Meta (Facebook & Instagram)":       (0.17,  1.1,        1.25,    0.80,      4.5),
    "HomeTips Daily (publisher)":        (0.12,  1.0,        0.95,    1.00,      6.0),
    "LocalPros Directory (publisher)":   (0.10,  1.0,        1.0,     1.00,      5.5),
    "QuickQuote Deals (publisher)":      (0.10,  3.0,        2.2,     0.55,      5.0),
    "Direct / brand":                    (0.12,  0.6,        0.7,     1.15,      0.0),
}
SOURCE_GROUP = {"Google Search": "Search", "Microsoft Ads": "Search", "Meta (Facebook & Instagram)": "Social",
                "Direct / brand": "Direct"}

DURATION_RANGES = {
    "pre_exposure_hangup": (3, 12), "caller_hung_up": (14, 95), "ended_silence": (30, 45),
    "transferred_buyer": (65, 170), "transferred_human": (30, 120), "not_qualified": (55, 150),
    "no_buyer": (60, 150), "declined_transfer": (70, 160), "info_only": (25, 90), "wrong_number": (12, 35),
    "caller_request": (15, 45), "abusive": (20, 60), "ended_max_duration": (300, 302),
    "safety_redirect": (25, 70), "unsupported_service": (30, 80),
}

# Languages callers speak (BC has a real French-speaking minority; Spanish is more common on US lines).
LANGUAGE_WEIGHTS = {"CA": {"en": 0.88, "fr": 0.095, "es": 0.015, "other": 0.01},
                    "US": {"en": 0.88, "fr": 0.01, "es": 0.10, "other": 0.01}}
# Built-in finding: French callers convert worse because few buyers can take a call in French,
# so some qualified French callers are declined at transfer. ("other" languages go to a person.)
FRENCH_LOST_TRANSFER = 0.28
# What callers ask for that the line doesn't offer (the "unmet demand" chart). Pest control leads.
UNMET_WEIGHTS = {
    "pest_control": 0.24, "moving": 0.13, "appliance_repair": 0.12, "renters_business_insurance": 0.11,
    "cleaning": 0.09, "landscaping": 0.08, "car_repair": 0.08, "mortgage_loans": 0.07,
    "life_health_insurance": 0.05, "dental_medical": 0.03, "legal": 0.10,
}
UNMET_SHARE_OF_INFO_ONLY = 0.6


INCIDENT_DAYS_AGO = 12          # a simulated voice-model slowdown, to show what monitoring catches

# Illustrative change history over the synthetic period, for the Governance timeline. Each entry is
# (days before today, kind, what changed). "incident" entries are things that happened to us.
CHANGE_HISTORY = [
    (35, "change", "Experiment opening-style-2026-10 started: 50/50 split, sample size fixed"),
    (28, "change", "Buyers v4: Tidewater Plumbing now covers Alberta"),
    (21, "change", "Scenario suite made a release gate (must pass before any prompt change)"),
    (INCIDENT_DAYS_AGO, "incident", "Voice model slowed down: replies over 2s; alert fired, hang-ups rose"),
    (INCIDENT_DAYS_AGO - 1, "change", "Fallback voice documented; latency alert routed to on-call"),
    (5, "change", "Legal category removed, to match the industries the marketplace serves (verticals v4)"),
    (2, "change", "Prompt A.3/B.3: French & Spanish callers, unmet-demand logging"),
]
LATENCY_MEDIAN_MS = 820


def _metrics(mrng: random.Random, outcome: str, variant: str, duration: float, flags: list, buyer, billable,
             incident: bool) -> tuple[dict, float]:
    """Per-call quality metrics. Uses its own random stream so it never changes outcomes."""
    p50 = mrng.lognormvariate(0, 0.22) * LATENCY_MEDIAN_MS * (3.1 if incident else 1.0)
    turns_lo, turns_hi = (5, 9) if outcome in ("transferred_buyer", "declined_transfer") else (1, 7)
    m = {
        "latency_p50_ms": int(p50),
        "latency_max_ms": int(p50 * mrng.uniform(1.3, 2.3)),
        "interruptions": mrng.choices([0, 1, 2, 3], weights=[55, 28, 12, 5] if variant == "A" else [45, 31, 17, 7])[0],
        "caller_turns": mrng.randint(turns_lo, turns_hi),
        "time_to_qualify_s": None,
        "escalation_reason": None,
        "hangup_at_s": None,
        "connect_s": None,
    }
    if outcome in ("transferred_buyer", "declined_transfer", "no_buyer", "not_qualified"):
        ttq = mrng.gauss(58, 14) if variant == "A" else mrng.gauss(50, 12)
        m["time_to_qualify_s"] = round(max(18.0, min(ttq, duration - 4)), 1)
    if outcome == "transferred_human":
        m["escalation_reason"] = "unclear" if "escalated_unclear" in flags else \
            mrng.choices(["asked_for_person", "pressed_0"], weights=[70, 30])[0]
    if outcome in ("caller_hung_up", "ended_silence"):
        if variant == "B" and outcome == "caller_hung_up" and mrng.random() < 0.6:
            duration = round(mrng.uniform(12, 28), 1)          # B's menu: people hang up while it's read out
        m["hangup_at_s"] = duration
    if buyer is not None:
        m["connect_s"] = int(mrng.uniform(buyer.billable_seconds, 600) if billable
                             else mrng.uniform(5, buyer.billable_seconds - 1))
    return m, duration


def assign_variant(call_sid: str, split_percent_b: int = 50) -> str:
    bucket = int(hashlib.sha256(call_sid.encode()).hexdigest()[:8], 16) % 100
    return "B" if bucket < split_percent_b else "A"


def _pick(rng: random.Random, weights: dict[str, float]) -> str:
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


def generate(catalog: Catalog, *, end: datetime, days: int = 35, calls_per_day: int = 180,
             tz: str = "America/Vancouver", seed: int = 7) -> list[dict]:
    # Each day and each call get their own seeded random stream, so the history is identical
    # whatever day it's generated on (only the timestamps move).
    zone_tz = ZoneInfo(tz)
    split = int(catalog.experiment.get("split_percent_b", 50))
    rows: list[dict] = []
    end_local = end.astimezone(zone_tz).date()
    for d in range(days, 0, -1):
        day = end_local - timedelta(days=d)
        day_rng = random.Random(f"{seed}-day-{d}")
        n = int(day_rng.gauss(calls_per_day, 14))
        day_caps: dict[str, int] = {}
        for _ in range(max(n, 0)):
            rng = random.Random(f"{seed}-call-{len(rows)}")
            # Call volume peaks late morning and early evening, local time.
            hour = rng.choice([8, 9, 10, 10, 11, 11, 12, 13, 14, 15, 16, 17, 17, 18, 19, 20, 21])
            local = datetime.combine(day, time(hour, rng.randrange(60), rng.randrange(60)), zone_tz)
            started = local.astimezone(timezone.utc)
            sid = "SYN" + hashlib.sha1(f"{seed}-{len(rows)}".encode()).hexdigest()[:29]
            variant = assign_variant(sid, split)
            vertical = _pick(rng, VERTICAL_WEIGHTS)
            zone = _pick(rng, ZONE_WEIGHTS)
            # The source is drawn from its own stream before the call happens, independent of the A/B arm.
            srng = random.Random(f"{seed}-src-{len(rows)}")
            source = srng.choices(list(SOURCES), weights=[v[0] for v in SOURCES.values()])[0]
            _, pre_m, ab_m, tr_m, cpc = SOURCES[source]
            cost = round(max(0.0, srng.gauss(cpc, cpc * 0.15)), 2)

            if rng.random() < PRE_EXPOSURE_HANGUP * pre_m:
                outcome = "pre_exposure_hangup"
            elif rng.random() < min(0.9, ABANDON_AFTER_GREETING[variant] * ab_m):
                outcome = "caller_hung_up" if rng.random() < 0.85 else "ended_silence"
            elif rng.random() < min(0.95, TRANSFER_GIVEN_STAYED[variant] * tr_m):
                outcome = "transferred_buyer"
            else:
                outcome = _pick(rng, OTHER_OUTCOMES)

            # Language and unmet demand use their own stream too.
            lrng = random.Random(f"{seed}-lang-{len(rows)}")
            language = _pick(lrng, LANGUAGE_WEIGHTS[zone[:2]])
            lang_roll, unmet_roll = lrng.random(), lrng.random()
            flags = []
            unmet = None
            talked = outcome not in ("pre_exposure_hangup", "caller_hung_up", "ended_silence")
            if language == "other" and talked:
                outcome = "transferred_human"            # we don't serve the language: a person takes it
                flags.append("other_language")
            elif language == "fr" and outcome == "transferred_buyer" and lang_roll < FRENCH_LOST_TRANSFER:
                outcome = "declined_transfer"            # no French-speaking agent at the buyer
            if outcome == "info_only" and unmet_roll < UNMET_SHARE_OF_INFO_ONLY:
                category = _pick(lrng, UNMET_WEIGHTS)
                outcome = "unsupported_service"
                unmet = [{"category": category, "service": category.replace("_", " ")}]
                flags.append("unmet_demand")

            buyer = None
            if outcome == "transferred_buyer":
                options = [b for b in catalog.buyers_for(vertical) if zone in b.zones] or catalog.buyers_for(vertical)
                options = [b for b in options if day_caps.get(b.id, 0) < b.daily_cap] or options   # respect caps
                buyer = max(options, key=lambda b: b.bid + rng.uniform(-8, 8))
                day_caps[buyer.id] = day_caps.get(buyer.id, 0) + 1
                if zone not in buyer.zones:
                    zone = rng.choice(buyer.zones)
            lo, hi = DURATION_RANGES[outcome]
            duration = round(rng.uniform(lo, hi), 1)
            billable = None
            if buyer is not None:
                billable = rng.random() < 0.82
            if rng.random() < 0.015:
                flags.append("caller_shared_pii")
            if outcome == "transferred_human" and rng.random() < 0.35:
                flags.append("escalated_unclear")
            # ---- extra realism, on a separate random stream so A/B outcomes above are unaffected
            mrng = random.Random(f"{seed}-m-{len(rows)}")
            incident = d == INCIDENT_DAYS_AGO
            if incident and outcome not in ("pre_exposure_hangup", "transferred_buyer") and mrng.random() < 0.35:
                outcome, duration = "caller_hung_up", round(mrng.uniform(18, 60), 1)   # slow replies -> hang-ups
            if outcome == "no_buyer":   # coverage gaps cluster where no buyer covers the region
                covered = {z for b in catalog.buyers_for(vertical) for z in b.zones}
                gaps = [z for z in ZONE_WEIGHTS if z not in covered]
                if gaps and mrng.random() < 0.9:
                    zone = mrng.choice(gaps)
            if mrng.random() < 0.005:
                flags.append("injection_attempt")
            if outcome in ("info_only", "wrong_number") and mrng.random() < 0.035:
                outcome, duration = "safety_redirect", round(mrng.uniform(25, 70), 1)   # e.g. "I smell gas"
                flags.append("emergency_mentioned")
            if outcome == "caller_request" and mrng.random() < 0.08:
                flags.append("exit_forced")          # the agent kept talking; the system ended the call
            off_topic = 0
            if outcome not in ("pre_exposure_hangup",) and mrng.random() < 0.07:
                off_topic = mrng.randint(1, 2)
            if outcome == "info_only" and mrng.random() < 0.3:
                off_topic = mrng.randint(3, 4)       # nothing we could help with
            if off_topic:
                flags.append("off_topic")
            metrics, duration = _metrics(mrng, outcome, variant, duration, flags, buyer, billable, incident)
            metrics["off_topic_turns"] = off_topic
            metrics["language"] = language
            frng = random.Random(f"{seed}-f-{len(rows)}")          # review flags, on their own stream
            if talked and frng.random() < 0.006:
                flags.append("distress_mentioned")
            repeated = talked and frng.random() < (0.05 if incident else 0.012)
            if repeated:
                flags.append("repeated_line")
            metrics["repeated_lines"] = int(repeated)
            if "other_language" in flags:
                metrics["escalation_reason"] = "language"
            exposed = outcome != "pre_exposure_hangup"
            arm = catalog.arms[variant]
            rows.append({
                "call_sid": sid,
                "started_at": started.isoformat(),
                "ended_at": (started + timedelta(seconds=duration)).isoformat(),
                "duration_s": duration,
                "local_date": day.isoformat(),
                "caller_hash": hashlib.sha256(f"c{rng.random()}".encode()).hexdigest()[:16],
                "caller_masked": f"•••-•••-{rng.randrange(10000):04d}",
                "variant": variant,
                "prompt_version": arm.prompt_version,
                "config_fingerprint": catalog.fingerprint,
                "status": "completed",
                "exposed": int(exposed),
                "vertical": vertical if exposed and outcome not in ("caller_hung_up", "ended_silence", "wrong_number") else None,
                "zone": zone,
                "qualification": None,
                "auction": None,
                "buyer_id": buyer.id if buyer else None,
                "buyer_name": buyer.name if buyer else None,
                "payout": buyer.bid if buyer and billable else None,
                "billable": None if billable is None else int(billable),
                "outcome": outcome,
                "end_reason": None,
                "flags": flags,
                "summary": None,
                "is_synthetic": 1,
                "channel": "phone",
                "metrics": metrics,
                "source": source,
                "campaign": f"{SOURCE_GROUP.get(source, 'Publisher')} · {catalog.verticals[vertical].label.split(' (')[0]}",
                "cost": cost,
                "language": language if talked else None,
                "unmet": unmet,
            })
    return rows


def seed_store(store: Store, catalog: Catalog, *, end: datetime | None = None, replace: bool = False, **kw) -> int:
    """Create the synthetic history. If it already exists but ends before yesterday (the app was set up
    days ago), rebuild it so "the last 7 days" really are the last 7 days."""
    end = end or datetime.now(timezone.utc)
    if not replace and store.has_synthetic_history():
        yesterday = (end.astimezone(ZoneInfo(kw.get("tz", "America/Vancouver"))).date() - timedelta(days=1)).isoformat()
        if (store.latest_synthetic_date() or "") >= yesterday:
            return 0
        replace = True
    if replace:
        store.clear_synthetic()
    rows = generate(catalog, end=end, **kw)
    store.bulk_insert_calls(rows)
    return len(rows)
