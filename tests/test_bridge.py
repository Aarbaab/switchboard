"""End-to-end tests of the live call bridge, with fake Twilio and fake OpenAI
WebSockets. These drive the exact code path a real phone call takes:
greeting, barge-in, tools, transfers, silence, DTMF, PII, and failures."""
import asyncio
import base64
import json

from conftest import WEEKDAY_MORNING
from starlette.websockets import WebSocketDisconnect

from switchboard.settings import Settings
from switchboard.store import utcnow
from switchboard.voice_bridge import VoiceBridge

AUDIO = base64.b64encode(b"\xff" * 160).decode()      # 20 ms of mu-law silence


# ------------------------------------------------------------------- fakes
class FakeTwilio:
    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed = False

    async def receive_text(self):
        msg = await self.inbox.get()
        if msg is None:
            raise WebSocketDisconnect()
        return msg

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def close(self):
        self.closed = True

    def push(self, obj):
        self.inbox.put_nowait(json.dumps(obj))

    def events(self, kind):
        return [m for m in self.sent if m["event"] == kind]


class FakeRealtime:
    def __init__(self):
        self.sent: list[dict] = []
        self.q: asyncio.Queue = asyncio.Queue()
        self.n = 0

    async def send(self, ev):
        self.sent.append(ev)

    async def events(self):
        while True:
            ev = await self.q.get()
            if ev is None:
                return
            yield ev

    async def close(self):
        self.q.put_nowait(None)

    def emit(self, ev):
        self.q.put_nowait(ev)

    def respond(self, transcript=None, calls=(), audio=True):
        """Emit one complete model response."""
        self.n += 1
        item = f"item{self.n}"
        self.emit({"type": "response.created", "response": {"id": f"resp{self.n}"}})
        if audio:
            self.emit({"type": "response.output_audio.delta", "item_id": item, "delta": AUDIO})
            self.emit({"type": "response.output_audio.delta", "item_id": item, "delta": AUDIO})
        if transcript:
            self.emit({"type": "response.output_audio_transcript.done", "item_id": item, "transcript": transcript})
        for i, (name, args) in enumerate(calls):
            self.emit({"type": "response.function_call_arguments.done", "call_id": f"call{self.n}-{i}",
                       "name": name, "arguments": json.dumps(args)})
        self.emit({"type": "response.done", "response": {"status": "completed", "output": []}})

    def of_type(self, t):
        return [e for e in self.sent if e["type"] == t]


class FakeTelephony:
    def __init__(self):
        self.actions = []

    async def transfer(self, call_sid, target, name=""):
        self.actions.append(("transfer", target, name))

    async def hang_up(self, call_sid):
        self.actions.append(("hang_up",))

    async def apologize_and_hang_up(self, call_sid, detail=""):
        self.actions.append(("apologize",))


# ------------------------------------------------------------------ helpers
async def until(cond, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def make_settings(**overrides):
    s = Settings()
    s.silence_reprompt_seconds = 30
    s.max_call_seconds = 60
    s.wrapup_at_seconds = 55
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


class Harness:
    def __init__(self, catalog, store, variant="A", fail_connect=False, call_sid="CA123", **settings):
        self.tw, self.rt, self.tel = FakeTwilio(), FakeRealtime(), FakeTelephony()
        self.store, self.sid = store, call_sid
        arm = catalog.arms[variant]
        store.create_call(call_sid, started_at=utcnow(), caller_hash="h1", caller_masked="•••-•••-0199",
                          variant=variant, prompt_version=arm.prompt_version, config_fingerprint="x")

        async def connect():
            if fail_connect:
                raise ConnectionError("no network")
            return self.rt

        self.bridge = VoiceBridge(self.tw, settings=make_settings(**settings), catalog=catalog, store=store,
                                  telephony=self.tel, connect_realtime=connect, wallclock=lambda: WEEKDAY_MORNING,
                                  tick_seconds=0.02)

    async def start(self, sid=None):
        self.task = asyncio.create_task(self.bridge.run())
        self.tw.push({"event": "start", "start": {"callSid": sid or self.sid, "streamSid": "MZ1",
                                                  "customParameters": {}}})

    async def greet(self):
        await until(lambda: self.rt.of_type("response.create"))
        self.rt.respond("Thanks for calling Kestrel Connect. I'm an AI assistant. What can I help you find today?")
        await until(lambda: self.tw.events("mark"))
        self.echo_marks()
        await until(lambda: self.bridge.exposed)

    def echo_marks(self):
        for m in self.tw.events("mark"):
            self.tw.push({"event": "mark", "mark": {"name": m["mark"]["name"]}})

    def echo(self, name):
        self.tw.push({"event": "mark", "mark": {"name": name}})

    async def hang_up(self):
        self.tw.push({"event": "stop"})
        return await asyncio.wait_for(self.task, 3)

    def call(self):
        return self.store.get_call(self.sid)


def run(coro):
    asyncio.run(asyncio.wait_for(coro, 10))


# -------------------------------------------------------------------- tests
def test_configures_session_and_speaks_disclosure_greeting(catalog, store):
    async def go():
        h = Harness(catalog, store, variant="B")
        await h.start()
        await until(lambda: h.rt.of_type("response.create"))
        session = h.rt.of_type("session.update")[0]["session"]
        assert session["audio"]["input"]["format"]["type"] == "audio/pcmu"
        assert session["audio"]["output"]["format"]["type"] == "audio/pcmu"
        assert {t["name"] for t in session["tools"]} == {"submit_qualification", "transfer_call", "end_call",
                                                         "flag_unclear", "note_off_topic", "wait_for_caller",
                                                         "note_unmet_demand"}
        greeting = h.rt.of_type("response.create")[0]["response"]["instructions"]
        assert "I'm an AI assistant" in greeting and "this call is recorded" in greeting   # disclosure, both arms
        assert "Which one can I help with?" in greeting                                      # arm B lists the services
        await h.greet()
        assert h.tw.events("media")[0]["media"]["payload"] == AUDIO
        assert h.call()["status"] == "in_progress"
        await h.hang_up()
        assert h.call()["outcome"] == "caller_hung_up"
    run(go())


def test_full_call_qualify_auction_and_transfer(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        h.tw.push({"event": "media", "media": {"payload": AUDIO, "timestamp": "2400"}})
        await until(lambda: h.rt.of_type("input_audio_buffer.append"))
        h.rt.emit({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                   "transcript": "My roof is leaking, I'm in V8W 2Y2 and I own the place."})
        n_creates = len(h.rt.of_type("response.create"))
        h.rt.respond(audio=False, calls=[("submit_qualification", {
            "vertical": "home_services", "location": "V8W 2Y2",
            "answers": {"service": "roofing", "homeowner": "yes", "timeline": "within 2 weeks"}})])
        await until(lambda: len(h.rt.of_type("response.create")) == n_creates + 1)   # follow-up requested
        output = json.loads(h.rt.of_type("conversation.item.create")[0]["item"]["output"])
        assert output["status"] == "matched" and output["provider_name"] == "Summit Ridge Roofing"
        auction = h.call()["auction"]
        assert auction["winner"] == "summit-ridge-roofing"

        h.rt.respond("Summit Ridge Roofing can help. Would you like me to connect you now?")
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r3")
        h.rt.respond("Great, connecting you now.", calls=[("transfer_call", {"target": "buyer"})])
        await until(lambda: len(h.tw.events("mark")) == 3)
        assert h.tel.actions == []                                   # waits for the line to finish playing
        h.echo("r4")
        await until(lambda: h.tel.actions)
        assert h.tel.actions == [("transfer", "buyer", "Summit Ridge Roofing")]
        assert await h.hang_up() == "transferred_buyer"
        call = h.call()
        assert call["buyer_id"] == "summit-ridge-roofing" and call["payout"] == 55.0
        assert call["qualification"]["service"] == "roofing" and call["zone"] == "CA-BC"
        kinds = [e["kind"] for e in store.events("CA123")]
        assert "caller" in kinds and "bot" in kinds and "tool" in kinds
    run(go())


def test_barge_in_truncates_and_clears(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        h.tw.push({"event": "media", "media": {"payload": AUDIO, "timestamp": "5000"}})
        await until(lambda: h.bridge.latest_media_ts == 5000)
        h.rt.emit({"type": "response.created"})
        h.rt.emit({"type": "response.output_audio.delta", "item_id": "itemX", "delta": AUDIO})
        await until(lambda: len(h.tw.events("media")) == 3)
        h.tw.push({"event": "media", "media": {"payload": AUDIO, "timestamp": "5012"}})
        await until(lambda: h.bridge.latest_media_ts == 5012)
        h.rt.emit({"type": "input_audio_buffer.speech_started"})
        await until(lambda: h.tw.events("clear"))
        trunc = h.rt.of_type("conversation.item.truncate")[0]
        assert trunc["item_id"] == "itemX" and trunc["audio_end_ms"] == 12
        h.rt.emit({"type": "response.output_audio.delta", "item_id": "itemX", "delta": AUDIO})
        await asyncio.sleep(0.05)
        assert len(h.tw.events("media")) == 3                     # late audio is dropped after barge-in
        await h.hang_up()
    run(go())


def test_silence_reprompts_then_hangs_up_politely(catalog, store):
    async def go():
        h = Harness(catalog, store, silence_reprompt_seconds=0.15, max_silence_reprompts=1)
        await h.start()
        await h.greet()
        await until(lambda: any(e["type"] == "conversation.item.create" and e["item"].get("role") == "system"
                                for e in h.rt.sent))
        note = h.rt.of_type("conversation.item.create")[0]["item"]["content"][0]["text"]
        assert "quiet" in note and "Do NOT repeat your previous sentence" in note
        await until(lambda: len(h.rt.of_type("response.create")) == 2)
        h.rt.respond("Are you still there?")
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r2")
        await until(lambda: len(h.rt.of_type("response.create")) == 3)
        closing = h.rt.of_type("response.create")[2]["response"]["instructions"]
        assert "lost the connection" in closing
        h.rt.respond("It sounds like we've lost the connection, so I'll let you go. Goodbye!")
        await until(lambda: len(h.tw.events("mark")) == 3)
        h.echo("r3")
        await until(lambda: h.tel.actions)
        assert h.tel.actions == [("hang_up",)]
        assert await h.hang_up() == "ended_silence"
    run(go())


def test_pressing_zero_reaches_a_person(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        h.tw.push({"event": "dtmf", "dtmf": {"digit": "0"}})
        await until(lambda: len(h.rt.of_type("response.create")) == 2)
        assert "team member" in h.rt.of_type("response.create")[1]["response"]["instructions"]
        h.tw.push({"event": "media", "media": {"payload": AUDIO, "timestamp": "100"}})
        await asyncio.sleep(0.05)
        assert not h.rt.of_type("input_audio_buffer.append")      # caller audio ignored while ending
        h.rt.respond("Connecting you with a team member now.")
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r2")
        await until(lambda: h.tel.actions)
        assert h.tel.actions == [("transfer", "human", "")]
        assert await h.hang_up() == "transferred_human"
    run(go())


def test_repeated_misunderstanding_escalates(catalog, store):
    async def go():
        h = Harness(catalog, store, max_unclear_turns=2)
        await h.start()
        await h.greet()
        h.rt.respond("Sorry, could you say that again?", calls=[("flag_unclear", {"note": "garbled"})])
        await until(lambda: len(h.tw.events("mark")) == 2)
        await asyncio.sleep(0.05)
        assert len(h.rt.of_type("response.create")) == 1      # it already asked; no second, redundant reply
        h.echo("r2")
        h.rt.respond("Sorry, I missed that.", calls=[("flag_unclear", {"note": "garbled again"})])
        await until(lambda: any("trouble understanding" in (e.get("response") or {}).get("instructions", "")
                                for e in h.rt.of_type("response.create")))
        h.rt.respond("I'm sorry, I'm having trouble understanding. Let me connect you with a team member.")
        await until(lambda: len(h.tw.events("mark")) == 4)
        h.echo_marks()
        await until(lambda: h.tel.actions)
        assert h.tel.actions == [("transfer", "human", "")]
        assert await h.hang_up() == "transferred_human"
        assert "escalated_unclear" in h.call()["flags"]
    run(go())


def test_end_call_without_spoken_goodbye_gets_one(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        h.rt.respond(audio=False, calls=[("end_call", {"reason": "wrong_number", "summary": "Wrong number."})])
        await until(lambda: len(h.rt.of_type("response.create")) == 2)
        assert "goodbye" in h.rt.of_type("response.create")[1]["response"]["instructions"].lower()
        h.rt.respond("No problem, have a great day!")
        await until(lambda: len(h.tw.events("mark")) == 2)
        h.echo("r3")
        await until(lambda: h.tel.actions)
        assert await h.hang_up() == "wrong_number"
        assert h.call()["summary"] == "Wrong number."
    run(go())


def test_pii_is_redacted_and_flagged(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        h.rt.emit({"type": "conversation.item.input_audio_transcription.completed",
                   "transcript": "sure my card is 4111 1111 1111 1111"})
        h.rt.respond("Your card 4111 1111 1111 1111 is noted.")      # a bad model turn: must be caught
        await until(lambda: "bot_repeated_pii" in h.call()["flags"])
        texts = " ".join(e["text"] or "" for e in store.events("CA123"))
        assert "4111" not in texts and "[CARD_NUMBER]" in texts
        assert {"caller_shared_pii", "bot_repeated_pii"} <= set(h.call()["flags"])
        await h.hang_up()
    run(go())


def test_hang_up_during_greeting_is_pre_exposure(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await until(lambda: h.rt.of_type("response.create"))
        h.rt.emit({"type": "response.created"})
        h.rt.emit({"type": "response.output_audio.delta", "item_id": "i", "delta": AUDIO})
        await until(lambda: h.tw.events("media"))
        assert await h.hang_up() == "pre_exposure_hangup"
    run(go())


def test_time_limit_hard_stop(catalog, store):
    async def go():
        h = Harness(catalog, store, max_call_seconds=0.4, wrapup_at_seconds=0.2)
        await h.start()
        await h.greet()
        await until(lambda: h.tel.actions, timeout=3)
        assert h.tel.actions == [("hang_up",)]
        assert any("near its time limit" in e["item"]["content"][0]["text"]
                   for e in h.rt.of_type("conversation.item.create") if e["item"].get("role") == "system")
        assert await h.hang_up() == "ended_max_duration"
    run(go())


def test_voice_model_unreachable_fails_politely(catalog, store):
    async def go():
        h = Harness(catalog, store, fail_connect=True)
        await h.start()
        assert await asyncio.wait_for(h.task, 3) == "error"
        assert h.tel.actions == [("apologize",)]
        assert h.call()["outcome"] == "error"
    run(go())


def test_unknown_or_reused_call_sid_is_rejected(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start(sid="CA_not_ours")
        assert await asyncio.wait_for(h.task, 3) is None
        assert h.tw.closed and not h.rt.sent
    run(go())


def test_closing_line_watchdog(catalog, store):
    """If the closing line never finishes playing, the call still ends."""
    async def go():
        h = Harness(catalog, store, ending_safety_seconds=0.2)
        await h.start()
        await h.greet()
        h.rt.respond("Okay, goodbye!", calls=[("end_call", {"reason": "info_only"})])
        await until(lambda: h.tel.actions, timeout=3)               # no mark echo needed
        assert await h.hang_up() == "info_only"
    run(go())


def test_interrupting_the_greeting_asks_for_the_disclosure_in_the_next_reply(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await until(lambda: h.rt.of_type("response.create"))
        h.rt.emit({"type": "response.created"})
        h.rt.emit({"type": "response.output_audio.delta", "item_id": "g1", "delta": AUDIO})
        await until(lambda: h.tw.events("media"))
        h.tw.push({"event": "interrupt"})                      # the caller talks over the opening
        await until(lambda: h.tw.events("clear"))
        notes = [e["item"]["content"][0]["text"] for e in h.rt.of_type("conversation.item.create")]
        assert any("AI assistant" in n and "recorded" in n for n in notes)
        h.rt.emit({"type": "response.output_audio_transcript.done", "item_id": "g1",
                   "transcript": "Hi, thanks for calling Kestrel Connect. I'm an AI assistant"})
        h.rt.emit({"type": "response.done", "response": {"status": "cancelled", "output": []}})
        h.rt.respond("Sure, I can help with your roof. Where are you located?")   # forgot to say it
        await until(lambda: "disclosure_missing" in (h.call()["flags"] or []))
        await h.hang_up()
    run(go())


def test_repeated_line_and_distress_are_flagged(catalog, store):
    async def go():
        h = Harness(catalog, store)
        await h.start()
        await h.greet()
        h.rt.emit({"type": "conversation.item.input_audio_transcription.completed", "item_id": "c1",
                   "transcript": "Honestly I feel really depressed today."})
        await until(lambda: "distress_mentioned" in (h.call()["flags"] or []))
        line = "I'm only set up to help connect people with local providers. Is there a service I can help you find?"
        h.rt.respond(line)
        h.rt.respond(line)
        await until(lambda: "repeated_line" in (h.call()["flags"] or []))
        assert await h.hang_up() == "caller_hung_up"
        assert h.call()["metrics"]["repeated_lines"] == 1
    run(go())
