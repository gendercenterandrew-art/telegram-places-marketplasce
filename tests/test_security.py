"""Security regression tests + full function simulation (no Stars spent).

Covers: payment validation, review/visit ownership, coupon & withdrawal
races, admin CSRF/headers/rate-limit, import SQL-injection, HTML escaping,
child-shop isolation, rate limiting, and every user-facing section.
"""
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.admin import AdminApp, run_admin
from app.backup import export_json, import_json
from app.bot import Bot
from app.config import Config
from app.db import Database
from app.logic import commission_stars, is_safe_https_url, redact_coordinates
from app.seed import seed


class FakeAPI:
    def __init__(self):
        self.messages = []
        self.photos = []
        self.invoices = []
        self.pre_checkout = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))
        return {}

    def send_photo(self, chat_id, photo, caption="", reply_markup=None):
        self.photos.append((chat_id, photo, caption, reply_markup))
        return {}

    def send_media_group(self, chat_id, urls, caption=""):
        self.photos.append((chat_id, urls, caption, None))
        return {}

    def send_sticker(self, chat_id, file_id):
        return {}

    def send_stars_invoice(self, chat_id, **kw):
        self.invoices.append((chat_id, kw))
        return {}

    def answer_callback(self, callback_id, text=""):
        return {}

    def answer_pre_checkout(self, query_id, ok, error_message=""):
        self.pre_checkout.append((query_id, ok, error_message))
        return {}

    def get_me(self):
        return {"username": "places_market_bot"}

    def texts(self):
        return "\n".join(m[1] for m in self.messages)


def msg(tg_id, text):
    return {"chat": {"id": tg_id, "type": "private"},
            "from": {"id": tg_id, "first_name": "U"}, "text": text}


def cb(tg_id, data):
    return {"id": "cb1", "from": {"id": tg_id, "first_name": "U"},
            "message": {"chat": {"id": tg_id, "type": "private"}},
            "data": data}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        seed(self.db)
        self.api = FakeAPI()
        self.bot = Bot(Config(), self.db, api=self.api)
        self.buyer = self.db.upsert_user(42, "buyer", "Buyer")
        self.listing = self.db.listings()[0]

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def make_order(self, buyer=None, amount=None):
        buyer = buyer or self.buyer
        return self.db.create_order(
            buyer_id=buyer["id"], listing_id=self.listing["id"],
            amount_stars=amount or self.listing["price_stars"],
            ttl_minutes=30, shop_id=self.listing.get("shop_id"))


class PaymentSecurityTest(Base):
    def pre_checkout(self, order, payer=42, amount=None, currency="XTR"):
        self.bot.handle_pre_checkout({
            "id": "q1", "from": {"id": payer}, "currency": currency,
            "total_amount": amount or order["amount_stars"],
            "invoice_payload": json.dumps(
                {"order_id": order["id"], "listing_id": self.listing["id"]}),
        })
        return self.api.pre_checkout[-1][1]

    def test_pre_checkout_happy_and_rejections(self):
        order = self.make_order()
        self.assertTrue(self.pre_checkout(order))
        self.assertFalse(self.pre_checkout(order, payer=999))       # чужой
        self.assertFalse(self.pre_checkout(order, amount=1))        # сумма
        self.assertFalse(self.pre_checkout(order, currency="USD"))  # валюта

    def test_pre_checkout_expired_order_refused(self):
        order = self.make_order()
        self.db.execute("UPDATE orders SET expires_at = '2000-01-01T00:00:00+00:00' "
                        "WHERE id = ?", (order["id"],))
        self.assertFalse(self.pre_checkout(self.db.order(order["id"])))

    def pay(self, order, user=None, amount=None, charge="charge-1"):
        user = user or self.buyer
        self.bot.handle_successful_payment(user["telegram_id"], user, {
            "invoice_payload": json.dumps({"order_id": order["id"]}),
            "total_amount": amount or order["amount_stars"],
            "currency": "XTR",
            "telegram_payment_charge_id": charge,
        })

    def test_successful_payment_delivers_once(self):
        order = self.make_order()
        self.pay(order)
        self.assertIn("Координаты открыты", self.api.texts())
        balance = self.db.balance(self.listing["author_id"])
        self.assertGreater(balance, 0)
        # Redelivery same charge: no double credit.
        self.pay(order)
        self.assertEqual(self.db.balance(self.listing["author_id"]), balance)
        # Second payment, new charge, same order: still no double credit.
        self.pay(order, charge="charge-2")
        self.assertEqual(self.db.balance(self.listing["author_id"]), balance)
        self.assertIn("уже был оплачен", self.api.texts())

    def test_payment_by_other_buyer_not_credited(self):
        order = self.make_order()
        stranger = self.db.upsert_user(999, "stranger", "S")
        self.pay(order, user=stranger)
        self.assertEqual(self.db.balance(self.listing["author_id"]), 0)
        self.assertNotIn("Координаты открыты", self.api.texts())

    def test_payment_wrong_amount_not_credited(self):
        order = self.make_order()
        self.pay(order, amount=1)
        self.assertEqual(self.db.balance(self.listing["author_id"]), 0)

    def test_self_purchase_blocked(self):
        author = self.db.one("SELECT * FROM users WHERE id = ?",
                             (self.listing["author_id"],))
        self.bot.start_buy(author["telegram_id"], author, self.listing["id"])
        self.assertEqual(self.api.invoices, [])
        self.assertIn("собственное место", self.api.texts())


class OwnershipTest(Base):
    def buy(self):
        order = self.make_order()
        self.bot.handle_successful_payment(42, self.buyer, {
            "invoice_payload": json.dumps({"order_id": order["id"]}),
            "total_amount": order["amount_stars"], "currency": "XTR",
            "telegram_payment_charge_id": "charge-own"})
        return self.db.one("SELECT * FROM purchases")

    def test_stranger_cannot_review_others_purchase(self):
        purchase = self.buy()
        self.bot.handle_callback(cb(999, f"review_rate:{purchase['id']}:5"))
        self.assertIn("не ваша", self.api.texts())
        self.assertEqual(self.db.reviews(), [])

    def test_owner_review_flow_and_coordinate_redaction(self):
        purchase = self.buy()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.bot.handle_message(msg(42, tomorrow))
        self.bot.handle_callback(cb(42, f"review_rate:{purchase['id']}:5"))
        self.bot.handle_message(msg(42, "Отлично! Точка 48.464700, 35.046200 супер"))
        reviews = self.db.reviews()
        self.assertEqual(len(reviews), 1)
        self.assertNotIn("48.464700", reviews[0]["text"])
        self.assertIn("скрыты", reviews[0]["text"])

    def test_visit_date_in_past_rejected(self):
        self.buy()
        self.bot.handle_message(msg(42, "2020-01-01"))
        self.assertIn("ближайший год", self.api.texts())

    def test_crowd_warning_for_second_buyer(self):
        purchase = self.buy()
        visit = date.today() + timedelta(days=5)
        self.db.set_visit_date(purchase["id"], visit)
        other = self.db.upsert_user(43, "other", "Other")
        order = self.make_order(buyer=other)
        self.bot.handle_successful_payment(43, other, {
            "invoice_payload": json.dumps({"order_id": order["id"]}),
            "total_amount": order["amount_stars"], "currency": "XTR",
            "telegram_payment_charge_id": "charge-crowd"})
        self.bot.handle_message(msg(43, (visit + timedelta(days=2)).isoformat()))
        self.assertIn("толпа", self.api.texts())


class MoneyRaceTest(Base):
    def test_coupon_cannot_be_held_twice_or_by_stranger(self):
        self.db.activate_promo(self.buyer["id"], "WELCOME10")
        coupon = self.db.best_active_coupon(self.buyer["id"])
        listing2 = self.db.listings()[1]
        self.db.create_order(buyer_id=self.buyer["id"],
                             listing_id=self.listing["id"], amount_stars=450,
                             user_promo_id=coupon["user_promo_id"])
        with self.assertRaises(ValueError):
            self.db.create_order(buyer_id=self.buyer["id"],
                                 listing_id=listing2["id"], amount_stars=450,
                                 user_promo_id=coupon["user_promo_id"])
        stranger = self.db.upsert_user(999, "s", "S")
        with self.assertRaises(ValueError):
            self.db.create_order(buyer_id=stranger["id"],
                                 listing_id=listing2["id"], amount_stars=450,
                                 user_promo_id=coupon["user_promo_id"])

    def test_concurrent_withdrawals_cannot_double_spend(self):
        author = self.db.upsert_user(44, "author", "A")
        listing = dict(self.listing, author_id=author["id"])
        self.db.record_purchase(buyer_id=self.buyer["id"], listing=listing,
                                amount_stars=2000, commission=0,
                                author_amount=2000, charge_id="c-race")
        results = []
        threads = [threading.Thread(
            target=lambda: results.append(
                self.db.request_withdrawal(author["id"], 1500, "TON", 1000)[0]))
            for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.db.balance(author["id"]), 500)

    def test_commission_clamped(self):
        self.assertEqual(commission_stars(500, fixed=-100, percent=-5), 0)
        self.assertEqual(commission_stars(500, fixed=5, percent=500), 500)

    def test_record_purchase_amounts_must_add_up(self):
        with self.assertRaises(ValueError):
            self.db.record_purchase(
                buyer_id=self.buyer["id"], listing=self.listing,
                amount_stars=500, commission=10, author_amount=999,
                charge_id="c-bad")


class AdminSecurityTest(Base):
    def setUp(self):
        super().setUp()
        self.config = Config(admin_password="strong-password-123",
                             admin_port=0)
        self.server = run_admin(self.config, self.db)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.auth = "Basic " + base64.b64encode(
            b"admin:strong-password-123").decode()

    def tearDown(self):
        self.server.shutdown()
        super().tearDown()

    def request(self, path, data=None, auth=True, headers=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data.encode() if data else None,
            headers={**( {"Authorization": self.auth} if auth else {}),
                     **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read().decode()

    def test_auth_required_and_security_headers(self):
        status, _, _ = self.request("/", auth=False)
        self.assertEqual(status, 401)
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertIn("Content-Security-Policy", headers)
        self.assertIn("name=csrf", body + self.request("/countries")[2])

    def test_post_without_csrf_rejected_with_csrf_ok(self):
        status, _, _ = self.request("/countries/delete", data="id=1")
        self.assertEqual(status, 403)
        _, _, body = self.request("/countries")
        token = body.split("name=csrf value=")[1].split(">")[0]
        status, _, _ = self.request(
            "/promos/add",
            data=f"csrf={token}&code=TEST20&discount_percent=20&max_uses=0")
        self.assertEqual(status, 200)
        self.assertIsNotNone(self.db.promo_by_code("TEST20"))

    def test_promo_validation(self):
        app = AdminApp(self.config, self.db)
        _, message = app.handle_post("/promos/add", {
            "code": ["EVIL"], "discount_percent": ["500"]})
        self.assertIn("err", message)
        self.assertIsNone(self.db.promo_by_code("EVIL"))

    def test_import_sql_injection_via_column_name(self):
        data = export_json(self.db)
        data["tables"]["users"] = [{
            "id": 1, "telegram_id": 1, "created_at": "2026-01-01",
            "username) VALUES (1); DROP TABLE users; --": "x"}]
        import_json(self.db, data)  # must not drop or crash
        self.assertIsNotNone(self.db.one("SELECT * FROM users WHERE id = 1"))

    def test_export_has_no_child_tokens(self):
        owner = self.db.upsert_user(777, "o", "O")
        self.db.register_managed_bot(owner["id"], 555, "child_bot", "Child",
                                     "enc:v1:secret")
        data = export_json(self.db)
        self.assertEqual(data["tables"]["managed_bots"][0]["token"], "")


class InputSafetyTest(Base):
    def test_html_injection_escaped_in_card_and_reviews(self):
        evil = self.db.upsert_user(66, "<script>", "<b>hax</b>")
        listing_id = self.db.create_listing(
            author_id=evil["id"], shop_id=self.db.main_shop()["id"],
            country_id=self.listing["country_id"],
            city_id=self.listing["city_id"],
            category_id=self.listing["category_id"],
            title="<b>FAKE</b>", description="<script>alert(1)</script>",
            price_stars=500, coordinates_text="secret", status="approved")
        self.bot.show_listing(42, listing_id, self.buyer)
        joined = "\n".join([m[1] for m in self.api.messages]
                           + [p[2] for p in self.api.photos])
        self.assertNotIn("<script>", joined)
        self.assertIn("&lt;script&gt;", joined)
        self.assertNotIn("secret", joined)  # coordinates never in preview

    def test_safe_url_rules(self):
        self.assertTrue(is_safe_https_url("https://example.com/a.jpg"))
        for bad in ("javascript:alert(1)", "http://example.com/a.jpg",
                    "https://127.0.0.1/a.jpg", "https://user:pw@example.com/",
                    "data:image/png;base64,x"):
            self.assertFalse(is_safe_https_url(bad), bad)

    def test_redact_coordinates(self):
        self.assertNotIn("48.4647", redact_coordinates("точка 48.464700, 35.046200"))

    def test_malformed_callback_does_not_crash(self):
        for data in ("buy:abc", "listing:", "cat:x:y:z", "review_rate:1:99",
                     "", "unknown:1"):
            self.bot.handle_callback(cb(42, data))

    def test_group_chat_and_bot_senders_ignored(self):
        self.bot.handle_message({
            "chat": {"id": -100, "type": "supergroup"},
            "from": {"id": 42}, "text": "/start"})
        self.assertEqual(self.api.messages, [])

    def test_promo_brute_force_rate_limited(self):
        self.bot.handle_callback(cb(42, "promo:activate"))
        for i in range(8):
            self.states_reset()
            self.bot.handle_message(msg(42, f"GUESS{i}"))
        self.assertIn("Слишком много попыток", self.api.texts())

    def states_reset(self):
        self.bot.states[42] = {"step": "promo_code"}


class ChildIsolationTest(Base):
    def test_child_bot_cannot_see_main_listing_or_personal_bot(self):
        owner = self.db.upsert_user(777, "owner", "Owner")
        shop_id = self.db.create_shop(owner_id=owner["id"], name="Shop")
        child_api = FakeAPI()
        child = Bot(Config(), self.db, api=child_api, shop_id=shop_id,
                    shop_name="Shop")
        child.show_listing(42, self.listing["id"], self.buyer)
        self.assertIn("недоступна", child_api.texts())
        child.handle_callback(cb(42, "personal_bot"))
        self.assertNotIn("Создать персонального бота", child_api.texts())
        child.start_buy(42, self.buyer, self.listing["id"])
        self.assertEqual(child_api.invoices, [])


class FunctionSimulationTest(Base):
    """Every menu section, simulated updates, no Stars spent."""

    def test_all_sections(self):
        b, api = self.bot, self.api
        b.handle_message(msg(42, "/start"))
        self.assertIn("👋", api.texts())
        for data, needle in [
                ("history", "Покупок пока нет"),
                ("topup", "Пополнение Telegram Stars"),
                ("discounts", "WELCOME10"),
                ("coupons", "нет купонов"),
                ("balance_history", "История балансов"),
                ("reviews", "Отзывов пока нет"),
                ("terms", "Правила и условия"),
                ("support", "Поддержка"),
                ("ads", "Реклама"),
                ("personal_bot", "Персональный бот")]:
            api.messages.clear()
            b.handle_callback(cb(42, data))
            self.assertIn(needle, api.texts(), data)
        b.handle_message(msg(42, "/terms"))
        self.assertIn("30 минут", api.texts())
        b.handle_message(msg(42, "/paysupport"))
        self.assertIn("Оплата и возвраты Stars", api.texts())
        # Every country -> cities
        for country in self.db.countries():
            api.messages.clear()
            b.handle_callback(cb(42, f"country:{country['id']}"))
            self.assertIn(country["name"], api.texts())
        # Promo activation + coupon applied to price
        b.handle_callback(cb(42, "promo:activate"))
        b.handle_message(msg(42, "WELCOME10"))
        self.assertIn("скидка 10%", api.texts())
        b.handle_callback(cb(42, "coupons"))
        self.assertIn("WELCOME10", api.texts())
        # Withdrawal with empty balance is refused politely
        b.handle_callback(cb(42, "withdraw"))
        b.handle_message(msg(42, "1000"))
        b.handle_message(msg(42, "TON wallet"))
        self.assertIn("Недостаточно средств", api.texts())
        # Catalog walk: Ukraine -> Dnipro -> river -> card -> buy invoice
        ua = self.db.countries()[0]
        dnipro = [c for c in self.db.cities(ua["id"]) if c["name"] == "Днепр"][0]
        river = [c for c in self.db.categories() if c["slug"] == "river"][0]
        b.handle_callback(cb(42, f"city:{dnipro['id']}"))
        buttons = [btn["text"] for row in api.messages[-1][2]["inline_keyboard"]
                   for btn in row]
        self.assertTrue(any("Речки и водопады" in t for t in buttons), buttons)
        b.handle_callback(cb(42, f"cat:{dnipro['id']}:{river['id']}"))
        buttons = [btn["text"] for row in api.messages[-1][2]["inline_keyboard"]
                   for btn in row]
        self.assertTrue(any("Рассвет над рекой" in t for t in buttons), buttons)
        b.handle_callback(cb(42, f"listing:{self.listing['id']}"))
        b.handle_callback(cb(42, f"buy:{self.listing['id']}"))
        self.assertEqual(len(api.invoices), 1)
        self.assertEqual(api.invoices[0][1]["amount_stars"], 45)  # -90% акция, затем -10% купон
        # Auto-cancel sweep after 30 minutes notifies the buyer
        self.db.execute(
            "UPDATE orders SET expires_at = '2000-01-01T00:00:00+00:00' "
            "WHERE status = 'pending'")
        api.messages.clear()
        self.assertEqual(b.sweep_expired_orders(), 1)
        self.assertIn("Резервация отменена", api.texts())
        self.assertIn("без напоминания".replace("без напоминания", "автоматически"),
                      api.texts())

    def test_add_listing_dialog_and_moderation(self):
        b, api = self.bot, self.api
        author_id = 4242
        b.handle_callback(cb(author_id, "add:start"))
        ua = self.db.countries()[0]
        dnipro = [c for c in self.db.cities(ua["id"]) if c["name"] == "Днепр"][0]
        river = [c for c in self.db.categories() if c["slug"] == "river"][0]
        b.handle_callback(cb(author_id, "add_type:digital"))
        b.handle_callback(cb(author_id, f"add_country:{ua['id']}"))
        region = [r for r in self.db.regions(ua["id"])
                  if r["name"] == "Днепропетровская"][0]
        b.handle_callback(cb(author_id, f"add_region:{region['id']}"))
        b.handle_callback(cb(author_id, f"add_city:{dnipro['id']}"))
        b.handle_callback(cb(author_id, f"add_cat:{river['id']}"))
        b.handle_message(msg(author_id, "Моё место"))
        b.handle_message(msg(author_id, "Красиво на рассвете у реки"))
        b.handle_callback(cb(author_id, "add_skip"))  # без фото
        b.handle_message(msg(author_id, "48.1, 35.1"))
        b.handle_message(msg(author_id, "на рассвете"))
        b.handle_callback(cb(author_id, "add_difficulty:easy"))
        b.handle_callback(cb(author_id, "add_access:free"))
        b.handle_message(msg(author_id, "500"))
        b.handle_callback(cb(author_id, "add_confirm"))
        self.assertIn("на модерацию", api.texts())
        pending = self.db.listings(status="pending")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["title"], "Моё место")
        # Not visible to buyers until approved
        self.assertNotIn(pending[0]["id"],
                         [l["id"] for l in self.db.listings()])

    def test_pagination(self):
        main_shop = self.db.main_shop()["id"]
        for i in range(15):
            self.db.create_listing(
                author_id=self.listing["author_id"], shop_id=main_shop,
                country_id=self.listing["country_id"],
                city_id=self.listing["city_id"],
                category_id=self.listing["category_id"],
                title=f"Место {i}", price_stars=500,
                coordinates_text="x", status="approved")
        self.bot.show_listings(42, self.listing["city_id"],
                               self.listing["category_id"], page=0)
        markup = self.api.messages[-1][2]
        buttons = [b["text"] for row in markup["inline_keyboard"] for b in row]
        self.assertTrue(any("Вперёд" in t for t in buttons), buttons)
        self.assertIn("›", self.api.texts())  # breadcrumbs


if __name__ == "__main__":
    unittest.main()


class PromoWithdrawalTest(unittest.TestCase):
    def test_promo_boundary_dates(self):
        from app.logic import effective_min_withdrawal
        # Акция до 1 марта 2027: 28 февраля ещё действует, 1 марта — нет.
        self.assertEqual(
            effective_min_withdrawal(date(2027, 2, 28), 1000), (100, True))
        self.assertEqual(
            effective_min_withdrawal(date(2027, 3, 1), 1000), (1000, False))
        self.assertEqual(
            effective_min_withdrawal(date(2026, 12, 21), 1000), (100, True))

    def test_withdraw_screen_shows_promo(self):
        tmp = tempfile.TemporaryDirectory()
        db = Database(os.path.join(tmp.name, "t.db"))
        seed(db)
        api = FakeAPI()
        bot = Bot(Config(), db, api=api)
        user = db.upsert_user(42, "u", "U")
        bot.show_withdraw(42, user)
        self.assertIn("Акция до 1 марта: минимальный вывод всего 100 ⭐",
                      api.texts())
        self.assertIn("Минимум для заявки: 100 ⭐", api.texts())
        db.conn.close()
        tmp.cleanup()


class PartnershipTest(Base):
    def test_proposal_saved_and_visible_in_admin(self):
        self.bot.handle_callback(cb(42, "partnership"))
        self.assertIn("Сотрудничество", self.api.texts())
        self.bot.handle_message(msg(42, "Я гид по Днепру, предлагаю места"))
        self.assertIn("получено", self.api.texts())
        proposals = self.db.partnership_proposals()
        self.assertEqual(len(proposals), 1)
        self.assertIn("гид", proposals[0]["text"])
        app = AdminApp(Config(admin_password="x" * 12), self.db)
        page = app.partnerships_page().decode()
        self.assertIn("гид по Днепру", page)

    def test_partnership_in_menu_main_only(self):
        labels = [label for row in self.bot.more_rows() for label, _ in row]
        self.assertIn("🤝 Предложение сотрудничества", labels)
        main = [label for row in self.bot.main_menu_rows() for label, _ in row]
        self.assertNotIn("🤝 Предложение сотрудничества", main)


class NavigationEditTest(Base):
    def test_callback_edits_previous_message(self):
        edits = []
        self.api.edit_message_text = lambda chat_id, mid, text, markup=None: \
            edits.append((chat_id, mid, text)) or {}
        self.api.delete_message = lambda chat_id, mid: {}
        callback = cb(42, "history")
        callback["message"]["message_id"] = 777
        self.bot.handle_callback(callback)
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0][1], 777)

    def test_coordinates_message_never_edited(self):
        edits = []
        self.api.edit_message_text = lambda *a, **k: edits.append(a) or {}
        self.api.delete_message = lambda *a, **k: {}
        order = self.make_order()
        self.bot._nav[42] = 555
        self.bot.handle_successful_payment(42, self.buyer, {
            "invoice_payload": json.dumps({"order_id": order["id"]}),
            "total_amount": order["amount_stars"], "currency": "XTR",
            "telegram_payment_charge_id": "charge-nav"})
        self.assertIn("Координаты открыты", self.api.texts())
        self.assertFalse(any("Координаты открыты" in str(e) for e in edits))


class ManagedBotTokenIdTest(Base):
    def test_token_fetched_by_bot_id_not_owner_id(self):
        calls = []
        self.api.get_managed_bot_token = lambda bot_id: \
            calls.append(bot_id) or "123:child-token"
        config = Config(token_encryption_key="k" * 40,
                        manager_bot_username="places_market_bot")
        bot = Bot(config, self.db, api=self.api)
        bot.handle_managed_bot({
            "managed_bot": {
                "user": {"id": 8597607034, "first_name": "Owner"},
                "bot": {"id": 9188762589,
                        "username": "wienspa_places_market_bot",
                        "first_name": "Мой маркетплейс мест"}}})
        self.assertEqual(calls, [9188762589])  # bot id, NOT owner id
        row = self.db.one("SELECT * FROM managed_bots")
        self.assertTrue(row["token"].startswith("enc:v1:"))
        self.assertNotIn("child-token", row["token"])


class CommissionAndPaymentsTest(Base):
    def test_default_commission_is_15_percent(self):
        self.assertEqual(self.bot.commission_fixed(), 0)
        self.assertEqual(self.bot.commission_percent(), 15.0)
        order = self.make_order()
        self.bot.handle_successful_payment(42, self.buyer, {
            "invoice_payload": json.dumps({"order_id": order["id"]}),
            "total_amount": order["amount_stars"], "currency": "XTR",
            "telegram_payment_charge_id": "charge-commission"})
        purchase = self.db.one("SELECT * FROM purchases")
        self.assertEqual(purchase["commission_stars"],
                         round(order["amount_stars"] * 0.15))
        self.assertEqual(purchase["author_amount_stars"],
                         order["amount_stars"] - purchase["commission_stars"])

    def test_card_crypto_providers_disabled_for_digital(self):
        from app.payments import (PaymentProviderDisabled, PaymentRequest,
                                  provider_for)
        req = PaymentRequest(amount=500, currency="XTR",
                             description="card", payload="{}", digital=True)
        self.assertEqual(provider_for(req).name, "telegram_stars")
        for name in ("card", "crypto"):
            with self.assertRaises(PaymentProviderDisabled):
                provider_for(req, name)
