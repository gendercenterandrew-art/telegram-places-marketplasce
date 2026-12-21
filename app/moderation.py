"""Moderation extension point.

Decision (Law): illegal goods are currently caught by MANUAL
moderation — every physical/service listing already goes through
moderation before publication, and user reports are prioritised in
the admin panel. Later Law will connect his own AI moderation.

This module is only the extension point: ``moderation_ai_hook`` is
OFF by default and no AI is connected here. To enable later, the
owner installs a plugin with a ``moderation`` hook (see
plugins/README.md) and sets the boss setting
``moderation_ai_enabled = 1``.

Hook interface::

    def moderation_check(bot, listing) -> dict:
        return {"decision": "ok" | "flag" | "block",
                "reason": "human-readable reason"}

- ``ok``    — no objection (manual moderation still applies);
- ``flag``  — keep pending, surface the reason to the moderator;
- ``block`` — reject the listing immediately with the reason.
"""
from __future__ import annotations


def moderation_ai_enabled(db) -> bool:
    return str(db.get_setting("moderation_ai_enabled", "0") or "0") == "1"


def moderation_ai_hook(bot, listing: dict) -> dict:
    """Run the owner's AI-moderation plugin, if enabled. Default: ok."""
    if not moderation_ai_enabled(bot.db):
        return {"decision": "ok", "reason": "AI-модерация выключена"}
    for module in getattr(bot, "plugins", []):
        manifest = getattr(module, "MANIFEST", {}) or {}
        if "moderation" not in (manifest.get("hooks") or []):
            continue
        try:
            result = module.moderation_check(bot, listing) or {}
        except Exception:
            continue
        decision = str(result.get("decision") or "ok").lower()
        if decision not in ("ok", "flag", "block"):
            decision = "flag"
        return {"decision": decision,
                "reason": str(result.get("reason") or "")[:500]}
    return {"decision": "ok",
            "reason": "AI-модерация включена, но плагин не установлен"}
