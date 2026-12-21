"""Emoji UI: category emoji, rating text, menu/card/purchase rendering,
connector-mode API client (no network: surrogate fn is stubbed)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.bot import Bot
from app.config import Config
from app.db import Database
from app.logic import category_emoji, rating_text
from app.seed import seed
from app.stickers import STICKERS, render_sticker_png, sticker_pack_name
from app.telegram_api import TelegramAPI, TelegramError


class FakeAPI:
    def __init__(self):
        self.messages = []
        self.photos = []
        self.stickers = []
        self.invoices = []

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
        self.stickers.append((chat_id, file_id))
        return {}

    def send_stars_invoice(self, chat_id, **kw):
        self.invoices.append((chat_id, kw))
        return {}

    def answer_callback(self, callback_id, text=""):
        return {}

    def get_me(self):
        return {"username": "places_market_bot"}


class EmojiLogicTest(unittest.TestCase):
    def test_category_emoji(self):
        self.assertEqual(category_emoji("landscape"), "🏞")
        self.assertEqual(category_emoji("abandoned"), "🏚")
        self.assertEqual(category_emoji("river"), "🌊")
        self.assertEqual(category_emoji("unknown"), "📍")
        self.assertEqual(category_emoji(None), "📍")

    def test_rating_text(self):
        self.assertIn("без отзывов", rating_text(None, 0))
        self.assertEqual(rating_text(4.8, 1), "⭐ 4.8 (1 отзыв)")
        self.assertEqual(rating_text(5.0, 3), "⭐ 5.0 (3 отзыва)")
        self.assertEqual(rating_text(4.5, 12), "⭐ 4.5 (12 отзывов)")

    def test_sticker_pack_name(self):
        self.assertEqual(sticker_pack_name("@places_market_bot"),
                         "places_market_by_places_market_bot")

    def test_sticker_png_renders(self):
        try:
            png = render_sticker_png(*STICKERS["welcome"])
        except ImportError:
            self.skipTest("Pillow not installed")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertGreater(len(png), 1000)


class ConnectorModeTest(unittest.TestCase):
    def test_connector_url_uses_raw_surrogate(self):
        api = TelegramAPI(connector="custom.telegram-bot")
        api._entry_fn = lambda name: {
            "surrogate": "hsurr:test123",
            "placement": {"url_path_segment": "/bot{}"},
        }
        url = api._url("getMe")
        self.assertEqual(url, "https://api.telegram.org/bothsurr:test123/getMe")
        self.assertNotIn("%3A", url)  # quoting breaks the swap -> 404

    def test_token_mode_url(self):
        api = TelegramAPI("123:abc")
        self.assertEqual(api._url("getMe"),
                         "https://api.telegram.org/bot123:abc/getMe")

    def test_no_auth_raises(self):
        with self.assertRaises(TelegramError):
            TelegramAPI("")


class BotUiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        seed(self.db)
        self.api = FakeAPI()
        self.bot = Bot(Config(), self.db, api=self.api)
        self.user = self.db.upsert_user(42, "buyer", "Buyer")

    def tearDown(self):
        self.tmp.cleanup()

    def test_menu_ukraine_first_with_emoji(self):
        rows = self.bot.main_menu_rows()
        # Countries: one per row, full name, Ukraine first.
        self.assertEqual(len(rows[0]), 1)
        self.assertTrue(rows[0][0][0].startswith("🌻"), rows[0])  # neutral icon, no flag
        self.assertIn("Украина", rows[0][0][0])
        flat = [label for row in rows for label, _ in row]
        for needle in ("✨ Добавить товар или место", "🎁 Акции и приведи друга",
                       "🤖 Персональный бот", "👤 Профиль", "ℹ️ Ещё",
                       "🆘 Поддержка"):
            self.assertIn(needle, flat)
        # Secondary stuff moved out of the main menu.
        for gone in ("📜 История покупок", "🎟 Купоны на скидку",
                     "📢 Размести свою рекламу"):
            self.assertNotIn(gone, flat)
        more = [label for row in self.bot.more_rows() for label, _ in row]
        self.assertIn("📢 Размести свою рекламу", more)

    def test_start_greeting(self):
        self.bot.handle_message({"chat": {"id": 42},
                                 "from": {"id": 42, "first_name": "B"},
                                 "text": "/start"})
        text = self.api.messages[-1][1]
        self.assertIn("👋", text)
        self.assertIn("⭐", text)
        self.assertIn("🌍", text)

    def test_listing_card_has_emoji_rating_and_buy_price(self):
        listing = self.db.listings()[0]
        self.bot.show_listing(42, listing["id"], self.user)
        captions = [p[2] for p in self.api.photos] + \
                   [m[1] for m in self.api.messages]
        joined = "\n".join(captions)
        self.assertIn("⭐ пока без отзывов", joined)
        self.assertIn("район", joined)
        markup = self.api.messages[-1][2] if self.api.messages else None
        buttons = [b["text"] for row in (markup or {}).get("inline_keyboard", [])
                   for b in row]
        self.assertTrue(any("🛒 Купить координаты" in b and "⭐" in b
                            for b in buttons), buttons)

    def test_purchase_message_celebrates_and_eco(self):
        listing = self.db.listings()[0]
        order = self.db.create_order(buyer_id=self.user["id"],
                                     listing_id=listing["id"],
                                     amount_stars=listing["price_stars"],
                                     ttl_minutes=30,
                                     shop_id=listing.get("shop_id"))
        import json
        self.bot.handle_successful_payment(42, self.user, {
            "invoice_payload": json.dumps({"order_id": order["id"]}),
            "total_amount": listing["price_stars"],
            "telegram_payment_charge_id": "charge-ui-test",
        })
        joined = "\n".join(m[1] for m in self.api.messages)
        self.assertIn("🎉", joined)
        self.assertIn("🧭", joined)
        self.assertIn("🌿", joined)
        self.assertIn("не мусорьте", joined)


if __name__ == "__main__":
    unittest.main()
