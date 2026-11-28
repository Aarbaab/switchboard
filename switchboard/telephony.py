"""Call-control actions (transfer, hang up) through the Twilio REST API."""
from __future__ import annotations

import asyncio
from typing import Protocol

from twilio.twiml.voice_response import VoiceResponse

SYSTEM_VOICE = "Polly.Joanna"


class Telephony(Protocol):
    async def transfer(self, call_sid: str, target: str, name: str = "") -> None: ...
    async def hang_up(self, call_sid: str) -> None: ...
    async def apologize_and_hang_up(self, call_sid: str, detail: str = "") -> None: ...


def transfer_twiml(target: str, name: str, brand: str, demo_transfer_number: str = "", caller_id: str = "") -> str:
    vr = VoiceResponse()
    if target == "human" and demo_transfer_number:
        vr.dial(demo_transfer_number, caller_id=caller_id or None, timeout=20)
        vr.say("Sorry, nobody is available right now. Thanks for calling. Goodbye.", voice=SYSTEM_VOICE)
    elif target == "human":
        vr.say(f"Demo transfer. In production, you would now be connected to a {brand} team member. "
               "Thanks for trying this demo. Goodbye.", voice=SYSTEM_VOICE)
    else:
        vr.say(f"Demo transfer. In production, you would now be connected to {name}, "
               "which is a fictional provider in this demo. Thanks for trying it. Goodbye.", voice=SYSTEM_VOICE)
    vr.hangup()
    return str(vr)


class TwilioTelephony:
    def __init__(self, settings, brand: str):
        from twilio.rest import Client

        self.settings = settings
        self.brand = brand
        self.client = Client(settings.twilio_account_sid, settings.twilio_auth_token)

    async def _update(self, call_sid: str, **kwargs) -> None:
        await asyncio.to_thread(lambda: self.client.calls(call_sid).update(**kwargs))

    async def transfer(self, call_sid: str, target: str, name: str = "") -> None:
        twiml = transfer_twiml(target, name, self.brand, self.settings.demo_transfer_number,
                               self.settings.twilio_phone_number)
        await self._update(call_sid, twiml=twiml)

    async def hang_up(self, call_sid: str) -> None:
        await self._update(call_sid, status="completed")

    async def apologize_and_hang_up(self, call_sid: str, detail: str = "") -> None:
        vr = VoiceResponse()
        vr.say("Sorry, this demo line is having a technical problem right now. Please try again in a minute. "
               "Goodbye.", voice=SYSTEM_VOICE)
        vr.hangup()
        await self._update(call_sid, twiml=str(vr))
