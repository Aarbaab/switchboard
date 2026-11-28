"""Put your Gemini key into .env (creating .env from .env.example if needed).

    python -m scripts.set_key               # asks for the key
    python -m scripts.set_key --if-missing  # only asks if no model key is set yet (used by the start files)
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV, EXAMPLE = ROOT / ".env", ROOT / ".env.example"


def has_key(text: str) -> bool:
    return any(re.search(rf"^{name}=\S+", text, re.M) for name in ("GEMINI_API_KEY", "OPENAI_API_KEY", "TEXT_API_KEY"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--if-missing", action="store_true")
    args = ap.parse_args()
    if not ENV.exists():
        shutil.copy(EXAMPLE, ENV)
    text = ENV.read_text(encoding="utf-8")
    if args.if_missing and has_key(text):
        return 0
    print("\nPaste your free Gemini API key and press Enter.")
    print("(Get one at https://aistudio.google.com/apikey : sign in, then 'Create API key'.)")
    key = input("> ").strip().strip('"').strip("'")
    if not key:
        print("No key entered. You can run this again any time, or edit the .env file.")
        return 1
    if not key.startswith(("AQ.", "AIza")):
        print("Note: Gemini keys start with 'AQ.' (new) or 'AIza' (older). Saving it anyway.")
    if re.search(r"^GEMINI_API_KEY=.*$", text, re.M):
        text = re.sub(r"^GEMINI_API_KEY=.*$", lambda _: f"GEMINI_API_KEY={key}", text, count=1, flags=re.M)
    else:
        text = f"GEMINI_API_KEY={key}\n" + text
    ENV.write_text(text, encoding="utf-8")
    print("Saved to .env.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
