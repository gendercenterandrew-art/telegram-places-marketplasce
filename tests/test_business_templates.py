"""Universal setup wizard: business templates + feature flags."""
import tempfile
import unittest
from pathlib import Path

from app.admin import AdminApp
from app.bot import Bot
from app.config import Config
from app.db import Database
from app.seed import seed
from app.setup_wizard import (HIDE_WARNING, apply_template, current_template,
                              feature_enabled, run_wizard, sells_physical,
                              set_feature)
from app.templates import BUSINESS_TEMPLATES


class FakeAPI:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text, markup=None):
        self.sent.append((chat_id, text, markup))
        return {"message_id": len(self.sent)}


class TemplateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "test.db"))
        seed(self.db)

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_all_templates_defined(self):
        self.assertEqual(
            list(BUSINESS_TEMPLATES),
            ["places", "restaurant", "hotel", "cleaning", "shop",
             "courses", "services", "transport", "other"])
        for tpl in BUSINESS_TEMPLATES.values():
            self.assertTrue(tpl["categories"] and tpl["card_fields"]
                            and tpl["seed_examples"] and tpl["add_label"])
            if tpl["product_type"] == "digital":
                self.assertEqual(tpl["payment"], "stars")

    def test_restaurant_template_hides_rest(self):
        summary = apply_template(self.db, "restaurant")
        self.assertEqual(current_template(self.db), "restaurant")
        self.assertTrue(sells_physical(self.db))  # crypto/card allowed
        self.assertTrue(feature_enabled(self.db, "delivery"))
        self.assertFalse(feature_enabled(self.db, "coordinates"))
        self.assertFalse(feature_enabled(self.db, "personal_bot"))
        self.assertFalse(feature_enabled(self.db, "roles"))
        cats = {c["slug"] for c in self.db.categories()}
        self.assertIn("rest_pizza", cats)
        self.assertNotIn("landscape", cats)  # places categories hidden
        self.assertGreaterEqual(summary["examples_created"], 1)
        example = self.db.one(
            "SELECT * FROM listings WHERE title LIKE 'TEST: Борщ%'")
        self.assertEqual(example["product_type"], "physical")
        self.assertEqual(example["status"], "pending")

    def test_courses_template_stars_only(self):
        apply_template(self.db, "courses")
        self.assertFalse(sells_physical(self.db))
        self.assertEqual(self.db.get_setting("shop_currency"), "XTR")

    def test_reenable_feature_and_places_restore(self):
        apply_template(self.db, "cleaning")
        self.assertFalse(feature_enabled(self.db, "personal_bot"))
        set_feature(self.db, "personal_bot", True)  # boss turns it back on
        self.assertTrue(feature_enabled(self.db, "personal_bot"))
        apply_template(self.db, "places", seed_examples=False)
        cats = {c["slug"] for c in self.db.categories()}
        self.assertIn("landscape", cats)
        self.assertNotIn("clean_flat", cats)
        self.assertTrue(feature_enabled(self.db, "coordinates"))

    def test_bot_menu_respects_flags(self):
        bot = Bot(Config(db_path=str(Path(self.tmp.name) / "test.db")),
                  self.db, api=FakeAPI())
        labels = [b[0] for row in bot.main_menu_rows(1) for b in row]
        self.assertTrue(any("Персональный бот" in x for x in labels))
        apply_template(self.db, "restaurant")
        labels = [b[0] for row in bot.main_menu_rows(1) for b in row]
        self.assertFalse(any("Персональный бот" in x for x in labels))
        self.assertTrue(any("Добавить блюдо" in x for x in labels))
        more = [b[0] for row in bot.more_rows() for b in row]
        self.assertFalse(any("сотрудничества" in x for x in more))

    def test_wizard_full_flow_with_warning(self):
        answers = iter(["2", "UA,AT", "", "Вкусно | https://example.com/l.png",
                        "да"])  # restaurant
        printed = []
        result = run_wizard(self.db, input_fn=lambda _q: next(answers),
                            print_fn=printed.append)
        self.assertTrue(result)  # physical
        self.assertEqual(current_template(self.db), "restaurant")
        self.assertEqual(self.db.get_setting("main_country_codes"), "UA,AT")
        self.assertEqual(self.db.get_setting("marketplace_name"), "Вкусно")
        text = "\n".join(printed)
        self.assertIn("Шаг 1 из 5", text)
        self.assertIn(HIDE_WARNING, text)

    def test_wizard_decline_applies_nothing(self):
        answers = iter(["3", "", "", "", "нет"])  # hotel, then decline
        run_wizard(self.db, input_fn=lambda _q: next(answers),
                   print_fn=lambda *_a: None)
        self.assertEqual(current_template(self.db), "places")
        self.assertTrue(feature_enabled(self.db, "coordinates"))

    def test_admin_template_and_features_posts(self):
        app = AdminApp(Config(), self.db)
        page = app.settings_page().decode()
        self.assertIn("Шаблон бизнеса", page)
        self.assertIn(HIDE_WARNING, page)
        _path, msg = app.handle_post("/settings/template", {
            "template": ["hotel"], "confirm": ["1"]})
        self.assertIn("применён", msg)
        self.assertEqual(current_template(self.db), "hotel")
        self.assertFalse(feature_enabled(self.db, "roles"))
        app.handle_post("/settings/features", {"feature_roles": ["1"]})
        self.assertTrue(feature_enabled(self.db, "roles"))
        self.assertFalse(feature_enabled(self.db, "promotions"))


if __name__ == "__main__":
    unittest.main()
