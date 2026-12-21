"""Pure business logic: commission, price floors, promos, visit-date warnings,
category tree, managed-bot links. Kept free of I/O so it is easy to test."""
from __future__ import annotations

import math
import re
from datetime import date
from urllib.parse import quote


# ---------------------------------------------------------------- commission
def commission_stars(amount_stars: int, fixed: int = 5, percent: float = 1.0) -> int:
    """Platform commission in whole Stars, rounded up, never above the amount."""
    if amount_stars <= 0:
        return 0
    value = fixed + amount_stars * percent / 100.0
    return min(amount_stars, int(math.ceil(value)))


def split_payment(amount_stars: int, fixed: int = 5, percent: float = 1.0) -> tuple[int, int]:
    """Return (commission, author_amount) for a paid amount."""
    commission = commission_stars(amount_stars, fixed, percent)
    return commission, amount_stars - commission


# ------------------------------------------------------------------- pricing
def validate_price(price_stars: int, country_min_stars: int) -> str | None:
    """Return an error message, or None when the price is acceptable."""
    if price_stars <= 0:
        return "Цена должна быть больше нуля."
    if price_stars < country_min_stars:
        return (
            f"Минимальная цена для этой страны — {country_min_stars} ⭐ "
            f"(цена для покупателя). Укажите цену не ниже минимума."
        )
    return None


def apply_discount(price_stars: int, discount_percent: int) -> int:
    """Price after a promo discount; at least 1 Star, rounded to whole Stars."""
    if discount_percent <= 0:
        return price_stars
    discount_percent = min(discount_percent, 90)
    return max(1, int(round(price_stars * (100 - discount_percent) / 100.0)))


# --------------------------------------------------------------- visit dates
VISIT_WINDOW_DAYS = 3  # planned date is understood as date ± 3 days


def visit_windows_overlap(first: date, second: date, window: int = VISIT_WINDOW_DAYS) -> bool:
    """Two planned visits clash when their ±window day ranges intersect."""
    return abs((first - second).days) <= 2 * window


def visit_warning(planned: date, other_dates: list[date]) -> bool:
    """True when somebody else already plans to visit around the same dates."""
    return any(visit_windows_overlap(planned, other) for other in other_dates)


ECO_CATEGORIES = {"abandoned", "nature", "river", "landscape", "camping", "fishing"}


def eco_note(category_slug: str) -> str:
    base = (
        "🙏 Пожалуйста, берегите место: не мусорьте, ничего не ломайте и не "
        "оставляйте следов, чтобы оно осталось таким же для следующих гостей."
    )
    if category_slug in ECO_CATEGORIES:
        return base + " Заберите мусор с собой, даже если он не ваш."
    return base


# -------------------------------------------------------------- category tree
def flatten_categories(categories: list[dict]) -> list[tuple[dict, int]]:
    """Depth-first flattening of a category tree.

    ``categories`` are dicts with at least ``id`` and ``parent_id``.
    Returns ``[(category, depth), ...]`` preserving input order among siblings.
    Orphaned rows (parent missing) are treated as roots; cycles are broken by
    visiting each id once.
    """
    by_parent: dict[int | None, list[dict]] = {}
    ids = {c["id"] for c in categories}
    for cat in categories:
        parent = cat.get("parent_id")
        if parent not in ids:
            parent = None
        by_parent.setdefault(parent, []).append(cat)

    result: list[tuple[dict, int]] = []
    seen: set[int] = set()

    def walk(parent_id: int | None, depth: int) -> None:
        for cat in by_parent.get(parent_id, []):
            if cat["id"] in seen:
                continue
            seen.add(cat["id"])
            result.append((cat, depth))
            walk(cat["id"], depth + 1)

    walk(None, 0)
    # Anything left is part of a cycle; append it flat rather than losing it.
    for cat in categories:
        if cat["id"] not in seen:
            result.append((cat, 0))
    return result


def category_descendant_ids(categories: list[dict], root_id: int) -> set[int]:
    """The category itself plus all of its subcategories (transitively)."""
    children: dict[int, list[int]] = {}
    for cat in categories:
        if cat.get("parent_id") is not None:
            children.setdefault(cat["parent_id"], []).append(cat["id"])
    result: set[int] = set()
    stack = [root_id]
    while stack:
        current = stack.pop()
        if current in result:
            continue
        result.add(current)
        stack.extend(children.get(current, []))
    return result


# ------------------------------------------------------------- managed bots
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")


def is_valid_bot_username(username: str) -> bool:
    """Telegram bot usernames: 5-32 chars, start with a letter, end with 'bot'."""
    return bool(_USERNAME_RE.match(username)) and username.lower().endswith("bot")


def suggest_bot_username(display_name: str, fallback: str = "places_market_bot") -> str:
    """Turn a free-form marketplace name into a valid suggested bot username."""
    slug = re.sub(r"[^a-z0-9_]+", "_", display_name.lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)
    if not slug or not slug[0].isalpha():
        slug = "my_" + slug if slug else ""
    if not slug:
        return fallback
    if not slug.endswith("bot"):
        slug = f"{slug}_bot"
    slug = slug[:32]
    if not slug.lower().endswith("bot"):  # truncation may have cut the suffix
        slug = slug[:29] + "bot"
    return slug if is_valid_bot_username(slug) else fallback


def managed_bot_link(manager_username: str, suggested_username: str, name: str) -> str:
    """Deep link that asks Telegram to create a managed (child) bot.

    Format: https://t.me/newbot/{manager_username}/{suggested_username}?name={name}
    The manager bot must have Bot Management Mode enabled in BotFather.
    """
    manager = manager_username.lstrip("@")
    if not is_valid_bot_username(suggested_username):
        suggested_username = suggest_bot_username(suggested_username)
    return (
        f"https://t.me/newbot/{quote(manager)}/{quote(suggested_username)}"
        f"?name={quote(name)}"
    )
