import io
import unittest

from app.db import Database
from app.emoji_reactions import (REACTION_EMOJI, emoji_pack_name,
                                 ensure_custom_emoji_pack, react_to_event,
                                 render_custom_emoji_png)
from app.telegram_api import TelegramAPI


class FakeAPI:
    def __init__(self, fail_create=False):
        self.fail_create = fail_create
        self.created = None
        self.reactions = []
        self.uploads = 0

    def get_sticker_set(self, name):
        raise RuntimeError("not found")

    def upload_sticker_file(self, user_id, data, sticker_format="static"):
        self.uploads += 1
        return {"file_id": f"file{self.uploads}"}

    def create_sticker_set(self, user_id, name, title, stickers,
                           sticker_type="regular"):
        if self.fail_create:
            raise RuntimeError("Bad Request: user is not premium")
        self.created = (name, sticker_type, stickers)
        return True

    def set_message_reaction(self, chat_id, message_id, emoji="",
                             custom_emoji_id=""):
        self.reactions.append((chat_id, message_id, emoji, custom_emoji_id))
        return True


class EmojiReactionsTest(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")

    def test_pack_name_separate_from_stickers(self):
        self.assertEqual(
            emoji_pack_name("@places_market_bot"),
            "places_market_reactions_by_places_market_bot")

    def test_all_emoji_render_100x100_no_text(self):
        from PIL import Image
        for key, (emoji, accent) in REACTION_EMOJI.items():
            png = render_custom_emoji_png(emoji, accent)
            img = Image.open(io.BytesIO(png))
            self.assertEqual(img.size, (100, 100), key)
            self.assertLessEqual(len(png), 64 * 1024, key)

    def test_create_custom_emoji_pack(self):
        api = FakeAPI()
        # get_sticker_set raises RuntimeError in fake; ensure catches
        # only TelegramError for lookup, so monkeypatch to that.
        from app.telegram_api import TelegramError
        def missing(name):
            raise TelegramError("not found")
        api.get_sticker_set = missing
        calls = {"n": 0}
        orig_create = api.create_sticker_set
        def create(*a, **kw):
            result = orig_create(*a, **kw)
            api.get_sticker_set = lambda name: {"stickers": [
                {"custom_emoji_id": f"ce{i}"}
                for i in range(len(REACTION_EMOJI))]}
            return result
        api.create_sticker_set = create
        result = ensure_custom_emoji_pack(api, self.db, 42,
                                          "places_market_bot")
        self.assertEqual(len(result), len(REACTION_EMOJI))
        self.assertEqual(api.created[1], "custom_emoji")
        self.assertEqual(self.db.get_setting("custom_emoji_pack_name"),
                         "places_market_reactions_by_places_market_bot")

    def test_premium_refusal_recorded_and_throttled(self):
        from app.telegram_api import TelegramError
        api = FakeAPI(fail_create=True)
        api.get_sticker_set = lambda name: (_ for _ in ()).throw(
            TelegramError("not found"))
        result = ensure_custom_emoji_pack(api, self.db, 42,
                                          "places_market_bot")
        self.assertEqual(result, {})
        self.assertIn("premium",
                      self.db.get_setting("custom_emoji_pack_error"))
        uploads = api.uploads
        ensure_custom_emoji_pack(api, self.db, 42, "places_market_bot")
        self.assertEqual(api.uploads, uploads)  # no daily retry storm

    def test_react_plain_fallback_and_custom(self):
        api = FakeAPI()
        self.assertTrue(react_to_event(api, self.db, 1, 10, "purchase"))
        self.assertEqual(api.reactions[-1], (1, 10, "🎉", ""))
        self.db.set_setting("custom_emoji_heart_id", "ce-heart")
        self.assertTrue(react_to_event(api, self.db, 1, 11, "review"))
        self.assertEqual(api.reactions[-1], (1, 11, "", "ce-heart"))
        self.assertFalse(react_to_event(api, self.db, 1, None, "review"))
        self.assertFalse(react_to_event(api, self.db, 1, 12, "spam"))

    def test_api_reaction_payload(self):
        api = TelegramAPI(token="x")
        seen = {}
        api.call = lambda method, **kw: seen.update(method=method, **kw)
        api.set_message_reaction(1, 2, emoji="🔥")
        self.assertEqual(seen["reaction"],
                         [{"type": "emoji", "emoji": "🔥"}])
        api.set_message_reaction(1, 2, custom_emoji_id="ce1")
        self.assertEqual(seen["reaction"],
                         [{"type": "custom_emoji",
                           "custom_emoji_id": "ce1"}])


if __name__ == "__main__":
    unittest.main()
