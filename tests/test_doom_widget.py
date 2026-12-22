"""Hell Maze HTML widget: Bot API 10.4 limits and sendWidget wiring."""
import unittest

from app import doom_widget
from app.telegram_api import TelegramAPI


class FakeAPI(TelegramAPI):
    def __init__(self):
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        return {"message_id": 42}


class DoomWidgetTests(unittest.TestCase):
    def test_widget_within_bot_api_limits(self):
        raw, packed = doom_widget.widget_sizes()
        self.assertLessEqual(raw, 32768)
        self.assertLessEqual(packed, 4096)
        self.assertTrue(doom_widget.within_limits())

    def test_widget_is_self_contained_no_network(self):
        html = doom_widget.widget_html()
        for forbidden in ("fetch(", "XMLHttpRequest", "http://",
                          "https://", "<script src", "<link"):
            self.assertNotIn(forbidden, html)
        self.assertIn("<canvas", html)
        self.assertIn("requestAnimationFrame", html)

    def test_send_widget_params(self):
        api = FakeAPI()
        api.send_widget(123, "<b>hi</b>", "caption")
        method, params = api.calls[0]
        self.assertEqual(method, "sendWidget")
        self.assertEqual(params["chat_id"], 123)
        self.assertEqual(params["html"], "<b>hi</b>")
        self.assertEqual(params["caption"], "caption")


if __name__ == "__main__":
    unittest.main()
