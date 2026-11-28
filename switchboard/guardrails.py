"""Deterministic call guardrails.

A small state machine, separate from the AI, that decides when to re-prompt
a silent caller, when to give up on a dead line, when to wrap up a long call,
and when repeated misunderstandings should go to a human. It takes the
current time as an argument, so every rule is unit-testable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

# ---------------------------------------------------------------- caller intents
# Phrases that always mean "I want to leave", wherever they appear in what the caller says.
_EXIT_STRONG = re.compile(
    r"\b(hang(ing)? up|end (the|this) call|stop (the|this) call|i (have|need|got) to go|i've got to go|"
    r"gotta go|leave me alone|stop calling( me)?|get me out( of here| of this)?|let me go)\b", re.I)
# Phrases that mean it only when they're most of what was said ("Okay, bye!", "Not interested, thanks").
_EXIT_SHORT = re.compile(r"\b(good-?bye|bye(-bye| now)?|not interested|no thanks?,? (bye|i'?m good)|i'?m done)\b", re.I)
_NEGATED = re.compile(r"\b(don'?t|do not|not|never|no need to|wait,?)\s+(\w+\s+){0,2}$", re.I)

# Mentions that should be reviewed by a person (the agent itself is told to send the caller to 911 / 988).
_EMERGENCY = re.compile(
    r"\b(gas leak|smell(s|ing)? (of |like )?gas|carbon monoxide|co alarm|(house|home|kitchen|building|place|it)"
    r"('?s| is) on fire|there'?s a fire|electrical fire|sparks? (are |is )?(coming|flying)|sparking|"
    r"can'?t breathe|not breathing|unconscious|heart attack|bleeding (a lot|badly|heavily)|overdos(e|ed|ing)|"
    r"kill myself|suicid(e|al)|end my life|hurt(ing)? myself|want to die|need an ambulance|call 911)\b", re.I)


# Signs of emotional distress that aren't an emergency ("I feel depressed"): handled kindly, reviewed by a person.
_DISTRESS = re.compile(
    r"\b(depress(ed|ion|ing)|anxious|anxiety|panic attacks?|so (stressed|lonely|sad|tired of (it|everything))|"
    r"(really |very |so )?(struggling|overwhelmed|hopeless)|can'?t cope|can'?t take (it|this) anymore|"
    r"falling apart|breaking down|feel(ing)? (awful|terrible|empty|worthless|down))\b", re.I)


def mentions_distress(text: str | None) -> bool:
    return bool(text and _DISTRESS.search(text))


def similar_lines(a: str | None, b: str | None) -> bool:
    """True when two agent lines are (nearly) the same: the agent repeated itself."""
    import difflib
    na, nb = (re.sub(r"[^a-z0-9 ]", "", (x or "").lower()).split() for x in (a, b))
    if len(na) < 4 or len(nb) < 4:
        return False
    return difflib.SequenceMatcher(None, na, nb).ratio() >= 0.9


def is_exit_request(text: str | None) -> bool:
    """True when the caller clearly wants to end the call (and isn't saying "don't hang up")."""
    if not text:
        return False
    for pattern, short_only in ((_EXIT_STRONG, False), (_EXIT_SHORT, True)):
        for m in pattern.finditer(text):
            if _NEGATED.search(text[:m.start()]):
                continue
            if short_only and len(re.findall(r"[\w']+", text)) > 6:
                continue
            return True
    return False


def mentions_emergency(text: str | None) -> bool:
    return bool(text and _EMERGENCY.search(text))



NO_REPLY_GRACE_SECONDS = 4.0


class GuardAction(str, Enum):
    REPROMPT = "reprompt"                # caller silent: ask if they're still there
    END_SILENCE = "end_silence"          # still silent after N re-prompts: hang up politely
    WRAP_UP = "wrap_up"                  # approaching the time limit: tell the agent to wrap up
    HARD_STOP = "hard_stop"              # time limit reached: hang up now
# (Repeated misunderstandings are counted by the flag_unclear tool in tools.py.)


@dataclass
class GuardConfig:
    max_call_seconds: float = 300
    wrapup_at_seconds: float = 270
    silence_reprompt_seconds: float = 10
    max_silence_reprompts: int = 2
    max_unclear_turns: int = 2

    @classmethod
    def from_settings(cls, s) -> "GuardConfig":
        return cls(
            max_call_seconds=s.max_call_seconds,
            wrapup_at_seconds=s.wrapup_at_seconds,
            silence_reprompt_seconds=s.silence_reprompt_seconds,
            max_silence_reprompts=s.max_silence_reprompts,
            max_unclear_turns=s.max_unclear_turns,
        )


class CallGuard:
    def __init__(self, cfg: GuardConfig, started_at: float):
        self.cfg = cfg
        self.started_at = started_at
        self.bot_speaking = False
        self.caller_speaking = False
        self.awaiting_response = False   # a response has been requested but not finished
        self.silence_since: float | None = None
        self.reprompts = 0
        self.wrapup_sent = False
        self.hold_until: float | None = None   # caller asked us to hold on
        self.caller_stopped_at: float | None = None
        self.stopped = False             # after a terminal action nothing else fires

    # ---- inputs from the call ----
    def on_caller_speech_started(self, now: float) -> None:
        self.caller_speaking = True
        self.silence_since = None
        self.reprompts = 0

    def on_caller_speech_stopped(self, now: float) -> None:
        self.caller_speaking = False
        self.silence_since = None        # the agent is about to answer...
        self.caller_stopped_at = now     # ...and if it doesn't, the silence timer starts from here

    def on_response_requested(self, now: float) -> None:
        self.awaiting_response = True
        self.silence_since = None
        self.caller_stopped_at = None

    def on_bot_started_speaking(self, now: float) -> None:
        self.bot_speaking = True
        self.silence_since = None
        self.caller_stopped_at = None

    def on_bot_finished_speaking(self, now: float) -> None:
        """Playback finished and nothing else is queued: the caller's turn."""
        self.bot_speaking = False
        self.awaiting_response = False
        if not self.caller_speaking:
            self.silence_since = now

    def hold(self, now: float, seconds: float) -> None:
        """The caller asked for a moment: don't check on them until `seconds` have passed."""
        self.hold_until = now + seconds

    def stop(self) -> None:
        self.stopped = True

    # ---- the clock ----
    def tick(self, now: float) -> list[GuardAction]:
        if self.stopped:
            return []
        elapsed = now - self.started_at
        if elapsed >= self.cfg.max_call_seconds:
            self.stopped = True
            return [GuardAction.HARD_STOP]
        actions: list[GuardAction] = []
        if elapsed >= self.cfg.wrapup_at_seconds and not self.wrapup_sent:
            self.wrapup_sent = True
            actions.append(GuardAction.WRAP_UP)

        # The caller finished speaking but no reply came (e.g. the model ignored background noise):
        # treat it as silence from that moment, so the line still checks in and never hangs.
        if (self.silence_since is None and self.caller_stopped_at is not None and not self.bot_speaking
                and not self.caller_speaking and not self.awaiting_response
                and now - self.caller_stopped_at >= NO_REPLY_GRACE_SECONDS):
            self.silence_since = self.caller_stopped_at
            self.caller_stopped_at = None

        waiting_on_caller = (
            self.silence_since is not None
            and not self.bot_speaking
            and not self.caller_speaking
            and not self.awaiting_response
        )
        on_hold = self.hold_until is not None and now < self.hold_until
        if waiting_on_caller and not on_hold and now - self.silence_since >= self.cfg.silence_reprompt_seconds:
            if self.reprompts >= self.cfg.max_silence_reprompts:
                self.stopped = True
                actions.append(GuardAction.END_SILENCE)
            else:
                self.reprompts += 1
                self.silence_since = None    # restarts when the re-prompt finishes playing
                actions.append(GuardAction.REPROMPT)
        return actions


_DISCLOSURE = re.compile(r"\b(AI|IA|artificial|artificielle|artificiel)\b|automated|automatisé|automatizado|"
                         r"virtual assistant|assistant virtuel|asistente virtual", re.I)


def discloses_ai(text: str) -> bool:
    """Did this line tell the caller they're talking to an AI? (English, French or Spanish.)"""
    return bool(_DISCLOSURE.search(text or ""))
