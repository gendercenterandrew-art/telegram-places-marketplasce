"""Configuration loaded from environment variables (and a local .env file).

Only the Python standard library is used anywhere in this project, so the
prototype runs with a bare ``python3`` and no ``pip install`` step.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Tiny .env parser: KEY=value lines, # comments, optional quotes."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv(ROOT / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass
class Config:
    # Telegram
    bot_token: str = ""
    token_encryption_key: str = ""  # encrypts child-bot tokens at rest
    manager_bot_username: str = ""  # username of THIS bot, without @
    channel_url: str = ""           # "our Telegram channel" link in the menu
    support_contact: str = ""       # e.g. @your_support or https://t.me/...
    ads_contact: str = ""           # where to write to place an ad
    ads_text: str = "Здесь может быть ваша реклама."
    telegram_log_chat_id: str = ""   # private admin group: sales/moderation log
    showcase_channel_id: str = ""    # optional public channel with listing teasers

    # Storage / admin
    db_path: str = str(ROOT / "marketplace.db")
    admin_host: str = "127.0.0.1"
    admin_port: int = 8765
    admin_password: str = "change-me"

    # Money rules (Stars). Default is Law's idea: 5 Stars + 1%.
    # README recommends 10-15% for a real launch.
    commission_fixed_stars: int = 5
    commission_percent: float = 1.0
    min_withdrawal_stars: int = 1000
    reservation_ttl_minutes: int = 30  # unpaid pending order auto-cancels

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            bot_token=os.environ.get("BOT_TOKEN", "").strip(),
            token_encryption_key=os.environ.get("TOKEN_ENCRYPTION_KEY", "").strip(),
            manager_bot_username=os.environ.get("MANAGER_BOT_USERNAME", "").strip().lstrip("@"),
            channel_url=os.environ.get("CHANNEL_URL", "").strip(),
            support_contact=os.environ.get("SUPPORT_CONTACT", "").strip(),
            ads_contact=os.environ.get("ADS_CONTACT", "").strip(),
            ads_text=os.environ.get("ADS_TEXT", "Здесь может быть ваша реклама.").strip(),
            telegram_log_chat_id=os.environ.get("TELEGRAM_LOG_CHAT_ID", "").strip(),
            showcase_channel_id=os.environ.get("SHOWCASE_CHANNEL_ID", "").strip(),
            db_path=os.environ.get("DB_PATH", str(ROOT / "marketplace.db")).strip(),
            admin_host=os.environ.get("ADMIN_HOST", "127.0.0.1").strip(),
            admin_port=_int("ADMIN_PORT", 8765),
            admin_password=os.environ.get("ADMIN_PASSWORD", "change-me"),
            commission_fixed_stars=_int("COMMISSION_FIXED_STARS", 5),
            commission_percent=_float("COMMISSION_PERCENT", 1.0),
            min_withdrawal_stars=_int("MIN_WITHDRAWAL_STARS", 1000),
            reservation_ttl_minutes=_int("RESERVATION_TTL_MINUTES", 30),
        )
