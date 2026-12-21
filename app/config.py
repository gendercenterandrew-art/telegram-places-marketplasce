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
    telegram_connector: str = ""  # e.g. custom.telegram-bot (Muse secure store)
    owner_telegram_id: int = 0    # sticker-pack owner / platform owner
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

    # Money rules (Stars). Platform commission: 15% (Law's decision).
    commission_fixed_stars: int = 0
    commission_percent: float = 15.0
    min_withdrawal_stars: int = 1000
    promo_min_withdrawal_stars: int = 100   # акция: минимальный вывод
    promo_withdrawal_until: str = "2027-03-01"  # акция до этой даты
    reservation_ttl_minutes: int = 30  # unpaid pending order auto-cancels

    # Promo engine / referral (Europe/Kyiv dates; seeded into campaigns
    # table, then editable in admin -> Акции).
    promo_timezone: str = "Europe/Kyiv"
    promo_campaigns_start: str = "2026-12-21"
    new_year_balance_percent: float = 10.0
    new_year_snapshot_at: str = "2027-01-01T00:00:00"
    earnings_bonus_schedule: str = (
        "2027-01-01:50,2027-01-02:40,2027-01-03:30,2027-01-04:20,"
        "2027-01-05:10,2027-01-06:5,2027-01-07:1")
    referral_first_purchase_bonus_stars: int = 5000
    referral_first_purchase_until: str = "2027-01-01"
    referral_match_percent_before_new_year: float = 100.0
    referral_match_percent_until_february: float = 50.0
    referral_match_until: str = "2027-02-01"
    referral_bonus_cap_stars: int = 10000
    referral_min_first_purchase_stars: int = 500
    purchase_discount_schedule: str = "2027-01-01:90,2027-02-01:50"
    purchase_discount_funded_by: str = "platform"  # platform | author

    # CryptoBot Crypto Pay (PHYSICAL goods / real services only).
    # Token comes from @CryptoBot -> Crypto Pay -> Create App; .env only.
    crypto_pay_token: str = ""
    crypto_pay_testnet: bool = False
    # Expedited moderation (optional, never required). Boss setting in
    # admin overrides; Law default 100 Stars.
    expedited_moderation_price_stars: int = 100
    platform_instagram: str = ""  # empty by default

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            bot_token=os.environ.get("BOT_TOKEN", "").strip(),
            telegram_connector=os.environ.get("TELEGRAM_CONNECTOR", "").strip(),
            owner_telegram_id=_int("OWNER_TELEGRAM_ID", 0),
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
            commission_fixed_stars=min(100000, max(0, _int("COMMISSION_FIXED_STARS", 0))),
            commission_percent=min(100.0, max(0.0, _float("COMMISSION_PERCENT", 15.0))),
            min_withdrawal_stars=max(1, _int("MIN_WITHDRAWAL_STARS", 1000)),
            promo_min_withdrawal_stars=max(
                0, _int("PROMO_MIN_WITHDRAWAL_STARS", 100)),
            promo_withdrawal_until=os.environ.get(
                "PROMO_WITHDRAWAL_UNTIL", "2027-03-01").strip(),
            reservation_ttl_minutes=min(1440, max(1, _int("RESERVATION_TTL_MINUTES", 30))),
            promo_timezone=os.environ.get("PROMO_TIMEZONE", "Europe/Kyiv").strip(),
            promo_campaigns_start=os.environ.get(
                "PROMO_CAMPAIGNS_START", "2026-12-21").strip(),
            new_year_balance_percent=min(1000.0, max(0.0, _float(
                "NEW_YEAR_BALANCE_PERCENT", 10.0))),
            new_year_snapshot_at=os.environ.get(
                "NEW_YEAR_SNAPSHOT_AT", "2027-01-01T00:00:00").strip(),
            earnings_bonus_schedule=os.environ.get(
                "EARNINGS_BONUS_SCHEDULE",
                "2027-01-01:50,2027-01-02:40,2027-01-03:30,"
                "2027-01-04:20,2027-01-05:10,2027-01-06:5,"
                "2027-01-07:1").strip(),
            referral_first_purchase_bonus_stars=max(0, _int(
                "REFERRAL_FIRST_PURCHASE_BONUS_STARS", 5000)),
            referral_first_purchase_until=os.environ.get(
                "REFERRAL_FIRST_PURCHASE_UNTIL", "2027-01-01").strip(),
            referral_match_percent_before_new_year=min(1000.0, max(0.0, _float(
                "REFERRAL_MATCH_PERCENT_BEFORE_NEW_YEAR", 100.0))),
            referral_match_percent_until_february=min(1000.0, max(0.0, _float(
                "REFERRAL_MATCH_PERCENT_UNTIL_FEBRUARY", 50.0))),
            referral_match_until=os.environ.get(
                "REFERRAL_MATCH_UNTIL", "2027-02-01").strip(),
            referral_bonus_cap_stars=max(0, _int(
                "REFERRAL_BONUS_CAP_STARS", 10000)),
            referral_min_first_purchase_stars=max(0, _int(
                "REFERRAL_MIN_FIRST_PURCHASE_STARS", 500)),
            purchase_discount_schedule=os.environ.get(
                "PURCHASE_DISCOUNT_SCHEDULE",
                "2027-01-01:90,2027-02-01:50").strip(),
            purchase_discount_funded_by=(
                os.environ.get("PURCHASE_DISCOUNT_FUNDED_BY", "platform")
                .strip().lower()
                if os.environ.get("PURCHASE_DISCOUNT_FUNDED_BY", "platform")
                .strip().lower() in ("platform", "author") else "platform"),
            crypto_pay_token=os.environ.get("CRYPTO_PAY_TOKEN", "").strip(),
            crypto_pay_testnet=os.environ.get(
                "CRYPTO_PAY_TESTNET", "").strip().lower() in ("1", "true", "yes"),
            expedited_moderation_price_stars=min(100000, max(0, _int(
                "EXPEDITED_MODERATION_PRICE_STARS", 100))),
            platform_instagram=os.environ.get(
                "PLATFORM_INSTAGRAM", "").strip().lstrip("@"),
        )
