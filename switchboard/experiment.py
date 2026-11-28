"""Read the A/B test honestly.

Key decision: the denominator. A caller who hangs up after hearing the
variant's opening was *exposed* to that variant, so the hang-up is an outcome
of the test, not noise to filter out. Dropping those calls ("only count
completed conversations") quietly rewards whichever variant drives impatient
callers away. Calls that ended before the opening finished playing are
excluded from both arms equally, because the arms are identical up to then.
"""
from __future__ import annotations

from collections import defaultdict

from .stats import sample_size_per_arm, srm_p_value, two_proportion_test, wilson_ci

OUTCOME_LABELS = {
    "transferred_buyer": "Transferred to buyer",
    "transferred_human": "Transferred to a person",
    "not_qualified": "Not qualified",
    "no_buyer": "No buyer available",
    "declined_transfer": "Declined transfer",
    "info_only": "Info only / out of scope",
    "wrong_number": "Wrong number",
    "caller_request": "Caller asked to end",
    "abusive": "Ended: abusive caller",
    "safety_redirect": "Sent to emergency help (911 / 988)",
    "unsupported_service": "Asked for a service we don't offer",
    "caller_hung_up": "Caller hung up",
    "pre_exposure_hangup": "Hung up during greeting",
    "ended_silence": "Ended: silence",
    "ended_max_duration": "Ended: time limit",
    "error": "Technical error",
}
ABANDON = {"caller_hung_up", "ended_silence"}


def _arm_counts(calls: list[dict]) -> dict:
    by = defaultdict(lambda: defaultdict(int))
    for c in calls:
        if c.get("variant") in ("A", "B"):
            by[c["variant"]]["assigned"] += 1
            by[c["variant"]][c.get("outcome") or "in_progress"] += 1
    return by


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _pts(x: float) -> str:
    return f"{x * 100:.1f} points"


def analyze(calls: list[dict], experiment: dict, alpha: float = 0.05) -> dict:
    calls = [c for c in calls if c.get("variant") in ("A", "B") and c.get("outcome")]
    counts = _arm_counts(calls)
    a, b = counts["A"], counts["B"]

    def exposed(arm):
        return arm["assigned"] - arm["pre_exposure_hangup"]

    def completed(arm):
        return exposed(arm) - sum(arm[o] for o in ABANDON)

    n_a, n_b = exposed(a), exposed(b)
    x_a, x_b = a["transferred_buyer"], b["transferred_buyer"]
    correct = two_proportion_test(x_a, n_a, x_b, n_b)
    naive = two_proportion_test(x_a, completed(a), x_b, completed(b))
    hangup = two_proportion_test(sum(a[o] for o in ABANDON), n_a, sum(b[o] for o in ABANDON), n_b)
    human = two_proportion_test(a["transferred_human"], n_a, b["transferred_human"], n_b)
    srm = srm_p_value(a["assigned"], b["assigned"], experiment.get("split_percent_b", 50) / 100)

    mde = float(experiment.get("minimum_detectable_effect", 0.04))
    base = correct.rate_a if n_a else 0.3
    needed = sample_size_per_arm(base if 0 < base < 1 else 0.3, mde, alpha=alpha)

    def call_it(test, label_a="A", label_b="B"):
        if test.p_value < alpha:
            return label_b if test.diff > 0 else label_a
        return None

    winner, naive_winner = call_it(correct), call_it(naive)
    enough = min(n_a, n_b) >= needed

    if srm < 0.001:
        verdict = ("Stop: the split between arms is off from the planned ratio (sample-ratio mismatch), "
                   "so assignment is broken and these results can't be trusted.")
        decision = "investigate_assignment"
    elif not enough:
        verdict = (f"Keep collecting. Each arm needs about {needed:,} exposed calls to detect a "
                   f"{mde * 100:.0f}-point change; the smaller arm has {min(n_a, n_b):,}.")
        decision = "keep_running"
    elif winner == "A":
        verdict = (f"Keep A. The guided menu (B) converts {_pct(correct.rate_b)} of exposed calls into qualified "
                   f"transfers versus {_pct(correct.rate_a)} for A: {_pts(abs(correct.diff))} worse "
                   f"(95% CI {_pts(-correct.ci_high)} to {_pts(-correct.ci_low)}, p = {correct.p_value:.3f}). "
                   f"It also loses more callers after the greeting ({_pct(hangup.rate_b)} vs {_pct(hangup.rate_a)}).")
        decision = "keep_A"
    elif winner == "B":
        verdict = (f"Ship B. It converts {_pct(correct.rate_b)} of exposed calls versus {_pct(correct.rate_a)} "
                   f"for A: {_pts(correct.diff)} better (95% CI {_pts(correct.ci_low)} to {_pts(correct.ci_high)}, "
                   f"p = {correct.p_value:.3f}).")
        decision = "ship_B"
    else:
        verdict = "No detectable difference at this sample size. Keep A, the current default, and test a bolder change."
        decision = "no_difference"

    trap = None
    naive_leader = "B" if naive.diff > 0 else "A"
    correct_leader = "B" if correct.diff > 0 else "A"
    if n_a and n_b and naive_leader != correct_leader:
        better, worse = naive_leader, correct_leader
        trap = (f"The trap: count only calls that finished the conversation (drop the hang-ups) and {better} "
                f"looks better: {_pct(naive.rate_b if better == 'B' else naive.rate_a)} vs "
                f"{_pct(naive.rate_a if better == 'B' else naive.rate_b)} (p = {naive.p_value:.3f}). That is the "
                f"opposite of the correct read. {better} drives impatient callers away, and the callers who stay "
                f"are the motivated ones, so its 'completed calls' rate rises while it produces fewer transfers "
                f"overall. Those hang-ups heard the variant, so they belong in the denominator.")

    # Daily trend of the primary metric, by arm.
    daily = defaultdict(lambda: {"A": [0, 0], "B": [0, 0]})
    for c in calls:
        if c["outcome"] == "pre_exposure_hangup":
            continue
        cell = daily[c["local_date"]][c["variant"]]
        cell[1] += 1
        cell[0] += c["outcome"] == "transferred_buyer"
    trend = [
        {"date": d, "xa": v["A"][0], "na": v["A"][1], "xb": v["B"][0], "nb": v["B"][1]}
        for d, v in sorted(daily.items())
    ]

    def arm_summary(arm, x, n):
        lo, hi = wilson_ci(x, n)
        return {"assigned": arm["assigned"], "pre_exposure": arm["pre_exposure_hangup"], "exposed": n,
                "transfers": x, "rate": x / n if n else 0, "ci": [lo, hi],
                "abandoned": sum(arm[o] for o in ABANDON), "completed": completed(arm),
                "human": arm["transferred_human"]}

    return {
        "experiment": experiment,
        "arms": {"A": arm_summary(a, x_a, n_a), "B": arm_summary(b, x_b, n_b)},
        "primary": correct.as_dict(),
        "naive": naive.as_dict(),
        "guardrails": {"abandon": hangup.as_dict(), "human_escalation": human.as_dict()},
        "srm_p_value": srm,
        "needed_per_arm": needed,
        "enough_data": enough,
        "winner": winner,
        "naive_winner": naive_winner,
        "decision": decision,
        "verdict": verdict,
        "trap": trap,
        "trend": trend,
    }
