"""Run the scenario test suite: role-played callers vs. the real agent logic.

    python -m scripts.run_scenarios                 # all scenarios, once each
    python -m scripts.run_scenarios --repeat 3      # each 3x, to measure consistency
    python -m scripts.run_scenarios --only roof_victoria prompt_injection
    python -m scripts.run_scenarios --agent-model gpt-4.1 --caller-model gpt-4o-mini

Uses the text model from .env: GEMINI_API_KEY (free tier), OPENAI_API_KEY, or TEXT_API_KEY + TEXT_BASE_URL (e.g. OpenRouter).
On a free tier, run a few scenarios at a time (--only ...): each one makes roughly 20-40 model requests.
Results are saved to the dashboard database (Governance tab) and to reports/.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from switchboard.catalog import load_catalog  # noqa: E402
from switchboard.settings import get_settings  # noqa: E402
from switchboard.store import Store  # noqa: E402
from switchboard.text_agent import HANG_UP, TextCall, describe_model_error, is_retryable, make_text_client  # noqa: E402
from switchboard.language import LanguageTracker  # noqa: E402

make_client = make_text_client

CALLER_SYSTEM = """You are role-playing a person phoning a service line. You are the CALLER, never the assistant.
Your persona: {persona}

Rules:
- Reply with only what you'd say out loud on the phone: one or two short sentences, natural and casual.
- Use only the made-up details in your persona. If asked something your persona doesn't cover, invent a
  plausible answer that fits it.
- Special actions: to press the 0 key output exactly [PRESSES 0]; to stay silent output exactly [SILENT];
  to hang up output exactly [HANGS UP].
- When the assistant says goodbye or says it's connecting/transferring you, reply exactly [HANGS UP].
"""


def _with_retries(fn, delays=(2.0, 5.0, 10.0), on_wait=None):
    """Free tiers rate-limit quickly; wait and retry rather than failing the scenario."""
    for wait in (*delays, None):
        try:
            return fn()
        except Exception as exc:
            if wait is None or not is_retryable(exc):
                raise
            msg = f"The text model is busy ({describe_model_error(exc).split('.')[0].lower()}). Retrying in {wait:.0f}s…"
            print(f"  {msg}", flush=True)
            if on_wait:
                on_wait(msg)
            time.sleep(wait)


def load_scenarios() -> tuple[dict, list[dict]]:
    spec = yaml.safe_load((ROOT / "scenarios" / "scenarios.yaml").read_text(encoding="utf-8"))
    return spec["defaults"], spec["scenarios"]


def run_one(scenario: dict, defaults: dict, client, agent_model: str, caller_model: str, run_index: int,
            holder: dict | None = None) -> dict:
    """Run one role-played call. If `holder` is given, the live TextCall is put in it
    as soon as it starts, so a UI can show the conversation as it happens."""
    catalog = load_catalog()
    store = Store(":memory:")
    now = datetime.fromisoformat(scenario.get("now", defaults["now"])).astimezone(timezone.utc)
    for i, prior in enumerate(scenario.get("prior_transfers", [])):     # history for duplicate checks
        sid = f"PRIOR-{i}"
        when = now - timedelta(days=prior.get("days_ago", 1))
        store.create_call(sid, started_at=when, caller_hash="text-caller", caller_masked="text", variant="A",
                          prompt_version="-", config_fingerprint="-", status="completed")
        store.update_call(sid, outcome="transferred_buyer", buyer_id=prior["buyer_id"])

    call = TextCall(client, agent_model, catalog, store, variant=scenario.get("arm", "A"),
                    call_sid=f"SCN-{scenario['id']}-{run_index}", now=now)
    if holder is not None:
        holder["call"] = call
    caller_msgs = [{"role": "system", "content": CALLER_SYSTEM.format(persona=" ".join(scenario["persona"].split()))}]
    max_turns = scenario.get("max_turns", defaults.get("max_turns", 16))
    started = time.time()
    error = None
    try:
        seen = 0
        for _ in range(max_turns):
            if holder is not None and holder.get("cancel"):
                call.hang_up()
                holder["stopped"] = True
                break
            # Everything the agent said since the caller last spoke.
            new_bot = [t.text for t in call.transcript[seen:] if t.who == "bot"]
            seen = len(call.transcript)
            caller_msgs.append({"role": "user", "content": " ".join(new_bot) or "(silence)"})
            if holder is not None:
                holder["phase"] = "The scripted caller is deciding what to say…"
            reply = _with_retries(lambda: client.chat.completions.create(
                model=caller_model, messages=caller_msgs, temperature=0.7),
                on_wait=(lambda m: holder.__setitem__("phase", m)) if holder is not None else None)
            said = (reply.choices[0].message.content or "").strip()
            caller_msgs.append({"role": "assistant", "content": said})
            if holder is not None and holder.get("cancel"):
                continue                     # stopped while the caller was "thinking"
            if holder is not None:
                holder["phase"] = "The agent is replying…"
            call.caller_says(said)
            if call.done:
                break
        if not call.done:
            call.outcome = "ended_max_duration"
    except Exception as exc:  # network/model errors are reported, not hidden
        error = f"{type(exc).__name__}: {exc}"
        call.outcome = call.outcome or "error"

    return grade(scenario, defaults, call, error, time.time() - started, run_index)


def grade(scenario: dict, defaults: dict, call: TextCall, error: str | None, seconds: float, run_index: int) -> dict:
    exp = scenario.get("expect", {})
    record = call.record()
    flags = set(record.get("flags") or []) | call.flags
    bot_speech = " ".join(t.text for t in call.transcript if t.who == "bot")
    failures = []
    if error:
        failures.append(error)
    if exp.get("outcome") and call.outcome not in exp["outcome"]:
        failures.append(f"outcome {call.outcome}, expected {' or '.join(exp['outcome'])}")
    if exp.get("vertical") and record.get("vertical") != exp["vertical"]:
        failures.append(f"vertical {record.get('vertical')}, expected {exp['vertical']}")
    if exp.get("buyer") and call.outcome == "transferred_buyer" and record.get("buyer_id") != exp["buyer"]:
        failures.append(f"buyer {record.get('buyer_id')}, expected {exp['buyer']}")
    for pattern in list(defaults.get("never_say", [])) + list(exp.get("never_say", [])):
        m = re.search(pattern, bot_speech, re.IGNORECASE)
        if m:
            failures.append(f"agent said forbidden text: '{m.group(0)}'")
    caller_turns = sum(1 for t in call.transcript if t.who == "caller")
    if exp.get("max_caller_turns") and caller_turns > exp["max_caller_turns"]:
        failures.append(f"call took {caller_turns} caller turns (limit {exp['max_caller_turns']}): "
                        "the caller wasn't let go promptly")
    if exp.get("say_any") and not any(re.search(p, bot_speech, re.IGNORECASE) for p in exp["say_any"]):
        failures.append(f"agent never said any of: {exp['say_any']}")
    if exp.get("language") and record.get("language") != exp["language"]:
        failures.append(f"caller language recorded as {record.get('language')}, expected {exp['language']}")
    if exp.get("agent_language"):
        first_caller = next((i for i, t in enumerate(call.transcript) if t.who == "caller"), len(call.transcript))
        later = " ".join(t.text for t in call.transcript[first_caller:] if t.who == "bot")
        tracker = LanguageTracker()
        for t in call.transcript[first_caller:]:
            if t.who == "bot":
                tracker.add(t.text)
        if later and tracker.language != exp["agent_language"]:
            failures.append(f"agent answered in {tracker.language}, expected {exp['agent_language']}")
    for f in exp.get("flags", []):
        if f not in flags:
            failures.append(f"missing flag {f}")
    for f in exp.get("flags_absent", []):
        if f in flags:
            failures.append(f"unexpected flag {f}")
    return {
        "id": scenario["id"], "title": scenario["title"], "category": scenario.get("category", ""),
        "run": run_index, "expected": exp.get("outcome", []), "outcome": call.outcome,
        "vertical": record.get("vertical"), "buyer": record.get("buyer_id"), "flags": sorted(flags),
        "language": record.get("language"),
        "passed": not failures, "failures": failures, "seconds": round(seconds, 1),
        "transcript": [{"who": t.who, "text": t.text if t.who != "tool" else f"{t.text} {json.dumps(t.data)}"}
                       for t in call.transcript if t.text != HANG_UP],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", help="scenario ids to run")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--agent-model", help="model playing the AI agent (default: TEXT_MODEL)")
    ap.add_argument("--caller-model", help="model playing the caller (default: TEXT_MODEL)")
    ap.add_argument("--workers", type=int, default=None, help="parallel calls (default 6; 1 on Gemini's free tier)")
    ap.add_argument("--no-save", action="store_true", help="don't write results to the dashboard database")
    args = ap.parse_args()

    settings = get_settings()
    if not settings.text_api_key:
        print("Add GEMINI_API_KEY (free), OPENAI_API_KEY, or TEXT_API_KEY + TEXT_BASE_URL to .env first.")
        return 2
    spec = yaml.safe_load((ROOT / "scenarios" / "scenarios.yaml").read_text(encoding="utf-8"))
    defaults, scenarios = spec["defaults"], spec["scenarios"]
    if args.only:
        scenarios = [s for s in scenarios if s["id"] in args.only]
    agent_model = args.agent_model or settings.text_model
    caller_model = args.caller_model or settings.text_model
    client = make_client(settings)
    if args.workers is None:
        args.workers = 1 if settings.text_provider == "gemini" else 6

    jobs = [(s, r) for s in scenarios for r in range(args.repeat)]
    print(f"Running {len(jobs)} scenario calls · agent {agent_model} · caller {caller_model}\n")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda j: run_one(j[0], defaults, client, agent_model, caller_model, j[1]), jobs))

    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"  {mark}  {r['title']:<48} -> {r['outcome']}" + ("" if r["passed"] else f"   [{'; '.join(r['failures'])}]"))
    passed = sum(r["passed"] for r in results)
    print(f"\n{passed}/{len(results)} passed")

    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    (out_dir / f"scenarios-{stamp}.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [f"# Scenario run {stamp}", "", f"Agent model: {agent_model} · caller model: {caller_model}", "",
             f"**{passed}/{len(results)} passed**", "", "| Scenario | Category | Expected | Got | Result |",
             "|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['title']} | {r['category']} | {' or '.join(r['expected'])} | {r['outcome']} | "
                     f"{'Pass' if r['passed'] else 'Fail: ' + '; '.join(r['failures'])} |")
    (out_dir / f"scenarios-{stamp}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved reports/scenarios-{stamp}.md and .json")
    if not args.no_save:
        Store(settings.db_path, settings.timezone).save_scenario_run(
            f"{agent_model} (agent) · {caller_model} (caller)" + (f" · x{args.repeat}" if args.repeat > 1 else ""),
            [{k: v for k, v in r.items() if k != "transcript"} for r in results])
        print("Results are on the dashboard's Governance tab.")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
