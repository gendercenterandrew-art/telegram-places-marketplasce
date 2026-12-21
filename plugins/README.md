# Plugins

A plugin is a Python module the **owner installs manually** into this
folder. Nothing is downloaded or executed automatically from the
network. A plugin runs only when its name is listed in the boss
setting `plugins_enabled` (admin panel → Settings, comma-separated).

## Contract

```python
MANIFEST = {
    "name": "my_plugin",        # must match the file name my_plugin.py
    "title": "My plugin",
    "version": "1.0",
    "description": "What it does",
    "hooks": ["menu", "card", "payment", "callback", "text",
              "sweep", "location"],
}

def menu_rows(bot, chat_id):                 # extra main-menu buttons
    return [[("🧩 My plugin", "plugin:my_plugin")]]

def card_lines(bot, listing):                # extra lines on a card
    return ["🧩 ..."]

def on_payment(bot, user, payment, payload): # observe payments only
    ...

def handle_callback(bot, chat_id, user, data):  # plugin:my_plugin:...
    bot.send(chat_id, "Hello", [bot.back_row()])

def handle_text(bot, chat_id, user, text):       # -> True when consumed
    return False

def handle_location(bot, chat_id, user, location):  # -> True when used
    return False

def sweep(bot):                                  # periodic, main bot
    return 0
```

Rules enforced by the loader (`app/plugins.py`):

- plugin names match `[a-z][a-z0-9_]{1,40}` and the manifest name must
  equal the file name;
- menu buttons may only point to `plugin:<name>` callbacks;
- a broken plugin is skipped and never crashes the bot;
- plugins run with the bot's privileges — install only code you trust.

See `example_badge.py` for a working example. Enable it with
`plugins_enabled = example_badge` and restart the bot.

Bundled `vienna_transport` («🚇 Вена: транспорт») is on by default for
the places template with Austria in the main menu countries; saving
`plugins_enabled` in the admin panel overrides the default.
