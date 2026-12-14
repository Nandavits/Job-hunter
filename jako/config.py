"""Pocket's settings: everything comes from .env (keys) with safe defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]


def _load_env() -> None:
    try:
        from dotenv import dotenv_values
    except ImportError:
        return
    path = ROOT / ".env"
    if path.is_file():
        for key, value in dotenv_values(path).items():
            if value is None or (key == "DATABASE_URL" and os.environ.get(key)):
                continue
            if value.strip() or key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")


@dataclass
class JakoConfig:
    api_key: str = ""
    model: str = "claude-opus-5-5"
    owner_name: str = "Nan"
    city: str = "Berlin"
    latitude: float = 52.52
    longitude: float = 13.405
    timezone: str = "Europe/Berlin"
    telegram_token: str = ""
    telegram_chat_id: str = ""
    gmail_address: str = ""
    gmail_password: str = ""
    calendar_ics_url: str = ""
    jobs_database_url: str = ""
    data_dir: Path = field(default_factory=lambda: ROOT / "data")
    briefing_time: str = "08:00"
    meeting_time: str = "18:00"
    team_model: str = "claude-sonnet-5-5"
    fast_model: str = "claude-sonnet-5-5"     # conversations and questions; "" = always the full model
    hands_url: str = "http://host.docker.internal:8766"
    hands_token: str = ""
    cloud: bool = False               # running on the server (jako/cloud.py): sign-in required, server job list
    owner_email: str = ""             # the Job Hunter account Pocket belongs to (cloud)
    jobhunter_url: str = ""           # where the sign-in comes from (cloud)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load() -> JakoConfig:
    _load_env()
    env = os.environ.get
    data_dir = Path(env("JOBHUNTER_DATA_DIR") or ROOT / "data")
    data_dir.mkdir(parents=True, exist_ok=True)
    # data/jako-profile.json (no secrets) wins over .env: the owner's name and which brain Pocket and the team use
    try:
        import json
        profile = json.loads((data_dir / "jako-profile.json").read_text(encoding="utf-8"))
    except Exception:
        profile = {}
    cfg = JakoConfig(
        api_key=env("ANTHROPIC_API_KEY", ""),
        model=profile.get("model") or env("JAKO_MODEL", "claude-opus-5-5"),
        owner_name=profile.get("owner_name") or env("JAKO_OWNER_NAME", "Nan"),
        city=env("JAKO_CITY", "Berlin"),
        latitude=float(env("JAKO_LATITUDE", "52.52")),
        longitude=float(env("JAKO_LONGITUDE", "13.405")),
        timezone=env("JAKO_TIMEZONE", "Europe/Berlin"),
        telegram_token=profile.get("telegram_token") or env("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=profile.get("telegram_chat_id") or env("TELEGRAM_CHAT_ID", ""),
        gmail_address=env("GMAIL_ADDRESS", ""),
        gmail_password=(env("GMAIL_APP_PASSWORD", "") or "").replace(" ", ""),
        calendar_ics_url=profile.get("calendar_ics_url") or env("GOOGLE_CALENDAR_ICS_URL", ""),
        jobs_database_url=env("DATABASE_URL", ""),
        data_dir=data_dir,
        briefing_time=env("JAKO_BRIEFING_TIME", "08:00"),
        meeting_time=env("JAKO_MEETING_TIME", "18:00"),
        team_model=profile.get("team_model") or env("JAKO_TEAM_MODEL", "") or "claude-sonnet-5-5",
        fast_model=profile["fast_model"] if "fast_model" in profile else env("JAKO_FAST_MODEL", "claude-sonnet-5-5"),
        hands_url=env("JAKO_HANDS_URL", "http://host.docker.internal:8766"),
        hands_token=env("JAKO_HANDS_TOKEN", ""),
        cloud=env("JAKO_CLOUD", "") == "1",
        owner_email=(env("JAKO_OWNER_EMAIL", "") or "").strip().lower(),
        jobhunter_url=(env("JAKO_JOBHUNTER_URL", "") or "").rstrip("/"),
    )
    if cfg.cloud:                     # the AI key and Gmail come from the owner's Job Hunter account
        from .cloud import load_owner_secrets
        load_owner_secrets(cfg)
    return cfg
