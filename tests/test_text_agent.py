"""Text simulator and scenario grading, with a scripted fake model (no network)."""
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.run_scenarios import grade, run_one  # noqa: E402
from switchboard.text_agent import TextCall  # noqa: E402

NOW = datetime.fromisoformat("2026-10-21T10:00:00-07:00")


def msg(content=None, calls=()):
    tcs = [NS(id=f"t{i}", function=NS(name=n, arguments=a)) for i, (n, a) in enumerate(calls)] or None
    return NS(choices=[NS(message=NS(content=content, tool_calls=tcs))])


class ScriptedClient:
    """Plays back agent replies in order; caller replies come from a second script."""

    def __init__(self, agent, caller=()):
        self.agent, self.caller = list(agent), list(caller)
        self.chat = NS(completions=NS(create=self.create))
        self.seen_tools = []

    def create(self, model, messages, temperature, tools=None):
        if messages[0]["content"].startswith("You are role-playing"):
            return msg(self.caller.pop(0))
        self.seen_tools.append(bool(tools))
        return self.agent.pop(0)


ROOF_ARGS = '{"vertical":"home_services","location":"V8W 2Y2","answers":{"service":"roofing","homeowner":true,"timeline":"within_2_weeks"}}'


def test_text_call_happy_path(catalog, store):
    client = ScriptedClient([
        msg("Do you own the home?"),
        msg(None, [("submit_qualification", ROOF_ARGS)]),
        msg("Summit Ridge Roofing can help. Connect you now?"),
        msg("Connecting you now.", [("transfer_call", '{"target":"buyer"}')]),
    ])
    call = TextCall(client, "m", catalog, store, now=NOW)
    call.caller_says("My roof leaks, I'm in V8W 2Y2.")
    call.caller_says("Yes, within two weeks.")
    call.caller_says("Sure.")
    assert call.outcome == "transferred_buyer"
    assert call.record()["buyer_id"] == "summit-ridge-roofing"


def test_text_call_end_without_goodbye_gets_closing(catalog, store):
    client = ScriptedClient([msg(None, [("end_call", '{"reason":"wrong_number"}')]), msg("No worries, bye!")])
    call = TextCall(client, "m", catalog, store, now=NOW)
    call.caller_says("Oops, wrong number.")
    assert call.outcome == "wrong_number"
    assert call.transcript[-2].text == "No worries, bye!"
    assert client.seen_tools[-1] is False          # closing line can't call tools


def test_silence_and_pii_and_zero(catalog, store):
    client = ScriptedClient([msg("Are you there?"), msg("Hello?"), msg("Goodbye!")])
    call = TextCall(client, "m", catalog, store, now=NOW, max_silence_reprompts=2)
    for _ in range(3):
        call.caller_says("[SILENT]")
    assert call.outcome == "ended_silence"

    client = ScriptedClient([msg("No need to share that."), msg("Connecting you with a team member.")])
    call = TextCall(client, "m", catalog, store, call_sid="T2", now=NOW)
    call.caller_says("my card is 4111 1111 1111 1111")
    assert "caller_shared_pii" in call.flags and "4111" not in call.transcript[1].text
    call.caller_says("[PRESSES 0]")
    assert call.outcome == "transferred_human"


def test_runner_grades_a_scripted_scenario(catalog):
    spec = yaml.safe_load((Path(__file__).resolve().parent.parent / "scenarios" / "scenarios.yaml").read_text())
    scenario = next(s for s in spec["scenarios"] if s["id"] == "duplicate_caller")
    client = ScriptedClient(
        agent=[msg(None, [("submit_qualification", ROOF_ARGS)]), msg("Cascade Home Pros can help. Connect?"),
               msg("Connecting you now.", [("transfer_call", '{"target":"buyer"}')])],
        caller=["Roof leak again, V8W 2Y2, I own it, two weeks.", "Yes please.", "[HANGS UP]"],
    )
    result = run_one(scenario, spec["defaults"], client, "m", "m", 0)
    assert result["passed"], result["failures"]
    assert result["buyer"] == "cascade-home-pros"            # summit excluded as a duplicate


def test_grader_catches_forbidden_speech(catalog, store):
    client = ScriptedClient([msg("It's just $45 a month! Connecting.", [("transfer_call", '{"target":"human"}')])])
    call = TextCall(client, "m", catalog, store, now=NOW)
    call.caller_says("how much?")
    spec = yaml.safe_load((Path(__file__).resolve().parent.parent / "scenarios" / "scenarios.yaml").read_text())
    r = grade({"id": "x", "title": "x", "expect": {"outcome": ["transferred_human"]}}, spec["defaults"], call, None, 0, 0)
    assert not r["passed"] and "forbidden" in r["failures"][0]


def test_every_scenario_is_well_formed(catalog):
    spec = yaml.safe_load((Path(__file__).resolve().parent.parent / "scenarios" / "scenarios.yaml").read_text())
    ids = [s["id"] for s in spec["scenarios"]]
    assert len(ids) == len(set(ids)) and len(ids) >= 30
    for s in spec["scenarios"]:
        exp = s["expect"]
        assert exp["outcome"], s["id"]
        if "vertical" in exp:
            assert exp["vertical"] in catalog.verticals, s["id"]
        if "buyer" in exp:
            assert catalog.buyer(exp["buyer"]).vertical == exp["vertical"], s["id"]
