"""Product types + moderation, expedited moderation, Instagram/socials,
referral-link owner display, Telegram affiliate section."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.admin import AdminApp
from app.bot import Bot
from app.config import Config
from app.db import Database
from app.logic import (normalize_instagram, normalize_social, social_buttons,
                       social_url)
from app.seed import seed


class FakeAPI:
    def __init__(self):
        self.messages = []
        self.invoices = []
        self.pre_checkout = []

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


class SocialLogicTest(unittest.TestCase):
    def test_instagram_validation_and_empty_default(self):
        self.assertEqual(normalize_instagram(""), "")
        self.assertEqual(normalize_instagram("-"), "")
        self.assertEqual(normalize_instagram("@My.Places"), "my.places")
        self.assertEqual(
            normalize_instagram("https://instagram.com/My_Places/?x=1"),
            "my_places")
        self.assertIsNone(normalize_instagram("bad name!"))
        self.assertIsNone(normalize_instagram(".hidden"))
        self.assertIsNone(normalize_instagram("a..b"))

    def test_socials_validation(self):
        self.assertEqual(normalize_social("tiktok", "@My.Places"), "my.places")
        self.assertEqual(normalize_social("tiktok", "https://tiktok.com/@abc"),
                         "abc")
        self.assertIsNone(normalize_social("tiktok", "bad name"))
        self.assertEqual(normalize_social("youtube", "@myplaces"),
                         "https://youtube.com/@myplaces")
        self.assertEqual(
            normalize_social("youtube", "https://youtube.com/@myplaces"),
            "https://youtube.com/@myplaces")
        self.assertIsNone(normalize_social("youtube", "https://evil.example/x"))
        self.assertEqual(normalize_social("telegram_channel", "https://t.me/my_places"),
                         "my_places")
        self.assertIsNone(normalize_social("telegram_channel", "x"))
        self.assertEqual(normalize_social("website", "example.com/shop"),
                         "https://example.com/shop")
        self.assertIsNone(normalize_social("website", "javascript:alert(1)"))
        self.assertEqual(normalize_social("website", ""), "")

    def test_social_buttons_only_filled(self):
        self.assertEqual(social_buttons({}), [])
        self.assertEqual(social_buttons({"instagram": "", "tiktok": ""}), [])
        buttons = social_buttons({"instagram": "my.places",
                                  "website": "example.com"})
        self.assertEqual([label for label, _ in buttons],
                         ["📸 Instagram", "🌐 Сайт"])
        self.assertEqual(social_url("tiktok", "abc"),
                         "https://tiktok.com/@abc")


class ModerationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        seed(self.db)
        self.api = FakeAPI()
        self.config = Config(owner_telegram_id=999,
                             manager_bot_username="places_market_bot")
        self.bot = Bot(self.config, self.db, api=self.api)
        self.seller = self.db.upsert_user(1001, "seller", "Seller")
        self.country = self.db.countries()[0]
        self.city = self.db.cities(self.country["id"])[0]
        self.category = self.db.categories()[0]

    def tearDown(self):
        self.tmp.cleanup()

    def make_listing(self, product_type="physical", title="Товар"):
        return self.db.create_listing(
            author_id=self.seller["id"], shop_id=self.bot.own_shop_id,
            country_id=self.country["id"], city_id=self.city["id"],
            category_id=self.category["id"], title=title, price_stars=500,
            coordinates_text="детали", product_type=product_type,
            price_amount="10.00", price_currency="USD", status="pending")

    def test_physical_pending_until_moderation(self):
        lid = self.make_listing("physical")
        self.assertEqual(self.db.listings(status="approved",
                                          author_id=self.seller["id"]), [])
        self.bot.show_listing(1001, lid, self.seller)
        self.assertIn("недоступна", self.api.messages[-1][1])
        self.db.moderate_listing(lid, status="approved")
        self.assertEqual(len(self.db.listings(
            status="approved", author_id=self.seller["id"])), 1)

    def test_add_flow_asks_type_and_physical_moderation_text(self):
        self.bot.add_listing_start(1001, self.seller)
        text = self.api.messages[-1][1]
        self.assertIn("Что продаёте", text)
        self.bot.add_listing_type(1001, self.seller, "physical")
        self.assertIn("обязательную модерацию", self.api.messages[-1][1])
        self.assertIn("репутации", self.api.messages[-1][1])
        draft = self.bot.states[1001]["draft"]
        self.assertEqual(draft["product_type"], "physical")

    def test_move_and_block_with_reason(self):
        lid = self.make_listing("digital")
        other_cat = self.db.categories()[1]
        moved = self.db.moderate_listing(
            lid, status="pending", product_type="service",
            category_id=other_cat["id"], reason="Это услуга, не координаты")
        self.assertEqual(moved["product_type"], "service")
        self.assertEqual(moved["category_id"], other_cat["id"])
        self.assertEqual(moved["moderation_reason"],
                         "Это услуга, не координаты")
        blocked = self.db.moderate_listing(lid, status="blocked",
                                           reason="Нарушение правил оплаты")
        self.assertEqual(blocked["status"], "blocked")

    def test_block_seller_hides_listings_and_stops_adding(self):
        lid = self.make_listing("digital")
        self.db.moderate_listing(lid, status="approved")
        self.db.set_seller_blocked(self.seller["id"], True, "Спам")
        self.assertEqual(self.db.listing(lid)["status"], "blocked")
        self.bot.add_listing_start(1001, self.seller)
        self.assertIn("заблокирован", self.api.messages[-1][1])
        self.assertIn("Спам", self.api.messages[-1][1])
        self.db.set_seller_blocked(self.seller["id"], False)
        self.bot.add_listing_start(1001, self.seller)
        self.assertIn("Что продаёте", self.api.messages[-1][1])

    def test_expedited_payment_queue_notify_idempotent(self):
        first = self.make_listing("physical", "Первый")
        second = self.make_listing("physical", "Второй")
        self.bot.start_expedite(1001, self.seller, second)
        self.assertEqual(len(self.api.invoices), 1)
        invoice = self.api.invoices[0][1]
        self.assertEqual(invoice["amount_stars"], 100)  # Law default
        payload = json.loads(invoice["payload"])
        self.assertEqual(payload["kind"], "expedited_moderation")
        # Pre-checkout validates seller + amount.
        self.bot.handle_pre_checkout({
            "id": "q1", "from": {"id": 1001}, "currency": "XTR",
            "total_amount": 100, "invoice_payload": invoice["payload"]})
        self.assertTrue(self.api.pre_checkout[-1][1])
        payment = {"total_amount": 100, "currency": "XTR",
                   "invoice_payload": invoice["payload"],
                   "telegram_payment_charge_id": "charge-exp-1"}
        self.bot.handle_successful_payment(1001, self.seller, payment)
        queue = self.db.moderation_queue()
        self.assertEqual(queue[0]["id"], second)  # expedited jumps queue
        self.assertEqual(queue[1]["id"], first)
        # Emergency notification to owner.
        owner_msgs = [t for chat, t, _ in self.api.messages if chat == 999]
        self.assertTrue(any("ускоренная модерация" in t for t in owner_msgs))
        # Redelivery: no second notification, still one paid record.
        self.bot.handle_successful_payment(1001, self.seller, payment)
        owner_msgs2 = [t for chat, t, _ in self.api.messages if chat == 999]
        self.assertEqual(len(owner_msgs), len(owner_msgs2))
        paid = self.db.query(
            "SELECT * FROM moderation_payments WHERE status = 'paid'")
        self.assertEqual(len(paid), 1)
        # Honest text: no approval guarantee.
        seller_msgs = [t for chat, t, _ in self.api.messages if chat == 1001]
        self.assertTrue(any("не гарантирует одобрение" in t
                            for t in seller_msgs))

    def test_expedited_price_is_boss_setting(self):
        self.db.set_setting("expedited_moderation_price_stars", "250")
        lid = self.make_listing("service")
        self.bot.start_expedite(1001, self.seller, lid)
        self.assertEqual(self.api.invoices[0][1]["amount_stars"], 250)
        self.db.set_setting("expedited_moderation_enabled", "0")
        lid2 = self.make_listing("service", "Ещё")
        self.bot.start_expedite(1001, self.seller, lid2)
        self.assertEqual(len(self.api.invoices), 1)  # no new invoice

    def test_profile_referral_owner_and_share_and_socials(self):
        self.bot.show_profile(1001, self.seller)
        text, markup = self.api.messages[-1][1], self.api.messages[-1][2]
        self.assertIn("Твоя ссылка", text)
        self.assertIn("@seller", text)
        self.assertIn("ref_", text)
        buttons = [b for row in markup["inline_keyboard"] for b in row]
        share = [b for b in buttons if "Поделиться" in b["text"]]
        self.assertTrue(share and share[0]["url"].startswith(
            "https://t.me/share/url?url="))
        # Socials empty by default: no social buttons in menu.
        flat = [label for row in self.bot.main_menu_rows() for label, _ in row]
        self.assertNotIn("📸 Instagram", flat)
        self.db.set_user_social(self.seller["id"], "instagram", "my.places")
        lid = self.make_listing("digital")
        self.db.moderate_listing(lid, status="approved")
        self.bot.show_listing(2002, lid, self.db.upsert_user(2002, "b", "B"))
        _chat, caption, markup = self.api.messages[-1]
        # Law: contact with the author only through the bot — no direct
        # social links / username on the card, relay button instead.
        self.assertNotIn("@my.places", caption)
        buttons = [b for row in markup["inline_keyboard"] for b in row]
        self.assertFalse(any("instagram.com" in (b.get("url") or "")
                             for b in buttons))
        self.assertTrue(any("Написать автору" in b["text"]
                            for b in buttons))

    def test_affiliate_section_default_off_and_instructions(self):
        self.bot.show_affiliate(1001, self.seller)
        text = self.api.messages[-1][1]
        self.assertIn("выключена", text)
        self.assertIn("My Stars", text)
        self.assertIn("только повышать", text)
        self.assertIn("Bot API", text)
        self.db.set_setting("affiliate_enabled", "1")
        self.db.set_setting("affiliate_percent", "20")
        self.db.set_setting("affiliate_duration_months", "6")
        self.bot.show_affiliate(1001, self.seller)
        self.assertIn("20%", self.api.messages[-1][1])

    def test_admin_referrals_show_owner_and_awards(self):
        friend = self.db.upsert_user(1002, "friend", "Friend")
        code = self.db.ensure_referral_code(self.seller["id"])
        self.db.execute(
            "INSERT INTO referrals (inviter_id, invitee_id, code, bound_at) "
            "VALUES (?,?,?,datetime('now'))",
            (self.seller["id"], friend["id"], code))
        app = AdminApp(self.config, self.db)
        html = app.campaigns_page().decode()
        self.assertIn("Владелец ссылки", html)
        self.assertIn("@seller", html)
        self.assertIn("ref_" + code, html)
        self.assertIn("@friend", html)


if __name__ == "__main__":
    unittest.main()
