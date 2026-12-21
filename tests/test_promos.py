"""Promo engine + referral: date boundaries (Europe/Kyiv), idempotent
snapshot, earnings-day percents, referral anti-abuse, campaign expiry."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app import promos
from app.config import Config
from app.db import Database
from app.seed import seed

KYIV = ZoneInfo("Europe/Kyiv")


def kyiv(y, m, d, hh=12, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=KYIV)


class PromoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        seed(self.db)
        self.config = Config(manager_bot_username="places_market_bot")
        promos.ensure_campaigns(self.db, self.config)
        self.listing = self.db.listings()[0]
        self.author_id = self.listing["author_id"]

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def purchase(self, buyer, amount=500, commission=75, when=None,
                 charge="charge-x", listing=None):
        listing = listing or self.listing
        pid, created = self.db.record_purchase(
            buyer_id=buyer["id"], listing=listing, amount_stars=amount,
            commission=commission, author_amount=amount - commission,
            charge_id=charge)
        self.assertTrue(created)
        if when is not None:
            self.db.execute(
                "UPDATE purchases SET created_at = ? WHERE id = ?",
                (when.astimezone(timezone.utc).isoformat(timespec="seconds"), pid))
        return pid

    def set_created(self, user_id, when):
        self.db.execute(
            "UPDATE users SET created_at = ? WHERE id = ?",
            (when.astimezone(timezone.utc).isoformat(timespec="seconds"), user_id))

    # ---------------------------------------------------------- campaigns
    def test_active_campaigns_auto_hide_and_history_stays(self):
        active = {c["slug"] for c in promos.active_campaigns(
            self.db, self.config, now=kyiv(2026, 12, 25))}
        self.assertIn(promos.SLUG_NEW_YEAR_BALANCE, active)
        self.assertIn(promos.SLUG_REFERRAL, active)
        self.assertIn(promos.SLUG_WITHDRAWAL, active)
        self.assertNotIn(promos.SLUG_EARNINGS_DAYS, active)  # starts Jan 1
        active = {c["slug"] for c in promos.active_campaigns(
            self.db, self.config, now=kyiv(2027, 1, 3))}
        self.assertIn(promos.SLUG_EARNINGS_DAYS, active)
        self.assertNotIn(promos.SLUG_NEW_YEAR_BALANCE, active)
        active = {c["slug"] for c in promos.active_campaigns(
            self.db, self.config, now=kyiv(2027, 3, 5))}
        self.assertEqual(active, set())
        # History is preserved in the table for the admin panel.
        self.assertEqual(
            len(self.db.query("SELECT * FROM campaigns")), 5)

    # ----------------------------------------------------------- snapshot
    def test_new_year_snapshot_10_percent_idempotent(self):
        user = self.db.upsert_user(1001, "early", "Early")
        self.set_created(user["id"], kyiv(2026, 12, 20))
        self.db.execute(
            "INSERT INTO ledger (user_id,type,amount_stars,description,created_at) "
            "VALUES (?,?,?,?,?)",
            (user["id"], "sale", 1000, "sale",
             kyiv(2026, 12, 31, 23).astimezone(timezone.utc).isoformat()))
        # Income after the snapshot must not count.
        self.db.execute(
            "INSERT INTO ledger (user_id,type,amount_stars,description,created_at) "
            "VALUES (?,?,?,?,?)",
            (user["id"], "sale", 5000, "late sale",
             kyiv(2027, 1, 1, 1).astimezone(timezone.utc).isoformat()))
        late = self.db.upsert_user(1002, "late", "Late")
        self.set_created(late["id"], kyiv(2027, 1, 2))
        self.db.execute(
            "INSERT INTO ledger (user_id,type,amount_stars,description,created_at) "
            "VALUES (?,?,?,?,?)",
            (late["id"], "sale", 1000, "sale",
             kyiv(2026, 12, 31).astimezone(timezone.utc).isoformat()))
        # Before midnight: nothing.
        self.assertEqual(promos.run_new_year_snapshot(
            self.db, self.config, now=kyiv(2026, 12, 31, 23, 59)), 0)
        awarded = promos.run_new_year_snapshot(
            self.db, self.config, now=kyiv(2027, 1, 1, 0, 1))
        self.assertEqual(awarded, 1)
        self.assertEqual(self.db.balance(user["id"]), 1000 + 5000 + 100)
        self.assertEqual(self.db.balance(late["id"]), 1000)  # joined too late
        # Idempotent rerun.
        self.assertEqual(promos.run_new_year_snapshot(
            self.db, self.config, now=kyiv(2027, 1, 5)), 0)
        self.assertEqual(self.db.balance(user["id"]), 6100)

    # ------------------------------------------------------- earnings days
    def test_earnings_bonus_percents_by_day_no_recursion(self):
        buyer = self.db.upsert_user(2001, "buyer", "B")
        expected = {1: 50, 2: 40, 3: 30, 4: 20, 5: 10, 6: 5, 7: 1}
        for day, percent in expected.items():
            pid = self.purchase(buyer, amount=1000, commission=150,
                                when=kyiv(2027, 1, day), charge=f"earn-{day}")
            promos.award_purchase_bonuses(self.db, self.config, pid)
            award = self.db.one(
                "SELECT * FROM campaign_awards WHERE purchase_id = ? "
                "AND award_type = 'promo_earnings_bonus'", (pid,))
            self.assertIsNotNone(award, f"day {day}")
            import math
            self.assertEqual(award["amount_stars"],
                             math.floor(850 * percent / 100 + 0.5))
            # Idempotent: second call adds nothing.
            promos.award_purchase_bonuses(self.db, self.config, pid)
            count = self.db.one(
                "SELECT COUNT(*) AS n FROM campaign_awards "
                "WHERE purchase_id = ?", (pid,))["n"]
            self.assertEqual(count, 1)
        # Jan 8: no bonus. Dec 31: no bonus.
        for when, charge in ((kyiv(2027, 1, 8), "earn-8"),
                             (kyiv(2026, 12, 31, 23), "earn-dec")):
            pid = self.purchase(buyer, amount=1000, commission=150,
                                when=when, charge=charge)
            promos.award_purchase_bonuses(self.db, self.config, pid)
            self.assertIsNone(self.db.one(
                "SELECT * FROM campaign_awards WHERE purchase_id = ?", (pid,)))

    def test_earnings_bonus_kyiv_date_boundary(self):
        buyer = self.db.upsert_user(2002, "buyer2", "B")
        # 2027-01-01 23:30 Kyiv is still Jan 1 (+50%), though UTC is 21:30.
        pid = self.purchase(buyer, amount=1000, commission=150,
                            when=kyiv(2027, 1, 1, 23, 30), charge="kyiv-1")
        promos.award_purchase_bonuses(self.db, self.config, pid)
        award = self.db.one("SELECT * FROM campaign_awards WHERE purchase_id = ?",
                            (pid,))
        self.assertEqual(award["amount_stars"], 425)

    # ------------------------------------------------------------ referral
    def make_referral(self, inviter_tg=3001, invitee_tg=3002, when=None):
        inviter = self.db.upsert_user(inviter_tg, f"inv{inviter_tg}", "Inv")
        code = self.db.ensure_referral_code(inviter["id"])
        invitee, is_new = self.db.upsert_user_with_created(
            invitee_tg, f"friend{invitee_tg}", "Friend")
        bound, _ = promos.bind_referral(
            self.db, invitee, code, invitee_is_new=is_new,
            now=when or kyiv(2026, 12, 25))
        self.assertTrue(bound)
        return inviter, invitee

    def test_referral_binding_rules(self):
        inviter = self.db.upsert_user(3101, "inv", "Inv")
        code = self.db.ensure_referral_code(inviter["id"])
        # Self-referral and existing users cannot bind.
        bound, reason = promos.bind_referral(
            self.db, inviter, code, invitee_is_new=True)
        self.assertEqual((bound, reason), (False, "self_referral"))
        existing = self.db.upsert_user(3102, "old", "Old")
        bound, reason = promos.bind_referral(
            self.db, existing, code, invitee_is_new=False)
        self.assertEqual((bound, reason), (False, "existing_user"))
        invitee, is_new = self.db.upsert_user_with_created(3103, "new", "New")
        bound, _ = promos.bind_referral(
            self.db, invitee, code, invitee_is_new=is_new)
        self.assertTrue(bound)
        bound, reason = promos.bind_referral(
            self.db, invitee, code, invitee_is_new=True)
        self.assertEqual((bound, reason), (False, "already_bound"))
        bound, reason = promos.bind_referral(
            self.db, self.db.upsert_user(3104, "x", "X"), "nope123456",
            invitee_is_new=True)
        self.assertEqual((bound, reason), (False, "unknown_code"))

    def test_referral_5000_only_after_first_paid_purchase(self):
        inviter, invitee = self.make_referral()
        # Registration alone pays nothing.
        self.assertEqual(self.db.balance(inviter["id"]), 0)
        pid = self.purchase(invitee, amount=500, commission=75,
                            when=kyiv(2026, 12, 26), charge="ref-1")
        promos.award_purchase_bonuses(self.db, self.config, pid)
        # 5000 + 100% match of the 75 ⭐ platform commission.
        self.assertEqual(self.db.balance(inviter["id"]), 5000 + 75)
        # Idempotent + second purchase: no second 5000, match again.
        promos.award_purchase_bonuses(self.db, self.config, pid)
        self.assertEqual(self.db.balance(inviter["id"]), 5075)
        pid2 = self.purchase(invitee, amount=500, commission=75,
                             when=kyiv(2026, 12, 27), charge="ref-2")
        promos.award_purchase_bonuses(self.db, self.config, pid2)
        self.assertEqual(self.db.balance(inviter["id"]), 5075 + 75)

    def test_referral_match_50_percent_until_february_then_stops(self):
        inviter, invitee = self.make_referral(3201, 3202)
        pid = self.purchase(invitee, amount=500, commission=75,
                            when=kyiv(2027, 1, 15), charge="ref-jan")
        promos.award_purchase_bonuses(self.db, self.config, pid)
        # First purchase after Jan 1: no 5000, match is 50% of 75 = 38.
        self.assertEqual(self.db.balance(inviter["id"]), 38)
        pid2 = self.purchase(invitee, amount=500, commission=75,
                             when=kyiv(2027, 2, 1, 0, 1), charge="ref-feb")
        promos.award_purchase_bonuses(self.db, self.config, pid2)
        self.assertEqual(self.db.balance(inviter["id"]), 38)

    def test_referral_suspicious_first_purchase_held_for_review(self):
        inviter, invitee = self.make_referral(3301, 3302)
        own_listing = dict(self.listing, author_id=inviter["id"])
        pid = self.purchase(invitee, amount=500, commission=75,
                            when=kyiv(2026, 12, 26), charge="ref-susp",
                            listing=own_listing)
        promos.award_purchase_bonuses(self.db, self.config, pid)
        award = self.db.one(
            "SELECT * FROM campaign_awards WHERE award_type = "
            "'referral_first_purchase'")
        self.assertEqual(award["status"], "pending_review")
        # Only the 75 ⭐ match is credited; 5000 is held.
        self.assertEqual(self.db.balance(inviter["id"]),
                         425 + 75)  # author income + match
        referral = self.db.one("SELECT * FROM referrals")
        self.assertEqual(referral["suspicious"], 1)
        self.assertTrue(promos.approve_award(self.db, award["id"]))
        self.assertEqual(self.db.balance(inviter["id"]), 425 + 75 + 5000)
        self.assertFalse(promos.approve_award(self.db, award["id"]))

    def test_referral_cap(self):
        config = Config(manager_bot_username="places_market_bot",
                        referral_bonus_cap_stars=5100)
        inviter, invitee = self.make_referral(3401, 3402)
        pid = self.purchase(invitee, amount=500, commission=75,
                            when=kyiv(2026, 12, 26), charge="ref-cap")
        promos.award_purchase_bonuses(self.db, config, pid)
        # Campaign params were seeded with the default cap; admin edits
        # the row, so simulate that edit:
        campaign = promos.get_campaign(self.db, promos.SLUG_REFERRAL)
        params = promos.campaign_params(campaign)
        params["bonus_cap_stars"] = 5100
        import json
        self.db.execute(
            "UPDATE campaigns SET params_json = ? WHERE id = ?",
            (json.dumps(params), campaign["id"]))
        inviter2, invitee2 = self.make_referral(3403, 3404)
        # Same inviter, second friend: cap already consumed by first.
        self.db.execute("UPDATE referrals SET inviter_id = ? "
                        "WHERE invitee_id = ?", (inviter["id"], invitee2["id"]))
        pid2 = self.purchase(invitee2, amount=500, commission=75,
                             when=kyiv(2026, 12, 26), charge="ref-cap2")
        promos.award_purchase_bonuses(self.db, config, pid2)
        total = promos._referral_credited_total(self.db, inviter["id"])
        self.assertLessEqual(total, 5100)


if __name__ == "__main__":
    unittest.main()


class DiscountTest(PromoTest):
    def test_discount_tiers_boundaries_and_coupon_order(self):
        pricing = promos.price_with_discounts(
            self.db, self.config, 500, coupon_percent=10,
            now=kyiv(2026, 12, 31, 23, 59))
        self.assertEqual(pricing["global_percent"], 90)
        self.assertEqual(pricing["after_global"], 50)
        self.assertEqual(pricing["final_price"], 45)  # coupon after global
        self.assertIn("−90% до 1 января", promos.discount_badge(pricing))
        pricing = promos.price_with_discounts(
            self.db, self.config, 500, now=kyiv(2027, 1, 1, 0, 1))
        self.assertEqual((pricing["global_percent"], pricing["final_price"]),
                         (50, 250))
        pricing = promos.price_with_discounts(
            self.db, self.config, 500, now=kyiv(2027, 2, 1, 0, 1))
        self.assertEqual((pricing["global_percent"], pricing["final_price"]),
                         (0, 500))
        # Floor of 1 star.
        pricing = promos.price_with_discounts(
            self.db, self.config, 5, coupon_percent=90, now=kyiv(2026, 12, 25))
        self.assertEqual(pricing["final_price"], 1)

    def test_discount_toggle_off_and_history(self):
        self.db.execute(
            "UPDATE campaigns SET is_active = 0 WHERE slug = ?",
            (promos.SLUG_PURCHASE_DISCOUNT,))
        pricing = promos.price_with_discounts(
            self.db, self.config, 500, now=kyiv(2026, 12, 25))
        self.assertEqual(pricing["final_price"], 500)
        self.assertIsNotNone(promos.get_campaign(
            self.db, promos.SLUG_PURCHASE_DISCOUNT))  # history kept

    def test_platform_funded_discount_subsidy_accounting(self):
        buyer = self.db.upsert_user(4001, "discbuyer", "B")
        # Buyer pays 50 (90% off), author still gets 85% of 500 = 425.
        pid, created = self.db.record_purchase(
            buyer_id=buyer["id"], listing=self.listing, amount_stars=50,
            commission=0, author_amount=425, charge_id="disc-1",
            list_price_stars=500, global_discount_percent=90,
            discount_funded_by="platform", platform_subsidy_stars=375)
        self.assertTrue(created)
        promos.award_purchase_bonuses(self.db, self.config, pid)
        self.assertEqual(self.db.balance(self.author_id), 425)
        platform = self.db.one(
            "SELECT * FROM users WHERE telegram_id = -999999")
        self.assertEqual(self.db.balance(platform["id"]), -375)
        award = self.db.one(
            "SELECT * FROM campaign_awards WHERE award_type = 'discount_subsidy'")
        self.assertEqual(award["amount_stars"], 375)
        # Idempotent.
        promos.award_purchase_bonuses(self.db, self.config, pid)
        self.assertEqual(self.db.balance(platform["id"]), -375)

    def test_author_funded_discount(self):
        buyer = self.db.upsert_user(4002, "discbuyer2", "B")
        # Author funds it: 85% of the discounted 50 = 43 (commission 7).
        pid, _ = self.db.record_purchase(
            buyer_id=buyer["id"], listing=self.listing, amount_stars=50,
            commission=7, author_amount=43, charge_id="disc-2",
            list_price_stars=500, global_discount_percent=90,
            discount_funded_by="author", platform_subsidy_stars=0)
        promos.award_purchase_bonuses(self.db, self.config, pid)
        self.assertEqual(self.db.balance(self.author_id), 43)
        self.assertIsNone(self.db.one(
            "SELECT * FROM campaign_awards WHERE award_type = 'discount_subsidy'"))
