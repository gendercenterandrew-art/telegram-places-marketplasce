import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.backup import export_json, import_json
from app.db import Database
from app.seed import seed


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        self.assertTrue(seed(self.db))

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_seed_ukraine_first_and_test_listings(self):
        countries = self.db.countries()
        self.assertEqual(countries[0]["code"], "UA")
        self.assertEqual(countries[0]["min_price_stars"], 500)
        by_code = {c["code"]: c for c in countries}
        self.assertEqual(by_code["SK"]["min_price_stars"], 750)
        self.assertEqual(by_code["AT"]["min_price_stars"], 1000)
        cities = [c["name"] for c in self.db.cities(countries[0]["id"])]
        for name in ("Днепр", "Запорожье", "Киев", "Львов", "Одесса", "Харьков"):
            self.assertIn(name, cities)
        listings = self.db.listings()
        self.assertGreaterEqual(len(listings), 6)
        self.assertTrue(all(l["title"].startswith("TEST") for l in listings))

    def test_purchase_credits_author_once(self):
        buyer = self.db.upsert_user(42, "buyer", "Buyer")
        listing = self.db.listings()[0]
        purchase_id, created = self.db.record_purchase(
            buyer_id=buyer["id"], listing=listing, amount_stars=500,
            commission=10, author_amount=490, charge_id="charge-1")
        self.assertTrue(created)
        # Redelivered successful_payment must not double-credit.
        again_id, again_created = self.db.record_purchase(
            buyer_id=buyer["id"], listing=listing, amount_stars=500,
            commission=10, author_amount=490, charge_id="charge-1")
        self.assertEqual((again_id, again_created), (purchase_id, False))
        self.assertEqual(self.db.balance(listing["author_id"]), 490)

    def test_promo_activation_and_coupon(self):
        user = self.db.upsert_user(43, "promo_user", "Promo")
        promo, _ = self.db.activate_promo(user["id"], "welcome10")
        self.assertEqual(promo["discount_percent"], 10)
        coupon = self.db.best_active_coupon(user["id"])
        self.assertEqual(coupon["code"], "WELCOME10")

    def test_withdrawal_hold_and_reject_refund(self):
        author = self.db.upsert_user(44, "author", "Author")
        listing = self.db.listings()[0]
        listing = dict(listing, author_id=author["id"])
        buyer = self.db.upsert_user(45, "b", "B")
        self.db.record_purchase(buyer_id=buyer["id"], listing=listing,
                                amount_stars=2000, commission=25,
                                author_amount=1975, charge_id="charge-2")
        ok, _ = self.db.request_withdrawal(author["id"], 1000, "TON wallet",
                                           min_amount=1000)
        self.assertTrue(ok)
        self.assertEqual(self.db.balance(author["id"]), 975)
        request = self.db.one("SELECT * FROM withdrawal_requests")
        self.db.set_withdrawal_status(request["id"], "rejected")
        self.assertEqual(self.db.balance(author["id"]), 1975)

    def test_reservation_expires_after_30_minutes_and_frees_coupon(self):
        buyer = self.db.upsert_user(46, "slow", "Slow")
        listing = self.db.listings()[0]
        promo, _ = self.db.activate_promo(buyer["id"], "WELCOME10")
        coupon = self.db.best_active_coupon(buyer["id"])
        start = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        order = self.db.create_order(
            buyer_id=buyer["id"], listing_id=listing["id"], amount_stars=450,
            ttl_minutes=30, promo_code="WELCOME10",
            user_promo_id=coupon["user_promo_id"], now=start)
        # Coupon is held by the pending order.
        self.assertIsNone(self.db.best_active_coupon(buyer["id"]))
        # 29 minutes later: still pending, nothing to sweep.
        self.assertEqual(
            self.db.expire_orders(now=start + timedelta(minutes=29)), [])
        self.assertFalse(self.db.order_is_expired(
            self.db.order(order["id"]), now=start + timedelta(minutes=29)))
        # 31 minutes later: swept, expired, coupon released again.
        expired = self.db.expire_orders(now=start + timedelta(minutes=31))
        self.assertEqual([o["id"] for o in expired], [order["id"]])
        self.assertEqual(expired[0]["status"], "expired")
        self.assertEqual(expired[0]["buyer_telegram_id"], 46)
        self.assertTrue(self.db.order_is_expired(
            self.db.order(order["id"]), now=start + timedelta(minutes=31)))
        released = self.db.best_active_coupon(buyer["id"])
        self.assertIsNotNone(released)
        self.assertEqual(released["code"], "WELCOME10")
        # Sweep is idempotent: no second notification for the same order.
        self.assertEqual(
            self.db.expire_orders(now=start + timedelta(hours=2)), [])

    def test_shops_multi_tenant_foundation(self):
        main = self.db.main_shop()
        self.assertIsNotNone(main)
        self.assertEqual(main["template"], "places")
        self.assertTrue(all(l["shop_id"] == main["id"]
                            for l in self.db.listings()))
        owner = self.db.upsert_user(777, "shop_owner", "Owner")
        bot_id = self.db.register_managed_bot(owner["id"], 123456,
                                              "owner_places_bot", "Магазин", "tok")
        shop_id = self.db.create_shop(owner_id=owner["id"], name="Мой магазин",
                                      template="places", managed_bot_id=bot_id)
        shops = self.db.shops(owner_id=owner["id"])
        self.assertEqual([s["id"] for s in shops], [shop_id])
        self.assertEqual(shops[0]["bot_username"], "owner_places_bot")
        with self.assertRaises(ValueError):
            self.db.create_shop(owner_id=owner["id"], name="X", template="nope")

    def test_settings_and_export_import_roundtrip(self):
        self.db.set_setting("marketplace_name", "Места Law")
        self.db.set_setting("reservation_ttl_minutes", "30")
        self.assertEqual(self.db.get_setting("marketplace_name"), "Места Law")
        data = export_json(self.db)
        other = Database(str(Path(self.tmp.name) / "other.db"))
        try:
            counts = import_json(other, data)
            self.assertGreater(counts["countries"], 0)
            self.assertEqual(other.get_setting("marketplace_name"), "Места Law")
            self.assertEqual(other.countries()[0]["code"], "UA")
            self.assertEqual(len(other.listings()), len(self.db.listings()))
        finally:
            other.conn.close()


if __name__ == "__main__":
    unittest.main()
