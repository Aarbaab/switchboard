"""Talk to the agent by typing, as if you were the caller. Useful for prompt
iteration without dialling in.

    python -m scripts.console            # arm A
    python -m scripts.console --arm B

Type /0 to press zero, /silent for dead air, /quit to hang up.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.run_scenarios import make_client  # noqa: E402
from switchboard.catalog import load_catalog  # noqa: E402
from switchboard.settings import get_settings  # noqa: E402
from switchboard.store import Store  # noqa: E402
from switchboard.text_agent import HANG_UP, PRESS_ZERO, SILENT, TextCall  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="A", choices=["A", "B"])
    ap.add_argument("--model", help="agent model (default TEXT_MODEL)")
    args = ap.parse_args()
    settings = get_settings()
    call = TextCall(make_client(settings), args.model or settings.text_model, load_catalog(), Store(":memory:"),
                    variant=args.arm)
    shown = 0

    def show():
        nonlocal shown
        for t in call.transcript[shown:]:
            if t.who == "bot":
                print(f"\n  AGENT: {t.text}")
            elif t.who == "tool":
                print(f"   (tool {t.text} -> {json.dumps(t.data['result'])})")
            elif t.who == "system":
                print(f"   [{t.text}]")
        shown = len(call.transcript)

    show()
    while not call.done:
        try:
            text = input("\n  YOU: ").strip()
        except (EOFError, KeyboardInterrupt):
            text = "/quit"
        text = {"/0": PRESS_ZERO, "/silent": SILENT, "/quit": HANG_UP}.get(text, text)
        call.caller_says(text)
        show()
    record = call.record()
    print(f"\nOutcome: {call.outcome}" + (f" · buyer {record.get('buyer_name')}" if record.get("buyer_name") else ""))


if __name__ == "__main__":
    main()
