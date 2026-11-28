"""Gemini Live adapter.

The call engine (voice_bridge.py) was written against the OpenAI Realtime
event protocol. This class speaks Gemini Live on the wire and translates in
both directions, so the engine, its guardrails and all its tests work
unchanged with either voice model:

  engine sends                      -> Gemini receives
  session.update                    -> setup (system instruction, tools, voice, transcription)
  input_audio_buffer.append (μ-law) -> realtimeInput.audio (16 kHz PCM)
  response.create + instructions    -> clientContent "[Instruction] ..." turn
  conversation.item.create (tool)   -> toolResponse
  conversation.item.create (note)   -> clientContent "[System note] ..." turn

  Gemini sends                      -> engine receives
  setupComplete                     -> session.updated
  serverContent audio / transcripts -> response.created / output_audio.delta / transcript events
  toolCall                          -> function_call_arguments.done, then response.done
  serverContent.interrupted         -> input_audio_buffer.speech_started + response.done
  inputTranscription                -> input_audio_transcription.delta (live caption), then .completed
  turnComplete                      -> response.done

Gemini's own voice-activity detection decides when the caller has finished.
A small loudness detector here only drives the "caller is speaking" signals the
engine uses for its live display, silence timer and reply-time measurement.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
from typing import Any

from .audio import MulawToPcm16k, Pcm24kToMulaw

log = logging.getLogger("switchboard.gemini")

GEMINI_WS_URL = ("wss://generativelanguage.googleapis.com/ws/"
                 "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")

SETUP_TIMEOUT = 12.0
CONTINUE_NUDGE_SECONDS = 4.0      # after a tool result, Gemini normally carries on by itself
LOUD_RMS = 0.02                   # loudness above which a 20 ms frame counts as speech
ONSET_FRAMES = 3                  # 60 ms of speech -> "caller started speaking"
RELEASE_FRAMES = 25               # 500 ms of quiet -> "caller stopped speaking"
TRANSCRIPT_SETTLE_SECONDS = 1.5   # report the caller's words if no reply has started by then


class GeminiSetupError(RuntimeError):
    pass


def _close_reason(exc: Exception) -> str:
    """The reason Gemini gave for closing the connection (e.g. 'API key not valid')."""
    for frame in (getattr(exc, "rcvd", None), getattr(exc, "sent", None)):
        if frame is not None and getattr(frame, "reason", ""):
            return frame.reason
    return str(exc)


def _clean_schema(schema: dict) -> dict:
    """Make a JSON schema acceptable to Gemini: no additionalProperties, no empty objects."""
    schema = copy.deepcopy(schema)

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            node.pop("additionalProperties", None)
            for key in ("properties", "items"):
                if key in node:
                    node[key] = walk(node[key]) if key == "items" else {k: walk(v) for k, v in node[key].items()}
        return node
    return walk(schema)


def function_declarations(tool_schemas: list[dict], catalog, *, blocking: bool) -> list[dict]:
    """Convert the engine's tool schemas to Gemini function declarations.

    `answers` is a free-form object for OpenAI; Gemini needs explicit properties,
    so it lists every question key from the catalog (all strings; the engine's
    validation turns "yes" into True, "2" into 2, and so on)."""
    question_props = {}
    for v in catalog.verticals.values():
        for q in v.questions:
            desc = q.ask if q.type != "choice" else f"{q.ask} One of: {', '.join(q.options)}"
            question_props.setdefault(q.key, {"type": "string", "description": desc})
    decls = []
    for tool in tool_schemas:
        params = _clean_schema(tool.get("parameters") or {})
        if tool["name"] == "submit_qualification":
            params["properties"]["answers"] = {
                "type": "object",
                "description": "The caller's answers, keyed by question. Include only questions for this vertical.",
                "properties": question_props,
            }
        decl = {"name": tool["name"], "description": tool["description"]}
        if params.get("properties"):          # Gemini rejects an object with no properties
            decl["parameters"] = params
        if blocking:
            decl["behavior"] = "BLOCKING"
        decls.append(decl)
    return decls


class GeminiLiveConnection:
    """Same interface as voice_bridge.RealtimeConnection: send(event), events(), close()."""

    def __init__(self, ws, settings, catalog):
        self.ws = ws
        self.settings = settings
        self.catalog = catalog
        self.out: asyncio.Queue = asyncio.Queue()
        self.reader: asyncio.Task | None = None
        self.closed = False
        self.close_reason = ""

        self.mic = MulawToPcm16k()
        self.speaker = Pcm24kToMulaw()
        self.tool_names: dict[str, str] = {}          # call id -> function name
        self.n = 0                                    # response counter
        self.item_id: str | None = None
        self.resp_active = False
        self.out_transcript = ""
        self.in_transcript = ""
        self.in_seq = 0                  # one id per caller utterance, for the live caption
        self.expect_response = False
        self.after_tool = False                       # a tool result was just sent
        self.notes: list[str] = []
        self.note_task: asyncio.Task | None = None
        self.nudge_task: asyncio.Task | None = None
        self.flush_task: asyncio.Task | None = None
        self.caller_speaking = False
        self.loud = 0
        self.quiet = 0
        self.last_loud_at = 0.0

    # ------------------------------------------------------------ connect
    @classmethod
    async def connect(cls, settings, catalog) -> "GeminiLiveConnection":
        from websockets.asyncio.client import connect

        try:
            # The documented way: the key as a query parameter.
            ws = await connect(f"{GEMINI_WS_URL}?key={settings.gemini_api_key}", max_size=None, open_timeout=10)
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status not in (400, 401, 403):
                raise
            # Some newer "AQ." auth keys are refused as a query parameter: try the header instead.
            log.info("Gemini refused the key as a URL parameter (HTTP %s); retrying with a header", status)
            ws = await connect(GEMINI_WS_URL, additional_headers={"x-goog-api-key": settings.gemini_api_key},
                               max_size=None, open_timeout=10)
        return cls(ws, settings, catalog)

    def setup_message(self, session: dict) -> dict:
        model = self.settings.gemini_live_model
        blocking = "flash-live" not in model     # 3.1 Flash Live is always sequential; newer models need BLOCKING
        from .tools import TOOL_SCHEMAS
        return {"setup": {
            "model": model if model.startswith("models/") else f"models/{model}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.settings.gemini_voice}}},
            },
            "systemInstruction": {"parts": [{"text": session.get("instructions", "")}]},
            "tools": [{"functionDeclarations": function_declarations(TOOL_SCHEMAS, self.catalog, blocking=blocking)}],
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }}

    async def _raw_send(self, msg: dict) -> None:
        if self.closed:
            return
        try:
            await self.ws.send(json.dumps(msg))
        except Exception as exc:  # connection gone: the reader will report it
            log.warning("send failed: %s", exc)

    async def _recv_json(self) -> dict:
        raw = await self.ws.recv()
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        return json.loads(raw)

    async def _setup(self, session: dict) -> None:
        await self._raw_send(self.setup_message(session))
        try:
            while True:
                msg = await asyncio.wait_for(self._recv_json(), SETUP_TIMEOUT)
                if "setupComplete" in msg:
                    break
                if "error" in msg:
                    raise GeminiSetupError(str(msg["error"]))
        except asyncio.TimeoutError as exc:
            raise GeminiSetupError("Gemini didn't confirm the session within 12 seconds") from exc
        except GeminiSetupError:
            raise
        except Exception as exc:
            raise GeminiSetupError(f"Gemini rejected the session: {_close_reason(exc) or type(exc).__name__}") from exc
        self.reader = asyncio.create_task(self._read_loop())
        self.emit({"type": "session.updated"})

    # ------------------------------------------------------- engine -> Gemini
    async def send(self, event: dict) -> None:
        t = event.get("type")
        if t == "session.update":
            await self._setup(event.get("session") or {})
        elif t == "input_audio_buffer.append":
            await self._audio_in(event.get("audio", ""))
        elif t == "response.create":
            await self._response_create((event.get("response") or {}).get("instructions"))
        elif t == "conversation.item.create":
            await self._item_create(event.get("item") or {})
        elif t in ("conversation.item.truncate", "response.cancel", "input_audio_buffer.clear"):
            pass        # Gemini handles interruptions and its own history
        else:
            log.debug("ignoring engine event %s", t)

    async def _audio_in(self, b64: str) -> None:
        mulaw = base64.b64decode(b64)
        pcm, level = self.mic.convert(mulaw)
        await self._raw_send({"realtimeInput": {"audio": {"data": base64.b64encode(pcm).decode(),
                                                          "mimeType": "audio/pcm;rate=16000"}}})
        self._loudness(level)

    def _ms_since_speech(self) -> int:
        if not self.last_loud_at:
            return 0
        return max(0, int((asyncio.get_running_loop().time() - self.last_loud_at) * 1000))

    def _loudness(self, level: float) -> None:
        if level >= LOUD_RMS:
            self.last_loud_at = asyncio.get_running_loop().time()
            self.loud += 1
            self.quiet = 0
            if not self.caller_speaking and self.loud >= ONSET_FRAMES and not self.resp_active:
                self.caller_speaking = True
                self.emit({"type": "input_audio_buffer.speech_started"})
        else:
            self.quiet += 1
            if self.quiet > 2:
                self.loud = 0
            if self.caller_speaking and self.quiet >= RELEASE_FRAMES:
                self.caller_speaking = False
                self.emit({"type": "input_audio_buffer.speech_stopped", "ended_ago_ms": self._ms_since_speech()})

    async def _send_text_turn(self, text: str, turn_complete: bool = True) -> None:
        await self._raw_send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}],
                                                "turnComplete": turn_complete}})

    async def _response_create(self, instructions: str | None) -> None:
        self.expect_response = True
        notes, self.notes = self.notes, []
        if self.note_task:
            self.note_task.cancel()
        if instructions:
            text = "\n".join(notes + [f"[Instruction from the phone system, not the caller] {instructions}"])
            self.after_tool = False
            await self._send_text_turn(text)
        elif notes:
            self.after_tool = False
            await self._send_text_turn("\n".join(notes))
        elif self.after_tool:
            # Gemini continues by itself after a tool result. Nudge only if it doesn't.
            if self.nudge_task:
                self.nudge_task.cancel()
            self.nudge_task = asyncio.create_task(self._nudge())
        else:
            await self._send_text_turn("[System note: please continue.]")

    async def _nudge(self) -> None:
        await asyncio.sleep(CONTINUE_NUDGE_SECONDS)
        if self.expect_response and not self.resp_active:
            log.info("Gemini didn't continue after a tool result; nudging")
            await self._send_text_turn("[System note: tell the caller the result now.]")

    async def _item_create(self, item: dict) -> None:
        if item.get("type") == "function_call_output":
            call_id = item.get("call_id", "")
            try:
                result = json.loads(item.get("output") or "{}")
            except json.JSONDecodeError:
                result = {"output": item.get("output")}
            self.after_tool = True
            await self._raw_send({"toolResponse": {"functionResponses": [{
                "id": call_id, "name": self.tool_names.get(call_id, ""), "response": {"result": result}}]}})
        elif item.get("type") == "message":
            text = " ".join(c.get("text", "") for c in item.get("content") or [] if c.get("text"))
            if text:
                self.notes.append(text)
                if self.note_task:
                    self.note_task.cancel()
                self.note_task = asyncio.create_task(self._flush_notes())

    async def _flush_notes(self) -> None:
        """A note with no reply requested (e.g. 'near the time limit'): add it to the history quietly,
        once the model isn't speaking, so it's taken into account on the next turn."""
        await asyncio.sleep(0.05)
        while self.resp_active:
            await asyncio.sleep(0.1)
        if self.notes:
            notes, self.notes = self.notes, []
            await self._send_text_turn("\n".join(notes), turn_complete=False)

    # ------------------------------------------------------- Gemini -> engine
    def emit(self, event: dict) -> None:
        self.out.put_nowait(event)

    async def events(self):
        while True:
            ev = await self.out.get()
            if ev is None:
                return
            yield ev

    async def _read_loop(self) -> None:
        try:
            while True:
                msg = await self._recv_json()
                self._on_message(msg)
        except Exception as exc:
            self.close_reason = _close_reason(exc)
            if not self.closed:
                log.warning("Gemini connection ended: %s", self.close_reason)
        finally:
            if self.resp_active:
                self._end_response("incomplete")
            self.emit(None)

    def _start_response(self) -> None:
        if self.resp_active:
            return
        if self.nudge_task:
            self.nudge_task.cancel()
        self._flush_caller(force_stop=True)
        self.n += 1
        self.item_id = f"gem_item_{self.n}"
        self.resp_active = True
        self.expect_response = False
        self.after_tool = False
        self.out_transcript = ""
        self.speaker.reset()
        self.emit({"type": "response.created", "response": {"id": f"gem_resp_{self.n}"}})

    def _end_response(self, status: str = "completed") -> None:
        if not self.resp_active:
            return
        if self.out_transcript.strip():
            self.emit({"type": "response.output_audio_transcript.done", "item_id": self.item_id,
                       "transcript": self.out_transcript.strip()})
        self.resp_active = False
        self.out_transcript = ""
        self.emit({"type": "response.done", "response": {"id": f"gem_resp_{self.n}", "status": status, "output": []}})

    def _flush_caller(self, force_stop: bool = False) -> None:
        if force_stop and self.caller_speaking:
            self.caller_speaking = False
            self.loud = self.quiet = 0
            self.emit({"type": "input_audio_buffer.speech_stopped", "ended_ago_ms": self._ms_since_speech()})
        text = self.in_transcript.strip()
        if text:
            self.in_transcript = ""
            self.emit({"type": "conversation.item.input_audio_transcription.completed",
                       "item_id": f"gem_in_{self.in_seq}", "transcript": text})
            self.in_seq += 1

    async def _flush_caller_later(self) -> None:
        await asyncio.sleep(TRANSCRIPT_SETTLE_SECONDS)
        if not self.resp_active and self.in_transcript.strip():
            self._flush_caller(force_stop=not self.caller_speaking or self.quiet >= 10)

    def _on_message(self, msg: dict) -> None:
        if "toolCall" in msg:
            self._start_response()
            for fc in msg["toolCall"].get("functionCalls") or []:
                call_id = fc.get("id") or f"gem_call_{self.n}_{fc.get('name')}"
                self.tool_names[call_id] = fc.get("name", "")
                self.emit({"type": "response.function_call_arguments.done", "item_id": self.item_id,
                           "call_id": call_id, "name": fc.get("name"), "arguments": json.dumps(fc.get("args") or {})})
            self._end_response()          # Gemini now waits for the tool result
            return
        if "toolCallCancellation" in msg:
            log.info("Gemini cancelled tool calls %s", msg["toolCallCancellation"].get("ids"))
            return
        if "goAway" in msg:
            log.info("Gemini will close the session soon: %s", msg["goAway"])
            return
        sc = msg.get("serverContent")
        if not sc:
            return
        if sc.get("inputTranscription", {}).get("text"):
            self.in_transcript += sc["inputTranscription"]["text"]
            self.emit({"type": "conversation.item.input_audio_transcription.delta", "item_id": f"gem_in_{self.in_seq}",
                       "delta": sc["inputTranscription"]["text"]})
            if not self.caller_speaking and not self.resp_active:
                self.caller_speaking = True
                self.emit({"type": "input_audio_buffer.speech_started"})
            # If Gemini doesn't reply (it may ignore noise or a bare "bye"), still report what the
            # caller said, so the engine can act on it (for example, end the call when they say goodbye).
            if self.flush_task:
                self.flush_task.cancel()
            self.flush_task = asyncio.create_task(self._flush_caller_later())
        if sc.get("interrupted"):
            # The caller talked over the agent: Gemini stopped; the engine clears queued audio.
            self.caller_speaking = True
            self.loud = self.quiet = 0
            self.emit({"type": "input_audio_buffer.speech_started"})
            self._end_response("cancelled")
            self.expect_response = False
            return
        for part in (sc.get("modelTurn") or {}).get("parts") or []:
            blob = part.get("inlineData") or {}
            if blob.get("data") and str(blob.get("mimeType", "audio")).startswith("audio"):
                self._start_response()
                mulaw = self.speaker.convert(base64.b64decode(blob["data"]))
                if mulaw:
                    self.emit({"type": "response.output_audio.delta", "item_id": self.item_id,
                               "delta": base64.b64encode(mulaw).decode()})
            # Text parts (including "thought" parts) are never spoken; transcripts come separately.
        if sc.get("outputTranscription", {}).get("text"):
            self._start_response()
            chunk = sc["outputTranscription"]["text"]
            self.out_transcript += chunk
            self.emit({"type": "response.output_audio_transcript.delta", "item_id": self.item_id, "delta": chunk})
        if sc.get("turnComplete"):
            if self.resp_active:
                self._end_response()
            elif self.expect_response:
                self._start_response()   # a requested reply that produced nothing: close it cleanly
                self._end_response()
            self._flush_caller()

    async def close(self) -> None:
        self.closed = True
        for task in (self.note_task, self.nudge_task, self.flush_task):
            if task:
                task.cancel()
        try:
            await self.ws.close()
        except Exception:
            pass
        if self.reader:
            try:
                await asyncio.wait_for(self.reader, 2)
            except Exception:
                pass
        else:
            self.emit(None)
