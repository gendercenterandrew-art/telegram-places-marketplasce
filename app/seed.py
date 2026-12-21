"""Seed data: countries (Ukraine first, then popular Telegram countries),
Ukrainian cities, category tree and clearly-marked TEST listings.

All coordinates below are fictional placeholders. Photos are stable
placeholder URLs from picsum.photos.
"""
from __future__ import annotations

from .db import Database, now_iso

COUNTRIES = [
    # code, name, flag, min price (Stars, price for the buyer), sort
    ("UA", "Украина", "🇺🇦", 500, 1),
    ("RU", "Россия", "🇷🇺", 500, 2),
    ("ES", "Испания", "🇪🇸", 500, 3),
    ("SK", "Словакия", "🇸🇰", 750, 4),
    ("AT", "Австрия", "🇦🇹", 1000, 5),
    ("PL", "Польша", "🇵🇱", 500, 6),
    ("DE", "Германия", "🇩🇪", 750, 7),
    ("TR", "Турция", "🇹🇷", 500, 8),
]

CITIES = {
    "UA": ["Днепр", "Запорожье", "Киев", "Львов", "Одесса", "Харьков"],
    "RU": ["Москва", "Санкт-Петербург", "Казань"],
    "ES": ["Барселона", "Валенсия", "Мадрид"],
    "SK": ["Братислава", "Кошице"],
    "AT": ["Вена", "Зальцбург", "Инсбрук"],
    "PL": ["Варшава", "Краков"],
    "DE": ["Берлин", "Мюнхен"],
    "TR": ["Стамбул", "Анталья"],
}

# (slug, name, parent_slug or None)
CATEGORIES = [
    ("landscape", "Пейзажи", None),
    ("viewpoint", "Смотровые точки", "landscape"),
    ("river", "Речки и водопады", "landscape"),
    ("nature", "Природа", None),
    ("camping", "Кемпинги и ночёвки", "nature"),
    ("fishing", "Рыболовные места", "nature"),
    ("abandoned", "Заброшки", None),
    ("city_photo", "Городские фототочки", None),
    ("routes", "Маршруты и гайды", None),
    ("astro", "Звёздное небо", None),
]

# title, city, category slug, district, price, description
TEST_LISTINGS = [
    ("TEST: Рассвет над рекой", "Днепр", "river", "Примерный район А", 500,
     "Тестовая карточка. Красивый рассвет над водой, удобный подход, лучшее время — за 30 минут до восхода."),
    ("TEST: Смотровая площадка над городом", "Днепр", "viewpoint", "Примерный район Б", 550,
     "Тестовая карточка. Панорама города, хорошо на закате, парковка рядом (в полной карточке)."),
    ("TEST: Тихая заводь для рыбалки", "Запорожье", "fishing", "Примерный район В", 500,
     "Тестовая карточка. Спокойное место у воды, подходит для утренней рыбалки."),
    ("TEST: Заброшенный объект (снаружи)", "Запорожье", "abandoned", "Примерный район Г", 600,
     "Тестовая карточка. Съёмка только снаружи, доступ легальный, внутрь не заходить."),
    ("TEST: Городская фототочка для блогеров", "Киев", "city_photo", "Центр (примерно)", 500,
     "Тестовая карточка. Ракурс для фото/видео, лучший свет утром в будни."),
    ("TEST: Маршрут выходного дня", "Львов", "routes", "Окрестности (примерно)", 800,
     "Тестовая карточка. Маршрут из нескольких точек на один день."),
    ("TEST: Пляж и пейзаж у моря", "Одесса", "landscape", "Побережье (примерно)", 500,
     "Тестовая карточка. Морской пейзаж, хорошо на рассвете."),
    ("TEST: Место для звёздного неба", "Харьков", "astro", "За городом (примерно)", 500,
     "Тестовая карточка. Тёмное небо вдали от городской засветки."),
]


def seed(db: Database) -> bool:
    """Insert seed data if the catalog is empty. Returns True when seeded."""
    if db.one("SELECT id FROM countries LIMIT 1"):
        return False

    country_ids: dict[str, int] = {}
    for code, name, flag, min_price, sort_order in COUNTRIES:
        country_ids[code] = db.execute(
            "INSERT INTO countries (code, name, flag, min_price_stars, sort_order) "
            "VALUES (?,?,?,?,?)",
            (code, name, flag, min_price, sort_order),
        )

    city_ids: dict[str, int] = {}
    for code, names in CITIES.items():
        for index, name in enumerate(names, start=1):
            city_ids[name] = db.execute(
                "INSERT INTO cities (country_id, name, sort_order) VALUES (?,?,?)",
                (country_ids[code], name, index),
            )

    category_ids: dict[str, int] = {}
    for index, (slug, name, parent_slug) in enumerate(CATEGORIES, start=1):
        category_ids[slug] = db.execute(
            "INSERT INTO categories (parent_id, name, slug, sort_order) VALUES (?,?,?,?)",
            (category_ids.get(parent_slug) if parent_slug else None, name, slug, index),
        )

    author = db.upsert_user(-1001, "test_author", "Тестовый автор")
    # Multi-tenant foundation: the main marketplace is itself a shop with the
    # "places" template; personal shops of users live next to it.
    main_shop_id = db.create_shop(
        owner_id=author["id"], name="Главный маркетплейс мест",
        template="places", is_main_marketplace=True,
        description="Общая витрина: источник трафика для персональных магазинов.",
    )
    for index, (title, city, slug, district, price, description) in enumerate(
        TEST_LISTINGS, start=1
    ):
        photos = [
            f"https://picsum.photos/seed/places{index}a/900/600",
            f"https://picsum.photos/seed/places{index}b/900/600",
        ]
        db.create_listing(
            author_id=author["id"], shop_id=main_shop_id,
            country_id=country_ids["UA"],
            city_id=city_ids[city],
            category_id=category_ids[slug],
            title=title,
            district=district,
            description=description,
            price_stars=price,
            coordinates_text="TEST-координаты: 00.000000, 00.000000 (вымышленные, для проверки оплаты)",
            full_details=(
                "TEST: здесь в реальной карточке будут точка парковки, маршрут подхода, "
                "лучшее время света, риски и дата последней проверки автором."
            ),
            photo_urls=photos,
            status="approved",
        )

    db.execute(
        "INSERT INTO promocodes (code, discount_percent, max_uses, is_active) "
        "VALUES ('WELCOME10', 10, 0, 1)"
    )
    return True
