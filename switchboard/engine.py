"""Deterministic qualification and routing.

The AI's only job is conversation: it collects answers and hands them over.
Everything that matters commercially — is the caller qualified, which buyer
gets the call, at what price — is decided here, in plain code that can be
unit-tested and explained line by line.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from .catalog import Buyer, Catalog, Question, Vertical
from .regions import Region, parse_location

# The agent is told to pass English option values, but if a French or Spanish word slips through
# ("oui", "propriétaire", "techo") it should still validate rather than fail the call.
_TRUE = {"true", "yes", "y", "yeah", "yep", "i do", "i am", "correct", "1",
         "oui", "ouais", "si", "sí", "claro", "correcto", "c'est ca", "exact", "bien sur"}
_FALSE = {"false", "no", "n", "nope", "i don't", "i do not", "not", "0", "none",
          "non", "pas", "nada", "ninguno", "aucun"}

# Light synonym table so "furnace" or "mobile home" still map cleanly.
_ALIASES = {
    "heating": "hvac", "cooling": "hvac", "furnace": "hvac", "ac": "hvac", "air_conditioning": "hvac",
    "heat_pump": "hvac", "roof": "roofing", "plumber": "plumbing", "window": "windows",
    "electrician": "electrical", "mobile": "mobile_home", "trailer": "mobile_home",
    "buy": "buying", "sell": "selling", "car_crash": "car_accident", "auto_accident": "car_accident",
    "work_injury": "workplace_injury", "slip": "slip_and_fall", "fall": "slip_and_fall",
    "asap": "emergency", "urgent": "emergency", "researching": "just_researching",
    "just_looking": "just_researching", "browsing": "just_researching",
    # French
    "maison": "house", "condo": "condo", "appartement": "condo", "maison_de_ville": "townhouse",
    "maison_mobile": "mobile_home", "toit": "roofing", "toiture": "roofing", "chauffage": "hvac",
    "climatisation": "hvac", "thermopompe": "hvac", "plomberie": "plumbing", "fenetres": "windows",
    "fenetre": "windows", "electricite": "electrical", "urgence": "emergency", "urgent_e": "emergency",
    "acheter": "buying", "achat": "buying", "vendre": "selling", "vente": "selling", "les_deux": "both",
    "neuf": "new", "neuve": "new", "usagee": "used", "usage": "used", "occasion": "used",
    "accident_de_voiture": "car_accident", "accident_de_travail": "workplace_injury", "chute": "slip_and_fall",
    "aucune": "none", "quelques": "some", "beaucoup": "heavy", "je_me_renseigne": "just_researching",
    # Spanish
    "casa": "house", "techo": "roofing", "calefaccion": "hvac", "aire_acondicionado": "hvac",
    "plomeria": "plumbing", "ventanas": "windows", "electricidad": "electrical", "urgente": "emergency",
    "comprar": "buying", "vender": "selling", "ambos": "both", "nuevo": "new", "usado": "used",
    "cualquiera": "either", "accidente_de_auto": "car_accident", "accidente_de_trabajo": "workplace_injury",
    "caida": "slip_and_fall", "solo_mirando": "just_researching",
}
_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


# ---------------------------------------------------------------- validation

@dataclass
class Validation:
    ok: bool
    normalized: dict = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    invalid: dict[str, str] = field(default_factory=dict)
    region: Region | None = None


def _strip_accents(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _norm_token(value: object) -> str:
    return re.sub(r"[\s\-]+", "_", _strip_accents(str(value).strip().lower()))


def normalize_answer(q: Question, value: object) -> tuple[object | None, str | None]:
    """Return (normalized_value, error_message)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "missing"
    if q.type == "bool":
        if isinstance(value, bool):
            return value, None
        token = str(value).strip().lower().rstrip(".!")
        if token in _TRUE or _strip_accents(token) in _TRUE:
            return True, None
        if token in _FALSE or _strip_accents(token) in _FALSE:
            return False, None
        return None, "expected yes or no"
    if q.type == "int":
        if isinstance(value, bool):
            return None, "expected a number"
        if isinstance(value, (int, float)):
            num = int(round(value))
        else:
            m = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
            if not m:
                return None, "expected a number"
            num = int(round(float(m.group())))
        if q.min is not None and num < q.min:
            return None, f"must be at least {q.min}"
        if q.max is not None and num > q.max:
            return None, f"must be at most {q.max}"
        return num, None
    if q.type == "choice":
        token = _norm_token(value)
        token = _ALIASES.get(token, token)
        if token in q.options:
            return token, None
        for opt in q.options:  # tolerate "within two weeks" vs within_2_weeks, etc.
            if token.startswith(opt) or opt.startswith(token):
                return opt, None
        return None, "expected one of: " + ", ".join(q.options)
    return None, f"unknown question type {q.type}"


def validate(vertical: Vertical, location: str | None, answers: dict | None) -> Validation:
    answers = answers or {}
    result = Validation(ok=True)
    region = parse_location(location)
    if location in (None, ""):
        result.missing.append("location")
    elif region is None:
        result.invalid["location"] = ("not a valid US ZIP code or Canadian postal code, or a city, province "
                                      "or state we recognise; ask for the postal code or the nearest city")
    result.region = region

    for q in vertical.questions:
        value, err = normalize_answer(q, answers.get(q.key))
        if err == "missing":
            result.missing.append(q.key)
        elif err:
            result.invalid[q.key] = err
        else:
            result.normalized[q.key] = value
    result.ok = not result.missing and not result.invalid
    return result


def check_disqualify(vertical: Vertical, answers: dict) -> str | None:
    """Vertical-wide hard rules. Returns a caller-facing reason, or None."""
    for rule in vertical.disqualify:
        value = answers.get(rule["field"])
        if "equals" in rule and value == rule["equals"]:
            return rule["reason"]
        if "greater_than" in rule and isinstance(value, (int, float)) and value > rule["greater_than"]:
            return rule["reason"]
    return None


# ------------------------------------------------------------------ auction

@dataclass
class Candidate:
    buyer_id: str
    buyer_name: str
    bid: float
    eligible: bool
    reason: str               # "eligible" or why it was excluded


@dataclass
class AuctionResult:
    winner: Candidate | None
    candidates: list[Candidate]

    def as_dict(self) -> dict:
        return {
            "winner": self.winner.buyer_id if self.winner else None,
            "candidates": [c.__dict__ for c in self.candidates],
        }


def is_open(buyer: Buyer, now: datetime) -> bool:
    if buyer.hours == "always":
        return True
    h = buyer.hours
    local = now.astimezone(ZoneInfo(h["tz"]))
    if _DAYS[local.weekday()] not in h["days"]:
        return False
    hhmm = local.strftime("%H:%M")
    return h["open"] <= hhmm < h["close"]


def filter_failure(buyer: Buyer, answers: dict) -> str | None:
    f = buyer.filters or {}
    for key, want in (f.get("require") or {}).items():
        if answers.get(key) != want:
            return f"requires {key}={want}"
    for key, banned in (f.get("exclude") or {}).items():
        if answers.get(key) in banned:
            return f"excludes {key}={answers.get(key)}"
    for key, low in (f.get("min") or {}).items():
        if answers.get(key) is None or answers[key] < low:
            return f"requires {key} >= {low}"
    for key, high in (f.get("max") or {}).items():
        if answers.get(key) is None or answers[key] > high:
            return f"requires {key} <= {high}"
    return None


def run_auction(
    catalog: Catalog,
    vertical_id: str,
    region: Region,
    answers: dict,
    now: datetime,
    transfers_today: dict[str, int] | None = None,
    duplicate_buyers: set[str] | None = None,
) -> AuctionResult:
    """Every buyer in the vertical is evaluated and the reason is recorded,
    so each routing decision can be audited after the call."""
    transfers_today = transfers_today or {}
    duplicate_buyers = duplicate_buyers or set()
    candidates: list[Candidate] = []
    for b in catalog.buyers_for(vertical_id):
        if region.zone not in b.zones:
            reason = f"does not cover {region.zone}"
        elif not is_open(b, now):
            reason = "closed right now"
        elif transfers_today.get(b.id, 0) >= b.daily_cap:
            reason = f"daily cap of {b.daily_cap} reached"
        elif b.id in duplicate_buyers:
            reason = "duplicate caller (already sent to this buyer recently)"
        else:
            reason = filter_failure(b, answers) or "eligible"
        candidates.append(Candidate(b.id, b.name, b.bid, reason == "eligible", reason))

    # Highest bid wins; ties go to the buyer with more cap remaining.
    eligible = [c for c in candidates if c.eligible]
    remaining = {b.id: b.daily_cap - transfers_today.get(b.id, 0) for b in catalog.buyers_for(vertical_id)}
    eligible.sort(key=lambda c: (-c.bid, -remaining[c.buyer_id], c.buyer_id))
    ranked = eligible + [c for c in candidates if not c.eligible]
    return AuctionResult(winner=eligible[0] if eligible else None, candidates=ranked)
