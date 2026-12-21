"""Business templates for the universal shop builder.

The first-run wizard asks the owner «Кто вы?» and applies one template:
categories, card fields, payment type (digital = Telegram Stars only,
physical/service = crypto/card providers), menu texts and seed examples.
Applying a template hides the rest via feature flags in settings
(``feature_<name>`` = 1/0) — code is never deleted from the repo, and
the boss can switch sections back on in the admin panel.
"""
from __future__ import annotations

# Menu sections that can be hidden per template (feature flags).
ALL_FEATURES = (
    "promotions",      # 🎁 Акции и приведи друга
    "personal_bot",    # 🤖 Персональный бот
    "roles",           # 🎨🛍 Автор/продавец
    "discounts",       # 🏷 Скидки
    "reviews",         # ⭐ Отзывы
    "partnership",     # 🤝 Предложение сотрудничества
    "ads",             # 📢 Реклама
    "visit_dates",     # 📅 Дата визита ±3 дня (places)
    "coordinates",     # 📍 Скрытые координаты (places)
    "delivery",        # 🚚 Доставка/самовывоз (restaurant/shop)
    "booking_dates",   # 🗓 Бронь по датам (hotel/transport)
    "address_time",    # 🏠 Адрес и время (cleaning/services)
)

FEATURE_LABELS = {
    "promotions": "🎁 Акции и рефералка",
    "personal_bot": "🤖 Персональный бот",
    "roles": "🎨🛍 Роли автор/продавец",
    "discounts": "🏷 Скидки",
    "reviews": "⭐ Отзывы",
    "partnership": "🤝 Сотрудничество",
    "ads": "📢 Реклама",
    "visit_dates": "📅 Дата визита ±3 дня",
    "coordinates": "📍 Скрытые координаты",
    "delivery": "🚚 Доставка/самовывоз",
    "booking_dates": "🗓 Бронь по датам",
    "address_time": "🏠 Адрес и время услуги",
}

_PLACES_CATEGORIES = [
    ("landscape", "🏞 Пейзажи"), ("viewpoint", "🔭 Смотровые точки"),
    ("river", "🌊 Речки и водопады"), ("nature", "🌿 Природа"),
    ("camping", "⛺ Кемпинги и ночёвки"), ("fishing", "🎣 Рыболовные места"),
    ("abandoned", "🏚 Заброшки"), ("city_photo", "📸 Городские фототочки"),
    ("routes", "🗺 Маршруты и гайды"), ("astro", "🌌 Звёздное небо"),
]


def _tpl(button, name, description, item_noun, product_type, payment,
         categories, card_fields, features, add_label, greeting, examples,
         default_currency="UAH"):
    return {
        "button": button, "name": name, "description": description,
        "item_noun": item_noun, "product_type": product_type,
        "payment": payment, "categories": categories,
        "card_fields": card_fields, "features": features,
        "add_label": add_label, "greeting": greeting,
        "seed_examples": examples, "default_currency": default_currency,
        "paid_field_label": card_fields[-1] if card_fields else "",
        "default_categories": [name for _slug, name in categories],
    }


BUSINESS_TEMPLATES = {
    "places": _tpl(
        "📍 Места/гид", "Места и координаты",
        "Карточки мест: превью бесплатно, координаты за Stars.",
        "место", "digital", "stars", _PLACES_CATEGORIES,
        ["Фото", "Описание превью", "Лучшее время", "Сложность дороги",
         "Статус доступа", "Координаты"],
        ["promotions", "personal_bot", "roles", "discounts", "reviews",
         "partnership", "ads", "visit_dates", "coordinates"],
        "✨➕ Добавить место",
        "Красивые места от авторов и гидов. Превью бесплатно, "
        "координаты — за Stars.",
        [("TEST: Рассвет над рекой", "river", 500)],
        default_currency="XTR"),
    "restaurant": _tpl(
        "🍽 Ресторан/кафе", "Ресторан / кафе",
        "Меню, доставка и самовывоз.",
        "блюдо", "physical", "crypto_card",
        [("rest_hot", "🍲 Горячее"), ("rest_pizza", "🍕 Пицца"),
         ("rest_sushi", "🍣 Суши"), ("rest_salads", "🥗 Салаты"),
         ("rest_desserts", "🍰 Десерты"), ("rest_drinks", "🥤 Напитки")],
        ["Фото", "Состав", "Вес/порция", "Доставка или самовывоз",
         "Время приготовления"],
        ["promotions", "discounts", "reviews", "ads", "delivery"],
        "✨➕ Добавить блюдо",
        "Наше меню: заказывайте с доставкой или самовывозом.",
        [("TEST: Борщ с пампушками", "rest_hot", 180),
         ("TEST: Пицца Маргарита", "rest_pizza", 320)]),
    "hotel": _tpl(
        "🏨 Отель/апартаменты", "Отель / апартаменты",
        "Номера и бронирование по датам.",
        "номер", "service", "crypto_card",
        [("hotel_standard", "🛏 Стандарт"), ("hotel_family", "👨‍👩‍👧 Семейные"),
         ("hotel_lux", "✨ Люкс"), ("hotel_apart", "🏠 Апартаменты")],
        ["Фото", "Вместимость", "Удобства", "Даты заезда/выезда",
         "Правила отмены"],
        ["promotions", "discounts", "reviews", "ads", "booking_dates"],
        "✨➕ Добавить номер",
        "Номера и апартаменты: выберите даты и бронируйте.",
        [("TEST: Стандартный номер", "hotel_standard", 1200)]),
    "cleaning": _tpl(
        "🧹 Клининг", "Клининг",
        "Уборка квартир, домов и офисов по адресу и времени.",
        "услуга уборки", "service", "crypto_card",
        [("clean_flat", "🏠 Квартиры"), ("clean_house", "🏡 Дома"),
         ("clean_office", "🏢 Офисы"), ("clean_deep", "✨ Генеральная"),
         ("clean_repair", "🔨 После ремонта")],
        ["Описание", "Площадь", "Адрес", "Дата и время", "Что включено"],
        ["promotions", "discounts", "reviews", "ads", "address_time"],
        "✨➕ Добавить услугу",
        "Клининг: выберите уборку, укажите адрес и удобное время.",
        [("TEST: Уборка квартиры до 50 м²", "clean_flat", 900)]),
    "shop": _tpl(
        "🛍 Магазин товаров", "Магазин товаров",
        "Физические товары с доставкой.",
        "товар", "physical", "crypto_card",
        [("shop_new", "🆕 Новинки"), ("shop_hits", "🔥 Хиты"),
         ("shop_sale", "🏷 Распродажа"), ("shop_other", "📦 Другое")],
        ["Фото", "Описание", "Наличие", "Доставка", "Возврат"],
        ["promotions", "personal_bot", "discounts", "reviews", "ads",
         "delivery"],
        "✨➕ Добавить товар",
        "Магазин: выбирайте товары, доставим быстро.",
        [("TEST: Пример товара", "shop_new", 500)]),
    "courses": _tpl(
        "🎓 Курсы/цифровые продукты", "Курсы и цифровые продукты",
        "Курсы, гайды и файлы: оплата только Stars.",
        "курс", "digital", "stars",
        [("course_video", "🎬 Видеокурсы"), ("course_guides", "📘 Гайды"),
         ("course_presets", "🎨 Пресеты"), ("course_files", "📁 Файлы")],
        ["Превью", "Программа", "Длительность", "Доступ после оплаты"],
        ["promotions", "personal_bot", "discounts", "reviews", "ads"],
        "✨➕ Добавить курс",
        "Курсы и цифровые продукты: превью бесплатно, доступ за Stars.",
        [("TEST: Пример курса", "course_video", 1000)],
        default_currency="XTR"),
    "services": _tpl(
        "💇 Услуги (салон/мастер)", "Услуги: салон / мастер",
        "Запись к мастеру: адрес и время.",
        "услуга", "service", "crypto_card",
        [("svc_hair", "💇 Волосы"), ("svc_nails", "💅 Ногти"),
         ("svc_massage", "💆 Массаж"), ("svc_other", "✨ Другое")],
        ["Описание", "Длительность", "Адрес", "Дата и время"],
        ["promotions", "discounts", "reviews", "ads", "address_time",
         "booking_dates"],
        "✨➕ Добавить услугу",
        "Услуги салона: выберите мастера и удобное время.",
        [("TEST: Стрижка", "svc_hair", 600)]),
    "transport": _tpl(
        "🚕 Транспорт/экскурсии", "Транспорт / экскурсии",
        "Поездки и экскурсии по датам.",
        "поездка", "service", "crypto_card",
        [("tr_tours", "🗺 Экскурсии"), ("tr_transfer", "🚕 Трансфер"),
         ("tr_rent", "🚗 Аренда")],
        ["Маршрут", "Дата и время", "Мест", "Точка встречи"],
        ["promotions", "discounts", "reviews", "ads", "booking_dates"],
        "✨➕ Добавить поездку",
        "Экскурсии и трансфер: выберите дату и маршрут.",
        [("TEST: Экскурсия по городу", "tr_tours", 800)]),
    "other": _tpl(
        "✍️ Другое", "Другое",
        "Универсальный магазин: всё включено, настраивайте сами.",
        "товар", "physical", "crypto_card",
        [("other_main", "📦 Основное"), ("other_services", "🧑‍🏫 Услуги"),
         ("other_digital", "🧭 Цифровые товары")],
        ["Фото", "Описание", "Цена"],
        list(ALL_FEATURES),
        "✨➕ Добавить",
        "Добро пожаловать! Выберите раздел в меню.",
        [("TEST: Пример объявления", "other_main", 500)]),
}

# Shop-template registry (multi-tenant): every business template is also a
# valid personal-shop template slug.
TEMPLATES = BUSINESS_TEMPLATES
DEFAULT_TEMPLATE = "places"


def is_valid_template(slug: str) -> bool:
    return slug in BUSINESS_TEMPLATES


def template_name(slug: str) -> str:
    return BUSINESS_TEMPLATES.get(slug, {}).get("name", slug)
