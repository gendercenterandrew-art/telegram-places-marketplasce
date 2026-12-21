"""Add-listing dialog (regions, no menu dump), verification, fill marks,
Stars invoice format for Telegram X, support loop, roles + analytics."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.admin import AdminApp
from app.bot import Bot
from app.config import Config
from app.db import Database
from app.logic import google_maps_url, parse_coordinates
from app.seed import seed
from app.telegram_api import TelegramAPI


class FakeAPI:
    def __init__(self):
        self.messages = []
        self.invoices = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))
        return {}

    def send_photo(self, chat_id, photo, caption="", reply_markup=None):
        self.messages.append((chat_id, caption, reply_markup))
        return {}

    def send_media_group(self, chat_id, urls, caption=""):
        self.messages.append((chat_id, caption, None))
        return {}

    def send_sticker(self, chat_id, file_id):
        return {}

    def answer_callback(self, callback_id, text=""):
        return {}

    def send_stars_invoice(self, chat_id, **kw):
        self.invoices.append((chat_id, kw))
        return {}

    def get_me(self):
        return {"username": "places_market_bot"}


def msg(uid, text):
    return {"chat": {"id": uid, "type": "private"},
            "from": {"id": uid, "username": "u", "first_name": "U"},
            "text": text}


def cb(uid, data):
    return {"id": "1", "data": data,
            "message": {"chat": {"id": uid, "type": "private"},
                        "message_id": 5},
            "from": {"id": uid, "username": "u", "first_name": "U"}}


def buttons(api):
    markup = api.messages[-1][2] or {}
    return [(b["text"], b.get("callback_data") or b.get("url"))
            for row in markup.get("inline_keyboard", []) for b in row]


class DialogRolesAnalyticsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        seed(self.db)
        self.api = FakeAPI()
        self.bot = Bot(Config(), self.db, api=self.api)
        self.ua = self.db.countries()[0]

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def last_text(self):
        return self.api.messages[-1][1]

    def test_regions_seeded_for_ukraine(self):
        names = [r["name"] for r in self.db.regions(self.ua["id"])]
        for expected in ("Днепропетровская", "Харьковская", "Киевская",
                         "Львовская", "Одесская"):
            self.assertIn(expected, names)
        dnipro = [c for c in self.db.cities(self.ua["id"])
                  if c["name"] == "Днепр"][0]
        self.assertIsNotNone(dnipro["region_id"])

    def test_full_dialog_no_menu_dump_and_errors_repeat_step(self):
        b, uid = self.bot, 777
        b.handle_callback(cb(uid, "add:start"))
        # Text on a button step: re-ask, not main menu.
        b.handle_message(msg(uid, "привет"))
        self.assertIn("кнопку", self.last_text())
        self.assertEqual(b.states[uid]["step"], "add_type")
        b.handle_callback(cb(uid, "add_type:digital"))
        b.handle_callback(cb(uid, f"add_country:{self.ua['id']}"))
        self.assertIn("Область", self.last_text())
        region = [r for r in self.db.regions(self.ua["id"])
                  if r["name"] == "Днепропетровская"][0]
        b.handle_callback(cb(uid, f"add_region:{region['id']}"))
        # Custom village.
        b.handle_callback(cb(uid, "add_city_custom"))
        b.handle_message(msg(uid, "село Петровка"))
        self.assertIn("Тема", self.last_text())
        river = [c for c in self.db.categories() if c["slug"] == "river"][0]
        b.handle_callback(cb(uid, f"add_cat:{river['id']}"))
        b.handle_message(msg(uid, "x"))  # too short title -> same step
        self.assertEqual(b.states[uid]["step"], "add_title")
        b.handle_message(msg(uid, "Рассвет у села"))
        b.handle_message(msg(uid, "Красивое место у воды на рассвете"))
        b.handle_callback(cb(uid, "add_skip"))  # photo
        b.handle_message(msg(uid, "не координаты"))  # error repeats step
        self.assertEqual(b.states[uid]["step"], "add_coordinates")
        self.assertIn("Не распознал", self.last_text())
        b.handle_message(msg(uid, "https://www.google.com/maps/@48.1,35.1,15z"))
        b.handle_message(msg(uid, "за 30 минут до восхода"))
        b.handle_callback(cb(uid, "add_difficulty:medium"))
        b.handle_callback(cb(uid, "add_access:free"))
        b.handle_message(msg(uid, "10"))  # below country minimum
        self.assertEqual(b.states[uid]["step"], "add_price")
        b.handle_message(msg(uid, "500"))
        self.assertIn("Предпросмотр", self.last_text())
        self.assertIn("не верифицировано", self.last_text())
        # Back step returns to price, then forward again.
        b.handle_callback(cb(uid, "add_back"))
        self.assertEqual(b.states[uid]["step"], "add_price")
        b.handle_message(msg(uid, "600"))
        b.handle_callback(cb(uid, "add_confirm"))
        self.assertIn("на модерацию", self.last_text())
        pending = self.db.listings(status="pending")
        self.assertEqual(len(pending), 1)
        listing = pending[0]
        self.assertEqual(listing["region_id"], region["id"])
        self.assertEqual(listing["locality_name"], "село Петровка")
        self.assertEqual(listing["coordinates_text"], "48.100000, 35.100000")
        self.assertIn("средне", listing["difficulty"])
        self.assertIn("свободный", listing["access_status"])
        self.assertFalse(listing["is_verified"])
        author = self.db.one("SELECT * FROM users WHERE telegram_id = ?", (uid,))
        self.assertTrue(author["is_author"])

    def test_cancel_and_region_skip(self):
        b, uid = self.bot, 778
        b.handle_callback(cb(uid, "add:start"))
        b.handle_callback(cb(uid, "add_type:digital"))
        b.handle_callback(cb(uid, f"add_country:{self.ua['id']}"))
        b.handle_callback(cb(uid, "add_region:0"))  # skip region
        self.assertEqual(b.states[uid]["step"], "add_city")
        b.handle_callback(cb(uid, "add_cancel"))
        self.assertNotIn(uid, b.states)
        self.assertIn("отменено", self.last_text())

    def test_fill_marks_and_verification_badge(self):
        rows = self.bot.main_menu_rows()
        self.assertIn("📍", rows[0][0][0])  # Ukraine has TEST places
        self.bot.show_cities(42, self.ua["id"])
        labels = [t for t, _ in buttons(self.api)]
        self.assertTrue(any("Днепропетровская" in t and "📍" in t
                            for t in labels), labels)
        self.assertTrue(any("🌱 пусто" in t for t in labels), labels)
        listing = self.db.listings()[0]
        user = self.db.upsert_user(42, "buyer", "Buyer")
        self.bot.show_listing(42, listing["id"], user)
        all_text = "\n".join(t for _c, t, _m in self.api.messages)
        self.assertIn("⏳ Не верифицировано", all_text)
        self.assertIn("Опубликовано:", all_text)
        self.db.set_listing_verified(listing["id"], True)
        self.bot.show_listing(42, listing["id"], user)
        all_text = "\n".join(t for _c, t, _m in self.api.messages)
        self.assertIn("✅ Верифицировано", all_text)
        # Views counted (buyer, not author).
        fresh = self.db.listing(listing["id"])
        self.assertGreaterEqual(fresh["views_count"], 2)

    def test_admin_verification_and_maps_link_only_in_admin(self):
        listing = self.db.listings()[0]
        self.db.execute("UPDATE listings SET coordinates_text = ? WHERE id = ?",
                        ("48.1, 35.1", listing["id"]))
        admin = AdminApp(Config(), self.db)
        html = admin.listings_page().decode()
        self.assertIn("Google Maps", html)
        self.assertIn("google.com/maps?q=48.1,35.1", html)
        self.assertIn("Верифицировать", html)
        regions_html = admin.regions_page().decode()
        self.assertIn("Днепропетровская", regions_html)
        # Buyer card never shows the maps link / coordinates.
        user = self.db.upsert_user(43, "b", "B")
        self.bot.show_listing(43, listing["id"], user)
        all_text = "\n".join(t for _c, t, _m in self.api.messages)
        self.assertNotIn("48.1", all_text)
        self.assertNotIn("google.com/maps", all_text)

    def test_parse_coordinates_variants(self):
        self.assertEqual(parse_coordinates("50.4501, 30.5234"),
                         (50.4501, 30.5234))
        self.assertEqual(
            parse_coordinates("https://www.google.com/maps/place/X/@49.8,24.0,15z"),
            (49.8, 24.0))
        self.assertEqual(parse_coordinates("https://maps.google.com/?q=46.48,30.72"),
                         (46.48, 30.72))
        self.assertIsNone(parse_coordinates("https://goo.gl/maps/abc"))
        self.assertIsNone(parse_coordinates("999, 999"))
        self.assertEqual(google_maps_url("48.1 35.1"),
                         "https://www.google.com/maps?q=48.1,35.1")

    def test_stars_invoice_format_and_fallback_link(self):
        api = TelegramAPI(token="123:test")
        params = api.stars_invoice_params("Ускоренная модерация", "desc",
                                          "payload", 100)
        self.assertEqual(params["currency"], "XTR")
        self.assertEqual(params["provider_token"], "")
        self.assertEqual(params["prices"],
                         [{"label": "Ускоренная модерация", "amount": 100}])
        for exotic in ("photo_url", "subscription_period", "need_email",
                       "max_tip_amount"):
            self.assertNotIn(exotic, params)
        calls = []

        def fake_call(method, **kw):
            calls.append((method, kw))
            if method == "createInvoiceLink":
                return "https://t.me/$invoice_link"
            return {}

        api.call = fake_call
        api.send_stars_invoice(42, "Ускоренная модерация", "desc",
                               "payload", 100)
        methods = [m for m, _ in calls]
        self.assertEqual(methods,
                         ["createInvoiceLink", "sendMessage", "sendInvoice"])
        fallback = calls[1][1]
        self.assertIn("Telegram X", fallback["text"])
        button = fallback["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(button["url"], "https://t.me/$invoice_link")
        self.assertEqual(calls[2][1]["currency"], "XTR")

    def test_support_paysupport_no_loop(self):
        b, uid = self.bot, 779
        b.handle_callback(cb(uid, "support"))
        data = [d for _t, d in buttons(self.api)]
        self.assertNotIn("paysupport", data)  # no way back into the loop
        b.handle_message(msg(uid, "Вопрос по месту"))
        self.assertIn("получено", self.last_text())
        b.handle_callback(cb(uid, "paysupport"))
        data = [d for _t, d in buttons(self.api)]
        self.assertEqual(data.count("support"), 1)
        self.assertIn("menu", data)
        # Entering paysupport clears a half-written support dialog.
        b.handle_callback(cb(uid, "support"))
        self.assertEqual(b.states[uid]["step"], "support_text")
        b.handle_callback(cb(uid, "paysupport"))
        self.assertNotIn(uid, b.states)

    def test_roles_switch_and_analytics(self):
        b, uid = self.bot, 780
        b.handle_callback(cb(uid, "roles"))
        self.assertIn("Автор или продавец", self.last_text())
        b.handle_callback(cb(uid, "role:author"))
        self.assertIn("Кабинет автора", self.last_text())
        self.assertIn("доступно", self.last_text())
        user = self.db.one("SELECT * FROM users WHERE telegram_id = ?", (uid,))
        self.assertTrue(user["is_author"])
        self.assertEqual(user["active_role"], "author")
        # Two listings, one earns more; most profitable first by default.
        cat = self.db.categories()[0]
        city = self.db.cities(self.ua["id"])[0]
        cheap = self.db.create_listing(
            author_id=user["id"], shop_id=self.db.main_shop()["id"],
            country_id=self.ua["id"], city_id=city["id"],
            category_id=cat["id"], title="Дешёвое место", price_stars=500,
            coordinates_text="48.1, 35.1", status="approved")
        rich = self.db.create_listing(
            author_id=user["id"], shop_id=self.db.main_shop()["id"],
            country_id=self.ua["id"], city_id=city["id"],
            category_id=cat["id"], title="Доходное место", price_stars=1000,
            coordinates_text="48.2, 35.2", status="approved",
            is_verified=1)
        buyer = self.db.upsert_user(999, "buyer", "Buyer")
        for i, (listing_id, amount, author_amount) in enumerate((
                (cheap, 500, 425), (rich, 1000, 850), (rich, 1000, 850))):
            listing = self.db.listing(listing_id)
            pid, _ = self.db.record_purchase(
                buyer_id=buyer["id"], listing=listing, amount_stars=amount,
                commission=amount - author_amount,
                author_amount=author_amount, promo_code="",
                charge_id=f"charge-test-{i}",
                payload="{}")
        self.db.execute("UPDATE listings SET views_count = 10 WHERE id = ?",
                        (rich,))
        purchase = self.db.one(
            "SELECT * FROM purchases WHERE listing_id = ? LIMIT 1", (rich,))
        self.db.add_review(purchase, 5, "Отлично")
        b.handle_callback(cb(uid, "role:author"))
        text = self.last_text()
        self.assertLess(text.index("Доходное место"), text.index("Дешёвое место"))
        self.assertIn("конверсия 20.0%", text)
        self.assertIn("ваш доход 1700 ⭐", text)
        self.assertIn("последняя продажа", text)
        self.assertIn("последний отзыв", text)
        self.assertIn("всего заработано 2125 ⭐", text)
        # Sort by rating works, seller cabinet separate.
        b.handle_callback(cb(uid, "role_sort:author:rating"))
        self.assertIn("по рейтингу", self.last_text())
        b.handle_callback(cb(uid, "role:seller"))
        self.assertIn("Кабинет продавца", self.last_text())
        self.assertNotIn("Доходное место", self.last_text())
        user = self.db.one("SELECT * FROM users WHERE telegram_id = ?", (uid,))
        self.assertTrue(user["is_author"] and user["is_seller"])
        self.assertEqual(user["active_role"], "seller")
        b.handle_callback(cb(uid, "seller_orders"))
        self.assertIn("Заказы продавца", self.last_text())
        b.handle_callback(cb(uid, "seller_moderation"))
        self.assertIn("модерации", self.last_text())


    def test_main_countries_icons_and_other_level(self):
        rows = self.bot.main_menu_rows()
        labels = [row[0][0] for row in rows]
        # Law's main countries first, neutral icons, full names.
        self.assertIn("🌻 Украина", labels[0])
        self.assertIn("🏔️ Австрия", labels[1])
        self.assertIn("🏰 Словакия", labels[2])
        self.assertIn("🌲 Германия", labels[3])
        self.assertTrue(any("🌍 Другие страны" in t for t in labels))
        self.assertFalse(any("Россия" in t or "Испания" in t
                             for t in labels))
        self.assertTrue(any("✨ Добавить товар или место" in t for t in labels))
        # Second level: the rest, Russia with neutral 🌍, no flag.
        self.bot.show_other_countries(42)
        other = [t for t, _d in buttons(self.api)]
        self.assertTrue(any("☀️ Испания" in t for t in other))
        self.assertTrue(any("🌍 Россия" in t for t in other))
        self.assertFalse(any("🇷🇺" in t for t in other))
        # Admin-configured order/icons are respected.
        self.db.set_setting("main_country_codes", "DE,UA")
        self.db.execute("UPDATE countries SET flag = '🍺' WHERE code = 'DE'")
        rows = self.bot.main_menu_rows()
        self.assertIn("🍺 Германия", rows[0][0][0])
        self.assertIn("🌻 Украина", rows[1][0][0])
        # Wizard choice ALL shows everything in main menu.
        self.db.set_setting("main_country_codes", "ALL")
        labels = [row[0][0] for row in self.bot.main_menu_rows()]
        self.assertTrue(any("Россия" in t for t in labels))


    def test_usa_states_and_structure(self):
        us = [c for c in self.db.countries() if c["code"] == "US"][0]
        states = self.db.regions(us["id"])
        self.assertEqual(len(states), 50)
        names = [r["name"] for r in states]
        self.assertTrue(any("Калифорния" in n for n in names))
        self.assertTrue(any("🗽 Нью-Йорк" in n for n in names))
        # USA is not a main country; it lives in Other countries.
        labels = [row[0][0] for row in self.bot.main_menu_rows()]
        self.assertFalse(any("США" in t for t in labels))
        self.bot.show_cities(42, us["id"])
        labels = [t for t, _d in buttons(self.api)]
        self.assertTrue(any("Калифорния" in t for t in labels))
        california = [r for r in states if "Калифорния" in r["name"]][0]
        self.bot.show_cities(42, us["id"], region_id=california["id"])
        labels = [t for t, _d in buttons(self.api)]
        self.assertTrue(any("Лос-Анджелес" in t for t in labels))

    def test_free_text_place_search(self):
        b = self.bot
        b.handle_message(msg(900, "Валенсия"))
        self.assertIn("Валенсия", self.last_text())
        b.handle_message(msg(900, "Dnipro Ukraine"))
        self.assertIn("Днепр", self.last_text())
        b.handle_message(msg(900, "Братислава"))
        self.assertIn("Братислава", self.last_text())
        b.handle_message(msg(900, "California"))
        self.assertIn("Калифорния", self.last_text())
        # In add dialog, free text on country step resolves too.
        b.handle_callback(cb(901, "add:start"))
        b.handle_callback(cb(901, "add_type:digital"))
        b.handle_message(msg(901, "Dnipro Ukraine"))
        self.assertEqual(b.states[901]["step"], "add_category")
        self.assertEqual(b.states[901]["draft"]["locality_name"], "Днепр")

    def test_language_toggle(self):
        b, uid = self.bot, 902
        b.handle_callback(cb(uid, "profile"))
        b.handle_callback(cb(uid, "lang:en"))
        user = self.db.one("SELECT * FROM users WHERE telegram_id = ?", (uid,))
        self.assertEqual(user["language"], "en")
        rows = b.main_menu_rows(uid)
        labels = [row[0][0] for row in rows]
        self.assertTrue(any("Add a place" in t for t in labels))
        self.assertTrue(any("Other countries" in t for t in labels))
        self.assertTrue(any("Support" in t for t in labels))

    def test_visibility_personal_only(self):
        b, uid = self.bot, 903
        user = self.db.upsert_user(uid, "author2", "Author")
        shop_id = self.db.create_shop(owner_id=user["id"], name="Мой магазин")
        # Add a place choosing personal-only visibility.
        b.handle_callback(cb(uid, "add:start"))
        b.handle_callback(cb(uid, "add_type:digital"))
        b.handle_callback(cb(uid, f"add_country:{self.ua['id']}"))
        b.handle_callback(cb(uid, "add_region:0"))
        city = self.db.cities(self.ua["id"])[0]
        b.handle_callback(cb(uid, f"add_city:{city['id']}"))
        cat = self.db.categories()[0]
        b.handle_callback(cb(uid, f"add_cat:{cat['id']}"))
        b.handle_message(msg(uid, "Секретное место"))
        b.handle_message(msg(uid, "Только для моего магазина, описание"))
        b.handle_callback(cb(uid, "add_skip"))
        b.handle_message(msg(uid, "48.1, 35.1"))
        b.handle_message(msg(uid, "утром"))
        b.handle_callback(cb(uid, "add_difficulty:easy"))
        b.handle_callback(cb(uid, "add_access:free"))
        b.handle_message(msg(uid, "500"))
        self.assertEqual(b.states[uid]["step"], "add_visibility")
        b.handle_callback(cb(uid, "add_visibility:personal"))
        b.handle_callback(cb(uid, "add_confirm"))
        listing = self.db.listings(status="pending")[0]
        self.assertEqual(listing["visibility"], "personal")
        self.assertEqual(listing["shop_id"], shop_id)
        self.db.execute("UPDATE listings SET status = 'approved' WHERE id = ?",
                        (listing["id"],))
        main_ids = [l["id"] for l in self.db.listings(
            visibility_scope="main")]
        self.assertNotIn(listing["id"], main_ids)
        personal_ids = [l["id"] for l in self.db.listings(
            visibility_scope=shop_id)]
        self.assertIn(listing["id"], personal_ids)
        self.assertFalse(b.listing_visible(self.db.listing(listing["id"])))


    def test_city_aliases_multilingual(self):
        from app.logic import resolve_place
        cases = {"Київ": "Киев", "Kyiv": "Киев", "Киев": "Киев",
                 "Bratislava": "Братислава", "Братислава": "Братислава",
                 "Wien": "Вена", "Вена": "Вена", "Відень": "Вена",
                 "Dnipro": "Днепр", "Днепр": "Днепр", "Дніпро": "Днепр",
                 "Kosice": "Кошице", "München": "Мюнхен",
                 "Varšava": "Варшава", "Valencia": "Валенсия"}
        for query, city in cases.items():
            results = resolve_place(self.db, query)
            self.assertTrue(results, query)
            self.assertEqual(results[0]["city"]["name"], city, query)

    def test_screens_are_short(self):
        # Uber-simple: every main screen = short title + 1 hint + buttons.
        # Rules (/terms) and analytics tables are the allowed exceptions.
        b, uid = self.bot, 910
        for data in ("menu", "more", "profile", "roles", "promotions",
                     "personal_bot", "support", "paysupport", "discounts",
                     "coupons", "history", "topup", "withdraw", "reviews",
                     "partnership", "ads", "affiliate", "other_countries",
                     "add:start"):
            b.states.pop(uid, None)
            before = len(self.api.messages)
            b.handle_callback(cb(uid, data))
            for _c, text, markup in self.api.messages[before:]:
                self.assertLessEqual(len(text), 700, (data, text))
                self.assertTrue(markup and markup.get("inline_keyboard"),
                                (data, "no buttons = dead end"))


if __name__ == "__main__":
    unittest.main()
