"""Tools the agent can call, and the code that executes them.

Shared by the live phone bridge and the text simulator, so the scenario
tests exercise exactly the logic that runs on real calls.
"""
from __future__ import annotations

import re

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .catalog import Catalog
from .engine import check_disqualify, run_auction, validate
from .pii import redact
from .store import Store

END_REASONS = ["not_qualified", "no_buyer", "declined_transfer", "wrong_number", "info_only",
               "caller_request", "abusive", "safety_redirect", "unsupported_service"]
# Services callers ask for that the line doesn't offer, grouped so demand can be counted.
UNMET_CATEGORIES = {
    "pest_control": "Pest control", "moving": "Moving", "landscaping": "Landscaping & yard",
    "cleaning": "Cleaning", "appliance_repair": "Appliance repair", "car_repair": "Car repair & towing",
    "mortgage_loans": "Mortgages & loans", "life_health_insurance": "Life & health insurance",
    "renters_business_insurance": "Renters & business insurance", "pet_travel_insurance": "Pet & travel insurance",
    "dental_medical": "Dentist or doctor", "legal": "Lawyers & legal help",
    "other": "Something else",
}
OFF_TOPIC_KINDS = ["general_question", "chit_chat", "opinion_or_politics", "about_the_assistant",
                   "advice_request", "unsupported_service", "other"]
OFF_TOPIC_WARN_AT = 3     # tell the agent to wrap up
OFF_TOPIC_END_AT = 4      # the system ends the call (politely) if it still hasn't
HOLD_SECONDS = 30

TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "name": "submit_qualification",
        "description": ("Submit the caller's answers once you have collected all of them for one vertical. "
                        "The system checks eligibility and finds a provider. Returns status incomplete, "
                        "not_qualified, no_buyer or matched."),
        "parameters": {
            "type": "object",
            "properties": {
                "vertical": {"type": "string", "description": "Vertical id, e.g. home_services"},
                "location": {"type": "string", "description": "US ZIP code or Canadian postal code; if the caller "
                             "doesn't know it, their city plus province or state (e.g. 'Victoria, BC')"},
                "answers": {"type": "object", "description": "Map of question key to the caller's answer",
                            "additionalProperties": True},
            },
            "required": ["vertical", "location", "answers"],
        },
    },
    {
        "type": "function",
        "name": "transfer_call",
        "description": ("Transfer the call. target 'buyer' connects to the provider returned by "
                        "submit_qualification (only after the caller agrees). target 'human' connects to a team member."),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "enum": ["buyer", "human"]},
                "reason": {"type": "string", "description": "Short reason, for the log"},
            },
            "required": ["target"],
        },
    },
    {
        "type": "function",
        "name": "end_call",
        "description": "End the call after saying goodbye.",
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "enum": END_REASONS},
                "summary": {"type": "string", "description": "One-sentence summary of the call, for the log"},
            },
            "required": ["reason"],
        },
    },
    {
        "type": "function",
        "name": "note_off_topic",
        "description": ("Record that the caller said something unrelated to finding a provider (a general "
                        "question, chit-chat, opinions, questions about you, advice, a service we don't cover). "
                        "Call it every time, then steer back."),
        "parameters": {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": OFF_TOPIC_KINDS},
                           "note": {"type": "string", "description": "A few words on what they asked"}},
            "required": ["kind"],
        },
    },
    {
        "type": "function",
        "name": "note_unmet_demand",
        "description": ("Record a service the caller wants that this line doesn't offer, so the business can see "
                        "what callers are asking for. Call it before telling them it isn't covered."),
        "parameters": {
            "type": "object",
            "properties": {"category": {"type": "string", "enum": list(UNMET_CATEGORIES)},
                           "service": {"type": "string", "description": "What they asked for, in a few words"}},
            "required": ["category"],
        },
    },
    {
        "type": "function",
        "name": "wait_for_caller",
        "description": ("The caller asked you to hold on or needs a moment (for example to find a postal code). "
                        "Gives them extra time before the line checks whether they're still there."),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "type": "function",
        "name": "flag_unclear",
        "description": "Record that you could not understand the caller's last turn.",
        "parameters": {
            "type": "object",
            "properties": {"note": {"type": "string", "description": "What was unclear"}},
        },
    },
]


def chat_tool_schemas() -> list[dict]:
    """Same tools in Chat Completions format (used by the text simulator)."""
    return [{"type": "function", "function": {k: v for k, v in t.items() if k != "type"}} for t in TOOL_SCHEMAS]


@dataclass
class Action:
    """A terminal step the call bridge must carry out after the closing line."""
    kind: str                    # transfer_buyer | transfer_human | escalate | end
    outcome: str                 # stored on the call record
    detail: str = ""             # buyer name, or why the system is ending the call ("exit", "off_topic")
    already_spoke: bool = True   # False when the system, not the model, triggered it


def closing_kind(a: Action) -> str:
    """Which closing line the system asks for when it (not the model) ends the call."""
    if a.kind in ("transfer_buyer", "transfer_human", "escalate"):
        return a.kind
    if a.outcome == "ended_silence":
        return "silence"
    if a.detail in ("exit", "off_topic"):
        return a.detail
    return "end"


@dataclass
class ToolOutcome:
    output: dict
    action: Action | None = None
    logged_args: dict | None = None      # the redacted arguments, as stored in the call log


@dataclass
class CallContext:
    call_sid: str
    caller_hash: str
    now: Callable[[], datetime]
    elapsed: Callable[[], float]
    match: dict | None = None
    unclear_turns: int = 0
    off_topic_turns: int = 0            # consecutive; reset when the caller gets back on track
    off_topic_total: int = 0
    unmet: list = field(default_factory=list)   # services asked for that we don't offer
    hold_requested: bool = False        # set by wait_for_caller; the voice bridge extends the silence timer
    pii_seen: set = field(default_factory=set)


class ToolExecutor:
    def __init__(self, catalog: Catalog, store: Store, ctx: CallContext, *, max_unclear_turns: int = 2,
                 duplicate_window_days: int = 30):
        self.catalog = catalog
        self.store = store
        self.ctx = ctx
        self.max_unclear_turns = max_unclear_turns
        self.duplicate_window_days = duplicate_window_days

    # -------------------------------------------------------------- dispatch
    def execute(self, name: str, raw_args: str | dict | None) -> ToolOutcome:
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        except json.JSONDecodeError:
            args = {}
            outcome = ToolOutcome({"error": "arguments were not valid JSON; try again"})
        else:
            handler = getattr(self, f"_tool_{name}", None)
            outcome = handler(args) if handler else ToolOutcome({"error": f"unknown tool {name}"})
        safe_args = json.loads(redact(json.dumps(args))[0]) if args else {}
        loc = safe_args.get("location")
        if isinstance(loc, str) and re.search(r"\d", loc):   # a code: keep only the area (first 3 characters)
            safe_args["location"] = loc.replace(" ", "")[:3].upper() + "…"
        outcome.logged_args = safe_args
        self.store.add_event(self.ctx.call_sid, self.ctx.elapsed(), "tool", name,
                             {"args": safe_args, "result": outcome.output,
                              "action": outcome.action.kind if outcome.action else None})
        return outcome

    # ---------------------------------------------------------------- tools
    def _tool_submit_qualification(self, args: dict) -> ToolOutcome:
        vertical = self.catalog.verticals.get(str(args.get("vertical", "")).strip())
        if vertical is None:
            return ToolOutcome({"status": "incomplete",
                                "error": "unknown vertical",
                                "valid_verticals": list(self.catalog.verticals)})
        answers = args.get("answers") or {}
        if isinstance(answers, str):
            try:
                answers = json.loads(answers)
            except json.JSONDecodeError:
                answers = {}
        v = validate(vertical, args.get("location"), answers)
        record = {"vertical": vertical.id}
        if v.region:
            record.update(zone=v.region.zone)
        if not v.ok:
            self.ctx.match = None
            return ToolOutcome({
                "status": "incomplete",
                "missing": v.missing,
                "invalid": v.invalid,
                "next_step": "Ask the caller only for the missing or invalid items, then submit again.",
            })

        qualification = dict(v.normalized, location=v.region.area, region=v.region.label)
        self.ctx.off_topic_turns = 0          # the caller is engaging with a real need
        self.store.update_call(self.ctx.call_sid, vertical=vertical.id, zone=v.region.zone,
                               qualification=qualification)

        reason = check_disqualify(vertical, v.normalized)
        if reason:
            self.ctx.match = None
            return ToolOutcome({"status": "not_qualified", "reason_for_caller": reason,
                                "next_step": "Explain kindly, then call end_call with reason not_qualified."})

        now = self.ctx.now()
        auction = run_auction(
            self.catalog, vertical.id, v.region, v.normalized, now,
            transfers_today=self.store.transfers_today(self.store.local_date(now)),
            duplicate_buyers=self.store.recent_buyers_for_caller(
                self.ctx.caller_hash, self.duplicate_window_days, now),
        )
        self.store.update_call(self.ctx.call_sid, auction=auction.as_dict())
        if auction.winner is None:
            self.ctx.match = None
            closed = any(c.reason == "closed right now" for c in auction.candidates)
            why = ("The providers who cover your area are closed right now."
                   if closed else "We don't have a provider for that in your area yet.")
            return ToolOutcome({"status": "no_buyer", "reason_for_caller": why,
                                "next_step": "Apologise, explain, then call end_call with reason no_buyer."})

        w = auction.winner
        self.ctx.match = {"buyer_id": w.buyer_id, "buyer_name": w.buyer_name, "bid": w.bid}
        return ToolOutcome({
            "status": "matched",
            "provider_name": w.buyer_name,
            "next_step": (f"Tell the caller {w.buyer_name} can help and ask if they'd like to be connected "
                          "now. If yes, call transfer_call with target buyer."),
        })

    def _tool_transfer_call(self, args: dict) -> ToolOutcome:
        target = args.get("target")
        if target == "buyer":
            if not self.ctx.match:
                return ToolOutcome({"error": "No matched provider yet. Collect answers and call "
                                             "submit_qualification first."})
            m = self.ctx.match
            buyer = self.catalog.buyer(m["buyer_id"])
            self.store.update_call(self.ctx.call_sid, buyer_id=m["buyer_id"], buyer_name=m["buyer_name"],
                                   payout=m["bid"])
            return ToolOutcome({"ok": True, "transferring_to": m["buyer_name"],
                                "billable_after_seconds": buyer.billable_seconds if buyer else None},
                               Action("transfer_buyer", "transferred_buyer", m["buyer_name"]))
        if target == "human":
            return ToolOutcome({"ok": True, "transferring_to": "a team member"},
                               Action("transfer_human", "transferred_human"))
        return ToolOutcome({"error": "target must be 'buyer' or 'human'"})

    def _tool_end_call(self, args: dict) -> ToolOutcome:
        reason = args.get("reason") if args.get("reason") in END_REASONS else "info_only"
        summary = redact(str(args.get("summary") or ""))[0][:300]
        self.store.update_call(self.ctx.call_sid, summary=summary or None)
        return ToolOutcome({"ok": True}, Action("end", reason))

    def _tool_note_off_topic(self, args: dict) -> ToolOutcome:
        self.ctx.off_topic_turns += 1
        self.ctx.off_topic_total += 1
        self.store.add_flag(self.ctx.call_sid, "off_topic")
        n = self.ctx.off_topic_turns
        if n >= OFF_TOPIC_END_AT:
            return ToolOutcome({"ok": True, "ending": True},
                               Action("end", "info_only", detail="off_topic", already_spoke=False))
        if n >= OFF_TOPIC_WARN_AT:
            return ToolOutcome({"ok": True, "off_topic_count": n,
                                "next_step": ("The caller has been off-topic several times in a row. Thank them; "
                                              "unless they now need one of our services, say goodbye and call "
                                              "end_call with reason info_only.")})
        return ToolOutcome({"ok": True, "off_topic_count": n,
                            "next_step": "Acknowledge briefly, don't answer it, and ask how you can help them find a provider."})

    def _tool_note_unmet_demand(self, args: dict) -> ToolOutcome:
        category = args.get("category") if args.get("category") in UNMET_CATEGORIES else "other"
        service = redact(str(args.get("service") or UNMET_CATEGORIES[category]))[0][:80]
        self.ctx.unmet.append({"category": category, "service": service})
        self.store.add_flag(self.ctx.call_sid, "unmet_demand")
        self.store.update_call(self.ctx.call_sid, unmet=self.ctx.unmet)
        return ToolOutcome({"ok": True, "next_step": (
            "Tell the caller kindly, in their language, that this line doesn't cover that, then say: 'I can help with insurance, home services like roofing, plumbing or heating, solar, home warranties, real estate, or buying a car. "
            "Can I help you with any of those?' If they "
            "need one of those, carry on; otherwise end_call with reason unsupported_service.")})

    def _tool_wait_for_caller(self, args: dict) -> ToolOutcome:
        self.ctx.hold_requested = True
        return ToolOutcome({"ok": True, "next_step": "Say 'Sure, take your time' and wait quietly."})

    def _tool_flag_unclear(self, args: dict) -> ToolOutcome:
        self.ctx.unclear_turns += 1
        if self.ctx.unclear_turns >= self.max_unclear_turns:
            self.store.add_flag(self.ctx.call_sid, "escalated_unclear")
            return ToolOutcome({"ok": True, "escalating": True},
                               Action("escalate", "transferred_human", already_spoke=False))
        return ToolOutcome({"ok": True, "next_step": "Ask the caller to repeat that in simpler words."})
