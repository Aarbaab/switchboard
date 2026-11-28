"""Gemini's native text API behind the small slice of the OpenAI client the app uses.

Why not Gemini's OpenAI-compatible endpoint? Google AI Studio now issues "auth keys"
(starting "AQ.") instead of the older "AIza" keys, and developers report that the
OpenAI-compatible endpoint rejects them while the native endpoint accepts them. So
typed calls, Browser voice, the scenario runner and check_setup talk to the native
`generateContent` endpoint, with the key in the `x-goog-api-key` header.

Only what TextCall needs is implemented:
    client.chat.completions.create(model=..., messages=[...], temperature=..., tools=[...])
        -> .choices[0].message.content / .tool_calls[i].id / .function.name / .function.arguments

Gemini 3 models attach a "thought signature" to function calls, which must be sent back
on the next request. The client remembers each call's signature by its tool-call id and
replays it; for history it didn't produce, it uses the documented skip value.
"""
from __future__ import annotations

import itertools
import json
import threading
from types import SimpleNamespace as NS

import httpx

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
SKIP_SIGNATURE = "skip_thought_signature_validator"


class GeminiError(Exception):
    """An HTTP error from Gemini. `status_code` and `response` match what text_agent's error helpers read."""

    def __init__(self, status_code: int, message: str, response: httpx.Response | None = None):
        super().__init__(f"{status_code}: {message}")
        self.status_code = status_code
        self.response = response


class APIConnectionError(Exception):
    """Couldn't reach Gemini (same name as the OpenAI client's, so the error helpers treat it alike)."""


class APITimeoutError(APIConnectionError):
    pass


def _tool_declarations(tools: list[dict]) -> list[dict]:
    from .catalog import get_catalog
    from .gemini_live import function_declarations
    plain = [t["function"] if t.get("type") == "function" else t for t in tools]
    return function_declarations(plain, get_catalog(), blocking=False)


class GeminiTextClient:
    def __init__(self, api_key: str, *, base_url: str = BASE_URL, timeout: float = 60.0,
                 transport: httpx.BaseTransport | None = None, thinking_level: str | None = "low"):
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport,
                                  headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})
        self._signatures: dict[str, str] = {}     # tool-call id -> thought signature
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._decls: dict[tuple, list[dict]] = {}
        # Phone replies are short: a low thinking level makes them several times faster. If a model
        # doesn't accept the setting, the client drops it and carries on.
        self.thinking_level = thinking_level
        self.chat = NS(completions=NS(create=self.create))

    # ------------------------------------------------------------ request
    def _contents(self, messages: list[dict]) -> tuple[dict | None, list[dict]]:
        system_parts, contents = [], []
        names: dict[str, str] = {}

        def add(role: str, part: dict) -> None:
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": role, "parts": [part]})

        for m in messages:
            role, text = m.get("role"), m.get("content") or ""
            if role == "system":
                system_parts.append({"text": text})
            elif role == "user":
                add("user", {"text": text or " "})
            elif role == "assistant":
                if text:
                    add("model", {"text": text})
                for i, call in enumerate(m.get("tool_calls") or []):
                    fn = call["function"]
                    names[call["id"]] = fn["name"]
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    part = {"functionCall": {"name": fn["name"], "args": args if isinstance(args, dict) else {}}}
                    with self._lock:
                        sig = self._signatures.get(call["id"])
                    if sig or i == 0:                 # the first call of a turn always carries a signature
                        part["thoughtSignature"] = sig or SKIP_SIGNATURE
                    add("model", part)
            elif role == "tool":
                try:
                    result = json.loads(text)
                except (json.JSONDecodeError, TypeError):
                    result = text
                add("user", {"functionResponse": {"name": names.get(m.get("tool_call_id"), "tool"),
                                                  "response": result if isinstance(result, dict) else {"result": result}}})
        if contents and contents[0]["role"] != "user":   # Gemini expects the conversation to open with the user
            contents.insert(0, {"role": "user", "parts": [{"text": "(The call has just connected.)"}]})
        return ({"parts": system_parts} if system_parts else None), contents

    def create(self, model: str, messages: list[dict], temperature: float | None = None,
               tools: list[dict] | None = None, max_tokens: int | None = None, **_ignored) -> NS:
        system, contents = self._contents(messages)
        body: dict = {"contents": contents}
        if system:
            body["systemInstruction"] = system
        config = {}
        if temperature is not None:
            config["temperature"] = temperature
        if max_tokens:
            config["maxOutputTokens"] = max_tokens
        if self.thinking_level:
            config["thinkingConfig"] = {"thinkingLevel": self.thinking_level}
        if config:
            body["generationConfig"] = config
        if tools:
            key = tuple((t.get("function") or t).get("name") for t in tools)
            if key not in self._decls:
                self._decls[key] = _tool_declarations(tools)
            body["tools"] = [{"functionDeclarations": self._decls[key]}]
        model = model.removeprefix("models/")
        r = self._post(model, body)
        if r.status_code == 400 and "thinking" in r.text.lower() and "thinkingConfig" in config:
            self.thinking_level = None                 # this model doesn't take a thinking level
            config.pop("thinkingConfig")
            if not config:
                body.pop("generationConfig", None)
            r = self._post(model, body)
        if r.status_code >= 400:
            try:
                message = r.json().get("error", {}).get("message", r.text)
            except ValueError:
                message = r.text
            raise GeminiError(r.status_code, message[:500], r)
        return self._message(r.json())

    def _post(self, model: str, body: dict) -> httpx.Response:
        try:
            return self._http.post(f"/models/{model}:generateContent", json=body)
        except httpx.TimeoutException as exc:
            raise APITimeoutError(str(exc)) from exc
        except httpx.HTTPError as exc:
            raise APIConnectionError(str(exc)) from exc

    # ----------------------------------------------------------- response
    def _message(self, data: dict) -> NS:
        cands = data.get("candidates") or []
        parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
        texts, calls = [], []
        for p in parts:
            if p.get("thought"):
                continue                               # the model's private reasoning is never spoken
            if "functionCall" in p:
                fc = p["functionCall"]
                call_id = fc.get("id") or f"gem_{next(self._ids)}"
                if p.get("thoughtSignature"):
                    with self._lock:
                        self._signatures[call_id] = p["thoughtSignature"]
                calls.append(NS(id=call_id, type="function",
                                function=NS(name=fc.get("name", ""), arguments=json.dumps(fc.get("args") or {}))))
            elif p.get("text"):
                texts.append(p["text"])
        if not parts and not cands and data.get("promptFeedback", {}).get("blockReason"):
            texts.append("Sorry, I can't help with that. Is there something else I can help you find?")
        text = "".join(texts).strip() or None
        return NS(choices=[NS(message=NS(content=text, tool_calls=calls or None), finish_reason="stop")])
