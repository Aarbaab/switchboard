"""Runtime settings, read from environment variables (or a .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # optional: load a local .env when present
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parent.parent
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
CONFIG_DIR = ROOT / "config"


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw not in (None, "") else default


@dataclass
class Settings:
    # --- OpenAI (voice) ---
    openai_api_key: str = field(default_factory=lambda: os.environ.get("OPENAI_API_KEY", ""))
    realtime_model: str = field(default_factory=lambda: os.environ.get("REALTIME_MODEL", "gpt-realtime-2.1"))
    realtime_voice: str = field(default_factory=lambda: os.environ.get("REALTIME_VOICE", "marin"))
    realtime_url: str = field(default_factory=lambda: os.environ.get("REALTIME_URL", "wss://api.openai.com/v1/realtime"))
    transcribe_model: str = field(default_factory=lambda: os.environ.get("TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe"))

    # --- Gemini (free tier available): Live voice model + text model ---
    gemini_api_key: str = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY", ""))
    gemini_live_model: str = field(default_factory=lambda: os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.8-live"))
    gemini_voice: str = field(default_factory=lambda: os.environ.get("GEMINI_VOICE", "Kore"))
    gemini_text_model: str = field(default_factory=lambda: os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.8-flash"))

    # Which voice model answers calls: auto (OpenAI if its key is set, else Gemini), openai or gemini.
    voice_provider: str = field(default_factory=lambda: os.environ.get("VOICE_PROVIDER", "auto").strip().lower())

    # --- Text model (typed calls, browser voice, scenario tests). Defaults to whichever key you have:
    # TEXT_API_KEY (e.g. OpenRouter, with TEXT_BASE_URL), else OpenAI, else Gemini's OpenAI-compatible endpoint.
    text_model: str = field(default_factory=lambda: os.environ.get("TEXT_MODEL", ""))
    text_base_url: str = field(default_factory=lambda: os.environ.get("TEXT_BASE_URL", ""))
    text_api_key: str = field(default_factory=lambda: os.environ.get("TEXT_API_KEY", ""))

    # --- Twilio ---
    twilio_account_sid: str = field(default_factory=lambda: os.environ.get("TWILIO_ACCOUNT_SID", ""))
    twilio_auth_token: str = field(default_factory=lambda: os.environ.get("TWILIO_AUTH_TOKEN", ""))
    twilio_phone_number: str = field(default_factory=lambda: os.environ.get("TWILIO_PHONE_NUMBER", ""))
    validate_twilio_signature: bool = field(default_factory=lambda: _bool("VALIDATE_TWILIO_SIGNATURE", True))
    demo_transfer_number: str = field(default_factory=lambda: os.environ.get("DEMO_TRANSFER_NUMBER", ""))

    # --- Hosting ---
    public_base_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_BASE_URL", "").rstrip("/"))
    db_path: str = field(default_factory=lambda: os.environ.get("DB_PATH", str(ROOT / "data" / "switchboard.db")))
    timezone: str = field(default_factory=lambda: os.environ.get("TIMEZONE", "America/Vancouver"))
    hash_salt: str = field(default_factory=lambda: os.environ.get("HASH_SALT", "switchboard-demo-salt"))
    seed_synthetic_history: bool = field(default_factory=lambda: _bool("SEED_SYNTHETIC_HISTORY", True))

    # --- Dashboard access ---
    dashboard_user: str = field(default_factory=lambda: os.environ.get("DASHBOARD_USER", "panel"))
    dashboard_password: str = field(default_factory=lambda: os.environ.get("DASHBOARD_PASSWORD", ""))

    # --- Public hosting ---
    # PUBLIC_DEMO=true: anyone can use the app, so each visitor only sees their own calls, calls are
    # rate-limited per visitor and per IP, live calls are deleted after a while, and admin actions
    # (kill switch, clearing calls, review verdicts) need ADMIN_PASSWORD (or are off when it's unset).
    public_demo: bool = field(default_factory=lambda: _bool("PUBLIC_DEMO", False))
    admin_user: str = field(default_factory=lambda: os.environ.get("ADMIN_USER", "admin"))
    admin_password: str = field(default_factory=lambda: os.environ.get("ADMIN_PASSWORD", ""))
    max_calls_per_visitor_per_day: int = field(default_factory=lambda: _int("MAX_CALLS_PER_VISITOR_PER_DAY", 8))
    max_calls_per_ip_per_day: int = field(default_factory=lambda: _int("MAX_CALLS_PER_IP_PER_DAY", 20))
    live_call_retention_hours: float = field(default_factory=lambda: _float("LIVE_CALL_RETENTION_HOURS", -1))

    # --- Guardrails ---
    bot_enabled: bool = field(default_factory=lambda: _bool("BOT_ENABLED", True))
    max_call_seconds: float = field(default_factory=lambda: _float("MAX_CALL_SECONDS", 300))
    wrapup_at_seconds: float = field(default_factory=lambda: _float("WRAPUP_AT_SECONDS", 270))
    silence_reprompt_seconds: float = field(default_factory=lambda: _float("SILENCE_REPROMPT_SECONDS", 10))
    max_silence_reprompts: int = field(default_factory=lambda: _int("MAX_SILENCE_REPROMPTS", 2))
    max_unclear_turns: int = field(default_factory=lambda: _int("MAX_UNCLEAR_TURNS", 2))
    ending_safety_seconds: float = field(default_factory=lambda: _float("ENDING_SAFETY_SECONDS", 15))
    max_calls_per_number_per_day: int = field(default_factory=lambda: _int("MAX_CALLS_PER_NUMBER_PER_DAY", 6))
    max_calls_per_day: int = field(default_factory=lambda: _int("MAX_CALLS_PER_DAY", 150))
    max_concurrent_calls: int = field(default_factory=lambda: _int("MAX_CONCURRENT_CALLS", 3))
    duplicate_window_days: int = field(default_factory=lambda: _int("DUPLICATE_WINDOW_DAYS", 30))

    def __post_init__(self) -> None:
        if self.live_call_retention_hours < 0:      # not set: keep forever locally, 24 hours when public
            self.live_call_retention_hours = 24 if self.public_demo else 0
        # Resolve the text model from whichever key is available.
        if self.text_api_key:
            self.text_provider = "custom" if self.text_base_url else "openai"
        elif self.openai_api_key:
            self.text_api_key, self.text_provider = self.openai_api_key, "openai"
        elif self.gemini_api_key:
            self.text_api_key, self.text_provider = self.gemini_api_key, "gemini"
            self.text_base_url = self.text_base_url or GEMINI_OPENAI_BASE_URL
        else:
            self.text_provider = "none"
        if not self.text_model:
            self.text_model = self.gemini_text_model if self.text_provider == "gemini" else "gpt-4o-mini"

    @property
    def active_voice_provider(self) -> str | None:
        """The voice model that will answer calls, or None if no key is set."""
        if self.voice_provider == "openai":
            return "openai" if self.openai_api_key else None
        if self.voice_provider == "gemini":
            return "gemini" if self.gemini_api_key else None
        if self.openai_api_key:
            return "openai"
        if self.gemini_api_key:
            return "gemini"
        return None


def get_settings() -> Settings:
    return Settings()
