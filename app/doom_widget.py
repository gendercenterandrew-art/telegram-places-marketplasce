"""Hell Maze — Doom-like raycaster as a Telegram HTML widget.

Bot API 10.4 ``sendWidget``: one self-contained HTML document, at most
32768 bytes and at most 4096 bytes after zlib level 9, QuickJS sandbox,
no network, taps/pointer only, private chats in production.
The game HTML lives in ``assets/doom_widget.html`` (own code and
procedural art — no DOOM assets). Source project: telegram-doom-widget.
"""
from __future__ import annotations

import zlib
from pathlib import Path

MAX_RAW = 32768
MAX_ZLIB = 4096
CAPTION = "🔥 Hell Maze — ретро-шутер прямо в сообщении. Держи кнопки движения, огонь — 🔫"


def widget_html() -> str:
    path = Path(__file__).resolve().parent.parent / "assets" / "doom_widget.html"
    return path.read_text(encoding="utf-8")


def widget_sizes(html: str | None = None) -> tuple[int, int]:
    raw = (html if html is not None else widget_html()).encode("utf-8")
    return len(raw), len(zlib.compress(raw, 9))


def within_limits(html: str | None = None) -> bool:
    raw, packed = widget_sizes(html)
    return 0 < raw <= MAX_RAW and packed <= MAX_ZLIB
