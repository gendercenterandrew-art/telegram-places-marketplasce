"""Minimal Telegram Bot API client on urllib (stdlib only)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request


class TelegramError(RuntimeError):
    pass


class TelegramAPI:
    def __init__(self, token: str, timeout: int = 35):
        if not token:
            raise TelegramError("BOT_TOKEN is empty")
        self.base = f"https://api.telegram.org/bot{token}"
        self.timeout = timeout

    def call(self, method: str, **params):
        data = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        request = urllib.request.Request(
            f"{self.base}/{method}",
            data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise TelegramError(f"{method} HTTP {exc.code}: {body[:500]}") from exc
        except urllib.error.URLError as exc:
            raise TelegramError(f"{method} network error: {exc}") from exc
        if not payload.get("ok"):
            raise TelegramError(f"{method} failed: {payload.get('description')}")
        return payload.get("result")

    # Convenience wrappers -------------------------------------------------
    def get_me(self):
        return self.call("getMe")

    def get_updates(self, offset: int | None = None, timeout: int = 25):
        return self.call(
            "getUpdates",
            offset=offset,
            timeout=timeout,
            allowed_updates=["message", "callback_query", "pre_checkout_query", "managed_bot"],
        ) or []

    def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None):
        return self.call(
            "sendMessage", chat_id=chat_id, text=text,
            parse_mode="HTML", reply_markup=reply_markup,
            disable_web_page_preview=True,
        )

    def send_photo(self, chat_id: int, photo: str, caption: str = "",
                   reply_markup: dict | None = None):
        return self.call(
            "sendPhoto", chat_id=chat_id, photo=photo, caption=caption[:1024],
            parse_mode="HTML", reply_markup=reply_markup,
        )

    def send_media_group(self, chat_id: int, photo_urls: list[str], caption: str = ""):
        media = []
        for index, url in enumerate(photo_urls[:10]):
            item = {"type": "photo", "media": url}
            if index == 0 and caption:
                item["caption"] = caption[:1024]
                item["parse_mode"] = "HTML"
            media.append(item)
        return self.call("sendMediaGroup", chat_id=chat_id, media=media)

    def answer_callback(self, callback_id: str, text: str = ""):
        return self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    def send_stars_invoice(self, chat_id: int, title: str, description: str,
                           payload: str, amount_stars: int):
        """Digital goods in Telegram are paid in Stars: currency XTR,
        no provider token."""
        return self.call(
            "sendInvoice",
            chat_id=chat_id,
            title=title[:32],
            description=description[:255],
            payload=payload,
            currency="XTR",
            prices=[{"label": title[:32], "amount": int(amount_stars)}],
        )

    def answer_pre_checkout(self, query_id: str, ok: bool, error_message: str = ""):
        return self.call(
            "answerPreCheckoutQuery", pre_checkout_query_id=query_id, ok=ok,
            error_message=error_message or None,
        )

    def get_managed_bot_token(self, user_id: int):
        """Token of a managed (child) bot created by ``user_id``.

        Requires Bot Management Mode enabled for this bot in BotFather.
        """
        return self.call("getManagedBotToken", user_id=user_id)


def inline_keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    """rows of (text, callback_data or url). URLs start with http."""
    keyboard = []
    for row in rows:
        buttons = []
        for text, data in row:
            if data.startswith("http://") or data.startswith("https://"):
                buttons.append({"text": text, "url": data})
            else:
                buttons.append({"text": text, "callback_data": data[:64]})
        keyboard.append(buttons)
    return {"inline_keyboard": keyboard}
