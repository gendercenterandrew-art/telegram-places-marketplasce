"""Pure business logic: commission, price floors, promos, visit-date warnings,
category tree, managed-bot links. Kept free of I/O so it is easy to test."""
from __future__ import annotations

import math
import re
from datetime import date
from urllib.parse import quote


# ---------------------------------------------------------------- commission
def commission_stars(amount_stars: int, fixed: int = 0, percent: float = 15.0) -> int:
    """Platform commission in whole Stars, rounded up, never above the amount."""
    if amount_stars <= 0:
        return 0
    fixed = max(0, int(fixed))
    percent = min(100.0, max(0.0, float(percent)))
    value = fixed + amount_stars * percent / 100.0
    return min(amount_stars, int(math.ceil(value)))


def split_payment(amount_stars: int, fixed: int = 0, percent: float = 15.0) -> tuple[int, int]:
    """Return (commission, author_amount) for a paid amount."""
    commission = commission_stars(amount_stars, fixed, percent)
    return commission, amount_stars - commission


# ------------------------------------------------------------------- pricing
def validate_price(price_stars: int, country_min_stars: int) -> str | None:
    """Return an error message, or None when the price is acceptable."""
    if price_stars <= 0:
        return "Цена должна быть больше нуля."
    if price_stars > 1_000_000:
        return "Цена слишком большая (максимум 1 000 000 ⭐)."
    if price_stars < country_min_stars:
        return (
            f"Минимальная цена для этой страны — {country_min_stars} ⭐ "
            f"(цена для покупателя). Укажите цену не ниже минимума."
        )
    return None


def apply_discount(price_stars: int, discount_percent: int) -> int:
    """Price after a promo discount; at least 1 Star, rounded to whole Stars."""
    if discount_percent <= 0:
        return price_stars
    discount_percent = min(discount_percent, 90)
    return max(1, int(round(price_stars * (100 - discount_percent) / 100.0)))


# --------------------------------------------------------------- visit dates
VISIT_WINDOW_DAYS = 3  # planned date is understood as date ± 3 days


def visit_windows_overlap(first: date, second: date, window: int = VISIT_WINDOW_DAYS) -> bool:
    """Two planned visits clash when their ±window day ranges intersect."""
    return abs((first - second).days) <= 2 * window


def visit_warning(planned: date, other_dates: list[date]) -> bool:
    """True when somebody else already plans to visit around the same dates."""
    return any(visit_windows_overlap(planned, other) for other in other_dates)


ECO_CATEGORIES = {"abandoned", "nature", "river", "landscape", "camping", "fishing"}


def eco_note(category_slug: str) -> str:
    base = (
        "🙏 Пожалуйста, берегите место: не мусорьте, ничего не ломайте и не "
        "оставляйте следов, чтобы оно осталось таким же для следующих гостей."
    )
    if category_slug in ECO_CATEGORIES:
        return base + " Заберите мусор с собой, даже если он не ваш."
    return base


# -------------------------------------------------------------- category tree
def flatten_categories(categories: list[dict]) -> list[tuple[dict, int]]:
    """Depth-first flattening of a category tree.

    ``categories`` are dicts with at least ``id`` and ``parent_id``.
    Returns ``[(category, depth), ...]`` preserving input order among siblings.
    Orphaned rows (parent missing) are treated as roots; cycles are broken by
    visiting each id once.
    """
    by_parent: dict[int | None, list[dict]] = {}
    ids = {c["id"] for c in categories}
    for cat in categories:
        parent = cat.get("parent_id")
        if parent not in ids:
            parent = None
        by_parent.setdefault(parent, []).append(cat)

    result: list[tuple[dict, int]] = []
    seen: set[int] = set()

    def walk(parent_id: int | None, depth: int) -> None:
        for cat in by_parent.get(parent_id, []):
            if cat["id"] in seen:
                continue
            seen.add(cat["id"])
            result.append((cat, depth))
            walk(cat["id"], depth + 1)

    walk(None, 0)
    # Anything left is part of a cycle; append it flat rather than losing it.
    for cat in categories:
        if cat["id"] not in seen:
            result.append((cat, 0))
    return result


def category_descendant_ids(categories: list[dict], root_id: int) -> set[int]:
    """The category itself plus all of its subcategories (transitively)."""
    children: dict[int, list[int]] = {}
    for cat in categories:
        if cat.get("parent_id") is not None:
            children.setdefault(cat["parent_id"], []).append(cat["id"])
    result: set[int] = set()
    stack = [root_id]
    while stack:
        current = stack.pop()
        if current in result:
            continue
        result.add(current)
        stack.extend(children.get(current, []))
    return result


# ------------------------------------------------------------- managed bots
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")


def is_valid_bot_username(username: str) -> bool:
    """Telegram bot usernames: 5-32 chars, start with a letter, end with 'bot'."""
    return bool(_USERNAME_RE.match(username)) and username.lower().endswith("bot")


def suggest_bot_username(display_name: str, fallback: str = "places_market_bot") -> str:
    """Turn a free-form marketplace name into a valid suggested bot username."""
    slug = re.sub(r"[^a-z0-9_]+", "_", display_name.lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)
    if not slug or not slug[0].isalpha():
        slug = "my_" + slug if slug else ""
    if not slug:
        return fallback
    if not slug.endswith("bot"):
        slug = f"{slug}_bot"
    slug = slug[:32]
    if not slug.lower().endswith("bot"):  # truncation may have cut the suffix
        slug = slug[:29] + "bot"
    return slug if is_valid_bot_username(slug) else fallback


def managed_bot_link(manager_username: str, suggested_username: str, name: str) -> str:
    """Deep link that asks Telegram to create a managed (child) bot.

    Format: https://t.me/newbot/{manager_username}/{suggested_username}?name={name}
    The manager bot must have Bot Management Mode enabled in BotFather.
    """
    manager = manager_username.lstrip("@")
    if not is_valid_bot_username(suggested_username):
        suggested_username = suggest_bot_username(suggested_username)
    return (
        f"https://t.me/newbot/{quote(manager)}/{quote(suggested_username)}"
        f"?name={quote(name)}"
    )


# --------------------------------------------------------------------- emoji
CATEGORY_EMOJI = {
    "landscape": "🏞",
    "viewpoint": "🔭",
    "river": "🌊",
    "nature": "🌲",
    "camping": "🏕",
    "fishing": "🎣",
    "abandoned": "🏚",
    "city_photo": "📸",
    "routes": "🗺",
    "astro": "🌌",
    "free": "🎁",
    "goods": "🛍",
    "rent": "🏠",
}


def category_emoji(slug: str | None) -> str:
    return CATEGORY_EMOJI.get(slug or "", "📍")


def rating_text(avg_rating: float | None, reviews_count: int) -> str:
    """'⭐ 4.8 (12 отзывов)' or a friendly placeholder when unrated."""
    if not reviews_count or not avg_rating:
        return "⭐ пока без отзывов"
    word = "отзыв" if reviews_count % 10 == 1 and reviews_count % 100 != 11 else \
        "отзыва" if reviews_count % 10 in (2, 3, 4) and reviews_count % 100 not in (12, 13, 14) else \
        "отзывов"
    return f"⭐ {avg_rating:.1f} ({reviews_count} {word})"


# ------------------------------------------------------------------ safety
def is_safe_https_url(value: str) -> bool:
    """Only plain https URLs may be handed to Telegram as photo/channel
    links (no javascript:/data:/credentialed or local-network URLs)."""
    from urllib.parse import urlparse
    try:
        parsed = urlparse((value or "").strip())
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower()
    if host in ("localhost",) or host.endswith(".local"):
        return False
    # Reject literal private/loopback IPs (SSRF via Telegram photo fetch).
    import ipaddress
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return ip.is_global


_COORD_RE = re.compile(
    r"-?\d{1,3}\.\d{4,}\s*[,; ]\s*-?\d{1,3}\.\d{4,}")


def redact_coordinates(text: str) -> str:
    """Reviews/descriptions must not leak the paid coordinates."""
    return _COORD_RE.sub("[координаты скрыты]", text or "")


def truncate(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


# ---------------------------------------------------------- withdrawal promo
PROMO_MIN_WITHDRAWAL_STARS = 100
PROMO_WITHDRAWAL_UNTIL = date(2027, 3, 1)  # акция действует до 1 марта


def effective_min_withdrawal(today: date, normal_min: int,
                             promo_min: int = PROMO_MIN_WITHDRAWAL_STARS,
                             promo_until: date = PROMO_WITHDRAWAL_UNTIL
                             ) -> tuple[int, bool]:
    """(effective minimum, promo active). Promo applies while
    today < promo_until (i.e. through 28 Feb 2027 for 'до 1 марта')."""
    if promo_min and today < promo_until and promo_min < normal_min:
        return promo_min, True
    return normal_min, False


# ------------------------------------------------------------------ instagram
_INSTAGRAM_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._]{0,28}[A-Za-z0-9_])?$")

def normalize_instagram(value: str) -> str | None:
    """Normalize an Instagram username/URL; '' clears, None = invalid.

    Default everywhere is empty ("по нулям"): sellers/platform fill it in
    only if they want it shown."""
    raw = str(value or "").strip()
    if raw in ("", "-", "нет", "очистить"):
        return ""
    raw = raw.removeprefix("https://").removeprefix("http://")
    raw = raw.removeprefix("www.")
    if raw.lower().startswith("instagram.com/"):
        raw = raw.split("/", 1)[1]
    raw = raw.split("?")[0].split("/")[0].strip().lstrip("@")
    if ".." in raw or not _INSTAGRAM_RE.fullmatch(raw):
        return None
    return raw.lower()

def instagram_url(username: str) -> str:
    username = normalize_instagram(username) or ""
    return f"https://instagram.com/{username}" if username else ""


# ------------------------------------------------------------------- socials
SOCIAL_FIELDS = ("instagram", "tiktok", "youtube", "telegram_channel", "website")
SOCIAL_LABELS = {
    "instagram": "📸 Instagram", "tiktok": "🎵 TikTok",
    "youtube": "▶️ YouTube", "telegram_channel": "📢 Telegram-канал",
    "website": "🌐 Сайт",
}
_HANDLE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,38}[A-Za-z0-9_-])?$")

def normalize_social(field: str, value: str) -> str | None:
    """Normalize a social link; '' clears (default), None = invalid.

    Stored canonical form is a username for instagram/tiktok/
    telegram_channel and a full https URL for youtube/website."""
    raw = str(value or "").strip()
    if raw in ("", "-", "нет", "очистить"):
        return ""
    if field == "instagram":
        return normalize_instagram(raw)
    low = raw.lower()
    for prefix in ("https://", "http://"):
        if low.startswith(prefix):
            raw = raw[len(prefix):]; low = raw.lower(); break
    raw = raw.removeprefix("www.") if low.startswith("www.") else raw
    low = raw.lower()
    if field == "tiktok":
        if low.startswith("tiktok.com/"):
            raw = raw.split("/", 1)[1]
        raw = raw.split("?")[0].split("/")[0].strip().lstrip("@")
        return raw.lower() if _HANDLE_RE.fullmatch(raw) and ".." not in raw else None
    if field == "telegram_channel":
        for prefix in ("t.me/", "telegram.me/"):
            if low.startswith(prefix):
                raw = raw[len(prefix):]; break
        raw = raw.split("?")[0].split("/")[0].strip().lstrip("@")
        return raw if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", raw) else None
    if field in ("youtube", "website"):
        url = raw if low.startswith(("youtube.com/", "youtu.be/")) or "." in raw.split("/")[0] else ""
        if not url:
            # Bare YouTube handle @name
            handle = raw.lstrip("@")
            if field == "youtube" and _HANDLE_RE.fullmatch(handle):
                return f"https://youtube.com/@{handle}"
            return None
        full = "https://" + url
        if field == "youtube" and not re.match(
                r"^https://(www\.)?(youtube\.com|youtu\.be)/", full, re.I):
            return None
        return full[:500] if is_safe_https_url(full) else None
    return None

def social_url(field: str, value: str) -> str:
    normalized = normalize_social(field, value or "")
    if not normalized:
        return ""
    if field == "instagram":
        return instagram_url(normalized)
    if field == "tiktok":
        return f"https://tiktok.com/@{normalized}"
    if field == "telegram_channel":
        return f"https://t.me/{normalized}"
    return normalized

def social_buttons(socials: dict) -> list[tuple[str, str]]:
    """(label, url) for filled socials only; empty defaults stay hidden."""
    buttons = []
    for field in SOCIAL_FIELDS:
        url = social_url(field, (socials or {}).get(field) or "")
        if url:
            buttons.append((SOCIAL_LABELS[field], url))
    return buttons


# ------------------------------------------------------- coordinates parsing
import re as _re
from urllib.parse import unquote as _unquote

_COORD_PAIR = _re.compile(
    r"(-?\d{1,3}(?:\.\d+)?)\s*[,; ]\s*(-?\d{1,3}(?:\.\d+)?)")


def parse_coordinates(text: str) -> tuple[float, float] | None:
    """Parse 'lat, lng' or a Google Maps link into (lat, lng).

    Handles plain pairs, google.com/maps/@lat,lng, ?q=lat,lng,
    ?query=lat,lng, /place/.../@lat,lng and !3d<lat>!4d<lng> forms.
    Short goo.gl/maps links cannot be resolved offline -> None.
    """
    raw = _unquote(str(text or "").strip())
    if not raw:
        return None
    m = _re.search(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)", raw)
    if not m:
        m = _re.search(r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)", raw)
    if not m:
        m = _re.search(r"[?&](?:q|query|ll|center)=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)", raw)
    if not m:
        m = _COORD_PAIR.search(raw)
    if not m:
        return None
    try:
        lat, lng = float(m.group(1)), float(m.group(2))
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    if lat == 0 and lng == 0:
        return None
    return lat, lng


def google_maps_url(text: str) -> str | None:
    """Admin-only link to check coordinates on Google Maps."""
    coords = parse_coordinates(text)
    if not coords:
        return None
    return f"https://www.google.com/maps?q={coords[0]},{coords[1]}"


def fill_mark(count: int) -> str:
    """Catalog fill marker: 🌱 empty / 📍 N places."""
    return "🌱 пусто" if not count else f"📍 {count} мест"


# ------------------------------------------------------------ nearby search
NEARBY_RADII_KM = (1, 5, 25, 100)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometres."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lng2 - lng1)
    a = (math.sin(dphi / 2) ** 2
         + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2)
    return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(a)))


def listing_coordinates(listing: dict) -> tuple[float, float] | None:
    """Stored lat/lng, falling back to parsing the paid coordinates text
    (older listings). Callers must never show the result to buyers."""
    lat, lng = listing.get("latitude"), listing.get("longitude")
    try:
        if lat is not None and lng is not None:
            lat, lng = float(lat), float(lng)
            if -90 <= lat <= 90 and -180 <= lng <= 180 and (lat or lng):
                return lat, lng
    except (TypeError, ValueError):
        pass
    return parse_coordinates(listing.get("coordinates_text") or "")


def format_distance(distance_km: float) -> str:
    """Approximate distance only — rounded so it cannot pinpoint a
    paid place or a seller's home."""
    if distance_km < 1:
        metres = max(100, int(round(distance_km * 10)) * 100)
        return f"≈{metres} м"
    if distance_km < 10:
        return f"≈{round(distance_km * 2) / 2:.1f} км".replace(".0", "")
    return f"≈{int(round(distance_km))} км"


def nearby_listings(listings: list[dict], lat: float, lng: float,
                    radius_km: float) -> list[dict]:
    """Approved listings within radius, nearest first.

    Returned rows are sanitised: exact coordinates and paid details are
    stripped, only the approximate distance is added."""
    result = []
    for listing in listings:
        if listing.get("taken_at"):
            continue
        coords = listing_coordinates(listing)
        if not coords:
            continue
        distance = haversine_km(lat, lng, coords[0], coords[1])
        if distance > radius_km:
            continue
        row = {k: v for k, v in listing.items()
               if k not in ("coordinates_text", "full_details",
                            "latitude", "longitude")}
        row["distance_km"] = distance
        row["distance_text"] = format_distance(distance)
        result.append(row)
    result.sort(key=lambda r: (r["distance_km"], r["id"]))
    return result


# ------------------------------------------------- free-text place resolving
PLACE_ALIASES = {
    # country code -> aliases (ru/uk/en)
    "UA": ["украина", "україна", "ukraine", "ua"],
    "AT": ["австрия", "австрія", "austria", "österreich", "at"],
    "SK": ["словакия", "словаччина", "slovakia", "slovensko", "sk"],
    "DE": ["германия", "німеччина", "germany", "deutschland", "de"],
    "ES": ["испания", "іспанія", "spain", "españa", "es"],
    "PL": ["польша", "польща", "poland", "polska", "pl"],
    "TR": ["турция", "туреччина", "turkey", "türkiye", "tr"],
    "RU": ["россия", "росія", "russia", "ru"],
    "US": ["сша", "америка", "usa", "united states", "america", "us"],
}
CITY_ALIASES = {
    "Днепр": ["днепр", "дніпро", "dnipro", "dnepr"],
    "Запорожье": ["запорожье", "запоріжжя", "zaporizhzhia", "zaporozhye"],
    "Киев": ["киев", "київ", "kyiv", "kiev"],
    "Львов": ["львов", "львів", "lviv", "lvov"],
    "Одесса": ["одесса", "одеса", "odesa", "odessa"],
    "Харьков": ["харьков", "харків", "kharkiv", "kharkov"],
    "Вена": ["вена", "відень", "vienna", "wien"],
    "Зальцбург": ["зальцбург", "salzburg"],
    "Инсбрук": ["инсбрук", "innsbruck"],
    "Братислава": ["братислава", "bratislava"],
    "Кошице": ["кошице", "košice", "kosice"],
    "Берлин": ["берлин", "berlin"],
    "Мюнхен": ["мюнхен", "munich", "münchen"],
    "Барселона": ["барселона", "barcelona"],
    "Валенсия": ["валенсия", "валенсія", "valencia"],
    "Мадрид": ["мадрид", "madrid"],
    "Варшава": ["варшава", "warsaw", "warszawa"],
    "Краков": ["краков", "krakow", "kraków", "cracow"],
    "Стамбул": ["стамбул", "istanbul"],
    "Анталья": ["анталья", "antalya"],
    "Москва": ["москва", "moscow"],
    "Санкт-Петербург": ["санкт-петербург", "питер", "saint petersburg", "st petersburg"],
    "Казань": ["казань", "kazan"],
    "Нью-Йорк": ["нью-йорк", "new york", "nyc"],
    "Лос-Анджелес": ["лос-анджелес", "los angeles", "la"],
    "Сан-Франциско": ["сан-франциско", "san francisco"],
    "Майами": ["майами", "miami"],
    "Чикаго": ["чикаго", "chicago"],
    "Сиэтл": ["сиэтл", "seattle"],
    "Хьюстон": ["хьюстон", "houston"],
    "Денвер": ["денвер", "denver"],
    "Лас-Вегас": ["лас-вегас", "las vegas"],
    "Гонолулу": ["гонолулу", "honolulu"],
}
STATE_ALIASES = {
    "Калифорния": ["калифорния", "california", "ca"],
    "Флорида": ["флорида", "florida", "fl"],
    "Техас": ["техас", "texas", "tx"],
    "Нью-Йорк": ["нью-йорк штат", "new york state", "ny"],
    "Вашингтон": ["вашингтон", "washington", "wa"],
    "Гавайи": ["гавайи", "hawaii", "hi"],
    "Невада": ["невада", "nevada", "nv"],
    "Колорадо": ["колорадо", "colorado", "co"],
    "Иллинойс": ["иллинойс", "illinois", "il"],
    "Аризона": ["аризона", "arizona", "az"],
}

# Slovak/German/Ukrainian/English variants (Wien/Vena/Vidень etc.)
for _city, _aliases in {
    "Киев": ["kyjev"], "Львов": ["lemberg"], "Харьков": ["charkov"],
    "Вена": ["viedeň", "beč"], "Братислава": ["pressburg"],
    "Кошице": ["kassa"], "Мюнхен": ["mníchov"],
    "Берлин": ["berlín"], "Варшава": ["varšava", "warschau"],
    "Краков": ["krakov", "krakau"], "Зальцбург": ["solnohrad"],
    "Днепр": ["dnieper"], "Одесса": ["odessa"],
}.items():
    CITY_ALIASES.setdefault(_city, []).extend(_aliases)
for _code, _aliases in {
    "UA": ["ukrajina"], "AT": ["rakusko", "österreich"],
    "SK": ["slovensko"], "DE": ["nemecko", "deutschland"],
    "ES": ["spanielsko", "españa"], "PL": ["polsko", "polska"],
    "TR": ["turecko", "türkiye"], "US": ["amerika", "spojene staty"],
}.items():
    PLACE_ALIASES.setdefault(_code, []).extend(_aliases)


def normalize_place_text(text: str) -> str:
    import unicodedata
    text = str(text or "").lower().replace("ё", "е")
    # Strip diacritics: Košice->kosice, München->munchen, Київ stays.
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(ch))
    text = _re.sub(r"[^0-9a-zа-яіїєґäöüßáéíóúñçğış\s-]", " ", text)
    return _re.sub(r"\s+", " ", text).strip()


def _alias_match(query: str, name: str, aliases: list[str]) -> bool:
    candidates = [normalize_place_text(name)] + [normalize_place_text(a)
                                                 for a in aliases]
    return any(c and (c == query or c in query.split(" ")
                      or query in c) for c in candidates) if query else False


def resolve_place(db, text: str) -> list[dict]:
    """Dating-bot style: 'Валенсия', 'Dnipro Ukraine', 'Братислава' ->
    [{country, region, city}] candidates from the seed dictionary with
    ru/uk/en aliases. Empty = not recognised, >1 = ambiguous."""
    query = normalize_place_text(text)
    if len(query) < 2:
        return []
    countries = db.countries()
    country_hint = None
    for country in countries:
        if _alias_match(query, country["name"],
                        PLACE_ALIASES.get(country["code"], [])):
            # Prefer exact/long alias hits over 2-letter codes in words.
            country_hint = country
    results = []
    for country in countries:
        if country_hint and country["id"] != country_hint["id"]:
            continue
        for city in db.cities(country["id"]):
            if _alias_match(query, city["name"],
                            CITY_ALIASES.get(city["name"], [])):
                region = None
                if city.get("region_id"):
                    region = db.one("SELECT * FROM regions WHERE id = ?",
                                    (city["region_id"],))
                results.append({"country": country, "region": region,
                                "city": city})
    if results:
        return results
    # Region/state or country only.
    for country in countries:
        if country_hint and country["id"] != country_hint["id"]:
            continue
        for region in db.regions(country["id"]):
            plain = _re.sub(r"^\S+\s+", "", region["name"]) \
                if country["code"] == "US" else region["name"]
            if _alias_match(query, plain, STATE_ALIASES.get(plain, [])):
                results.append({"country": country, "region": region,
                                "city": None})
    if results:
        return results
    if country_hint:
        return [{"country": country_hint, "region": None, "city": None}]
    return []
