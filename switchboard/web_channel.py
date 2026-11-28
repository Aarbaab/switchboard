"""Browser calls.

The browser speaks the same protocol as Twilio Media Streams (start / media /
mark / dtmf / stop, 8 kHz mu-law audio), so the web app runs the *exact* call
bridge used for phone calls. Only two things differ: call control (transfer,
hang up) is a message to the browser instead of a Twilio API call, and the
browser also receives a live "monitor" feed to draw what the system sees.
"""
from __future__ import annotations

import asyncio
import json


class WebSocketChannel:
    """Starlette WebSocket with serialized sends (audio, marks and monitor
    messages come from different tasks)."""

    def __init__(self, ws):
        self.ws = ws
        self._lock = asyncio.Lock()
        self.closed = False

    async def receive_text(self) -> str:
        return await self.ws.receive_text()

    async def send_text(self, text: str) -> None:
        if self.closed:
            return
        async with self._lock:
            try:
                await self.ws.send_text(text)
            except Exception:
                self.closed = True

    async def send_json(self, obj: dict) -> None:
        await self.send_text(json.dumps(obj, default=str))

    async def monitor(self, msg: dict) -> None:
        await self.send_json({"event": "monitor", **msg})

    async def close(self) -> None:
        self.closed = True
        try:
            await self.ws.close()
        except Exception:
            pass


class BrowserTelephony:
    """Call control for browser calls: tell the page what happened."""

    def __init__(self, channel: WebSocketChannel, brand: str, catalog=None):
        self.channel = channel
        self.brand = brand
        self.catalog = catalog

    async def transfer(self, call_sid: str, target: str, name: str = "") -> None:
        if target == "buyer":
            msg = (f"In production, the caller would now be connected to {name}, a fictional provider in this demo. "
                   "The buyer pays once the call passes its billable duration.")
        else:
            msg = f"In production, the caller would now be connected to a {self.brand} team member."
        await self.channel.send_json({"event": "control", "action": "transfer", "target": target, "name": name,
                                      "message": msg})

    async def hang_up(self, call_sid: str) -> None:
        await self.channel.send_json({"event": "control", "action": "hangup"})

    async def apologize_and_hang_up(self, call_sid: str, detail: str = "") -> None:
        why = f" ({detail})" if detail else ""
        await self.channel.send_json({"event": "control", "action": "error",
                                      "message": f"The voice model stopped working{why}. Check your API key and internet "
                                                 "connection, or switch to Browser voice or Type."})
