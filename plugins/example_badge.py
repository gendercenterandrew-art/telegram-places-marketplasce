"""Example plugin: a menu button and a line on every card.

Enable it in the admin panel (boss settings): plugins_enabled =
example_badge. Copy this file as a starting point for your own plugin;
only plugins the owner installs into this folder and enables by name
are ever loaded.
"""

MANIFEST = {
    "name": "example_badge",
    "title": "Example badge",
    "version": "1.0",
    "description": "Demo plugin: menu button + card line.",
    "hooks": ["menu", "card", "payment", "callback"],
}


def menu_rows(bot, chat_id):
    return [[("🧩 Пример плагина", "plugin:example_badge")]]


def card_lines(bot, listing):
    return ["🧩 Карточка дополнена плагином example_badge."]


def on_payment(bot, user, payment, payload):
    bot.log(f"plugin example_badge: payment kind={payload.get('kind')}")


def handle_callback(bot, chat_id, user, data):
    bot.send(chat_id,
             "🧩 <b>Пример плагина</b>\nЭтот экран добавил плагин "
             "example_badge из папки plugins/.",
             [bot.back_row()])
