import unittest
from datetime import date

from app.logic import (
    apply_discount,
    category_descendant_ids,
    commission_stars,
    flatten_categories,
    is_valid_bot_username,
    managed_bot_link,
    split_payment,
    suggest_bot_username,
    validate_price,
    visit_warning,
)


class CommissionTest(unittest.TestCase):
    def test_default_five_plus_one_percent(self):
        self.assertEqual(commission_stars(500), 10)          # 5 + 1% of 500
        self.assertEqual(split_payment(500), (10, 490))
        self.assertEqual(commission_stars(1000), 15)         # 5 + 10
        self.assertEqual(commission_stars(750), 13)          # 5 + 7.5 -> ceil

    def test_percent_commission(self):
        self.assertEqual(split_payment(500, fixed=5, percent=10), (55, 445))

    def test_never_above_amount(self):
        self.assertEqual(commission_stars(3), 3)
        self.assertEqual(commission_stars(0), 0)


class PriceFloorTest(unittest.TestCase):
    def test_country_minimums(self):
        self.assertIsNone(validate_price(500, 500))          # UA/RU/ES floor
        self.assertIsNotNone(validate_price(499, 500))
        self.assertIsNotNone(validate_price(749, 750))       # SK floor
        self.assertIsNone(validate_price(1000, 1000))        # AT floor
        self.assertIsNotNone(validate_price(0, 500))


class PromoTest(unittest.TestCase):
    def test_discount(self):
        self.assertEqual(apply_discount(500, 10), 450)
        self.assertEqual(apply_discount(500, 0), 500)
        self.assertEqual(apply_discount(10, 90), 1)          # never below 1 Star
        self.assertEqual(apply_discount(500, 200), 50)       # capped at 90%


class VisitWarningTest(unittest.TestCase):
    def test_plus_minus_three_days(self):
        planned = date(2026, 12, 25)
        self.assertTrue(visit_warning(planned, [date(2026, 12, 25)]))
        self.assertTrue(visit_warning(planned, [date(2026, 12, 28)]))   # within ±3
        self.assertTrue(visit_warning(planned, [date(2026, 12, 31)]))   # windows touch
        self.assertFalse(visit_warning(planned, [date(2027, 1, 5)]))
        self.assertFalse(visit_warning(planned, []))


class CategoryTreeTest(unittest.TestCase):
    CATS = [
        {"id": 1, "parent_id": None, "name": "Пейзажи"},
        {"id": 2, "parent_id": 1, "name": "Речки"},
        {"id": 3, "parent_id": 2, "name": "Водопады"},
        {"id": 4, "parent_id": None, "name": "Заброшки"},
        {"id": 5, "parent_id": 999, "name": "Сирота"},
    ]

    def test_flatten_depth_first(self):
        flat = flatten_categories(self.CATS)
        self.assertEqual([c["id"] for c, _ in flat], [1, 2, 3, 4, 5])
        self.assertEqual([d for _, d in flat], [0, 1, 2, 0, 0])

    def test_descendants(self):
        self.assertEqual(category_descendant_ids(self.CATS, 1), {1, 2, 3})
        self.assertEqual(category_descendant_ids(self.CATS, 4), {4})


class ManagedBotLinkTest(unittest.TestCase):
    def test_username_rules(self):
        self.assertTrue(is_valid_bot_username("my_places_bot"))
        self.assertFalse(is_valid_bot_username("my_places"))       # must end with bot
        self.assertFalse(is_valid_bot_username("1places_bot"))     # must start letter
        self.assertFalse(is_valid_bot_username("abot"))            # too short

    def test_suggest_username(self):
        self.assertEqual(suggest_bot_username("My Places!"), "my_places_bot")
        self.assertTrue(is_valid_bot_username(suggest_bot_username("x" * 60)))
        self.assertTrue(is_valid_bot_username(suggest_bot_username("!!!")))

    def test_link_format(self):
        link = managed_bot_link("@manager_bot", "my_places_bot", "Мой маркетплейс")
        self.assertTrue(link.startswith(
            "https://t.me/newbot/manager_bot/my_places_bot?name="))


if __name__ == "__main__":
    unittest.main()
