import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from switchboard.catalog import load_catalog  # noqa: E402
from switchboard.store import Store  # noqa: E402


@pytest.fixture(autouse=True)
def _ignore_your_env_file(monkeypatch):
    """Tests never use the keys in your .env: each test sets exactly what it needs."""
    for name in ("GEMINI_API_KEY", "OPENAI_API_KEY", "TEXT_API_KEY", "TEXT_BASE_URL", "TEXT_MODEL",
                 "VOICE_PROVIDER", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_PHONE_NUMBER",
                 "PUBLIC_BASE_URL", "DASHBOARD_PASSWORD", "DB_PATH"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def catalog():
    return load_catalog()


@pytest.fixture
def store():
    return Store(":memory:")


# Wednesday 2026-10-21, 10:00 in Victoria (17:00 UTC): business hours everywhere in North America.
WEEKDAY_MORNING = datetime(2026, 10, 21, 17, 0, tzinfo=timezone.utc)
# Wednesday 2026-10-21, 23:30 in Victoria: most buyers closed.
WEEKDAY_NIGHT = datetime(2026, 10, 22, 6, 30, tzinfo=timezone.utc)
