"""Live call bridge: Twilio Media Streams  <->  OpenAI Realtime.

Audio flows straight through (8 kHz mu-law both ways, no transcoding).
Around the audio, this class owns everything that must be deterministic:
interruptions, tool execution, guardrail timers, ending/transferring the
call only after the closing line has finished playing, PII redaction of
the stored transcript, and the final outcome on the call record.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from starlette.websockets import WebSocketDisconnect

from .catalog import Catalog
from .guardrails import (CallGuard, GuardAction, GuardConfig, discloses_ai, is_exit_request, mentions_distress,
                         mentions_emergency, similar_lines)
from .language import LANGUAGE_NAMES, LanguageTracker
from .pii import SENSITIVE, redact
from .prompts import GREETING_CUT_NOTE, REPROMPT_NOTE, WRAPUP_NOTE, build_instructions, closing_instruction
from .store import Store, utcnow
from .tools import HOLD_SECONDS, TOOL_SCHEMAS, Action, CallContext, ToolExecutor, closing_kind

INFO_TOOLS = {"note_off_topic", "wait_for_caller", "flag_unclear", "note_unmet_demand"}
EXIT_GRACE_SECONDS = 2.5        # after the caller asks to leave, the agent gets this long (once it's
EXIT_MAX_WAIT_SECONDS = 12      # finished speaking) to end the call itself before the system does
MODEL_STALL_SECONDS = 15        # no reply from the voice model for this long = fail politely

log = logging.getLogger("switchboard.bridge")

AUDIO_DELTA = {"response.output_audio.delta", "response.audio.delta"}
BOT_TRANSCRIPT_DELTA = {"response.output_audio_transcript.delta", "response.audio_transcript.delta"}
BOT_TRANSCRIPT_DONE = {"response.output_audio_transcript.done", "response.audio_transcript.done"}
CALLER_TRANSCRIPT_DONE = {"conversation.item.input_audio_transcription.completed"}
CALLER_TRANSCRIPT_DELTA = {"conversation.item.input_audio_transcription.delta"}


def session_update(settings, catalog: Catalog, arm) -> dict:
    """The Realtime session config: mu-law audio both ways (what Twilio speaks), server-side
    voice activity detection with barge-in, caller transcription, and our tools."""
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": settings.realtime_model,
            "output_modalities": ["audio"],
            "instructions": build_instructions(catalog, arm),
            "audio": {
                "input": {
                    "format": {"type": "audio/pcmu"},
                    "transcription": {"model": settings.transcribe_model},
                    "turn_detection": {"type": "server_vad", "threshold": 0.6, "prefix_padding_ms": 300,
                                       "silence_duration_ms": 550, "create_response": True,
                                       "interrupt_response": True},
                },
                "output": {"format": {"type": "audio/pcmu"}, "voice": settings.realtime_voice},
            },
            "tools": TOOL_SCHEMAS,
            "tool_choice": "auto",
        },
    }


class RealtimeConnection:
    """Thin wrapper over the OpenAI Realtime WebSocket."""

    def __init__(self, ws):
        self.ws = ws

    @classmethod
    async def connect(cls, settings) -> "RealtimeConnection":
        from websockets.asyncio.client import connect

        ws = await connect(
            f"{settings.realtime_url}?model={settings.realtime_model}",
            additional_headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            max_size=None,
            open_timeout=10,
        )
        return cls(ws)

    async def send(self, event: dict) -> None:
        await self.ws.send(json.dumps(event))

    async def events(self):
        async for message in self.ws:
            yield json.loads(message)

    async def close(self) -> None:
        await self.ws.close()


@dataclass
class _Response:
    mark: str
    purpose: str
    had_audio: bool = False
    item_id: str | None = None
    audio_ms: float = 0.0
    start_media_ts: int | None = None
    interrupted: bool = False


class VoiceBridge:
    def __init__(self, twilio_ws, *, settings, catalog: Catalog, store: Store, telephony,
                 connect_realtime: Callable[[], Awaitable], clock: Callable[[], float] = time.monotonic,
                 wallclock: Callable = utcnow, tick_seconds: float = 0.25,
                 observer: Callable[[dict], Awaitable] | None = None):
        self.tw = twilio_ws
        self.observer = observer           # live feed for the web UI (optional)
        self._outbox: asyncio.Queue | None = None
        self.settings = settings
        self.catalog = catalog
        self.store = store
        self.telephony = telephony
        self.connect_realtime = connect_realtime
        self.clock = clock
        self.wallclock = wallclock
        self.tick_seconds = tick_seconds

        self.call_sid: str | None = None
        self.stream_sid: str | None = None
        self.rt = None
        self.t0 = 0.0
        self.guard: CallGuard | None = None
        self.executor: ToolExecutor | None = None

        self.seq = 0
        self.current: _Response | None = None
        self.response_active = False
        self.response_requested = False
        self.requested_purpose = "turn"
        self.queued: list[tuple[str | None, str]] = []
        self.playback_marks: set[str] = set()
        self.latest_media_ts = 0
        self.greeting_mark: str | None = None
        self.exposed = False
        self.handled_call_ids: set[str] = set()
        self.need_followup = False
        self.followup_tools: list[str] = []      # tools called in the current response
        self.bot_lines = 0

        self.pending: Action | None = None
        self.pending_since = 0.0
        self.closing_requested = False
        self.final_mark: str | None = None
        self.executed_at: float | None = None
        self.outcome: str | None = None

        # Per-call quality metrics, saved on the call record.
        self.latencies: list[int] = []
        self.interruptions = 0
        self.caller_turns = 0
        self.bot_turns = 0
        self.time_to_qualify: float | None = None
        self.escalation_reason: str | None = None
        self._speech_ended_at: float | None = None
        self.exit_at: float | None = None         # when the caller asked to leave
        self.last_rt_event = 0.0
        self.requested_at = 0.0
        self.disclose_next = False          # greeting cut short: the next agent line must say it's an AI
        self.last_bot_line = ""
        self.repeats = 0
        self.lang = LanguageTracker()
        self.language: str | None = None
        self.caller_partial: dict[str, str] = {}   # live caption of what the caller is saying, per item

    # ------------------------------------------------------------ plumbing
    def now(self) -> float:
        return self.clock() - self.t0

    def event(self, kind: str, text: str | None = None, data: dict | None = None) -> None:
        if self.call_sid:
            t = self.now()
            self.store.add_event(self.call_sid, t, kind, text, data)
            self.notify({"type": "event", "kind": kind, "text": text, "data": data, "t": round(t, 2)})

    def notify(self, msg: dict) -> None:
        if self._outbox is not None:
            self._outbox.put_nowait(msg)

    def snapshot(self) -> dict | None:
        call = self.store.get_call(self.call_sid) if self.call_sid else None
        if call:
            call.pop("caller_hash", None)
        return call

    async def _observer_loop(self) -> None:
        while True:
            msg = await self._outbox.get()
            try:
                await self.observer(msg)
            except Exception:
                pass

    async def _flush_observer(self, final: dict) -> None:
        if self._outbox is None:
            return
        while not self._outbox.empty():
            try:
                await self.observer(self._outbox.get_nowait())
            except Exception:
                pass
        try:
            await self.observer(final)
        except Exception:
            pass

    async def to_twilio(self, msg: dict) -> None:
        try:
            await self.tw.send_text(json.dumps(msg))
        except Exception:  # caller already gone
            pass

    async def caption(self, msg: dict) -> None:
        """Live captions for the web page. They go in the same stream as the audio, so the page can
        reveal each word as the audio carrying it plays. (Phone calls have no page: nothing is sent.)"""
        if self.observer is not None:
            await self.to_twilio({"event": "caption", **msg})

    async def to_realtime(self, event: dict) -> None:
        if self.rt is not None:
            await self.rt.send(event)

    # ------------------------------------------------------------ lifecycle
    async def run(self) -> str | None:
        start = await self._await_start()
        if start is None:
            return None
        self.call_sid = start.get("callSid")
        self.stream_sid = start.get("streamSid")
        call = self.store.get_call(self.call_sid) if self.call_sid else None
        if call is None or call["status"] not in ("ringing",):
            log.warning("rejecting media stream for unknown or reused call %s", self.call_sid)
            await self._close_twilio()
            return None

        arm = self.catalog.arms[call["variant"]]
        self.t0 = self.clock()
        observer_task = None
        if self.observer is not None:
            self._outbox = asyncio.Queue()
            observer_task = asyncio.create_task(self._observer_loop())
        self.store.update_call(self.call_sid, status="in_progress")
        self.guard = CallGuard(GuardConfig.from_settings(self.settings), started_at=0.0)
        ctx = CallContext(self.call_sid, call["caller_hash"], now=self.wallclock, elapsed=self.now)
        self.executor = ToolExecutor(self.catalog, self.store, ctx,
                                     max_unclear_turns=self.settings.max_unclear_turns,
                                     duplicate_window_days=self.settings.duplicate_window_days)
        self.event("system", "call connected", {"variant": arm.key, "prompt_version": arm.prompt_version,
                                                "config": self.catalog.fingerprint})
        try:
            self.rt = await self.connect_realtime()
            await self._configure(arm)
            await self.request_response(
                f'Say exactly the following, word for word, then stop and wait for the caller: "{arm.greeting}"',
                purpose="greeting")
        except Exception as exc:  # model unreachable: fail politely, never leave dead air
            log.exception("realtime connection failed")
            self.event("system", "voice model unavailable", {"error": str(exc)[:300]})
            self.outcome = "error"
            self.store.update_call(self.call_sid, end_reason=f"voice model unavailable: {str(exc)[:120]}")
            if self.rt is not None:
                try:
                    await self.rt.close()
                except Exception:
                    pass
            try:
                await self.telephony.apologize_and_hang_up(self.call_sid, str(exc)[:200])
            except Exception:
                log.exception("could not hang up")
            self._finalize()
            await self._end_observer(observer_task)
            return self.outcome

        twilio_task = asyncio.create_task(self._twilio_loop())
        realtime_task = asyncio.create_task(self._realtime_loop())
        tasks = [twilio_task, realtime_task, asyncio.create_task(self._ticker())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if realtime_task in done and twilio_task not in done and self.executed_at is None:
                # The voice model dropped mid-call: apologise rather than leave the caller in silence.
                reason = getattr(self.rt, "close_reason", "") or ""
                self.event("system", "voice model disconnected mid-call", {"reason": reason[:200]} if reason else None)
                self.outcome = "error"
                try:
                    await self.telephony.apologize_and_hang_up(self.call_sid, reason[:200])
                except Exception:
                    log.exception("could not hang up")
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await self.rt.close()
            except Exception:
                pass
            self._finalize()
            await self._end_observer(observer_task)
        return self.outcome

    async def _end_observer(self, task) -> None:
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await self._flush_observer({"type": "ended", "outcome": self.outcome, "call": self.snapshot()})

    async def _await_start(self) -> dict | None:
        try:
            while True:
                msg = json.loads(await self.tw.receive_text())
                if msg.get("event") == "start":
                    return msg["start"]
        except (WebSocketDisconnect, RuntimeError, KeyError, json.JSONDecodeError):
            return None

    async def _close_twilio(self) -> None:
        try:
            await self.tw.close()
        except Exception:
            pass

    async def _configure(self, arm) -> None:
        await self.to_realtime(session_update(self.settings, self.catalog, arm))

    def _finalize(self) -> None:
        if not self.call_sid:
            return
        if self.outcome is None and self.pending is not None and self.pending.kind == "end":
            self.outcome = self.pending.outcome      # caller hung up during our goodbye: same result
        if self.outcome is None:
            self.outcome = "caller_hung_up" if self.exposed else "pre_exposure_hangup"
            self.event("system", "caller hung up" if self.exposed else "caller hung up during greeting")
            self.store.update_call(self.call_sid, payout=None)   # nothing was delivered to a buyer
        lat = sorted(self.latencies)
        metrics = {
            "latency_ms": self.latencies[:50],
            "latency_p50_ms": lat[len(lat) // 2] if lat else None,
            "latency_max_ms": lat[-1] if lat else None,
            "interruptions": self.interruptions,
            "caller_turns": self.caller_turns,
            "bot_turns": self.bot_turns,
            "time_to_qualify_s": self.time_to_qualify,
            "escalation_reason": self.escalation_reason,
            "hangup_at_s": round(self.now(), 1) if self.outcome == "caller_hung_up" else None,
            "off_topic_turns": self.executor.ctx.off_topic_total if self.executor else 0,
            "language": self.language or "en",
            "repeated_lines": self.repeats,
        }
        self.store.update_call(self.call_sid, status="completed", outcome=self.outcome, exposed=self.exposed,
                               ended_at=utcnow().isoformat(), duration_s=round(self.now(), 1), metrics=metrics)

    def track_language(self, text: str) -> None:
        """Measure the caller's language (the agent follows it on its own; this is for reporting)."""
        self.lang.add(text)
        lang = self.lang.language
        if lang and lang != self.language:
            first = self.language is None
            self.language = lang
            self.store.update_call(self.call_sid, language=lang)
            self.notify({"type": "language", "language": lang, "label": LANGUAGE_NAMES[lang]})
            if not (first and lang == "en"):
                self.event("system", f"caller is speaking {LANGUAGE_NAMES[lang]}")
            if lang == "other":
                self.store.add_flag(self.call_sid, "other_language")

    # ------------------------------------------------------- responses
    async def request_response(self, instructions: str | None = None, purpose: str = "turn") -> None:
        if self.response_active or self.response_requested:
            self.queued.append((instructions, purpose))
            return
        self.response_requested = True
        self.requested_purpose = purpose
        self.requested_at = self.now()
        payload: dict = {"type": "response.create"}
        if instructions:
            payload["response"] = {"instructions": instructions}
        await self.to_realtime(payload)
        if self.guard:
            self.guard.on_response_requested(self.now())

    async def _drain_queue(self) -> None:
        if self.queued and not self.response_active and not self.response_requested and self.executed_at is None:
            instructions, purpose = self.queued.pop(0)
            await self.request_response(instructions, purpose)

    def _bot_audible(self) -> bool:
        return bool(self.playback_marks) or bool(self.current and self.response_active and self.current.had_audio)

    # ------------------------------------------------------- Twilio side
    async def _twilio_loop(self) -> None:
        try:
            while True:
                msg = json.loads(await self.tw.receive_text())
                ev = msg.get("event")
                if ev == "media":
                    try:
                        self.latest_media_ts = int(msg["media"].get("timestamp", self.latest_media_ts))
                    except (TypeError, ValueError):
                        pass
                    if self.pending is None:   # once the call is ending, the caller's audio is ignored
                        await self.to_realtime({"type": "input_audio_buffer.append",
                                                "audio": msg["media"]["payload"]})
                elif ev == "mark":
                    await self._on_mark(msg.get("mark", {}).get("name"))
                elif ev == "dtmf":
                    digit = msg.get("dtmf", {}).get("digit")
                    self.event("caller", f"[pressed {digit}]")
                    if digit == "0" and self.pending is None:
                        self.escalation_reason = "pressed_0"
                        await self.set_pending(Action("transfer_human", "transferred_human", already_spoke=False))
                elif ev == "interrupt":           # web UI button (used when the mic is paused during playback)
                    if self.pending is None and self._bot_audible():
                        if self.response_active:
                            await self.to_realtime({"type": "response.cancel"})
                        await self._interrupt()
                elif ev == "stop":
                    return
        except (WebSocketDisconnect, RuntimeError):
            return

    async def _on_mark(self, name: str | None) -> None:
        if not name or name not in self.playback_marks:
            return
        self.playback_marks.discard(name)
        if name == self.greeting_mark and not self.exposed:
            self.exposed = True
            self.store.update_call(self.call_sid, exposed=True)
        if name == self.final_mark:
            await self.execute_pending()
            return
        if not self.playback_marks and not self.response_active and not self.response_requested:
            self.guard.on_bot_finished_speaking(self.now())

    # ------------------------------------------------------ OpenAI side
    async def _realtime_loop(self) -> None:
        async for ev in self.rt.events():
            try:
                await self._on_realtime(ev)
            except Exception:
                log.exception("error handling realtime event %s", ev.get("type"))
                self.event("system", "bridge error", {"event": ev.get("type")})

    async def _on_realtime(self, ev: dict) -> None:
        t = ev.get("type", "")
        self.last_rt_event = self.now()
        if t == "response.created":
            self.seq += 1
            if self.final_mark is not None or self.executed_at is not None:
                # The goodbye is already playing (or the call is ending): anything the model
                # adds now is never played, so the caller isn't kept on the line.
                self.response_active = True
                self.current = _Response(mark=f"r{self.seq}", purpose="ignored", interrupted=True)
                return
            purpose = self.requested_purpose if self.response_requested else "turn"
            self.response_requested = False
            self.response_active = True
            self.current = _Response(mark=f"r{self.seq}", purpose=purpose)
            if purpose == "greeting":
                self.greeting_mark = self.current.mark

        elif t in AUDIO_DELTA:
            cur = self.current
            if cur is None or cur.interrupted:
                return
            if not cur.had_audio:
                cur.had_audio = True
                cur.start_media_ts = self.latest_media_ts
                self.guard.on_bot_started_speaking(self.now())
                if self._speech_ended_at is not None and cur.purpose in ("turn", "followup"):
                    ms = int((self.now() - self._speech_ended_at) * 1000)
                    self.latencies.append(ms)
                    self.notify({"type": "latency", "ms": ms})
                self._speech_ended_at = None
                self.notify({"type": "bot_speaking"})
                await self.caption({"type": "start", "item": cur.mark})
            cur.item_id = ev.get("item_id") or cur.item_id
            cur.audio_ms += len(base64.b64decode(ev.get("delta", ""))) / 8.0   # 8 bytes per ms at 8 kHz mu-law
            await self.to_twilio({"event": "media", "streamSid": self.stream_sid,
                                  "media": {"payload": ev.get("delta", "")}})

        elif t == "input_audio_buffer.speech_started":
            if self.pending is not None:
                return
            self.guard.on_caller_speech_started(self.now())
            self.exit_at = None                  # they kept talking, so let the agent handle it
            self.notify({"type": "caller_speaking", "on": True})
            if self._bot_audible():
                await self._interrupt()

        elif t == "input_audio_buffer.speech_stopped":
            self.guard.on_caller_speech_stopped(self.now())
            self._speech_ended_at = self.now() - (ev.get("ended_ago_ms") or 0) / 1000
            self.notify({"type": "caller_speaking", "on": False})

        elif t in BOT_TRANSCRIPT_DELTA:
            cur = self.current
            if cur is None or cur.interrupted or not ev.get("delta"):
                return
            # audio_ms: how much of this reply's audio had arrived when these words did. The page shows
            # the words once playback reaches that point, so text and voice stay in step.
            await self.caption({"type": "delta", "item": cur.mark, "delta": ev["delta"],
                                "audio_ms": round(cur.audio_ms)})

        elif t in CALLER_TRANSCRIPT_DELTA:
            key = ev.get("item_id") or "caller"
            self.caller_partial[key] = self.caller_partial.get(key, "") + ev.get("delta", "")
            self.notify({"type": "caller_partial", "text": redact(self.caller_partial[key].strip())[0]})

        elif t in CALLER_TRANSCRIPT_DONE:
            self.caller_partial.pop(ev.get("item_id") or "caller", None)
            text, found = redact(ev.get("transcript", "").strip())
            if text:
                self.caller_turns += 1
                self.event("caller", text, {"pii": found} if found else None)
                self.track_language(text)
            if SENSITIVE & set(found):
                self.store.add_flag(self.call_sid, "caller_shared_pii")
            if mentions_distress(text):
                self.store.add_flag(self.call_sid, "distress_mentioned")
                self.event("guard", "caller sounds upset: handled kindly, flagged for a person to review")
            if mentions_emergency(text):
                self.store.add_flag(self.call_sid, "emergency_mentioned")
                self.event("guard", "emergency or crisis mentioned: flagged for human review")
            if is_exit_request(text) and self.pending is None:
                self.exit_at = self.now()
                self.event("guard", "caller asked to leave: the call will end even if the agent doesn't end it")

        elif t in BOT_TRANSCRIPT_DONE:
            if self.current is not None and self.current.purpose == "ignored":
                return
            raw = ev.get("transcript", "").strip()
            text, found = redact(raw)
            if text:
                self.bot_turns += 1
                cur = self.current
                self.event("bot", text, {"item_id": ev.get("item_id"), "mark": cur.mark if cur else None,
                                         "interrupted": bool(cur and cur.interrupted)})
            if SENSITIVE & set(found):
                self.store.add_flag(self.call_sid, "bot_repeated_pii")
            self.bot_lines += 1
            purpose = self.current.purpose if self.current else ""
            if self.disclose_next and purpose != "greeting":
                self.disclose_next = False
                if not discloses_ai(raw):
                    self.store.add_flag(self.call_sid, "disclosure_missing")
            elif self.bot_lines == 1 and not discloses_ai(raw):
                self.store.add_flag(self.call_sid, "disclosure_missing")
            if text and similar_lines(text, self.last_bot_line):
                self.repeats += 1
                self.store.add_flag(self.call_sid, "repeated_line")
                self.event("guard", "agent repeated itself: flagged so the cause can be found")
            if text:
                self.last_bot_line = text

        elif t == "response.function_call_arguments.done":
            await self._on_function_call(ev.get("call_id"), ev.get("name"), ev.get("arguments"))

        elif t == "response.done":
            await self._on_response_done(ev.get("response") or {})

        elif t == "error":
            err = ev.get("error") or {}
            if err.get("code") not in {"response_cancel_not_active"}:
                self.event("system", "model error", {"code": err.get("code"), "message": err.get("message")})
            if err.get("code") == "conversation_already_has_active_response":
                self.response_requested = False

    async def _interrupt(self) -> None:
        cur = self.current
        if cur is not None and cur.interrupted:
            return                     # already stopped (e.g. the page's smart interrupt, then the model's own)
        if cur and cur.item_id and cur.start_media_ts is not None:
            played = max(0, self.latest_media_ts - cur.start_media_ts)
            await self.to_realtime({"type": "conversation.item.truncate", "item_id": cur.item_id,
                                    "content_index": 0, "audio_end_ms": int(min(played, cur.audio_ms))})
        if cur:
            cur.interrupted = True
            await self.caption({"type": "cut", "item": cur.mark})   # the caption stops where the caller cut in
            if cur.purpose == "greeting" and not self.disclose_next:
                # They may not have heard "I'm an AI assistant, and this call is recorded": say it in the reply.
                self.disclose_next = True
                await self._system_note(GREETING_CUT_NOTE)
        self.interruptions += 1
        await self.to_twilio({"event": "clear", "streamSid": self.stream_sid})
        self.event("system", "caller interrupted")

    async def _on_function_call(self, call_id: str | None, name: str | None, arguments) -> None:
        if not call_id or call_id in self.handled_call_ids or not name:
            return
        self.handled_call_ids.add(call_id)
        if self.pending is not None:
            output = {"ignored": "the call is already ending"}
            action = None
        else:
            result = self.executor.execute(name, arguments)
            output, action = result.output, result.action
            if name == "submit_qualification" and output.get("status") == "matched" and self.time_to_qualify is None:
                self.time_to_qualify = round(self.now(), 1)
            if name == "wait_for_caller":
                self.guard.hold(self.now(), HOLD_SECONDS)
            if action is not None and action.kind == "escalate":
                self.escalation_reason = "unclear"
            elif action is not None and action.kind == "transfer_human" and not self.escalation_reason:
                self.escalation_reason = "asked_for_person"
            self.notify({"type": "event", "kind": "tool", "text": name, "t": round(self.now(), 2),
                         "data": {"args": result.logged_args, "result": output}})
            self.notify({"type": "call", "call": self.snapshot()})
        await self.to_realtime({"type": "conversation.item.create",
                                "item": {"type": "function_call_output", "call_id": call_id,
                                         "output": json.dumps(output)}})
        if action is not None:
            await self.set_pending(action)
        elif self.pending is None:
            self.need_followup = True
            self.followup_tools.append(name)

    async def _on_response_done(self, response: dict) -> None:
        # Fallback: some API versions only report tool calls inside response.done.
        for item in response.get("output") or []:
            if item.get("type") == "function_call" and item.get("call_id") not in self.handled_call_ids:
                await self._on_function_call(item.get("call_id"), item.get("name"), item.get("arguments"))

        cur = self.current
        self.response_active = False
        if cur is not None and cur.purpose == "ignored":
            return
        if cur and cur.had_audio:
            self.playback_marks.add(cur.mark)
            await self.to_twilio({"event": "mark", "streamSid": self.stream_sid, "mark": {"name": cur.mark}})

        if self.pending is not None and self.executed_at is None:
            if cur is not None and cur.purpose == "closing":
                if cur.had_audio:
                    self.final_mark = cur.mark      # hang up / transfer once this audio finishes
                else:
                    await self.execute_pending()    # closing produced no audio: don't wait
            elif (self.pending.already_spoke and not self.closing_requested
                  and cur is not None and cur.had_audio):
                self.final_mark = cur.mark          # the model said its goodbye in this response
            elif not self.closing_requested:
                await self._request_closing()
            else:
                await self._drain_queue()           # closing was queued behind this response
            return

        # Bookkeeping tools (off-topic note, hold, unclear) need no second reply when the agent
        # already spoke in this response; other tools (e.g. a qualification result) do.
        tools, self.followup_tools = self.followup_tools, []
        if self.need_followup and cur is not None and cur.had_audio and tools and all(t in INFO_TOOLS for t in tools):
            self.need_followup = False
        if self.need_followup:
            self.need_followup = False
            await self.request_response(purpose="followup")
        else:
            await self._drain_queue()
        if not self.playback_marks and not self.response_active and not self.response_requested:
            self.guard.on_bot_finished_speaking(self.now())

    # --------------------------------------------------------- ending
    async def set_pending(self, action: Action) -> None:
        if self.pending is not None:
            return
        self.pending = action
        self.pending_since = self.now()
        self.queued.clear()
        self.guard.stop()
        self.event("system", f"ending call: {action.kind}", {"outcome": action.outcome})
        if not action.already_spoke and not self.response_active and not self.response_requested:
            await self._request_closing()

    async def _request_closing(self) -> None:
        a = self.pending
        self.closing_requested = True
        await self.request_response(closing_instruction(closing_kind(a), a.detail), purpose="closing")

    async def execute_pending(self, outcome_override: str | None = None) -> None:
        if self.executed_at is not None:
            return
        self.executed_at = self.now()
        a = self.pending or Action("end", outcome_override or "ended_max_duration", already_spoke=False)
        self.outcome = outcome_override or a.outcome
        self.store.update_call(self.call_sid, outcome=self.outcome, end_reason=a.kind)
        self.event("system", f"executed: {a.kind}", {"outcome": self.outcome})
        try:
            if a.kind == "transfer_buyer":
                await self.telephony.transfer(self.call_sid, "buyer", a.detail)
            elif a.kind in ("transfer_human", "escalate"):
                await self.telephony.transfer(self.call_sid, "human")
            else:
                await self.telephony.hang_up(self.call_sid)
        except Exception as exc:
            log.exception("telephony action failed")
            self.event("system", "telephony action failed", {"error": str(exc)[:300]})

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(self.tick_seconds)
            now = self.now()
            if self.executed_at is not None:
                if now - self.executed_at > 6:      # Twilio normally closes the stream well before this
                    return
                continue
            if self.pending is not None and now - self.pending_since > self.settings.ending_safety_seconds:
                self.event("guard", "closing line took too long; ending now")
                await self.execute_pending()
                continue
            # The voice model stopped responding: apologise and end, never leave the caller in silence.
            waiting = ((self.response_requested and now - self.requested_at > MODEL_STALL_SECONDS)
                       or (self.response_active and now - self.last_rt_event > MODEL_STALL_SECONDS))
            if waiting:
                await self._fail("voice model stopped responding")
                return
            # The caller asked to leave and the agent didn't end the call: the system does.
            if self.exit_at is not None and self.pending is None:
                idle = not self.response_active and not self.response_requested and not self.playback_marks
                waited = now - self.exit_at
                if (idle and waited >= EXIT_GRACE_SECONDS) or waited >= EXIT_MAX_WAIT_SECONDS:
                    self.store.add_flag(self.call_sid, "exit_forced")
                    self.event("guard", "caller asked to leave and the agent didn't end the call: ending it now")
                    await self.set_pending(Action("end", "caller_request", detail="exit", already_spoke=False))
                    continue
            for action in self.guard.tick(now):
                self.event("guard", action.value)
                if action == GuardAction.HARD_STOP:
                    await self.execute_pending(outcome_override=None if self.pending else "ended_max_duration")
                elif action == GuardAction.END_SILENCE:
                    await self.set_pending(Action("end", "ended_silence", already_spoke=False))
                elif action == GuardAction.WRAP_UP:
                    await self._system_note(WRAPUP_NOTE)
                elif action == GuardAction.REPROMPT and self.pending is None:
                    await self._system_note(REPROMPT_NOTE)
                    await self.request_response(purpose="reprompt")

    async def _fail(self, reason: str) -> None:
        if self.executed_at is not None:
            return
        self.executed_at = self.now()
        self.outcome = "error"
        self.store.update_call(self.call_sid, outcome="error", end_reason=reason)
        self.event("system", reason)
        try:
            await self.telephony.apologize_and_hang_up(self.call_sid, reason)
        except Exception:
            log.exception("could not hang up")

    async def _system_note(self, text: str) -> None:
        await self.to_realtime({"type": "conversation.item.create",
                                "item": {"type": "message", "role": "system",
                                         "content": [{"type": "input_text", "text": text}]}})


async def open_voice_connection(settings, catalog):
    """Connect to whichever voice model is configured (see Settings.active_voice_provider)."""
    provider = settings.active_voice_provider
    if provider == "openai":
        return await RealtimeConnection.connect(settings)
    if provider == "gemini":
        from .gemini_live import GeminiLiveConnection
        return await GeminiLiveConnection.connect(settings, catalog)
    raise RuntimeError("No voice model is configured: set GEMINI_API_KEY (free) or OPENAI_API_KEY")
