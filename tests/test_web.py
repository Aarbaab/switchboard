"""Browser channel: web voice calls over the same bridge, typed calls, scenario player."""
import asyncio
import base64
import json
import time

from fastapi.testclient import TestClient

from switchboard.server import create_app
from switchboard.settings import Settings

AUDIO = base64.b64encode(b"\xff" * 160).decode()


class AutoRealtime:
    """Fake voice model: answers every response.create with one spoken line."""

    def __init__(self):
        self.sent = []
        self.q = None
        self.n = 0

    def _queue(self):
        if self.q is None:
            self.q = asyncio.Queue()
        return self.q

    async def send(self, ev):
        self.sent.append(ev)
        if ev["type"] == "response.create":
            self.n += 1
            text = (ev.get("response") or {}).get("instructions", "Okay.")
            text = "Thanks for calling Kestrel Connect. I'm an AI assistant." if self.n == 1 else "Connecting you now."
            q = self._queue()
            q.put_nowait({"type": "response.created"})
            q.put_nowait({"type": "response.output_audio_transcript.delta", "item_id": f"i{self.n}", "delta": text[:10]})
            q.put_nowait({"type": "response.output_audio.delta", "item_id": f"i{self.n}", "delta": AUDIO})
            q.put_nowait({"type": "response.output_audio_transcript.done", "item_id": f"i{self.n}", "transcript": text})
            q.put_nowait({"type": "response.done", "response": {"output": []}})

    async def events(self):
        q = self._queue()
        while True:
            ev = await q.get()
            if ev is None:
                return
            yield ev

    async def close(self):
        self._queue().put_nowait(None)


def make(store, catalog, **kw):
    s = Settings()
    s.openai_api_key = "test"
    s.text_api_key = ""
    s.seed_synthetic_history = False
    s.dashboard_password = ""
    s.twilio_account_sid = ""
    for k, v in kw.items():
        setattr(s, k, v)
    rt = AutoRealtime()

    async def connect():
        return rt
    return TestClient(create_app(s, store=store, catalog=catalog, connect_realtime=connect)), rt


def recv_until(ws, pred, limit=200):
    seen = []
    for _ in range(limit):
        msg = json.loads(ws.receive_text())
        seen.append(msg)
        if pred(msg):
            return msg, seen
    raise AssertionError("message not received")


def test_web_voice_call_end_to_end(store, catalog):
    client, rt = make(store, catalog)
    r = client.post("/api/web-call", json={"variant": "B"}).json()
    sid = r["call_sid"]
    assert r["variant"] == "B" and store.get_call(sid)["channel"] == "web_voice"
    with client.websocket_connect("/web/media") as ws:
        ws.send_text(json.dumps({"event": "start", "start": {"callSid": sid, "streamSid": "web"}}))
        mark, seen = recv_until(ws, lambda m: m["event"] == "mark")
        assert any(m["event"] == "media" for m in seen)
        # Captions travel with the audio: a "start" before the first audio, then words tagged with
        # how much audio had arrived, so the page can reveal them as they're heard.
        kinds = [m["event"] if m["event"] != "caption" else "caption:" + m["type"] for m in seen]
        assert "caption:start" in kinds and "caption:delta" in kinds
        assert kinds.index("caption:start") < kinds.index("media")
        deltas = [m for m in seen if m["event"] == "caption" and m["type"] == "delta"]
        assert all(isinstance(d["audio_ms"], int) for d in deltas)
        ws.send_text(json.dumps({"event": "mark", "mark": mark["mark"]}))
        ws.send_text(json.dumps({"event": "dtmf", "dtmf": {"digit": "0"}}))
        mark2, _ = recv_until(ws, lambda m: m["event"] == "mark")
        ws.send_text(json.dumps({"event": "mark", "mark": mark2["mark"]}))
        control, _ = recv_until(ws, lambda m: m["event"] == "control")
        assert control["action"] == "transfer" and control["target"] == "human"
        ws.send_text(json.dumps({"event": "stop"}))
        ended, _ = recv_until(ws, lambda m: m.get("type") == "ended")
        assert ended["outcome"] == "transferred_human"
    call = store.get_call(sid)
    assert call["outcome"] == "transferred_human" and call["metrics"]["escalation_reason"] == "pressed_0"


def test_web_call_needs_key_and_respects_kill_switch(store, catalog):
    client, _ = make(store, catalog, openai_api_key="")
    assert client.post("/api/web-call", json={}).status_code == 400
    client, _ = make(store, catalog)
    client.post("/api/kill-switch", json={"on": True})
    assert client.post("/api/web-call", json={}).status_code == 503


def test_catalog_and_phone_optional(store, catalog):
    client, _ = make(store, catalog, validate_twilio_signature=False)
    c = client.get("/api/catalog").json()
    assert c["voice_ready"] and not c["phone_ready"] and "home_services" in c["verticals"]
    twiml = client.post("/twilio/voice", data={"CallSid": "CAx", "From": "+1250"}).text
    assert "configured" in twiml                               # phone line politely refuses without Twilio
    assert client.get("/").status_code == 200


class FakeChat:
    """Scripted chat model for typed calls and scenarios."""

    def __init__(self):
        from types import SimpleNamespace as NS
        self.NS = NS
        self.chat = NS(completions=NS(create=self.create))

    def create(self, model, messages, temperature, tools=None, **kw):
        NS = self.NS
        if messages[0]["content"].startswith("You are role-playing"):
            return NS(choices=[NS(message=NS(content="[HANGS UP]", tool_calls=None))])
        last = messages[-1]
        if last["role"] == "user" and "wrong number" in last["content"]:
            call = NS(id="t1", function=NS(name="end_call", arguments='{"reason":"wrong_number"}'))
            return NS(choices=[NS(message=NS(content="No problem, goodbye!", tool_calls=[call]))])
        return NS(choices=[NS(message=NS(content="How can I help?", tool_calls=None))])


def test_typed_call_and_scenario_player(store, catalog, monkeypatch):
    import switchboard.server as server_mod
    monkeypatch.setattr(server_mod, "make_text_client", lambda s: FakeChat())
    client, _ = make(store, catalog, text_api_key="x")
    r = client.post("/api/text-call", json={"variant": "A"}).json()
    assert r["turns"][0]["who"] == "bot"
    sid = r["call_sid"]
    r2 = client.post(f"/api/text-call/{sid}/say", json={"text": "hello"}).json()
    assert not r2["done"] and r2["turns"][-1]["text"] == "How can I help?"
    r3 = client.post(f"/api/text-call/{sid}/say", json={"text": "sorry, wrong number"}).json()
    assert r3["done"] and r3["outcome"] == "wrong_number"
    assert store.get_call(sid)["status"] == "completed" and store.get_call(sid)["channel"] == "web_text"

    scen = client.get("/api/scenarios").json()
    assert len(scen) >= 30
    run = client.post("/api/scenario-play", json={"id": "hangs_up_midway"}).json()
    for _ in range(100):
        st = client.get(f"/api/scenario-play/{run['run_id']}").json()
        if st["status"] == "done":
            break
        time.sleep(0.02)
    assert st["status"] == "done" and st["result"]["outcome"] == "caller_hung_up" and st["result"]["passed"]
