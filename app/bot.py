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
from datetime import date

from .config import Config
from .crypto import TokenCipher, TokenEncryptionError, is_encrypted
from .db import Database
from .logic import (
    apply_discount,
    category_descendant_ids,
    eco_note,
    flatten_categories,
    managed_bot_link,
    split_payment,
    suggest_bot_username,
    validate_price,
    visit_warning,
)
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
    "• Баланс автора ведётся внутри бота в Stars; реальная выплата делается "
    "владельцем площадки вне Telegram после заявки на вывод и проверки.\n"
    "• Возврат возможен, если координаты неверны или место недоступно вопреки "
    "описанию: напишите в /paysupport.\n"
    "• Берегите места: не мусорьте и не оставляйте следов."
)

PAYSUPPORT_TEXT = (
    "💳 <b>Поддержка по платежам</b>\n\n"
    "Если оплата прошла, а карточка не открылась, или координаты неверны — "
    "напишите {support} и укажите название места и дату оплаты. "
    "Возврат Stars делается ботом после проверки."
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
        self.api = api or TelegramAPI(config.bot_token)
        self.shop_id = shop_id
        self.shop_name = shop_name
        self.is_child = shop_id is not None
        self.api_factory = api_factory or (lambda token: TelegramAPI(token))
        self.cipher = (TokenCipher.from_env(config.token_encryption_key)
                       if config.token_encryption_key else None)
        self.children = ChildBotManager(self) if not self.is_child else None
        self.states: dict[int, dict] = {}  # telegram_id -> dialog state
        self._stop = threading.Event()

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

    def send(self, chat_id: int, text: str, rows: list | None = None):
        markup = inline_keyboard(rows) if rows else None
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
            return int(self.setting("reservation_ttl_minutes",
                                    str(self.config.reservation_ttl_minutes)))
        except ValueError:
            return self.config.reservation_ttl_minutes

    def commission_fixed(self) -> int:
        try:
            return int(self.setting("commission_fixed_stars",
                                    str(self.config.commission_fixed_stars)))
        except ValueError:
            return self.config.commission_fixed_stars

    def commission_percent(self) -> float:
        try:
            return float(self.setting("commission_percent",
                                      str(self.config.commission_percent)))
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
        return [("⬅️ Назад", data), ("🏠 Меню", "menu")]

    # ---------------------------------------------------------------- menu
    def main_menu_rows(self) -> list:
        rows = []
        countries = self.db.countries()
        for i in range(0, len(countries), 2):
            rows.append([
                (f"{c['flag']} {c['name']}".strip(), f"country:{c['id']}")
                for c in countries[i:i + 2]
            ])
        rows += [
            [("➕ Добавить место", "add:start"), ("🛒 История покупок", "history")],
            [("⭐ Пополнение Stars", "topup"), ("💸 Вывод", "withdraw")],
            [("🏷 Скидки", "discounts"), ("🎟 Купоны на скидку", "coupons")],
            [("🎁 Активировать промо", "promo:activate"),
             ("📒 История балансов", "balance_history")],
            [("⭐ Отзывы", "reviews"), ("📜 Правила", "terms")],
            [("🆘 Связаться с нами", "support")],
        ]
        if not self.is_child:
            rows.insert(-2, [("🤖 Персональный бот", "personal_bot")])
            rows.append([("📣 Размести свою рекламу", "ads")])
        channel_url = self.setting("channel_url", self.config.channel_url)
        if channel_url:
            rows.append([("📢 Наш Telegram-канал", channel_url)])
        return rows

    def show_menu(self, chat_id: int, text: str | None = None):
        if text is None:
            text = (f"🏪 <b>{esc(self.marketplace_name())}</b>\n"
                    "Выберите страну или раздел:")
        self.send(chat_id, text, self.main_menu_rows())

    # ------------------------------------------------------------- catalog
    def show_cities(self, chat_id: int, country_id: int):
        country = self.db.one("SELECT * FROM countries WHERE id = ?", (country_id,))
        if not country:
            return self.show_menu(chat_id, "Страна не найдена.")
        cities = self.db.cities(country_id)
        rows = [[(f"🏙 {c['name']}", f"city:{c['id']}")] for c in cities]
        rows.append(self.back_row())
        self.send(
            chat_id,
            f"{country['flag']} <b>{esc(country['name'])}</b>\n"
            f"Минимальная цена карточки: {country['min_price_stars']} ⭐\nВыберите город:",
            rows,
        )

    def show_categories(self, chat_id: int, city_id: int):
        city = self.db.one(
            "SELECT ci.*, co.name AS country_name, co.flag AS country_flag "
            "FROM cities ci JOIN countries co ON co.id = ci.country_id WHERE ci.id = ?",
            (city_id,),
        )
        if not city:
            return self.show_menu(chat_id, "Город не найден.")
        rows = []
        for cat, depth in flatten_categories(self.db.categories(shop_id=self.own_shop_id)):
            prefix = "— " * depth
            rows.append([(f"{prefix}{cat['name']}", f"cat:{city_id}:{cat['id']}")])
        rows.append([("📋 Все места города", f"cat:{city_id}:0")])
        rows.append(self.back_row(f"country:{city['country_id']}"))
        self.send(chat_id,
                  f"🏙 <b>{esc(city['name'])}</b> ({esc(city['country_name'])})\n"
                  "Что посмотреть?", rows)

    def show_listings(self, chat_id: int, city_id: int, category_id: int):
        category_ids = None
        if category_id:
            category_ids = category_descendant_ids(self.db.categories(shop_id=self.own_shop_id), category_id)
        listings = self.db.listings(city_id=city_id, category_ids=category_ids,
                                    shop_id=self.catalog_shop_id)
        if not listings:
            return self.send(chat_id, "В этом разделе пока нет мест. "
                             "Станьте первым автором — кнопка «Добавить место» в меню.",
                             [self.back_row(f"city:{city_id}")])
        rows = [[(f"{l['title']} — {l['price_stars']} ⭐", f"listing:{l['id']}")]
                for l in listings[:30]]
        rows.append(self.back_row(f"city:{city_id}"))
        self.send(chat_id, "📍 <b>Места:</b>", rows)

    def listing_visible(self, listing: dict | None) -> bool:
        return bool(listing) and (
            not self.is_child or listing.get("shop_id") == self.shop_id)

    def show_listing(self, chat_id: int, listing_id: int, user: dict):
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing) or listing["status"] != "approved":
            return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
        coupon = self.db.best_active_coupon(user["id"])
        price = listing["price_stars"]
        price_text = f"{price} ⭐"
        if coupon:
            discounted = apply_discount(price, coupon["discount_percent"])
            price_text = (f"<s>{price} ⭐</s> {discounted} ⭐ "
                          f"(купон {esc(coupon['code'])} −{coupon['discount_percent']}%)")
        author = ("@" + listing["author_username"]) if listing["author_username"] \
            else listing["author_name"]
        caption = (
            f"📍 <b>{esc(listing['title'])}</b>\n"
            f"{listing['country_flag']} {esc(listing['country_name'])}, "
            f"{esc(listing['city_name'] or '')}"
            + (f", район: {esc(listing['district'])}" if listing["district"] else "")
            + f"\n🏷 {esc(listing['category_name'])}\n"
            f"👤 Автор: {esc(author)}\n\n{esc(listing['description'])}\n\n"
            f"💰 Цена открытия координат: {price_text}"
        )
        rows = [
            [("🛒 Купить", f"buy:{listing['id']}")],
            [("⭐ Отзывы о месте", f"reviews_listing:{listing['id']}"),
             ("👤 Другие места автора", f"author:{listing['author_id']}")],
            self.back_row(f"city:{listing['city_id']}" if listing["city_id"] else "menu"),
        ]
        photos = listing["photos"]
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

    def show_author_listings(self, chat_id: int, author_id: int):
        listings = self.db.listings(author_id=author_id,
                                    shop_id=self.catalog_shop_id)
        if not listings:
            return self.send(chat_id, "У автора пока нет опубликованных мест.",
                             [self.back_row()])
        rows = [[(f"{l['title']} — {l['price_stars']} ⭐", f"listing:{l['id']}")]
                for l in listings[:30]]
        rows.append(self.back_row())
        self.send(chat_id, "👤 <b>Места автора:</b>", rows)

    # -------------------------------------------------------------- buying
    def start_buy(self, chat_id: int, user: dict, listing_id: int):
        listing = self.db.listing(listing_id)
        if not self.listing_visible(listing) or listing["status"] != "approved":
            return self.send(chat_id, "Карточка недоступна.", [self.back_row()])
        coupon = self.db.best_active_coupon(user["id"])
        amount = listing["price_stars"]
        promo_code, user_promo_id = "", None
        if coupon:
            amount = apply_discount(amount, coupon["discount_percent"])
            promo_code, user_promo_id = coupon["code"], coupon["user_promo_id"]
        order = self.db.create_order(
            buyer_id=user["id"], listing_id=listing_id, amount_stars=amount,
            ttl_minutes=self.ttl(), shop_id=listing.get("shop_id"),
            promo_code=promo_code, user_promo_id=user_promo_id,
        )
        payload = json.dumps({"order_id": order["id"], "listing_id": listing_id})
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

    def handle_pre_checkout(self, query: dict):
        try:
            payload = json.loads(query.get("invoice_payload") or "{}")
            order = self.db.order(int(payload.get("order_id", 0)))
        except (ValueError, TypeError):
            order = None
        if not order or self.db.order_is_expired(order):
            # The invoice may still be visible in chat, but an expired
            # reservation is never accepted for payment.
            self.api.answer_pre_checkout(
                query["id"], ok=False,
                error_message="Резервация истекла. Откройте карточку и нажмите «Купить» снова.",
            )
            return
        if int(query.get("total_amount", 0)) != order["amount_stars"]:
            self.api.answer_pre_checkout(query["id"], ok=False,
                                         error_message="Сумма счёта не совпадает с заказом.")
            return
        self.api.answer_pre_checkout(query["id"], ok=True)

    def handle_successful_payment(self, chat_id: int, user: dict, payment: dict):
        try:
            payload = json.loads(payment.get("invoice_payload") or "{}")
            order = self.db.order(int(payload.get("order_id", 0)))
        except (ValueError, TypeError):
            order = None
        if not order:
            return self.send(chat_id, "Оплата получена, но заказ не найден. "
                             "Напишите в /paysupport.", [self.back_row()])
        listing = self.db.listing(order["listing_id"])
        amount = int(payment.get("total_amount") or order["amount_stars"])
        if self.is_child:
            # Stars paid in a personal bot land on its owner's balance;
            # the platform cannot skim a commission there.
            commission, author_amount = 0, amount
        else:
            commission, author_amount = split_payment(
                amount, self.commission_fixed(), self.commission_percent()
            )
        purchase_id, created = self.db.record_purchase(
            buyer_id=user["id"], listing=listing, amount_stars=amount,
            commission=commission, author_amount=author_amount,
            promo_code=order["promo_code"],
            charge_id=payment.get("telegram_payment_charge_id"),
            payload=payment.get("invoice_payload", ""),
            user_promo_id=order["user_promo_id"],
        )
        self.db.mark_order_paid(order["id"])
        if not created:
            return  # redelivered update; already delivered
        self.log(f"💰 Продажа: «{esc(listing['title'])}» за {amount} ⭐ "
                 f"(заказ №{order['id']})")
        self.send(
            chat_id,
            f"✅ <b>Оплачено: {esc(listing['title'])}</b>\n\n"
            f"🧭 Координаты: {esc(listing['coordinates_text'])}\n\n"
            f"{esc(listing['full_details'])}\n\n{eco_note(listing['category_slug'])}",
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

    # --------------------------------------------------- reservation expiry
    def sweep_expired_orders(self) -> int:
        """Cancel overdue pending orders and message the buyers."""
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

    def show_withdraw(self, chat_id: int, user: dict):
        balance = self.db.balance(user["id"])
        self.states[user["telegram_id"]] = {"step": "withdraw_amount"}
        self.send(
            chat_id,
            f"💸 <b>Вывод</b>\nВаш внутренний баланс: {balance} ⭐\n"
            f"Минимум для заявки: {self.config.min_withdrawal_stars} ⭐\n\n"
            "Напишите сумму вывода в Stars одним числом, или «отмена». "
            "Реальная выплата делается вне Telegram после проверки заявки.",
            [self.back_row()],
        )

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
        reviews = self.db.reviews(listing_id=listing_id, author_id=author_id)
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
            rows.append([("➕ Создать персонального бота", link)])
            lines.append("\nНажмите кнопку, подтвердите создание в Telegram — "
                         "и бот появится в вашем списке здесь.")
        else:
            lines.append("\n⚠️ Владелец площадки ещё не настроил "
                         "MANAGER_BOT_USERNAME / Bot Management Mode.")
        rows.append(self.back_row())
        self.send(chat_id, "\n".join(lines), rows)

    def show_ads(self, chat_id: int):
        contact = (self.setting("ads_contact", self.config.ads_contact)
                   or self.setting("support_contact", self.config.support_contact))
        text = (f"📣 <b>Реклама</b>\n"
                f"{esc(self.setting('ads_text', self.config.ads_text))}")
        if contact:
            text += f"\n\nРазместить рекламу: {esc(contact)}"
        self.send(chat_id, text, [self.back_row()])

    def show_support(self, chat_id: int):
        contact = (self.setting("support_contact", self.config.support_contact)
                   or "контакт поддержки не настроен владельцем")
        self.send(chat_id, f"🆘 <b>Связаться с нами</b>\n{esc(contact)}\n\n"
                  "По платежам: /paysupport", [self.back_row()])

    # --------------------------------------------------------- add listing
    def add_listing_start(self, chat_id: int, user: dict):
        self.states[user["telegram_id"]] = {"step": "add_country", "draft": {}}
        rows = [[(f"{c['flag']} {c['name']}".strip(), f"add_country:{c['id']}")]
                for c in self.db.countries()]
        rows.append(self.back_row())
        self.send(chat_id, "➕ <b>Добавить место</b>\nШаг 1/7. Выберите страну:", rows)

    def add_listing_country(self, chat_id: int, user: dict, country_id: int):
        state = self.states.setdefault(user["telegram_id"], {"draft": {}})
        state["draft"]["country_id"] = country_id
        state["step"] = "add_city"
        rows = [[(c["name"], f"add_city:{c['id']}")] for c in self.db.cities(country_id)]
        rows.append(self.back_row())
        self.send(chat_id, "Шаг 2/7. Выберите город:", rows)

    def add_listing_city(self, chat_id: int, user: dict, city_id: int):
        state = self.states.setdefault(user["telegram_id"], {"draft": {}})
        state["draft"]["city_id"] = city_id
        state["step"] = "add_category"
        rows = [[("— " * depth + cat["name"], f"add_cat:{cat['id']}")]
                for cat, depth in flatten_categories(self.db.categories(shop_id=self.own_shop_id))]
        rows.append(self.back_row())
        self.send(chat_id, "Шаг 3/7. Выберите тему / подтему:", rows)

    def add_listing_category(self, chat_id: int, user: dict, category_id: int):
        state = self.states.setdefault(user["telegram_id"], {"draft": {}})
        state["draft"]["category_id"] = category_id
        state["step"] = "add_title"
        self.send(chat_id, "Шаг 4/7. Напишите название места одним сообщением:")

    def finish_add_listing(self, chat_id: int, user: dict, draft: dict):
        country = self.db.one("SELECT * FROM countries WHERE id = ?",
                              (draft["country_id"],))
        error = validate_price(draft["price_stars"], country["min_price_stars"])
        if error:
            self.states[user["telegram_id"]] = {"step": "add_price", "draft": draft}
            return self.send(chat_id, f"⚠️ {error}\nНапишите цену в Stars числом:")
        listing_id = self.db.create_listing(
            author_id=user["id"], shop_id=self.own_shop_id,
            country_id=draft["country_id"],
            city_id=draft.get("city_id"), category_id=draft["category_id"],
            title=draft["title"], district=draft.get("district", ""),
            description=draft.get("description", ""),
            price_stars=draft["price_stars"],
            coordinates_text=draft.get("coordinates_text", ""),
            full_details=draft.get("full_details", ""),
            photo_urls=draft.get("photos", []), status="pending",
        )
        self.states.pop(user["telegram_id"], None)
        self.log(f"🆕 Новое место на модерации №{listing_id}: "
                 f"«{esc(draft['title'])}»")
        self.send(chat_id,
                  f"✅ Место отправлено на модерацию (№{listing_id}). "
                  "После одобрения оно появится в каталоге.",
                  [self.back_row()])

    # ------------------------------------------------------------ dialogs
    def handle_text(self, chat_id: int, user: dict, text: str):
        state = self.states.get(user["telegram_id"])
        if not state:
            return self.show_menu(chat_id)
        step = state.get("step")
        draft = state.setdefault("draft", {})

        if step == "promo_code":
            _, message = self.db.activate_promo(user["id"], text)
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
                user["id"], amount, text.strip(), self.config.min_withdrawal_stars)
            return self.send(chat_id, ("✅ " if ok else "⚠️ ") + message,
                             [self.back_row()])

        if step == "visit_date":
            try:
                planned = date.fromisoformat(text.strip())
            except ValueError:
                return self.send(chat_id, "Дата нужна в формате ГГГГ-ММ-ДД, "
                                 "например 2026-12-25. Или нажмите «Пропустить» "
                                 "в сообщении выше.")
            purchase_id = state["purchase_id"]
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
            if purchase:
                self.db.add_review(purchase, rating,
                                   "" if text.strip() == "-" else text.strip())
            return self.send(chat_id, "⭐ Спасибо за отзыв!", [self.back_row()])

        # add-listing text steps
        if step == "add_title":
            draft["title"] = text.strip()[:120]
            state["step"] = "add_district"
            return self.send(chat_id, "Шаг 5/7. Район (примерно, без точной точки). "
                             "Или напишите «-», чтобы пропустить:")
        if step == "add_district":
            draft["district"] = "" if text.strip() == "-" else text.strip()[:120]
            state["step"] = "add_description"
            return self.send(chat_id, "Описание для превью: что за место, лучшее время, "
                             "сложность дороги, статус доступа:")
        if step == "add_description":
            draft["description"] = text.strip()[:1000]
            state["step"] = "add_price"
            country = self.db.one("SELECT * FROM countries WHERE id = ?",
                                  (draft["country_id"],))
            return self.send(chat_id,
                             f"Шаг 6/7. Цена в Stars числом "
                             f"(минимум для страны: {country['min_price_stars']} ⭐):")
        if step == "add_price":
            try:
                draft["price_stars"] = int(text.strip())
            except ValueError:
                return self.send(chat_id, "Цена должна быть числом, например 500.")
            state["step"] = "add_coordinates"
            return self.send(chat_id, "Шаг 7/7. Точные координаты и детали после оплаты "
                             "одним сообщением (их увидит только покупатель):")
        if step == "add_coordinates":
            draft["coordinates_text"] = text.strip()[:500]
            state["step"] = "add_photo"
            return self.send(chat_id, "Пришлите фото-превью картинкой (бот сохранит "
                             "Telegram file_id), или ссылку на фото (URL), или «-», "
                             "чтобы пропустить. Из фото уберите геометки!")
        if step == "add_photo":
            draft["photos"] = [] if text.strip() == "-" else [text.strip()]
            return self.finish_add_listing(chat_id, user, draft)

        self.states.pop(user["telegram_id"], None)
        return self.show_menu(chat_id)

    def ask_review(self, chat_id: int, purchase_id: int):
        rows = [[(f"{n} ⭐", f"review_rate:{purchase_id}:{n}") for n in range(1, 6)],
                [("Пропустить отзыв", "menu")]]
        self.send(chat_id, "⭐ Оцените точность координат и актуальность места:", rows)

    # ------------------------------------------------------------ updates
    def handle_message(self, message: dict):
        chat_id = message["chat"]["id"]
        user = self.user(message.get("from") or {"id": chat_id})
        if "successful_payment" in message:
            return self.handle_successful_payment(
                chat_id, user, message["successful_payment"])
        if message.get("photo"):
            # Media lives in Telegram: store only the file_id, not the file.
            state = self.states.get(user["telegram_id"]) or {}
            if state.get("step") == "add_photo":
                file_id = message["photo"][-1]["file_id"]
                state.setdefault("draft", {})["photos"] = [file_id]
                return self.finish_add_listing(chat_id, user, state["draft"])
            return self.show_menu(chat_id)
        text = (message.get("text") or "").strip()
        if text in ("/start", "/menu"):
            self.states.pop(user["telegram_id"], None)
            greeting = self.setting(
                "greeting",
                "Красивые места, пейзажи и заброшки от авторов и гидов. "
                "Превью бесплатно, координаты — за Stars.")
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
                f"🏪 <b>{esc(self.marketplace_name())}</b>\n{esc(greeting)}\n"
                "Выберите страну или раздел:")
        if text == "/terms":
            return self.send(chat_id, TERMS_TEXT.format(
                ttl=self.ttl()), [self.back_row()])
        if text == "/paysupport":
            contact = self.config.support_contact or "поддержке площадки"
            return self.send(chat_id, PAYSUPPORT_TEXT.format(support=esc(contact)),
                             [self.back_row()])
        if text == "/add":
            return self.add_listing_start(chat_id, user)
        if text.startswith("/"):
            return self.show_menu(chat_id)
        return self.handle_text(chat_id, user, text)

    def handle_callback(self, callback: dict):
        chat_id = callback["message"]["chat"]["id"]
        user = self.user(callback.get("from") or {"id": chat_id})
        data = callback.get("data") or ""
        try:
            self.api.answer_callback(callback["id"])
        except TelegramError:
            pass
        parts = data.split(":")
        action = parts[0]

        if action == "menu":
            return self.show_menu(chat_id)
        if action == "country":
            return self.show_cities(chat_id, int(parts[1]))
        if action == "city":
            return self.show_categories(chat_id, int(parts[1]))
        if action == "cat":
            return self.show_listings(chat_id, int(parts[1]), int(parts[2]))
        if action == "listing":
            return self.show_listing(chat_id, int(parts[1]), user)
        if action == "author":
            return self.show_author_listings(chat_id, int(parts[1]))
        if action == "buy":
            return self.start_buy(chat_id, user, int(parts[1]))
        if action == "history":
            return self.show_history(chat_id, user)
        if action == "topup":
            return self.show_topup(chat_id)
        if action == "withdraw":
            return self.show_withdraw(chat_id, user)
        if action == "discounts":
            return self.show_discounts(chat_id)
        if action == "coupons":
            return self.show_coupons(chat_id, user)
        if action == "balance_history":
            return self.show_balance_history(chat_id, user)
        if action == "reviews":
            return self.show_reviews(chat_id)
        if action == "reviews_listing":
            return self.show_reviews(chat_id, listing_id=int(parts[1]))
        if action == "personal_bot":
            return self.show_personal_bot(chat_id, user)
        if action == "ads":
            return self.show_ads(chat_id)
        if action == "support":
            return self.show_support(chat_id)
        if action == "terms":
            return self.send(chat_id, TERMS_TEXT.format(
                ttl=self.ttl()), [self.back_row()])
        if action == "promo":
            self.states[user["telegram_id"]] = {"step": "promo_code"}
            return self.send(chat_id, "🎁 Напишите промокод одним сообщением:")
        if action == "visit_skip":
            self.states.pop(user["telegram_id"], None)
            return self.ask_review(chat_id, int(parts[1]))
        if action == "review_rate":
            purchase_id, rating = int(parts[1]), int(parts[2])
            self.states[user["telegram_id"]] = {
                "step": "review_text", "purchase_id": purchase_id, "rating": rating}
            return self.send(chat_id, "Напишите короткий отзыв одним сообщением "
                             "(или «-», чтобы оставить только оценку):")
        if action == "add":
            return self.add_listing_start(chat_id, user)
        if action == "add_country":
            return self.add_listing_country(chat_id, user, int(parts[1]))
        if action == "add_city":
            return self.add_listing_city(chat_id, user, int(parts[1]))
        if action == "add_cat":
            return self.add_listing_category(chat_id, user, int(parts[1]))
        return self.show_menu(chat_id)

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
        if owner_tg.get("id"):
            try:
                result = self.api.get_managed_bot_token(owner_tg["id"])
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
        config = dataclasses.replace(self.parent.config, bot_token=token)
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
