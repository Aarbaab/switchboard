"""Why are typed calls slow? Times each piece of one text-model request.

    python -m scripts.speed_test

It checks the network path to Google (IPv4 and IPv6 separately), then times a few
real requests: a tiny one, then the agent's real prompt and tools, with and without
"low" thinking. Each request uses a little of your free quota.
"""
from __future__ import annotations

import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from switchboard.catalog import load_catalog  # noqa: E402
from switchboard.gemini_text import GeminiTextClient  # noqa: E402
from switchboard.prompts import build_instructions  # noqa: E402
from switchboard.settings import get_settings  # noqa: E402
from switchboard.text_agent import describe_model_error  # noqa: E402
from switchboard.tools import chat_tool_schemas  # noqa: E402

HOST = "generativelanguage.googleapis.com"


def connect_time(family: int) -> str:
    try:
        infos = socket.getaddrinfo(HOST, 443, family, socket.SOCK_STREAM)
    except socket.gaierror:
        return "no address (fine)"
    t = time.perf_counter()
    try:
        with socket.create_connection(infos[0][4][:2], timeout=8):
            return f"{(time.perf_counter() - t) * 1000:.0f} ms"
    except OSError as exc:
        return f"FAILED after {time.perf_counter() - t:.1f}s ({exc.__class__.__name__})"


def timed(label: str, client: GeminiTextClient, model: str, **kw) -> None:
    t = time.perf_counter()
    try:
        msg = client.chat.completions.create(model=model, **kw).choices[0].message
        what = msg.content or (f"[tool: {msg.tool_calls[0].function.name}]" if msg.tool_calls else "[empty]")
        print(f"  {label:<44} {time.perf_counter() - t:5.1f}s   {what[:60]!r}")
    except Exception as exc:
        print(f"  {label:<44} {time.perf_counter() - t:5.1f}s   ERROR: {describe_model_error(exc)} [{str(exc)[:120]}]")


def main() -> int:
    s = get_settings()
    if s.text_provider != "gemini":
        print("This test is for a Gemini key (GEMINI_API_KEY in .env).")
        return 1
    print(f"Network path to {HOST}")
    print(f"  IPv4 connect: {connect_time(socket.AF_INET)}")
    print(f"  IPv6 connect: {connect_time(socket.AF_INET6)}")

    catalog = load_catalog()
    system = build_instructions(catalog, catalog.arms["A"])
    convo = [{"role": "system", "content": system}, {"role": "assistant", "content": catalog.arms["A"].greeting},
             {"role": "user", "content": "Hello, how are you?"}]
    print(f"\nRequests to {s.text_model} (each is one real request)")
    low = GeminiTextClient(s.text_api_key)
    default = GeminiTextClient(s.text_api_key, thinking_level=None)
    timed("1. tiny request, low thinking", low, s.text_model, messages=[{"role": "user", "content": "Say hi."}])
    timed("2. tiny request again (connection reused)", low, s.text_model, messages=[{"role": "user", "content": "Say hi."}])
    timed("3. agent prompt + tools, low thinking", low, s.text_model, messages=convo, tools=chat_tool_schemas(), temperature=0.3)
    timed("4. agent prompt + tools, default thinking", default, s.text_model, messages=convo, tools=chat_tool_schemas(), temperature=0.3)
    if low.thinking_level is None:
        print("\n  Note: this model refused the 'low' thinking setting, so it was dropped.")
    print("\nSend these lines to Claude.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
