"""Plugin architecture for the open-source version.

A plugin is a Python module the OWNER installs manually into the
``plugins/`` folder next to the project (never downloaded or executed
automatically from the network). It is loaded only when its name is
listed in the boss setting ``plugins_enabled`` (comma-separated).

Plugin contract::

    MANIFEST = {
        "name": "example_badge",          # must match the file name
        "title": "Example badge",
        "version": "1.0",
        "description": "...",
        "hooks": ["menu", "card", "payment"],
    }

    def menu_rows(bot, chat_id):        # -> list of button rows
        return [[("🧩 Example", "plugin:example_badge")]]

    def card_lines(bot, listing):       # -> list of text lines
        return ["🧩 ..."]

    def on_payment(bot, user, payment, payload):  # observe only
        ...

    def handle_callback(bot, chat_id, user, data):  # plugin:<name>:...
        ...

    def handle_text(bot, chat_id, user, text):  # -> True when consumed
        ...

    def sweep(bot):  # periodic work (reminders), main bot only
        ...

Hook results are validated defensively; a broken plugin is skipped and
logged, never crashes the bot. Plugins run with the bot's privileges —
install only code you trust, exactly like any server extension.

Default: when the boss never saved ``plugins_enabled``, the bundled
``vienna_transport`` plugin is on for the places template with Austria
in the main menu countries. Saving the setting (even empty) in the
admin panel overrides the default.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
HOOKS = ("menu", "card", "payment", "callback", "text", "sweep",
         "location")


def plugins_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "plugins"


def _default_names(db) -> list[str]:
    """Bundled defaults before the boss ever saves plugins_enabled:
    Vienna transport for the places template when Austria is a main
    menu country (the default UA,AT,SK,DE set includes it)."""
    template = db.get_setting("business_template", "places")
    countries = db.get_setting("main_country_codes", "UA,AT,SK,DE")
    codes = {c.strip().upper() for c in str(countries).split(",")}
    if template == "places" and ("AT" in codes or "ALL" in codes):
        return ["vienna_transport"]
    return []


def enabled_names(db) -> list[str]:
    row = db.one("SELECT value FROM settings WHERE key = ?",
                 ("plugins_enabled",))
    if row is None:  # boss never saved the setting -> bundled default
        return _default_names(db)
    raw = row["value"] or ""
    names = []
    for part in str(raw).replace(";", ",").split(","):
        name = part.strip().lower()
        if name and _NAME_RE.match(name) and name not in names:
            names.append(name)
    return names


def load_plugin(name: str, directory: Path | None = None):
    """Load one owner-installed plugin module by name, or None."""
    if not _NAME_RE.match(name or ""):
        return None
    folder = directory or plugins_dir()
    path = folder / f"{name}.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(f"plugins.{name}", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    manifest = getattr(module, "MANIFEST", None)
    if not isinstance(manifest, dict) or manifest.get("name") != name:
        return None
    hooks = manifest.get("hooks") or []
    if not isinstance(hooks, (list, tuple)):
        return None
    return module


def load_plugins(db, directory: Path | None = None) -> list:
    loaded = []
    for name in enabled_names(db):
        try:
            module = load_plugin(name, directory)
        except Exception:  # broken plugin must not kill the bot
            module = None
        if module is not None:
            loaded.append(module)
    return loaded


def _has_hook(module, hook: str) -> bool:
    manifest = getattr(module, "MANIFEST", {}) or {}
    return hook in (manifest.get("hooks") or [])


def menu_rows(plugins: list, bot, chat_id) -> list:
    rows = []
    for module in plugins:
        if not _has_hook(module, "menu"):
            continue
        try:
            result = module.menu_rows(bot, chat_id) or []
        except Exception:
            continue
        for row in result[:3]:
            clean = [(str(text)[:64], str(data)[:64])
                     for text, data in row
                     if str(data).startswith("plugin:")][:2]
            if clean:
                rows.append(clean)
    return rows


def card_lines(plugins: list, bot, listing: dict) -> list[str]:
    lines = []
    for module in plugins:
        if not _has_hook(module, "card"):
            continue
        try:
            result = module.card_lines(bot, listing) or []
        except Exception:
            continue
        lines.extend(str(line)[:200] for line in result[:3])
    return lines


def on_payment(plugins: list, bot, user: dict, payment: dict,
               payload: dict) -> None:
    for module in plugins:
        if not _has_hook(module, "payment"):
            continue
        try:
            module.on_payment(bot, user, payment, payload)
        except Exception:
            continue


def handle_callback(plugins: list, bot, chat_id: int, user: dict,
                    data: str) -> bool:
    """Route ``plugin:<name>[:...]`` callbacks. True when handled."""
    parts = data.split(":")
    if len(parts) < 2 or parts[0] != "plugin":
        return False
    for module in plugins:
        if module.MANIFEST.get("name") != parts[1]:
            continue
        if not _has_hook(module, "callback"):
            return False
        try:
            module.handle_callback(bot, chat_id, user, data)
            return True
        except Exception:
            return False
    return False


def handle_text(plugins: list, bot, chat_id: int, user: dict,
                text: str) -> bool:
    """Route free text to plugins with a text hook (dialog steps)."""
    for module in plugins:
        if not _has_hook(module, "text"):
            continue
        try:
            if module.handle_text(bot, chat_id, user, text):
                return True
        except Exception:
            continue
    return False


def sweep(plugins: list, bot) -> int:
    """Periodic plugin work (e.g. renewal reminders), main bot only."""
    total = 0
    for module in plugins:
        if not _has_hook(module, "sweep"):
            continue
        try:
            total += int(module.sweep(bot) or 0)
        except Exception:
            continue
    return total


def handle_location(plugins: list, bot, chat_id: int, user: dict,
                    location: dict) -> bool:
    """Route a shared location to plugins with a location hook."""
    for module in plugins:
        if not _has_hook(module, "location"):
            continue
        try:
            if module.handle_location(bot, chat_id, user, location):
                return True
        except Exception:
            continue
    return False
