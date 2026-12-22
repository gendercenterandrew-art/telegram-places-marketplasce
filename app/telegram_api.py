"""Minimal Telegram Bot API client on urllib (stdlib only).

Two auth modes:
- ``token=...`` — classic self-host mode, token from @BotFather in .env.
- ``connector="custom.telegram-bot"`` — Muse connector mode: the token
  lives in Muse's secure credential store and each request carries a
  short-lived ``hsurr:`` surrogate in the /bot{} path segment, swapped for
  the real token only on the approved request to api.telegram.org. The
  surrogate must NOT be URL-quoted or the swap breaks (Telegram 404).
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import urllib.error
import urllib.request
import uuid


class TelegramError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise TelegramError("redirect refused on authenticated request")


class TelegramAPI:
    def __init__(self, token: str = "", timeout: int = 35,
                 connector: str = ""):
        self.timeout = timeout
        self.connector = connector.strip()
        self._entry_fn = None
        if self.connector:
            self.base = ""  # built per request from a fresh surrogate
        elif token:
            self.base = f"https://api.telegram.org/bot{token}"
        else:
            raise TelegramError("BOT_TOKEN is empty and no connector set")

    def _url(self, method: str) -> str:
        if not self.connector:
            return f"{self.base}/{method}"
        if self._entry_fn is None:
            bin_dir = os.environ.get(
                "DYNAMIC_CREDENTIALS_BIN",
                "/opt/muse/skills/custom-connector-setup/bin")
            if bin_dir not in sys.path:
                sys.path.insert(0, bin_dir)
            from dynamic_credentials import dynamic_credential_entry
            self._entry_fn = dynamic_credential_entry
        entry = self._entry_fn(self.connector)
        if entry.get("placement") != {"url_path_segment": "/bot{}"}:
            raise TelegramError(
                f"unexpected credential placement: {entry.get('placement')!r}")
        # Raw surrogate, never URL-quoted (see module docstring).
        return f"https://api.telegram.org/bot{entry['surrogate']}/{method}"

    def _open(self, request: urllib.request.Request, method: str):
        opener = urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise TelegramError(f"{method} HTTP {exc.code}: {body[:500]}") from exc
        except (urllib.error.URLError, http.client.HTTPException,
                OSError, ValueError) as exc:
            # RemoteDisconnected & friends are not URLError: left uncaught
            # they kill the polling loop instead of triggering its retry.
            raise TelegramError(f"{method} network error: {exc}") from exc
        if not payload.get("ok"):
            raise TelegramError(f"{method} failed: {payload.get('description')}")
        return payload.get("result")

    def call(self, method: str, **params):
        data = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
        request = urllib.request.Request(
            self._url(method),
            data=data,
            headers={"Content-Type": "application/json"},
        )
        return self._open(request, method)

    def call_multipart(self, method: str, fields: dict,
                       files: dict[str, tuple[str, bytes, str]]):
        """Multipart upload, e.g. sticker files. files: name -> (filename,
        content, content_type)."""
        boundary = uuid.uuid4().hex
        chunks: list[bytes] = []
        for key, value in fields.items():
            if value is None:
                continue
            if not isinstance(value, str):
                value = json.dumps(value)
            chunks.append(
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="{key}"\r\n\r\n{value}\r\n'.encode())
        for key, (filename, content, content_type) in files.items():
            chunks.append(
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="{key}"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n".encode())
            chunks.append(content)
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        request = urllib.request.Request(
            self._url(method),
            data=b"".join(chunks),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        return self._open(request, method)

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

    def send_widget(self, chat_id: int, html: str, caption: str = ""):
        """Bot API 10.4 sendWidget: interactive HTML widget in a message.

        html: one self-contained document, <=32768 bytes and <=4096
        bytes after zlib level 9. Production: private chats only.
        """
        return self.call(
            "sendWidget", chat_id=chat_id, html=html,
            caption=caption[:1024] or None, width=0, height=0)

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

    def edit_message_text(self, chat_id: int, message_id: int, text: str,
                          reply_markup: dict | None = None):
        return self.call(
            "editMessageText", chat_id=chat_id, message_id=message_id,
            text=text, parse_mode="HTML", reply_markup=reply_markup,
            disable_web_page_preview=True)

    def edit_message_caption(self, chat_id: int, message_id: int,
                             caption: str,
                             reply_markup: dict | None = None):
        return self.call(
            "editMessageCaption", chat_id=chat_id, message_id=message_id,
            caption=caption[:1024], parse_mode="HTML",
            reply_markup=reply_markup)

    def delete_message(self, chat_id: int, message_id: int):
        return self.call("deleteMessage", chat_id=chat_id,
                         message_id=message_id)

    def set_my_profile_photo(self, photo_bytes: bytes,
                             filename: str = "avatar.jpg",
                             content_type: str = "image/jpeg"):
        """Bot API setMyProfilePhoto with a static InputProfilePhoto."""
        return self.call_multipart(
            "setMyProfilePhoto",
            {"photo": json.dumps({"type": "static",
                                  "photo": "attach://photo"})},
            {"photo": (filename, photo_bytes, content_type)})

    def set_my_description(self, description: str):
        return self.call("setMyDescription", description=description[:512])

    def set_my_short_description(self, description: str):
        return self.call("setMyShortDescription",
                         short_description=description[:120])

    def answer_callback(self, callback_id: str, text: str = ""):
        return self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    def stars_invoice_params(self, title: str, description: str,
                             payload: str, amount_stars: int) -> dict:
        """Canonical Stars invoice: currency XTR, empty provider_token,
        amount in whole Stars (the smallest unit for XTR), no photo /
        subscription / tips exotic fields that break third-party clients
        such as Telegram X ("message not supported")."""
        return {
            "title": title[:32],
            "description": description[:255],
            "payload": payload,
            "provider_token": "",
            "currency": "XTR",
            "prices": [{"label": title[:32], "amount": int(amount_stars)}],
        }

    def send_stars_invoice(self, chat_id: int, title: str, description: str,
                           payload: str, amount_stars: int):
        """Send a Stars invoice with a plain-text fallback.

        Some clients (Telegram X) render invoice messages as
        "message not supported". So we first create an invoice LINK and
        send a normal text message with a pay button + explanation; the
        classic invoice message follows for clients that support it.
        Paying either one triggers the same pre_checkout/success flow,
        and payment handling is idempotent per order.
        """
        params = self.stars_invoice_params(title, description, payload,
                                           amount_stars)
        pay_url = ""
        try:
            link = self.call("createInvoiceLink", **params)
            if isinstance(link, str) and link.startswith("https://"):
                pay_url = link
        except TelegramError:
            pay_url = ""
        if pay_url:
            try:
                self.send_message(
                    chat_id,
                    f"⭐ <b>{title[:32]}</b> — {int(amount_stars)} Stars\n"
                    f"{description[:255]}\n\n"
                    "Нажмите кнопку ниже, чтобы оплатить. Если ваш клиент "
                    "(например Telegram X) показывает счёт как «сообщение "
                    "не поддерживается» — оплата по этой кнопке работает, "
                    "или откройте бота в официальном Telegram.",
                    {"inline_keyboard": [[
                        {"text": f"⭐ Оплатить {int(amount_stars)} Stars",
                         "url": pay_url}]]})
            except TelegramError:
                pass
        return self.call("sendInvoice", chat_id=chat_id, **params)

    def refund_star_payment(self, user_id: int, charge_id: str):
        """Bot API refundStarPayment: refund a Stars payment to buyer."""
        return self.call("refundStarPayment", user_id=user_id,
                         telegram_payment_charge_id=charge_id)

    def answer_pre_checkout(self, query_id: str, ok: bool, error_message: str = ""):
        return self.call(
            "answerPreCheckoutQuery", pre_checkout_query_id=query_id, ok=ok,
            error_message=error_message or None,
        )

    def send_sticker(self, chat_id: int, sticker_file_id: str):
        return self.call("sendSticker", chat_id=chat_id, sticker=sticker_file_id)

    def upload_sticker_file(self, user_id: int, data: bytes,
                            sticker_format: str = "static"):
        """Upload a sticker file (static PNG / video WebM / animated TGS);
        returns File with file_id."""
        ext, ctype = {"static": ("png", "image/png"),
                      "video": ("webm", "video/webm"),
                      "animated": ("tgs", "application/x-tgsticker"),
                      }.get(sticker_format, ("png", "image/png"))
        return self.call_multipart(
            "uploadStickerFile",
            {"user_id": str(user_id), "sticker_format": sticker_format},
            {"sticker": (f"sticker.{ext}", data, ctype)},
        )

    def create_sticker_set(self, user_id: int, name: str, title: str,
                           stickers: list[dict],
                           sticker_type: str = "regular"):
        return self.call("createNewStickerSet", user_id=user_id, name=name,
                         title=title, stickers=stickers,
                         sticker_type=sticker_type)

    def set_message_reaction(self, chat_id: int, message_id: int,
                             emoji: str = "",
                             custom_emoji_id: str = ""):
        """Bot API setMessageReaction with a standard or custom emoji."""
        reaction = ({"type": "custom_emoji",
                     "custom_emoji_id": custom_emoji_id}
                    if custom_emoji_id else
                    {"type": "emoji", "emoji": emoji})
        return self.call("setMessageReaction", chat_id=chat_id,
                         message_id=message_id, reaction=[reaction])

    def get_sticker_set(self, name: str):
        return self.call("getStickerSet", name=name)

    def replace_sticker_in_set(self, user_id: int, name: str,
                               old_sticker: str, sticker: dict):
        """Bot API replaceStickerInSet: swap artwork, keep pack link."""
        return self.call("replaceStickerInSet", user_id=user_id,
                         name=name, old_sticker=old_sticker,
                         sticker=sticker)

    def get_managed_bot_token(self, bot_user_id: int):
        """Token of a managed (child) bot.

        Bot API: ``user_id`` is the identifier of the managed BOT itself,
        not of its owner (passing the owner id fails with
        "Bad Request: user is not a bot"). Requires Bot Management Mode
        enabled for this bot in BotFather.
        """
        return self.call("getManagedBotToken", user_id=bot_user_id)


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
