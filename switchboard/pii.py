"""Find and redact sensitive numbers before anything is written to the log.

Callers sometimes volunteer card numbers or SIN/SSNs even when told not to.
Transcripts are redacted before storage, and the bot's own speech is checked
so we can flag (and prove we'd catch) any time it repeats one back.
"""
from __future__ import annotations

import re

_NUMBER_WORDS = {
    "zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}
_WORD_RUN = re.compile(
    r"\b(?:(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)[\s,\-]+){8,}"
    r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b",
    re.IGNORECASE,
)
_DIGIT_RUN = re.compile(r"(?<![\d])(?:\d[\s\-\.]?){8,18}\d(?![\d])")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")


def luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _classify(digits: str) -> str:
    n = len(digits)
    if 13 <= n <= 19 and luhn_ok(digits):
        return "card_number"
    if n == 9 and luhn_ok(digits):
        return "sin"            # Canadian SINs pass the Luhn check
    if n == 9:
        return "ssn"
    if n in (10, 11):
        return "phone_number"
    return "long_number"


def find_pii(text: str) -> list[str]:
    return redact(text)[1]


def redact(text: str) -> tuple[str, list[str]]:
    """Return (redacted_text, sorted list of PII types found)."""
    if not text:
        return text, []
    found: set[str] = set()

    def _words(m: re.Match) -> str:
        digits = "".join(_NUMBER_WORDS[w.lower()] for w in re.findall(r"[a-zA-Z]+", m.group()))
        kind = _classify(digits)
        found.add(kind)
        return f"[{kind.upper()}]"

    def _ssn(m: re.Match) -> str:
        found.add("ssn")
        return "[SSN]"

    def _digits(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group())
        kind = _classify(digits)
        found.add(kind)
        return f"[{kind.upper()}]"

    def _email(m: re.Match) -> str:
        found.add("email")
        return "[EMAIL]"

    out = _WORD_RUN.sub(_words, text)
    out = _SSN.sub(_ssn, out)
    out = _DIGIT_RUN.sub(_digits, out)
    out = _EMAIL.sub(_email, out)
    return out, sorted(found)


SENSITIVE = {"card_number", "sin", "ssn"}


def mask_phone(number: str | None) -> str:
    digits = re.sub(r"\D", "", number or "")
    return f"•••-•••-{digits[-4:]}" if len(digits) >= 4 else "unknown"
