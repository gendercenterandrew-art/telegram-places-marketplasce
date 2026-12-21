"""Seed data: countries (Ukraine first, then popular Telegram countries),
Ukrainian cities, category tree and clearly-marked TEST listings.

All coordinates below are fictional placeholders. Photos are stable,
thematic landscape URLs from picsum.photos (fixed photo ids, chosen per
category so a river card shows a river, not a random object).
"""
from __future__ import annotations

from .db import Database, now_iso

COUNTRIES = [
    # code, name, flag, min price (Stars, price for the buyer), sort
    # Main menu countries first (Law): Ukraine, Austria, Slovakia, Germany.
    # Russia is shown with a neutral 🌍 icon in the bot (see bot.py).
    ("UA", "Украина", "🌻", 500, 1),
    ("AT", "Австрия", "🏔️", 1000, 2),
    ("SK", "Словакия", "🏰", 750, 3),
    ("DE", "Германия", "🌲", 750, 4),
    ("ES", "Испания", "☀️", 500, 5),
    ("PL", "Польша", "🌾", 500, 6),
    ("TR", "Турция", "🌙", 500, 7),
    ("RU", "Россия", "🌍", 500, 8),
    ("US", "США", "🦅", 500, 9),
]

# All 50 US states as regions (structure: country -> state -> city),
# with thematic emoji markers instead of state flags.
US_STATES = [('Алабама', '🌰'), ('Аляска', '🧊'), ('Аризона', '🌵'), ('Арканзас', '💎'), ('Калифорния', '🌴'), ('Колорадо', '🏔️'), ('Коннектикут', '🍂'), ('Делавэр', '🦅'), ('Флорида', '🍊'), ('Джорджия', '🍑'), ('Гавайи', '🌺'), ('Айдахо', '🥔'), ('Иллинойс', '🌽'), ('Индиана', '🏎️'), ('Айова', '🌾'), ('Канзас', '🌻'), ('Кентукки', '🐎'), ('Луизиана', '🎷'), ('Мэн', '🦞'), ('Мэриленд', '🦀'), ('Массачусетс', '🦃'), ('Мичиган', '🚗'), ('Миннесота', '🛶'), ('Миссисипи', '🎸'), ('Миссури', '🌉'), ('Монтана', '🦬'), ('Небраска', '🌽'), ('Невада', '🎰'), ('Нью-Гэмпшир', '🍁'), ('Нью-Джерси', '🏖️'), ('Нью-Мексико', '🌶️'), ('Нью-Йорк', '🗽'), ('Северная Каролина', '✈️'), ('Северная Дакота', '🦬'), ('Огайо', '🌰'), ('Оклахома', '🤠'), ('Орегон', '🌲'), ('Пенсильвания', '🔔'), ('Род-Айленд', '⚓'), ('Южная Каролина', '🌴'), ('Южная Дакота', '🗿'), ('Теннесси', '🎤'), ('Техас', '⭐'), ('Юта', '🏜️'), ('Вермонт', '🍁'), ('Вирджиния', '🏛️'), ('Вашингтон', '🌧️'), ('Западная Вирджиния', '⛰️'), ('Висконсин', '🧀'), ('Вайоминг', '🤠')]

US_CITIES = {  # city -> state
    "Нью-Йорк": "Нью-Йорк", "Лос-Анджелес": "Калифорния",
    "Сан-Франциско": "Калифорния", "Майами": "Флорида",
    "Чикаго": "Иллинойс", "Сиэтл": "Вашингтон", "Хьюстон": "Техас",
    "Денвер": "Колорадо", "Лас-Вегас": "Невада", "Гонолулу": "Гавайи",
}

CITIES = {
    "UA": ["Днепр", "Запорожье", "Киев", "Львов", "Одесса", "Харьков"],
    "RU": ["Москва", "Санкт-Петербург", "Казань"],
    "ES": ["Барселона", "Валенсия", "Мадрид"],
    "SK": ["Братислава", "Кошице"],
    "AT": ["Вена", "Зальцбург", "Инсбрук"],
    "PL": ["Варшава", "Краков"],
    "DE": ["Берлин", "Мюнхен"],
    "TR": ["Стамбул", "Анталья"],
    "US": list(US_CITIES) if False else ["Нью-Йорк", "Лос-Анджелес",
           "Сан-Франциско", "Майами", "Чикаго", "Сиэтл", "Хьюстон",
           "Денвер", "Лас-Вегас", "Гонолулу"],
}

# Regions (oblasts) per country code; admin can add more in the panel.
REGIONS = {
    "UA": ["Винницкая", "Волынская", "Днепропетровская", "Донецкая",
           "Житомирская", "Закарпатская", "Запорожская", "Ивано-Франковская",
           "Киевская", "Кировоградская", "Луганская", "Львовская",
           "Николаевская", "Одесская", "Полтавская", "Ровенская", "Сумская",
           "Тернопольская", "Харьковская", "Херсонская", "Хмельницкая",
           "Черкасская", "Черниговская", "Черновицкая"],
}

# Known city -> region, to link seeded cities to their oblast.
CITY_REGIONS = {
    "Днепр": "Днепропетровская", "Запорожье": "Запорожская",
    "Киев": "Киевская", "Львов": "Львовская", "Одесса": "Одесская",
    "Харьков": "Харьковская",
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
    ("free", "🎁 Отдам бесплатно", None),
    ("goods", "🛍 Вещи рядом", None),
    ("rent", "🏠 Аренда и услуги с гарантией", None),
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


def seed_regions(db: Database) -> None:
    """Idempotent: regions for existing DBs too (live bot already seeded)."""
    for code, names in REGIONS.items():
        country = db.one("SELECT id FROM countries WHERE code = ?", (code,))
        if not country:
            continue
        region_ids = {}
        for index, name in enumerate(names, start=1):
            region_ids[name] = db.ensure_region(
                country["id"], name, sort_order=index)["id"]
        for city_name, region_name in CITY_REGIONS.items():
            db.execute(
                "UPDATE cities SET region_id = ? WHERE country_id = ? "
                "AND name = ? AND region_id IS NULL",
                (region_ids[region_name], country["id"], city_name))
        # Backfill listing regions from their city (seed + old listings).
        db.execute(
            "UPDATE listings SET region_id = (SELECT region_id FROM cities "
            "WHERE cities.id = listings.city_id) WHERE region_id IS NULL "
            "AND city_id IS NOT NULL")


def seed_usa(db: Database) -> None:
    """Idempotent USA + 50 states for existing DBs too."""
    country = db.one("SELECT * FROM countries WHERE code = 'US'")
    if not country:
        cid = db.execute(
            "INSERT INTO countries (code,name,flag,min_price_stars,sort_order) "
            "VALUES ('US','США','🦅',500,9)")
        country = db.one("SELECT * FROM countries WHERE id = ?", (cid,))
    state_ids = {}
    for index, (name, icon) in enumerate(US_STATES, start=1):
        region = db.ensure_region(country["id"], f"{icon} {name}",
                                  sort_order=index)
        state_ids[name] = region["id"]
    for city_name, state_name in US_CITIES.items():
        db.ensure_city(country["id"], city_name, state_ids[state_name])


def seed_nearby_categories(db: Database) -> None:
    """Idempotent 🎁 free / 🛍 goods categories for existing DBs."""
    for index, (slug, name) in enumerate(
            [("free", "🎁 Отдам бесплатно"), ("goods", "🛍 Вещи рядом"),
             ("rent", "🏠 Аренда и услуги с гарантией")],
            start=20):
        if not db.one("SELECT id FROM categories WHERE slug = ? "
                      "AND shop_id IS NULL", (slug,)):
            db.execute(
                "INSERT INTO categories (name, slug, sort_order) "
                "VALUES (?,?,?)", (name, slug, index))


def seed(db: Database) -> bool:
    """Insert seed data if the catalog is empty. Returns True when seeded."""
    if db.one("SELECT id FROM countries LIMIT 1"):
        seed_nearby_categories(db)
        seed_regions(db)
        seed_usa(db)
        if not db.get_setting("country_order_v2"):
            for code, _name, _flag, _min, sort_order in COUNTRIES:
                db.execute("UPDATE countries SET sort_order = ? WHERE code = ?",
                           (sort_order, code))
            db.set_setting("country_order_v2", "1")
        if not db.get_setting("country_icons_v3"):
            # Neutral inclusive icons instead of flags (Law): recognisable,
            # bright on dark theme, no flag sensitivities. Admin can edit.
            for code, _name, icon, _min, _sort in COUNTRIES:
                db.execute("UPDATE countries SET flag = ? WHERE code = ?",
                           (icon, code))
            db.set_setting("country_icons_v3", "1")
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
    # Fixed picsum photo ids with landscape subjects, per category.
    category_photos = {
        "river": [1015, 1019],       # river valley, waterfall coast
        "viewpoint": [1018, 1036],   # mountain lake, snowy peak
        "fishing": [1015, 1041],     # river, waves
        "abandoned": [1035, 1043],   # dark mountains, misty forest
        "city_photo": [1018, 1036],  # mountain lake, snowy peak
        "routes": [1016, 1039],      # canyon, waterfall
        "landscape": [1018, 1044],   # lake mountains, foggy moon
        "astro": [1044, 1035],       # moon fog, dark mountains
    }
    for index, (title, city, slug, district, price, description) in enumerate(
        TEST_LISTINGS, start=1
    ):
        ids = category_photos.get(slug, [1018, 1015])
        photos = [f"https://picsum.photos/id/{photo_id}/900/600"
                  for photo_id in ids]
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

    seed_regions(db)
    seed_usa(db)
    db.execute(
        "INSERT INTO promocodes (code, discount_percent, max_uses, is_active) "
        "VALUES ('WELCOME10', 10, 0, 1)"
    )
    return True
