"""Nearby/free, escrow, secret delivery, verification, reports, top,
plugins, moderation hook, backups, quick seller path, favorites/search/
subscriptions/offers/holds/similar/trust, relay, i18n, cleanup."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import moderation as moderation_engine
from app import plugins as plugin_engine
from app import promos as promo_engine
from app.backup import auto_backup, export_json, import_json
from app.bot import Bot
from app.config import Config
from app.db import Database
from app.logic import haversine_km, nearby_listings
from app.migrate import migrate
from app.seed import seed


class FakeAPI:
    def __init__(self):
        self.messages = []
        self.photos = []
        self.stickers = []
        self.invoices = []
        self.deleted = []
        self._next_id = 100

    def _id(self):
        self._next_id += 1
        return {"message_id": self._next_id}

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))
        return self._id()

    def send_photo(self, chat_id, photo, caption="", reply_markup=None):
        self.photos.append((chat_id, photo, caption, reply_markup))
        return self._id()

    def send_media_group(self, chat_id, urls, caption=""):
        self.photos.append((chat_id, urls, caption, None))
        return self._id()

    def send_sticker(self, chat_id, file_id):
        self.stickers.append((chat_id, file_id))
        return self._id()

    def send_stars_invoice(self, chat_id, **kw):
        self.invoices.append((chat_id, kw))
        return self._id()

    def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))
        return {"message_id": message_id}

    def edit_message_caption(self, chat_id, message_id, caption,
                             reply_markup=None):
        self.photos.append((chat_id, "", caption, reply_markup))
        return {"message_id": message_id}

    def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return True

    def answer_callback(self, callback_id, text=""):
        return {}

    def answer_pre_checkout(self, query_id, ok=True, error_message=""):
        self.pre_checkout = (query_id, ok, error_message)
        return {}

    def get_me(self):
        return {"username": "places_market_bot"}


def cb(user_id, data):
    return {"id": "1", "from": {"id": user_id, "username": f"u{user_id}",
                                "first_name": "U"},
            "message": {"chat": {"id": user_id, "type": "private"},
                        "message_id": 1},
            "data": data}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        seed(self.db)
        self.config = Config()
        self.api = FakeAPI()
        self.bot = Bot(self.config, self.db, api=self.api)
        self.seller = self.db.upsert_user(1001, "seller", "Seller")
        self.buyer = self.db.upsert_user(2002, "buyer", "Buyer")
        self.country = self.db.countries()[0]
        self.city = self.db.cities(self.country["id"])[0]
        self.category = self.db.categories()[0]

    def tearDown(self):
        self.tmp.cleanup()

    def make_listing(self, title="Место", price=500, status="approved",
                     **kw):
        values = dict(
            author_id=self.seller["id"], country_id=self.country["id"],
            city_id=self.city["id"], category_id=self.category["id"],
            title=title, district="Центр", description="Превью",
            price_stars=price, coordinates_text="48.123456, 35.123456",
            full_details="Детали", photo_urls=[], status=status,
            product_type="digital")
        values.update(kw)
        return self.db.create_listing(**values)

    def texts(self):
        return "\n".join(text for _c, text, _m in self.api.messages)

    def captions(self):
        return "\n".join(caption for _c, _p, caption, _m in self.api.photos)


class NearbyFreeTest(Base):
    def test_haversine_and_sorting_and_radius(self):
        self.assertAlmostEqual(haversine_km(48.0, 35.0, 48.0, 35.0), 0)
        near = {"id": 1, "latitude": 48.01, "longitude": 35.0,
                "coordinates_text": "48.01, 35.0", "full_details": "x"}
        far = {"id": 2, "latitude": 49.0, "longitude": 35.0,
               "coordinates_text": "49.0, 35.0", "full_details": "y"}
        result = nearby_listings([far, near], 48.0, 35.0, 25)
        self.assertEqual([r["id"] for r in result], [1])
        result = nearby_listings([far, near], 48.0, 35.0, 200)
        self.assertEqual([r["id"] for r in result], [1, 2])
        for row in result:  # paid coordinates never leak
            self.assertNotIn("coordinates_text", row)
            self.assertNotIn("latitude", row)
            self.assertNotIn("full_details", row)
            self.assertIn("distance_text", row)

    def test_free_claim_and_taken(self):
        lid = self.make_listing(
            "Стул", price=0, product_type="physical", is_free=1,
            coordinates_text="", latitude=48.46, longitude=35.04)
        claim, error = self.db.create_free_claim(lid, self.buyer["id"])
        again, _error = self.db.create_free_claim(lid, self.buyer["id"])
        self.assertEqual(error, "")
        self.assertEqual(claim["id"], again["id"])  # idempotent
        own, own_error = self.db.create_free_claim(lid, self.seller["id"])
        self.assertIsNone(own)
        self.assertTrue(own_error)
        self.bot.claim_free(2002, self.buyer, lid)
        self.assertNotIn("@seller", self.texts())
        self.assertTrue(self.db.mark_listing_taken(lid, self.seller["id"]))
        self.assertEqual(self.db.listing(lid)["status"], "hidden")
        self.assertNotIn(lid, [l["id"] for l in self.db.listings()])

    def test_nearby_screen_no_exact_coordinates(self):
        self.make_listing("Платное место", latitude=48.123456,
                          longitude=35.123456)
        self.bot.show_nearby_results(2002, 48.12, 35.12, 25)
        self.assertNotIn("48.123456", self.texts())
        self.assertIn("км", self.texts())


class EscrowSecretTest(Base):
    def escrow_listing(self, secret_release="on_payment"):
        return self.make_listing(
            "Квартира", price=5000, product_type="service", is_escrow=1,
            coordinates_text="", secret_text="Адрес: ул. Тестовая 1, код 1234",
            secret_photo="secret-photo-id", secret_release=secret_release)

    def pay_escrow(self, lid):
        self.bot.start_escrow_buy(2002, self.buyer, lid)
        payload = json.loads(self.api.invoices[-1][1]["payload"])
        self.bot.handle_successful_payment(2002, self.buyer, {
            "invoice_payload": json.dumps(payload), "total_amount": 5000,
            "currency": "XTR", "telegram_payment_charge_id": "charge-1"})
        return payload["deal_id"]

    def test_hold_confirm_release_commission_idempotent(self):
        lid = self.escrow_listing()
        deal_id = self.pay_escrow(lid)
        deal = self.db.escrow_deal(deal_id)
        self.assertEqual(deal["status"], "held")
        self.assertEqual(self.db.balance(self.seller["id"]), 0)  # hold
        self.assertEqual(deal["commission_stars"], 750)  # 15%
        self.assertEqual(deal["seller_amount_stars"], 4250)
        # Secret delivered on payment (keys needed before confirm).
        self.assertIn("код 1234", self.texts())
        # Idempotent redelivery.
        self.bot.handle_successful_payment(2002, self.buyer, {
            "invoice_payload": json.dumps(
                {"kind": "escrow", "deal_id": deal_id}),
            "total_amount": 5000, "currency": "XTR",
            "telegram_payment_charge_id": "charge-1"})
        self.assertEqual(self.texts().count("код 1234"), 1)
        self.db.set_setting("escrow_release_hours", "0")
        self.bot.escrow_delivered(1001, self.seller, deal_id)
        self.bot.escrow_confirm(2002, self.buyer, deal_id)
        self.assertEqual(self.db.escrow_deal(deal_id)["status"], "released")
        self.assertEqual(self.db.balance(self.seller["id"]), 4250)
        _deal, done = self.db.release_escrow(deal_id)
        self.assertFalse(done)  # no double credit
        self.assertEqual(self.db.balance(self.seller["id"]), 4250)

    def test_timer_release_and_dispute_split(self):
        lid = self.escrow_listing(secret_release="on_confirm")
        deal_id = self.pay_escrow(lid)
        self.assertNotIn("код 1234", self.texts())  # secret held back
        self.bot.escrow_delivered(1001, self.seller, deal_id)
        self.db.set_setting("escrow_release_hours", "24")
        self.bot.escrow_confirm(2002, self.buyer, deal_id)
        self.assertIn("код 1234", self.texts())  # after confirm
        self.assertEqual(self.db.escrow_deal(deal_id)["status"],
                         "confirmed")
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.db.execute("UPDATE escrow_deals SET release_at = ? WHERE id = ?",
                        (past, deal_id))
        self.bot.sweep_escrow()
        self.assertEqual(self.db.escrow_deal(deal_id)["status"], "released")

        lid2 = self.escrow_listing()
        self.bot.start_escrow_buy(2002, self.buyer, lid2)
        payload = json.loads(self.api.invoices[-1][1]["payload"])
        self.bot.handle_successful_payment(2002, self.buyer, {
            "invoice_payload": json.dumps(payload), "total_amount": 5000,
            "currency": "XTR", "telegram_payment_charge_id": "charge-2"})
        deal2 = payload["deal_id"]
        self.assertTrue(self.db.escrow_transition(
            deal2, from_statuses=("held",), to_status="disputed",
            fields={"dispute_reason": "нет ключей"}))
        _d, done, seller_credit, buyer_back = self.db.split_escrow(
            deal2, 50, compensation=True)
        self.assertTrue(done)
        self.assertEqual(seller_credit + buyer_back, 5000 - 375)

    def test_secret_not_in_preview_or_review(self):
        lid = self.escrow_listing()
        self.bot.show_listing(2002, lid, self.buyer)
        self.assertNotIn("код 1234", self.captions() + self.texts())
        self.assertIn("секретная выдача", self.captions() + self.texts())


class VerificationReportsTopTest(Base):
    def test_verification_prices_by_date(self):
        kyiv = ZoneInfo("Europe/Kyiv")
        cases = [
            (datetime(2026, 12, 25, tzinfo=kyiv), 0),
            (datetime(2027, 1, 15, tzinfo=kyiv), 15000),
            (datetime(2027, 2, 15, tzinfo=kyiv), 45000),
            (datetime(2027, 3, 15, tzinfo=kyiv), 50000),
        ]
        for when, price in cases:
            self.assertEqual(
                promo_engine.verification_price(
                    self.db, self.config, now=when)["price_stars"], price)

    def test_verification_flow_and_badge(self):
        self.bot.start_verification(1001, self.seller)
        self.bot.handle_text(1001, self.seller, "Гид по Днепру")
        self.bot.handle_text(1001, self.seller, "instagram.com/x")
        self.bot.handle_text(1001, self.seller, "нет")
        request = self.db.latest_verification_request(self.seller["id"])
        self.assertEqual(request["status"], "pending_review")  # free now
        decided = self.db.decide_verification(request["id"], True)
        self.assertEqual(decided["status"], "approved")
        fresh = self.db.one("SELECT * FROM users WHERE id = ?",
                            (self.seller["id"],))
        self.assertEqual(fresh["is_verified"], 1)
        lid = self.make_listing()
        self.bot.show_listing(2002, lid, self.buyer)
        self.assertIn("Верифицированный продавец",
                      self.captions() + self.texts())

    def test_reports_priority_queue(self):
        self.db.create_report(self.buyer["id"], "listing", 1,
                              self.seller["id"], "spam", 2, "спам")
        self.db.create_report(self.buyer["id"], "listing", 1,
                              self.seller["id"], "fraud", 0, "мошенник")
        reports = self.db.reports()
        self.assertEqual(reports[0]["category"], "fraud")  # critical first
        decided = self.db.decide_report(reports[0]["id"], "Заблокирован")
        self.assertEqual(decided["status"], "resolved")

    def test_top_and_promotion(self):
        lid = self.make_listing("Топ место")
        top = self.db.top_listings(None, 5)
        self.assertIn(lid, [row["id"] for row in top])
        self.assertNotIn("coordinates_text", top[0])
        until = (datetime.now(timezone.utc)
                 + timedelta(days=7)).isoformat()
        self.assertTrue(self.db.mark_listing_promoted(lid, until, "promo-1"))
        # same charge redelivered: still promoted, no double effect
        self.assertTrue(self.db.mark_listing_promoted(lid, until, "promo-1"))
        self.bot.show_top(2002, self.buyer)
        self.assertIn("💎", self.texts())


class PluginsModerationBackupTest(Base):
    def test_example_plugin_loads_only_when_enabled(self):
        # Bundled vienna_transport is on by default for places+AT;
        # example_badge still loads only when the boss enables it.
        default = [m.MANIFEST["name"]
                   for m in plugin_engine.load_plugins(self.db)]
        self.assertEqual(default, ["vienna_transport"])
        self.db.set_setting("plugins_enabled", "example_badge")
        plugins = plugin_engine.load_plugins(self.db)
        self.assertEqual(len(plugins), 1)
        rows = plugin_engine.menu_rows(plugins, self.bot, 2002)
        self.assertTrue(rows)
        lines = plugin_engine.card_lines(plugins, self.bot, {"id": 1})
        self.assertTrue(lines)
        self.assertTrue(plugin_engine.handle_callback(
            plugins, self.bot, 2002, self.buyer, "plugin:example_badge"))
        self.assertIn("Пример плагина", self.texts())

    def test_moderation_hook_default_off(self):
        result = moderation_engine.moderation_ai_hook(self.bot, {"id": 1})
        self.assertEqual(result["decision"], "ok")
        self.db.set_setting("moderation_ai_enabled", "1")
        result = moderation_engine.moderation_ai_hook(self.bot, {"id": 1})
        self.assertEqual(result["decision"], "ok")  # no plugin installed

    def test_backup_restore_on_clean_db_and_migrate(self):
        lid = self.make_listing("Для бэкапа")
        self.db.execute(
            "INSERT INTO ledger (user_id, type, amount_stars, description,"
            " created_at) VALUES (?,?,?,?,datetime('now'))",
            (self.seller["id"], "sale", 425, "sale"))
        data = export_json(self.db)
        for table in ("users", "listings", "orders", "ledger", "reviews",
                      "campaigns", "settings"):
            self.assertIn(table, data["tables"])
        clean = Database(os.path.join(self.tmp.name, "clean.db"))
        seed(clean)
        counts = import_json(clean, data)
        self.assertGreater(counts["listings"], 0)
        self.assertEqual(clean.listing(lid)["title"], "Для бэкапа")
        self.assertEqual(clean.balance(self.seller["id"]), 425)
        backup_path = auto_backup(self.db, os.path.join(self.tmp.name, "b"))
        self.assertTrue(Path(backup_path).exists())
        migrated = os.path.join(self.tmp.name, "migrated.db")
        counts = migrate(backup_path, migrated)
        self.assertGreater(counts["users"], 0)


class QuickAndFunTest(Base):
    def test_quick_seller_secret_text(self):
        self.bot.handle_callback(cb(1001, "quick:seller"))
        self.bot.handle_text(1001, self.seller, "Велосипед")
        self.bot.handle_callback(cb(1001, "quick_skip"))  # photo
        self.bot.handle_text(1001, self.seller, "Днепр")
        self.bot.handle_text(1001, self.seller, "500")
        self.bot.handle_callback(cb(1001, "quick_delivery:secret_text"))
        self.bot.handle_text(1001, self.seller, "Код от гаража 777")
        self.bot.handle_callback(cb(1001, "quick_publish"))
        listing = self.db.query(
            "SELECT * FROM listings WHERE title = 'Велосипед'")[0]
        self.assertEqual(listing["status"], "pending")  # moderation
        self.assertEqual(listing["secret_text"], "Код от гаража 777")
        self.assertEqual(listing["product_type"], "digital")

    def test_quick_author_free_pickup(self):
        self.bot.handle_callback(cb(1001, "quick:author"))
        self.bot.handle_text(1001, self.seller, "Старый стул")
        self.bot.handle_callback(cb(1001, "quick_skip"))
        self.bot.handle_callback(cb(1001, "quick_skip"))
        self.bot.handle_text(1001, self.seller, "0")
        self.bot.handle_callback(cb(1001, "quick_publish"))
        listing = self.db.query(
            "SELECT * FROM listings WHERE title = 'Старый стул'")[0]
        self.assertEqual(listing["is_free"], 1)

    def test_favorites_saved_search_subscription_notify(self):
        lid = self.make_listing("Велосипед горный")
        self.assertTrue(self.db.toggle_favorite(self.buyer["id"], lid))
        self.assertTrue(self.db.is_favorite(self.buyer["id"], lid))
        self.db.add_saved_search(self.buyer["id"], keyword="велосипед")
        self.db.toggle_subscription(self.buyer["id"], self.seller["id"])
        before = len(self.api.messages)
        self.bot.notify_new_listing(self.db.listing(lid))
        self.assertEqual(len(self.api.messages), before + 1)  # deduped
        self.bot.notify_price_drop(
            {**self.db.listing(lid), "price_stars": 300}, 500)
        self.assertIn("Цена снизилась", self.texts())
        # Notify switch off: no more notifications.
        self.db.execute("UPDATE users SET notify_enabled = 0 WHERE id = ?",
                        (self.buyer["id"],))
        before = len(self.api.messages)
        self.bot.notify_new_listing(self.db.listing(lid))
        self.assertEqual(len(self.api.messages), before)

    def test_offer_counter_accept_hold_similar_trust(self):
        lid = self.make_listing("Камера", price=1000)
        other = self.make_listing("Камера 2", price=900)
        similar = self.db.similar_listings(self.db.listing(lid))
        self.assertIn(other, [row["id"] for row in similar])
        self.bot.finish_offer(2002, self.buyer, lid, 700)
        offer = self.db.query("SELECT * FROM offers")[0]
        self.bot.handle_callback(cb(1001, f"offer_counter:{offer['id']}"))
        self.bot.handle_text(1001, self.seller, "850")
        self.bot.handle_callback(
            cb(2002, f"offer_accept_counter:{offer['id']}"))
        self.assertTrue(self.api.invoices)
        self.assertEqual(self.api.invoices[-1][1]["amount_stars"], 850)
        hold = self.db.create_hold(lid, self.buyer["id"], 48)
        self.assertIsNotNone(hold)
        third = self.db.upsert_user(3003, "third", "Third")
        self.assertIsNone(self.db.create_hold(lid, third["id"], 48))
        trust = self.db.trust_badges(self.seller["id"])
        self.assertIn("sales", trust)


class RelayI18nCleanupTest(Base):
    def test_relay_no_username_block_antispam(self):
        lid = self.make_listing()
        self.bot.start_relay(2002, self.buyer, self.seller["id"], lid)
        self.bot.handle_text(2002, self.buyer, "Здравствуйте!")
        delivered = [text for chat, text, _m in self.api.messages
                     if chat == 1001]
        self.assertTrue(any("Здравствуйте" in text for text in delivered))
        self.assertFalse(any("@buyer" in text for text in delivered))
        conv = self.db.conversations_of(self.buyer["id"])[0]
        self.db.block_user(self.seller["id"], self.buyer["id"])
        self.bot.send_relay(2002, self.buyer, conv["id"], "ещё")
        self.assertIn("заблокирован", self.texts())

    def test_i18n_main_screens(self):
        for lang, needle in (("en", "Near me"), ("uk", "Що поруч"),
                             ("sk", "blízko")):
            self.bot._lang[2002] = lang
            labels = [label for row in self.bot.main_menu_rows(2002)
                      for label, _ in row]
            self.assertTrue(any(needle in label for label in labels),
                            (lang, labels))
        self.bot._lang[2002] = "ru"

    def test_cleanup_keeps_protected(self):
        self.bot.send(2002, "экран 1")
        self.bot.send(2002, "координаты", edit=False)
        self.bot.send(2002, "экран 2")
        self.bot.cleanup_bot_messages(2002)
        deleted_ids = [mid for _chat, mid in self.api.deleted]
        self.assertEqual(len(deleted_ids), 2)  # protected kept

    def test_coupons_partnership_and_custom_social(self):
        self.bot.show_coupons(2002, self.buyer)
        _chat, _text, markup = self.api.messages[-1]
        labels = [b["text"] for row in markup["inline_keyboard"]
                  for b in row]
        self.assertTrue(any("сотрудничество" in label for label in labels))
        self.db.add_custom_social(self.seller["id"], "Блог",
                                  "https://example.com/blog")
        self.assertEqual(len(self.db.custom_socials(self.seller["id"])), 1)

    def test_no_stickers_on_start(self):
        self.bot.handle_message({
            "chat": {"id": 2002, "type": "private"},
            "from": {"id": 2002, "username": "buyer", "first_name": "B"},
            "text": "/start"})
        self.assertEqual(self.api.stickers, [])


if __name__ == "__main__":
    unittest.main()
