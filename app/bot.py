"""Telegram bot: catalog, Stars payments, reviews, promos, author balance,
managed (personal) bots, add-listing dialog, reservation expiry sweep.

Long polling on the raw Bot API, stdlib only.
"""
from __future__ import annotations

import dataclasses
import html
import json
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from .config import Config
from .crypto import TokenCipher, TokenEncryptionError, is_encrypted
from .db import Database, now_iso
from .logic import (
    apply_discount,
    category_descendant_ids,
    category_emoji,
    eco_note,
    effective_min_withdrawal,
    flatten_categories,
    managed_bot_link,
    instagram_url,
    normalize_instagram,
    normalize_social,
    social_buttons,
    SOCIAL_FIELDS,
    SOCIAL_LABELS,
    is_safe_https_url,
    rating_text,
    redact_coordinates,
    split_payment,
    truncate,
    suggest_bot_username,
    validate_price,
    visit_warning,
    parse_coordinates,
    fill_mark,
    resolve_place,
    NEARBY_RADII_KM,
    nearby_listings,
)
from . import moderation as moderation_engine
from . import plugins as plugin_engine
from . import promos as promo_engine
from .payments import (PaymentProviderDisabled, PaymentRequest,
                       is_digital_listing, provider_for)
from .setup_wizard import current_template, feature_enabled, sells_physical
from .templates import BUSINESS_TEMPLATES
from .emoji_reactions import ensure_custom_emoji_pack, react_to_event
from . import doom_widget
from .stickers import ensure_sticker_pack
from .telegram_api import TelegramAPI, TelegramError, inline_keyboard

TERMS_TEXT = (
    "📜 <b>Правила и условия</b>\n\n"
    "• Покупатель оплачивает открытие карточки места только Telegram Stars.\n"
    "• После оплаты открываются точные координаты и практические детали автора.\n"
    "• Неоплаченный заказ (резервация) автоматически отменяется через "
    "{ttl} минут; бот пришлёт сообщение об отмене. Счёт Stars может остаться "
    "видимым в чате, но оплата по истёкшему заказу не будет принята.\n"
    "• Авторы отвечают за точность координат, свои фото и честный статус доступа. "
    "Нельзя продавать инструкции по незаконному проникновению.\n"
    "• Комиссия площадки — 15% с продажи на главном маркетплейсе, автор "
    "получает 85% цены на внутренний баланс. В персональных ботах комиссия "
    "не удерживается.\n"
    "• Баланс автора ведётся внутри бота в Stars; реальная выплата делается "
    "владельцем площадки вне Telegram после заявки на вывод и проверки.\n"
    "• Возврат возможен, если координаты неверны или место недоступно вопреки "
    "описанию: напишите в /paysupport.\n"
    "• 🔒 Сделки с гарантией (эскроу): Stars физически на балансе бота, "
    "холд — внутренний учёт площадки. Деньги уходят продавцу после "
    "подтверждения покупателя или по истечении срока; при споре решает "
    "администрация (вернуть / отдать продавцу / разделить).\n"
    "• 🔐 Секретная выдача (адрес, код замка) открывается только после "
    "оплаты и не показывается в превью.\n"
    "• 📍 «Рядом»: точная локация поиска не сохраняется, в объявлениях "
    "только район и примерное расстояние. Не делитесь домашним адресом.\n"
    "• ✅ Верификация продавца не гарантирует честность каждой сделки; "
    "оплата верификации не гарантирует одобрение.\n"
    "• Берегите места: не мусорьте и не оставляйте следов."
)

PAYSUPPORT_TEXT = (
    "💳 <b>Оплата и возвраты Stars</b>\n"
    "Оплата прошла, а место не открылось? Списание дважды? Координаты "
    "неверны?\n"
    "Нажмите кнопку ниже, укажите место и дату оплаты."
)

# RU/EN interface. Coverage (honest): main menu, country picker, add-place
# entry, profile/support buttons, listing card key lines. Dialogs, promos
# and admin remain Russian for now.
I18N = {
    # Coverage (honest): main screens (menu, profile, card, nearby,
    # free, top, messages, favorites, promotions, support headers)
    # in RU/EN/UK/SK; long add-listing dialogs are RU with EN key
    # screens. User-generated content is never translated.
    "other_countries": {"ru": "🌍 Другие страны", "en": "🌍 Other countries", "uk": "🌍 Інші країни", "sk": "🌍 Ostatné krajiny"},
    "add_place": {"ru": "✨ Добавить товар или место", "en": "✨ Add a place or item", "uk": "✨ Додати товар або місце", "sk": "✨ Pridať tovar alebo miesto"},
    "promotions": {"ru": "🎁 Акции и приведи друга", "en": "🎁 Promotions & invite a friend", "uk": "🎁 Акції та приведи друга", "sk": "🎁 Akcie a pozvi priateľa"},
    "personal_bot": {"ru": "🤖 Персональный бот", "en": "🤖 Personal bot", "uk": "🤖 Персональний бот", "sk": "🤖 Osobný bot"},
    "roles": {"ru": "👤 Автор / продавец", "en": "👤 Author / seller", "uk": "👤 Автор / продавець", "sk": "👤 Autor / predajca"},
    "profile": {"ru": "👤 Профиль", "en": "👤 Profile", "uk": "👤 Профіль", "sk": "👤 Profil"},
    "more": {"ru": "ℹ️ Ещё", "en": "ℹ️ More", "uk": "ℹ️ Ще", "sk": "ℹ️ Viac"},
    "support": {"ru": "🆘 Поддержка", "en": "🆘 Support", "uk": "🆘 Підтримка", "sk": "🆘 Podpora"},
    "choose_country": {"ru": "🌍 Выберите страну или раздел:", "en": "🌍 Choose a country or section:", "uk": "🌍 Оберіть країну або розділ:", "sk": "🌍 Vyberte krajinu alebo sekciu:"},
    "verified": {"ru": "✅ Верифицировано площадкой (координаты проверены)", "en": "✅ Verified by the marketplace (coordinates checked)", "uk": "✅ Верифіковано майданчиком (координати перевірено)", "sk": "✅ Overené trhoviskom (súradnice skontrolované)"},
    "unverified": {"ru": "⏳ Не верифицировано", "en": "⏳ Not verified", "uk": "⏳ Не верифіковано", "sk": "⏳ Neoverené"},
    "published": {"ru": "🗓 Опубликовано", "en": "🗓 Published", "uk": "🗓 Опубліковано", "sk": "🗓 Zverejnené"},
    "buy_coords": {"ru": "🛒 Купить координаты", "en": "🛒 Buy coordinates", "uk": "🛒 Купити координати", "sk": "🛒 Kúpiť súradnice"},
    "price_coords": {"ru": "💰 Цена открытия координат", "en": "💰 Price to unlock coordinates", "uk": "💰 Ціна відкриття координат", "sk": "💰 Cena odomknutia súradníc"},
    "empty_first": {"ru": "🌱 Здесь пока пусто — стань первым", "en": "🌱 Nothing here yet — be the first", "uk": "🌱 Тут поки порожньо — стань першим", "sk": "🌱 Zatiaľ prázdne — buďte prvý"},
    "nearby": {"ru": "📍 Что рядом со мной", "en": "📍 Near me", "uk": "📍 Що поруч зі мною", "sk": "📍 Čo je blízko mňa"},
    "free": {"ru": "🎁 Отдам бесплатно", "en": "🎁 Free stuff", "uk": "🎁 Віддам безкоштовно", "sk": "🎁 Darujem zadarmo"},
    "top": {"ru": "🔥 Топ", "en": "🔥 Top", "uk": "🔥 Топ", "sk": "🔥 Top"},
    "messages": {"ru": "💬 Сообщения", "en": "💬 Messages", "uk": "💬 Повідомлення", "sk": "💬 Správy"},
    "favorites": {"ru": "❤️ Избранное", "en": "❤️ Favorites", "uk": "❤️ Обране", "sk": "❤️ Obľúbené"},
    "back": {"ru": "🔙 Назад", "en": "🔙 Back", "uk": "🔙 Назад", "sk": "🔙 Späť"},
    "menu": {"ru": "🏠 Меню", "en": "🏠 Menu", "uk": "🏠 Меню", "sk": "🏠 Menu"},
    "write_author": {"ru": "✉️ Написать автору", "en": "✉️ Message the author", "uk": "✉️ Написати автору", "sk": "✉️ Napísať autorovi"},
    "report": {"ru": "⚠️ Пожаловаться", "en": "⚠️ Report", "uk": "⚠️ Поскаржитися", "sk": "⚠️ Nahlásiť"},
    "verified_seller": {"ru": "✅ Верифицированный продавец", "en": "✅ Verified seller", "uk": "✅ Верифікований продавець", "sk": "✅ Overený predajca"},
    "unverified_seller": {"ru": "⏳ Не верифицирован", "en": "⏳ Not verified", "uk": "⏳ Не верифікований", "sk": "⏳ Neoverený"},
    "language": {"ru": "🌐 Язык / Language", "en": "🌐 Language / Язык", "uk": "🌐 Мова / Language", "sk": "🌐 Jazyk / Language"},
    "lang_coverage": {"ru": "основные экраны; длинные диалоги добавления пока по-русски", "en": "main screens; long add dialogs are still in Russian", "uk": "основні екрани; довгі діалоги додавання поки російською", "sk": "hlavné obrazovky; dlhé dialógy pridávania sú zatiaľ v ruštine"},
}

FALLBACK_TEXT = (
    "🤖 Я всего лишь бот и не понял. Выбери раздел кнопками ниже 👇"
)


def esc(value) -> str:
    return html.escape(str(value or ""))


class Bot:
    """One polling bot. The main marketplace bot (shop_id=None) also manages
    child personal-shop bots; a child bot serves only its own shop."""

    def __init__(self, config: Config, db: Database,
                 api: TelegramAPI | None = None, shop_id: int | None = None,
                 shop_name: str = "", api_factory=None):
        self.config = config
        self.db = db
        self.api = api or TelegramAPI(config.bot_token,
                                      connector=config.telegram_connector)
        self.shop_id = shop_id
        self.shop_name = shop_name
        self.is_child = shop_id is not None
        self.api_factory = api_factory or (lambda token: TelegramAPI(token))
        self.cipher = (TokenCipher.from_env(config.token_encryption_key)
                       if config.token_encryption_key else None)
        self.children = ChildBotManager(self) if not self.is_child else None
        # Owner-installed plugins only (plugins/ + plugins_enabled).
        self.plugins = plugin_engine.load_plugins(db)
        self.states: dict[int, dict] = {}  # telegram_id -> dialog state
        self._rate: dict[tuple[int, str], deque] = {}
        # chat_id -> message_id of the last navigation message to replace
        self._nav: dict[int, int] = {}
        # chat_id -> callback data of the screen the user is on, so a
        # misunderstood message never throws them back to the main menu.
        self._context: dict[int, str] = {}
        self._lang: dict[int, str] = {}
        # chat_id -> recent bot message ids (for /start + navigation
        # cleanup); protected ids (payments, coordinates, secrets,
        # confirmations sent with edit=False) are never deleted.
        self._bot_messages: dict[int, list[int]] = {}
        self._protected_messages: set[tuple[int, int]] = set()
        self._stop = threading.Event()

    def rate_limited(self, telegram_id: int, bucket: str = "general",
                     limit: int = 60, window: int = 60) -> bool:
        """Sliding-window anti-spam per user (promo brute force is tighter)."""
        now = time.monotonic()
        key = (telegram_id, bucket)
        hits = self._rate.setdefault(key, deque())
        while hits and hits[0] <= now - window:
            hits.popleft()
        if len(hits) >= limit:
            return True
        hits.append(now)
        if len(self._rate) > 20000:  # bound memory
            self._rate = {k: v for k, v in self._rate.items() if v}
        return False

    def _touch_state(self, telegram_id: int):
        if telegram_id in self.states:  # LRU-ish eviction bound
            self.states[telegram_id] = self.states.pop(telegram_id)
        while len(self.states) > 10000:
            self.states.pop(next(iter(self.states)))

    @property
    def own_shop_id(self) -> int | None:
        """Shop new listings/orders belong to (main shop for the main bot)."""
        if self.shop_id is not None:
            return self.shop_id
        main = self.db.main_shop()
        return main["id"] if main else None

    @property
    def catalog_shop_id(self) -> int | None:
        """Child bots show only their shop; the main marketplace is the
        shared showcase and shows every shop's approved listings."""
        return self.shop_id

    # -------------------------------------------------------------- helpers
    def user(self, tg_user: dict) -> dict:
        return self.db.upsert_user(
            tg_user["id"], tg_user.get("username", ""), tg_user.get("first_name", "")
        )

    def lang(self, chat_id: int | None = None) -> str:
        return self._lang.get(chat_id or 0, "ru")

    def t(self, key: str, chat_id: int | None = None) -> str:
        entry = I18N.get(key, {})
        return entry.get(self.lang(chat_id), entry.get("ru", key))

    def remember_lang(self, chat_id: int, user: dict):
        self._lang[chat_id] = (user.get("language") or "ru") \
            if user.get("language") in ("ru", "en", "uk", "sk") else "ru"

    def send(self, chat_id: int, text: str, rows: list | None = None,
             edit: bool = True):
        """Send a message, replacing the previous navigation message when
        the user tapped a button (editMessageText, else delete + send).
        Important messages (coordinates, confirmations) pass edit=False
        and are never deleted."""
        markup = inline_keyboard(rows) if rows else None
        target = self._nav.pop(chat_id, None) if edit else None
        if target and hasattr(self.api, "edit_message_text"):
            try:
                result = self.api.edit_message_text(
                    chat_id, target, text, markup)
                self._track_message(chat_id, target, protected=not edit)
                return result
            except TelegramError:
                # Photo message / too old / unchanged: delete and resend.
                try:
                    self.api.delete_message(chat_id, target)
                except TelegramError:
                    pass
                self._forget_message(chat_id, target)
        try:
            result = self.api.send_message(chat_id, text, markup)
            self._track_message(chat_id, result, protected=not edit)
            return result
        except TelegramError as exc:
            print(f"[bot] send_message failed: {exc}")

    def _track_message(self, chat_id: int, result, protected: bool = False):
        message_id = result if isinstance(result, int) else \
            (result or {}).get("message_id") if isinstance(result, dict) \
            else None
        if not message_id:
            return
        ids = self._bot_messages.setdefault(chat_id, [])
        if message_id not in ids:
            ids.append(message_id)
        del ids[:-30]
        if protected:
            self._protected_messages.add((chat_id, message_id))

    def _forget_message(self, chat_id: int, message_id: int):
        ids = self._bot_messages.get(chat_id) or []
        if message_id in ids:
            ids.remove(message_id)
        self._protected_messages.discard((chat_id, message_id))

    def cleanup_bot_messages(self, chat_id: int,
                             keep_message_id: int | None = None):
        """Delete previous bot navigation messages (old screens above),
        keeping payments, coordinates, secrets and confirmations."""
        for message_id in list(self._bot_messages.get(chat_id) or []):
            if message_id == keep_message_id:
                continue
            if (chat_id, message_id) in self._protected_messages:
                continue
            try:
                self.api.delete_message(chat_id, message_id)
            except TelegramError:
                pass
            self._forget_message(chat_id, message_id)

    def send_photo_tracked(self, chat_id: int, photo: str, caption: str,
                           rows: list | None = None,
                           protected: bool = False):
        result = self.api.send_photo(
            chat_id, photo, caption,
            inline_keyboard(rows) if rows else None)
        self._track_message(chat_id, result, protected=protected)
        return result

    def send_location_request(self, chat_id: int, text: str):
        """Reply-keyboard button that asks Telegram for the user's
        location (request_location). Location is used in-memory only."""
        markup = {
            "keyboard": [[{"text": "📍 Поделиться локацией",
                           "request_location": True}]],
            "resize_keyboard": True,
            "one_time_keyboard": True,
        }
        try:
            return self.api.send_message(chat_id, text, markup)
        except TelegramError as exc:
            print(f"[bot] location request failed: {exc}")

    def send_remove_keyboard(self, chat_id: int, text: str,
                             rows: list | None = None):
        try:
            self.api.send_message(chat_id, text,
                                  {"remove_keyboard": True})
        except TelegramError:
            pass
        if rows is not None:
            self.send(chat_id, "👇", rows)

    # Settings set by the admin in the setup wizard override .env defaults,
    # so the buyer never has to configure anything.
    def setting(self, key: str, default: str = "") -> str:
        return self.db.get_setting(key, default)

    def marketplace_name(self) -> str:
        if self.is_child and self.shop_name:
            return self.shop_name
        return self.setting("marketplace_name", "Маркетплейс мест")

    def ttl(self) -> int:
        try:
            return min(1440, max(1, int(self.setting(
                "reservation_ttl_minutes",
                str(self.config.reservation_ttl_minutes)))))
        except ValueError:
            return self.config.reservation_ttl_minutes

    def commission_fixed(self) -> int:
        try:
            return min(100000, max(0, int(self.setting(
                "commission_fixed_stars",
                str(self.config.commission_fixed_stars)))))
        except ValueError:
            return self.config.commission_fixed_stars

    def commission_percent(self) -> float:
        try:
            return min(100.0, max(0.0, float(self.setting(
                "commission_percent", str(self.config.commission_percent)))))
        except ValueError:
            return self.config.commission_percent

    def log(self, text: str):
        """Optional private admin group journal (no coordinates/balances)."""
        chat_id = self.setting("telegram_log_chat_id", self.config.telegram_log_chat_id)
        if not chat_id:
            return
        try:
            self.api.send_message(int(chat_id), text)
        except (TelegramError, ValueError) as exc:
            print(f"[bot] log chat failed: {exc}")

    def back_row(self, data: str = "menu"):
        return [("🔙 Назад", data), ("🏠 Меню", "menu")]

    def set_context(self, chat_id: int, data: str):
        self._context[chat_id] = data
        if len(self._context) > 10000:
            self._context.pop(next(iter(self._context)))

    def fallback(self, chat_id: int):
        """Friendly fallback for unknown text/commands/callbacks: keep the
        user where they are instead of dumping them into the main menu."""
        context = self._context.get(chat_id, "menu")
        if context and context != "menu":
            rows = [[("🔙 Вернуться туда, где был", context)],
                    [("🏠 Меню", "menu"), ("✨ Добавить товар или место", "add:start")]]
        else:
            rows = self.main_menu_rows(chat_id)
        self.send(chat_id, FALLBACK_TEXT, rows)

    # ---------------------------------------------------------------- menu
    @staticmethod
    def country_label(country: dict) -> str:
        """Neutral inclusive icon + full name instead of flags (Law):
        🌻 Ukraine, 🏔️ Austria, 🏰 Slovakia, 🌲 Germany, ☀️ Spain,
        🌾 Poland, 🌙 Turkey, 🌍 Russia. Bright and distinguishable on
        dark theme; admin can change each country's icon."""
        icon = country.get("flag") or "📍"
        return f"{icon} {country['name']}"

    def main_country_codes(self) -> list[str] | None:
        """None = show all in main menu (owner chose empty in wizard)."""
        raw = self.db.get_setting("main_country_codes", None)
        if raw is None:
            return ["UA", "AT", "SK", "DE"]  # Law's main countries
        if raw.strip().upper() == "ALL":
            return None
        codes = [c.strip().upper() for c in raw.split(",") if c.strip()]
        return codes or None

    def split_countries(self) -> tuple[list, list]:
        countries = self.db.countries()
        codes = self.main_country_codes()
        if not codes:
            return countries, []
        by_code = {c["code"]: c for c in countries}
        main = [by_code[c] for c in codes if c in by_code]
        other = [c for c in countries if c["code"] not in codes]
        return (main or countries), (other if main else [])

    def _country_row(self, c: dict):
        n = self.db.approved_count("country_id", c["id"],
                                   shop_id=self.catalog_shop_id)
        return [(f"{self.country_label(c)} · {fill_mark(n)}",
                 f"country:{c['id']}")]

    def show_other_countries(self, chat_id: int):
        self.set_context(chat_id, "other_countries")
        _main, other = self.split_countries()
        rows = [self._country_row(c) for c in other]
        rows.append(self.back_row())
        self.send(chat_id, "🌍 <b>Другие страны</b>\nВыберите страну:", rows)

    def main_menu_rows(self, chat_id: int | None = None) -> list:
        """Short main menu: countries (one per row, full name — similar
        flags like Russia/Slovakia are hard to tell apart side by side),
        then only the key actions. Everything else lives in 👤 Профиль
        and ℹ️ Ещё."""
        main_countries, other_countries = self.split_countries()
        rows = [self._country_row(c) for c in main_countries]
        if other_countries:
            rows.append([(self.t("other_countries", chat_id), "other_countries")])
        tpl = BUSINESS_TEMPLATES[current_template(self.db)]
        add_label = (tpl["add_label"] if self.lang(chat_id) == "ru"
                     else self.t("add_place", chat_id))
        rows.append([(add_label, "add:start")])
        rows.append([(self.t("nearby", chat_id), "nearby"),
                     (self.t("free", chat_id), "free_list")])
        rows.append([(self.t("top", chat_id), "top"),
                     (self.t("messages", chat_id), "messages")])
        if not self.is_child:
            if feature_enabled(self.db, "promotions"):
                rows.append([(self.t("promotions", chat_id), "promotions")])
            if feature_enabled(self.db, "personal_bot"):
                rows.append([(self.t("personal_bot", chat_id), "personal_bot")])
        if feature_enabled(self.db, "roles"):
            rows.append([(self.t("roles", chat_id), "roles")])
        rows += plugin_engine.menu_rows(self.plugins, self, chat_id)
        rows.append([(self.t("profile", chat_id), "profile"), (self.t("more", chat_id), "more")])
        rows.append([(self.t("support", chat_id), "support")])
        return rows

    def more_rows(self) -> list:
        first = []
        if feature_enabled(self.db, "discounts"):
            first.append(("🏷 Скидки", "discounts"))
        if feature_enabled(self.db, "reviews"):
            first.append(("⭐ Отзывы", "reviews"))
        rows = ([first] if first else []) + [
            [("📜 Правила", "terms"), ("💳 Оплата и возвраты", "paysupport")],
            [("🔥 Hell Maze — шутер-виджет", "doom")],
        ]
        if not self.is_child:
            if feature_enabled(self.db, "partnership"):
                rows.append([("🤝 Предложение сотрудничества", "partnership")])
            if feature_enabled(self.db, "ads"):
                rows.append([("📢 Размести свою рекламу", "ads")])
        channel_url = self.setting("channel_url", self.config.channel_url)
        if channel_url and is_safe_https_url(channel_url):
            rows.append([("📢 Наш Telegram-канал", channel_url)])
        platform_socials = {
            "instagram": self.setting("platform_instagram",
                                      self.config.platform_instagram),
            "tiktok": self.setting("platform_tiktok"),
            "youtube": self.setting("platform_youtube"),
            "telegram_channel": self.setting("platform_telegram_channel"),
            "website": self.setting("platform_website"),
        }
        buttons = social_buttons(platform_socials)
        for i in range(0, len(buttons), 2):
            rows.append(buttons[i:i + 2])
        rows.append(self.back_row())
        return rows

    def show_more(self, chat_id: int):
        self.set_context(chat_id, "more")
        self.send(chat_id, "ℹ️ <b>Ещё</b>\nСкидки, отзывы, правила и всё "
                  "остальное:", self.more_rows())

    def send_doom_widget(self, chat_id: int):
        """Hell Maze raycaster as a Bot API 10.4 HTML widget.

        Private chats only in production; on refusal (rollout limits,
        old client) fall back to an honest text explanation.
        """
        self.set_context(chat_id, "doom")
        try:
            result = self.api.send_widget(
                chat_id, doom_widget.widget_html(), doom_widget.CAPTION)
            if isinstance(result, dict) and result.get("message_id"):
                self._track_message(chat_id, result["message_id"],
                                    protected=True)
            return result
        except TelegramError as exc:
            return self.send(
                chat_id,
                "🔥 <b>Hell Maze</b>\n"
                "Telegram пока не принял HTML-виджет с игрой "
                f"(<code>{esc(str(exc)[:180])}</code>).\n"
                "Виджеты Bot API 10.4 в production работают только в "
                "приватном чате с ботом и раскатываются постепенно — "
                "попробуйте позже или обновите Telegram. Команда: /doom",
                [self.back_row()], edit=False)

    def expedited_price(self) -> int:
        try:
            return min(100000, max(0, int(self.setting(
                "expedited_moderation_price_stars",
                str(self.config.expedited_moderation_price_stars)))))
        except ValueError:
            return self.config.expedited_moderation_price_stars

    def expedited_enabled(self) -> bool:
        return self.setting("expedited_moderation_enabled", "1") != "0" \
            and self.expedited_price() > 0

    def referral_link(self, user: dict) -> str:
        code = self.db.ensure_referral_code(user["id"])
        manager = self.config.manager_bot_username or "places_market_bot"
        return f"https://t.me/{manager}?start=ref_{code}"

    # ------------------------------------------------- roles & analytics
    def show_roles(self, chat_id: int, user: dict):
        fresh = self.db.one("SELECT * FROM users WHERE id = ?", (user["id"],)) or user
        self.set_context(chat_id, "roles")
        lines = ["👤 <b>Автор или продавец?</b>",
                 "Один человек может быть обоими; переключение в один тап.\n",
                 f"🎨 Автор мест: {'✅ зарегистрирован' if fresh.get('is_author') else 'не зарегистрирован'}"
                 + (" · текущий интерфейс" if fresh.get("active_role") == "author" else ""),
                 f"🛍 Продавец товаров/услуг: {'✅ зарегистрирован' if fresh.get('is_seller') else 'не зарегистрирован'}"
                 + (" · текущий интерфейс" if fresh.get("active_role") == "seller" else "")]
        rows = [
            [("🎨 Я автор" + ("" if fresh.get("is_author") else " (регистрация)"),
              "role:author")],
            [("🛍 Я продавец" + ("" if fresh.get("is_seller") else " (регистрация)"),
              "role:seller")],
            self.back_row(),
        ]
        self.send(chat_id, "\n".join(lines), rows)

    def show_role_menu(self, chat_id: int, user: dict, role: str,
                       sort: str = "income"):
        fresh = self.db.set_user_role(user["id"], role)
        self.set_context(chat_id, f"role_menu:{role}")
        summary = self.db.balance_summary(user["id"])
        types = ("digital",) if role == "author" else ("physical", "service")
        items = self.db.author_analytics(user["id"], product_types=types)
        if sort == "date":
            items.sort(key=lambda l: l.get("created_at") or "", reverse=True)
        elif sort == "rating":
            items.sort(key=lambda l: (l.get("avg_rating") or 0,
                                      l.get("reviews_count") or 0),
                       reverse=True)
        else:
            sort = "income"
            items.sort(key=lambda l: (l.get("author_income_stars") or 0,
                                      l.get("revenue_stars") or 0),
                       reverse=True)
        title = "🎨 <b>Кабинет автора</b>" if role == "author" \
            else "🛍 <b>Кабинет продавца</b>"
        lines = [title,
                 f"💰 Баланс: доступно {summary['available_stars']} ⭐ · "
                 f"на холде (вывод) {summary['hold_stars']} ⭐ · "
                 f"🔒 эскроу на холде {summary.get('escrow_hold_stars', 0)} ⭐ · "
                 f"всего заработано {summary['total_earned_stars']} ⭐",
                 f"🧾 Продаж: {summary['sales_count']} · доход с продаж: "
                 f"{summary['sales_income_stars']} ⭐",
                 f"\n📊 <b>{'Мои места' if role == 'author' else 'Мои товары/услуги'}"
                 f" ({len(items)})</b>, сортировка: "
                 + {"income": "самая доходная сверху", "date": "по дате",
                    "rating": "по рейтингу"}[sort]]
        status_labels = {"pending": "🕵 на модерации",
                         "approved": "✅ опубликовано",
                         "rejected": "❌ отклонено", "hidden": "🙈 скрыто",
                         "blocked": "⛔ заблокировано"}
        for l in items[:10]:
            conv = (f"{l['conversion'] * 100:.1f}%"
                    if l.get("conversion") is not None else "—")
            rating = (f"{l['avg_rating']:.1f}⭐ ({l['reviews_count']})"
                      if l.get("avg_rating") else "без отзывов")
            lines.append(
                f"\n<b>№{l['id']} {esc(truncate(l['title'], 48))}</b> · "
                f"{status_labels.get(l['status'], l['status'])}"
                + (" · ✅ верифицировано" if l.get("is_verified")
                   else " · ⏳ не верифицировано")
                + f"\n👀 {l['views_count']} просмотров · 🛒 {l['sales']} продаж"
                  f" · конверсия {conv}"
                  f"\n💰 выручка {l['revenue_stars']} ⭐ · ваш доход "
                  f"{l['author_income_stars']} ⭐ · рейтинг {rating}"
                  f"\n🗓 опубликовано {str(l.get('created_at') or '')[:10]}"
                  f" · последняя продажа {str(l.get('last_sale_at') or '—')[:10]}"
                  f" · последний отзыв {str(l.get('last_review_at') or '—')[:10]}")
        if not items:
            lines.append("🌱 Пока пусто — добавьте первую карточку кнопкой ниже.")
        if role == "author":
            rows = [[("✨ Добавить товар или место", "add:start")],
                    [("💰 Баланс и вывод", "withdraw")]]
        else:
            rows = [[("✨ Добавить товар/услугу", "add_seller")],
                    [("🧾 Заказы", "seller_orders"),
                     ("🕵 Модерация моих объявлений", "seller_moderation")],
                    [("💰 Баланс и вывод", "withdraw")]]
        rows.append([("📊 По доходу", f"role_sort:{role}:income"),
                     ("🗓 По дате", f"role_sort:{role}:date"),
                     ("⭐ По рейтингу", f"role_sort:{role}:rating")])
        rows.append([("👤 Автор / продавец", "roles")])
        rows.append(self.back_row())
        self.send(chat_id, "\n".join(lines), rows)

    def show_seller_orders(self, chat_id: int, user: dict):
        orders = self.db.query(
            "SELECT co.*, l.title FROM crypto_orders co "
            "JOIN listings l ON l.id = co.listing_id "
            "WHERE l.author_id = ? ORDER BY co.id DESC LIMIT 20", (user["id"],))
        purchases = self.db.query(
            "SELECT p.*, l.title FROM purchases p "
            "JOIN listings l ON l.id = p.listing_id "
            "WHERE p.author_id = ? ORDER BY p.id DESC LIMIT 20", (user["id"],))
        lines = ["🧾 <b>Заказы продавца</b>"]
        if orders:
            lines.append("\n₿ Крипто-заказы (физические товары/услуги):")
            for o in orders:
                lines.append(f"• №{o['id']} {esc(truncate(o['title'], 40))} — "
                             f"{esc(o['amount'])} {esc(o['fiat'])} "
                             f"({esc(o['asset'])}) · {esc(o['status'])} · "
                             f"{str(o['created_at'])[:10]}")
        if purchases:
            lines.append("\n⭐ Продажи за Stars:")
            for p in purchases:
                lines.append(f"• {esc(truncate(p['title'], 40))} — "
                             f"{p['amount_stars']} ⭐, ваш доход "
                             f"{p['author_amount_stars']} ⭐ · "
                             f"{str(p['created_at'])[:10]}")
        if not orders and not purchases:
            lines.append("🌱 Заказов пока нет.")
        self.send(chat_id, "\n".join(lines),
                  [[("🛍 Кабинет продавца", "role:seller")], self.back_row()])

    def show_seller_moderation(self, chat_id: int, user: dict):
        items = [l for l in self.db.author_analytics(user["id"])
                 if l["status"] == "pending"]
        lines = ["🕵 <b>Мои объявления на модерации</b>"]
        rows = []
        for l in items[:10]:
            mark = "🚨 ускоренная оплачена" if l.get("expedited_at") \
                else "обычная очередь"
            lines.append(f"• №{l['id']} {esc(truncate(l['title'], 48))} — {mark}")
            if not l.get("expedited_at") and self.expedited_enabled():
                rows.append([(f"🚨 Ускорить №{l['id']} · {self.expedited_price()} ⭐",
                              f"expedite:{l['id']}")])
        if not items:
            lines.append("✅ Ничего не ждёт модерации.")
        rows.append([("🛍 Кабинет продавца", "role:seller")])
        rows.append(self.back_row())
        self.send(chat_id, "\n".join(lines), rows)

    def show_profile(self, chat_id: int, user: dict):
        self.set_context(chat_id, "profile")
        link = self.referral_link(user)
        stats = promo_engine.referral_stats(self.db, user["id"])
        fresh = self.db.one("SELECT * FROM users WHERE id = ?", (user["id"],)) or user
        ig = normalize_instagram(fresh.get("instagram") or "") or ""
        socials = {f: fresh.get(f) or "" for f in SOCIAL_FIELDS}
        filled = [f"{SOCIAL_LABELS[f]}: {esc(socials[f])}"
                  for f in SOCIAL_FIELDS if socials[f]]
        filled += [f"{esc(s['name'])}: {esc(s['url'])}"
                   for s in self.db.custom_socials(user["id"])]
        ig_line = ("🌐 Соцсети: " + " · ".join(filled) if filled else
                   "🌐 Соцсети: не указаны (по умолчанию пусто)")
        if fresh.get("profile_emoji"):
            ig_line = (f"{esc(fresh['profile_emoji'])} Ваш эмодзи профиля"
                       + (" (custom emoji)" if fresh.get("custom_emoji_id")
                          else "") + "\n" + ig_line)
        share = ("https://t.me/share/url?url=" + quote(link, safe="")
                 + "&text=" + quote(
                     "📍 Красивые места и координаты за Stars — заходи!", safe=""))
        pending = [l for l in self.db.listings(
            author_id=user["id"], status="pending",
            shop_id=self.catalog_shop_id)]
        trust = self.db.trust_badges(user["id"])
        trust_line = " · ".join(trust["badges"]) if trust["badges"] else ""
        if trust["success_percent"] is not None:
            trust_line += (f"{' · ' if trust_line else ''}успешных сделок: "
                           f"{trust['success_percent']}%")
        if trust["avg_reply_hours"] is not None:
            trust_line += (f"{' · ' if trust_line else ''}средний ответ: "
                           f"{trust['avg_reply_hours']} ч")
        lines = [
            "👤 <b>Профиль</b>",
            self.verified_badge(fresh),
        ] + ([trust_line] if trust_line else []) + [
            ig_line, "",
            f"👥 <b>Твоя ссылка</b> (код привязан к тебе"
            + (f", @{esc(fresh.get('username'))}" if fresh.get("username") else "")
            + "):",
            f"<code>{esc(link)}</code>",
            f"Приглашено: {stats['friends']} · купили: {stats['bought']} · "
            f"заработано бонусами: {stats['earned_stars']} ⭐",
        ]
        role_line = ("🎨 Автор" if fresh.get("is_author") else "") + \
            (" · 🛍 Продавец" if fresh.get("is_seller") else "")
        if role_line:
            lines.append(f"Роли: {role_line.strip(' ·')}")
        lang_now = fresh.get("language") or "ru"
        lang_names = {"ru": "Русский", "en": "English",
                      "uk": "Українська", "sk": "Slovenčina"}
        lines.append(f"{self.t('language', chat_id)}: "
                     f"{lang_names.get(lang_now, 'Русский')} "
                     f"({self.t('lang_coverage', chat_id)})")
        rows = [[("🌐 Русский", "lang:ru"), ("🌐 English", "lang:en")],
                [("🌐 Українська", "lang:uk"),
                 ("🌐 Slovenčina", "lang:sk")],
                [("👤 Автор / продавец", "roles")],
                [("📤 Поделиться ссылкой", share)],
                [("📜 История покупок", "history"),
                 ("💰 Баланс и вывод", "withdraw")],
                [("📒 История балансов", "balance_history"),
                 ("⭐ Пополнение Stars", "topup")],
                [("🎟 Купоны", "coupons"),
                 ("🎁 Активировать промо", "promo:activate")],
                [("💬 Сообщения", "messages")],
                [("❤️ Избранное", "favorites"),
                 ("🔔 Сохранённый поиск", "saved_searches")],
                [("🔔 Уведомления: вкл" if fresh.get("notify_enabled", 1)
                  else "🔕 Уведомления: выкл", "notify_toggle")],
                [("✅ Верификация продавца", "verification")],
                [("🌐 Мои соцсети", "profile_socials")],
                [("⭐ Партнёрская программа Telegram", "affiliate")]]
        if pending:
            lines.append("\n🕵 <b>На модерации:</b>")
            for l in pending[:5]:
                mark = "🚨 ускоренная оплачена" if l.get("expedited_at") else "обычная очередь"
                lines.append(f"• №{l['id']} {esc(l['title'])} — {mark}")
                if not l.get("expedited_at") and self.expedited_enabled():
                    rows.append([(f"🚨 Ускорить №{l['id']} · {self.expedited_price()} ⭐",
                                  f"expedite:{l['id']}")])
        rows.append(self.back_row())
        self.send(chat_id, "\n".join(lines), rows)

    def send_sticker(self, chat_id: int, key: str):
        """Branded sticker if the pack exists; silently emoji-only before."""
        file_id = self.setting(f"sticker_{key}_id")
        if not file_id:
            return
        try:
            self.api.send_sticker(chat_id, file_id)
        except TelegramError:
            pass

    def react(self, chat_id: int, event: str):
        """Emoji reaction on the user's last message, key events only."""
        message_id = getattr(self, "_last_user_message", {}).get(chat_id)
        react_to_event(self.api, self.db, chat_id, message_id, event)

    def maybe_create_sticker_pack(self, tg_user_id: int):
        """Create the pack when the configured owner first talks to the bot
        (sticker sets need an owner user_id). No-op for everyone else."""
        if self.is_child or not self.config.owner_telegram_id:
            return
        if tg_user_id != self.config.owner_telegram_id:
            return
        if (self.setting("sticker_welcome_id")
                and self.setting("custom_emoji_heart_id")):
            return
        username = self.config.manager_bot_username
        if not username:
            try:
                username = self.api.get_me().get("username", "")
                self.config.manager_bot_username = username
            except TelegramError:
                return
        ensure_sticker_pack(self.api, self.db, tg_user_id, username)
        ensure_custom_emoji_pack(self.api, self.db, tg_user_id, username)

    def show_menu(self, chat_id: int, text: str | None = None):
        self.set_context(chat_id, "menu")
        if text is None:
            text = (f"📍 <b>{esc(self.marketplace_name())}</b>\n"
                    "👀 Превью бесплатно · 🧭 координаты за Stars ⭐\n"
                    "Выберите страну или напишите город текстом 👇")
        self.send(chat_id, text, self.main_menu_rows(chat_id))

    def show_socials_editor(self, chat_id: int, user: dict):
        fresh = self.db.one("SELECT * FROM users WHERE id = ?", (user["id"],)) or user
        lines = ["🌐 <b>Мои соцсети</b>",
                 "Соцсети показываются в вашем профиле автора/магазина. "
                 "Связь с автором в карточках — только через бота. "
                 "По умолчанию всё пусто."]
        rows = []
        for field in SOCIAL_FIELDS:
            value = fresh.get(field) or ""
            lines.append(f"{SOCIAL_LABELS[field]}: {esc(value) if value else '—'}")
            rows.append([(f"✏️ {SOCIAL_LABELS[field]}", f"social_set:{field}")])
        for social in self.db.custom_socials(user["id"]):
            lines.append(f"🔗 {esc(social['name'])}: {esc(social['url'])}")
            rows.append([(f"🗑 {truncate(social['name'], 30)}",
                          f"custom_social_delete:{social['id']}")])
        emoji_line = fresh.get("profile_emoji") or "—"
        if fresh.get("custom_emoji_id"):
            emoji_line += " (custom emoji, Premium)"
        if fresh.get("profile_sticker_id"):
            emoji_line += " + свой стикер"
        lines.append(f"🎨 Мой эмодзи/стикер профиля: {esc(emoji_line)}")
        rows.append([("➕ Своя соцсеть (название + ссылка)",
                      "custom_social_add")])
        rows.append([("🎨 Мой эмодзи или стикер", "profile_emoji")])
        rows.append([("🔙 Профиль", "profile"), ("🏠 Меню", "menu")])
        self.send(chat_id, "\n".join(lines), rows)

    def show_affiliate(self, chat_id: int, user: dict):
        """Telegram Stars Affiliate Program: manual owner setup, no Bot API
        method exists to create it programmatically (honest instructions)."""
        try:
            percent = float(self.setting("affiliate_percent", "0") or 0)
        except ValueError:
            percent = 0.0
        try:
            months = int(self.setting("affiliate_duration_months", "0") or 0)
        except ValueError:
            months = 0
        enabled = self.setting("affiliate_enabled", "0") == "1" and percent > 0
        status = (f"🟢 Программа включена владельцем: комиссия {percent:g}%"
                  + (f", срок {months} мес." if months else "") + "."
                  if enabled else
                  "⚪ Программа пока выключена (по умолчанию 0% — владелец "
                  "ещё не задал комиссию).")
        self.send(
            chat_id,
            "⭐ <b>Партнёрская программа Telegram</b>\n"
            f"{status}\n"
            "👥 Участнику: Настройки → Мои Stars (My Stars) → программа этого бота → "
            "своя ссылка, комиссии начисляет Telegram.\n"
            "👑 Владельцу: профиль бота → Affiliate Program (вручную, "
            "в Bot API метода нет; комиссию потом только повышать).",
            [self.back_row()])

    # -------------------------------------------------------------- nearby
    def show_nearby(self, chat_id: int):
        self.set_context(chat_id, "nearby")
        rows = [[(f"{radius} км", f"nearby_radius:{radius}")
                 for radius in NEARBY_RADII_KM],
                self.back_row()]
        self.send(
            chat_id,
            "📍 <b>Что рядом со мной</b>\n"
            "Выберите радиус, затем поделитесь локацией кнопкой.\n"
            "🔒 Локация не сохраняется: используем только для этого "
            "поиска. Точные координаты платных мест не показываем — "
            "только примерное расстояние и район. Не делитесь домашним "
            "адресом без необходимости.", rows)

    def ask_nearby_location(self, chat_id: int, user: dict, radius_km: int):
        if radius_km not in NEARBY_RADII_KM:
            radius_km = 5
        # Only the chosen radius is kept in dialog state — never location.
        self.states[user["telegram_id"]] = {
            "step": "nearby_location", "radius_km": radius_km}
        self.send_location_request(
            chat_id,
            f"📍 Ищем в радиусе {radius_km} км. Нажмите кнопку ниже 👇\n"
            "🔒 Локация не сохраняется после поиска.")

    def show_nearby_results(self, chat_id: int, lat: float, lng: float,
                            radius_km: int):
        listings = self.db.listings(
            visibility_scope=(self.shop_id if self.is_child else "main"))
        found = nearby_listings(listings, lat, lng, radius_km)
        # Location goes out of scope here; nothing is persisted.
        self.set_context(chat_id, "nearby")
        if not found:
            rows = [[(f"{radius} км", f"nearby_radius:{radius}")
                     for radius in NEARBY_RADII_KM if radius > radius_km],
                    [("🎁 Отдать бесплатно рядом", "add_free")],
                    self.back_row()]
            rows = [r for r in rows if r]
            return self.send(
                chat_id,
                f"📍 В радиусе {radius_km} км пока пусто 🌱\n"
                "Попробуйте радиус больше — или добавьте своё место/вещь.",
                rows)
        rows = []
        for item in found[:10]:
            price = ("🎁 бесплатно" if item.get("is_free")
                     else f"{item['price_stars']} ⭐"
                     if item.get("product_type") == "digital"
                     else f"{item.get('price_amount') or ''} "
                          f"{item.get('price_currency') or ''}".strip())
            district = item.get("district") or item.get("city_name") \
                or item.get("locality_name") or ""
            label = (f"{item['distance_text']} · "
                     f"{truncate(item['title'], 34)} — {price}"
                     + (f" · {district}" if district else ""))
            rows.append([(truncate(label, 64), f"listing:{item['id']}")])
        rows.append([(f"{radius} км", f"nearby_radius:{radius}")
                     for radius in NEARBY_RADII_KM])
        rows.append(self.back_row())
        self.send(
            chat_id,
            f"📍 <b>Рядом с вами</b> (радиус {radius_km} км, "
            f"нашлось {len(found)}):\n"
            "Расстояния примерные, точные координаты — только после "
            "оплаты или договорённости.", rows)

    def show_free_list(self, chat_id: int):
        self.set_context(chat_id, "free_list")
        listings = [item for item in self.db.listings(
            visibility_scope=(self.shop_id if self.is_child else "main"))
            if item.get("is_free")]
        if not listings:
            return self.send(
                chat_id,
                "🎁 <b>Отдам бесплатно</b>\nПока пусто 🌱\n"
                "Отдайте вещь рядом — её заберут через бота.",
                [[("🎁 Отдать бесплатно", "add_free")],
                 [("📍 Что рядом со мной", "nearby")],
                 self.back_row()])
        rows = []
        for item in listings[:10]:
            district = item.get("district") or item.get("city_name") \
                or item.get("locality_name") or ""
            rows.append([(truncate(
                f"🎁 {truncate(item['title'], 38)}"
                + (f" · {district}" if district else ""), 64),
                f"listing:{item['id']}")])
        rows.append([("🎁 Отдать бесплатно", "add_free"),
                     ("📍 Рядом со мной", "nearby")])
        rows.append(self.back_row())
        self.send(chat_id,
                  f"🎁 <b>Отдам бесплатно</b> ({len(listings)}):\n"
                  "Нажмите карточку и «Забрать» — связь через бота, "
                  "без личных контактов.", rows)

    # ------------------------------------------------------------- catalog
    def show_place_search(self, chat_id: int, text: str) -> bool:
        """Dating-bot style free text: 'Валенсия', 'Dnipro Ukraine'."""
        results = resolve_place(self.db, text)
        if not results:
            return False
        if len(results) > 1:
            rows = []
            for r in results[:8]:
                label = self.country_label(r["country"])
                if r.get("region"):
                    label += f" › {r['region']['name']}"
                if r.get("city"):
                    label += f" › 🏙 {r['city']['name']}"
                rows.append([(label, "place_pick:{}:{}:{}".format(
                    r["country"]["id"],
                    r["region"]["id"] if r.get("region") else 0,
                    r["city"]["id"] if r.get("city") else 0))])
            rows.append(self.back_row())
            self.send(chat_id, "🤔 Нашлось несколько вариантов — уточните:",
                      rows)
            return True
        return self.open_place(chat_id, results[0])

    def open_place(self, chat_id: int, result: dict) -> bool:
        if result.get("city"):
            self.show_categories(chat_id, result["city"]["id"])
        elif result.get("region"):
            self.show_cities(chat_id, result["country"]["id"],
                             region_id=result["region"]["id"])
        else:
            self.show_cities(chat_id, result["country"]["id"])
        return True

    def show_cities(self, chat_id: int, country_id: int,
                    region_id: int | None = None):
        country = self.db.one("SELECT * FROM countries WHERE id = ?", (country_id,))
        if not country:
            return self.send(chat_id, "🤖 Страна не найдена. Выберите другую:",
                             [self.back_row()])
        self.set_context(chat_id, f"country:{country_id}")
        crumb = f"{esc(country['flag'])} {esc(country['name'])}"
        regions = self.db.regions(country_id)
        region = None
        if region_id:
            region = self.db.one(
                "SELECT * FROM regions WHERE id = ? AND country_id = ?",
                (region_id, country_id))
            if region:
                crumb += f" › 🗺 {esc(region['name'])} область"
                self.set_context(chat_id, f"region:{country_id}:{region_id}")
        cities = self.db.cities(country_id)
        if region:
            cities = [c for c in cities if c.get("region_id") == region_id]
        rows = []
        if regions and not region:
            for r in regions:
                n = self.db.approved_count("region_id", r["id"],
                                           shop_id=self.catalog_shop_id)
                rows.append([(f"🗺 {r['name']} обл. · {fill_mark(n)}",
                              f"region:{country_id}:{r['id']}")])
        if not cities and not rows:
            return self.send(
                chat_id,
                f"{crumb}\n\n🌱 Городов пока нет. Здесь пока пусто — "
                "стань первым ✨ Добавьте своё место, или загляните в "
                "другую страну.",
                [[("✨ Добавить товар или место", f"add_here:{country_id}:0:0")],
                 self.back_row()])
        for c in cities:
            n = self.db.approved_count("city_id", c["id"],
                                       shop_id=self.catalog_shop_id)
            rows.append([(f"🏙 {c['name']} · {fill_mark(n)}", f"city:{c['id']}")])
        rows.append([("✨ Добавить товар или место", f"add_here:{country_id}:0:0")])
        rows.append(self.back_row(f"country:{country_id}" if region else "menu"))
        self.send(
            chat_id,
            f"{crumb}\n"
            f"Минимальная цена карточки: {country['min_price_stars']} ⭐\n"
            + ("Выберите область или город:" if regions and not region
               else "Выберите город:"),
            rows,
        )

    def show_categories(self, chat_id: int, city_id: int):
        city = self.db.one(
            "SELECT ci.*, co.name AS country_name, co.flag AS country_flag "
            "FROM cities ci JOIN countries co ON co.id = ci.country_id WHERE ci.id = ?",
            (city_id,),
        )
        if not city:
            return self.send(chat_id, "🤖 Город не найден. Выберите другой:",
                             [self.back_row()])
        self.set_context(chat_id, f"city:{city_id}")
        crumb = (f"{esc(city['country_flag'])} {esc(city['country_name'])} › "
                 f"🏙 {esc(city['name'])}")
        rows = []
        all_cats = self.db.categories(shop_id=self.own_shop_id)
        for cat, depth in flatten_categories(all_cats):
            prefix = "— " * depth
            n = self.db.approved_count(
                "city_id", city_id, shop_id=self.catalog_shop_id,
                category_ids=category_descendant_ids(all_cats, cat["id"]))
            rows.append([(f"{prefix}{category_emoji(cat.get('slug'))} "
                          f"{cat['name']} · {fill_mark(n)}",
                          f"cat:{city_id}:{cat['id']}")])
        rows.append([("📋 Все места города", f"cat:{city_id}:0")])
        rows.append([("✨ Добавить товар или место",
                      f"add_here:{city['country_id']}:{city_id}:0")])
        rows.append(self.back_row(f"country:{city['country_id']}"))
        self.send(chat_id, f"{crumb}\n\nЧто посмотреть?", rows)


    PAGE_SIZE = 10

    def _page_rows(self, items, page, make_row, make_page_data):
        pages = max(1, (len(items) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        page = min(max(0, page), pages - 1)
        chunk = items[page * self.PAGE_SIZE:(page + 1) * self.PAGE_SIZE]
        rows = [make_row(item) for item in chunk]
        if pages > 1:
            nav = []
            if page > 0:
                nav.append(("⬅️ Назад", make_page_data(page - 1)))
            nav.append((f"· {page + 1}/{pages} ·", make_page_data(page)))
            if page < pages - 1:
                nav.append(("Вперёд ➡️", make_page_data(page + 1)))
            rows.append(nav)
        return rows, page, pages

    def show_listings(self, chat_id: int, city_id: int, category_id: int,
                      page: int = 0):
        category_ids = None
        category_name = "Все места"
        if category_id:
            cats = self.db.categories(shop_id=self.own_shop_id)
            category_ids = category_descendant_ids(cats, category_id)
            match = [c for c in cats if c["id"] == category_id]
            if match:
                category_name = (f"{category_emoji(match[0].get('slug'))} "
                                 f"{match[0]['name']}")
        city = self.db.one(
            "SELECT ci.*, co.name AS country_name, co.flag AS country_flag "
            "FROM cities ci JOIN countries co ON co.id = ci.country_id "
            "WHERE ci.id = ?", (city_id,))
        crumb = (f"{esc(city['country_flag'])} {esc(city['country_name'])} › "
                 f"🏙 {esc(city['name'])} › {esc(category_name)}"
                 if city else esc(category_name))
        self.set_context(chat_id, f"cat:{city_id}:{category_id}:{page}")
        listings = self.db.listings(
            city_id=city_id, category_ids=category_ids,
            visibility_scope=(self.shop_id if self.is_child else "main"))
        add_data = (f"add_here:{city['country_id']}:{city_id}:{category_id}"
                    if city else "add:start")
        if not listings:
            return self.send(
                chat_id,
                f"{crumb}\n\n🌱 Здесь пока пусто — стань первым ✨\n"
                "Добавьте своё место в этот город и категорию, или "
                "посмотрите другой город.",
                [[("✨ Добавить товар или место", add_data)],
                 self.back_row(f"city:{city_id}")])
        rows, page, pages = self._page_rows(
            listings, page,
            lambda l: [(f"{category_emoji(l.get('category_slug'))} "
                        f"{'✅ ' if l.get('is_verified') else ''}"
                        f"{truncate(l['title'], 42)} — {self.price_label(l)}",
                        f"listing:{l['id']}")],
            lambda pg: f"cat:{city_id}:{category_id}:{pg}")
        rows.append([("✨ Добавить товар или место", add_data)])
        rows.append(self.back_row(f"city:{city_id}"))
        self.send(chat_id,
                  f"{crumb}\n\n📍 <b>Места ({len(listings)}):</b> нажмите "
                  "карточку, чтобы посмотреть фото и описание 👀", rows)

    @staticmethod
    def price_label(listing: dict) -> str:
        if listing.get("is_free"):
            return "🎁 бесплатно"
        if listing.get("product_type") in ("physical", "service"):
            amount = listing.get("price_amount") or ""
            currency = listing.get("price_currency") or ""
            return f"{amount} {currency}".strip() or f"{listing['price_stars']} ⭐"
        return f"{listing['price_stars']} ⭐"

    def listing_visible(self, listing: dict | None) -> bool:
        if not listing:
            return False
        visibility = listing.get("visibility") or "both"
        if self.is_child:
            return (listing.get("shop_id") == self.shop_id
                    and visibility in ("personal", "both"))
        return visibility in ("main", "both")

    def show_listing(self, chat_id: int, listing_id: int, user: dict):
        self.set_context(chat_id, f"listing:{listing_id}")
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing) or listing["status"] != "approved":
            return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
        if listing["author_id"] != user["id"]:
            self.db.increment_listing_views(listing_id)
        coupon = self.db.best_active_coupon(user["id"])
        price = listing["price_stars"]
        pricing = promo_engine.price_with_discounts(
            self.db, self.config, price,
            coupon["discount_percent"] if coupon else 0,
            main_marketplace=not self.is_child)
        discounted = pricing["final_price"]
        if discounted != price:
            notes = []
            badge = promo_engine.discount_badge(pricing)
            if badge:
                notes.append(badge)
            if coupon:
                notes.append(f"купон {esc(coupon['code'])} "
                             f"−{coupon['discount_percent']}%")
            price_text = (f"<s>{price} ⭐</s> <b>{discounted} ⭐</b> "
                          f"({' · '.join(notes)})")
        else:
            price_text = f"{price} ⭐"
        if listing.get("is_free"):
            price_text = "🎁 бесплатно"
        button_price = f"{discounted} ⭐"
        # Contact with the author is only through the bot (Law): no
        # username / social links on cards.
        author = ("автор (связь через бота) · "
                  + ("✅ Верифицированный продавец"
                     if listing.get("author_verified")
                     else "⏳ Не верифицирован"))
        verified_line = (self.t("verified", chat_id)
                         if listing.get("is_verified")
                         else self.t("unverified", chat_id))
        published = str(listing.get("created_at") or "")[:10]
        last_review = self.db.listing_last_review_at(listing["id"])[:10]
        details_lines = []
        if listing.get("best_time"):
            details_lines.append(f"🌅 Лучшее время: {esc(listing['best_time'])}")
        if listing.get("difficulty"):
            details_lines.append(f"🥾 Сложность дороги: {esc(listing['difficulty'])}")
        if listing.get("access_status"):
            details_lines.append(f"🚪 Статус доступа: {esc(listing['access_status'])}")
        details_lines += [esc(line) for line in
                          plugin_engine.card_lines(self.plugins, self,
                                                   listing)]
        details_text = ("\n" + "\n".join(details_lines)) if details_lines else ""
        caption = (
            f"📍 <b>{esc(listing['title'])}</b>\n"
            f"{verified_line}\n"
            f"{esc(listing['country_flag'])} {esc(listing['country_name'])}"
            + (f", {esc(listing['region_name'])} обл." if listing.get("region_name") else "")
            + f", {esc(listing['city_name'] or listing.get('locality_name') or '')}"
            + (f", район: {esc(listing['district'])}" if listing["district"] else "")
            + f"\n{category_emoji(listing.get('category_slug'))} "
            f"{esc(listing['category_name'])} · "
            f"{rating_text(*self.db.listing_rating(listing['id']))}\n"
            f"👤 Автор: {esc(author)}"
            + f"{details_text}"
            + f"\n\n{esc(truncate(listing['description'], 600))}"
            + (f"\n\n{self.t('published', chat_id)}: {esc(published)}" if published else "")
            + (f" · ⭐ последний отзыв: {esc(last_review)}" if last_review
               else " · ⭐ отзывов пока нет")
            + (f"\n💰 Цена: {price_text}" if listing.get("is_free")
               or not is_digital_listing(listing)
               else f"\n{self.t('price_coords', chat_id)}: {price_text}")
        )
        if listing.get("is_escrow"):
            caption += (f"\n\n🔒 <b>Сделка с гарантией (эскроу)</b>\n"
                        f"{listing['price_stars']} ⭐ заморозятся на счёте "
                        "площадки и уйдут продавцу только после вашего "
                        "подтверждения. Stars физически на балансе бота, "
                        "холд — внутренний учёт площадки; вывод продавцу "
                        "по обычным правилам."
                        + ("\n🔐 После оплаты откроется секретная выдача "
                           "(фото, адрес, код)." if listing.get("secret_text")
                           or listing.get("secret_photo") else ""))
            if listing["author_id"] == user["id"]:
                rows = [[("🔒 Это ваше объявление с гарантией", "menu")]]
            else:
                rows = [[(f"🔒 Купить с гарантией · "
                          f"{listing['price_stars']} ⭐",
                          f"escrow_buy:{listing['id']}")]]
            rows += self.write_author_row(listing, user)
            rows.append(self.back_row())
            photos = listing["photos"]
            try:
                if photos:
                    self.send_photo_tracked(chat_id, photos[0], caption, rows)
                else:
                    self.send(chat_id, caption, rows)
            except TelegramError:
                self.send(chat_id, caption, rows)
            return
        if listing.get("is_free"):
            caption += ("\n\n🎁 Отдам бесплатно, самовывоз рядом. "
                        "Точный адрес — только после договорённости "
                        "через бота, личные контакты не показываем.")
            if listing["author_id"] == user["id"]:
                rows = [[("✅ Отметить «забрано»",
                          f"claim_taken:{listing['id']}")]]
            else:
                rows = [[("🎁 Забрать", f"claim:{listing['id']}")]]
            rows.append([("📍 Что рядом со мной", "nearby"),
                         ("🎁 Ещё бесплатно", "free_list")])
            rows += self.write_author_row(listing, user)
            rows.append(self.back_row())
            photos = listing["photos"]
            try:
                if photos:
                    self.send_photo_tracked(chat_id, photos[0], caption, rows)
                else:
                    self.send(chat_id, caption, rows)
            except TelegramError:
                self.send(chat_id, caption, rows)
            return
        if not is_digital_listing(listing):
            amount = listing.get("price_amount") or str(listing["price_stars"])
            currency = listing.get("price_currency") or "USD"
            caption += (f"\n\n📦 Физический товар/услуга: {esc(amount)} "
                        f"{esc(currency)} · оплата криптой через CryptoBot "
                        f"(BTC/USDT/TON)")
            if sells_physical(self.db) and self.config.crypto_pay_token:
                rows = [[(f"₿ Оплатить {asset}",
                          f"cryptobuy:{listing['id']}:{asset}")
                         for asset in ("BTC", "USDT", "TON")]]
            else:
                rows = [[("🛒 Купить", f"buy:{listing['id']}")]]
            rows += [
                [("⭐ Отзывы", f"reviews_listing:{listing['id']}"),
                 ("👤 Другие места автора", f"author:{listing['author_id']}")],
            ]
            rows += self.write_author_row(listing, user)
            rows.append(self.back_row(
                f"cat:{listing['city_id']}:{listing['category_id'] or 0}"
                if listing["city_id"] else "menu"))
            photos = listing["photos"]
            try:
                if photos:
                    self.send_photo_tracked(chat_id, photos[0], caption, rows)
                else:
                    self.send(chat_id, caption, rows)
            except TelegramError:
                self.send(chat_id, caption, rows)
            return
        rows = [
            [(f"{self.t('buy_coords', chat_id)} · {button_price}", f"buy:{listing['id']}")],
            [("⭐ Отзывы о месте", f"reviews_listing:{listing['id']}"),
             ("👤 Другие места автора", f"author:{listing['author_id']}")],
        ]
        rows += self.write_author_row(listing, user)
        rows.append(self.back_row(
            f"cat:{listing['city_id']}:{listing['category_id'] or 0}"
            if listing["city_id"] else "menu"))
        photos = listing["photos"]
        nav_target = self._nav.pop(chat_id, None)
        if nav_target and photos and hasattr(self.api, "delete_message"):
            try:
                self.api.delete_message(chat_id, nav_target)
            except TelegramError:
                pass
        elif nav_target:
            self._nav[chat_id] = nav_target  # text card will edit in place
        try:
            if len(photos) >= 2:
                self.api.send_media_group(chat_id, photos, caption)
                self.send(chat_id, "Нажмите «Купить», чтобы открыть координаты:", rows)
            elif len(photos) == 1:
                self.send_photo_tracked(chat_id, photos[0], caption, rows)
            else:
                self.send(chat_id, caption, rows)
        except TelegramError:
            self.send(chat_id, caption, rows)


    def show_author_listings(self, chat_id: int, author_id: int, page: int = 0):
        listings = self.db.listings(
            author_id=author_id,
            visibility_scope=(self.shop_id if self.is_child else "main"))
        if not listings:
            return self.send(chat_id,
                             "🌱 У автора пока нет опубликованных мест.",
                             [self.back_row()])
        author = listings[0]
        name = "автора"
        rows, page, pages = self._page_rows(
            listings, page,
            lambda l: [(f"{category_emoji(l.get('category_slug'))} "
                        f"{'✅ ' if l.get('is_verified') else ''}"
                        f"{truncate(l['title'], 42)} — {self.price_label(l)}",
                        f"listing:{l['id']}")],
            lambda pg: f"author:{author_id}:{pg}")
        rows.append(self.back_row())
        rows.insert(0, [("✉️ Написать автору", f"write_author:{author_id}:0")])
        self.send(chat_id, f"👤 <b>Места автора</b> ({len(listings)}).\n"
                  "Связь с автором — только через бота.", rows)


    def write_author_row(self, listing: dict, user: dict) -> list:
        if listing["author_id"] == user["id"]:
            return []
        heart = "❤️ В избранном" if self.db.is_favorite(
            user["id"], listing["id"]) else "❤️ В избранное"
        rows = [[("✉️ Написать автору",
                  f"write_author:{listing['author_id']}:{listing['id']}"),
                 ("⚠️ Пожаловаться",
                  f"report:listing:{listing['id']}:{listing['author_id']}")],
                [(heart, f"favorite:{listing['id']}"),
                 ("👤 Подписаться на автора",
                  f"subscribe_author:{listing['author_id']}")]]
        if not listing.get("is_free"):
            rows.append([("💬 Предложить свою цену",
                          f"offer:{listing['id']}")])
        if listing.get("product_type") in ("physical", "service") \
                or listing.get("is_free"):
            hold = self.db.active_hold(listing["id"])
            if hold and hold["user_id"] != user["id"]:
                rows.append([("⏳ В резерве (48ч)", "menu")])
            elif not hold:
                rows.append([("⏳ Резерв на 48ч", f"hold:{listing['id']}")])
        for similar in self.db.similar_listings(listing, 3):
            rows.append([(truncate(
                f"🔁 {similar['title']} · {self.price_label(similar)}",
                64), f"listing:{similar['id']}")])
        return rows

    # ----------------------------------------------------- relay messages
    def show_messages(self, chat_id: int, user: dict):
        self.set_context(chat_id, "messages")
        conversations = self.db.conversations_of(user["id"])
        if not conversations:
            return self.send(
                chat_id,
                "💬 <b>Сообщения</b>\nПока пусто. Написать автору можно "
                "кнопкой в карточке — связь только через бота, username "
                "не раскрывается.",
                [self.back_row()])
        rows = []
        for conv in conversations[:10]:
            title = conv.get("listing_title") or "Диалог"
            rows.append([(truncate(
                f"💬 {truncate(title, 36)} · "
                f"{truncate(conv.get('last_text') or '', 24)}", 64),
                f"thread:{conv['id']}")])
        rows.append(self.back_row())
        self.send(chat_id, "💬 <b>Сообщения</b>\nДиалоги через бота, "
                  "без раскрытия username:", rows)

    def show_thread(self, chat_id: int, user: dict, conversation_id: int):
        conv = self.db.conversation(conversation_id)
        if not conv or user["id"] not in (conv["user_a_id"],
                                          conv["user_b_id"]):
            return self.send(chat_id, "Диалог не найден.", [self.back_row()])
        self.set_context(chat_id, f"thread:{conversation_id}")
        lines = [f"💬 <b>{esc(conv.get('listing_title') or 'Диалог')}</b>"]
        for message in self.db.relay_messages(conversation_id):
            who = "Вы" if message["sender_id"] == user["id"] else "Собеседник"
            lines.append(f"<b>{who}:</b> {esc(message['text'])}")
        if len(lines) == 1:
            lines.append("Сообщений пока нет — напишите первым.")
        other_id = (conv["user_b_id"] if user["id"] == conv["user_a_id"]
                    else conv["user_a_id"])
        rows = [[("✉️ Ответить", f"relay_reply:{conversation_id}")],
                [("⚠️ Пожаловаться",
                  f"report:conversation:{conversation_id}:{other_id}")],
                [("⛔ Заблокировать собеседника",
                  f"relay_block:{other_id}")],
                [("🔙 Сообщения", "messages"), ("🏠 Меню", "menu")]]
        self.send(chat_id, "\n".join(lines), rows)

    def start_relay(self, chat_id: int, user: dict, other_id: int,
                    listing_id: int = 0):
        if other_id == user["id"]:
            return self.send(chat_id, "🙂 Это вы сами.", [self.back_row()])
        other = self.db.one("SELECT * FROM users WHERE id = ?", (other_id,))
        if not other:
            return self.send(chat_id, "Автор не найден.", [self.back_row()])
        if self.db.is_blocked_between(user["id"], other_id):
            return self.send(chat_id, "⛔ Диалог заблокирован.",
                             [self.back_row()])
        conv = self.db.get_or_create_conversation(
            user["id"], other_id, listing_id or None)
        self.states[user["telegram_id"]] = {
            "step": "relay_text", "conversation_id": conv["id"]}
        self.send(chat_id,
                  "✉️ Напишите сообщение автору одним сообщением. Оно "
                  "придёт от бота, ваш username не раскроется. "
                  "«отмена» — назад.")

    def send_relay(self, chat_id: int, user: dict, conversation_id: int,
                   text: str):
        conv = self.db.conversation(conversation_id)
        if not conv or user["id"] not in (conv["user_a_id"],
                                          conv["user_b_id"]):
            return self.send(chat_id, "Диалог не найден.", [self.back_row()])
        other_id = (conv["user_b_id"] if user["id"] == conv["user_a_id"]
                    else conv["user_a_id"])
        if self.db.is_blocked_between(user["id"], other_id):
            return self.send(chat_id, "⛔ Диалог заблокирован.",
                             [self.back_row()])
        if self.rate_limited(user["telegram_id"], "relay",
                             limit=20, window=3600):
            return self.send(chat_id, "⏳ Лимит сообщений на час исчерпан "
                             "(анти-спам).", [self.back_row()])
        clean = redact_coordinates(text.strip()[:2000])
        if not clean:
            return self.send(chat_id, "Сообщение пустое.", [self.back_row()])
        self.db.add_relay_message(conversation_id, user["id"], clean)
        other_tg = (conv["user_b_telegram_id"]
                    if user["id"] == conv["user_a_id"]
                    else conv["user_a_telegram_id"])
        try:
            self.api.send_message(
                other_tg,
                f"💬 <b>Новое сообщение</b>"
                + (f" по «{esc(conv['listing_title'])}»"
                   if conv.get("listing_title") else "")
                + f":\n{esc(clean)}\n\nОтвет — кнопкой ниже, через бота.",
                inline_keyboard([
                    [("✉️ Ответить", f"relay_reply:{conversation_id}")],
                    [("💬 Все сообщения", "messages")],
                ]))
        except TelegramError:
            pass
        self.send(chat_id, "✉️ Отправлено через бота.",
                  [[("💬 Сообщения", "messages")], self.back_row()],
                  edit=False)

    # ------------------------------------- verification, reports, top
    def verified_badge(self, user_row: dict | None) -> str:
        if user_row and user_row.get("is_verified"):
            return "✅ Верифицированный продавец"
        return "⏳ Не верифицирован"

    def show_verification(self, chat_id: int, user: dict):
        self.set_context(chat_id, "verification")
        fresh = self.db.one("SELECT * FROM users WHERE id = ?",
                            (user["id"],)) or user
        pricing = promo_engine.verification_price(self.db, self.config)
        request = self.db.latest_verification_request(user["id"])
        lines = ["✅ <b>Верификация продавца</b>",
                 f"Ваш статус: {self.verified_badge(fresh)}"]
        if fresh.get("is_verified"):
            lines.append("Бейдж уже показывается в профиле и карточках.")
            return self.send(chat_id, "\n".join(lines), [self.back_row()])
        if pricing["price_stars"] == 0:
            lines.append(f"Сейчас бесплатно по акции"
                         + (f" (до {pricing['until']})" if pricing["until"]
                            else "") + ".")
        elif pricing["tier"] != "full":
            lines.append(
                f"Сейчас {pricing['price_stars']} ⭐ вместо "
                f"{pricing['full_price_stars']} ⭐ ({pricing['label']}"
                + (f", до {pricing['until']}" if pricing["until"] else "")
                + ").")
        else:
            lines.append(f"Цена: {pricing['price_stars']} ⭐.")
        lines.append(
            "Заявка: кто вы, соцсети, ссылки/описание документов. "
            "Паспорта и сканы в бот не загружайте — только ссылки и "
            "описание. Оплата не гарантирует одобрение; при отказе "
            "возврат по правилам площадки.")
        if request and request["status"] in ("pending_payment",
                                             "pending_review"):
            lines.append("⏳ Ваша заявка уже на рассмотрении/ожидает оплаты.")
        rows = [[("✅ Подать заявку", "verification_start")],
                self.back_row()]
        self.send(chat_id, "\n".join(lines), rows)

    def start_verification(self, chat_id: int, user: dict):
        fresh = self.db.one("SELECT * FROM users WHERE id = ?",
                            (user["id"],)) or user
        if fresh.get("is_verified"):
            return self.show_verification(chat_id, user)
        self.states[user["telegram_id"]] = {
            "step": "verification_about", "draft": {}}
        self.send(chat_id, "✅ <b>Заявка на верификацию</b>\n"
                  "1/3 Кто вы? Одним сообщением: имя/бренд, чем продаёте. "
                  "«отмена» — назад.")

    def finish_verification(self, chat_id: int, user: dict):
        state = self.states.pop(user["telegram_id"], {}) or {}
        draft = state.get("draft") or {}
        pricing = promo_engine.verification_price(self.db, self.config)
        request = self.db.create_verification_request(
            user["id"], draft.get("about", ""), draft.get("socials", ""),
            draft.get("docs_links", ""), pricing["price_stars"])
        if pricing["price_stars"] <= 0:
            self.send(chat_id,
                      "✅ Заявка отправлена на модерацию (бесплатно по "
                      "акции). Бейдж появится после одобрения.",
                      [self.back_row()], edit=False)
            self.notify_owner(f"✅ Новая заявка на верификацию "
                              f"№{request['id']} (бесплатно).")
            return
        payload = json.dumps({"kind": "verification",
                              "request_id": request["id"]})
        try:
            self.api.send_stars_invoice(
                chat_id, title="Верификация продавца",
                description=(f"{pricing['price_stars']} ⭐ "
                             f"({pricing['label']}). Оплата не гарантирует "
                             "одобрение; при отказе возврат по правилам."),
                payload=payload, amount_stars=pricing["price_stars"])
        except TelegramError as exc:
            self.send(chat_id, f"Не удалось создать счёт: {esc(exc)}",
                      [self.back_row()])

    def handle_verification_payment(self, chat_id: int, user: dict,
                                    payment: dict, payload: dict):
        try:
            request = self.db.verification_request(
                int(payload.get("request_id", 0)))
        except (ValueError, TypeError):
            request = None
        if not request or request["user_id"] != user["id"]:
            return self.send(chat_id, "Оплата верификации получена, но "
                             "заявка не найдена. Напишите в /paysupport.",
                             [self.back_row()])
        if int(payment.get("total_amount", 0)) != request["price_stars"] \
                or payment.get("currency") not in (None, "XTR"):
            return self.send(chat_id, "Сумма оплаты верификации не "
                             "совпадает. Напишите в /paysupport.",
                             [self.back_row()])
        charge_id = payment.get("telegram_payment_charge_id") or ""
        if not self.db.mark_verification_paid(request["id"], charge_id):
            return self.send(chat_id, "Эта заявка уже оплачена или закрыта.",
                             [self.back_row()])
        self.notify_owner(f"✅ Заявка на верификацию №{request['id']} "
                          f"оплачена ({request['price_stars']} ⭐).")
        self.send(chat_id, "⭐ Оплата получена. Заявка на модерации; "
                  "бейдж — после одобрения. Оплата не гарантирует "
                  "одобрение.", [self.back_row()], edit=False)

    def notify_owner(self, text: str):
        if self.config.owner_telegram_id:
            try:
                self.api.send_message(self.config.owner_telegram_id, text)
            except TelegramError:
                pass
        self.log(text)

    REPORT_CATEGORIES = {
        "fraud": ("🚨 Мошенничество", 0),
        "wrong": ("📍 Неверные координаты/описание", 1),
        "spam": ("📢 Спам", 2),
        "abuse": ("🤬 Оскорбления", 2),
        "other": ("❓ Другое", 3),
    }

    def start_report(self, chat_id: int, user: dict, target_type: str,
                     target_id: int, target_user_id: int = 0):
        rows = [[(label, f"report_cat:{target_type}:{target_id}:"
                          f"{target_user_id}:{slug}")]
                for slug, (label, _p) in self.REPORT_CATEGORIES.items()]
        rows.append(self.back_row())
        self.send(chat_id, "⚠️ <b>Пожаловаться</b>\nЧто случилось?", rows)

    def ask_report_text(self, chat_id: int, user: dict, target_type: str,
                        target_id: int, target_user_id: int, category: str):
        if category not in self.REPORT_CATEGORIES:
            category = "other"
        self.states[user["telegram_id"]] = {
            "step": "report_text", "target_type": target_type,
            "target_id": target_id, "target_user_id": target_user_id,
            "category": category}
        self.send(chat_id, "⚠️ Опишите проблему одним сообщением. "
                  "«отмена» — назад.")

    def finish_report(self, chat_id: int, user: dict, text: str):
        state = self.states.pop(user["telegram_id"], {}) or {}
        category = state.get("category") or "other"
        _label, priority = self.REPORT_CATEGORIES.get(
            category, self.REPORT_CATEGORIES["other"])
        target_user_id = state.get("target_user_id") or None
        report = self.db.create_report(
            user["id"], state.get("target_type") or "listing",
            state.get("target_id") or 0, target_user_id, category,
            priority, redact_coordinates(text.strip()[:2000]))
        if priority == 0:
            self.notify_owner(
                f"🚨 <b>Критичная жалоба №{report['id']}</b> "
                f"({esc(state.get('target_type') or '')} "
                f"#{state.get('target_id') or 0}): "
                f"{esc(report['text'][:300])}")
        self.send(chat_id, "⚠️ Жалоба отправлена модерации. Спасибо!",
                  [self.back_row()], edit=False)

    def show_top(self, chat_id: int, user: dict):
        self.set_context(chat_id, "top")
        rows = []
        lines = ["🔥 <b>Топ объявлений</b>",
                 "По продажам, рейтингу и просмотрам. Цвет кнопок "
                 "Telegram менять не даёт — бейджи эмодзи: 🔥 топ, "
                 "💎 продвинуто, ⭐ рейтинг."]
        now = now_iso()
        for index, listing in enumerate(
                self.db.top_listings(self.catalog_shop_id, 10), 1):
            promoted = bool(listing.get("promoted_until")
                            and listing["promoted_until"] > now)
            badge = "💎" if promoted else ("🔥" if index <= 3 else "⭐")
            verified = " ✅" if listing.get("author_verified") else ""
            lines.append(
                f"{index}. {badge} {esc(truncate(listing['title'], 44))}"
                f"{verified} — {self.price_label(listing)} · "
                f"продаж {listing['sales_count']} · "
                f"★{float(listing['avg_rating'] or 0):.1f} · "
                f"👀{listing['views_count']}")
            rows.append([(truncate(
                f"{badge} {listing['title']} · "
                f"{self.price_label(listing)}", 64),
                f"listing:{listing['id']}")])
        if not rows:
            lines.append("Пока пусто — станьте первым в топе.")
        rows.append([("💎 Продвинуть своё объявление", "promote_start")])
        rows.append(self.back_row())
        self.send(chat_id, "\n".join(lines), rows)

    def promotion_price(self) -> tuple[int, int]:
        try:
            price = int(self.db.get_setting(
                "promotion_price_stars", "500") or 500)
        except (TypeError, ValueError):
            price = 500
        try:
            days = int(self.db.get_setting("promotion_days", "7") or 7)
        except (TypeError, ValueError):
            days = 7
        return max(1, price), max(1, min(days, 365))

    def show_promote(self, chat_id: int, user: dict):
        price, days = self.promotion_price()
        mine = [l for l in self.db.listings(
            author_id=user["id"], status="approved",
            shop_id=self.catalog_shop_id)]
        if not mine:
            return self.send(chat_id, "💎 У вас нет опубликованных "
                             "объявлений для продвижения.",
                             [self.back_row()])
        rows = [[(truncate(f"💎 {l['title']}", 64),
                  f"promote:{l['id']}")] for l in mine[:10]]
        rows.append(self.back_row())
        self.send(chat_id, f"💎 <b>Продвижение в топ</b>\n"
                  f"{price} ⭐ за {days} дн. в начале раздела «🔥 Топ». "
                  "Выберите объявление:", rows)

    def start_promotion(self, chat_id: int, user: dict, listing_id: int):
        listing = self.db.listing(listing_id)
        if not listing or listing["author_id"] != user["id"] \
                or listing["status"] != "approved":
            return self.send(chat_id, "Объявление не найдено.",
                             [self.back_row()])
        price, days = self.promotion_price()
        payload = json.dumps({"kind": "promotion",
                              "listing_id": listing_id,
                              "amount_stars": price, "days": days})
        try:
            self.api.send_stars_invoice(
                chat_id, title="Продвижение в топ",
                description=f"«{truncate(listing['title'], 60)}» — {days} "
                            "дн. в начале раздела «Топ».",
                payload=payload, amount_stars=price)
        except TelegramError as exc:
            self.send(chat_id, f"Не удалось создать счёт: {esc(exc)}",
                      [self.back_row()])

    def handle_promotion_payment(self, chat_id: int, user: dict,
                                 payment: dict, payload: dict):
        try:
            listing = self.db.listing(int(payload.get("listing_id", 0)))
            amount = int(payload.get("amount_stars", 0))
            days = int(payload.get("days", 7))
        except (ValueError, TypeError):
            listing, amount, days = None, 0, 7
        if not listing or listing["author_id"] != user["id"]:
            return self.send(chat_id, "Оплата продвижения получена, но "
                             "объявление не найдено. /paysupport",
                             [self.back_row()])
        if int(payment.get("total_amount", 0)) != amount \
                or payment.get("currency") not in (None, "XTR"):
            return self.send(chat_id, "Сумма продвижения не совпадает. "
                             "/paysupport", [self.back_row()])
        until = (datetime.now(timezone.utc)
                 + timedelta(days=max(1, min(days, 365)))).isoformat()
        charge_id = payment.get("telegram_payment_charge_id") or ""
        if not self.db.mark_listing_promoted(listing["id"], until,
                                             charge_id):
            return self.send(chat_id, "Это продвижение уже оплачено.",
                             [self.back_row()])
        self.send(chat_id, f"💎 Готово: «{esc(listing['title'])}» в топе "
                  f"до {until[:10]}.",
                  [[("🔥 Топ", "top")], self.back_row()], edit=False)

    # ------------------------------------------------- fast seller path
    def start_quick(self, chat_id: int, user: dict, kind: str):
        """Fast path in a few taps: title -> photo -> where -> price ->
        delivery type -> preview -> moderation. Defaults everywhere,
        optional steps skippable."""
        if self.rate_limited(user["telegram_id"], "add",
                             limit=10, window=3600):
            return self.send(chat_id, "⏳ Лимит добавлений на час исчерпан.",
                             [self.back_row()])
        main_countries, _other = self.split_countries()
        country = main_countries[0] if main_countries else None
        slug = "goods" if kind == "seller" else "nature"
        category = self.db.one(
            "SELECT * FROM categories WHERE slug = ? AND shop_id IS NULL",
            (slug,)) or self.db.one(
            "SELECT * FROM categories WHERE shop_id IS NULL ORDER BY id")
        draft = {"quick_kind": kind, "photos": [],
                 "country_id": country["id"] if country else None,
                 "category_id": category["id"] if category else None,
                 "product_type": "physical" if kind == "seller"
                 else "digital",
                 "visibility": "main"}
        self.states[user["telegram_id"]] = {
            "step": "quick_title", "draft": draft}
        label = ("🛍 Я продаю физические товары" if kind == "seller"
                 else "🧭 Я автор мест")
        self.send(chat_id, f"{label}\nБыстрый путь, несколько тапов.\n"
                  "1/5 Что за товар? Название одним сообщением. "
                  "«отмена» — назад.")

    def quick_ask(self, chat_id: int, user: dict, step: str):
        state = self.states[user["telegram_id"]]
        state["step"] = step
        draft = state["draft"]
        if step == "quick_photo":
            return self.send(chat_id, "2/5 Фото товара — пришлите фото "
                             "или нажмите «Пропустить».",
                             [[("⏭ Пропустить", "quick_skip")],
                              [("❌ Отмена", "quick_cancel")]])
        if step == "quick_where":
            rows = [[("⏭ Пропустить", "quick_skip")],
                    [("❌ Отмена", "quick_cancel")]]
            self.send_location_request(
                chat_id,
                "3/5 Где товар? Поделитесь локацией кнопкой ниже или "
                "напишите город текстом. Покупатели увидят только район "
                "и примерное расстояние. ⚠️ Не делитесь домашним "
                "адресом, если не хотите показывать его район.")
            return self.send(chat_id, "Или пропустите:", rows)
        if step == "quick_price":
            return self.send(chat_id, "4/5 Цена? Число в Stars "
                             "(например 500) или «0» — отдам бесплатно.")
        if step == "quick_delivery":
            if draft.get("is_free"):
                draft["delivery"] = "pickup"
                return self.quick_preview(chat_id, user)
            rows = [
                [("🔐 Платят за текст (секрет после оплаты)",
                  "quick_delivery:secret_text")],
                [("🖼 Платят за картинку (скрытое фото после оплаты)",
                  "quick_delivery:secret_photo")],
                [("🤝 Обычная продажа: самовывоз/доставка",
                  "quick_delivery:pickup")],
                [("🔒 Эскроу с гарантией", "quick_delivery:escrow")],
                [("❌ Отмена", "quick_cancel")],
            ]
            return self.send(chat_id, "5/5 Как получить оплату/выдачу?",
                             rows)
        if step == "quick_secret":
            what = ("секретный текст (адрес, код, инструкции)"
                    if draft.get("delivery") == "secret_text"
                    else "скрытое фото")
            return self.send(chat_id, f"Пришлите {what}. Покупатель "
                             "увидит это только после оплаты. В превью "
                             "секрет не попадёт.")
        return self.quick_preview(chat_id, user)

    def quick_preview(self, chat_id: int, user: dict):
        state = self.states[user["telegram_id"]]
        state["step"] = "quick_preview"
        draft = state["draft"]
        delivery_labels = {
            "secret_text": "🔐 платят за секретный текст",
            "secret_photo": "🖼 платят за скрытую картинку",
            "pickup": "🤝 самовывоз/доставка, связь через бота",
            "escrow": "🔒 эскроу с гарантией",
        }
        price = ("🎁 бесплатно" if draft.get("is_free")
                 else f"{draft.get('price_stars') or 0} ⭐")
        lines = ["👀 <b>Предпросмотр</b>",
                 f"📦 {esc(draft.get('title') or '')}",
                 f"💰 {price}",
                 f"📍 {esc(draft.get('locality_name') or 'район не указан')}",
                 delivery_labels.get(draft.get("delivery") or "pickup",
                                     "🤝 самовывоз"),
                 "⏳ Публикация — после модерации."]
        rows = [[("✅ Опубликовать на модерацию", "quick_publish")],
                [("❌ Отмена", "quick_cancel")]]
        self.send(chat_id, "\n".join(lines), rows)

    def quick_publish(self, chat_id: int, user: dict):
        state = self.states.get(user["telegram_id"]) or {}
        draft = state.get("draft") or {}
        delivery = draft.get("delivery") or "pickup"
        if draft.get("is_free"):
            draft["product_type"] = "physical"
            draft["price_stars"] = 0
            category = self.db.one(
                "SELECT * FROM categories WHERE slug = 'free' "
                "AND shop_id IS NULL")
            if category:
                draft["category_id"] = category["id"]
        elif delivery in ("secret_text", "secret_photo"):
            # Paid secret delivery is a digital Stars product.
            draft["product_type"] = "digital"
            draft.setdefault("coordinates_text", "")
            if not draft.get("coordinates_text"):
                draft["coordinates_text"] = (
                    f"{draft['latitude']:.6f}, {draft['longitude']:.6f}"
                    if draft.get("latitude") is not None
                    else "секретная выдача после оплаты")
            draft["wants_secret"] = 1
        elif delivery == "escrow":
            draft["product_type"] = "service"
            draft["is_escrow"] = 1
            category = self.db.one(
                "SELECT * FROM categories WHERE slug = 'rent' "
                "AND shop_id IS NULL")
            if category:
                draft["category_id"] = category["id"]
        else:
            draft["product_type"] = "physical"
            draft["price_amount"] = str(draft.get("price_stars") or "")
            draft["price_currency"] = "Stars"
        draft.setdefault("description", draft.get("title") or "")
        draft.setdefault("district", draft.get("locality_name", ""))
        return self.finish_add_listing(chat_id, user, draft)

    # --------------------------- favorites, search, offers, holds
    def notify_user(self, telegram_id: int, text: str, rows=None) -> bool:
        """Anti-spam: per-user hourly cap + profile switch (checked in
        the DB queries that select recipients)."""
        if self.rate_limited(int(telegram_id), "notify",
                             limit=10, window=3600):
            return False
        try:
            self.api.send_message(
                int(telegram_id), text,
                inline_keyboard(rows) if rows else None)
            return True
        except TelegramError:
            return False

    def notify_new_listing(self, listing: dict):
        """Saved-search + author-subscription notifications."""
        if not listing or listing.get("status") != "approved":
            return
        text = (f"🔔 <b>Новое объявление</b>\n"
                f"{esc(truncate(listing['title'], 80))} — "
                f"{self.price_label(listing)}")
        rows = [[("👀 Открыть", f"listing:{listing['id']}")]]
        seen: set[int] = set()
        for match in self.db.saved_search_matches(listing):
            if match["telegram_id"] in seen:
                continue
            seen.add(match["telegram_id"])
            self.notify_user(match["telegram_id"],
                             text + "\nПо вашему сохранённому поиску.",
                             rows)
        for subscriber in self.db.subscribers_of(listing["author_id"]):
            if subscriber["telegram_id"] in seen:
                continue
            seen.add(subscriber["telegram_id"])
            self.notify_user(subscriber["telegram_id"],
                             text + "\nАвтор, на которого вы подписаны.",
                             rows)

    def notify_price_drop(self, listing: dict, old_price: int):
        if not listing or int(listing.get("price_stars") or 0) >= old_price:
            return
        for fan in self.db.favorite_users(listing["id"]):
            self.notify_user(
                fan["telegram_id"],
                f"❤️ <b>Цена снизилась</b>\n"
                f"{esc(truncate(listing['title'], 80))}: "
                f"{old_price} ⭐ → {listing['price_stars']} ⭐",
                [[("👀 Открыть", f"listing:{listing['id']}")]])

    def show_favorites(self, chat_id: int, user: dict):
        self.set_context(chat_id, "favorites")
        favorites = self.db.favorites_of(user["id"])
        rows = [[(truncate(f"❤️ {l['title']} · {self.price_label(l)}", 64),
                  f"listing:{l['id']}")] for l in favorites[:10]]
        rows.append(self.back_row())
        text = ("❤️ <b>Избранное</b>\n"
                + ("Пока пусто — сердечко на карточке добавит сюда. "
                   "О снижении цены сообщим."
                   if not favorites else
                   "О снижении цены сообщим уведомлением."))
        self.send(chat_id, text, rows)

    def show_saved_searches(self, chat_id: int, user: dict):
        self.set_context(chat_id, "saved_searches")
        searches = self.db.saved_searches_of(user["id"])
        lines = ["🔔 <b>Сохранённый поиск</b>",
                 "Сообщим, когда появится подходящее объявление."]
        rows = []
        for search in searches:
            label = " · ".join(filter(None, [
                search.get("city_name"), search.get("category_name"),
                search.get("keyword")])) or "всё новое"
            lines.append(f"• {esc(label)}")
            rows.append([(f"🗑 {truncate(label, 40)}",
                          f"saved_search_delete:{search['id']}")])
        rows.append([("➕ Сообщи, когда появится (ключевое слово)",
                      "saved_search_add")])
        rows.append(self.back_row())
        self.send(chat_id, "\n".join(lines), rows)

    def start_offer(self, chat_id: int, user: dict, listing_id: int):
        listing = self.db.listing(listing_id)
        if not listing or listing["status"] != "approved" \
                or listing["author_id"] == user["id"] \
                or listing.get("is_free"):
            return self.send(chat_id, "Торг недоступен для этого "
                             "объявления.", [self.back_row()])
        self.states[user["telegram_id"]] = {
            "step": "offer_amount", "listing_id": listing_id}
        self.send(chat_id, f"💬 <b>Предложить свою цену</b>\n"
                  f"«{esc(truncate(listing['title'], 60))}» сейчас "
                  f"{self.price_label(listing)}. Ваша цена в Stars "
                  "числом? «отмена» — назад.")

    def finish_offer(self, chat_id: int, user: dict, listing_id: int,
                     amount: int):
        listing = self.db.listing(listing_id)
        if not listing or amount <= 0:
            return self.send(chat_id, "Цена должна быть больше нуля.",
                             [self.back_row()])
        if self.rate_limited(user["telegram_id"], "offer",
                             limit=10, window=3600):
            return self.send(chat_id, "⏳ Лимит предложений на час "
                             "исчерпан.", [self.back_row()])
        offer = self.db.create_offer(listing_id, user["id"], amount)
        seller = self.db.one(
            "SELECT telegram_id, notify_enabled FROM users WHERE id = ?",
            (listing["author_id"],))
        if seller:
            self.notify_user(
                seller["telegram_id"],
                f"💬 <b>Предложение цены</b>\n"
                f"«{esc(truncate(listing['title'], 60))}»: покупатель "
                f"предлагает {amount} ⭐ (сейчас "
                f"{self.price_label(listing)}). Срок — 48 часов.",
                [[("✅ Принять", f"offer_accept:{offer['id']}"),
                  ("❌ Отклонить", f"offer_reject:{offer['id']}")],
                 [("↩️ Контрпредложение",
                   f"offer_counter:{offer['id']}")]])
        self.send(chat_id, f"💬 Предложение {amount} ⭐ отправлено "
                  "продавцу. Ответ придёт уведомлением.",
                  [self.back_row()], edit=False)

    def accept_offer(self, chat_id: int, user: dict, offer_id: int,
                     counter: bool = False):
        offer = self.db.offer(offer_id)
        if not offer:
            return self.send(chat_id, "Предложение не найдено.",
                             [self.back_row()])
        is_seller = offer["author_id"] == user["id"]
        is_buyer = offer["buyer_id"] == user["id"]
        if counter and not is_buyer:
            return self.send(chat_id, "Контрпредложение принимает "
                             "покупатель.", [self.back_row()])
        if not counter and not is_seller:
            return self.send(chat_id, "Принимает только продавец.",
                             [self.back_row()])
        amount = offer["counter_stars"] if counter \
            else offer["amount_stars"]
        listing = self.db.listing(offer["listing_id"])
        if not listing or listing["status"] != "approved":
            return self.send(chat_id, "Объявление недоступно.",
                             [self.back_row()])
        try:
            order = self.db.create_order(
                buyer_id=offer["buyer_id"], listing_id=listing["id"],
                amount_stars=int(amount), ttl_minutes=48 * 60,
                shop_id=listing.get("shop_id"),
                list_price_stars=int(listing["price_stars"]))
        except (ValueError, TypeError):
            return self.send(chat_id, "Не удалось создать заказ по "
                             "принятой цене.", [self.back_row()])
        decided = self.db.decide_offer(
            offer_id, "accepted", counter_stars=offer["counter_stars"],
            order_id=order["id"])
        if not decided:
            return self.send(chat_id, "Предложение уже закрыто или "
                             "истекло.", [self.back_row()])
        payload = json.dumps({"order_id": order["id"],
                              "listing_id": listing["id"]})
        try:
            self.api.send_stars_invoice(
                offer["buyer_telegram_id"],
                title=truncate(listing["title"], 32) or "Сделка",
                description=f"Принятая цена {amount} ⭐. Счёт действует "
                            "48 часов.",
                payload=payload, amount_stars=int(amount))
        except TelegramError:
            self.notify_user(
                offer["buyer_telegram_id"],
                f"✅ Цена {amount} ⭐ принята, но счёт не создался — "
                "откройте карточку и нажмите «Купить».",
                [[("👀 Карточка", f"listing:{listing['id']}")]])
        self.send(chat_id, f"✅ Цена {amount} ⭐ принята, покупателю "
                  "отправлен персональный счёт на 48 часов.",
                  [self.back_row()], edit=False)

    def claim_free(self, chat_id: int, user: dict, listing_id: int):
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing):
            return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
        claim, error = self.db.create_free_claim(listing_id, user["id"])
        if error:
            return self.send(chat_id, f"🎁 {error}", [self.back_row()])
        seller = self.db.one("SELECT * FROM users WHERE id = ?",
                             (listing["author_id"],))
        if seller and seller.get("telegram_id"):
            try:
                self.api.send_message(
                    seller["telegram_id"],
                    f"🎁 <b>Хотят забрать:</b> «{esc(listing['title'])}»\n"
                    "Личные контакты не показываем — ответьте через бота "
                    "и договоритесь о месте/времени. Точный домашний адрес "
                    "лучше не отправлять, встретьтесь в публичном месте.",
                    inline_keyboard([
                        [("💬 Ответить через бота",
                          f"claim_reply:{claim['id']}")],
                        [("✅ Отметить «забрано»",
                          f"claim_taken:{listing['id']}")],
                    ]))
            except TelegramError:
                pass
        self.send(chat_id,
                  "🎁 <b>Заявка отправлена продавцу через бота.</b>\n"
                  "Он ответит здесь же. Точный адрес самовывоза — только "
                  "после договорённости.",
                  [[("📍 Что рядом со мной", "nearby")], self.back_row()],
                  edit=False)

    def mark_taken(self, chat_id: int, user: dict, listing_id: int):
        if self.db.mark_listing_taken(listing_id, user["id"]):
            self.send(chat_id,
                      "✅ Отмечено «забрано» — объявление убрано из "
                      "каталога и поиска рядом. Спасибо! 🎁",
                      [self.back_row()], edit=False)
        else:
            self.send(chat_id, "Не удалось отметить: объявление не ваше "
                      "или уже забрано.", [self.back_row()])

    # ------------------------------------------------------------ escrow
    def escrow_release_hours(self) -> float:
        try:
            return min(720.0, max(0.0, float(self.setting(
                "escrow_release_hours", "24"))))
        except ValueError:
            return 24.0

    def escrow_auto_confirm_hours(self) -> float:
        try:
            return min(2160.0, max(0.0, float(self.setting(
                "escrow_auto_confirm_hours", "72"))))
        except ValueError:
            return 72.0

    def deliver_secret(self, chat_id: int, listing: dict,
                       deal: dict | None = None) -> bool:
        """Secret delivery: photo first, then the hidden text (address,
        lock code, instructions). Never logged, never in previews."""
        secret = (listing.get("secret_text") or "").strip()
        photo = (listing.get("secret_photo") or "").strip()
        if not secret and not photo:
            return False
        if deal is not None:
            if deal.get("secret_delivered"):
                return False
            self.db.escrow_transition(
                deal["id"],
                from_statuses=("held", "delivered", "confirmed",
                               "disputed", "released", "split"),
                to_status=deal["status"],
                fields={"secret_delivered": 1})
        self._nav.pop(chat_id, None)  # secret message must stay
        if photo:
            try:
                self.send_photo_tracked(
                    chat_id, photo,
                    "🔐 <b>Секретная выдача</b> — фото от продавца",
                    protected=True)
            except TelegramError:
                pass
        if secret:
            self.send(chat_id,
                      "🔐 <b>Секретная выдача</b>\n"
                      f"{esc(secret)}\n\n"
                      "🤫 Не пересылайте адрес и код посторонним.",
                      edit=False)
        return True

    def start_escrow_buy(self, chat_id: int, user: dict, listing_id: int):
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing) \
                or listing["status"] != "approved" \
                or not listing.get("is_escrow"):
            return self.send(chat_id, "Сделка с гарантией недоступна.",
                             [self.back_row()])
        if listing["author_id"] == user["id"]:
            return self.send(chat_id, "🙂 Это ваше собственное объявление.",
                             [self.back_row()])
        if self.rate_limited(user["telegram_id"], "buy", limit=10, window=300):
            return self.send(chat_id, "⏳ Слишком много попыток. "
                             "Подождите несколько минут.", [self.back_row()])
        amount = int(listing["price_stars"])
        if self.is_child:
            commission, seller_amount = 0, amount
        else:
            commission, seller_amount = split_payment(
                amount, self.commission_fixed(), self.commission_percent())
        deal = self.db.create_escrow_deal(
            listing=listing, buyer_id=user["id"], amount_stars=amount,
            commission=commission, seller_amount=seller_amount)
        payload = json.dumps({"kind": "escrow", "deal_id": deal["id"],
                              "listing_id": listing_id})
        self._nav.pop(chat_id, None)
        try:
            self.api.send_stars_invoice(
                chat_id,
                title=truncate(listing["title"], 32) or "Сделка с гарантией",
                description=(f"🔒 Эскроу: {amount} ⭐ заморозятся на счёте "
                             "площадки и уйдут продавцу после подтверждения."),
                payload=payload, amount_stars=amount)
        except TelegramError as exc:
            self.send(chat_id, f"Не удалось создать счёт: {esc(exc)}",
                      [self.back_row()])

    def _escrow_payload(self, payload: dict) -> dict | None:
        if payload.get("kind") != "escrow":
            return None
        try:
            return self.db.escrow_deal(int(payload.get("deal_id", 0)))
        except (TypeError, ValueError):
            return None

    def escrow_rows(self, deal: dict, user_id: int) -> list:
        rows = []
        if deal["seller_id"] == user_id and deal["status"] == "held":
            rows.append([("🔑 Передал ключи/товар",
                          f"escrow_delivered:{deal['id']}")])
        if deal["buyer_id"] == user_id and deal["status"] in (
                "held", "delivered"):
            rows.append([("✅ Получил, всё ок",
                          f"escrow_confirm:{deal['id']}")])
        if deal["status"] in ("held", "delivered", "confirmed"):
            rows.append([("⚠️ Проблема / спор",
                          f"escrow_dispute:{deal['id']}")])
        other_id = (deal["seller_id"] if deal["buyer_id"] == user_id
                    else deal["buyer_id"])
        rows.append([("⚠️ Пожаловаться",
                      f"report:escrow:{deal['id']}:{other_id}")])
        rows.append(self.back_row())
        return rows

    def handle_escrow_payment(self, chat_id: int, user: dict,
                              payment: dict, payload: dict):
        deal = self._escrow_payload(payload)
        if not deal:
            return self.send(chat_id, "Оплата получена, но сделка не "
                             "найдена. Напишите в /paysupport.",
                             [self.back_row()])
        amount = int(payment.get("total_amount") or 0)
        if deal["buyer_id"] != user["id"] or amount != deal["amount_stars"] \
                or payment.get("currency") not in (None, "XTR"):
            self.log(f"⚠️ Оплата эскроу №{deal['id']} не совпала — "
                     "ручная проверка/возврат")
            return self.send(chat_id, "Оплата получена, но данные не "
                             "совпали. Напишите в /paysupport.",
                             [self.back_row()])
        charge_id = payment.get("telegram_payment_charge_id") \
            or f"escrow:{deal['id']}"
        deal, newly = self.db.mark_escrow_paid(deal["id"], charge_id)
        if not newly:
            return  # redelivered update
        listing = self.db.listing(deal["listing_id"]) or {}
        self.log(f"🔒 Эскроу №{deal['id']}: {amount} ⭐ на холде "
                 f"(«{esc(deal['listing_title'])}»)")
        try:
            self.api.send_message(
                deal["seller_telegram_id"],
                f"🔒 <b>Оплачено, деньги на холде</b>\n"
                f"«{esc(deal['listing_title'])}» — {amount} ⭐ заморожены "
                f"на счёте площадки. Вам уйдёт "
                f"{deal['seller_amount_stars']} ⭐ после подтверждения "
                "покупателя (комиссия площадки "
                f"{deal['commission_stars']} ⭐).\n"
                "Передайте ключи/товар и нажмите кнопку ниже.",
                inline_keyboard(self.escrow_rows(deal, deal["seller_id"])))
        except TelegramError:
            pass
        self.send(
            chat_id,
            f"🔒 <b>Оплачено: {amount} ⭐ на холде площадки.</b>\n"
            "Stars физически на балансе бота, холд — внутренний учёт: "
            "продавец получит деньги только после вашего подтверждения "
            "«Получил, всё ок»"
            + (f" (+{self.escrow_release_hours():g} ч на проверку)"
               if self.escrow_release_hours() else "")
            + ". Если что-то не так — кнопка «⚠️ Проблема».",
            self.escrow_rows(deal, user["id"]), edit=False)
        if (listing.get("secret_release") or "on_payment") == "on_payment":
            self.deliver_secret(chat_id, listing, deal)

    def escrow_delivered(self, chat_id: int, user: dict, deal_id: int):
        deal = self.db.escrow_deal(deal_id)
        if not deal or deal["seller_id"] != user["id"]:
            return self.send(chat_id, "Сделка не найдена.", [self.back_row()])
        if not self.db.escrow_transition(
                deal_id, from_statuses=("held",), to_status="delivered",
                fields={"delivered_at": datetime.now(timezone.utc)
                        .isoformat(timespec="seconds")}):
            return self.send(chat_id, "Этап уже пройден или сделка в споре.",
                             [self.back_row()])
        deal = self.db.escrow_deal(deal_id)
        try:
            self.api.send_message(
                deal["buyer_telegram_id"],
                f"🔑 Продавец отметил передачу по сделке №{deal_id} "
                f"(«{esc(deal['listing_title'])}»).\n"
                "Проверьте всё и нажмите «✅ Получил, всё ок» — или "
                "«⚠️ Проблема», если что-то не так.",
                inline_keyboard(self.escrow_rows(deal, deal["buyer_id"])))
        except TelegramError:
            pass
        self.send(chat_id, "🔑 Отмечено: передано. Ждём подтверждения "
                  "покупателя.", self.escrow_rows(deal, user["id"]))

    def escrow_confirm(self, chat_id: int, user: dict, deal_id: int):
        deal = self.db.escrow_deal(deal_id)
        if not deal or deal["buyer_id"] != user["id"]:
            return self.send(chat_id, "Сделка не найдена.", [self.back_row()])
        hours = self.escrow_release_hours()
        now = datetime.now(timezone.utc)
        release_at = (now + timedelta(hours=hours)).isoformat(
            timespec="seconds")
        if not self.db.escrow_transition(
                deal_id, from_statuses=("held", "delivered"),
                to_status="confirmed",
                fields={"confirmed_at": now.isoformat(timespec="seconds"),
                        "release_at": release_at}):
            return self.send(chat_id, "Сделка уже подтверждена или в споре.",
                             [self.back_row()])
        deal = self.db.escrow_deal(deal_id)
        listing = self.db.listing(deal["listing_id"]) or {}
        if (listing.get("secret_release") or "on_payment") == "on_confirm":
            self.deliver_secret(chat_id, listing, deal)
        if hours <= 0:
            return self.release_escrow_deal(deal, reason="подтверждение "
                                            "покупателя")
        self.send(chat_id,
                  f"✅ Подтверждено. Деньги отпустим продавцу через "
                  f"{hours:g} ч, если не будет спора (например, после "
                  "уборки/проверки). Кнопка «⚠️ Проблема» ещё доступна.",
                  self.escrow_rows(deal, user["id"]), edit=False)
        try:
            self.api.send_message(
                deal["seller_telegram_id"],
                f"✅ Покупатель подтвердил сделку №{deal_id}. "
                f"{deal['seller_amount_stars']} ⭐ уйдут на ваш баланс "
                f"через {hours:g} ч, если не будет спора.")
        except TelegramError:
            pass

    def escrow_dispute(self, chat_id: int, user: dict, deal_id: int):
        deal = self.db.escrow_deal(deal_id)
        if not deal or user["id"] not in (deal["buyer_id"], deal["seller_id"]):
            return self.send(chat_id, "Сделка не найдена.", [self.back_row()])
        self.states[user["telegram_id"]] = {
            "step": "escrow_dispute_text", "deal_id": deal_id}
        self.send(chat_id,
                  "⚠️ <b>Спор по сделке</b>\nДеньги останутся заморожены, "
                  "админ решит: вернуть покупателю, отдать продавцу или "
                  "разделить. Опишите проблему одним сообщением:")

    def release_escrow_deal(self, deal: dict, reason: str = "") -> bool:
        deal, done = self.db.release_escrow(deal["id"])
        if not done:
            return False
        listing = self.db.listing(deal["listing_id"]) or {}
        if (listing.get("secret_release") or "on_payment") == "on_confirm" \
                and not deal.get("secret_delivered"):
            self.deliver_secret(deal["buyer_telegram_id"], listing, deal)
        for tg_id, text in (
                (deal["seller_telegram_id"],
                 f"🔓 <b>Эскроу №{deal['id']} освобождён</b> ({reason}).\n"
                 f"+{deal['seller_amount_stars']} ⭐ на ваш внутренний "
                 "баланс. Вывод — по обычным правилам площадки."),
                (deal["buyer_telegram_id"],
                 f"🔓 Сделка №{deal['id']} завершена ({reason}), деньги "
                 "переданы продавцу. Спасибо!")):
            try:
                self.api.send_message(tg_id, text)
            except TelegramError:
                pass
        self.log(f"🔓 Эскроу №{deal['id']} освобождён ({reason})")
        return True

    def sweep_escrow(self) -> int:
        released = 0
        for deal in self.db.due_escrow_releases(
                auto_confirm_hours=self.escrow_auto_confirm_hours()):
            reason = ("срок после подтверждения истёк"
                      if deal["status"] == "confirmed"
                      else "покупатель не подтвердил в срок — авто-освобождение")
            if self.release_escrow_deal(deal, reason=reason):
                released += 1
        return released

    def start_buy(self, chat_id: int, user: dict, listing_id: int):
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing) or listing["status"] != "approved":
            return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
        if listing.get("is_free"):
            return self.send(chat_id,
                             "🎁 Это бесплатно — нажмите «Забрать» в карточке, "
                             "оплата не нужна.", [self.back_row()])
        if listing.get("is_escrow"):
            return self.start_escrow_buy(chat_id, user, listing_id)
        if not is_digital_listing(listing):
            return self.send(chat_id,
                             "📦 Это физический товар/услуга: оплата криптой "
                             "кнопками BTC/USDT/TON в карточке (если владелец "
                             "включил Crypto Pay). Stars здесь не применяются.",
                             [self.back_row()])
        if listing["author_id"] == user["id"]:
            return self.send(chat_id,
                             "🙂 Это ваше собственное место — покупать его не нужно, "
                             "координаты и так ваши.",
                             [self.back_row()])
        if self.rate_limited(user["telegram_id"], "buy", limit=10, window=300):
            return self.send(chat_id, "⏳ Слишком много попыток покупки. "
                             "Подождите несколько минут.", [self.back_row()])
        coupon = self.db.best_active_coupon(user["id"])
        pricing = promo_engine.price_with_discounts(
            self.db, self.config, listing["price_stars"],
            coupon["discount_percent"] if coupon else 0,
            main_marketplace=not self.is_child)
        amount = pricing["final_price"]
        promo_code, user_promo_id = "", None
        if coupon:
            promo_code, user_promo_id = coupon["code"], coupon["user_promo_id"]
        try:
            order = self.db.create_order(
                buyer_id=user["id"], listing_id=listing_id, amount_stars=amount,
                ttl_minutes=self.ttl(), shop_id=listing.get("shop_id"),
                promo_code=promo_code, user_promo_id=user_promo_id,
                list_price_stars=pricing["list_price"],
                global_discount_percent=pricing["global_percent"],
                discount_funded_by=pricing["funded_by"],
            )
        except ValueError:
            return self.send(chat_id, "⚠️ Не удалось создать заказ (купон мог "
                             "истечь или уже удерживаться другим заказом). "
                             "Откройте карточку ещё раз.", [self.back_row()])
        payload = json.dumps({"order_id": order["id"], "listing_id": listing_id})
        self._nav.pop(chat_id, None)  # keep the card, invoice is separate
        try:
            self.api.send_stars_invoice(
                chat_id,
                title=listing["title"].replace("TEST: ", "")[:32] or "Карточка места",
                description=(f"Координаты места. Резервация №{order['id']} действует "
                             f"{self.ttl()} минут."),
                payload=payload,
                amount_stars=amount,
            )
        except TelegramError as exc:
            self.send(chat_id, f"Не удалось создать счёт: {esc(exc)}", [self.back_row()])


    def start_expedite(self, chat_id: int, user: dict, listing_id: int):
        """Optional paid expedited moderation (Stars invoice)."""
        listing = self.db.listing(listing_id)
        if not listing or listing["author_id"] != user["id"]:
            return self.send(chat_id, "Объявление не найдено или не ваше.",
                             [self.back_row()])
        if listing["status"] != "pending":
            return self.send(chat_id, "Объявление уже не на модерации.",
                             [self.back_row()])
        if listing.get("expedited_at"):
            return self.send(chat_id, "🚨 Ускоренная модерация уже оплачена — "
                             "объявление в начале очереди.", [self.back_row()])
        if not self.expedited_enabled():
            return self.send(chat_id, "Ускоренная модерация сейчас выключена "
                             "владельцем площадки.", [self.back_row()])
        price = self.expedited_price()
        payment = self.db.create_moderation_payment(listing_id, user["id"], price)
        if payment["status"] == "paid":
            return self.send(chat_id, "🚨 Ускоренная модерация уже оплачена.",
                             [self.back_row()])
        payload = json.dumps({"kind": "expedited_moderation",
                              "payment_id": payment["id"],
                              "listing_id": listing_id})
        self._nav.pop(chat_id, None)
        try:
            self.api.send_stars_invoice(
                chat_id, title="Ускоренная модерация",
                description=(f"Экстренная проверка объявления №{listing_id}. "
                             "Оплата не гарантирует одобрение."),
                payload=payload, amount_stars=price)
        except TelegramError as exc:
            self.send(chat_id, f"Не удалось создать счёт: {esc(exc)}",
                      [self.back_row()])

    def _expedited_payload(self, payload: dict) -> dict | None:
        if payload.get("kind") != "expedited_moderation":
            return None
        try:
            return self.db.moderation_payment(int(payload.get("payment_id", 0)))
        except (TypeError, ValueError):
            return None

    def handle_expedited_payment(self, chat_id: int, user: dict,
                                 payment: dict, payload: dict):
        record = self._expedited_payload(payload)
        if not record:
            return self.send(chat_id, "Оплата получена, но платёж модерации "
                             "не найден. Напишите в /paysupport.",
                             [self.back_row()])
        amount = int(payment.get("total_amount") or 0)
        if record["seller_id"] != user["id"] or amount != record["amount_stars"] \
                or payment.get("currency") not in (None, "XTR"):
            self.log(f"⚠️ Оплата ускоренной модерации №{record['id']} "
                     "не совпала — ручная проверка/возврат")
            return self.send(chat_id, "Оплата получена, но данные не совпали. "
                             "Напишите в /paysupport.", [self.back_row()])
        charge_id = payment.get("telegram_payment_charge_id") \
            or f"moderation:{record['id']}"
        record, newly = self.db.mark_moderation_payment_paid(
            record["id"], charge_id)
        if not newly:
            return  # redelivered update; already queued + notified
        listing = self.db.listing(record["listing_id"])
        title = listing["title"] if listing else str(record["listing_id"])
        alert = (f"🚨 <b>Оплачена ускоренная модерация</b>\n"
                 f"Объявление №{record['listing_id']}: «{esc(title)}»\n"
                 f"Оплачено: {record['amount_stars']} ⭐. Объявление поднято "
                 "в начало очереди модерации в админке.")
        notified = False
        if self.config.owner_telegram_id:
            try:
                self.api.send_message(self.config.owner_telegram_id, alert)
                notified = True
            except TelegramError:
                pass
        self.log(alert + ("" if notified else
                          "\n(OWNER_TELEGRAM_ID не задан — флаг только в админке)"))
        self.send(chat_id,
                  "🚨 <b>Ускоренная модерация оплачена.</b> Объявление поднято "
                  "в начало очереди, администратор получил экстренное "
                  "уведомление. Оплата не гарантирует одобрение — решение "
                  "по правилам площадки.", [self.back_row()], edit=False)

    def crypto_buy(self, chat_id: int, user: dict, listing_id: int, asset: str):
        """Crypto Pay invoice for a PHYSICAL listing only. Digital
        listings are refused here regardless of any setting."""
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing) or listing["status"] != "approved":
            return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
        if listing.get("is_free"):
            return self.send(chat_id,
                             "🎁 Это бесплатно — нажмите «Забрать» в карточке.",
                             [self.back_row()])
        if is_digital_listing(listing):
            return self.send(chat_id,
                             "⭐ Цифровые карточки оплачиваются только "
                             "Telegram Stars (правила Telegram).",
                             [self.back_row()])
        if listing["author_id"] == user["id"]:
            return self.send(chat_id, "🙂 Это ваше собственное объявление.",
                             [self.back_row()])
        amount = listing.get("price_amount") or ""
        if not amount:
            return self.send(chat_id, "⚠️ У объявления не задана цена "
                             "физического товара.", [self.back_row()])
        order_id = self.db.execute(
            "INSERT INTO crypto_orders (buyer_id, listing_id, amount, fiat, "
            "asset, created_at) VALUES (?,?,?,?,?,datetime('now'))",
            (user["id"], listing_id, amount,
             listing.get("price_currency") or "USD", asset))
        try:
            provider = provider_for(
                PaymentRequest(amount=amount,
                               currency=listing.get("price_currency") or "USD",
                               description=listing["title"],
                               payload=f"crypto_order:{order_id}",
                               digital=False, asset=asset),
                name="crypto_pay", crypto_token=self.config.crypto_pay_token,
                crypto_testnet=self.config.crypto_pay_testnet,
                sells_physical=sells_physical(self.db))
            invoice = provider.create_invoice(PaymentRequest(
                amount=amount, currency=listing.get("price_currency") or "USD",
                description=listing["title"],
                payload=f"crypto_order:{order_id}", digital=False, asset=asset))
        except PaymentProviderDisabled as exc:
            self.db.execute(
                "UPDATE crypto_orders SET status = 'expired' WHERE id = ?",
                (order_id,))
            return self.send(chat_id, f"⚠️ Крипто-оплата недоступна: {esc(exc)}",
                             [self.back_row()])
        pay_url = invoice.get("bot_invoice_url") or invoice.get("pay_url") or ""
        self.db.execute(
            "UPDATE crypto_orders SET invoice_id = ?, pay_url = ? WHERE id = ?",
            (invoice.get("invoice_id"), pay_url, order_id))
        rows = []
        if pay_url:
            rows.append([("💳 Открыть счёт CryptoBot", pay_url)])
        rows.append([("✅ Я оплатил — проверить", f"cryptocheck:{order_id}")])
        rows.append(self.back_row())
        self.send(chat_id,
                  f"₿ <b>Счёт CryptoBot</b>: {esc(amount)} "
                  f"{esc(listing.get('price_currency') or 'USD')} "
                  f"в {esc(asset)}\nОплатите по ссылке, затем нажмите "
                  f"«Я оплатил — проверить».", rows)

    def crypto_check(self, chat_id: int, user: dict, order_id: int):
        order = self.db.one("SELECT * FROM crypto_orders WHERE id = ?",
                            (order_id,))
        if not order or order["buyer_id"] != user["id"]:
            return self.send(chat_id, "Заказ не найден.", [self.back_row()])
        if order["status"] == "paid":
            return self.send(chat_id, "✅ Заказ уже оплачен.", [self.back_row()])
        try:
            provider = provider_for(
                PaymentRequest(amount=order["amount"], currency=order["fiat"],
                               description="", payload="", digital=False,
                               asset=order["asset"]),
                name="crypto_pay", crypto_token=self.config.crypto_pay_token,
                crypto_testnet=self.config.crypto_pay_testnet,
                sells_physical=sells_physical(self.db))
            invoice = provider.get_invoice(order["invoice_id"])
        except PaymentProviderDisabled as exc:
            return self.send(chat_id, f"⚠️ Проверка недоступна: {esc(exc)}",
                             [self.back_row()])
        if invoice and invoice.get("status") == "paid":
            with self.db.transaction():
                with self.db._lock:
                    cur = self.db.conn.execute(
                        "UPDATE crypto_orders SET status = 'paid', "
                        "paid_at = datetime('now') WHERE id = ? "
                        "AND status = 'pending'", (order_id,))
            if cur.rowcount:
                listing = self.db.listing(order["listing_id"])
                author = self.db.one("SELECT telegram_id FROM users WHERE id = ?",
                                     (listing["author_id"],)) if listing else None
                if author and author["telegram_id"] > 0:
                    try:
                        self.api.send_message(
                            author["telegram_id"],
                            f"💰 Оплачен физический товар/услуга "
                            f"«{esc(listing['title'])}» через CryptoBot "
                            f"({esc(order['amount'])} {esc(order['fiat'])} "
                            f"в {esc(order['asset'])}). Свяжитесь с "
                            f"покупателем для передачи/оказания.")
                    except TelegramError:
                        pass
            return self.send(chat_id, "✅ Оплата подтверждена! Продавец "
                             "получил уведомление.", [self.back_row()])
        return self.send(chat_id, "⏳ Оплата пока не видна. Подождите минуту "
                         "и проверьте снова.",
                         [[("✅ Проверить снова", f"cryptocheck:{order_id}")],
                          self.back_row()])

    def handle_pre_checkout(self, query: dict):
        """Validate the payment BEFORE Telegram charges the buyer: order
        exists, is pending and unexpired, belongs to this buyer, amount and
        currency match exactly. Anything else is refused."""
        def refuse(message):
            self.api.answer_pre_checkout(query["id"], ok=False,
                                         error_message=message)
        try:
            payload = json.loads(query.get("invoice_payload") or "{}")
        except (ValueError, TypeError):
            payload = {}
        if payload.get("kind") == "expedited_moderation":
            record = self._expedited_payload(payload)
            payer_id = (query.get("from") or {}).get("id")
            if not record or record["status"] != "pending":
                return refuse("Платёж ускоренной модерации уже закрыт.")
            if payer_id != record["seller_telegram_id"]:
                return refuse("Этот счёт выставлен другому продавцу.")
            if query.get("currency") not in (None, "XTR") or \
                    int(query.get("total_amount", 0)) != record["amount_stars"]:
                return refuse("Сумма счёта не совпадает.")
            if record["listing_status"] != "pending":
                return refuse("Объявление уже не на модерации.")
            return self.api.answer_pre_checkout(query["id"], ok=True)
        if payload.get("kind") == "verification":
            try:
                request = self.db.verification_request(
                    int(payload.get("request_id", 0)))
            except (ValueError, TypeError):
                request = None
            payer_id = (query.get("from") or {}).get("id")
            if not request or request["status"] != "pending_payment":
                return refuse("Заявка на верификацию уже закрыта.")
            if payer_id != request["user_telegram_id"]:
                return refuse("Этот счёт выставлен другому пользователю.")
            if query.get("currency") not in (None, "XTR") or \
                    int(query.get("total_amount", 0)) != request["price_stars"]:
                return refuse("Сумма счёта не совпадает.")
            return self.api.answer_pre_checkout(query["id"], ok=True)
        if payload.get("kind") == "promotion":
            try:
                listing = self.db.listing(int(payload.get("listing_id", 0)))
                amount = int(payload.get("amount_stars", 0))
            except (ValueError, TypeError):
                listing, amount = None, 0
            payer_id = (query.get("from") or {}).get("id")
            if not listing or listing["status"] != "approved":
                return refuse("Объявление недоступно для продвижения.")
            author = self.db.one("SELECT telegram_id FROM users WHERE id = ?",
                                 (listing["author_id"],))
            if not author or payer_id != author["telegram_id"]:
                return refuse("Продвигать может только владелец объявления.")
            if query.get("currency") not in (None, "XTR") or \
                    int(query.get("total_amount", 0)) != amount or amount <= 0:
                return refuse("Сумма счёта не совпадает.")
            return self.api.answer_pre_checkout(query["id"], ok=True)
        if payload.get("kind") == "escrow":
            deal = self._escrow_payload(payload)
            payer_id = (query.get("from") or {}).get("id")
            if not deal or deal["status"] != "pending_payment":
                return refuse("Сделка с гарантией уже закрыта.")
            if payer_id != deal["buyer_telegram_id"]:
                return refuse("Этот счёт выставлен другому покупателю.")
            if query.get("currency") not in (None, "XTR") or \
                    int(query.get("total_amount", 0)) != deal["amount_stars"]:
                return refuse("Сумма счёта не совпадает со сделкой.")
            listing = self.db.listing(deal["listing_id"])
            if not listing or listing["status"] != "approved" \
                    or not self.listing_visible(listing):
                return refuse("Карточка больше недоступна.")
            return self.api.answer_pre_checkout(query["id"], ok=True)
        try:
            order = self.db.order(int(payload.get("order_id", 0)))
        except (ValueError, TypeError):
            order = None
        if not order or self.db.order_is_expired(order):
            return refuse("Резервация истекла. Откройте карточку и нажмите "
                          "«Купить» снова.")
        payer_id = (query.get("from") or {}).get("id")
        if payer_id != order["buyer_telegram_id"]:
            return refuse("Этот счёт выставлен другому покупателю.")
        if query.get("currency") not in (None, "XTR"):
            return refuse("Оплата принимается только Telegram Stars.")
        if int(query.get("total_amount", 0)) != order["amount_stars"]:
            return refuse("Сумма счёта не совпадает с заказом.")
        if payload.get("listing_id") not in (None, order["listing_id"]):
            return refuse("Заказ не совпадает с карточкой.")
        listing = self.db.listing(order["listing_id"])
        if not listing or listing["status"] != "approved" \
                or not self.listing_visible(listing):
            return refuse("Карточка больше недоступна.")
        self.api.answer_pre_checkout(query["id"], ok=True)


    def handle_successful_payment(self, chat_id: int, user: dict, payment: dict):
        try:
            payload = json.loads(payment.get("invoice_payload") or "{}")
        except (ValueError, TypeError):
            payload = {}
        plugin_engine.on_payment(self.plugins, self, user, payment, payload)
        if payload.get("kind") == "expedited_moderation":
            return self.handle_expedited_payment(chat_id, user, payment, payload)
        if payload.get("kind") == "verification":
            return self.handle_verification_payment(
                chat_id, user, payment, payload)
        if payload.get("kind") == "promotion":
            return self.handle_promotion_payment(
                chat_id, user, payment, payload)
        if payload.get("kind") == "escrow":
            return self.handle_escrow_payment(chat_id, user, payment, payload)
        try:
            order = self.db.order(int(payload.get("order_id", 0)))
        except (ValueError, TypeError):
            order = None
        if not order:
            return self.send(chat_id, "Оплата получена, но заказ не найден. "
                             "Напишите в /paysupport.", [self.back_row()])
        # Money was taken by Telegram at this point: never silently drop it,
        # but never credit/deliver twice or to the wrong buyer either.
        if order["buyer_id"] != user["id"]:
            self.log(f"⚠️ Оплата чужого заказа №{order['id']} пользователем "
                     f"{user['telegram_id']} — нужна ручная проверка/возврат")
            return self.send(chat_id, "Оплата получена, но заказ оформлен на "
                             "другого покупателя. Напишите в /paysupport — "
                             "вернём Stars.", [self.back_row()])
        amount = int(payment.get("total_amount") or 0)
        if payment.get("currency") not in (None, "XTR") \
                or amount != order["amount_stars"]:
            self.log(f"⚠️ Сумма оплаты заказа №{order['id']} не совпала: "
                     f"{amount} vs {order['amount_stars']}")
            return self.send(chat_id, "Оплата получена, но сумма не совпала "
                             "с заказом. Напишите в /paysupport.",
                             [self.back_row()])
        listing = self.db.listing(order["listing_id"])
        if not listing:
            return self.send(chat_id, "Оплата получена, но карточка удалена. "
                             "Напишите в /paysupport.", [self.back_row()])
        platform_subsidy = 0
        if self.is_child:
            # Stars paid in a personal bot land on its owner's balance;
            # the platform cannot skim a commission there.
            commission, author_amount = 0, amount
        elif order.get("discount_funded_by") == "platform" and \
                float(order.get("global_discount_percent") or 0) > 0:
            # Platform funds the campaign discount: author still gets
            # 85% of the FULL list price; the gap is a platform expense
            # booked separately (discount_subsidy), commission waived.
            list_price = int(order.get("list_price_stars") or amount)
            _full_commission, author_amount = split_payment(
                list_price, self.commission_fixed(), self.commission_percent())
            commission = 0
            platform_subsidy = max(0, author_amount - amount)
        else:
            # Author-funded discount (or no discount): 85% of paid price.
            commission, author_amount = split_payment(
                amount, self.commission_fixed(), self.commission_percent()
            )
        charge_id = payment.get("telegram_payment_charge_id") \
            or f"order:{order['id']}"
        if order["status"] == "paid":
            already = self.db.one(
                "SELECT id FROM purchases WHERE telegram_payment_charge_id = ?",
                (charge_id,))
            if already:
                return  # redelivered update; already delivered
            self.log(f"⚠️ Повторная оплата заказа №{order['id']} новым "
                     f"charge — нужен ручной возврат дубля")
            return self.send(chat_id, "Этот заказ уже был оплачен раньше. "
                             "Напишите в /paysupport — вернём повторные Stars.",
                             [self.back_row()])
        purchase_id, created = self.db.record_purchase(
            buyer_id=user["id"], listing=listing, amount_stars=amount,
            commission=commission, author_amount=author_amount,
            promo_code=order["promo_code"],
            charge_id=charge_id,
            payload=payment.get("invoice_payload", ""),
            user_promo_id=order["user_promo_id"],
            list_price_stars=order.get("list_price_stars"),
            global_discount_percent=order.get("global_discount_percent") or 0,
            discount_funded_by=order.get("discount_funded_by") or "",
            platform_subsidy_stars=platform_subsidy,
        )
        self.db.mark_order_paid(order["id"])
        if not created:
            return  # redelivered update; already delivered
        if not self.is_child:
            try:
                promo_engine.award_purchase_bonuses(
                    self.db, self.config, purchase_id)
            except Exception as exc:  # bonuses reconcile in the sweep
                print(f"[bot] promo bonuses failed: {exc}")
        self.log(f"💰 Продажа: «{esc(listing['title'])}» за {amount} ⭐ "
                 f"(заказ №{order['id']})")
        self._nav.pop(chat_id, None)  # coordinates message must stay
        self.send_sticker(chat_id, "purchase")
        self.react(chat_id, "purchase")
        self.send(
            chat_id,
            f"🎉 <b>Готово! Координаты открыты</b> ⭐\n"
            f"{category_emoji(listing.get('category_slug'))} "
            f"<b>{esc(listing['title'])}</b>\n\n"
            f"🧭 <b>Координаты:</b> <code>{esc(listing['coordinates_text'])}</code>\n\n"
            f"{esc(listing['full_details'])}\n\n"
            f"🌿 {eco_note(listing['category_slug'])}",
            edit=False,  # protected: cleanup never deletes coordinates
        )
        self.deliver_secret(chat_id, listing)
        self.states[user["telegram_id"]] = {
            "step": "visit_date", "purchase_id": purchase_id,
            "listing_id": listing["id"], "category_slug": listing["category_slug"],
        }
        self.send(
            chat_id,
            "📅 Когда планируете посетить место? Напишите дату в формате "
            "ГГГГ-ММ-ДД (мы учтём разброс ±3 дня и предупредим, если на эти "
            "даты место уже заказано кем-то ещё), или нажмите «Пропустить».",
            [[("Пропустить", f"visit_skip:{purchase_id}")]],
        )

    def sweep_expired_orders(self) -> int:
        """Cancel overdue pending orders and message the buyers.
        The main bot also runs the promo sweep (New Year snapshot +
        bonus reconciliation); all awards are idempotent."""
        if not self.is_child:
            try:
                promo_engine.reconcile(self.db, self.config)
            except Exception as exc:
                print(f"[bot] promo reconcile failed: {exc}")
            try:
                from .backup import auto_backup
                auto_backup(self.db)
            except Exception as exc:
                print(f"[bot] auto backup failed: {exc}")
            try:
                plugin_engine.sweep(self.plugins, self)
            except Exception as exc:
                print(f"[bot] plugin sweep failed: {exc}")
        try:
            self.sweep_escrow()
        except Exception as exc:
            print(f"[bot] escrow sweep failed: {exc}")
        expired = self.db.expire_orders(shop_id=self.own_shop_id)
        for order in expired:
            text = (
                f"⌛ <b>Резервация отменена</b>\n\n"
                f"Вы нажали «Купить» для места «{esc(order['listing_title'])}», "
                f"но оплата не поступила в течение "
                f"{self.ttl()} минут, поэтому заказ "
                f"№{order['id']} автоматически отменён, а скидка/купон и "
                f"удержание даты освобождены.\n\n"
                f"Счёт Stars может остаться видимым выше в чате, но оплатить "
                f"по нему уже нельзя. Если место всё ещё нужно — откройте "
                f"карточку и купите снова."
            )
            rows = [[("📍 Вернуться к карточке", f"listing:{order['listing_id']}"),
                     ("🛒 Купить снова", f"buy:{order['listing_id']}")],
                    [("🏠 Меню", "menu")]]
            self.send(order["buyer_telegram_id"], text, rows)
            self.db.mark_order_notified(order["id"])
        return len(expired)

    def _sweep_loop(self):
        while not self._stop.wait(60):
            try:
                self.sweep_expired_orders()
            except Exception as exc:  # keep the loop alive
                print(f"[bot] expiry sweep failed: {exc}")

    # ------------------------------------------------------------ sections
    def show_history(self, chat_id: int, user: dict):
        purchases = self.db.purchases_of_buyer(user["id"])
        if not purchases:
            return self.send(chat_id, "Покупок пока нет.", [self.back_row()])
        lines = ["🛒 <b>История покупок</b>"]
        for p in purchases[:20]:
            visit = f", визит: {p['visit_date']}" if p["visit_date"] else ""
            lines.append(f"• {esc(p['listing_title'])} — {p['amount_stars']} ⭐ "
                         f"({p['created_at'][:10]}{visit})")
        self.send(chat_id, "\n".join(lines), [self.back_row()])

    def show_topup(self, chat_id: int):
        self.send(
            chat_id,
            "⭐ <b>Пополнение Telegram Stars</b>\n\n"
            "Stars покупаются у самого Telegram: в приложении "
            "(Настройки → Мои Stars), через @PremiumBot или на Fragment. "
            "Мы не принимаем оплату картами и не продаём Stars сами.",
            [[("Открыть @PremiumBot", "https://t.me/PremiumBot"),
              ("Fragment", "https://fragment.com/stars")], self.back_row()],
        )

    def min_withdrawal(self) -> tuple[int, bool]:
        try:
            until = date.fromisoformat(self.config.promo_withdrawal_until)
        except ValueError:
            until = date(2027, 3, 1)
        return effective_min_withdrawal(
            date.today(), self.config.min_withdrawal_stars,
            self.config.promo_min_withdrawal_stars, until)

    def show_withdraw(self, chat_id: int, user: dict):
        balance = self.db.balance(user["id"])
        minimum, promo_active = self.min_withdrawal()
        self.states[user["telegram_id"]] = {"step": "withdraw_amount"}
        promo_line = ("🎉 Акция до 1 марта: минимальный вывод всего 100 ⭐\n"
                      if promo_active else "")
        self.send(
            chat_id,
            f"💰 <b>Баланс и вывод</b>\nВаш внутренний баланс: {balance} ⭐\n"
            f"{promo_line}"
            f"Минимум для заявки: {minimum} ⭐\n\n"
            "Напишите сумму вывода в Stars одним числом, или «отмена». "
            "Реальная выплата делается вне Telegram после проверки заявки.",
            [self.back_row()],
        )

    def show_promotions(self, chat_id: int, user: dict):
        """🎁 Акции: only currently active campaigns (expired ones hide
        themselves; history stays in the admin panel) + referral link."""
        if self.is_child:
            return self.fallback(chat_id)
        self.set_context(chat_id, "promotions")
        campaigns = promo_engine.active_campaigns(self.db, self.config)
        lines = ["🎁 <b>Акции</b>"]
        if not campaigns:
            lines.append("\nСейчас активных акций нет — загляните позже.")
        for campaign in campaigns:
            lines.append(f"\n<b>{esc(campaign['title'])}</b>\n"
                         f"{esc(truncate(campaign['description'], 48))}")
        link = self.referral_link(user)
        stats = promo_engine.referral_stats(self.db, user["id"])
        lines.append(
            "\n👥 <b>Твоя ссылка</b> (код привязан к тебе"
            + (f", @{esc(user.get('username'))}" if user.get("username") else "")
            + "):\n"
            f"<code>{esc(link)}</code>\n"
            f"Приглашено: {stats['friends']} · купили: {stats['bought']} · "
            f"заработано бонусами: {stats['earned_stars']} ⭐\n"
            "Бонус — после первой покупки друга.")
        share = ("https://t.me/share/url?url=" + quote(link, safe="")
                 + "&text=" + quote(
                     "📍 Красивые места и координаты за Stars — заходи!", safe=""))
        self.send(chat_id, "\n".join(lines),
                  [[("📤 Поделиться ссылкой", share)], self.back_row()])

    def show_discounts(self, chat_id: int):
        promos = self.db.query(
            "SELECT * FROM promocodes WHERE is_active = 1 ORDER BY discount_percent DESC"
        )
        if not promos:
            return self.send(chat_id, "Активных скидок сейчас нет.", [self.back_row()])
        lines = ["🏷 <b>Скидки и промокоды</b>"]
        for p in promos:
            lines.append(f"• <code>{esc(p['code'])}</code> — −{p['discount_percent']}%")
        lines.append("\nАктивируйте код кнопкой «Активировать промо» в меню.")
        self.send(chat_id, "\n".join(lines), [self.back_row()])

    def show_coupons(self, chat_id: int, user: dict):
        coupons = self.db.user_coupons(user["id"])
        rows = [[("🤝 Предложить сотрудничество", "partnership")],
                self.back_row()]
        if not coupons:
            return self.send(chat_id, "🎟 <b>Купоны</b>\nУ вас пока нет "
                             "купонов. Активируйте промокод в меню.", rows)
        lines = ["🎟 <b>Ваши купоны</b>"]
        for c in coupons:
            state = "использован" if c["used_at"] else "активен"
            lines.append(f"• {esc(c['code'])} — −{c['discount_percent']}% ({state})")
        self.send(chat_id, "\n".join(lines), rows)

    def show_balance_history(self, chat_id: int, user: dict):
        balance = self.db.balance(user["id"])
        entries = self.db.ledger_of(user["id"])
        lines = [f"📒 <b>История балансов</b>\nТекущий баланс: {balance} ⭐"]
        if not entries:
            lines.append("Операций пока нет. Продавайте свои места — кнопка "
                         "«Добавить товар или место».")
        for e in entries[:20]:
            sign = "+" if e["amount_stars"] > 0 else ""
            lines.append(f"• {e['created_at'][:10]} {sign}{e['amount_stars']} ⭐ "
                         f"{esc(e['description'])}")
        self.send(chat_id, "\n".join(lines), [self.back_row()])

    def show_reviews(self, chat_id: int, listing_id: int | None = None,
                     author_id: int | None = None):
        if listing_id is not None and self.is_child:
            listing = self.db.listing(listing_id)
            if not self.listing_visible(listing):
                return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
        reviews = self.db.reviews(listing_id=listing_id, author_id=author_id)
        if self.is_child and listing_id is None and author_id is None:
            reviews = [r for r in reviews
                       if (self.db.listing(r["listing_id"]) or {}).get("shop_id")
                       == self.shop_id]
        if not reviews:
            return self.send(chat_id, "Отзывов пока нет. Отзыв можно оставить "
                             "после покупки места.", [self.back_row()])
        lines = ["⭐ <b>Отзывы</b>"]
        for r in reviews:
            buyer = ("@" + r["buyer_username"]) if r["buyer_username"] else r["buyer_name"]
            lines.append(
                f"{'⭐' * r['rating']} {esc(r['listing_title'])} — {esc(buyer)}"
                + (f"\n«{esc(r['text'])}»" if r["text"] else "")
            )
        self.send(chat_id, "\n\n".join(lines), [self.back_row()])

    def show_personal_bot(self, chat_id: int, user: dict):
        manager = self.config.manager_bot_username
        mine = self.db.managed_bots_of(user["id"])
        lines = [
            "🤖 <b>Персональный бот</b>",
            "Откройте свой маркетплейс мест: Telegram создаст для вас "
            "отдельного бота, которым управляет этот бот (Managed Bots). "
            "Имя бота должно заканчиваться на <b>bot</b>.",
        ]
        if mine:
            lines.append("\nВаши боты:")
            for b in mine:
                lines.append(f"• @{esc(b['username'])} — {esc(b['name'])}")
        shops = self.db.shops(owner_id=user["id"])
        if shops:
            from .templates import template_name
            lines.append("\nВаши магазины:")
            for shop in shops:
                lines.append(f"• {esc(shop['name'])} "
                             f"(шаблон: {esc(template_name(shop['template']))}, "
                             f"товаров: {shop['listings_count']})")
        rows = []
        if manager:
            suggested = suggest_bot_username(
                f"{user.get('username') or 'my'} places market"
            )
            link = managed_bot_link(manager, suggested, "Мой маркетплейс мест")
            rows.append([("✨ Создать персонального бота", link)])
            lines.append("\nНажмите кнопку, подтвердите создание в Telegram — "
                         "и бот появится в вашем списке здесь.")
            lines.append("💡 Если диалог создания не открывается в Telegram Web, "
                         "откройте ссылку в приложении Telegram на телефоне или "
                         "в веб-версии web.telegram.org/a/ (не /k/).")
        else:
            lines.append("\n⚠️ Владелец площадки ещё не настроил "
                         "MANAGER_BOT_USERNAME / Bot Management Mode.")
        rows.append(self.back_row())
        self.send(chat_id, "\n".join(lines), rows)

    def show_partnership(self, chat_id: int, user: dict):
        self.states[user["telegram_id"]] = {"step": "partnership_text"}
        self.send(
            chat_id,
            "🤝 <b>Сотрудничество</b>\n"
            "Одно сообщение: кто вы и что предлагаете. Ответ — сюда же.\n"
            "До 1000 символов · «отмена» — выход.",
            [self.back_row()])

    def show_ads(self, chat_id: int):
        contact = (self.setting("ads_contact", self.config.ads_contact)
                   or self.setting("support_contact", self.config.support_contact))
        text = (f"📢 <b>Реклама</b>\n"
                f"{esc(self.setting('ads_text', self.config.ads_text))}")
        if contact:
            text += f"\n\nРазместить рекламу: {esc(contact)}"
        self.send(chat_id, text, [self.back_row()])

    def show_support(self, chat_id: int, user: dict):
        """🆘 Поддержка: a form to the admin through the bot (no personal
        contacts shown). Payment questions live in /paysupport."""
        self.set_context(chat_id, "support")
        self.states[user["telegram_id"]] = {"step": "support_text"}
        contact = self.setting("support_contact", self.config.support_contact)
        contact_line = (f"\nИли напрямую: {esc(contact)}" if contact else "")
        self.send(
            chat_id,
            "🆘 <b>Поддержка</b>\n"
            "Напишите вопрос одним сообщением — ответ придёт сюда."
            f"{contact_line}\n"
            "💳 Оплата/возврат Stars — /paysupport · «отмена» — выход.",
            [self.back_row()])

    def show_paysupport(self, chat_id: int, user: dict | None = None):
        """Telegram-required /paysupport: payments/refunds only, ONE button
        into the support form and back to menu. The support form itself
        has no button back here, so the two can never loop."""
        if user is not None:
            self.states.pop(user["telegram_id"], None)
        self.set_context(chat_id, "paysupport")
        self.send(chat_id, PAYSUPPORT_TEXT,
                  [[("✍️ Написать в поддержку", "support")],
                   self.back_row()])

    # --------------------------------------------------------- add listing
    ADD_STEPS_DIGITAL = ["type", "country", "region", "city", "category",
                         "title", "description", "photo", "coordinates",
                         "best_time", "difficulty", "access", "price",
                         "visibility", "preview"]
    ADD_STEPS_PHYSICAL = ["type", "country", "region", "city", "category",
                          "title", "description", "photo", "coordinates",
                          "price", "visibility", "preview"]
    DIFFICULTY = {"easy": "🟢 легко", "medium": "🟡 средне", "hard": "🔴 сложно"}
    ACCESS = {"free": "🆓 свободный", "paid": "🎟 платный вход",
              "permission": "📝 нужно разрешение",
              "outside": "👀 только снаружи"}

    def _add_steps(self, draft: dict) -> list:
        steps = list(self.ADD_STEPS_DIGITAL
                     if draft.get("product_type", "digital") == "digital"
                     else self.ADD_STEPS_PHYSICAL)
        if draft.get("is_escrow") or draft.get("wants_secret"):
            # Secret delivery steps only when relevant, so the plain
            # add-place dialog stays short.
            index = steps.index("visibility")
            steps[index:index] = ["secret", "secret_photo", "secret_release"]
        return steps

    def _add_nav_rows(self, draft: dict, step: str) -> list:
        steps = self._add_steps(draft)
        rows = []
        if step in steps and steps.index(step) > 0:
            rows.append([("🔙 Назад шаг", "add_back"),
                         ("❌ Отмена", "add_cancel")])
        else:
            rows.append([("❌ Отмена", "add_cancel")])
        return rows

    def add_listing_start(self, chat_id: int, user: dict, prefill: dict | None = None):
        fresh = self.db.one("SELECT * FROM users WHERE id = ?", (user["id"],)) or user
        if fresh.get("is_blocked"):
            return self.send(
                chat_id,
                "⛔ Ваш аккаунт продавца заблокирован модерацией"
                + (f": {esc(fresh.get('block_reason'))}" if fresh.get("block_reason") else "")
                + ". Новые объявления добавлять нельзя; вопросы — в поддержку.",
                [self.back_row()])
        if self.rate_limited(user["telegram_id"], "add_listing", limit=10,
                             window=3600):
            return self.send(chat_id, "⏳ Лимит добавления мест на час исчерпан.",
                             [self.back_row()])
        draft = dict(prefill or {})
        # Infer region from a prefilled city (add-from-catalog flow).
        if draft.get("city_id") and not draft.get("region_id"):
            city = self.db.one("SELECT * FROM cities WHERE id = ?",
                               (draft["city_id"],))
            if city:
                draft["country_id"] = draft.get("country_id") or city["country_id"]
                if city.get("region_id"):
                    draft["region_id"] = city["region_id"]
        self.states[user["telegram_id"]] = {"step": "add_type", "draft": draft}
        if draft.get("product_type"):
            return self.add_listing_type(chat_id, user, draft["product_type"])
        return self.ask_add_step(chat_id, user, "type")

    def ask_add_step(self, chat_id: int, user: dict, step: str,
                     error: str = ""):
        """Render one dialog step. Errors re-ask the SAME step with a hint;
        the user is never thrown into the main menu mid-dialog."""
        state = self.states.setdefault(user["telegram_id"], {"draft": {}})
        draft = state.setdefault("draft", {})
        state["step"] = f"add_{step}"
        steps = self._add_steps(draft)
        pos = steps.index(step) + 1 if step in steps else 1
        head = f"✨ <b>Новое объявление</b> · Шаг {pos} из {len(steps)}\n"
        if error:
            head += f"⚠️ {error}\n"
        nav = self._add_nav_rows(draft, step)
        if step == "type":
            rows = [
                [("🛍 Я продаю физические товары", "quick:seller")],
                [("🧭 Я автор мест — быстро", "quick:author")],
                [("🧭 Цифровой товар (координаты/гайд)", "add_type:digital")],
                [("🎁 Отдам бесплатно рядом", "add_type:free")],
                [("🛍 Продать вещь рядом", "add_type:goods")],
                [("📦 Физический товар", "add_type:physical")],
                [("🧑‍🏫 Реальная услуга (экскурсия, фотосессия)", "add_type:service")],
                [("🔒 С гарантией (эскроу): аренда, ключи, товар", "add_type:escrow")],
            ] + nav
            return self.send(
                chat_id, head + "Что продаёте?\n"
                "🧭 Место — оплата Stars. 🎁 Бесплатно и 🛍 вещи рядом — "
                "самовывоз, связь через бота. 📦 Товар/услуга — после "
                "модерации.", rows)
        if step == "country":
            rows = []
            for c in self.db.countries():
                n = self.db.approved_count("country_id", c["id"],
                                           shop_id=self.catalog_shop_id)
                rows.append([(f"{self.country_label(c)} · {fill_mark(n)}",
                              f"add_country:{c['id']}")])
            note = ""
            if draft.get("product_type") != "digital":
                note = ("\n\n🕵 Физические товары и услуги проходят обязательную "
                        "модерацию: нарушение правил оплаты грозит блокировкой "
                        "бота и бьёт по репутации площадки. Проверка может "
                        "занять некоторое время.")
            return self.send(chat_id, head + "Выберите страну:" + note,
                             rows + nav)
        if step == "region":
            regions = self.db.regions(draft.get("country_id") or 0)
            rows = []
            for r in regions:
                n = self.db.approved_count("region_id", r["id"],
                                           shop_id=self.catalog_shop_id)
                rows.append([(f"🗺 {r['name']} обл. · {fill_mark(n)}",
                              f"add_region:{r['id']}")])
            rows.append([("⏭ Пропустить область", "add_region:0")])
            return self.send(
                chat_id, head + "Область / регион? Так покупателям проще "
                "найти место. Можно пропустить.", rows + nav)
        if step == "city":
            cities = self.db.cities(draft.get("country_id") or 0)
            if draft.get("region_id"):
                in_region = [c for c in cities
                             if c.get("region_id") == draft["region_id"]]
                cities = in_region or cities
            rows = []
            for c in cities:
                n = self.db.approved_count("city_id", c["id"],
                                           shop_id=self.catalog_shop_id)
                rows.append([(f"🏙 {c['name']} · {fill_mark(n)}",
                              f"add_city:{c['id']}")])
            rows.append([("✏️ Свой город или село", "add_city_custom")])
            return self.send(
                chat_id, head + "Город или село рядом с местом? Выберите "
                "из списка или введите свой.", rows + nav)
        if step == "city_custom":
            return self.send(
                chat_id, head + "Напишите название города или села одним "
                "сообщением (например: <code>село Петровка</code>):", nav)
        if step == "category":
            if (draft.get("nearby_goods") or draft.get("is_escrow")) \
                    and draft.get("category_id"):
                return self.ask_add_step(chat_id, user, "title")
            all_cats = self.db.categories(shop_id=self.own_shop_id)
            rows = []
            for cat, depth in flatten_categories(all_cats):
                n = 0
                if draft.get("city_id"):
                    n = self.db.approved_count(
                        "city_id", draft["city_id"],
                        shop_id=self.catalog_shop_id,
                        category_ids=category_descendant_ids(all_cats, cat["id"]))
                rows.append([("— " * depth
                               + f"{category_emoji(cat.get('slug'))} {cat['name']}"
                               + f" · {fill_mark(n)}",
                              f"add_cat:{cat['id']}")])
            return self.send(chat_id, head + "Тема / подтема места:", rows + nav)
        if step == "title":
            return self.send(chat_id, head + "Название места одним сообщением "
                             "(без точных координат):", nav)
        if step == "description":
            return self.send(
                chat_id, head + "Описание для превью: что за место, чем "
                "красиво, для кого. ⚠️ Без точных координат — их увидит "
                "только покупатель после оплаты.", nav)
        if step == "photo":
            return self.send(
                chat_id, head + "Фото-превью: пришлите картинкой или "
                "https-ссылкой. Из фото уберите геометки!",
                [[("⏭ Без фото", "add_skip")]] + nav)
        if step == "coordinates":
            share = [[("📍 Поделиться локацией", "add_share_location")]]
            if draft.get("product_type") in ("physical", "service"):
                return self.send(
                    chat_id, head + "📍 Где самовывоз / услуга?\n"
                    "Поделитесь локацией кнопкой — покупатели увидят только "
                    "район и примерное расстояние, точный адрес не "
                    "показываем. ⚠️ Не делитесь домашним адресом: лучше "
                    "точка рядом или публичное место.\n"
                    "Или напишите детали передачи одним сообщением.",
                    share + [[("⏭ Без локации", "add_skip")]] + nav)
            return self.send(
                chat_id, head + "🧭 Точные координаты (их увидит только "
                "покупатель после оплаты и модератор при проверке):\n"
                "• кнопкой «Поделиться локацией», если вы на месте;\n"
                "• парой чисел: <code>50.4501, 30.5234</code>\n"
                "• или ссылкой Google Maps на точку.", share + nav)
        if step == "best_time":
            return self.send(
                chat_id, head + "🌅 Лучшее время: рассвет, закат, сезон, "
                "погода — одним сообщением.",
                [[("⏭ Пропустить", "add_skip")]] + nav)
        if step == "difficulty":
            rows = [[(label, f"add_difficulty:{key}")]
                    for key, label in self.DIFFICULTY.items()]
            return self.send(chat_id, head + "🥾 Сложность дороги к месту:",
                             rows + nav)
        if step == "access":
            rows = [[(label, f"add_access:{key}")]
                    for key, label in self.ACCESS.items()]
            return self.send(
                chat_id, head + "🚪 Статус доступа (честно! нельзя продавать "
                "незаконное проникновение):", rows + nav)
        if step == "price":
            if draft.get("is_free"):
                draft["price_amount"] = "0"
                draft["price_currency"] = "USD"
                draft["price_stars"] = 0
                return self.ask_add_step(chat_id, user, "visibility")
            country = self.db.one("SELECT * FROM countries WHERE id = ?",
                                  (draft.get("country_id") or 0,))
            if draft.get("is_escrow"):
                return self.send(
                    chat_id, head + "🔒 Цена сделки с гарантией в Stars "
                    "числом, например <code>5000</code>. Деньги заморозятся "
                    "на счёте площадки и уйдут вам после подтверждения "
                    "покупателя, комиссия площадки 15%:", nav)
            if draft.get("product_type") in ("physical", "service"):
                return self.send(
                    chat_id, head + "Цена физического товара/услуги в обычной "
                    "валюте, например <code>10 USD</code> или "
                    "<code>15 EUR</code> (оплата криптой через CryptoBot, "
                    "если включена):", nav)
            minimum = country["min_price_stars"] if country else 500
            return self.send(
                chat_id, head + f"Цена в Stars числом (минимум для страны: "
                f"{minimum} ⭐). Комиссия площадки 15% — вам останется "
                "85% цены:", nav)
        if step == "secret":
            return self.send(
                chat_id, head + "🔐 <b>Секретная выдача</b> — скрытый текст "
                "для покупателя: адрес, код замка, инструкции. В превью, "
                "отзывах и канале не показывается.\n"
                "Напишите одним сообщением или пропустите.",
                [[("⏭ Без секретного текста", "add_skip")]] + nav)
        if step == "secret_photo":
            return self.send(
                chat_id, head + "🖼 Секретное фото (например, дверь/замок): "
                "пришлите картинкой или https-ссылкой. Покупатель увидит "
                "фото, а за ним адрес и код.",
                [[("⏭ Без секретного фото", "add_skip")]] + nav)
        if step == "secret_release":
            rows = [
                [("🔓 Сразу после оплаты (на холд)",
                  "add_secret_release:on_payment")],
                [("✅ После подтверждения покупателя",
                  "add_secret_release:on_confirm")],
            ]
            return self.send(
                chat_id, head + "Когда открыть секрет покупателю?\n"
                "Для ключей/кода обычно сразу после оплаты на холд.",
                rows + nav)
        if step == "visibility":
            personal = self.personal_shop(user)
            if not personal and not self.is_child:
                draft.setdefault("visibility", "main")
                return self.ask_add_step(chat_id, user, "preview")
            rows = [[("🌍 Только главный маркетплейс", "add_visibility:main")],
                    [("🤖 Только мой персональный магазин",
                      "add_visibility:personal")],
                    [("🌍 И там, и там", "add_visibility:both")]]
            return self.send(
                chat_id, head + "Где публиковать? Можно не публиковать на "
                "главном маркетплейсе, а только в своём персональном боте.",
                rows + nav)
        if step == "preview":
            rows = [[("✅ Отправить на модерацию", "add_confirm")]]
            if not draft.get("secret_text") and not draft.get("secret_photo"):
                rows.append([("🔐 Добавить секретную выдачу "
                              "(адрес/код/фото)", "add_secret_start")])
            return self.send(chat_id, head + self._add_preview_text(draft),
                             rows + nav)
        return self.ask_add_step(chat_id, user, "type", error)

    def personal_shop(self, user: dict) -> dict | None:
        shops = [sh for sh in self.db.shops(owner_id=user["id"])
                 if not sh.get("is_main_marketplace")]
        return shops[0] if shops else None

    def _add_preview_text(self, draft: dict) -> str:
        country = self.db.one("SELECT * FROM countries WHERE id = ?",
                              (draft.get("country_id") or 0,)) or {}
        region = self.db.one("SELECT * FROM regions WHERE id = ?",
                             (draft.get("region_id") or 0,)) or {}
        city = self.db.one("SELECT * FROM cities WHERE id = ?",
                           (draft.get("city_id") or 0,)) or {}
        cat = self.db.one("SELECT * FROM categories WHERE id = ?",
                          (draft.get("category_id") or 0,)) or {}
        coords = draft.get("coordinates_text") or ""
        masked = (coords[:7] + "… (скрыты до покупки)"
                  if draft.get("product_type") == "digital" and coords
                  else truncate(coords, 120))
        if draft.get("is_free"):
            price = "🎁 бесплатно"
        elif draft.get("is_escrow"):
            price = f"🔒 {draft.get('price_stars', '')} ⭐ с гарантией"
        elif draft.get("product_type") in ("physical", "service"):
            price = (f"{draft.get('price_amount', '')} "
                     f"{draft.get('price_currency', 'USD')}")
        else:
            price = f"{draft.get('price_stars', '')} ⭐"
        lines = [
            "👀 <b>Предпросмотр</b>",
            f"📍 <b>{esc(draft.get('title', ''))}</b>",
            f"{esc(country.get('flag', ''))} {esc(country.get('name', ''))}"
            + (f", {esc(region['name'])} обл." if region else "")
            + f", {esc(city.get('name') or draft.get('locality_name') or '')}",
            f"{category_emoji(cat.get('slug'))} {esc(cat.get('name', ''))}",
            f"\n{esc(truncate(draft.get('description', ''), 500))}",
        ]
        if draft.get("best_time"):
            lines.append(f"🌅 Лучшее время: {esc(draft['best_time'])}")
        if draft.get("difficulty"):
            lines.append(f"🥾 Сложность: {esc(draft['difficulty'])}")
        if draft.get("access_status"):
            lines.append(f"🚪 Доступ: {esc(draft['access_status'])}")
        lines.append(f"🖼 Фото: {'есть' if draft.get('photos') else 'нет'}")
        lines.append(f"🧭 Координаты/детали: {esc(masked)}")
        lines.append(f"💰 Цена: {esc(price)}")
        if draft.get("secret_text") or draft.get("secret_photo"):
            when = ("сразу после оплаты" if draft.get("secret_release")
                    != "on_confirm" else "после подтверждения")
            lines.append(f"🔐 Секретная выдача: есть (текст"
                         f"{'+фото' if draft.get('secret_photo') else ''}), "
                         f"открывается {when}; в превью не показывается")
        vis = {"main": "🌍 главный маркетплейс",
               "personal": "🤖 только мой персональный магазин",
               "both": "🌍 главный + мой магазин"}.get(
                   draft.get("visibility") or "main")
        lines.append(f"👀 Витрина: {vis}")
        lines.append("\n⏳ Статус после отправки: на модерации, "
                     "⏳ не верифицировано (модератор проверит координаты).")
        return "\n".join(lines)

    def _add_next(self, chat_id: int, user: dict, current: str):
        draft = self.states[user["telegram_id"]]["draft"]
        steps = self._add_steps(draft)
        index = steps.index(current)
        return self.ask_add_step(chat_id, user, steps[index + 1])

    def add_back(self, chat_id: int, user: dict):
        state = self.states.get(user["telegram_id"]) or {}
        step = str(state.get("step") or "").removeprefix("add_")
        draft = state.get("draft") or {}
        steps = self._add_steps(draft)
        if step == "city_custom":
            return self.ask_add_step(chat_id, user, "city")
        if step in steps and steps.index(step) > 0:
            prev = steps[steps.index(step) - 1]
            if prev == "visibility" and not self.personal_shop(user) \
                    and not self.is_child:
                prev = "price"
            return self.ask_add_step(chat_id, user, prev)
        return self.ask_add_step(chat_id, user, "type")

    def add_cancel(self, chat_id: int, user: dict):
        self.states.pop(user["telegram_id"], None)
        return self.send(chat_id, "❌ Добавление отменено, черновик удалён.",
                         [self.back_row()])

    def add_listing_type(self, chat_id: int, user: dict, product_type: str):
        if product_type not in ("digital", "physical", "service",
                                "free", "goods", "escrow"):
            return self.ask_add_step(chat_id, user, "type",
                                     "Выберите тип товара кнопкой ниже.")
        state = self.states.setdefault(user["telegram_id"], {"draft": {}})
        draft = state.setdefault("draft", {})
        if product_type in ("free", "goods", "escrow"):
            draft["product_type"] = "service" if product_type == "escrow" \
                else "physical"
            draft["is_free"] = 1 if product_type == "free" else 0
            draft["is_escrow"] = 1 if product_type == "escrow" else 0
            draft["nearby_goods"] = 1 if product_type != "escrow" else 0
            slug = {"free": "free", "goods": "goods",
                    "escrow": "rent"}[product_type]
            category = self.db.one(
                "SELECT * FROM categories WHERE slug = ? AND shop_id IS NULL",
                (slug,))
            if category:
                draft["category_id"] = category["id"]
        else:
            draft["product_type"] = product_type
            draft.setdefault("is_free", 0)
        # Prefilled from catalog screens: skip steps already chosen there.
        if draft.get("category_id") and draft.get("city_id"):
            return self.ask_add_step(chat_id, user, "title")
        if draft.get("city_id"):
            return self.ask_add_step(chat_id, user, "category")
        if draft.get("country_id"):
            return self.ask_add_step(chat_id, user, "region")
        return self.ask_add_step(chat_id, user, "country")

    def add_listing_country(self, chat_id: int, user: dict, country_id: int):
        country = self.db.one(
            "SELECT * FROM countries WHERE id = ? AND is_active = 1", (country_id,))
        if not country:
            return self.ask_add_step(chat_id, user, "country",
                                     "Страна не найдена, выберите другую.")
        draft = self.states.setdefault(user["telegram_id"], {"draft": {}})["draft"]
        if draft.get("country_id") != country_id:
            draft.pop("region_id", None)
            draft.pop("city_id", None)
        draft["country_id"] = country_id
        return self.ask_add_step(chat_id, user, "region")

    def add_listing_region(self, chat_id: int, user: dict, region_id: int):
        draft = self.states.setdefault(user["telegram_id"], {"draft": {}})["draft"]
        if region_id:
            region = self.db.one(
                "SELECT * FROM regions WHERE id = ? AND country_id = ? "
                "AND is_active = 1", (region_id, draft.get("country_id") or 0))
            if not region:
                return self.ask_add_step(chat_id, user, "region",
                                         "Область не относится к стране.")
            draft["region_id"] = region_id
        else:
            draft.pop("region_id", None)
        return self.ask_add_step(chat_id, user, "city")

    def add_listing_city(self, chat_id: int, user: dict, city_id: int):
        draft = self.states.setdefault(user["telegram_id"], {"draft": {}})["draft"]
        city = self.db.one(
            "SELECT * FROM cities WHERE id = ? AND is_active = 1", (city_id,))
        if not city or city["country_id"] != draft.get("country_id"):
            return self.ask_add_step(chat_id, user, "city",
                                     "Город не относится к выбранной стране.")
        draft["city_id"] = city_id
        draft["locality_name"] = city["name"]
        if city.get("region_id"):
            draft["region_id"] = city["region_id"]
        return self.ask_add_step(chat_id, user, "category")

    def add_listing_category(self, chat_id: int, user: dict, category_id: int):
        draft = self.states.setdefault(user["telegram_id"], {"draft": {}})["draft"]
        allowed = {c["id"] for c in self.db.categories(shop_id=self.own_shop_id)}
        if category_id not in allowed:
            return self.ask_add_step(chat_id, user, "category",
                                     "Тема недоступна в этом магазине.")
        draft["category_id"] = category_id
        return self.ask_add_step(chat_id, user, "title")

    def finish_add_listing(self, chat_id: int, user: dict, draft: dict):
        required = ("country_id", "category_id", "title")
        if draft.get("is_escrow"):
            required += ("price_stars",)
        elif draft.get("product_type") in ("physical", "service"):
            if not draft.get("is_free"):
                required += ("price_amount",)
        else:
            required += ("coordinates_text", "price_stars")
        if any(not draft.get(k) for k in required):
            return self.ask_add_step(
                chat_id, user, "preview",
                "Данные неполные — вернитесь кнопкой «Назад шаг» и "
                "заполните пропущенное.")
        country = self.db.one("SELECT * FROM countries WHERE id = ?",
                              (draft["country_id"],))
        if not country:
            return self.ask_add_step(chat_id, user, "country",
                                     "Страна не найдена.")
        if draft.get("product_type") == "digital":
            error = validate_price(draft["price_stars"],
                                   country["min_price_stars"])
            if error:
                if draft.get("quick_kind"):
                    return self.send(chat_id, f"⚠️ {esc(error)}",
                                     [self.back_row()])
                return self.ask_add_step(chat_id, user, "price", error)
        visibility = draft.get("visibility") or (
            "personal" if self.is_child else "main")
        personal = self.personal_shop(user)
        if visibility in ("personal", "both") and personal:
            shop_id = personal["id"]
        elif self.is_child:
            shop_id = self.shop_id
            visibility = "personal" if visibility == "main" else visibility
            if visibility == "main":
                visibility = "both"
        else:
            shop_id = self.own_shop_id
            if visibility == "personal":
                visibility = "main"  # no personal shop yet
        listing_id = self.db.create_listing(
            author_id=user["id"], shop_id=shop_id, visibility=visibility,
            country_id=draft["country_id"], region_id=draft.get("region_id"),
            city_id=draft.get("city_id"),
            locality_name=draft.get("locality_name", ""),
            category_id=draft["category_id"],
            title=draft["title"],
            district=draft.get("district") or draft.get("locality_name", ""),
            description=draft.get("description", ""),
            price_stars=(0 if draft.get("is_free")
                         else draft.get("price_stars")
                         or country["min_price_stars"]),
            is_free=1 if draft.get("is_free") else 0,
            latitude=draft.get("latitude"),
            longitude=draft.get("longitude"),
            coordinates_text=draft.get("coordinates_text", ""),
            full_details=draft.get("full_details", ""),
            best_time=draft.get("best_time", ""),
            difficulty=draft.get("difficulty", ""),
            access_status=draft.get("access_status", ""),
            photo_urls=draft.get("photos", []), status="pending",
            product_type=draft.get("product_type", "digital"),
            price_amount=draft.get("price_amount", ""),
            price_currency=draft.get("price_currency", "USD"),
            is_escrow=1 if draft.get("is_escrow") else 0,
            secret_text=draft.get("secret_text", ""),
            secret_photo=draft.get("secret_photo", ""),
            secret_release=draft.get("secret_release") or "on_payment",
        )
        # Register the matching role automatically.
        self.db.set_user_role(
            user["id"],
            "author" if draft.get("product_type") == "digital" else "seller")
        self.states.pop(user["telegram_id"], None)
        # Illegal goods: manual moderation + prioritised reports today;
        # owner's AI moderation plugs in here later (default OFF).
        ai = moderation_engine.moderation_ai_hook(
            self, self.db.listing(listing_id) or {"id": listing_id})
        if ai["decision"] == "block":
            self.db.execute(
                "UPDATE listings SET status = 'rejected' WHERE id = ?",
                (listing_id,))
            self.log(f"⛔ AI-модерация заблокировала объявление "
                     f"№{listing_id}: {esc(ai['reason'])}")
            return self.send(
                chat_id,
                "⛔ Объявление отклонено модерацией: "
                f"{esc(ai['reason'] or 'нарушение правил')}. "
                "Если это ошибка — напишите в поддержку.",
                [self.back_row()], edit=False)
        if ai["decision"] == "flag":
            self.notify_owner(
                f"🚩 AI-модерация отметила объявление №{listing_id}: "
                f"{esc(ai['reason'])}")
        self.log(f"🆕 Новое объявление на модерации №{listing_id}: "
                 f"«{esc(draft['title'])}» ({draft.get('product_type', 'digital')})")
        if draft.get("product_type") in ("physical", "service"):
            text = (f"✅ Объявление №{listing_id} отправлено на обязательную "
                    "модерацию. Физические товары и услуги публикуются только "
                    "после проверки: несоответствие типа товара правилам "
                    "оплаты грозит блокировкой бота и бьёт по репутации "
                    "площадки. Проверка может занять некоторое время.")
        else:
            text = (f"✅ Место отправлено на модерацию (№{listing_id}). "
                    "Модератор проверит координаты и поставит ✅ верификацию; "
                    "после одобрения место появится в каталоге.")
        rows = []
        if self.expedited_enabled():
            text += (f"\n\n🚨 Не хотите ждать? Ускоренная модерация — "
                     f"{self.expedited_price()} ⭐: объявление поднимется в "
                     "начало очереди, админ получит экстренное уведомление. "
                     "Это необязательно и не гарантирует одобрение.")
            rows.append([(f"🚨 Ускорить модерацию · {self.expedited_price()} ⭐",
                          f"expedite:{listing_id}")])
        rows.append(self.back_row())
        self.react(chat_id, "new_place")
        self.send(chat_id, text, rows, edit=False)

    # ------------------------------------------------------------ dialogs
    def handle_text(self, chat_id: int, user: dict, text: str):
        if plugin_engine.handle_text(self.plugins, self, chat_id, user,
                                     text):
            return
        state = self.states.get(user["telegram_id"])
        if not state:
            if self.show_place_search(chat_id, text):
                return
            return self.fallback(chat_id)
        step = state.get("step")
        draft = state.setdefault("draft", {})

        if step in ("offer_amount", "offer_counter_amount",
                    "saved_search_keyword"):
            if text.strip().lower() in ("отмена", "cancel"):
                self.states.pop(user["telegram_id"], None)
                return self.send(chat_id, "Отменено.", [self.back_row()])
            if step == "saved_search_keyword":
                keyword = text.strip()[:80]
                resolved = resolve_place(self.db, keyword)
                city_id = (resolved[0]["city"]["id"]
                           if resolved and resolved[0].get("city")
                           else None)
                self.db.add_saved_search(
                    user["id"], city_id=city_id,
                    keyword="" if city_id else keyword)
                self.states.pop(user["telegram_id"], None)
                return self.show_saved_searches(chat_id, user)
            try:
                amount = int(float(text.strip().replace("⭐", "")
                                   .replace(",", ".")))
            except ValueError:
                return self.send(chat_id, "Цена — число в Stars.")
            listing_id = state.get("listing_id")
            offer_id = state.get("offer_id")
            self.states.pop(user["telegram_id"], None)
            if step == "offer_amount":
                return self.finish_offer(chat_id, user, listing_id, amount)
            offer = self.db.offer(offer_id or 0)
            if not offer or offer["author_id"] != user["id"] or amount <= 0:
                return self.send(chat_id, "Предложение не найдено.",
                                 [self.back_row()])
            decided = self.db.decide_offer(offer["id"], "counter",
                                           counter_stars=amount)
            # Counter stays actionable: reopen as pending with counter.
            self.db.execute(
                "UPDATE offers SET status = 'pending' WHERE id = ?",
                (offer["id"],))
            self.notify_user(
                offer["buyer_telegram_id"],
                f"↩️ <b>Контрпредложение</b>\n«"
                f"{esc(truncate(offer['listing_title'], 60))}»: продавец "
                f"предлагает {amount} ⭐ вместо ваших "
                f"{offer['amount_stars']} ⭐.",
                [[("✅ Принять контрцену",
                   f"offer_accept_counter:{offer['id']}")],
                 [("👀 Карточка", f"listing:{offer['listing_id']}")]])
            return self.send(chat_id, "↩️ Контрпредложение отправлено.",
                             [self.back_row()], edit=False)
        if step in ("custom_social_name", "custom_social_url",
                    "profile_emoji"):
            if text.strip().lower() in ("отмена", "cancel"):
                self.states.pop(user["telegram_id"], None)
                return self.show_socials_editor(chat_id, user)
            if step == "custom_social_name":
                draft["name"] = text.strip()[:40]
                state["step"] = "custom_social_url"
                return self.send(chat_id, "🔗 Теперь ссылка https://…")
            if step == "custom_social_url":
                url = text.strip()
                if not is_safe_https_url(url):
                    return self.send(chat_id, "Нужна безопасная ссылка "
                                     "https://… Попробуйте ещё раз.")
                self.db.add_custom_social(user["id"],
                                          draft.get("name") or "Ссылка",
                                          url)
                self.states.pop(user["telegram_id"], None)
                return self.show_socials_editor(chat_id, user)
            # profile_emoji text (custom emoji entity handled earlier)
            emoji = text.strip()[:16]
            self.db.execute(
                "UPDATE users SET profile_emoji = ? WHERE id = ?",
                (emoji, user["id"]))
            self.states.pop(user["telegram_id"], None)
            return self.show_socials_editor(chat_id, user)
        if step and step.startswith("quick_"):
            if text.strip().lower() in ("отмена", "cancel"):
                self.states.pop(user["telegram_id"], None)
                return self.send(chat_id, "❌ Быстрое добавление отменено.",
                                 [self.back_row()])
            if step == "quick_title":
                draft["title"] = redact_coordinates(text.strip()[:120])
                if not draft["title"]:
                    return self.send(chat_id, "Название пустое — напишите "
                                     "ещё раз.")
                return self.quick_ask(chat_id, user, "quick_photo")
            if step == "quick_where":
                resolved = resolve_place(self.db, text.strip())
                first = resolved[0] if resolved else None
                if first and first.get("city"):
                    draft["city_id"] = first["city"]["id"]
                    draft["country_id"] = first["city"]["country_id"]
                    draft["locality_name"] = first["city"]["name"]
                else:
                    draft["locality_name"] = text.strip()[:80]
                return self.quick_ask(chat_id, user, "quick_price")
            if step == "quick_price":
                cleaned = text.strip().replace("⭐", "").strip()
                try:
                    price = int(float(cleaned.replace(",", ".")))
                except ValueError:
                    return self.send(chat_id, "Цена — число в Stars, "
                                     "например 500, или 0 = бесплатно.")
                if price < 0:
                    return self.send(chat_id, "Цена не может быть "
                                     "отрицательной.")
                draft["price_stars"] = price
                draft["is_free"] = 1 if price == 0 else 0
                return self.quick_ask(chat_id, user, "quick_delivery")
            if step == "quick_secret":
                if draft.get("delivery") == "secret_photo":
                    return self.send(chat_id, "Пришлите скрытое фото "
                                     "картинкой, а не текстом.")
                draft["secret_text"] = text.strip()[:2000]
                draft["secret_release"] = "on_payment"
                return self.quick_preview(chat_id, user)
            return self.quick_preview(chat_id, user)
        if step == "report_text":
            if text.strip().lower() in ("отмена", "cancel"):
                self.states.pop(user["telegram_id"], None)
                return self.send(chat_id, "Жалоба отменена.",
                                 [self.back_row()])
            return self.finish_report(chat_id, user, text)
        if step in ("verification_about", "verification_socials",
                    "verification_docs"):
            if text.strip().lower() in ("отмена", "cancel"):
                self.states.pop(user["telegram_id"], None)
                return self.show_verification(chat_id, user)
            field = {"verification_about": "about",
                     "verification_socials": "socials",
                     "verification_docs": "docs_links"}[step]
            draft[field] = redact_coordinates(text.strip()[:2000])
            if step == "verification_about":
                state["step"] = "verification_socials"
                return self.send(
                    chat_id, "2/3 Ваши соцсети ссылками одним сообщением "
                    "(или «нет»).")
            if step == "verification_socials":
                state["step"] = "verification_docs"
                return self.send(
                    chat_id, "3/3 Ссылки/описание документов одним "
                    "сообщением. Паспорта и сканы НЕ присылайте — только "
                    "ссылки и описание (или «нет»).")
            return self.finish_verification(chat_id, user)
        if step == "relay_text":
            conversation_id = state.get("conversation_id", 0)
            self.states.pop(user["telegram_id"], None)
            if text.strip().lower() in ("отмена", "cancel"):
                return self.show_messages(chat_id, user)
            return self.send_relay(chat_id, user, conversation_id, text)
        if step == "escrow_dispute_text":
            deal = self.db.escrow_deal(state.get("deal_id") or 0)
            self.states.pop(user["telegram_id"], None)
            if not deal or user["id"] not in (deal["buyer_id"],
                                              deal["seller_id"]):
                return self.send(chat_id, "Сделка не найдена.",
                                 [self.back_row()])
            reason = redact_coordinates(text.strip()[:1000])
            if not self.db.escrow_transition(
                    deal["id"],
                    from_statuses=("held", "delivered", "confirmed"),
                    to_status="disputed",
                    fields={"dispute_by_id": user["id"],
                            "dispute_reason": reason}):
                return self.send(chat_id, "Сделка уже завершена или в споре.",
                                 [self.back_row()])
            alert = (f"⚠️ <b>Спор по эскроу №{deal['id']}</b>\n"
                     f"«{esc(deal['listing_title'])}» — "
                     f"{deal['amount_stars']} ⭐ заморожены.\n"
                     f"Причина: {esc(reason)}\n"
                     "Решение — в админке, раздел «Эскроу».")
            if self.config.owner_telegram_id:
                try:
                    self.api.send_message(self.config.owner_telegram_id, alert)
                except TelegramError:
                    pass
            self.log(alert)
            other_tg = (deal["seller_telegram_id"]
                        if user["id"] == deal["buyer_id"]
                        else deal["buyer_telegram_id"])
            try:
                self.api.send_message(
                    other_tg,
                    f"⚠️ По сделке №{deal['id']} открыт спор, деньги "
                    "заморожены до решения админа.")
            except TelegramError:
                pass
            return self.send(chat_id,
                             "⚠️ Спор открыт, деньги заморожены. Админ "
                             "решит: вернуть, отдать продавцу или разделить.",
                             [self.back_row()], edit=False)

        if step == "claim_reply":
            claim = self.db.free_claim(state.get("claim_id") or 0)
            self.states.pop(user["telegram_id"], None)
            if not claim or claim["seller_id"] != user["id"]:
                return self.send(chat_id, "Заявка не найдена.",
                                 [self.back_row()])
            if text.strip().lower() in ("отмена", "cancel"):
                return self.show_menu(chat_id)
            try:
                self.api.send_message(
                    claim["claimer_telegram_id"],
                    f"🎁 <b>Ответ продавца</b> по «{esc(claim['listing_title'])}»:\n"
                    f"{esc(redact_coordinates(text.strip()[:1000]))}\n\n"
                    "Связь через бота, личные контакты не показываем.")
            except TelegramError:
                return self.send(chat_id, "Не удалось отправить ответ.",
                                 [self.back_row()])
            return self.send(chat_id, "💬 Ответ отправлен через бота.",
                             [[("✅ Отметить «забрано»",
                                f"claim_taken:{claim['listing_id']}")],
                              self.back_row()], edit=False)

        if step == "support_text":
            self.states.pop(user["telegram_id"], None)
            if text.strip().lower() in ("отмена", "cancel"):
                return self.show_menu(chat_id)
            if self.rate_limited(user["telegram_id"], "support",
                                 limit=5, window=86400):
                return self.send(chat_id, "⏳ Лимит обращений на сегодня "
                                 "исчерпан (5 в сутки).", [self.back_row()],
                                 edit=False)
            try:
                request_id = self.db.add_support_request(
                    user["id"], redact_coordinates(text.strip()[:1000]))
            except ValueError:
                return self.send(chat_id, "Обращение пустое. Напишите вопрос "
                                 "одним сообщением.", [self.back_row()],
                                 edit=False)
            alert = (f"🆘 <b>Новое обращение в поддержку №{request_id}</b>\n"
                     f"От: @{esc(user.get('username') or user['telegram_id'])}\n"
                     f"{esc(text.strip()[:1000])}")
            notified = False
            if self.config.owner_telegram_id:
                try:
                    self.api.send_message(self.config.owner_telegram_id, alert)
                    notified = True
                except TelegramError:
                    pass
            self.log(alert + ("" if notified else
                              "\n(ответ — в админке, раздел «Поддержка»)"))
            return self.send(
                chat_id,
                f"🆘 <b>Спасибо! Обращение №{request_id} получено.</b>\n"
                "Администратор ответит прямо в этом боте.",
                [self.back_row()], edit=False)

        if step == "partnership_text":
            self.states.pop(user["telegram_id"], None)
            if text.strip().lower() in ("отмена", "cancel"):
                return self.show_menu(chat_id)
            if self.rate_limited(user["telegram_id"], "partnership",
                                 limit=3, window=86400):
                return self.send(chat_id, "⏳ Лимит предложений на сегодня "
                                 "исчерпан (3 в сутки).", [self.back_row()],
                                 edit=False)
            try:
                proposal_id = self.db.add_partnership_proposal(
                    user["id"], redact_coordinates(text.strip()[:1000]))
            except ValueError:
                return self.send(chat_id, "Предложение пустое. Попробуйте ещё "
                                 "раз через меню.", [self.back_row()], edit=False)
            self.log(f"🤝 Новое предложение сотрудничества №{proposal_id} "
                     f"от пользователя {user['telegram_id']} "
                     "(текст — в админке)")
            return self.send(
                chat_id,
                f"🤝 <b>Спасибо! Предложение №{proposal_id} получено.</b>\n"
                "Мы рассмотрим его и ответим прямо в этом боте.",
                [self.back_row()], edit=False)

        if step == "profile_social":
            field = state.get("field") or "instagram"
            self.states.pop(user["telegram_id"], None)
            if text.strip().lower() in ("отмена", "cancel"):
                return self.show_socials_editor(chat_id, user)
            value = normalize_social(field, text)
            if value is None:
                return self.send(chat_id, f"⚠️ Не похоже на {SOCIAL_LABELS[field]}. "
                                 "Проверьте username/ссылку. «-» — очистить.",
                                 [self.back_row()])
            self.db.set_user_social(user["id"], field, value)
            return self.send(chat_id,
                             (f"{SOCIAL_LABELS[field]} сохранено: {esc(value)} — "
                              "кнопка появится в карточках автора и магазина."
                              if value else
                              f"{SOCIAL_LABELS[field]} очищено и больше не показывается."),
                             [[("🌐 Мои соцсети", "profile_socials")],
                              self.back_row()], edit=False)
        if step == "profile_instagram":
            self.states.pop(user["telegram_id"], None)
            if text.strip().lower() in ("отмена", "cancel"):
                return self.show_profile(chat_id, user)
            ig = normalize_instagram(text)
            if ig is None:
                return self.send(chat_id, "⚠️ Не похоже на Instagram username. "
                                 "Пример: <code>@my_places</code> или ссылка "
                                 "instagram.com/my_places. «-» — очистить.",
                                 [self.back_row()])
            self.db.set_user_instagram(user["id"], ig)
            return self.send(chat_id,
                             ("📸 Instagram сохранён: @" + esc(ig) +
                              " — будет виден в карточках автора и магазина."
                              if ig else "📸 Instagram очищен и больше не показывается."),
                             [self.back_row()], edit=False)

        if step == "promo_code":
            if self.rate_limited(user["telegram_id"], "promo", limit=5,
                                 window=600):
                self.states.pop(user["telegram_id"], None)
                return self.send(chat_id, "⏳ Слишком много попыток ввода "
                                 "промокода. Попробуйте через 10 минут.",
                                 [self.back_row()])
            _, message = self.db.activate_promo(user["id"], text.strip()[:64])
            self.states.pop(user["telegram_id"], None)
            return self.send(chat_id, message, [self.back_row()])

        if step == "withdraw_amount":
            self.states.pop(user["telegram_id"], None)
            if text.strip().lower() in ("отмена", "cancel"):
                return self.show_menu(chat_id)
            try:
                amount = int(text.strip())
            except ValueError:
                return self.send(chat_id, "Сумма должна быть числом.", [self.back_row()])
            self.states[user["telegram_id"]] = {
                "step": "withdraw_details", "amount": amount}
            return self.send(chat_id, "Напишите реквизиты для выплаты вне Telegram "
                             "(например, TON-кошелёк или другой способ, о котором "
                             "договорились с владельцем). Не присылайте пароли и сид-фразы!")

        if step == "withdraw_details":
            amount = state["amount"]
            self.states.pop(user["telegram_id"], None)
            ok, message = self.db.request_withdrawal(
                user["id"], amount, text.strip()[:500], self.min_withdrawal()[0])
            return self.send(chat_id, ("✅ " if ok else "⚠️ ") + message,
                             [self.back_row()])

        if step == "visit_date":
            try:
                planned = date.fromisoformat(text.strip())
            except ValueError:
                return self.send(chat_id, "Дата нужна в формате ГГГГ-ММ-ДД, "
                                 "например 2026-12-25. Или нажмите «Пропустить» "
                                 "в сообщении выше.")
            if planned < date.today() - timedelta(days=1) or \
                    planned > date.today() + timedelta(days=365):
                return self.send(chat_id, "Дата должна быть в ближайший год, "
                                 "например " + date.today().isoformat() + ".")
            purchase_id = state["purchase_id"]
            purchase = self.db.one("SELECT * FROM purchases WHERE id = ?",
                                   (purchase_id,))
            if not purchase or purchase["buyer_id"] != user["id"]:
                self.states.pop(user["telegram_id"], None)
                return self.show_menu(chat_id)
            others = self.db.other_visit_dates(state["listing_id"], purchase_id)
            self.db.set_visit_date(purchase_id, planned)
            self.states.pop(user["telegram_id"], None)
            if visit_warning(planned, others):
                self.send(chat_id,
                          "⚠️ На эти даты (±3 дня) это место уже заказано "
                          "кем-то ещё — возможна толпа. Это не блокировка: "
                          "можно поехать в другой день или раньше утром.")
            else:
                self.send(chat_id, "📅 Дата отмечена. На эти даты пока никого нет.")
            return self.ask_review(chat_id, purchase_id)

        if step == "review_text":
            purchase = self.db.one("SELECT * FROM purchases WHERE id = ?",
                                   (state["purchase_id"],))
            rating = state["rating"]
            self.states.pop(user["telegram_id"], None)
            if purchase and purchase["buyer_id"] == user["id"]:
                review = "" if text.strip() == "-" else \
                    redact_coordinates(text.strip()[:500])
                listing = self.db.listing(purchase["listing_id"]) or {}
                secret = (listing.get("secret_text") or "").strip()
                if secret:
                    review = review.replace(secret, "[секрет скрыт]")
                self.db.add_review(purchase, rating, review)
                self.react(chat_id, "review")
            return self.send(chat_id, "⭐ Спасибо за отзыв!", [self.back_row()])

        # add-listing dialog: errors re-ask the same step, never menu dump
        if step and step.startswith("add_"):
            current = step.removeprefix("add_")
            value = text.strip()
            if value.lower() in ("отмена", "cancel"):
                return self.add_cancel(chat_id, user)
            if current in ("country", "region", "city"):
                results = resolve_place(self.db, value)
                if len(results) == 1:
                    r = results[0]
                    draft["country_id"] = r["country"]["id"]
                    if r.get("region"):
                        draft["region_id"] = r["region"]["id"]
                    if r.get("city"):
                        draft["city_id"] = r["city"]["id"]
                        draft["locality_name"] = r["city"]["name"]
                        if r["city"].get("region_id"):
                            draft["region_id"] = r["city"]["region_id"]
                        return self.ask_add_step(chat_id, user, "category")
                    if r.get("region"):
                        return self.ask_add_step(chat_id, user, "city")
                    return self.ask_add_step(chat_id, user, "region")
                if len(results) > 1:
                    return self.ask_add_step(
                        chat_id, user, current,
                        "Нашлось несколько вариантов — выберите кнопкой "
                        "или уточните, например «Валенсия Испания».")
                return self.ask_add_step(
                    chat_id, user, current,
                    "Не распознал место. Выберите кнопкой или напишите "
                    "город/страну, например «Братислава» или «Dnipro Ukraine».")
            if current in ("type", "category", "difficulty", "access",
                           "preview"):
                return self.ask_add_step(
                    chat_id, user, current,
                    "На этом шаге нужно нажать кнопку ниже 👇")
            if current == "city_custom":
                if len(value) < 2:
                    return self.ask_add_step(
                        chat_id, user, "city_custom",
                        "Название слишком короткое — напишите город или село.")
                city = self.db.ensure_city(draft.get("country_id") or 0,
                                           value[:120],
                                           draft.get("region_id"))
                draft["city_id"] = city["id"]
                draft["locality_name"] = city["name"]
                return self.ask_add_step(chat_id, user, "category")
            if current == "title":
                title = redact_coordinates(value[:120])
                if len(title) < 3:
                    return self.ask_add_step(
                        chat_id, user, "title",
                        "Название слишком короткое (и без координат!).")
                draft["title"] = title
                return self._add_next(chat_id, user, "title")
            if current == "description":
                if value == "-":
                    draft["description"] = ""
                elif len(value) < 10:
                    return self.ask_add_step(
                        chat_id, user, "description",
                        "Пара предложений о месте поможет покупателю "
                        "(или «-», чтобы пропустить).")
                else:
                    draft["description"] = redact_coordinates(value[:1000])
                return self._add_next(chat_id, user, "description")
            if current == "photo":
                if value == "-":
                    draft["photos"] = []
                elif is_safe_https_url(value):
                    draft["photos"] = [value[:2048]]
                else:
                    return self.ask_add_step(
                        chat_id, user, "photo",
                        "Нужна https-ссылка на фото, само фото картинкой "
                        "или кнопка «Без фото».")
                return self._add_next(chat_id, user, "photo")
            if current == "coordinates":
                if draft.get("product_type") in ("physical", "service"):
                    if len(value) < 3:
                        return self.ask_add_step(
                            chat_id, user, "coordinates",
                            "Напишите детали передачи/условия услуги.")
                    coords = parse_coordinates(value)
                    if coords:
                        # Pickup point is fuzzed to ~1 km grid: buyers
                        # see district + approximate distance only.
                        draft["latitude"] = round(coords[0], 2)
                        draft["longitude"] = round(coords[1], 2)
                        draft["coordinates_text"] = (
                            f"{draft['latitude']:.2f}, "
                            f"{draft['longitude']:.2f} (примерно)")
                    else:
                        draft["coordinates_text"] = value[:500]
                else:
                    coords = parse_coordinates(value)
                    if not coords:
                        return self.ask_add_step(
                            chat_id, user, "coordinates",
                            "Не распознал координаты. Пример: "
                            "50.4501, 30.5234 или ссылка Google Maps "
                            "на точку (короткие goo.gl не подойдут).")
                    draft["latitude"], draft["longitude"] = coords
                    draft["coordinates_text"] = f"{coords[0]:.6f}, {coords[1]:.6f}"
                return self._add_next(chat_id, user, "coordinates")
            if current == "best_time":
                draft["best_time"] = "" if value == "-" else value[:200]
                return self._add_next(chat_id, user, "best_time")
            if current == "secret":
                draft["secret_text"] = "" if value == "-" else value[:2000]
                return self._add_next(chat_id, user, "secret")
            if current == "secret_photo":
                if value == "-":
                    draft["secret_photo"] = ""
                elif is_safe_https_url(value):
                    draft["secret_photo"] = value[:2048]
                else:
                    return self.ask_add_step(
                        chat_id, user, "secret_photo",
                        "Нужна https-ссылка, само фото картинкой или "
                        "кнопка «Без секретного фото».")
                return self._add_next(chat_id, user, "secret_photo")
            if current == "secret_release":
                return self.ask_add_step(
                    chat_id, user, "secret_release",
                    "На этом шаге нужно нажать кнопку ниже 👇")
            if current == "price":
                if draft.get("is_escrow"):
                    try:
                        price = int(value.replace("⭐", "").strip())
                        if not (1 <= price <= 1_000_000):
                            raise ValueError
                    except ValueError:
                        return self.ask_add_step(
                            chat_id, user, "price",
                            "Цена эскроу — число Stars, например 5000.")
                    draft["price_stars"] = price
                elif draft.get("product_type") in ("physical", "service"):
                    parts = value.replace(",", ".").split()
                    try:
                        amount = float(parts[0])
                        currency = (parts[1] if len(parts) > 1 else "USD").upper()
                        if amount <= 0 or amount > 100000 or currency not in (
                                "USD", "EUR", "UAH", "RUB"):
                            raise ValueError
                    except (ValueError, IndexError):
                        return self.ask_add_step(
                            chat_id, user, "price",
                            "Цена нужна как «10 USD» или «15 EUR» "
                            "(USD/EUR/UAH/RUB).")
                    draft["price_amount"] = f"{amount:.2f}"
                    draft["price_currency"] = currency
                    country = self.db.one(
                        "SELECT * FROM countries WHERE id = ?",
                        (draft.get("country_id") or 0,))
                    draft["price_stars"] = (country["min_price_stars"]
                                            if country else 500)
                else:
                    try:
                        price = int(value.replace("⭐", "").strip())
                    except ValueError:
                        return self.ask_add_step(
                            chat_id, user, "price",
                            "Цена должна быть числом, например 500.")
                    country = self.db.one(
                        "SELECT * FROM countries WHERE id = ?",
                        (draft.get("country_id") or 0,))
                    error = validate_price(
                        price, country["min_price_stars"] if country else 500)
                    if error:
                        return self.ask_add_step(chat_id, user, "price", error)
                    draft["price_stars"] = price
                return self._add_next(chat_id, user, "price")
            return self.ask_add_step(chat_id, user, "type",
                                     "Что-то пошло не так, начнём с типа.")

        self.states.pop(user["telegram_id"], None)
        return self.fallback(chat_id)

    def ask_review(self, chat_id: int, purchase_id: int):
        rows = [[(f"{n} ⭐", f"review_rate:{purchase_id}:{n}") for n in range(1, 6)],
                [("Пропустить отзыв", "menu")]]
        self.send(chat_id, "⭐ Оцените точность координат и актуальность места:", rows)

    def handle_location(self, chat_id: int, user: dict, location: dict):
        """Shared location: nearby search (never persisted) or auto-fill
        of the add-listing coordinates step."""
        try:
            lat = float(location.get("latitude"))
            lng = float(location.get("longitude"))
        except (TypeError, ValueError):
            return self.fallback(chat_id)
        if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (not lat and not lng):
            return self.send(chat_id, "📍 Локация не распозналась, "
                             "попробуйте ещё раз.", [self.back_row()])
        if plugin_engine.handle_location(self.plugins, self, chat_id,
                                         user, location):
            return
        state = self.states.get(user["telegram_id"]) or {}
        if state.get("step") == "quick_where":
            draft = state.setdefault("draft", {})
            if draft.get("quick_kind") == "seller":
                draft["latitude"] = round(lat, 2)
                draft["longitude"] = round(lng, 2)
            else:
                draft["latitude"], draft["longitude"] = lat, lng
                draft["coordinates_text"] = f"{lat:.6f}, {lng:.6f}"
            draft.setdefault("locality_name", "рядом с продавцом")
            self.send_remove_keyboard(
                chat_id, "📍 Локация принята: покупатели увидят только "
                "район и примерное расстояние.")
            return self.quick_ask(chat_id, user, "quick_price")
        if state.get("step") == "add_coordinates":
            draft = state.setdefault("draft", {})
            if draft.get("product_type") in ("physical", "service"):
                # Fuzz pickup point to ~1 km; exact home address is
                # neither stored nor shown.
                draft["latitude"] = round(lat, 2)
                draft["longitude"] = round(lng, 2)
                draft["coordinates_text"] = (
                    f"{draft['latitude']:.2f}, {draft['longitude']:.2f} "
                    "(примерно, район самовывоза)")
            else:
                draft["latitude"], draft["longitude"] = lat, lng
                draft["coordinates_text"] = f"{lat:.6f}, {lng:.6f}"
            self.send_remove_keyboard(
                chat_id, "📍 Локация принята и подставлена в объявление.")
            return self._add_next(chat_id, user, "coordinates")
        radius = state.get("radius_km") if state.get("step") == \
            "nearby_location" else 5
        self.states.pop(user["telegram_id"], None)
        self.send_remove_keyboard(chat_id, "📍 Ищу рядом…")
        return self.show_nearby_results(chat_id, lat, lng, int(radius or 5))

    # ------------------------------------------------------------ updates
    def handle_message(self, message: dict):
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        sender = message.get("from") or {}
        if not chat_id or sender.get("is_bot"):
            return
        if chat.get("type") not in (None, "private"):
            return  # marketplace dialogs are private-only
        text_peek = (message.get("text") or "").strip()
        if message.get("message_id"):
            if not hasattr(self, "_last_user_message"):
                self._last_user_message = {}
            self._last_user_message[chat_id] = message["message_id"]
        user, user_is_new = self.db.upsert_user_with_created(
            (sender or {"id": chat_id})["id"],
            (sender or {}).get("username", ""),
            (sender or {}).get("first_name", ""))
        self._touch_state(user["telegram_id"])
        self.remember_lang(chat_id, user)
        referral_note = ""
        if not self.is_child and text_peek.startswith("/start"):
            parts = text_peek.split(maxsplit=1)
            payload = parts[1].strip() if len(parts) > 1 else ""
            if payload.startswith("ref_"):
                bound, _reason = promo_engine.bind_referral(
                    self.db, user, payload[4:], invitee_is_new=user_is_new)
                if bound:
                    referral_note = ("\n\n👥 Вы пришли по приглашению друга — "
                                     "добро пожаловать! 🎁")
        if "successful_payment" not in message and self.rate_limited(
                user["telegram_id"]):
            return self.send(chat_id, "⏳ Слишком много сообщений. "
                             "Подождите минуту.")
        if "successful_payment" in message:
            return self.handle_successful_payment(
                chat_id, user, message["successful_payment"])
        if message.get("location"):
            return self.handle_location(chat_id, user, message["location"])
        if message.get("photo"):
            # Media lives in Telegram: store only the file_id, not the file.
            state = self.states.get(user["telegram_id"]) or {}
            if state.get("step") == "add_photo":
                file_id = message["photo"][-1]["file_id"]
                state.setdefault("draft", {})["photos"] = [file_id]
                return self._add_next(chat_id, user, "photo")
            if state.get("step") == "add_secret_photo":
                file_id = message["photo"][-1]["file_id"]
                state.setdefault("draft", {})["secret_photo"] = file_id
                return self._add_next(chat_id, user, "secret_photo")
            if state.get("step") == "quick_photo":
                file_id = message["photo"][-1]["file_id"]
                state.setdefault("draft", {})["photos"] = [file_id]
                return self.quick_ask(chat_id, user, "quick_where")
            if state.get("step") == "quick_secret":
                file_id = message["photo"][-1]["file_id"]
                draft = state.setdefault("draft", {})
                draft["secret_photo"] = file_id
                draft["secret_release"] = "on_payment"
                return self.quick_preview(chat_id, user)
            if str(state.get("step") or "").startswith("add_"):
                return self.ask_add_step(
                    chat_id, user,
                    str(state["step"]).removeprefix("add_"),
                    "Фото нужно будет на шаге фото-превью; сейчас другой шаг.")
            return self.fallback(chat_id)
        state = self.states.get(user["telegram_id"]) or {}
        if state.get("step") == "profile_emoji":
            sticker = message.get("sticker") or {}
            if sticker.get("file_id"):
                self.db.execute(
                    "UPDATE users SET profile_sticker_id = ? WHERE id = ?",
                    (sticker["file_id"], user["id"]))
                self.states.pop(user["telegram_id"], None)
                return self.show_socials_editor(chat_id, user)
            for entity in message.get("entities") or []:
                if entity.get("type") == "custom_emoji" and \
                        entity.get("custom_emoji_id"):
                    raw = message.get("text") or ""
                    offset = int(entity.get("offset") or 0)
                    length = int(entity.get("length") or 0)
                    # Telegram offsets are UTF-16 code units; approximate
                    # with the visible emoji text for display fallback.
                    emoji_text = raw[offset:offset + length] or "🎨"
                    self.db.execute(
                        "UPDATE users SET profile_emoji = ?, "
                        "custom_emoji_id = ? WHERE id = ?",
                        (emoji_text[:16], entity["custom_emoji_id"],
                         user["id"]))
                    self.states.pop(user["telegram_id"], None)
                    return self.show_socials_editor(chat_id, user)
        text = (message.get("text") or "").strip()[:4000]
        command = text.split()[0].split("@")[0] if text.startswith("/") else ""
        if command in ("/start", "/menu"):
            self.states.pop(user["telegram_id"], None)
            self.cleanup_bot_messages(chat_id)
            self._nav.pop(chat_id, None)
            self.maybe_create_sticker_pack(user["telegram_id"])
            greeting = self.setting(
                "greeting",
                "👋 Красивые места от авторов. 👀 Превью бесплатно, "
                "🧭 координаты — за Stars ⭐.\n"
                "Напишите город текстом или выберите страну 👇")
            logo = self.setting("logo_url")
            if logo:
                try:
                    self.send_photo_tracked(
                        chat_id, logo,
                        f"🏪 <b>{esc(self.marketplace_name())}</b>\n{esc(greeting)}")
                except TelegramError:
                    pass
            return self.show_menu(
                chat_id,
                f"📍 <b>{esc(self.marketplace_name())}</b>\n{esc(greeting)}"
                f"{referral_note}\n\n"
                "🌍 Выберите страну или раздел:")
        if command == "/terms":
            return self.send(chat_id, TERMS_TEXT.format(
                ttl=self.ttl()), [self.back_row()])
        if command == "/paysupport":
            return self.show_paysupport(chat_id, user)
        if command == "/doom":
            return self.send_doom_widget(chat_id)
        if command == "/add":
            return self.add_listing_start(chat_id, user)
        if text.startswith("/") or not text:
            return self.fallback(chat_id)
        return self.handle_text(chat_id, user, text)


    def handle_callback(self, callback: dict):
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        sender = callback.get("from") or {}
        if not chat_id or sender.get("is_bot"):
            return
        if chat.get("type") not in (None, "private"):
            return
        user = self.user(sender or {"id": chat_id})
        self._touch_state(user["telegram_id"])
        self.remember_lang(chat_id, user)
        if message.get("message_id"):
            self._nav[chat_id] = message["message_id"]
            self._track_message(chat_id, message["message_id"])
            # Navigation tap: clear older bot screens above, keep the
            # tapped message (it gets edited) and protected messages.
            self.cleanup_bot_messages(
                chat_id, keep_message_id=message["message_id"])
        try:
            self.api.answer_callback(callback["id"])
        except (TelegramError, KeyError):
            pass
        if self.rate_limited(user["telegram_id"]):
            return self.send(chat_id, "⏳ Слишком много нажатий. Подождите минуту.")
        data = str(callback.get("data") or "")[:64]
        parts = data.split(":")
        action = parts[0]

        def num(index, default=0):
            try:
                return int(parts[index])
            except (IndexError, ValueError):
                return default

        if action == "plugin":
            if plugin_engine.handle_callback(self.plugins, self, chat_id,
                                             user, data):
                return
            return self.fallback(chat_id)
        if action == "menu":
            return self.show_menu(chat_id)
        if action == "more":
            return self.show_more(chat_id)
        if action == "paysupport":
            return self.show_paysupport(chat_id, user)
        if action == "doom":
            return self.send_doom_widget(chat_id)
        if action == "place_pick":
            country = self.db.one("SELECT * FROM countries WHERE id = ?",
                                  (num(1),))
            if not country:
                return self.fallback(chat_id)
            region = self.db.one("SELECT * FROM regions WHERE id = ?",
                                 (num(2),)) if num(2) else None
            city = self.db.one("SELECT * FROM cities WHERE id = ?",
                               (num(3),)) if num(3) else None
            return self.open_place(chat_id, {"country": country,
                                             "region": region, "city": city})
        if action == "nearby":
            return self.show_nearby(chat_id)
        if action == "nearby_radius":
            return self.ask_nearby_location(chat_id, user, num(1, 5))
        if action == "free_list":
            return self.show_free_list(chat_id)
        if action == "add_free":
            return self.add_listing_start(
                chat_id, user, prefill={"product_type": "free"})
        if action == "claim":
            return self.claim_free(chat_id, user, num(1))
        if action == "claim_taken":
            return self.mark_taken(chat_id, user, num(1))
        if action == "claim_reply":
            claim = self.db.free_claim(num(1))
            if not claim or claim["seller_id"] != user["id"]:
                return self.send(chat_id, "Заявка не найдена.",
                                 [self.back_row()])
            self.states[user["telegram_id"]] = {
                "step": "claim_reply", "claim_id": claim["id"]}
            return self.send(
                chat_id,
                "💬 Напишите ответ желающему забрать одним сообщением. "
                "Он придёт от бота, ваш контакт не покажется. "
                "⚠️ Точный домашний адрес лучше не отправлять.")
        if action == "add_share_location":
            state = self.states.get(user["telegram_id"]) or {}
            if state.get("step") != "add_coordinates":
                return self.ask_add_step(chat_id, user, "coordinates",
                                         "Сначала дойдите до шага локации.")
            return self.send_location_request(
                chat_id,
                "📍 Нажмите кнопку ниже, чтобы поделиться локацией.\n"
                "Для самовывоза сохраним только примерный район (~1 км), "
                "для платного места — точные координаты только для "
                "покупателя.")
        if action == "other_countries":
            return self.show_other_countries(chat_id)
        if action == "country":
            return self.show_cities(chat_id, num(1))
        if action == "region":
            return self.show_cities(chat_id, num(1), region_id=num(2))
        if action == "city":
            return self.show_categories(chat_id, num(1))
        if action == "cat":
            return self.show_listings(chat_id, num(1), num(2), page=num(3))
        if action == "listing":
            return self.show_listing(chat_id, num(1), user)
        if action == "author":
            return self.show_author_listings(chat_id, num(1), page=num(2))
        if action == "buy":
            return self.start_buy(chat_id, user, num(1))
        if action == "escrow_buy":
            return self.start_escrow_buy(chat_id, user, num(1))
        if action == "escrow_delivered":
            return self.escrow_delivered(chat_id, user, num(1))
        if action == "escrow_confirm":
            return self.escrow_confirm(chat_id, user, num(1))
        if action == "escrow_dispute":
            return self.escrow_dispute(chat_id, user, num(1))
        if action == "cryptobuy":
            return self.crypto_buy(chat_id, user, num(1),
                                   parts[2] if len(parts) > 2 else "USDT")
        if action == "cryptocheck":
            return self.crypto_check(chat_id, user, num(1))
        if action == "history":
            return self.show_history(chat_id, user)
        if action == "topup":
            return self.show_topup(chat_id)
        if action == "withdraw":
            return self.show_withdraw(chat_id, user)
        if action == "favorites":
            return self.show_favorites(chat_id, user)
        if action == "favorite" and len(parts) > 1:
            added = self.db.toggle_favorite(user["id"], int(parts[1]))
            return self.send(
                chat_id,
                "❤️ Добавлено в избранное. Сообщим о снижении цены."
                if added else "🤍 Убрано из избранного.",
                [[("❤️ Избранное", "favorites")], self.back_row()],
                edit=False)
        if action == "saved_searches":
            return self.show_saved_searches(chat_id, user)
        if action == "saved_search_add":
            self.states[user["telegram_id"]] = {
                "step": "saved_search_keyword", "draft": {}}
            return self.send(chat_id, "🔔 Ключевое слово одним сообщением "
                             "(например «велосипед» или «Днепр»). "
                             "«отмена» — назад.")
        if action == "saved_search_delete" and len(parts) > 1:
            self.db.delete_saved_search(int(parts[1]), user["id"])
            return self.show_saved_searches(chat_id, user)
        if action == "subscribe_author" and len(parts) > 1:
            author_id = int(parts[1])
            if author_id == user["id"]:
                return self.send(chat_id, "🙂 Это вы сами.",
                                 [self.back_row()])
            subscribed = self.db.toggle_subscription(user["id"], author_id)
            return self.send(
                chat_id,
                "👤 Подписка оформлена: новые объявления автора придут "
                "уведомлением." if subscribed else "Подписка отменена.",
                [self.back_row()], edit=False)
        if action == "offer" and len(parts) > 1:
            return self.start_offer(chat_id, user, int(parts[1]))
        if action == "offer_accept" and len(parts) > 1:
            return self.accept_offer(chat_id, user, int(parts[1]))
        if action == "offer_accept_counter" and len(parts) > 1:
            return self.accept_offer(chat_id, user, int(parts[1]),
                                     counter=True)
        if action == "offer_reject" and len(parts) > 1:
            offer = self.db.offer(int(parts[1]))
            if offer and offer["author_id"] == user["id"] and \
                    self.db.decide_offer(offer["id"], "rejected"):
                self.notify_user(
                    offer["buyer_telegram_id"],
                    f"💬 Продавец отклонил предложение "
                    f"{offer['amount_stars']} ⭐ по «"
                    f"{esc(truncate(offer['listing_title'], 60))}».")
                return self.send(chat_id, "❌ Предложение отклонено.",
                                 [self.back_row()], edit=False)
            return self.send(chat_id, "Предложение уже закрыто.",
                             [self.back_row()])
        if action == "offer_counter" and len(parts) > 1:
            offer = self.db.offer(int(parts[1]))
            if not offer or offer["author_id"] != user["id"]:
                return self.send(chat_id, "Предложение не найдено.",
                                 [self.back_row()])
            self.states[user["telegram_id"]] = {
                "step": "offer_counter_amount", "offer_id": offer["id"]}
            return self.send(chat_id, "↩️ Ваша контрцена в Stars числом?")
        if action == "hold" and len(parts) > 1:
            listing = self.db.listing(int(parts[1]))
            if not listing or listing["author_id"] == user["id"]:
                return self.send(chat_id, "Резерв недоступен.",
                                 [self.back_row()])
            hold = self.db.create_hold(listing["id"], user["id"], 48)
            if not hold:
                return self.send(chat_id, "⏳ Вещь уже в резерве у "
                                 "другого покупателя (до 48ч).",
                                 [self.back_row()])
            seller = self.db.one(
                "SELECT telegram_id FROM users WHERE id = ?",
                (listing["author_id"],))
            if seller:
                self.notify_user(
                    seller["telegram_id"],
                    f"⏳ «{esc(truncate(listing['title'], 60))}» "
                    "зарезервировали на 48 часов для самовывоза. "
                    "Связь — через бота.",
                    [[("✉️ Написать покупателю",
                       f"write_author:{user['id']}:{listing['id']}")]])
            return self.send(chat_id, "⏳ Зарезервировано за вами на "
                             "48 часов. Договоритесь о самовывозе через "
                             "бота.", [self.back_row()], edit=False)
        if action == "notify_toggle":
            fresh = self.db.one("SELECT notify_enabled FROM users "
                                "WHERE id = ?", (user["id"],)) or {}
            enabled = 0 if fresh.get("notify_enabled", 1) else 1
            self.db.execute(
                "UPDATE users SET notify_enabled = ? WHERE id = ?",
                (enabled, user["id"]))
            return self.send(chat_id, "🔔 Уведомления включены."
                             if enabled else "🔕 Уведомления выключены.",
                             [[("👤 Профиль", "profile")],
                              self.back_row()])
        if action == "custom_social_add":
            self.states[user["telegram_id"]] = {
                "step": "custom_social_name", "draft": {}}
            return self.send(chat_id, "🔗 Название соцсети одним "
                             "сообщением (например «Мой блог»). "
                             "«отмена» — назад.")
        if action == "custom_social_delete" and len(parts) > 1:
            self.db.delete_custom_social(int(parts[1]), user["id"])
            return self.show_socials_editor(chat_id, user)
        if action == "profile_emoji":
            self.states[user["telegram_id"]] = {
                "step": "profile_emoji", "draft": {}}
            return self.send(
                chat_id,
                "🎨 Пришлите свой эмодзи одним сообщением, свой стикер "
                "или custom emoji (если у вас Premium — сохраним его "
                "entity и покажем в профиле; без Premium обычный "
                "эмодзи/стикер). «отмена» — назад.")
        if action == "quick" and len(parts) > 1:
            return self.start_quick(chat_id, user, parts[1])
        if action == "quick_skip":
            state = self.states.get(user["telegram_id"]) or {}
            step = state.get("step")
            if step == "quick_photo":
                return self.quick_ask(chat_id, user, "quick_where")
            if step == "quick_where":
                return self.quick_ask(chat_id, user, "quick_price")
            return self.fallback(chat_id)
        if action == "quick_cancel":
            self.states.pop(user["telegram_id"], None)
            return self.send(chat_id, "❌ Быстрое добавление отменено.",
                             [self.back_row()])
        if action == "quick_delivery" and len(parts) > 1:
            state = self.states.get(user["telegram_id"]) or {}
            draft = state.setdefault("draft", {})
            draft["delivery"] = parts[1]
            if parts[1] in ("secret_text", "secret_photo"):
                return self.quick_ask(chat_id, user, "quick_secret")
            return self.quick_preview(chat_id, user)
        if action == "quick_publish":
            return self.quick_publish(chat_id, user)
        if action == "top":
            return self.show_top(chat_id, user)
        if action == "promote_start":
            return self.show_promote(chat_id, user)
        if action == "promote" and len(parts) > 1:
            return self.start_promotion(chat_id, user, int(parts[1]))
        if action == "verification":
            return self.show_verification(chat_id, user)
        if action == "verification_start":
            return self.start_verification(chat_id, user)
        if action == "report" and len(parts) > 3:
            return self.start_report(chat_id, user, parts[1],
                                     int(parts[2]), int(parts[3]))
        if action == "report_cat" and len(parts) > 4:
            return self.ask_report_text(chat_id, user, parts[1],
                                        int(parts[2]), int(parts[3]),
                                        parts[4])
        if action == "messages":
            return self.show_messages(chat_id, user)
        if action == "write_author" and len(parts) > 2:
            return self.start_relay(chat_id, user, int(parts[1]),
                                    int(parts[2]))
        if action == "thread" and len(parts) > 1:
            return self.show_thread(chat_id, user, int(parts[1]))
        if action == "relay_reply" and len(parts) > 1:
            conv = self.db.conversation(int(parts[1]))
            if conv and user["id"] in (conv["user_a_id"],
                                        conv["user_b_id"]):
                self.states[user["telegram_id"]] = {
                    "step": "relay_text", "conversation_id": conv["id"]}
                return self.send(chat_id, "✉️ Напишите ответ одним "
                                 "сообщением. «отмена» — назад.")
            return
        if action == "relay_block" and len(parts) > 1:
            self.db.block_user(user["id"], int(parts[1]))
            return self.send(chat_id, "⛔ Собеседник заблокирован: "
                             "сообщения больше не будут приходить.",
                             [[("💬 Сообщения", "messages")],
                              self.back_row()])
        if action == "profile":
            return self.show_profile(chat_id, user)
        if action == "lang":
            lang = parts[1] if len(parts) > 1 else "ru"
            if lang in ("ru", "en", "uk", "sk"):
                self.db.execute("UPDATE users SET language = ? WHERE id = ?",
                                (lang, user["id"]))
                self._lang[chat_id] = lang
            return self.show_profile(chat_id, user)
        if action == "roles":
            return self.show_roles(chat_id, user)
        if action == "role":
            role = parts[1] if len(parts) > 1 else "author"
            if role not in ("author", "seller"):
                return self.show_roles(chat_id, user)
            return self.show_role_menu(chat_id, user, role)
        if action == "role_sort":
            role = parts[1] if len(parts) > 1 else "author"
            sort = parts[2] if len(parts) > 2 else "income"
            if role not in ("author", "seller"):
                return self.show_roles(chat_id, user)
            return self.show_role_menu(chat_id, user, role, sort=sort)
        if action == "seller_orders":
            return self.show_seller_orders(chat_id, user)
        if action == "seller_moderation":
            return self.show_seller_moderation(chat_id, user)
        if action == "add_seller":
            return self.add_listing_start(
                chat_id, user, prefill={"product_type": "physical"})
        if action == "profile_socials":
            return self.show_socials_editor(chat_id, user)
        if action == "social_set":
            field = parts[1] if len(parts) > 1 else ""
            if field not in SOCIAL_FIELDS:
                return self.show_socials_editor(chat_id, user)
            self.states[user["telegram_id"]] = {"step": "profile_social",
                                                "field": field}
            return self.send(chat_id, f"{SOCIAL_LABELS[field]}: напишите username "
                             "или ссылку одним сообщением. «-» — очистить, "
                             "«отмена» — назад:")
        if action == "affiliate":
            return self.show_affiliate(chat_id, user)
        if action == "profile_instagram":
            self.states[user["telegram_id"]] = {"step": "profile_instagram"}
            return self.send(chat_id, "📸 Напишите ваш Instagram username "
                             "(например <code>@my_places</code>) или ссылку. "
                             "«-» — очистить, «отмена» — назад:")
        if action == "expedite":
            return self.start_expedite(chat_id, user, num(1))
        if action == "promotions":
            return self.show_promotions(chat_id, user)
        if action == "discounts":
            return self.show_discounts(chat_id)
        if action == "coupons":
            return self.show_coupons(chat_id, user)
        if action == "balance_history":
            return self.show_balance_history(chat_id, user)
        if action == "reviews":
            return self.show_reviews(chat_id)
        if action == "reviews_listing":
            return self.show_reviews(chat_id, listing_id=num(1))
        if action == "personal_bot":
            if self.is_child:
                return self.fallback(chat_id)
            return self.show_personal_bot(chat_id, user)
        if action == "partnership":
            if self.is_child:
                return self.fallback(chat_id)
            return self.show_partnership(chat_id, user)
        if action == "ads":
            if self.is_child:
                return self.fallback(chat_id)
            return self.show_ads(chat_id)
        if action == "support":
            return self.show_support(chat_id, user)
        if action == "terms":
            return self.send(chat_id, TERMS_TEXT.format(
                ttl=self.ttl()), [self.back_row()])
        if action == "promo":
            self.states[user["telegram_id"]] = {"step": "promo_code"}
            return self.send(chat_id, "🎁 Напишите промокод одним сообщением:")
        if action in ("visit_skip", "review_rate"):
            purchase = self.db.one("SELECT * FROM purchases WHERE id = ?",
                                   (num(1),))
            if not purchase or purchase["buyer_id"] != user["id"]:
                return self.send(chat_id, "Эта покупка не ваша.",
                                 [self.back_row()])
            if action == "visit_skip":
                self.states.pop(user["telegram_id"], None)
                return self.ask_review(chat_id, purchase["id"])
            rating = num(2)
            if not (1 <= rating <= 5):
                return self.ask_review(chat_id, purchase["id"])
            self.states[user["telegram_id"]] = {
                "step": "review_text", "purchase_id": purchase["id"],
                "rating": rating}
            return self.send(chat_id, "Напишите короткий отзыв одним сообщением "
                             "(или «-», чтобы оставить только оценку):")
        if action == "add":
            return self.add_listing_start(chat_id, user)
        if action == "add_here":
            prefill = {}
            if num(1):
                prefill["country_id"] = num(1)
            if num(2):
                prefill["city_id"] = num(2)
            if num(3):
                prefill["category_id"] = num(3)
            return self.add_listing_start(chat_id, user, prefill=prefill)
        if action == "add_type":
            return self.add_listing_type(
                chat_id, user, parts[1] if len(parts) > 1 else "")
        if action == "add_country":
            return self.add_listing_country(chat_id, user, num(1))
        if action == "add_city":
            return self.add_listing_city(chat_id, user, num(1))
        if action == "add_cat":
            return self.add_listing_category(chat_id, user, num(1))
        if action == "add_region":
            return self.add_listing_region(chat_id, user, num(1))
        if action == "add_city_custom":
            return self.ask_add_step(chat_id, user, "city_custom")
        if action == "add_difficulty":
            key = parts[1] if len(parts) > 1 else ""
            if key not in self.DIFFICULTY:
                return self.ask_add_step(chat_id, user, "difficulty",
                                         "Выберите сложность кнопкой.")
            self.states.setdefault(user["telegram_id"], {"draft": {}})[
                "draft"]["difficulty"] = self.DIFFICULTY[key]
            return self._add_next(chat_id, user, "difficulty")
        if action == "add_access":
            key = parts[1] if len(parts) > 1 else ""
            if key not in self.ACCESS:
                return self.ask_add_step(chat_id, user, "access",
                                         "Выберите статус доступа кнопкой.")
            self.states.setdefault(user["telegram_id"], {"draft": {}})[
                "draft"]["access_status"] = self.ACCESS[key]
            return self._add_next(chat_id, user, "access")
        if action == "add_secret_start":
            state = self.states.setdefault(user["telegram_id"], {"draft": {}})
            state.setdefault("draft", {})["wants_secret"] = 1
            return self.ask_add_step(chat_id, user, "secret")
        if action == "add_secret_release":
            value = parts[1] if len(parts) > 1 else "on_payment"
            if value not in ("on_payment", "on_confirm"):
                return self.ask_add_step(chat_id, user, "secret_release",
                                         "Выберите кнопкой ниже.")
            self.states.setdefault(user["telegram_id"], {"draft": {}})[
                "draft"]["secret_release"] = value
            return self._add_next(chat_id, user, "secret_release")
        if action == "add_visibility":
            vis = parts[1] if len(parts) > 1 else "main"
            if vis not in ("main", "personal", "both"):
                return self.ask_add_step(chat_id, user, "visibility",
                                         "Выберите витрину кнопкой.")
            self.states.setdefault(user["telegram_id"], {"draft": {}})[
                "draft"]["visibility"] = vis
            return self.ask_add_step(chat_id, user, "preview")
        if action == "add_skip":
            state = self.states.get(user["telegram_id"]) or {}
            current = str(state.get("step") or "").removeprefix("add_")
            draft = state.setdefault("draft", {})
            if current == "photo":
                draft["photos"] = []
            elif current == "best_time":
                draft["best_time"] = ""
            elif current == "coordinates" and draft.get(
                    "product_type") in ("physical", "service"):
                draft["coordinates_text"] = ""
                draft.pop("latitude", None)
                draft.pop("longitude", None)
            elif current == "secret":
                draft["secret_text"] = ""
            elif current == "secret_photo":
                draft["secret_photo"] = ""
            else:
                return self.ask_add_step(chat_id, user, current or "type",
                                         "Этот шаг пропустить нельзя.")
            return self._add_next(chat_id, user, current)
        if action == "add_back":
            return self.add_back(chat_id, user)
        if action == "add_cancel":
            return self.add_cancel(chat_id, user)
        if action == "add_confirm":
            state = self.states.get(user["telegram_id"]) or {}
            return self.finish_add_listing(chat_id, user,
                                           state.get("draft") or {})
        return self.fallback(chat_id)

    def handle_managed_bot(self, update: dict):
        """A user created a personal (managed) bot through our deep link.

        The child token is stored only encrypted; without
        TOKEN_ENCRYPTION_KEY it is not stored at all and the shop stays
        offline until the platform owner configures the key.
        """
        managed = update.get("managed_bot") or {}
        owner_tg = managed.get("user") or {}
        bot_info = managed.get("bot") or {}
        owner = self.user(owner_tg) if owner_tg.get("id") else None
        token = ""
        if bot_info.get("id"):
            try:
                # user_id here is the managed bot's own id, not the owner's.
                result = self.api.get_managed_bot_token(bot_info["id"])
                token = result if isinstance(result, str) else (result or {}).get("token", "")
            except TelegramError as exc:
                print(f"[bot] getManagedBotToken failed: {exc}")
        stored = ""
        if token and self.cipher:
            stored = self.cipher.encrypt(token)
        elif token:
            print("[bot] TOKEN_ENCRYPTION_KEY not set: child-bot token "
                  "NOT stored, personal shop stays offline")
        managed_bot_id = self.db.register_managed_bot(
            owner_user_id=owner["id"] if owner else None,
            bot_telegram_id=bot_info.get("id"),
            username=bot_info.get("username", ""),
            name=bot_info.get("first_name", ""),
            token=stored,
        )
        shop_id = None
        if owner:
            existing = [sh for sh in self.db.shops(owner_id=owner["id"])
                        if sh.get("managed_bot_id") == managed_bot_id]
            if existing:
                shop_id = existing[0]["id"]
            else:
                shop_id = self.db.create_shop(
                    owner_id=owner["id"], managed_bot_id=managed_bot_id,
                    template="places",
                    name=bot_info.get("first_name") or "Мой магазин мест",
                )
        started = False
        if token and self.cipher and shop_id and self.children:
            started = self.children.start_one({
                "shop_id": shop_id,
                "shop_name": bot_info.get("first_name") or "Мой магазин мест",
                "managed_bot_id": managed_bot_id,
                "bot_username": bot_info.get("username", ""),
                "stored_token": stored,
            })
        if owner_tg.get("id"):
            state = ("уже запущен как ваш магазин мест" if started else
                     "зарегистрирован; запуск магазина ждёт настройки "
                     "владельца площадки")
            self.send(owner_tg["id"],
                      f"🤖 Ваш персональный бот @{esc(bot_info.get('username', ''))} "
                      f"{state}. Добавляйте места прямо в нём кнопкой "
                      "«Добавить товар или место».",
                      [self.back_row()])

    def recover_child_tokens(self) -> int:
        """Fetch+encrypt tokens for registered personal bots that have none
        (e.g. created while getManagedBotToken was called with the wrong id,
        or before TOKEN_ENCRYPTION_KEY was configured)."""
        if self.is_child or not self.cipher:
            return 0
        recovered = 0
        rows = self.db.query(
            "SELECT id, bot_telegram_id, username FROM managed_bots "
            "WHERE (token = '' OR token IS NULL) AND bot_telegram_id IS NOT NULL")
        for row in rows:
            try:
                result = self.api.get_managed_bot_token(row["bot_telegram_id"])
                token = result if isinstance(result, str) else \
                    (result or {}).get("token", "")
            except TelegramError as exc:
                print(f"[child] @{row['username']}: token recovery failed: {exc}")
                continue
            if token:
                self.db.update_managed_bot_token(
                    row["id"], self.cipher.encrypt(token))
                recovered += 1
                print(f"[child] @{row['username']}: token recovered, "
                      "shop will start")
        return recovered

    def handle_update(self, update: dict):
        if "message" in update:
            self.handle_message(update["message"])
        elif "callback_query" in update:
            self.handle_callback(update["callback_query"])
        elif "pre_checkout_query" in update:
            self.handle_pre_checkout(update["pre_checkout_query"])
        elif "managed_bot" in update:
            self.handle_managed_bot(update)

    def stop(self):
        self._stop.set()
        if self.children:
            self.children.stop_all()

    def run(self):
        me = self.api.get_me()
        label = self.shop_name or me.get("username")
        print(f"[bot] @{me.get('username')} ({label}) polling…")
        if not self.is_child and not self.config.manager_bot_username:
            self.config.manager_bot_username = me.get("username", "")
        if self.children:
            self.recover_child_tokens()
            self.children.start_existing()
        threading.Thread(target=self._sweep_loop, daemon=True).start()
        self.sweep_expired_orders()
        offset = None
        while not self._stop.is_set():
            try:
                updates = self.api.get_updates(offset=offset, timeout=25)
            except TelegramError as exc:
                print(f"[bot] getUpdates failed: {exc}; retry in 5s")
                time.sleep(5)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    self.handle_update(update)
                except Exception as exc:  # one bad update must not kill the bot
                    print(f"[bot] update {update.get('update_id')} failed: {exc}")


class ChildBotManager:
    """Runs registered personal-shop bots as polling threads in-process.

    One child failing (bad token, network) never takes the main bot down.
    Tokens are decrypted in memory only, from their encrypted DB form;
    legacy plaintext tokens from the early prototype are migrated to the
    encrypted form on startup when a key is configured.
    """

    def __init__(self, parent: Bot):
        self.parent = parent
        self._workers: dict[int, tuple[Bot, threading.Thread]] = {}
        self._lock = threading.Lock()

    def start_existing(self) -> int:
        started = 0
        for row in self.parent.db.active_managed_shops():
            if self.start_one(row):
                started += 1
        return started

    def _decrypt(self, row: dict) -> str:
        stored = row.get("stored_token") or ""
        cipher = self.parent.cipher
        if not stored:
            return ""
        if not cipher:
            print(f"[child] shop {row['shop_id']}: TOKEN_ENCRYPTION_KEY "
                  "not set, personal bot not started")
            return ""
        if not is_encrypted(stored):
            # Legacy plaintext from the first prototype: encrypt in place.
            self.parent.db.update_managed_bot_token(
                row["managed_bot_id"], cipher.encrypt(stored))
            print(f"[child] shop {row['shop_id']}: migrated token to "
                  "encrypted storage")
            return stored
        return cipher.decrypt(stored)

    def start_one(self, row: dict, run_async: bool = True) -> bool:
        managed_bot_id = row["managed_bot_id"]
        with self._lock:
            existing = self._workers.get(managed_bot_id)
            if existing and existing[1].is_alive():
                return True
        try:
            token = self._decrypt(row)
        except TokenEncryptionError as exc:
            print(f"[child] shop {row.get('shop_id')}: {exc}")
            return False
        if not token:
            return False
        config = dataclasses.replace(self.parent.config, bot_token=token,
                                     telegram_connector="")
        child = Bot(config, self.parent.db,
                    api=self.parent.api_factory(token),
                    shop_id=row["shop_id"],
                    shop_name=row.get("shop_name") or row.get("bot_name") or "",
                    api_factory=self.parent.api_factory)
        if not run_async:
            with self._lock:
                self._workers[managed_bot_id] = (child, threading.Thread())
            return True

        def _run():
            try:
                child.run()
            except Exception as exc:  # isolate child failures
                print(f"[child] @{row.get('bot_username')} stopped: {exc}")

        thread = threading.Thread(
            target=_run, daemon=True,
            name=f"child-bot-{row.get('bot_username') or managed_bot_id}")
        with self._lock:
            self._workers[managed_bot_id] = (child, thread)
        thread.start()
        return True

    def stop_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
        for child, _thread in workers:
            child.stop()

    def running_shop_ids(self) -> list[int]:
        with self._lock:
            return [bot.shop_id for bot, _t in self._workers.values()]
