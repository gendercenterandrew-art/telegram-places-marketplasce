import json
import time
import tempfile
import unittest
from pathlib import Path

from app.backup import export_json
from app.bot import Bot
from app.config import Config
from app.crypto import TokenCipher, TokenEncryptionError, is_encrypted
from app.db import Database
from app.seed import seed

KEY = "test-encryption-key-at-least-32-chars-long!!"


class FakeAPI:
    def __init__(self, token=""):
        self.token = token
        self.messages = []
        self.invoices = []

    def get_me(self):
        return {"username": "fake_bot"}

    def get_updates(self, offset=None, timeout=25):
        time.sleep(0.05)
        return []

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))
        return {"message_id": len(self.messages)}

    def answer_callback(self, callback_id, text=""):
        return True

    def send_stars_invoice(self, chat_id, title, description, payload,
                           amount_stars):
        self.invoices.append((chat_id, title, payload, amount_stars))
        return True

    def answer_pre_checkout(self, query_id, ok, error_message=""):
        return True

    def get_managed_bot_token(self, user_id):
        return "123456:child-secret-token"


class CryptoTest(unittest.TestCase):
    def test_roundtrip_tamper_and_wrong_key(self):
        cipher = TokenCipher(KEY)
        stored = cipher.encrypt("123456:child-secret-token")
        self.assertTrue(is_encrypted(stored))
        self.assertNotIn("child-secret", stored)
        self.assertEqual(cipher.decrypt(stored), "123456:child-secret-token")
        tampered = stored[:-4] + ("AAAA" if not stored.endswith("AAAA") else "BBBB")
        with self.assertRaises(TokenEncryptionError):
            cipher.decrypt(tampered)
        with self.assertRaises(TokenEncryptionError):
            TokenCipher("another-key-that-is-also-32-chars!!").decrypt(stored)
        with self.assertRaises(TokenEncryptionError):
            TokenCipher("short")


class ChildBotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        seed(self.db)
        self.config = Config(bot_token="main-token",
                             token_encryption_key=KEY,
                             manager_bot_username="manager_bot")
        self.main_api = FakeAPI("main-token")
        self.child_apis = {}

        def factory(token):
            api = FakeAPI(token)
            self.child_apis[token] = api
            return api

        self.bot = Bot(self.config, self.db, api=self.main_api,
                       api_factory=factory)

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def _create_child_via_update(self):
        self.bot.handle_managed_bot({"managed_bot": {
            "user": {"id": 9001, "username": "owner", "first_name": "Owner"},
            "bot": {"id": 555, "username": "owner_places_bot",
                    "first_name": "Магазин Owner"},
        }})

    def test_managed_bot_token_encrypted_and_child_registered(self):
        self._create_child_via_update()
        row = self.db.one("SELECT * FROM managed_bots")
        self.assertTrue(is_encrypted(row["token"]))
        self.assertNotIn("child-secret", row["token"])
        self.assertEqual(TokenCipher(KEY).decrypt(row["token"]),
                         "123456:child-secret-token")
        shops = self.db.active_managed_shops()
        self.assertEqual(len(shops), 1)
        # Export never carries the token, encrypted or not.
        exported = json.dumps(export_json(self.db))
        self.assertNotIn("child-secret", exported)
        self.assertNotIn(row["token"], exported)

    def test_child_catalog_isolated_and_starts_from_db(self):
        self._create_child_via_update()
        shop = self.db.active_managed_shops()[0]
        owner = self.db.one("SELECT * FROM users WHERE telegram_id = 9001")
        main_listing = self.db.listings()[0]
        child_listing_id = self.db.create_listing(
            author_id=owner["id"], shop_id=shop["shop_id"],
            country_id=main_listing["country_id"],
            city_id=main_listing["city_id"],
            category_id=main_listing["category_id"],
            title="CHILD ONLY place", price_stars=500,
            coordinates_text="1,2", status="approved")
        # Restart path: a fresh manager starts the registered shop.
        self.assertTrue(self.bot.children.start_one(shop, run_async=False))
        child, _thread = self.bot.children._workers[shop["managed_bot_id"]]
        self.assertEqual(child.shop_id, shop["shop_id"])
        titles = [l["title"] for l in
                  self.db.listings(shop_id=child.catalog_shop_id)]
        self.assertEqual(titles, ["CHILD ONLY place"])
        self.assertTrue(child.listing_visible(
            self.db.listing(child_listing_id)))
        self.assertFalse(child.listing_visible(main_listing))
        # Buying another shop's listing inside the child bot is refused.
        buyer = self.db.upsert_user(4242, "buyer", "Buyer")
        child.start_buy(4242, buyer, main_listing["id"])
        self.assertEqual(child.api.invoices, [])
        # Own listing: invoice goes through the child bot's API/token.
        child.start_buy(4242, buyer, child_listing_id)
        self.assertEqual(len(child.api.invoices), 1)
        order = self.db.one("SELECT * FROM orders ORDER BY id DESC")
        self.assertEqual(order["shop_id"], shop["shop_id"])

    def test_legacy_plaintext_token_migrated_on_start(self):
        owner = self.db.upsert_user(9002, "legacy", "Legacy")
        bot_id = self.db.register_managed_bot(
            owner["id"], 777, "legacy_places_bot", "Legacy shop",
            "999:legacy-plain-token")
        shop_id = self.db.create_shop(owner_id=owner["id"], name="Legacy",
                                      managed_bot_id=bot_id)
        row = [r for r in self.db.active_managed_shops()
               if r["shop_id"] == shop_id][0]
        self.assertTrue(self.bot.children.start_one(row, run_async=False))
        stored = self.db.one(
            "SELECT token FROM managed_bots WHERE id = ?", (bot_id,))["token"]
        self.assertTrue(is_encrypted(stored))
        self.assertNotIn("legacy-plain", stored)

    def test_no_key_means_token_not_stored(self):
        config = Config(bot_token="main-token", token_encryption_key="")
        bot = Bot(config, self.db, api=FakeAPI("main-token"),
                  api_factory=lambda token: FakeAPI(token))
        bot.handle_managed_bot({"managed_bot": {
            "user": {"id": 9003, "username": "nokey", "first_name": "NoKey"},
            "bot": {"id": 888, "username": "nokey_places_bot",
                    "first_name": "NoKey shop"},
        }})
        row = self.db.one(
            "SELECT * FROM managed_bots WHERE username = 'nokey_places_bot'")
        self.assertEqual(row["token"], "")


if __name__ == "__main__":
    unittest.main()
