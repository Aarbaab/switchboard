"""Pre-flight check. On your laptop it checks the voice and text models; once the
phone line is configured it also checks Twilio and the public URL.

    python -m scripts.check_setup                # check everything
    python -m scripts.check_setup --configure    # also point your Twilio number at PUBLIC_BASE_URL

Checks: which keys are set; that the voice model (Gemini Live or OpenAI Realtime)
accepts our exact session, speaks, and calls a tool; that the text model calls
tools; and, if configured, Twilio and the public URL.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from switchboard.catalog import load_catalog  # noqa: E402
from switchboard.settings import get_settings  # noqa: E402
from switchboard.voice_bridge import open_voice_connection, session_update  # noqa: E402

OK, WARN, FAIL = "  OK  ", " WARN ", " FAIL "
results: list[str] = []


def report(status: str, what: str, detail: str = "") -> None:
    results.append(status)
    print(f"[{status}] {what}" + (f": {detail}" if detail else ""))


async def _wait_for(events, want, timeout):
    """Read engine-protocol events until want(ev) is truthy; returns (event, all events seen)."""
    seen = []

    async def go():
        async for ev in events:
            seen.append(ev)
            if ev.get("type") == "error":
                raise RuntimeError((ev.get("error") or {}).get("message", str(ev)))
            if want(ev):
                return ev
        raise RuntimeError("the voice model closed the connection")
    return await asyncio.wait_for(go(), timeout), seen


async def check_voice(settings, catalog) -> None:
    """Connects to the configured voice model and exercises what a call needs:
    the session config, spoken audio with a transcript, and a tool call."""
    provider = settings.active_voice_provider
    label = {"openai": f"OpenAI Realtime ({settings.realtime_model})",
             "gemini": f"Gemini Live ({settings.gemini_live_model})"}[provider]
    try:
        rt = await open_voice_connection(settings, catalog)
    except Exception as exc:
        report(FAIL, f"{label}: connect", f"{type(exc).__name__}: {exc}")
        return
    events = rt.events()
    try:
        await rt.send(session_update(settings, catalog, catalog.arms["A"]))
        await _wait_for(events, lambda e: e.get("type") == "session.updated", 15)
        report(OK, f"{label}: accepted the session (prompt, tools, voice)")

        await rt.send({"type": "response.create",
                       "response": {"instructions": 'Say exactly: "Setup check complete."'}})
        _, seen = await _wait_for(events, lambda e: e.get("type") == "response.done", 25)
        audio_ms = sum(len(base64.b64decode(e.get("delta", ""))) for e in seen if e["type"].endswith("audio.delta")) / 8
        said = " ".join(e.get("transcript", "") for e in seen if e["type"].endswith("transcript.done")).strip()
        dropped = getattr(rt, "close_reason", "")
        if dropped:
            report(FAIL, f"{label}: spoke", f"Gemini dropped the connection mid-reply ({dropped}). This is usually a "
                   "temporary problem on Google's side: run the check again. If it keeps happening, try "
                   "GEMINI_LIVE_MODEL=gemini-3.1-flash-live-preview in .env.")
            return
        if audio_ms > 300:
            report(OK, f"{label}: spoke", f"{audio_ms / 1000:.1f}s of audio" + (f' ("{said}")' if said else ""))
        else:
            report(FAIL, f"{label}: spoke", "no audio came back")

        await rt.send({"type": "response.create", "response": {
            "instructions": "Call the wait_for_caller tool now. This is a system test; don't say anything first."}})
        call, _ = await _wait_for(events, lambda e: e.get("type") == "response.function_call_arguments.done", 25)
        await rt.send({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": call.get("call_id"), "output": json.dumps({"ok": True})}})
        report(OK, f"{label}: called a tool", call.get("name", ""))
    except asyncio.TimeoutError:
        report(FAIL, f"{label}", "timed out waiting for the model (check the key, the model name and your internet)")
    except Exception as exc:
        report(FAIL, f"{label}", str(exc)[:300])
    finally:
        await rt.close()


def check_text(settings) -> None:
    from switchboard.text_agent import describe_model_error, make_text_client
    from switchboard.tools import chat_tool_schemas
    label = f"Text model {settings.text_model} ({settings.text_provider})"
    try:
        r = make_text_client(settings).chat.completions.create(
            model=settings.text_model, tools=chat_tool_schemas(), temperature=0,
            messages=[{"role": "system", "content": "You are testing tool use."},
                      {"role": "user", "content": "Call the wait_for_caller tool now."}])
        msg = r.choices[0].message
        if msg.tool_calls:
            report(OK, label, "answers and calls tools")
        else:
            report(WARN, label, "answered, but didn't call the tool; typed calls may not route correctly")
    except Exception as exc:
        report(FAIL, label, f"{describe_model_error(exc)} [{str(exc)[:160]}]")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configure", action="store_true", help="set the Twilio number's voice webhook")
    args = ap.parse_args()
    s = get_settings()
    catalog = load_catalog()

    print("Settings")
    phone = bool(s.twilio_account_sid or s.public_base_url)
    voice = s.active_voice_provider
    if voice:
        report(OK, "Voice model", {"openai": "OpenAI Realtime (OPENAI_API_KEY)", "gemini": "Gemini Live (GEMINI_API_KEY)"}[voice])
    else:
        report(WARN, "Voice model", "no key set. Add GEMINI_API_KEY (free from Google AI Studio) for spoken calls. "
                                    "Browser voice and Type still work with a text model key.")
    if s.text_api_key:
        report(OK, "Text model", f"{s.text_model} via {s.text_provider}")
    else:
        report(FAIL, "Text model", "no key set (GEMINI_API_KEY, OPENAI_API_KEY or TEXT_API_KEY)")
    for name, value, required in [
        ("TWILIO_ACCOUNT_SID", s.twilio_account_sid, phone), ("TWILIO_AUTH_TOKEN", s.twilio_auth_token, phone),
        ("TWILIO_PHONE_NUMBER", s.twilio_phone_number, phone), ("PUBLIC_BASE_URL", s.public_base_url, phone),
        ("DASHBOARD_PASSWORD", s.dashboard_password, False),
    ]:
        if not phone and name.startswith(("TWILIO", "PUBLIC")):
            continue
        if value:
            report(OK, name, "set")
        else:
            report(FAIL if required else WARN, name, "missing" + ("" if required else " (fine on your laptop; set it before putting the app online)"))
    if s.public_base_url and not s.public_base_url.startswith("https://"):
        report(FAIL, "PUBLIC_BASE_URL", "must start with https://")
    print(f"      config fingerprint {catalog.fingerprint} · {len(catalog.verticals)} verticals · "
          f"{len(catalog.buyers)} buyers · arms {', '.join(catalog.arms)}")

    print("\nModels (live checks; each makes one short, real request)")
    if voice:
        asyncio.run(check_voice(s, catalog))
    if s.text_api_key:
        check_text(s)

    if not phone:
        print("\nPhone line: not configured (optional). The web app works without it.")
    print("\nTwilio" if phone else "")
    if s.twilio_account_sid and s.twilio_auth_token:
        try:
            from twilio.rest import Client
            client = Client(s.twilio_account_sid, s.twilio_auth_token)
            acct = client.api.accounts(s.twilio_account_sid).fetch()
            if acct.type == "Trial":
                report(WARN, "Twilio account is a Trial",
                       "callers hear a trial message first, and unverified numbers may be blocked. Upgrade before sharing the number.")
            else:
                report(OK, "Twilio account", f"{acct.friendly_name} ({acct.status})")
            nums = client.incoming_phone_numbers.list(phone_number=s.twilio_phone_number) if s.twilio_phone_number else []
            if not nums:
                report(FAIL, "Twilio number", f"{s.twilio_phone_number or '(unset)'} not found on this account")
            else:
                num = nums[0]
                want = f"{s.public_base_url}/twilio/voice"
                if args.configure and s.public_base_url:
                    num.update(voice_url=want, voice_method="POST")
                    report(OK, "Twilio number webhook updated", want)
                elif num.voice_url == want:
                    report(OK, "Twilio number webhook", want)
                else:
                    report(FAIL, "Twilio number webhook", f"is {num.voice_url!r}, should be {want!r} (run with --configure)")
        except Exception as exc:
            report(FAIL, "Twilio API", str(exc)[:200])

    if s.public_base_url:
        print("\nPublic URL")
        try:
            with urllib.request.urlopen(f"{s.public_base_url}/healthz", timeout=10) as r:
                body = json.loads(r.read())
            report(OK if body.get("bot_enabled") else WARN, "Server reachable",
                   "line is answering" if body.get("bot_enabled") else "reachable, but the kill switch is ON")
        except Exception as exc:
            report(FAIL, "Server reachable", f"{s.public_base_url}/healthz -> {exc}")

    fails = results.count(FAIL)
    print(f"\n{'Ready to take calls.' if not fails else f'{fails} problem(s) to fix first.'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
