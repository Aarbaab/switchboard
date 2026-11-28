"""The native Gemini text client: request shape, thought signatures, errors, and a full typed call."""
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_text_agent import NOW  # noqa: E402

from switchboard.gemini_text import GeminiError, GeminiTextClient, SKIP_SIGNATURE  # noqa: E402
from switchboard.settings import Settings  # noqa: E402
from switchboard.text_agent import TextCall, describe_model_error, is_retryable, make_text_client  # noqa: E402
from switchboard.tools import chat_tool_schemas  # noqa: E402


def reply(*parts, status=200):
    return httpx.Response(status, json={"candidates": [{"content": {"role": "model", "parts": list(parts)}}]})


class FakeGemini:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request, json.loads(request.content)))
        return self.replies.pop(0)


def client(fake):
    return GeminiTextClient("AQ.test-key", transport=httpx.MockTransport(fake))


def test_key_goes_in_the_header_and_the_request_is_native():
    fake = FakeGemini([reply({"text": "Hi there"})])
    msg = client(fake).chat.completions.create(model="gemini-3.8-flash", temperature=0.3, tools=chat_tool_schemas(),
                                                messages=[{"role": "system", "content": "Be nice."},
                                                          {"role": "assistant", "content": "Hello, how can I help?"},
                                                          {"role": "user", "content": "My roof leaks"}]).choices[0].message
    req, body = fake.requests[0]
    assert req.headers["x-goog-api-key"] == "AQ.test-key" and "key=" not in str(req.url)
    assert str(req.url).endswith("/models/gemini-3.8-flash:generateContent")
    assert body["systemInstruction"] == {"parts": [{"text": "Be nice."}]}
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]   # opens with the user
    names = {d["name"] for d in body["tools"][0]["functionDeclarations"]}
    assert {"submit_qualification", "end_call", "note_unmet_demand"} <= names
    assert body["generationConfig"]["temperature"] == 0.3
    assert msg.content == "Hi there" and msg.tool_calls is None


def test_thought_signatures_are_replayed_and_thoughts_are_never_spoken():
    fake = FakeGemini([
        reply({"text": "secret reasoning", "thought": True},
              {"functionCall": {"name": "wait_for_caller", "args": {}}, "thoughtSignature": "SIG-1"}),
        reply({"text": "Sure, take your time."}),
    ])
    c = client(fake)
    m1 = c.chat.completions.create(model="m", messages=[{"role": "user", "content": "hold on"}], tools=chat_tool_schemas()).choices[0].message
    assert m1.content is None and m1.tool_calls[0].function.name == "wait_for_caller"
    call = m1.tool_calls[0]
    history = [{"role": "user", "content": "hold on"},
               {"role": "assistant", "content": "", "tool_calls": [{"id": call.id, "type": "function",
                                                                   "function": {"name": call.function.name, "arguments": call.function.arguments}}]},
               {"role": "tool", "tool_call_id": call.id, "content": json.dumps({"ok": True})}]
    c.chat.completions.create(model="m", messages=history, tools=chat_tool_schemas())
    contents = fake.requests[1][1]["contents"]
    assert contents[1]["parts"][0]["thoughtSignature"] == "SIG-1"
    assert contents[2]["parts"][0]["functionResponse"] == {"name": "wait_for_caller", "response": {"ok": True}}


def test_history_it_did_not_produce_uses_the_skip_signature():
    fake = FakeGemini([reply({"text": "ok"})])
    history = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "", "tool_calls": [
                   {"id": "x1", "type": "function", "function": {"name": "flag_unclear", "arguments": "{}"}},
                   {"id": "x2", "type": "function", "function": {"name": "note_off_topic", "arguments": "{}"}}]},
               {"role": "tool", "tool_call_id": "x1", "content": "{}"},
               {"role": "tool", "tool_call_id": "x2", "content": "{}"}]
    client(fake).chat.completions.create(model="m", messages=history)
    model_parts = fake.requests[0][1]["contents"][1]["parts"]
    assert model_parts[0]["thoughtSignature"] == SKIP_SIGNATURE and "thoughtSignature" not in model_parts[1]
    assert len(fake.requests[0][1]["contents"][2]["parts"]) == 2      # both results in one user turn


def test_errors_read_like_the_openai_client():
    for status, words in [(429, "rate limit"), (401, "rejected the API key"), (404, "wasn't found")]:
        fake = FakeGemini([httpx.Response(status, json={"error": {"message": "nope"}})])
        try:
            client(fake).chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])
        except GeminiError as exc:
            assert words in describe_model_error(exc)
            assert is_retryable(exc) is (status == 429)
        else:
            raise AssertionError("expected an error")

    def offline(request):
        raise httpx.ConnectError("no network")
    try:
        GeminiTextClient("k", transport=httpx.MockTransport(offline)).chat.completions.create(
            model="m", messages=[{"role": "user", "content": "hi"}])
    except Exception as exc:
        assert "internet" in describe_model_error(exc) and is_retryable(exc)


def test_a_gemini_key_gets_the_native_client(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AQ.abc")
    for k in ("OPENAI_API_KEY", "TEXT_API_KEY", "TEXT_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    assert isinstance(make_text_client(Settings()), GeminiTextClient)


def test_full_typed_call_through_native_gemini(catalog, store):
    args = {"vertical": "home_services", "location": "V8W 2Y2",
            "answers": {"service": "roofing", "homeowner": "yes", "timeline": "within 2 weeks"}}
    fake = FakeGemini([
        reply({"text": "Do you own the home, and how soon do you need someone?"}),
        reply({"functionCall": {"name": "submit_qualification", "args": args}, "thoughtSignature": "S1"}),
        reply({"text": "Summit Ridge Roofing can help. Shall I connect you?"}),
        reply({"text": "Connecting you now."}, {"functionCall": {"name": "transfer_call", "args": {"target": "buyer"}},
                                                "thoughtSignature": "S2"}),
    ])
    call = TextCall(client(fake), "gemini-3.8-flash", catalog, store, now=NOW)
    call.caller_says("My roof is leaking, I'm in Victoria, V8W 2Y2.")
    call.caller_says("Yes I own it, within two weeks.")
    call.caller_says("Yes please.")
    assert call.outcome == "transferred_buyer"
    assert call.record()["buyer_id"] == "summit-ridge-roofing"
    sent = json.dumps(fake.requests[2][1])
    assert '"thoughtSignature": "S1"' in sent and "functionResponse" in sent


def test_low_thinking_is_requested_and_dropped_if_the_model_refuses():
    fake = FakeGemini([httpx.Response(400, json={"error": {"message": "Thinking level is not supported for this model."}}),
                       reply({"text": "hi"}), reply({"text": "again"})])
    c = client(fake)
    assert c.chat.completions.create(model="m", messages=[{"role": "user", "content": "x"}]).choices[0].message.content == "hi"
    assert fake.requests[0][1]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert "generationConfig" not in fake.requests[1][1]
    c.chat.completions.create(model="m", messages=[{"role": "user", "content": "y"}])
    assert "generationConfig" not in fake.requests[2][1]          # remembered for the rest of the session


def test_files_are_read_as_utf8():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    html = (root / "switchboard" / "dashboard" / "index.html").read_text(encoding="utf-8")
    assert "·" in html                       # would show as "Â·" if read as Windows-1252
    for py in ["switchboard/catalog.py", "switchboard/server.py", "scripts/run_scenarios.py"]:
        src = (root / py).read_text(encoding="utf-8")
        assert ".read_text()" not in src, py
