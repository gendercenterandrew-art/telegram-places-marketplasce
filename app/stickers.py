"""Optional branded sticker pack for the marketplace bot.

Telegram sticker sets belong to a user, so the pack can only be created
once the platform owner has talked to the bot (we need their Telegram
user_id) and OWNER_TELEGRAM_ID is configured. Until then the bot simply
skips stickers and uses emoji — no file_ids are ever invented.

Images are generated with Pillow when it is available (the core bot stays
stdlib-only; Pillow is only needed for this one-off pack creation).
"""
from __future__ import annotations

import io

from .telegram_api import TelegramError

# key -> (emoji, caption lines, background RGB)
STICKERS = {
    "welcome": ("📍", ["Places", "Market"], (37, 99, 235)),
    "purchase": ("🎉", ["Координаты", "открыты!"], (22, 163, 74)),
    "eco": ("🌿", ["Не мусорить,", "беречь место"], (13, 148, 136)),
    "buy": ("🛒", ["Купить", "координаты"], (234, 88, 12)),
    "stars": ("⭐", ["Telegram", "Stars"], (202, 138, 4)),
    "partner": ("🤝", ["Предложение", "сотрудничества"], (124, 58, 237)),
    # Bright additions, readable on dark theme (white outline + saturated bg)
    "add_place": ("✨", ["Добавить", "место"], (219, 39, 119)),
    "verified": ("✅", ["Верифи-", "цировано"], (5, 150, 105)),
    "discount": ("🔥", ["Скидка!", "Успей"], (220, 38, 38)),
    "support": ("🆘", ["Поддержка", "на связи"], (2, 132, 199)),
    # Neutral country icons instead of flags (same style)
    "country_ua": ("🌻", ["Украина"], (234, 179, 8)),
    "country_at": ("🏔️", ["Австрия"], (14, 116, 144)),
    "country_sk": ("🏰", ["Словакия"], (109, 40, 217)),
    "country_de": ("🌲", ["Германия"], (21, 128, 61)),
    "country_es": ("☀️", ["Испания"], (249, 115, 22)),
    "country_pl": ("🌾", ["Польша"], (202, 138, 4)),
    "country_tr": ("🌙", ["Турция"], (30, 64, 175)),
    "country_ru": ("🌍", ["Россия"], (71, 85, 105)),
}
SETTING_KEYS = {key: f"sticker_{key}_id" for key in STICKERS}


def render_sticker_png(emoji: str, lines: list[str],
                       background: tuple[int, int, int]) -> bytes:
    """512x512 transparent PNG: rounded badge, big emoji, bold caption."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([16, 16, 496, 496], radius=96,
                           fill=background + (255,))
    draw.rounded_rectangle([16, 16, 496, 496], radius=96,
                           outline=(255, 255, 255, 255), width=10)
    try:
        emoji_font = ImageFont.truetype(
            "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", 109)
        draw.text((256, 150), emoji, font=emoji_font, anchor="mm",
                  embedded_color=True)
    except Exception:
        pass  # caption alone still reads fine
    font = None
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"):
        try:
            font = ImageFont.truetype(path, 54)
            break
        except Exception:
            continue
    y = 300
    for line in lines:
        draw.text((256, y), line, font=font, anchor="mm",
                  fill=(255, 255, 255, 255),
                  stroke_width=2, stroke_fill=(0, 0, 0, 90))
        y += 66
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_sticker_webm(emoji: str, lines: list[str],
                        background: tuple[int, int, int]) -> bytes | None:
    """Animated video sticker: 512x512 WebM VP9 with alpha, ~2s bounce.

    Returns None when Pillow/ffmpeg are unavailable — caller falls back
    to a static PNG sticker. Telegram limits: <=256 KB, <=3 s, 30 fps.
    """
    import math
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        return None
    try:
        from PIL import Image
    except Exception:
        return None
    base = Image.open(io.BytesIO(
        render_sticker_png(emoji, lines, background))).convert("RGBA")
    frames, fps, seconds = 48, 24, 2
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgba",
         "-s", "512x512", "-r", str(fps), "-i", "-",
         "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "220k",
         "-auto-alt-ref", "0", "-an", "-f", "webm", "-"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL)
    try:
        for i in range(frames):
            scale = 1.0 + 0.045 * math.sin(2 * math.pi * i / frames)
            size = int(512 * scale)
            frame = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
            resized = base.resize((size, size), Image.LANCZOS)
            offset = (512 - size) // 2
            frame.paste(resized, (offset, offset), resized)
            proc.stdin.write(frame.tobytes())
        out, _ = proc.communicate(timeout=60)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        return None
    if not out or len(out) > 256 * 1024:
        return None
    return out


def sticker_pack_name(bot_username: str) -> str:
    """Pack names must end with _by_<bot username>."""
    return f"places_market_by_{bot_username.lstrip('@')}"[:64]


def ensure_sticker_pack(api, db, owner_telegram_id: int,
                        bot_username: str) -> dict[str, str]:
    """Create the pack once and remember sticker file_ids in settings.

    Returns {key: file_id} for stickers that exist (possibly empty when
    Pillow is missing or Telegram refuses — the bot then uses emoji only).
    """
    existing = {key: db.get_setting(setting)
                for key, setting in SETTING_KEYS.items()}
    if all(existing.values()):
        return existing
    if not owner_telegram_id or not bot_username:
        return {k: v for k, v in existing.items() if v}
    name = sticker_pack_name(bot_username)
    try:
        pack = api.get_sticker_set(name)
        stickers = pack.get("stickers") or []
    except TelegramError:
        stickers = []
    if not stickers:
        try:
            inputs = []
            for key, (emoji, lines, bg) in STICKERS.items():
                webm = render_sticker_webm(emoji, lines, bg)
                if webm:
                    uploaded = api.upload_sticker_file(
                        owner_telegram_id, webm, sticker_format="video")
                    fmt = "video"
                else:  # honest fallback: static PNG
                    uploaded = api.upload_sticker_file(
                        owner_telegram_id, render_sticker_png(emoji, lines, bg))
                    fmt = "static"
                inputs.append({"sticker": uploaded["file_id"],
                               "format": fmt, "emoji_list": [emoji]})
            api.create_sticker_set(owner_telegram_id, name,
                                   "Places Market 📍", inputs)
            pack = api.get_sticker_set(name)
            stickers = pack.get("stickers") or []
        except Exception as exc:  # Pillow missing, API refusal, ...
            print(f"[stickers] pack creation skipped: {exc}")
            return {k: v for k, v in existing.items() if v}
    result = {}
    for key, sticker in zip(STICKERS, stickers):
        file_id = sticker.get("file_id", "")
        if file_id:
            db.set_setting(SETTING_KEYS[key], file_id)
            result[key] = file_id
    if result:
        db.set_setting("sticker_pack_name", name)
        print(f"[stickers] pack ready: https://t.me/addstickers/{name}")
    return result
