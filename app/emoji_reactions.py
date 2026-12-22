"""Separate custom-emoji reaction pack + bot message reactions.

Law asked for stickers, emoji and reactions SEPARATELY: this module is
independent of the regular sticker pack (app/stickers.py). It creates a
custom_emoji sticker set (100x100, no text, readable at tiny size) owned
by the platform owner, and the bot reacts to key events with
setMessageReaction — sparingly: purchase, review, new place.

Custom emoji sets via Bot API may require the owner to have Telegram
Premium; if Telegram refuses, files + code stay ready and the bot falls
back to standard emoji reactions. No ids are ever invented.
"""
from __future__ import annotations

import io
import time

from .telegram_api import TelegramError

# key -> (base emoji, accent RGB). No captions: at 20px text is mush,
# the symbol on the branded disc must read instantly.
REACTION_EMOJI = {
    "heart": ("❤️", (220, 38, 38)),
    "fire": ("🔥", (234, 88, 12)),
    "star": ("⭐", (202, 138, 4)),
    "thumbs": ("👍", (37, 99, 235)),
    "party": ("🎉", (219, 39, 119)),
    "handshake": ("🤝", (124, 58, 237)),
    "pin": ("📍", (220, 38, 38)),
    "lock": ("🔒", (71, 85, 105)),
    "gem": ("💎", (2, 132, 199)),
    "check": ("✅", (22, 163, 74)),
    # Branded extras in the same style
    "unlock": ("🔓", (5, 150, 105)),
    "sunflower": ("🌻", (234, 179, 8)),
    "rainbow": ("🌈", (168, 85, 247)),
    "cart": ("🛒", (234, 88, 12)),
    "sprout": ("🌱", (13, 148, 136)),
    "shield": ("🛡️", (5, 150, 105)),
}
SETTING_KEYS = {key: f"custom_emoji_{key}_id" for key in REACTION_EMOJI}
EMOJI_DESIGN_VERSION = "1"
_NAVY = (16, 24, 64, 255)
_SKY = (125, 211, 252, 255)

# Bot reactions on key events only (never every message).
EVENT_REACTIONS = {
    "purchase": ("party", "🎉"),
    "review": ("heart", "❤️"),
    "new_place": ("pin", "📍"),
}


def render_custom_emoji_png(emoji: str,
                            accent: tuple[int, int, int]) -> bytes:
    """100x100 custom-emoji PNG: sky disc, navy outline, accent ring,
    huge symbol, no text. Telegram custom emoji limit: 100x100, <=64KB."""
    from PIL import Image, ImageDraw

    from .stickers import _big_emoji

    img = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([2, 2, 98, 98], fill=_SKY, outline=_NAVY, width=4)
    draw.ellipse([10, 10, 90, 90], fill=(255, 255, 255, 255),
                 outline=accent + (255,), width=4)
    try:
        glyph = _big_emoji(emoji, box=68)
    except Exception:
        glyph = None
    if glyph is not None:
        img.paste(glyph, (50 - glyph.width // 2, 50 - glyph.height // 2),
                  glyph)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def emoji_pack_name(bot_username: str) -> str:
    """Separate pack from the sticker pack; must end _by_<bot username>."""
    return f"places_market_reactions_by_{bot_username.lstrip('@')}"[:64]


def ensure_custom_emoji_pack(api, db, owner_telegram_id: int,
                             bot_username: str) -> dict[str, str]:
    """Create the custom_emoji set once; remember custom_emoji_ids.

    Returns {key: custom_emoji_id} (possibly empty when Telegram
    refuses, e.g. owner without Premium — bot then uses plain emoji).
    """
    existing = {key: db.get_setting(setting)
                for key, setting in SETTING_KEYS.items()}
    if (all(existing.values())
            and db.get_setting("custom_emoji_design_version")
            == EMOJI_DESIGN_VERSION):
        return existing
    if not owner_telegram_id or not bot_username:
        return {k: v for k, v in existing.items() if v}
    # Failed creation (e.g. no Premium): retry at most once a day,
    # never re-upload 16 files on every owner /start.
    last_try = db.get_setting("custom_emoji_pack_last_try") or "0"
    if db.get_setting("custom_emoji_pack_error") and \
            time.time() - float(last_try or 0) < 86400:
        return {k: v for k, v in existing.items() if v}
    db.set_setting("custom_emoji_pack_last_try", str(int(time.time())))
    name = emoji_pack_name(bot_username)
    try:
        pack = api.get_sticker_set(name)
        stickers = pack.get("stickers") or []
    except TelegramError:
        stickers = []
    if not stickers:
        try:
            inputs = []
            for key, (emoji, accent) in REACTION_EMOJI.items():
                uploaded = api.upload_sticker_file(
                    owner_telegram_id,
                    render_custom_emoji_png(emoji, accent))
                inputs.append({"sticker": uploaded["file_id"],
                               "format": "static",
                               "emoji_list": [emoji]})
            api.create_sticker_set(owner_telegram_id, name,
                                   "Places Market Reactions 📍", inputs,
                                   sticker_type="custom_emoji")
            pack = api.get_sticker_set(name)
            stickers = pack.get("stickers") or []
        except Exception as exc:  # Premium required, Pillow missing...
            print(f"[emoji] custom emoji pack creation skipped: {exc}")
            db.set_setting("custom_emoji_pack_error", str(exc)[:300])
            return {k: v for k, v in existing.items() if v}
    result = {}
    for key, sticker in zip(REACTION_EMOJI, stickers):
        custom_id = sticker.get("custom_emoji_id", "")
        if custom_id:
            db.set_setting(SETTING_KEYS[key], custom_id)
            result[key] = custom_id
    if result:
        db.set_setting("custom_emoji_pack_name", name)
        db.set_setting("custom_emoji_design_version", EMOJI_DESIGN_VERSION)
        db.set_setting("custom_emoji_pack_error", "")
        print(f"[emoji] pack ready: https://t.me/addemoji/{name}")
    return result


def react_to_event(api, db, chat_id: int, message_id: int | None,
                   event: str) -> bool:
    """setMessageReaction for a key event; custom emoji when the pack
    exists, standard emoji otherwise. Silent on any refusal."""
    if not chat_id or not message_id or event not in EVENT_REACTIONS:
        return False
    key, plain = EVENT_REACTIONS[event]
    custom_id = db.get_setting(SETTING_KEYS[key]) if db else ""
    try:
        if custom_id:
            api.set_message_reaction(chat_id, message_id,
                                     custom_emoji_id=custom_id)
        else:
            api.set_message_reaction(chat_id, message_id, emoji=plain)
        return True
    except Exception:
        if custom_id:  # custom refused -> plain fallback once
            try:
                api.set_message_reaction(chat_id, message_id, emoji=plain)
                return True
            except Exception:
                return False
        return False
