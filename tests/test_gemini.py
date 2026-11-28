"""Gemini Live adapter: protocol translation, audio conversion, and full calls
through the real call engine against a simulated Gemini server."""
import asyncio
import base64
import json
import math
from array import array

import pytest
from conftest import WEEKDAY_MORNING
from test_bridge import FakeTelephony, FakeTwilio, make_settings, until
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

import switchboard.gemini_live as gl
from switchboard.audio import MulawToPcm16k, Pcm24kToMulaw, mulaw_to_pcm16, pcm16_to_mulaw, rms
from switchboard.gemini_live import GeminiLiveConnection, GeminiSetupError
from switchboard.prompts import build_instructions
from switchboard.store import utcnow
from switchboard.voice_bridge import VoiceBridge


# ------------------------------------------------------------------- audio
def sine(n, rate, freq=440, amp=0.3):
    return array("h", (int(amp * 32767 * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)))


def test_mulaw_round_trip_is_close():
    src = sine(800, 8000)
    back = mulaw_to_pcm16(pcm16_to_mulaw(src))
    err = max(abs(a - b) for a, b in zip(src, back))
    assert err < 0.04 * 32767


def test_upsample_doubles_and_keeps_level():
    conv = MulawToPcm16k()
    mulaw = pcm16_to_mulaw(sine(160, 8000))
    pcm, level = conv.convert(mulaw)
    assert len(pcm) == 160 * 2 * 2                      # twice the samples, 2 bytes each
    assert 0.18 < level < 0.24                          # a 0.3-amplitude sine has RMS ~0.21


def test_downsample_carries_partial_samples_across_chunks():
    conv = Pcm24kToMulaw()
    pcm = sine(2400, 24000).tobytes()                   # 100 ms at 24 kHz
    out = b"".join(conv.convert(pcm[i:i + 1001]) for i in range(0, len(pcm), 1001))   # odd chunk sizes
    assert len(out) == 800                              # exactly 100 ms at 8 kHz, nothing lost
    assert 0.18 < rms(mulaw_to_pcm16(out)) < 0.24


# ------------------------------------------------------------- fake Gemini
class FakeGeminiWS:
    """In-memory stand-in for the Gemini Live WebSocket. Frames are bytes, as Gemini sends them."""

    def __init__(self, setup_reply=True, close_reason=None):
        self.sent: list[dict] = []
        self.q: asyncio.Queue = asyncio.Queue()
        self.setup_reply, self.close_reason = setup_reply, close_reason
        self.on_message = None           # optional brain: called for each client message

    async def send(self, text):
        msg = json.loads(text)
        self.sent.append(msg)
        if "setup" in msg:
            if self.close_reason:
                self.q.put_nowait(ConnectionClosedError(Close(1008, self.close_reason), None))
            elif self.setup_reply:
                self.push({"setupComplete": {}})
        elif self.on_message:
            await self.on_message(msg)

    async def recv(self):
        item = await self.q.get()
        if isinstance(item, Exception):
            raise item
        return item

    def push(self, msg):
        self.q.put_nowait(json.dumps(msg).encode())

    def drop(self, reason="session ended"):
        self.q.put_nowait(ConnectionClosedError(Close(1011, reason), None))

    async def close(self):
        self.q.put_nowait(ConnectionClosedError(Close(1000, "bye"), None))

    def of(self, key):
        return [m[key] for m in self.sent if key in m]

    # helpers to play the model
    def say(self, text, seconds=0.2):
        pcm = sine(int(24000 * seconds), 24000).tobytes()
        for i in range(0, len(pcm), 4800):
            self.push({"serverContent": {"modelTurn": {"parts": [
                {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(pcm[i:i + 4800]).decode()}}]}}})
        self.push({"serverContent": {"outputTranscription": {"text": text}}})

    def done(self):
        self.push({"serverContent": {"turnComplete": True}})

    def tool(self, call_id, name, args):
        self.push({"toolCall": {"functionCalls": [{"id": call_id, "name": name, "args": args}]}})

    def heard(self, text):
        self.push({"serverContent": {"inputTranscription": {"text": text}}})


def settings_for(model="gemini-3.8-live", **kw):
    s = make_settings(**kw)
    s.gemini_api_key = "test"
    s.gemini_live_model = model
    return s


async def connected(catalog, ws=None, **kw):
    ws = ws or FakeGeminiWS()
    conn = GeminiLiveConnection(ws, settings_for(**kw), catalog)
    await conn.send({"type": "session.update", "session": {"instructions": build_instructions(catalog, catalog.arms["A"])}})
    return conn, ws


async def drain(conn, n=None, timeout=1.0):
    out = []
    try:
        while n is None or len(out) < n:
            ev = await asyncio.wait_for(conn.out.get(), timeout)
            if ev is None:
                break
            out.append(ev)
    except asyncio.TimeoutError:
        pass
    return out


def run(coro):
    asyncio.run(asyncio.wait_for(coro, 15))


# ------------------------------------------------------------- the protocol
def test_setup_message(catalog):
    async def go():
        conn, ws = await connected(catalog)
        setup = ws.of("setup")[0]
        assert setup["model"] == "models/gemini-3.8-live"
        assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
        assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"
        assert "Kestrel Connect" in setup["systemInstruction"]["parts"][0]["text"]
        assert setup["inputAudioTranscription"] == {} and setup["outputAudioTranscription"] == {}
        decls = {d["name"]: d for d in setup["tools"][0]["functionDeclarations"]}
        assert set(decls) == {"submit_qualification", "transfer_call", "end_call", "flag_unclear",
                              "note_off_topic", "wait_for_caller", "note_unmet_demand"}
        assert "parameters" not in decls["wait_for_caller"]                  # Gemini rejects empty objects
        answers = decls["submit_qualification"]["parameters"]["properties"]["answers"]
        assert {"service", "homeowner", "postal_code"} - set(answers["properties"]) == {"postal_code"}
        assert "additionalProperties" not in json.dumps(setup)
        assert all(d["behavior"] == "BLOCKING" for d in decls.values())
        assert (await drain(conn, 1))[0]["type"] == "session.updated"
        await conn.close()
    run(go())


def test_flash_live_model_omits_behavior(catalog):
    async def go():
        conn, ws = await connected(catalog, model="gemini-3.1-flash-live-preview")
        decls = ws.of("setup")[0]["tools"][0]["functionDeclarations"]
        assert all("behavior" not in d for d in decls)
        await conn.close()
    run(go())


def test_setup_rejected_reports_the_reason(catalog):
    async def go():
        with pytest.raises(GeminiSetupError, match="API key not valid"):
            await connected(catalog, ws=FakeGeminiWS(close_reason="API key not valid. Please pass a valid API key."))
    run(go())


def test_setup_timeout(catalog, monkeypatch):
    monkeypatch.setattr(gl, "SETUP_TIMEOUT", 0.2)

    async def go():
        with pytest.raises(GeminiSetupError, match="didn't confirm"):
            await connected(catalog, ws=FakeGeminiWS(setup_reply=False))
    run(go())


def test_audio_in_and_speech_detection(catalog):
    async def go():
        conn, ws = await connected(catalog)
        await drain(conn, 1)
        loud = base64.b64encode(pcm16_to_mulaw(sine(160, 8000))).decode()
        quiet = base64.b64encode(bytes([0xFF] * 160)).decode()
        for _ in range(5):
            await conn.send({"type": "input_audio_buffer.append", "audio": loud})
        for _ in range(30):
            await conn.send({"type": "input_audio_buffer.append", "audio": quiet})
        audio = ws.of("realtimeInput")[0]["audio"]
        assert audio["mimeType"] == "audio/pcm;rate=16000" and len(base64.b64decode(audio["data"])) == 640
        evs = await drain(conn, 2)
        assert [e["type"] for e in evs] == ["input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped"]
        assert evs[1]["ended_ago_ms"] >= 0      # time since the last loud frame (frames arrive instantly here)
        await conn.close()
    run(go())


def test_model_speech_becomes_a_response(catalog):
    async def go():
        conn, ws = await connected(catalog)
        await drain(conn, 1)
        ws.push({"serverContent": {"modelTurn": {"parts": [{"text": "**Planning**", "thought": True}]}}})
        ws.say("Hi there.")
        ws.done()
        evs = await drain(conn)
        types = [e["type"] for e in evs]
        assert types[0] == "response.created" and types[-1] == "response.done"
        deltas = [e for e in evs if e["type"] == "response.output_audio.delta"]
        assert sum(len(base64.b64decode(d["delta"])) for d in deltas) == 1600     # 200 ms at 8 kHz
        assert next(e for e in evs if e["type"] == "response.output_audio_transcript.done")["transcript"] == "Hi there."
        assert "Planning" not in json.dumps(evs)                                 # thoughts are never spoken
        await conn.close()
    run(go())


def test_tool_call_round_trip(catalog):
    async def go():
        conn, ws = await connected(catalog)
        await drain(conn, 1)
        ws.tool("fc1", "transfer_call", {"target": "human"})
        evs = await drain(conn)
        call = next(e for e in evs if e["type"] == "response.function_call_arguments.done")
        assert call["call_id"] == "fc1" and json.loads(call["arguments"]) == {"target": "human"}
        assert evs[-1]["type"] == "response.done"
        await conn.send({"type": "conversation.item.create",
                         "item": {"type": "function_call_output", "call_id": "fc1", "output": '{"ok": true}'}})
        resp = ws.of("toolResponse")[0]["functionResponses"][0]
        assert resp == {"id": "fc1", "name": "transfer_call", "response": {"result": {"ok": True}}}
        await conn.close()
    run(go())


def test_instructions_and_continuation(catalog, monkeypatch):
    monkeypatch.setattr(gl, "CONTINUE_NUDGE_SECONDS", 0.2)

    async def go():
        conn, ws = await connected(catalog)
        await drain(conn, 1)
        await conn.send({"type": "response.create", "response": {"instructions": "Say hello."}})
        turn = ws.of("clientContent")[-1]
        assert turn["turnComplete"] is True and "[Instruction" in turn["turns"][0]["parts"][0]["text"]
        # After a tool result Gemini carries on by itself: no extra message, unless it stays silent.
        ws.tool("fc2", "flag_unclear", {})
        await drain(conn, timeout=0.2)
        await conn.send({"type": "conversation.item.create",
                         "item": {"type": "function_call_output", "call_id": "fc2", "output": "{}"}})
        before = len(ws.of("clientContent"))
        await conn.send({"type": "response.create"})
        assert len(ws.of("clientContent")) == before
        await asyncio.sleep(0.35)
        assert "tell the caller the result" in ws.of("clientContent")[-1]["turns"][0]["parts"][0]["text"]
        await conn.close()
    run(go())


def test_interruption(catalog):
    async def go():
        conn, ws = await connected(catalog)
        await drain(conn, 1)
        ws.say("A long sentence that the caller talks over")
        await drain(conn, timeout=0.2)
        ws.push({"serverContent": {"interrupted": True}})
        evs = await drain(conn, timeout=0.3)
        assert evs[0]["type"] == "input_audio_buffer.speech_started"
        assert evs[-1]["type"] == "response.done" and evs[-1]["response"]["status"] == "cancelled"
        await conn.close()
    run(go())


def test_caller_words_are_reported_even_if_gemini_stays_quiet(catalog, monkeypatch):
    monkeypatch.setattr(gl, "TRANSCRIPT_SETTLE_SECONDS", 0.2)

    async def go():
        conn, ws = await connected(catalog)
        await drain(conn, 1)
        ws.heard(" Okay,")
        ws.heard(" bye.")
        evs = await drain(conn, timeout=0.5)
        done = [e for e in evs if e["type"] == "conversation.item.input_audio_transcription.completed"]
        assert [d["transcript"] for d in done] == ["Okay, bye."]
        await conn.close()
    run(go())


def test_notes_are_added_quietly_or_with_the_next_reply(catalog):
    async def go():
        conn, ws = await connected(catalog)
        await drain(conn, 1)
        note = {"type": "conversation.item.create",
                "item": {"type": "message", "role": "system", "content": [{"type": "input_text", "text": "[System note: wrap up]"}]}}
        await conn.send(note)
        await asyncio.sleep(0.15)
        quiet = ws.of("clientContent")[-1]
        assert quiet["turnComplete"] is False and "wrap up" in quiet["turns"][0]["parts"][0]["text"]
        await conn.send({**note, "item": {**note["item"], "content": [{"type": "input_text", "text": "[System note: still there?]"}]}})
        await conn.send({"type": "response.create"})
        combined = ws.of("clientContent")[-1]
        assert combined["turnComplete"] is True and "still there?" in combined["turns"][0]["parts"][0]["text"]
        await conn.close()
    run(go())


# ------------------------------------------------- full calls via the engine
class GeminiCall:
    def __init__(self, catalog, store, brain=None, **settings):
        self.tw, self.tel, self.ws = FakeTwilio(), FakeTelephony(), FakeGeminiWS()
        self.store, self.sid = store, "CAgem"
        self.ws.on_message = brain
        s = settings_for(**settings)
        store.create_call(self.sid, started_at=utcnow(), caller_hash="h", caller_masked="x", variant="A",
                          prompt_version="A.2", config_fingerprint="f")
        self.conn = GeminiLiveConnection(self.ws, s, catalog)

        async def connect():
            return self.conn
        self.bridge = VoiceBridge(self.tw, settings=s, catalog=catalog, store=store, telephony=self.tel,
                                  connect_realtime=connect, wallclock=lambda: WEEKDAY_MORNING, tick_seconds=0.02)

    async def start(self):
        self.task = asyncio.create_task(self.bridge.run())
        self.tw.push({"event": "start", "start": {"callSid": self.sid, "streamSid": "MZ"}})

    def echo_marks(self):
        for m in self.tw.events("mark"):
            self.tw.push({"event": "mark", "mark": {"name": m["mark"]["name"]}})

    async def end(self):
        self.tw.push({"event": "stop"})
        return await asyncio.wait_for(self.task, 3)


def texts_sent(ws):
    return [t["parts"][0]["text"] for c in ws.of("clientContent") for t in c["turns"]]


def test_full_gemini_call_qualify_and_transfer(catalog, store):
    async def brain(msg):
        ws = call.ws
        if "clientContent" in msg and "Say exactly" in msg["clientContent"]["turns"][0]["parts"][0]["text"]:
            ws.say("Thanks for calling Kestrel Connect. I'm an AI assistant. What can I help you find today?")
            ws.done()
        if "toolResponse" in msg:
            r = msg["toolResponse"]["functionResponses"][0]
            if r["name"] == "submit_qualification":
                assert r["response"]["result"]["status"] == "matched"
                ws.say("Summit Ridge Roofing can help. Shall I connect you now?")
                ws.done()
            elif r["name"] == "transfer_call":
                ws.say("Goodbye!")            # Gemini carrying on after the goodbye: must not be played
                ws.done()

    call = GeminiCall(catalog, store, brain)

    async def go():
        await call.start()
        await until(lambda: call.tw.events("mark"))
        call.echo_marks()
        await until(lambda: call.bridge.exposed)
        call.ws.heard(" My roof is leaking, I own the house in V8W 2Y2, within two weeks.")
        call.ws.tool("c1", "submit_qualification", {"vertical": "home_services", "location": "V8W 2Y2",
                                                    "answers": {"service": "roofing", "homeowner": "yes",
                                                                "timeline": "within 2 weeks"}})
        await until(lambda: len(call.tw.events("mark")) == 2)
        call.echo_marks()
        call.ws.heard(" Yes please.")
        call.ws.say("Great, connecting you now.")
        call.ws.tool("c2", "transfer_call", {"target": "buyer"})
        await until(lambda: call.bridge.final_mark)
        media_before = len(call.tw.events("media"))
        await asyncio.sleep(0.2)                                  # the extra "Goodbye!" arrives meanwhile
        assert len(call.tw.events("media")) == media_before      # ...and is never sent to the caller
        call.echo_marks()
        await until(lambda: call.tel.actions)
        assert call.tel.actions == [("transfer", "buyer", "Summit Ridge Roofing")]
        assert await call.end() == "transferred_buyer"
        kinds = [(e["kind"], e["text"]) for e in store.events("CAgem")]
        assert ("caller", "My roof is leaking, I own the house in V8W 2Y2, within two weeks.") in kinds
        assert ("bot", "Summit Ridge Roofing can help. Shall I connect you now?") in kinds
        assert not any(t == "Goodbye!" for k, t in kinds if k == "bot")
        assert store.get_call("CAgem")["buyer_id"] == "summit-ridge-roofing"
    run(go())


def test_gemini_caller_who_says_bye_is_let_go(catalog, store, monkeypatch):
    monkeypatch.setattr(gl, "TRANSCRIPT_SETTLE_SECONDS", 0.2)
    import switchboard.voice_bridge as vb
    monkeypatch.setattr(vb, "EXIT_GRACE_SECONDS", 0.1)

    async def brain(msg):
        if "clientContent" in msg:
            text = msg["clientContent"]["turns"][0]["parts"][0]["text"]
            if "Say exactly" in text:
                call.ws.say("Thanks for calling. I'm an AI assistant.")
                call.ws.done()
            elif "Don't ask anything else" in text:
                call.ws.say("No problem, take care. Goodbye!")
                call.ws.done()

    call = GeminiCall(catalog, store, brain)

    async def go():
        await call.start()
        await until(lambda: call.tw.events("mark"))
        call.echo_marks()
        await until(lambda: call.bridge.exposed)
        call.ws.heard(" Okay, bye.")                          # Gemini doesn't answer (proactive audio)
        await until(lambda: len(call.tw.events("mark")) == 2, timeout=3)
        call.echo_marks()
        await until(lambda: call.tel.actions)
        assert call.tel.actions == [("hang_up",)]
        assert await call.end() == "caller_request"
        assert "exit_forced" in store.get_call("CAgem")["flags"]
    run(go())


def test_gemini_dropping_mid_call_ends_politely_with_the_reason(catalog, store):
    async def brain(msg):
        if "clientContent" in msg:
            call.ws.say("Hello, I'm an AI assistant.")
            call.ws.done()

    call = GeminiCall(catalog, store, brain)

    async def go():
        await call.start()
        await until(lambda: call.tw.events("mark"))
        call.ws.drop("Quota exceeded")
        await until(lambda: call.tel.actions)
        assert call.tel.actions[0][0] == "apologize"
        assert await call.end() == "error"
        assert any("Quota exceeded" in json.dumps(e["data"] or {}) for e in store.events("CAgem"))
    run(go())


def test_gemini_rejecting_the_key_tells_the_caller_why(catalog, store):
    call = GeminiCall(catalog, store)
    call.ws.close_reason = "API key not valid"

    async def go():
        await call.start()
        assert await asyncio.wait_for(call.task, 3) == "error"
        assert call.tel.actions == [("apologize",)]
        assert "API key not valid" in store.get_call("CAgem")["end_reason"]
    run(go())
