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
from datetime import date, timedelta
from urllib.parse import quote

from .config import Config
from .crypto import TokenCipher, TokenEncryptionError, is_encrypted
from .db import Database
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
)
from . import promos as promo_engine
from .payments import (PaymentProviderDisabled, PaymentRequest,
                       is_digital_listing, provider_for)
from .setup_wizard import current_template, feature_enabled, sells_physical
from .templates import BUSINESS_TEMPLATES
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
    "other_countries": {"ru": "🌍 Другие страны", "en": "🌍 Other countries"},
    "add_place": {"ru": "✨➕ Добавить место", "en": "✨➕ Add a place"},
    "promotions": {"ru": "🎁 Акции и приведи друга",
                   "en": "🎁 Promotions & invite a friend"},
    "personal_bot": {"ru": "🤖 Персональный бот", "en": "🤖 Personal bot"},
    "roles": {"ru": "🎨 Я автор / 🛍 Я продавец",
              "en": "🎨 I'm an author / 🛍 I'm a seller"},
    "profile": {"ru": "👤 Профиль", "en": "👤 Profile"},
    "more": {"ru": "ℹ️ Ещё", "en": "ℹ️ More"},
    "support": {"ru": "🆘 Поддержка", "en": "🆘 Support"},
    "choose_country": {"ru": "🌍 Выберите страну или раздел:",
                       "en": "🌍 Choose a country or section:"},
    "verified": {"ru": "✅ Верифицировано площадкой (координаты проверены)",
                 "en": "✅ Verified by the marketplace (coordinates checked)"},
    "unverified": {"ru": "⏳ Не верифицировано", "en": "⏳ Not verified"},
    "published": {"ru": "🗓 Опубликовано", "en": "🗓 Published"},
    "buy_coords": {"ru": "🛒 Купить координаты", "en": "🛒 Buy coordinates"},
    "price_coords": {"ru": "💰 Цена открытия координат",
                     "en": "💰 Price to unlock coordinates"},
    "empty_first": {"ru": "🌱 Здесь пока пусто — стань первым ✨➕",
                    "en": "🌱 Nothing here yet — be the first ✨➕"},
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
        self.states: dict[int, dict] = {}  # telegram_id -> dialog state
        self._rate: dict[tuple[int, str], deque] = {}
        # chat_id -> message_id of the last navigation message to replace
        self._nav: dict[int, int] = {}
        # chat_id -> callback data of the screen the user is on, so a
        # misunderstood message never throws them back to the main menu.
        self._context: dict[int, str] = {}
        self._lang: dict[int, str] = {}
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
            if user.get("language") in ("ru", "en") else "ru"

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
                return self.api.edit_message_text(chat_id, target, text, markup)
            except TelegramError:
                # Photo message / too old / unchanged: delete and resend.
                try:
                    self.api.delete_message(chat_id, target)
                except TelegramError:
                    pass
        try:
            return self.api.send_message(chat_id, text, markup)
        except TelegramError as exc:
            print(f"[bot] send_message failed: {exc}")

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
                    [("🏠 Меню", "menu"), ("✨➕ Добавить место", "add:start")]]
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
        if not self.is_child:
            if feature_enabled(self.db, "promotions"):
                rows.append([(self.t("promotions", chat_id), "promotions")])
            if feature_enabled(self.db, "personal_bot"):
                rows.append([(self.t("personal_bot", chat_id), "personal_bot")])
        if feature_enabled(self.db, "roles"):
            rows.append([(self.t("roles", chat_id), "roles")])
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
        lines = ["🎨🛍 <b>Автор или продавец?</b>",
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
            rows = [[("✨➕ Добавить место", "add:start")],
                    [("💰 Баланс и вывод", "withdraw")]]
        else:
            rows = [[("✨➕ Добавить товар/услугу", "add_seller")],
                    [("🧾 Заказы", "seller_orders"),
                     ("🕵 Модерация моих объявлений", "seller_moderation")],
                    [("💰 Баланс и вывод", "withdraw")]]
        rows.append([("📊 По доходу", f"role_sort:{role}:income"),
                     ("🗓 По дате", f"role_sort:{role}:date"),
                     ("⭐ По рейтингу", f"role_sort:{role}:rating")])
        rows.append([("🎨 Я автор / 🛍 Я продавец", "roles")])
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
        ig_line = ("🌐 Соцсети: " + " · ".join(filled) if filled else
                   "🌐 Соцсети: не указаны (по умолчанию пусто)")
        share = ("https://t.me/share/url?url=" + quote(link, safe="")
                 + "&text=" + quote(
                     "📍 Красивые места и координаты за Stars — заходи!", safe=""))
        pending = [l for l in self.db.listings(
            author_id=user["id"], status="pending",
            shop_id=self.catalog_shop_id)]
        lines = [
            "👤 <b>Профиль</b>", ig_line, "",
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
        lines.append(f"🌐 Язык / Language: {'English' if lang_now == 'en' else 'Русский'} "
                     "(меню и карточка; диалоги пока по-русски)")
        rows = [[("🌐 English" if lang_now != "en" else "🌐 Русский",
                  "lang:en" if lang_now != "en" else "lang:ru")],
                [("🎨 Я автор / 🛍 Я продавец", "roles")],
                [("📤 Поделиться ссылкой", share)],
                [("📜 История покупок", "history"),
                 ("💰 Баланс и вывод", "withdraw")],
                [("📒 История балансов", "balance_history"),
                 ("⭐ Пополнение Stars", "topup")],
                [("🎟 Купоны", "coupons"),
                 ("🎁 Активировать промо", "promo:activate")],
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

    def maybe_create_sticker_pack(self, tg_user_id: int):
        """Create the pack when the configured owner first talks to the bot
        (sticker sets need an owner user_id). No-op for everyone else."""
        if self.is_child or not self.config.owner_telegram_id:
            return
        if tg_user_id != self.config.owner_telegram_id:
            return
        if self.setting("sticker_welcome_id"):
            return
        username = self.config.manager_bot_username
        if not username:
            try:
                username = self.api.get_me().get("username", "")
                self.config.manager_bot_username = username
            except TelegramError:
                return
        ensure_sticker_pack(self.api, self.db, tg_user_id, username)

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
                 "Кнопки в карточке автора и магазина показываются только "
                 "для заполненных полей. По умолчанию всё пусто."]
        rows = []
        for field in SOCIAL_FIELDS:
            value = fresh.get(field) or ""
            lines.append(f"{SOCIAL_LABELS[field]}: {esc(value) if value else '—'}")
            rows.append([(f"✏️ {SOCIAL_LABELS[field]}", f"social_set:{field}")])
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
                "стань первым ✨➕ Добавьте своё место, или загляните в "
                "другую страну.",
                [[("✨➕ Добавить место", f"add_here:{country_id}:0:0")],
                 self.back_row()])
        for c in cities:
            n = self.db.approved_count("city_id", c["id"],
                                       shop_id=self.catalog_shop_id)
            rows.append([(f"🏙 {c['name']} · {fill_mark(n)}", f"city:{c['id']}")])
        rows.append([("✨➕ Добавить место", f"add_here:{country_id}:0:0")])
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
        rows.append([("✨➕ Добавить место",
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
                f"{crumb}\n\n🌱 Здесь пока пусто — стань первым ✨➕\n"
                "Добавьте своё место в этот город и категорию, или "
                "посмотрите другой город.",
                [[("✨➕ Добавить место", add_data)],
                 self.back_row(f"city:{city_id}")])
        rows, page, pages = self._page_rows(
            listings, page,
            lambda l: [(f"{category_emoji(l.get('category_slug'))} "
                        f"{'✅ ' if l.get('is_verified') else ''}"
                        f"{truncate(l['title'], 42)} — {l['price_stars']} ⭐",
                        f"listing:{l['id']}")],
            lambda pg: f"cat:{city_id}:{category_id}:{pg}")
        rows.append([("✨➕ Добавить место", add_data)])
        rows.append(self.back_row(f"city:{city_id}"))
        self.send(chat_id,
                  f"{crumb}\n\n📍 <b>Места ({len(listings)}):</b> нажмите "
                  "карточку, чтобы посмотреть фото и описание 👀", rows)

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
        button_price = f"{discounted} ⭐"
        author = ("@" + listing["author_username"]) if listing["author_username"] \
            else listing["author_name"]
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
            + (f"\n📸 Instagram: <a href='{instagram_url(listing.get('author_instagram') or '')}'>"
               f"@{esc(normalize_instagram(listing.get('author_instagram') or ''))}</a>"
               if normalize_instagram(listing.get('author_instagram') or "") else "")
            + f"{details_text}"
            + f"\n\n{esc(truncate(listing['description'], 600))}"
            + (f"\n\n{self.t('published', chat_id)}: {esc(published)}" if published else "")
            + (f" · ⭐ последний отзыв: {esc(last_review)}" if last_review
               else " · ⭐ отзывов пока нет")
            + f"\n{self.t('price_coords', chat_id)}: {price_text}"
        )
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
            author_socials = {f: listing.get(f"author_{f}") or ""
                              for f in SOCIAL_FIELDS}
            sbuttons = social_buttons(author_socials)
            for i in range(0, len(sbuttons), 2):
                rows.append(sbuttons[i:i + 2])
            rows.append(self.back_row(
                f"cat:{listing['city_id']}:{listing['category_id'] or 0}"
                if listing["city_id"] else "menu"))
            photos = listing["photos"]
            try:
                if photos:
                    self.api.send_photo(chat_id, photos[0], caption,
                                        inline_keyboard(rows))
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
        author_socials = {f: listing.get(f"author_{f}") or ""
                          for f in SOCIAL_FIELDS}
        sbuttons = social_buttons(author_socials)
        for i in range(0, len(sbuttons), 2):
            rows.append(sbuttons[i:i + 2])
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
                self.api.send_photo(chat_id, photos[0], caption, inline_keyboard(rows))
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
        name = ("@" + author["author_username"]) if author["author_username"] \
            else author["author_name"]
        rows, page, pages = self._page_rows(
            listings, page,
            lambda l: [(f"{category_emoji(l.get('category_slug'))} "
                        f"{'✅ ' if l.get('is_verified') else ''}"
                        f"{truncate(l['title'], 42)} — {l['price_stars']} ⭐",
                        f"listing:{l['id']}")],
            lambda pg: f"author:{author_id}:{pg}")
        author_socials = {f: author.get(f"author_{f}") or ""
                          for f in SOCIAL_FIELDS}
        sbuttons = social_buttons(author_socials)
        for i in range(0, len(sbuttons), 2):
            rows.append(sbuttons[i:i + 2])
        rows.append(self.back_row())
        ig = normalize_instagram(author.get("author_instagram") or "") or ""
        ig_line = (f"\n📸 Instagram: <a href='{instagram_url(ig)}'>@{esc(ig)}</a>" if ig else "")
        self.send(chat_id, f"👤 <b>Места автора {esc(name)}</b> "
                  f"({len(listings)}):{ig_line}", rows)


    def start_buy(self, chat_id: int, user: dict, listing_id: int):
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing) or listing["status"] != "approved":
            return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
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
        if payload.get("kind") == "expedited_moderation":
            return self.handle_expedited_payment(chat_id, user, payment, payload)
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
        self.send(
            chat_id,
            f"🎉 <b>Готово! Координаты открыты</b> ⭐\n"
            f"{category_emoji(listing.get('category_slug'))} "
            f"<b>{esc(listing['title'])}</b>\n\n"
            f"🧭 <b>Координаты:</b> <code>{esc(listing['coordinates_text'])}</code>\n\n"
            f"{esc(listing['full_details'])}\n\n"
            f"🌿 {eco_note(listing['category_slug'])}",
        )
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
                         f"{esc(truncate(campaign['description'], 80))}")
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
        if not coupons:
            return self.send(chat_id, "У вас пока нет купонов. Активируйте промокод "
                             "в меню.", [self.back_row()])
        lines = ["🎟 <b>Ваши купоны</b>"]
        for c in coupons:
            state = "использован" if c["used_at"] else "активен"
            lines.append(f"• {esc(c['code'])} — −{c['discount_percent']}% ({state})")
        self.send(chat_id, "\n".join(lines), [self.back_row()])

    def show_balance_history(self, chat_id: int, user: dict):
        balance = self.db.balance(user["id"])
        entries = self.db.ledger_of(user["id"])
        lines = [f"📒 <b>История балансов</b>\nТекущий баланс: {balance} ⭐"]
        if not entries:
            lines.append("Операций пока нет. Продавайте свои места — кнопка "
                         "«Добавить место».")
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
            rows.append([("✨➕ Создать персонального бота", link)])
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
        return (self.ADD_STEPS_DIGITAL
                if draft.get("product_type", "digital") == "digital"
                else self.ADD_STEPS_PHYSICAL)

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
        head = f"✨➕ <b>Новое место</b> · Шаг {pos} из {len(steps)}\n"
        if error:
            head += f"⚠️ {error}\n"
        nav = self._add_nav_rows(draft, step)
        if step == "type":
            rows = [
                [("🧭 Цифровой товар (координаты/гайд)", "add_type:digital")],
                [("📦 Физический товар", "add_type:physical")],
                [("🧑‍🏫 Реальная услуга (экскурсия, фотосессия)", "add_type:service")],
            ] + nav
            return self.send(
                chat_id, head + "Что продаёте?\n"
                "🧭 Место — оплата Stars. 📦 Товар/услуга — после модерации.", rows)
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
            if draft.get("product_type") in ("physical", "service"):
                return self.send(
                    chat_id, head + "Детали для покупателя одним сообщением: "
                    "передача товара, место и условия услуги (точный адрес — "
                    "только если это безопасно):", nav)
            return self.send(
                chat_id, head + "🧭 Точные координаты (их увидит только "
                "покупатель после оплаты и модератор при проверке):\n"
                "• парой чисел: <code>50.4501, 30.5234</code>\n"
                "• или ссылкой Google Maps на точку.", nav)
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
            country = self.db.one("SELECT * FROM countries WHERE id = ?",
                                  (draft.get("country_id") or 0,))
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
        if step == "visibility":
            personal = self.personal_shop(user)
            if not personal and not self.is_child:
                draft.setdefault("visibility", "main")
                return self.ask_add_step(chat_id, user, "preview")
            rows = [[("🌍 Только главный маркетплейс", "add_visibility:main")],
                    [("🤖 Только мой персональный магазин",
                      "add_visibility:personal")],
                    [("🌍🤖 И там, и там", "add_visibility:both")]]
            return self.send(
                chat_id, head + "Где публиковать? Можно не публиковать на "
                "главном маркетплейсе, а только в своём персональном боте.",
                rows + nav)
        if step == "preview":
            return self.send(chat_id, head + self._add_preview_text(draft),
                             [[("✅ Отправить на модерацию", "add_confirm")]]
                             + nav)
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
        if draft.get("product_type") in ("physical", "service"):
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
        vis = {"main": "🌍 главный маркетплейс",
               "personal": "🤖 только мой персональный магазин",
               "both": "🌍🤖 главный + мой магазин"}.get(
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
        if product_type not in ("digital", "physical", "service"):
            return self.ask_add_step(chat_id, user, "type",
                                     "Выберите тип товара кнопкой ниже.")
        state = self.states.setdefault(user["telegram_id"], {"draft": {}})
        draft = state.setdefault("draft", {})
        draft["product_type"] = product_type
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
        required = ("country_id", "category_id", "title", "coordinates_text")
        if draft.get("product_type") in ("physical", "service"):
            required += ("price_amount",)
        else:
            required += ("price_stars",)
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
            title=draft["title"], district=draft.get("district", ""),
            description=draft.get("description", ""),
            price_stars=draft.get("price_stars") or country["min_price_stars"],
            coordinates_text=draft.get("coordinates_text", ""),
            full_details=draft.get("full_details", ""),
            best_time=draft.get("best_time", ""),
            difficulty=draft.get("difficulty", ""),
            access_status=draft.get("access_status", ""),
            photo_urls=draft.get("photos", []), status="pending",
            product_type=draft.get("product_type", "digital"),
            price_amount=draft.get("price_amount", ""),
            price_currency=draft.get("price_currency", "USD"),
        )
        # Register the matching role automatically.
        self.db.set_user_role(
            user["id"],
            "author" if draft.get("product_type") == "digital" else "seller")
        self.states.pop(user["telegram_id"], None)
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
        self.send(chat_id, text, rows, edit=False)

    # ------------------------------------------------------------ dialogs
    def handle_text(self, chat_id: int, user: dict, text: str):
        state = self.states.get(user["telegram_id"])
        if not state:
            if self.show_place_search(chat_id, text):
                return
            return self.fallback(chat_id)
        step = state.get("step")
        draft = state.setdefault("draft", {})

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
            self.send_sticker(chat_id, "partner")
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
                self.db.add_review(
                    purchase, rating,
                    "" if text.strip() == "-"
                    else redact_coordinates(text.strip()[:500]))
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
                    draft["coordinates_text"] = value[:500]
                else:
                    coords = parse_coordinates(value)
                    if not coords:
                        return self.ask_add_step(
                            chat_id, user, "coordinates",
                            "Не распознал координаты. Пример: "
                            "50.4501, 30.5234 или ссылка Google Maps "
                            "на точку (короткие goo.gl не подойдут).")
                    draft["coordinates_text"] = f"{coords[0]:.6f}, {coords[1]:.6f}"
                return self._add_next(chat_id, user, "coordinates")
            if current == "best_time":
                draft["best_time"] = "" if value == "-" else value[:200]
                return self._add_next(chat_id, user, "best_time")
            if current == "price":
                if draft.get("product_type") in ("physical", "service"):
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
        if message.get("photo"):
            # Media lives in Telegram: store only the file_id, not the file.
            state = self.states.get(user["telegram_id"]) or {}
            if state.get("step") == "add_photo":
                file_id = message["photo"][-1]["file_id"]
                state.setdefault("draft", {})["photos"] = [file_id]
                return self._add_next(chat_id, user, "photo")
            if str(state.get("step") or "").startswith("add_"):
                return self.ask_add_step(
                    chat_id, user,
                    str(state["step"]).removeprefix("add_"),
                    "Фото нужно будет на шаге фото-превью; сейчас другой шаг.")
            return self.fallback(chat_id)
        text = (message.get("text") or "").strip()[:4000]
        command = text.split()[0].split("@")[0] if text.startswith("/") else ""
        if command in ("/start", "/menu"):
            self.states.pop(user["telegram_id"], None)
            self.maybe_create_sticker_pack(user["telegram_id"])
            self.send_sticker(chat_id, "welcome")
            greeting = self.setting(
                "greeting",
                "👋 Красивые места от авторов. 👀 Превью бесплатно, "
                "🧭 координаты — за Stars ⭐.\n"
                "Напишите город текстом или выберите страну 👇")
            logo = self.setting("logo_url")
            if logo:
                try:
                    self.api.send_photo(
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

        if action == "menu":
            return self.show_menu(chat_id)
        if action == "more":
            return self.show_more(chat_id)
        if action == "paysupport":
            return self.show_paysupport(chat_id, user)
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
        if action == "profile":
            return self.show_profile(chat_id, user)
        if action == "lang":
            lang = parts[1] if len(parts) > 1 else "ru"
            if lang in ("ru", "en"):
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
                      "«Добавить место».",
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
