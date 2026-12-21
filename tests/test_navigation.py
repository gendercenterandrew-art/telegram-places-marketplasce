"""UX navigation: short menu, back buttons on every catalog level,
support form vs /paysupport, add-place in empty categories, friendly
fallback that keeps the user's place."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.bot import Bot, FALLBACK_TEXT
from app.config import Config
from app.db import Database
from app.seed import seed


class FakeAPI:
    def __init__(self):
        self.messages = []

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

    def get_me(self):
        return {"username": "places_market_bot"}


def buttons(api):
    markup = api.messages[-1][2] or {}
    return [(b["text"], b.get("callback_data") or b.get("url"))
            for row in markup.get("inline_keyboard", []) for b in row]


def msg(uid, text):
    return {"chat": {"id": uid, "type": "private"},
            "from": {"id": uid, "username": "u", "first_name": "U"},
            "text": text}


def cb(uid, data):
    return {"id": "1", "data": data,
            "message": {"chat": {"id": uid, "type": "private"},
                        "message_id": 5},
            "from": {"id": uid, "username": "u", "first_name": "U"}}


class NavigationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))
        seed(self.db)
        self.api = FakeAPI()
        self.bot = Bot(Config(), self.db, api=self.api)
        self.user = self.db.upsert_user(42, "buyer", "Buyer")

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def country(self, name):
        return [c for c in self.db.countries() if c["name"] == name][0]

    def city(self, country_id, name):
        return [c for c in self.db.cities(country_id) if c["name"] == name][0]

    def test_countries_one_per_row_ukraine_first(self):
        rows = self.bot.main_menu_rows()
        # Main countries (Law): Ukraine, Austria, Slovakia, Germany —
        # one per row, neutral icons + full names; rest in second level.
        for row, name in zip(rows, ["Украина", "Австрия", "Словакия",
                                    "Германия"]):
            self.assertEqual(len(row), 1, row)
            self.assertIn(name, row[0][0])
        self.assertIn("🌻", rows[0][0][0])
        labels = [row[0][0] for row in rows]
        self.assertTrue(any("Другие страны" in t for t in labels))
        self.assertFalse(any("Россия" in t for t in labels))

    def test_back_on_every_catalog_level(self):
        spain = self.country("Испания")
        valencia = self.city(spain["id"], "Валенсия")
        self.bot.handle_callback(cb(42, f"country:{spain['id']}"))
        data = [d for _t, d in buttons(self.api)]
        self.assertIn("menu", data)
        self.assertIn(f"city:{valencia['id']}", data)

        self.bot.handle_callback(cb(42, f"city:{valencia['id']}"))
        self.assertIn("Испания › 🏙 Валенсия", self.api.messages[-1][1])
        data = [d for _t, d in buttons(self.api)]
        self.assertIn(f"country:{spain['id']}", data)  # 🔙 to cities
        self.assertIn("menu", data)
        cat = [d for d in data if d and d.startswith("cat:")][0]

        self.bot.handle_callback(cb(42, cat))
        data = [d for _t, d in buttons(self.api)]
        self.assertIn(f"city:{valencia['id']}", data)  # 🔙 to categories
        self.assertIn("menu", data)

        # Listing card goes back to its category list, not a dead end.
        listing = self.db.listings()[0]
        self.bot.show_listing(42, listing["id"], self.user)
        data = [d for _t, d in buttons(self.api)]
        self.assertIn(f"cat:{listing['city_id']}:{listing['category_id']}",
                      data)
        self.assertIn("menu", data)

    def test_support_form_does_not_loop_into_paysupport(self):
        self.bot.handle_callback(cb(42, "support"))
        text = self.api.messages[-1][1]
        self.assertIn("🆘", text)
        self.assertIn("Поддержка", text)
        # It is a form, not the paysupport section chooser.
        self.bot.handle_message(msg(42, "Не открывается карточка, помогите"))
        self.assertIn("получено", self.api.messages[-1][1])
        requests = self.db.support_requests()
        self.assertEqual(len(requests), 1)
        self.assertIn("Не открывается", requests[0]["text"])

        # /paysupport is payments-only and has a way out.
        self.bot.handle_message(msg(42, "/paysupport"))
        text = self.api.messages[-1][1]
        self.assertIn("Оплата и возвраты Stars", text)
        self.assertIn("возвраты", text)
        data = [d for _t, d in buttons(self.api)]
        self.assertIn("support", data)
        self.assertIn("menu", data)

    def test_empty_category_has_add_place_button(self):
        slovakia = self.country("Словакия")
        bratislava = self.city(slovakia["id"], "Братислава")
        nature = [c for c in self.db.categories()
                  if c["slug"] == "landscape"][0]
        # Make sure the category really is empty in Bratislava.
        self.db.execute("UPDATE listings SET status = 'rejected' "
                        "WHERE city_id = ?", (bratislava["id"],))
        self.bot.handle_callback(
            cb(42, f"cat:{bratislava['id']}:{nature['id']}"))
        self.assertIn("Здесь пока пусто — стань первым",
                      self.api.messages[-1][1])
        add = [(t, d) for t, d in buttons(self.api) if "Добавить товар или место" in t]
        self.assertTrue(add, buttons(self.api))
        self.assertEqual(
            add[0][1],
            f"add_here:{slovakia['id']}:{bratislava['id']}:{nature['id']}")
        # Tapping it starts the dialog prefilled: type -> straight to title.
        self.bot.handle_callback(cb(42, add[0][1]))
        self.bot.handle_callback(cb(42, "add_type:digital"))
        self.assertIn("название", self.api.messages[-1][1].lower())
        draft = self.bot.states[42]["draft"]
        self.assertEqual(draft["city_id"], bratislava["id"])
        self.assertEqual(draft["category_id"], nature["id"])

    def test_fallback_keeps_context(self):
        spain = self.country("Испания")
        valencia = self.city(spain["id"], "Валенсия")
        self.bot.handle_callback(cb(42, f"city:{valencia['id']}"))
        self.bot.handle_message(msg(42, "абвгд случайный текст"))
        self.assertEqual(self.api.messages[-1][1], FALLBACK_TEXT)
        data = [d for _t, d in buttons(self.api)]
        self.assertIn(f"city:{valencia['id']}", data)  # back where they were
        self.assertIn("menu", data)
        # Context survives: tapping return shows Valencia categories again.
        self.bot.handle_callback(cb(42, f"city:{valencia['id']}"))
        self.assertIn("Валенсия", self.api.messages[-1][1])
        # Unknown command and unknown callback also fall back, no menu dump.
        self.bot.handle_message(msg(42, "/blabla"))
        self.assertEqual(self.api.messages[-1][1], FALLBACK_TEXT)
        self.bot.handle_callback(cb(42, "nope:123"))
        self.assertEqual(self.api.messages[-1][1], FALLBACK_TEXT)
        data = [d for _t, d in buttons(self.api)]
        self.assertIn(f"city:{valencia['id']}", data)

    def test_profile_and_more_group_secondary(self):
        self.bot.handle_callback(cb(42, "profile"))
        labels = [t for t, _d in buttons(self.api)]
        for needle in ("📜 История покупок", "💰 Баланс и вывод",
                       "🎟 Купоны", "🎁 Активировать промо",
                       "🌐 Мои соцсети"):
            self.assertIn(needle, labels)
        self.bot.handle_callback(cb(42, "more"))
        labels = [t for t, _d in buttons(self.api)]
        for needle in ("🏷 Скидки", "⭐ Отзывы", "📜 Правила",
                       "🤝 Предложение сотрудничества",
                       "📢 Размести свою рекламу"):
            self.assertIn(needle, labels)


if __name__ == "__main__":
    unittest.main()
