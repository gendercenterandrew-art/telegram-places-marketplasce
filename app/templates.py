"""Shop templates (multi-tenant foundation).

The platform is a shop builder inside Telegram: every user can open their
own shop in their own managed bot. A *template* defines what the shop sells
and how its cards look. The first template is places/coordinates; other
digital-goods templates can be registered here later without changing the
shop/owner/bot plumbing.
"""
from __future__ import annotations

TEMPLATES = {
    "places": {
        "name": "Места и координаты",
        "description": "Карточки мест: превью бесплатно, координаты за Stars. "
                       "Пейзажи, заброшки, маршруты, фототочки.",
        "item_noun": "место",
        "paid_field_label": "Координаты",
        "default_categories": ["Пейзажи", "Заброшки", "Маршруты и гайды"],
    },
    # Future templates (not implemented yet, reserved slugs):
    # "digital_files": guides, presets, PDFs...
    # "access": paid channel/community access...
}

DEFAULT_TEMPLATE = "places"


def is_valid_template(slug: str) -> bool:
    return slug in TEMPLATES


def template_name(slug: str) -> str:
    return TEMPLATES.get(slug, {}).get("name", slug)
