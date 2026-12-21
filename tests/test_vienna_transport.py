"""Vienna transport plugin: calculator, reminders, default enable."""
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import plugins as plugin_engine
from app.bot import Bot
from app.config import Config
from app.db import Database
from app.seed import seed


class FakeAPI:
    def __init__(self):
        self.messages = []
        self._next = 100

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))
        self._next += 1
        return {"message_id": self._next}

    def edit_message_text(self, chat_id, message_id, text,
                          reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))
        return {"message_id": message_id}

    def delete_message(self, chat_id, message_id):
        return True

    def answer_callback(self, callback_id, text=""):
        return {}


class ViennaTransportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "t.db"))
        seed(self.db)
        self.plugin = plugin_engine.load_plugin("vienna_transport")
        self.assertIsNotNone(self.plugin)

    def tearDown(self):
        self.tmp.cleanup()

    def make_bot(self):
        bot = Bot(Config(bot_token="x"), self.db, api=FakeAPI())
        return bot

    def test_calculator_recommendations(self):
        p = self.plugin
        self.assertEqual(p.PRICES["single"], 3.00)
        self.assertEqual(p.PRICES["annual_digital"], 461.0)
        self.assertEqual(p.PRICES["klima"], 1400.0)
        # 2 trips/week: singles 312/yr beat the 461 annual pass.
        rec = p.recommend(2)
        self.assertEqual(rec["best"], "single")
        self.assertAlmostEqual(rec["cost"], 312.0)
        # 4 trips/week: annual pass wins.
        rec = p.recommend(4)
        self.assertEqual(rec["best"], "annual")
        self.assertEqual(rec["cost"], 461.0)
        # Reduced pass (294) already wins at 2 trips/week.
        rec = p.recommend(2, reduced=True)
        self.assertEqual(rec["best"], "annual")
        self.assertEqual(rec["cost"], 294.0)
        # 31-day x12 never beats annual.
        costs = p.yearly_costs(10)
        self.assertGreater(costs["d31_x12"], costs["annual"])

    def test_default_enabled_for_places_with_austria(self):
        self.assertEqual(plugin_engine.enabled_names(self.db),
                         ["vienna_transport"])
        # Boss saves empty -> explicitly disabled.
        self.db.set_setting("plugins_enabled", "")
        self.assertEqual(plugin_engine.enabled_names(self.db), [])
        # Boss can enable others alongside.
        self.db.set_setting("plugins_enabled",
                            "vienna_transport,example_badge")
        self.assertEqual(plugin_engine.enabled_names(self.db),
                         ["vienna_transport", "example_badge"])

    def test_not_default_for_other_template(self):
        self.db.set_setting("business_template", "restaurant")
        self.assertEqual(plugin_engine.enabled_names(self.db), [])

    def test_menu_and_callback_flow(self):
        bot = self.make_bot()
        self.assertIn("vienna_transport",
                      [m.MANIFEST["name"] for m in bot.plugins])
        rows = plugin_engine.menu_rows(bot.plugins, bot, 1)
        self.assertTrue(any("Вена" in text
                            for row in rows for text, _ in row))
        user = self.db.upsert_user(42, "law", "Law")
        plugin_engine.handle_callback(
            bot.plugins, bot, 42, user, "plugin:vienna_transport")
        text = bot.api.messages[-1][1]
        self.assertIn("€461", text.replace(" ", ""))
        self.assertIn("shop.wienmobil.at", text)
        self.assertIn("klimaticket.at", text)
        plugin_engine.handle_callback(
            bot.plugins, bot, 42, user, "plugin:vienna_transport:trips:4")
        self.assertIn("Jahreskarte Digital", bot.api.messages[-1][1])

    def test_reminder_dialog_and_sweep(self):
        bot = self.make_bot()
        user = self.db.upsert_user(43, "law", "Law")
        expiry = date.today() + timedelta(days=30)
        plugin_engine.handle_callback(
            bot.plugins, bot, 43, user,
            "plugin:vienna_transport:add:klima")
        handled = plugin_engine.handle_text(
            bot.plugins, bot, 43, user, expiry.strftime("%d.%m.%Y"))
        self.assertTrue(handled)
        self.assertIn("автопродление", bot.api.messages[-1][1])
        plugin_engine.handle_callback(
            bot.plugins, bot, 43, user,
            f"plugin:vienna_transport:pay:klima:monthly:"
            f"{expiry.isoformat()}")
        items = self.plugin.reminders_of(bot, 43)
        self.assertEqual(len(items), 1)
        # 30-day reminder due today, sent once, with auto-renew warning.
        before = len(bot.api.messages)
        self.assertEqual(self.plugin.sweep(bot), 1)
        self.assertEqual(len(bot.api.messages), before + 1)
        self.assertIn("за месяц", bot.api.messages[-1][1])
        self.assertEqual(self.plugin.sweep(bot), 0)  # idempotent
        # 7-day and 1-day thresholds fire later.
        self.assertEqual(
            self.plugin.sweep(bot, today=expiry - timedelta(days=7)), 1)
        self.assertEqual(
            self.plugin.sweep(bot, today=expiry - timedelta(days=1)), 1)
        self.assertEqual(self.plugin.sweep(bot, today=expiry), 0)

    def test_one_off_payment_no_autorenew_text(self):
        bot = self.make_bot()
        expiry = date.today() + timedelta(days=7)
        self.plugin.save_reminder(bot, 44, "annual", expiry, "once")
        self.assertEqual(self.plugin.sweep(bot), 1)
        self.assertIn("заканчивается сама", bot.api.messages[-1][1])

    def test_parse_date_and_due(self):
        p = self.plugin
        self.assertEqual(p.parse_date("2027-03-31"), date(2027, 3, 31))
        self.assertEqual(p.parse_date("31.03.2027"), date(2027, 3, 31))
        self.assertIsNone(p.parse_date("завтра"))
        expiry = date(2027, 3, 31)
        self.assertEqual(p.due_reminders(expiry, date(2027, 3, 1), set()),
                         [30])
        self.assertEqual(
            p.due_reminders(expiry, date(2027, 3, 5), set()), [30])
        self.assertEqual(
            p.due_reminders(expiry, date(2027, 3, 24), {30}), [7])
        self.assertEqual(
            p.due_reminders(expiry, date(2027, 3, 30), {30, 7}), [1])


    def test_trip_reminder_ticket_handy(self):
        bot = self.make_bot()
        user = self.db.upsert_user(45, "law", "Law")
        plugin_engine.handle_callback(
            bot.plugins, bot, 45, user,
            "plugin:vienna_transport:trip_line:U1")
        handled = plugin_engine.handle_text(
            bot.plugins, bot, 45, user, "Stephansplatz")
        self.assertTrue(handled)
        self.assertIn("билет под рукой", bot.api.messages[-1][1])
        plugin_engine.handle_callback(
            bot.plugins, bot, 45, user,
            "plugin:vienna_transport:trip_when:0")
        text = bot.api.messages[-1][1]
        self.assertIn("Держите билет под рукой", text)
        self.assertIn("Stephansplatz", text)
        # Scheduled trip fires via sweep, once.
        self.plugin.save_trip(bot, 45, "U4", "Karlsplatz", 10,
                              now=datetime(2026, 12, 21, 16, 0))
        self.assertEqual(self.plugin.sweep_trips(
            bot, now=datetime(2026, 12, 21, 16, 5)), 0)
        self.assertEqual(self.plugin.sweep_trips(
            bot, now=datetime(2026, 12, 21, 16, 11)), 1)
        self.assertEqual(self.plugin.sweep_trips(
            bot, now=datetime(2026, 12, 21, 16, 12)), 0)

    def test_reports_delay_crowd_closed_no_inspectors(self):
        bot = self.make_bot()
        now = datetime(2026, 12, 21, 16, 0)
        self.assertTrue(self.plugin.add_report(
            bot, 46, "delay", "U6", "Westbahnhof", now=now))
        self.assertTrue(self.plugin.add_report(
            bot, 46, "crowd", "U1", "Stephansplatz", now=now))
        self.assertTrue(self.plugin.add_report(
            bot, 46, "closed", "U3", "Volkstheater", now=now))
        # Inspector locations are refused, never stored/shown.
        self.assertFalse(self.plugin.add_report(
            bot, 46, "delay", "U1", "контролёры на Stephansplatz",
            now=now))
        self.assertFalse(self.plugin.add_report(
            bot, 46, "inspector", "U1", "Stephansplatz", now=now))
        items = self.plugin.recent_reports(bot, now=now)
        self.assertEqual(len(items), 3)
        # Reports expire after the TTL.
        later = now + timedelta(hours=self.plugin.REPORT_TTL_HOURS + 1)
        self.assertEqual(self.plugin.recent_reports(bot, now=later), [])
        # UI flow: report -> line -> station.
        user = self.db.upsert_user(46, "law", "Law")
        plugin_engine.handle_callback(
            bot.plugins, bot, 46, user,
            "plugin:vienna_transport:report:delay")
        plugin_engine.handle_callback(
            bot.plugins, bot, 46, user,
            "plugin:vienna_transport:report_line:U2")
        plugin_engine.handle_text(bot.plugins, bot, 46, user, "Praterstern")
        self.assertIn("отметка добавлена", bot.api.messages[-1][1])
        plugin_engine.handle_callback(
            bot.plugins, bot, 46, user, "plugin:vienna_transport:reports")
        self.assertIn("Praterstern", bot.api.messages[-1][1])
        self.assertIn("контролёров", bot.api.messages[-1][1])


    def test_saved_route_delay_notifications(self):
        bot = self.make_bot()
        user = self.db.upsert_user(47, "law", "Law")
        # Text route input.
        plugin_engine.handle_callback(
            bot.plugins, bot, 47, user,
            "plugin:vienna_transport:route_add_text")
        plugin_engine.handle_text(bot.plugins, bot, 47, user,
                                  "U1 Stephansplatz - Kagran")
        routes = self.plugin.routes_of(bot, 47)
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["line"], "U1")
        # Another user reports a delay on the route -> subscriber pinged.
        before = len(bot.api.messages)
        self.assertTrue(self.plugin.add_report(
            bot, 99, "delay", "U1", "Stephansplatz"))
        pings = [m for m in bot.api.messages[before:] if m[0] == 47]
        self.assertEqual(len(pings), 1)
        self.assertIn("на вашем маршруте", pings[0][1])
        self.assertIn("Задержка", pings[0][1])
        # Repair + closed also notify; other line does not.
        self.assertTrue(self.plugin.add_report(
            bot, 99, "repair", "U1", "Kagran"))
        self.assertTrue(self.plugin.add_report(
            bot, 99, "closed", "U4", "Karlsplatz"))
        pings = [m for m in bot.api.messages[before:] if m[0] == 47]
        self.assertEqual(len(pings), 2)
        # Author is not pinged about own report; toggle off stops pings.
        self.plugin.toggle_route_notify(bot, 47, routes[0]["id"])
        self.assertTrue(self.plugin.add_report(
            bot, 99, "delay", "U1", "Kagran"))
        pings = [m for m in bot.api.messages[before:] if m[0] == 47]
        self.assertEqual(len(pings), 2)

    def test_route_line_and_geolocation_input(self):
        bot = self.make_bot()
        user = self.db.upsert_user(48, "law", "Law")
        # Line + stations input.
        plugin_engine.handle_callback(
            bot.plugins, bot, 48, user,
            "plugin:vienna_transport:route_line:U4")
        plugin_engine.handle_text(bot.plugins, bot, 48, user, "Karlsplatz")
        plugin_engine.handle_text(bot.plugins, bot, 48, user, "Hütteldorf")
        self.assertEqual(len(self.plugin.routes_of(bot, 48)), 1)
        # Geolocation input: nearest known station becomes route start.
        name, line, dist = self.plugin.nearest_station(48.2085, 16.3740)
        self.assertEqual(name, "Stephansplatz")
        self.assertLess(dist, 1.0)
        bot.states[48] = {"step": "plugin:vienna_transport:route_geo"}
        handled = plugin_engine.handle_location(
            bot.plugins, bot, 48, user,
            {"latitude": 48.2085, "longitude": 16.3740})
        self.assertTrue(handled)
        self.assertIn("Stephansplatz", bot.api.messages[-1][1])
        plugin_engine.handle_text(bot.plugins, bot, 48, user, "Kagran")
        routes = self.plugin.routes_of(bot, 48)
        self.assertEqual(len(routes), 2)
        self.assertEqual(routes[1]["from_station"], "Stephansplatz")
        # Parse helper + priority order (delay first).
        self.assertEqual(
            self.plugin.parse_route_text("U6 Floridsdorf -> Siebenhirten"),
            ("U6", "Floridsdorf", "Siebenhirten"))
        self.assertIsNone(self.plugin.parse_route_text("просто текст"))
        self.assertEqual(list(self.plugin.REPORT_KINDS)[0], "delay")


if __name__ == "__main__":
    unittest.main()
