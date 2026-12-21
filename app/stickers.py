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

# key -> (emoji, short caption, accent RGB). Captions are deliberately
# 1-2 words: the big central symbol carries the meaning, text never
# overflows (auto-fitted into a pill with margins in render below).
STICKERS = {
    "welcome": ("📍", ["Places Market"], (37, 99, 235)),
    "purchase": ("🔓", ["Открыто!"], (22, 163, 74)),
    "eco": ("🌱", ["Береги место"], (13, 148, 136)),
    "buy": ("🛒", ["Купить"], (234, 88, 12)),
    "stars": ("⭐", ["Stars"], (202, 138, 4)),
    "partner": ("🤝", ["Партнёрство"], (124, 58, 237)),
    "add_place": ("✨", ["Новое место"], (219, 39, 119)),
    "verified": ("🛡️", ["Проверено"], (5, 150, 105)),
    "discount": ("🏷️", ["Скидка!"], (220, 38, 38)),
    "support": ("💬", ["Помощь"], (2, 132, 199)),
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
# Bump when the artwork changes: ensure_sticker_pack then replaces the
# stickers in the existing pack in place (same pack link).
STICKER_DESIGN_VERSION = "2"
_NAVY = (16, 24, 64, 255)
_SKY = (125, 211, 252, 255)  # avatar background
_RAINBOW = [(239, 68, 68), (249, 115, 22), (250, 204, 21),
            (34, 197, 94), (14, 165, 233), (168, 85, 247)]


def _big_emoji(emoji: str, box: int = 300):
    """Render a colour emoji and upscale it to fill `box` px."""
    from PIL import Image, ImageDraw, ImageFont

    canvas = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype(
        "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", 109)
    draw.text((160, 160), emoji, font=font, anchor="mm",
              embedded_color=True)
    bbox = canvas.getbbox()
    if not bbox:
        return None
    glyph = canvas.crop(bbox)
    scale = box / max(glyph.size)
    return glyph.resize((max(1, round(glyph.width * scale)),
                         max(1, round(glyph.height * scale))),
                        Image.LANCZOS)


def _fit_font(draw, text: str, max_width: int, start: int = 60):
    from PIL import ImageFont

    for size in range(start, 27, -2):
        for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                     "/usr/share/fonts/truetype/liberation/"
                     "LiberationSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(path, size)
            except Exception:
                continue
            if draw.textlength(text, font=font) <= max_width:
                return font
            break
    return ImageFont.load_default()


def render_sticker_png(emoji: str, lines: list[str],
                       background: tuple[int, int, int]) -> bytes:
    """512x512 transparent PNG in the avatar style: sky-blue badge with
    navy outline, rainbow arc, huge central symbol on a white disc and
    a short auto-fitted caption pill. Readable on dark and light."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([14, 14, 498, 498], radius=104,
                           fill=_SKY, outline=_NAVY, width=11)
    # Rainbow arc across the top, clipped inside the badge.
    arc = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    adraw = ImageDraw.Draw(arc)
    for i, colour in enumerate(_RAINBOW):
        r = 196 - i * 17
        adraw.arc([256 - r, 238 - r, 256 + r, 238 + r],
                  start=180, end=360, fill=colour + (255,), width=16)
    mask = Image.new("L", (512, 512), 0)
    ImageDraw.Draw(mask).rounded_rectangle([20, 20, 492, 492], radius=98,
                                           fill=255)
    img.paste(arc, (0, 0), Image.composite(
        arc.split()[3], Image.new("L", (512, 512), 0), mask))
    draw = ImageDraw.Draw(img)
    # White disc with accent ring — the symbol lives here, big.
    draw.ellipse([86, 66, 426, 406], fill=(255, 255, 255, 255),
                 outline=background + (255,), width=13)
    try:
        glyph = _big_emoji(emoji, box=292)
    except Exception:
        glyph = None
    if glyph is not None:
        img.paste(glyph, (256 - glyph.width // 2,
                          236 - glyph.height // 2), glyph)
        draw = ImageDraw.Draw(img)
    # Caption pill: text auto-fits with margins, never overflows.
    caption = " ".join(lines)
    font = _fit_font(draw, caption, max_width=384)
    text_w = draw.textlength(caption, font=font)
    pill_w = min(452, text_w + 72)
    x0, x1 = 256 - pill_w / 2, 256 + pill_w / 2
    draw.rounded_rectangle([x0, 402, x1, 480], radius=39,
                           fill=_NAVY, outline=(255, 255, 255, 255),
                           width=6)
    draw.text((256, 442), caption, font=font, anchor="mm",
              fill=(255, 255, 255, 255))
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
    if (all(existing.values())
            and db.get_setting("sticker_design_version")
            == STICKER_DESIGN_VERSION):
        return existing
    if not owner_telegram_id or not bot_username:
        return {k: v for k, v in existing.items() if v}
    name = sticker_pack_name(bot_username)
    try:
        pack = api.get_sticker_set(name)
        stickers = pack.get("stickers") or []
    except TelegramError:
        stickers = []
    if stickers and len(stickers) == len(STICKERS):
        # Artwork changed: replace each sticker in the same pack.
        try:
            for (key, (emoji, lines, bg)), old in zip(
                    STICKERS.items(), stickers):
                uploaded = api.upload_sticker_file(
                    owner_telegram_id, render_sticker_png(emoji, lines, bg))
                api.replace_sticker_in_set(
                    owner_telegram_id, name, old["file_id"],
                    {"sticker": uploaded["file_id"], "format": "static",
                     "emoji_list": [emoji]})
            pack = api.get_sticker_set(name)
            stickers = pack.get("stickers") or []
            print(f"[stickers] pack updated to design "
                  f"v{STICKER_DESIGN_VERSION}")
        except Exception as exc:
            print(f"[stickers] pack update skipped: {exc}")
            return {k: v for k, v in existing.items() if v}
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
        db.set_setting("sticker_design_version", STICKER_DESIGN_VERSION)
        print(f"[stickers] pack ready: https://t.me/addstickers/{name}")
    return result
