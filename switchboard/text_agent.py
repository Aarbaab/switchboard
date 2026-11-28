"""Text-mode version of a call, for the scenario test suite and the console.

Same instructions, same tools, same deterministic executor and the same
ending rules as the phone bridge. Only the transport differs: text in and
out instead of audio. (It tests the prompt and the logic. The voice model's
audio behaviour, such as barge-in and timing, is covered by tests/test_bridge.py.)
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .catalog import Catalog
from .pii import SENSITIVE, redact
from .guardrails import is_exit_request, mentions_distress, mentions_emergency, similar_lines
from .language import LanguageTracker
from .prompts import REPROMPT_NOTE, WRAPUP_NOTE, build_instructions, closing_instruction
from .store import Store
from .tools import Action, CallContext, ToolExecutor, chat_tool_schemas, closing_kind

log = logging.getLogger("switchboard")

PRESS_ZERO = "[PRESSES 0]"
SILENT = "[SILENT]"
HANG_UP = "[HANGS UP]"


def make_text_client(settings):
    """The chat client: Gemini's native API for a Gemini key (it accepts the new "AQ." keys),
    otherwise an OpenAI-compatible client (OpenAI by default; OpenRouter via TEXT_BASE_URL)."""
    if settings.text_provider == "gemini":
        from .gemini_text import GeminiTextClient
        return GeminiTextClient(settings.text_api_key)
    from openai import OpenAI

    kwargs = {"api_key": settings.text_api_key}
    if settings.text_base_url:
        kwargs["base_url"] = settings.text_base_url
    return OpenAI(**kwargs)


def _status(exc: Exception) -> int | None:
    return getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)


def is_retryable(exc: Exception) -> bool:
    status = _status(exc)
    if status in (408, 409, 429) or (status is not None and status >= 500):
        return True
    return type(exc).__name__ in ("APIConnectionError", "APITimeoutError", "RateLimitError", "InternalServerError")


def _retry_after_seconds(exc: Exception) -> float | None:
    try:
        return float(exc.response.headers.get("retry-after"))
    except Exception:
        return None


def describe_model_error(exc: Exception) -> str:
    """A plain-English reason for a failed text-model call."""
    status, name = _status(exc), type(exc).__name__
    if status == 429 or name == "RateLimitError":
        return ("The text model's rate limit was reached (free tiers allow only a few requests a minute). "
                "Wait a minute and try again.")
    if status in (401, 403) or name in ("AuthenticationError", "PermissionDeniedError"):
        return "The text model rejected the API key. Check the key in .env."
    if status == 404 or name == "NotFoundError":
        return "The text model name wasn't found. Check TEXT_MODEL / GEMINI_TEXT_MODEL in .env."
    if name in ("APIConnectionError", "APITimeoutError"):
        return "Couldn't reach the text model. Check the internet connection."
    return f"The text model failed ({name})."


def _note(text: str) -> dict:
    """Mid-call notes go in as user-role messages marked as coming from the phone system: every provider
    accepts that (some reject system messages after the first), and the prompt explains the marker."""
    return {"role": "user", "content": text}


def _neutralize(text: str) -> str:
    """A caller can't pretend to be the phone system by typing its markers."""
    return text.replace("[Instruction", "(Instruction").replace("[System note", "(System note")


@dataclass
class Turn:
    who: str          # caller | bot | tool | system
    text: str
    data: dict | None = None


@dataclass
class TextCall:
    client: object                     # openai.OpenAI
    model: str
    catalog: Catalog
    store: Store
    variant: str = "A"
    call_sid: str = "TXT-1"
    caller_hash: str = "text-caller"
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    max_unclear_turns: int = 2
    max_silence_reprompts: int = 2
    temperature: float = 0.3
    channel: str = "scenario"
    max_caller_turns: int = 40          # the typed equivalent of the voice line's time limit
    retry_delays: tuple = (1.5, 4.0)    # retries for rate limits, timeouts and server errors

    def __post_init__(self):
        arm = self.catalog.arms[self.variant]
        self.arm = arm
        self.store.create_call(self.call_sid, started_at=self.now, caller_hash=self.caller_hash,
                               caller_masked="text", variant=self.variant, prompt_version=arm.prompt_version,
                               config_fingerprint=self.catalog.fingerprint, status="in_progress",
                               channel=self.channel)
        self.turn_count = 0
        self.ctx = CallContext(self.call_sid, self.caller_hash, now=lambda: self.now,
                               elapsed=lambda: float(self.turn_count))
        self.executor = ToolExecutor(self.catalog, self.store, self.ctx, max_unclear_turns=self.max_unclear_turns)
        self.messages: list[dict] = [
            {"role": "system", "content": build_instructions(self.catalog, arm)},
            {"role": "assistant", "content": arm.greeting},
        ]
        self.transcript: list[Turn] = [Turn("bot", arm.greeting)]
        self.silences = 0
        self.outcome: str | None = None
        self.flags: set[str] = set()
        self.lang = LanguageTracker()
        self.language: str | None = None
        self.note = ""                     # what the call is waiting for, e.g. a rate-limit retry

    def _flag(self, name: str) -> None:
        self.flags.add(name)
        self.store.add_flag(self.call_sid, name)      # visible on the live panel straight away

    @property
    def done(self) -> bool:
        return self.outcome is not None

    # -------------------------------------------------------------- model
    def _complete(self, messages: list[dict], tools: bool = True):
        kwargs = {"model": self.model, "messages": messages, "temperature": self.temperature}
        if tools:
            kwargs["tools"] = chat_tool_schemas()
        delays = list(self.retry_delays)
        while True:
            try:
                return self.client.chat.completions.create(**kwargs).choices[0].message
            except Exception as exc:
                if not delays or not is_retryable(exc) or self.done:
                    raise
                wait = delays.pop(0)
                retry_after = _retry_after_seconds(exc)
                pause = min(max(wait, retry_after or 0), 10)
                self.note = f"The text model is busy ({describe_model_error(exc).split('.')[0].lower()}). Retrying in {pause:.0f}s…"
                log.warning("%s", self.note)
                time.sleep(pause)
                self.note = ""

    def _say(self, text: str | None) -> None:
        if not text:
            return
        self.messages.append({"role": "assistant", "content": text})
        self.transcript.append(Turn("bot", text))
        if SENSITIVE & set(redact(text)[1]):
            self._flag("bot_repeated_pii")

    def _finish(self, action: Action, spoke: bool) -> None:
        if not spoke or not action.already_spoke:
            instruction = closing_instruction(closing_kind(action), action.detail)
            msg = self._complete(self.messages + [_note(f"[Instruction from the phone system, not the caller] {instruction}")],
                                 tools=False)
            if self.done:                       # the caller hung up while we were writing the goodbye
                return
            self._say(msg.content)
        if self.done:
            return
        self.outcome = action.outcome
        self.transcript.append(Turn("system", f"call ended: {action.kind} -> {action.outcome}"))

    def hang_up(self) -> None:
        """The caller left. Safe to call at any time, from any thread, even mid-reply."""
        if not self.done:
            self.outcome = "caller_hung_up"
            self.transcript.append(Turn("system", "call ended: caller hung up -> caller_hung_up"))

    # ------------------------------------------------------------ a turn
    def caller_says(self, text: str) -> None:
        """Feed one caller turn; the agent responds (possibly with tools)."""
        if self.done:
            return
        self.turn_count += 1
        text = text.strip()
        if HANG_UP in text:
            self.transcript.append(Turn("caller", text))
            self.outcome = "caller_hung_up"
            return
        if self.turn_count > self.max_caller_turns:
            self.messages.append(_note(WRAPUP_NOTE))
            self._finish(Action("end", "ended_max_duration", already_spoke=False), spoke=False)
            return
        if PRESS_ZERO in text:
            self.transcript.append(Turn("caller", "[pressed 0]"))
            self._finish(Action("transfer_human", "transferred_human", already_spoke=False), spoke=False)
            return
        if not text or SILENT in text:
            self.silences += 1
            self.transcript.append(Turn("caller", "[silence]"))
            if self.silences > self.max_silence_reprompts:
                self._finish(Action("end", "ended_silence", already_spoke=False), spoke=False)
                return
            self.messages.append(_note(REPROMPT_NOTE))
        else:
            self.silences = 0
            safe, found = redact(text)
            if SENSITIVE & set(found):
                self._flag("caller_shared_pii")
            if mentions_emergency(text):
                self._flag("emergency_mentioned")
            if mentions_distress(text):
                self._flag("distress_mentioned")
            self.transcript.append(Turn("caller", safe))
            self.messages.append({"role": "user", "content": _neutralize(text)})
            self.lang.add(text)
            if self.lang.language and self.lang.language != self.language:
                self.language = self.lang.language
                self.store.update_call(self.call_sid, language=self.language)
                if self.language == "other":
                    self._flag("other_language")
        wants_out = is_exit_request(text)

        self._agent_turn()
        # The caller asked to leave and the agent didn't end the call: the system does.
        if wants_out and not self.done:
            self._flag("exit_forced")
            self.transcript.append(Turn("system", "caller asked to leave; the system is ending the call"))
            self._finish(Action("end", "caller_request", detail="exit", already_spoke=False), spoke=False)

    def _agent_turn(self) -> None:
        for _ in range(6):                      # tool rounds within one agent turn
            msg = self._complete(self.messages)
            if self.done:                       # hung up while the model was thinking
                return
            entry = {"role": "assistant", "content": msg.content or ""}
            calls = msg.tool_calls or []
            for i, c in enumerate(calls):       # some OpenAI-compatible providers omit tool-call ids
                if not getattr(c, "id", None):
                    c.id = f"call_{self.turn_count}_{i}"
                if not c.function.arguments:
                    c.function.arguments = "{}"
            if calls:
                entry["tool_calls"] = [{"id": c.id, "type": "function",
                                        "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                       for c in calls]
            self.messages.append(entry)
            if msg.content:
                prev = next((t.text for t in reversed(self.transcript) if t.who == "bot"), "")
                if similar_lines(msg.content, prev):
                    self._flag("repeated_line")
                self.transcript.append(Turn("bot", msg.content))
                if SENSITIVE & set(redact(msg.content)[1]):
                    self._flag("bot_repeated_pii")
            if not calls:
                return
            action = None
            for c in calls:
                result = self.executor.execute(c.function.name, c.function.arguments)
                self.messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result.output)})
                self.transcript.append(Turn("tool", c.function.name,
                                            {"args": c.function.arguments, "result": result.output}))
                action = action or result.action
            if action is not None:
                self._finish(action, spoke=bool(msg.content))
                return

    def record(self) -> dict:
        return self.store.get_call(self.call_sid) or {}
