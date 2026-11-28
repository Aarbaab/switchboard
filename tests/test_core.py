"""Deterministic core: regions, validation, disqualification, auction, PII, guardrails, stats."""
from conftest import WEEKDAY_MORNING, WEEKDAY_NIGHT

from switchboard.engine import check_disqualify, is_open, run_auction, validate
from switchboard.guardrails import CallGuard, GuardAction, GuardConfig
from switchboard.pii import mask_phone, redact
from switchboard.regions import parse_location
from switchboard.stats import sample_size_per_arm, srm_p_value, two_proportion_test, wilson_ci


# ------------------------------------------------------------------ regions
def test_canadian_postal_codes():
    r = parse_location("v8w 2y2")
    assert r.zone == "CA-BC" and r.code == "V8W 2Y2"
    assert parse_location("V8W").zone == "CA-BC"          # first three characters is enough
    assert parse_location("M5V-3L9").zone == "CA-ON"


def test_us_zip_codes():
    assert parse_location("90210").zone == "US-Z9"
    assert parse_location("10001-1234").zone == "US-Z1"
    assert parse_location("9O21O").zone == "US-Z9"         # speech-to-text "O" for zero


def test_invalid_locations():
    for bad in ["", None, "hello", "1234", "D1A 1A1", "W8W 2Y2"]:
        assert parse_location(bad) is None


# --------------------------------------------------------------- validation
def test_validation_reports_missing_and_invalid(catalog):
    v = validate(catalog.verticals["solar"], "V8W 2Y2",
                 {"homeowner": "yes", "monthly_electric_bill": "about $180", "roof_shade": "lots"})
    assert not v.ok
    assert v.normalized["homeowner"] is True
    assert v.normalized["monthly_electric_bill"] == 180
    assert "roof_shade" in v.invalid


def test_validation_aliases(catalog):
    v = validate(catalog.verticals["home_services"], "V8W2Y2",
                 {"service": "furnace", "homeowner": True, "timeline": "within 2 weeks"})
    assert v.ok, v.invalid
    assert v.normalized == {"service": "hvac", "homeowner": True, "timeline": "within_2_weeks"}


def test_missing_location(catalog):
    v = validate(catalog.verticals["home_warranty"], None, {"homeowner": True, "home_age_years": 10})
    assert v.missing == ["location"]


def test_disqualify_rules(catalog):
    solar = catalog.verticals["solar"]
    assert check_disqualify(solar, {"homeowner": False, "monthly_electric_bill": 200, "roof_shade": "none"})
    assert check_disqualify(solar, {"homeowner": True, "monthly_electric_bill": 200, "roof_shade": "heavy"})
    assert check_disqualify(solar, {"homeowner": True, "monthly_electric_bill": 200, "roof_shade": "some"}) is None
    warranty = catalog.verticals["home_warranty"]
    assert check_disqualify(warranty, {"homeowner": False, "home_age_years": 10})


# ------------------------------------------------------------------ auction
def _auction(catalog, vertical, loc, answers, now=WEEKDAY_MORNING, **kw):
    return run_auction(catalog, vertical, parse_location(loc), answers, now, **kw)


def test_highest_eligible_bid_wins(catalog):
    res = _auction(catalog, "auto_insurance", "V8W 2Y2",
                   {"currently_insured": True, "vehicle_count": 2, "recent_incident": False})
    assert res.winner.buyer_id == "coastline-auto"           # $41 beats Pacific Shield's $34


def test_buyer_filters_exclude(catalog):
    res = _auction(catalog, "auto_insurance", "V8W 2Y2",
                   {"currently_insured": True, "vehicle_count": 2, "recent_incident": True})
    assert res.winner.buyer_id == "pacific-shield-auto"
    excluded = {c.buyer_id: c.reason for c in res.candidates if not c.eligible}
    assert "requires recent_incident=False" in excluded["coastline-auto"]


def test_every_buyer_gets_a_recorded_reason(catalog):
    res = _auction(catalog, "home_services", "V8W 2Y2",
                   {"service": "roofing", "homeowner": True, "timeline": "within_2_weeks"})
    assert res.winner.buyer_id == "summit-ridge-roofing"
    assert len(res.candidates) == len(catalog.buyers_for("home_services"))
    assert all(c.reason for c in res.candidates)


def test_daily_cap_and_duplicates(catalog):
    answers = {"service": "roofing", "homeowner": True, "timeline": "within_2_weeks"}
    capped = _auction(catalog, "home_services", "V8W 2Y2", answers, transfers_today={"summit-ridge-roofing": 10})
    assert capped.winner.buyer_id == "cascade-home-pros"
    dup = _auction(catalog, "home_services", "V8W 2Y2", answers, duplicate_buyers={"summit-ridge-roofing"})
    assert dup.winner.buyer_id == "cascade-home-pros"


def test_hours(catalog):
    roofer = catalog.buyer("summit-ridge-roofing")
    assert is_open(roofer, WEEKDAY_MORNING)
    assert not is_open(roofer, WEEKDAY_NIGHT)
    night = _auction(catalog, "home_services", "V8W 2Y2",
                     {"service": "roofing", "homeowner": True, "timeline": "emergency"}, now=WEEKDAY_NIGHT)
    assert night.winner is None                       # no 24/7 roofer in BC: honest "no buyer"
    hvac = _auction(catalog, "home_services", "V8W 2Y2",
                    {"service": "hvac", "homeowner": False, "timeline": "emergency"}, now=WEEKDAY_NIGHT)
    assert hvac.winner.buyer_id == "island-comfort-hvac"


def test_real_estate_has_no_ontario_buyer(catalog):
    res = _auction(catalog, "real_estate", "M5V 2T6", {"intent": "buying", "timeline": "within_3_months"})
    assert res.winner is None
    bc = _auction(catalog, "real_estate", "V8W 2Y2", {"intent": "buying", "timeline": "within_3_months"})
    assert bc.winner.buyer_id == "northline-realty"


def test_only_the_marketplace_industries(catalog):
    """Automotive, real estate, insurance, home services, solar and home warranty; no legal."""
    groups = {v.group for v in catalog.verticals.values()}
    assert "Legal" not in groups and not any(b.vertical == "legal" for b in catalog.buyers)


def test_every_vertical_has_a_bc_buyer_in_business_hours(catalog):
    """Demo callers often use a Victoria postal code; make sure they can reach a match in the day."""
    for vid in catalog.verticals:
        zones = {z for b in catalog.buyers_for(vid) for z in b.zones}
        assert "CA-BC" in zones, vid


# ---------------------------------------------------------------------- PII
def test_redacts_card_numbers_and_sin():
    text, found = redact("my card is 4111 1111 1111 1111 and SIN 046 454 286")
    assert "4111" not in text and "046" not in text
    assert found == ["card_number", "sin"]


def test_redacts_spoken_digits_and_ssn():
    text, found = redact("it's four one one one one one one one one one one one one one one one ok")
    assert "[CARD_NUMBER]" in text
    text, found = redact("ssn 123-45-6789")
    assert found == ["ssn"]


def test_leaves_zip_and_prices_alone():
    text, found = redact("ZIP 90210, bill is $180, postal V8W 2Y2, 2 cars")
    assert found == [] and text == "ZIP 90210, bill is $180, postal V8W 2Y2, 2 cars"


def test_mask_phone():
    assert mask_phone("+12505550199") == "•••-•••-0199"


# --------------------------------------------------------------- guardrails
def _guard(**kw):
    return CallGuard(GuardConfig(**kw), started_at=0.0)


def test_silence_reprompts_then_ends():
    g = _guard(silence_reprompt_seconds=8, max_silence_reprompts=2)
    g.on_bot_finished_speaking(2)
    assert g.tick(9) == []
    assert g.tick(10) == [GuardAction.REPROMPT]
    g.on_response_requested(10); g.on_bot_started_speaking(10.5); g.on_bot_finished_speaking(12)
    assert g.tick(20) == [GuardAction.REPROMPT]
    g.on_response_requested(20); g.on_bot_started_speaking(20.5); g.on_bot_finished_speaking(22)
    assert g.tick(30) == [GuardAction.END_SILENCE]
    assert g.tick(400) == []                           # nothing fires after a terminal action


def test_caller_speech_resets_silence():
    g = _guard(silence_reprompt_seconds=8)
    g.on_bot_finished_speaking(0)
    assert g.tick(8) == [GuardAction.REPROMPT]
    g.on_bot_finished_speaking(10)
    g.on_caller_speech_started(12)
    assert g.tick(30) == []                           # caller is talking: no re-prompt
    assert g.reprompts == 0


def test_no_silence_timer_while_bot_talks():
    g = _guard(silence_reprompt_seconds=8)
    g.on_bot_started_speaking(0)
    assert g.tick(60) == []


def test_wrap_up_then_hard_stop():
    g = _guard(max_call_seconds=300, wrapup_at_seconds=270)
    g.on_bot_started_speaking(0)
    assert g.tick(271) == [GuardAction.WRAP_UP]
    assert g.tick(280) == []
    assert g.tick(300) == [GuardAction.HARD_STOP]


# -------------------------------------------------------------------- stats
def test_two_proportion_test_known_values():
    t = two_proportion_test(200, 1000, 240, 1000)
    assert abs(t.diff - 0.04) < 1e-9
    assert abs(t.z - 2.1592) < 1e-3                   # pooled p=0.22, SE=0.01853
    assert 0.029 < t.p_value < 0.031


def test_wilson_and_srm_and_sample_size():
    lo, hi = wilson_ci(30, 100)
    assert 0.21 < lo < 0.22 and 0.39 < hi < 0.40
    assert srm_p_value(5000, 5000) == 1.0
    assert srm_p_value(5000, 5400) < 0.001
    n = sample_size_per_arm(0.30, 0.04)
    assert n == 2134                                  # 30% -> 34%, alpha 0.05, power 0.8


# ----------------------------------------------------------- synthetic data
def test_synthetic_history_is_stable_and_shows_the_trap(catalog):
    from datetime import datetime, timedelta, timezone

    from switchboard.experiment import analyze
    from switchboard.synthetic import generate

    end = datetime(2026, 10, 22, tzinfo=timezone.utc)
    a = analyze(generate(catalog, end=end), catalog.experiment)
    b = analyze(generate(catalog, end=end + timedelta(days=17)), catalog.experiment)
    assert a["primary"] == b["primary"]                 # same result whatever day it's generated
    assert a["decision"] == "keep_A" and a["srm_p_value"] > 0.05
    assert a["naive"]["diff"] > 0 > a["primary"]["diff"]  # naive read flips the sign


def test_monitor_aggregates_find_the_incident_and_gaps(catalog):
    from datetime import datetime, timezone

    from switchboard.monitor import compute
    from switchboard.synthetic import INCIDENT_DAYS_AGO, generate

    rows = generate(catalog, end=datetime(2026, 10, 22, tzinfo=timezone.utc))
    m = compute(rows, catalog)
    # 2026-10-22 00:00 UTC is still Oct 21 in Victoria, so the incident lands 12 days before that.
    incident_day = "2026-10-%02d" % (21 - INCIDENT_DAYS_AGO)
    assert {a["kind"] for a in m["alerts"]} == {"latency", "abandon"}       # no false alarms on other days
    assert all(a["date"] == incident_day for a in m["alerts"])
    counts = [s["count"] for s in m["funnel"]]
    assert counts == sorted(counts, reverse=True)                          # a funnel only narrows
    realty = m["coverage"]["verticals"].index("Real estate agent match")
    assert m["coverage"]["cells"][realty][m["coverage"]["zones"].index("CA-ON")] > 0  # no Ontario realtor
    assert sum(m["hangup_hist"]["B"][1:3]) > 3 * sum(m["hangup_hist"]["A"][1:3])     # B loses people early
    assert all(b["days_at_cap"] == 0 or b["cap_use"] <= 1 for b in m["buyers"])
    assert next(s for s in m["safety"] if s["label"] == "Bot repeated sensitive data")["count"] == 0
