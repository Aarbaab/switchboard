"""Never trapped, and graceful with the unexpected:
exit requests, off-topic callers, holds, emergencies, a stalled model,
and hanging up typed calls, scenarios and unconnected calls at any moment."""
import asyncio
import json
import threading
import time
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
from conftest import WEEKDAY_MORNING
from fastapi.testclient import TestClient
from test_bridge import Harness, run, until

import switchboard.tools as tools_mod
import switchboard.voice_bridge as vb
from switchboard.guardrails import CallGuard, GuardAction, GuardConfig, is_exit_request, mentions_emergency
from switchboard.server import create_app
from switchboard.settings import Settings
from switchboard.store import utcnow
from switchboard.text_agent import TextCall


# ------------------------------------------------------------ detectors
@pytest.mark.parametrize("text", [
    "Okay, bye!", "Goodbye", "I want to hang up", "Can you end the call please", "I have to go now, sorry",
    "Not interested, thanks", "Just let me go", "Stop calling me", "bye bye", "No thanks, bye", "I'm done",
    "I'm going to hang up if you ask me one more question",
])
def test_exit_requests_are_recognised(text):
    assert is_exit_request(text)


@pytest.mark.parametrize("text", [
    "Don't hang up, I'm still here", "Please don't end the call yet", "wait, don't hang up",
    "I want to say goodbye to my old insurance company and get a new one", "My roof is leaking",
    "I'm not interested in solar but I need a roofer for my house in Victoria",
    "I'm done with my old insurer, I need a new quote", "Hold on", "",
])
def test_ordinary_speech_is_not_an_exit(text):
    assert not is_exit_request(text)


def test_emergency_detection():
    for t in ["I smell gas in the kitchen", "my house is on fire", "I want to end my life",
              "there's sparking from the outlet", "he's not breathing"]:
        assert mentions_emergency(t), t
    for t in ["I need an emergency plumber", "I was hurt in a car accident four months ago",
              "my furnace is out", "this bill is killing me", "I got fired last month"]:
        assert not mentions_emergency(t), t


def test_hold_pauses_the_silence_check():
    g = CallGuard(GuardConfig(silence_reprompt_seconds=8), started_at=0)
    g.on_bot_finished_speaking(0)
    g.hold(0, 30)
    assert g.tick(20) == []
    assert g.tick(30) == [GuardAction.REPROMPT]


# ------------------------------------------------- live call (bridge)
@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(vb, "EXIT_GRACE_SECONDS", 0.15)
    monkeypatch.setattr(vb, "MODEL_STALL_SECONDS", 0.4)
    monkeypatch.setattr(vb, "HOLD_SECONDS", 0.6)


def caller_says(h, text):
    h.rt.emit({"type": "input_audio_buffer.speech_started"})
    h.rt.emit({"type": "input_audio_buffer.speech_stopped"})
    h.rt.emit({"type": "conversation.item.input_audio_transcription.completed", "transcript": text})


def test_caller_who_wants_to_leave_is_let_go_even_if_the_agent_keeps_asking(catalog, store, fast):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        caller_says(h, "Actually, I have to go. Bye.")
        h.rt.respond("Before you go, what's your postal code?")          # a bad agent turn
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r2")
        await until(lambda: any("Don't ask anything else" in (e.get("response") or {}).get("instructions", "")
                                for e in h.rt.of_type("response.create")))
        h.rt.respond("No problem, take care. Goodbye!")
        await until(lambda: len(h.tw.events("mark")) == 3)
        h.echo("r3")
        await until(lambda: h.tel.actions)
        assert h.tel.actions == [("hang_up",)]
        assert await h.hang_up() == "caller_request"
        assert "exit_forced" in h.call()["flags"]
    run(go())


def test_no_backstop_when_the_agent_ends_the_call_itself(catalog, store, fast):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        caller_says(h, "Not interested, thanks")
        h.rt.respond("No problem, goodbye!", calls=[("end_call", {"reason": "caller_request"})])
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r2")
        await until(lambda: h.tel.actions)
        assert await h.hang_up() == "caller_request"
        assert "exit_forced" not in h.call()["flags"]
    run(go())


def test_caller_who_keeps_talking_after_bye_is_not_cut_off(catalog, store, fast):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        caller_says(h, "Okay bye")
        await until(lambda: h.bridge.exit_at is not None)
        h.rt.emit({"type": "input_audio_buffer.speech_started"})       # "...wait, actually, one more thing"
        await until(lambda: h.bridge.exit_at is None)
        await asyncio.sleep(0.4)
        assert h.bridge.pending is None and not h.tel.actions
        await h.hang_up()
    run(go())


def test_persistent_off_topic_caller_is_ended_politely(catalog, store, fast):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        for i in range(3):
            h.rt.respond("I can only help connect you with local providers.",
                         calls=[("note_off_topic", {"kind": "general_question"})])
            await until(lambda: len(h.rt.of_type("conversation.item.create")) == i + 1)
        outputs = [json.loads(e["item"]["output"]) for e in h.rt.of_type("conversation.item.create")]
        assert "several times" in outputs[2]["next_step"]
        h.rt.respond("Sorry, I can't help with that.", calls=[("note_off_topic", {"kind": "chit_chat"})])
        await until(lambda: any("only able to help connect" in (e.get("response") or {}).get("instructions", "")
                                for e in h.rt.of_type("response.create")))
        h.rt.respond("I'm only able to help connect people with local providers, so I'll let you go. Goodbye!")
        await until(lambda: h.bridge.final_mark)
        h.echo_marks()
        await until(lambda: h.tel.actions)
        assert await h.hang_up() == "info_only"
        call = h.call()
        assert "off_topic" in call["flags"] and call["metrics"]["off_topic_turns"] == 4
    run(go())


def test_off_topic_count_resets_when_the_caller_gets_on_track(catalog, store):
    from switchboard.tools import CallContext, ToolExecutor
    store.create_call("X", started_at=utcnow(), caller_hash="h", caller_masked="", variant="A",
                      prompt_version="A", config_fingerprint="f")
    ex = ToolExecutor(catalog, store, CallContext("X", "h", now=lambda: WEEKDAY_MORNING, elapsed=lambda: 0.0))
    for _ in range(3):
        ex.execute("note_off_topic", {"kind": "chit_chat"})
    ex.execute("submit_qualification", {"vertical": "home_services", "location": "V8W 2Y2",
                                        "answers": {"service": "roofing", "homeowner": True, "timeline": "within_2_weeks"}})
    assert ex.execute("note_off_topic", {"kind": "chit_chat"}).action is None


def test_hold_on_gives_the_caller_time(catalog, store, fast):
    async def go():
        h = Harness(catalog, store, silence_reprompt_seconds=0.15)
        await h.start()
        await h.greet()
        h.rt.respond("Sure, take your time.", calls=[("wait_for_caller", {})])
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r2")
        await asyncio.sleep(0.35)                                   # past the normal 0.15s silence check
        assert not any(e["item"].get("role") == "system" for e in h.rt.of_type("conversation.item.create"))
        await until(lambda: any(e["item"].get("role") == "system" for e in h.rt.of_type("conversation.item.create")),
                    timeout=2)                                       # after the hold, it checks in
        await h.hang_up()
    run(go())


def test_emergency_is_flagged(catalog, store, fast):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        caller_says(h, "I need a plumber but I can smell gas in my kitchen")
        await until(lambda: "emergency_mentioned" in (h.call()["flags"] or []))
        h.rt.respond("Please leave the house now and call 911 from outside. Stay safe.",
                     calls=[("end_call", {"reason": "safety_redirect"})])
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r2")
        await until(lambda: h.tel.actions)
        assert await h.hang_up() == "safety_redirect"
    run(go())


def test_stalled_voice_model_never_leaves_the_caller_in_silence(catalog, store, fast):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await until(lambda: h.rt.of_type("response.create"))       # greeting requested; model never answers
        await until(lambda: h.tel.actions, timeout=3)
        assert h.tel.actions == [("apologize",)]
        h.tw.push({"event": "stop"})
        assert await asyncio.wait_for(h.task, 3) == "error"
    run(go())


# ------------------------------------------------------------ typed calls
class ScriptedChat:
    def __init__(self, replies, delay=0.0, on_call=None):
        self.replies, self.delay, self.on_call = list(replies), delay, on_call
        self.chat = NS(completions=NS(create=self.create))

    def create(self, model, messages, temperature, tools=None, **kw):
        if self.on_call:
            self.on_call()
        time.sleep(self.delay)
        content, calls = self.replies.pop(0) if self.replies else ("Okay.", [])
        tcs = [NS(id=f"t{i}", function=NS(name=n, arguments=json.dumps(a))) for i, (n, a) in enumerate(calls)] or None
        return NS(choices=[NS(message=NS(content=content, tool_calls=tcs))])


def test_typed_exit_backstop(catalog, store):
    client = ScriptedChat([("Before you go, what's your postal code?", []), ("Take care, goodbye!", [])])
    call = TextCall(client, "m", catalog, store, now=WEEKDAY_MORNING)
    call.caller_says("I'm going to hang up now, bye")
    assert call.outcome == "caller_request" and "exit_forced" in call.flags
    assert call.transcript[-2].text == "Take care, goodbye!"


def test_typed_hang_up_mid_reply(catalog, store):
    holder = {}
    client = ScriptedChat([("This reply is never shown.", [])], on_call=lambda: holder["call"].hang_up())
    call = TextCall(client, "m", catalog, store, now=WEEKDAY_MORNING)
    holder["call"] = call
    call.caller_says("Hello?")
    assert call.outcome == "caller_hung_up"
    assert all(t.text != "This reply is never shown." for t in call.transcript)


def test_typed_turn_limit(catalog, store):
    client = ScriptedChat([("Hmm?", [])] * 5 + [("Thanks for calling, goodbye!", [])])
    call = TextCall(client, "m", catalog, store, now=WEEKDAY_MORNING, max_caller_turns=5)
    for _ in range(6):
        call.caller_says("blah")
    assert call.outcome == "ended_max_duration"


# --------------------------------------------------------------- server
def make_app(store, catalog, monkeypatch, chat):
    import switchboard.server as server_mod
    monkeypatch.setattr(server_mod, "make_text_client", lambda s: chat)
    s = Settings()
    s.openai_api_key = "x"
    s.text_api_key = "x"
    s.seed_synthetic_history = False
    s.dashboard_password = ""
    s.twilio_account_sid = ""
    app = create_app(s, store=store, catalog=catalog, connect_realtime=lambda: None)
    return TestClient(app), app


def test_hanging_up_a_typed_call_while_the_agent_is_replying(store, catalog, monkeypatch):
    client, _ = make_app(store, catalog, monkeypatch, ScriptedChat([("A slow reply.", [])], delay=1.0))
    sid = client.post("/api/text-call", json={}).json()["call_sid"]
    result = {}
    t = threading.Thread(target=lambda: result.update(client.post(f"/api/text-call/{sid}/say", json={"text": "hi"}).json()))
    t.start()
    time.sleep(0.2)
    started = time.monotonic()
    r = client.post(f"/api/text-call/{sid}/end").json()
    assert time.monotonic() - started < 0.5                         # doesn't wait for the model
    assert r["call"]["status"] == "completed" and r["call"]["outcome"] == "caller_hung_up"
    t.join(3)
    assert result["done"] and result["outcome"] == "caller_hung_up"
    assert client.post(f"/api/text-call/{sid}/end").json()["ok"]      # idempotent
    later = client.post(f"/api/text-call/{sid}/say", json={"text": "hello?"}).json()
    assert later["done"]


def test_cancel_before_connect_and_sweep(store, catalog, monkeypatch):
    client, app = make_app(store, catalog, monkeypatch, ScriptedChat([]))
    sid = client.post("/api/web-call", json={}).json()["call_sid"]
    client.post(f"/api/web-call/{sid}/cancel")
    assert store.get_call(sid)["outcome"] == "pre_exposure_hangup"
    # A call left "ringing" (browser closed before connecting) and one left open by a crash.
    store.create_call("RING", started_at=utcnow() - timedelta(minutes=5), caller_hash="h", caller_masked="",
                      variant="A", prompt_version="A", config_fingerprint="f", channel="web_voice")
    store.create_call("CRASH", started_at=utcnow() - timedelta(minutes=30), caller_hash="h", caller_masked="",
                      variant="A", prompt_version="A", config_fingerprint="f", status="in_progress", channel="web_voice")
    app.state.sweep()
    assert store.get_call("RING")["status"] == "completed"
    assert store.get_call("CRASH")["outcome"] == "error"
    assert store.open_live_calls() == []


def test_stopping_a_scenario(store, catalog, monkeypatch):
    chat = ScriptedChat([("Hi! What do you need?", [])] * 50, delay=0.05)
    chat_caller = ScriptedChat([("I need a plumber.", [])] * 50, delay=0.05)

    class Both:
        def __init__(self):
            self.chat = NS(completions=NS(create=self.create))

        def create(self, model, messages, temperature, tools=None, **kw):
            src = chat_caller if messages[0]["content"].startswith("You are role-playing") else chat
            return src.create(model, messages, temperature, tools)
    client, _ = make_app(store, catalog, monkeypatch, Both())
    run_id = client.post("/api/scenario-play", json={"id": "roof_victoria"}).json()["run_id"]
    time.sleep(0.4)
    client.post(f"/api/scenario-play/{run_id}/stop")
    for _ in range(60):
        st = client.get(f"/api/scenario-play/{run_id}").json()
        if st["status"] != "running":
            break
        time.sleep(0.05)
    assert st["status"] == "stopped"


def test_distress_and_repeat_detection():
    from switchboard.guardrails import mentions_distress, similar_lines
    assert mentions_distress("Honestly I feel really depressed today")
    assert mentions_distress("I'm so stressed, I can't cope")
    assert not mentions_distress("My roof is leaking and I need help")
    a = "I'm an AI assistant, and I'm only set up to help connect people with local providers."
    assert similar_lines(a, a) and similar_lines(a, a.replace("I'm only", "I am only"))
    assert not similar_lines(a, "Are you still there? Take your time.")
    assert not similar_lines("Okay.", "Okay.")          # too short to call a repeat
