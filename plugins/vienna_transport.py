"""Vienna public transport helper (legal tickets only).

Calculator for the cheapest legitimate Wiener Linien / KlimaTicket
option plus renewal reminders. No ticket sales inside the bot and no
fare-evasion help: links go to the official WienMobil ticket shop and
klimaticket.at. Prices are the 2026 digital fares; always re-check
current prices at the official links before buying.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from html import escape as _esc

MANIFEST = {
    "name": "vienna_transport",
    "title": "Вена: транспорт",
    "version": "1.0",
    "description": "Калькулятор выгодного билета Wien и напоминания о "
                   "продлении Jahreskarte/KlimaTicket.",
    "hooks": ["menu", "callback", "text", "sweep", "location"],
}

PRICES_DATE = "2026"
# Digital fares 2026 (EUR). Paper/card variants where they differ.
PRICES = {
    "single": 3.00,          # 1 Fahrt WIEN, digital
    "h24": 9.70,             # 24 Stunden WIEN, digital
    "d7": 25.20,             # 7 Tage WIEN, digital
    "d31": 65.20,            # 31 Tage WIEN, digital
    "annual_digital": 461.0,   # Jahreskarte Digital, one-off
    "annual_card": 467.0,      # Jahreskarte Scheckkarte, one-off
    "annual_reduced_digital": 294.0,  # Jugend/Senior/Spezial digital
    "annual_reduced_card": 300.0,
    "klima": 1400.0,           # KlimaTicket Ö Classic
    "klima_reduced": 1050.0,   # Jugend/Senior/Spezial
}
WIENMOBIL_URL = "https://shop.wienmobil.at"
KLIMATICKET_URL = "https://www.klimaticket.at"
REMIND_DAYS = (30, 7, 1)


def eur(amount: float) -> str:
    return f"€{amount:,.2f}".replace(",", " ")


def yearly_costs(trips_per_week: float, reduced: bool = False) -> dict:
    """Estimated yearly cost of each option for a Vienna-only rider."""
    trips_year = max(0.0, float(trips_per_week)) * 52
    annual = (PRICES["annual_reduced_digital"] if reduced
              else PRICES["annual_digital"])
    return {
        "trips_year": trips_year,
        "single": trips_year * PRICES["single"],
        "d31_x12": PRICES["d31"] * 12,
        "annual": annual,
        "klima": (PRICES["klima_reduced"] if reduced
                  else PRICES["klima"]),
    }


def recommend(trips_per_week: float, reduced: bool = False) -> dict:
    """Cheapest legitimate option for regular Vienna trips.

    24h/7-day tickets are for short stays and are shown in the price
    list; for a weekly rhythm the real contest is single tickets vs
    the annual pass (31-day x12 never beats the annual pass).
    """
    costs = yearly_costs(trips_per_week, reduced)
    if costs["single"] <= costs["annual"]:
        best, name = "single", "разовые билеты (digital)"
        best_cost = costs["single"]
    else:
        best = "annual"
        name = ("Jahreskarte Jugend/Senior digital" if reduced
                else "Jahreskarte Digital")
        best_cost = costs["annual"]
    return {"best": best, "name": name, "cost": best_cost, "costs": costs,
            "breakeven_trips_per_week":
                costs["annual"] / 52 / PRICES["single"]}


def parse_date(text: str) -> date | None:
    text = (text or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def due_reminders(expiry: date, today: date, sent: set[int]) -> list[int]:
    """Reminder thresholds (30/7/1 days) due now and not yet sent.

    Catch-up friendly: if the bot was offline at exactly 30 days, the
    30-day reminder still goes out when 29..8 days remain, etc.
    """
    days_left = (expiry - today).days
    due = []
    for threshold in REMIND_DAYS:
        lower = {30: 8, 7: 2, 1: 0}[threshold]
        if lower <= days_left <= threshold and threshold not in sent:
            due.append(threshold)
    return due


# ---------------------------------------------------------------- storage
def _ensure_table(bot) -> None:
    bot.db.execute(
        "CREATE TABLE IF NOT EXISTS plugin_vienna_reminders ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "telegram_id INTEGER NOT NULL, kind TEXT NOT NULL, "
        "expiry_date TEXT NOT NULL, payment TEXT NOT NULL DEFAULT 'monthly', "
        "sent TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, "
        "UNIQUE(telegram_id, kind))")


def save_reminder(bot, telegram_id: int, kind: str, expiry: date,
                  payment: str) -> None:
    _ensure_table(bot)
    bot.db.execute(
        "INSERT INTO plugin_vienna_reminders "
        "(telegram_id, kind, expiry_date, payment, sent, created_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(telegram_id, kind) DO UPDATE SET "
        "expiry_date=excluded.expiry_date, payment=excluded.payment, "
        "sent='', created_at=excluded.created_at",
        (telegram_id, kind, expiry.isoformat(), payment, "",
         datetime.now().isoformat(timespec="seconds")))


def reminders_of(bot, telegram_id: int) -> list[dict]:
    _ensure_table(bot)
    return bot.db.query(
        "SELECT * FROM plugin_vienna_reminders WHERE telegram_id = ? "
        "ORDER BY expiry_date", (telegram_id,))


def delete_reminder(bot, telegram_id: int, kind: str) -> None:
    _ensure_table(bot)
    bot.db.execute(
        "DELETE FROM plugin_vienna_reminders "
        "WHERE telegram_id = ? AND kind = ?", (telegram_id, kind))


def sweep(bot, today: date | None = None) -> int:
    """Send due 30/7/1-day renewal reminders. Returns messages sent."""
    _ensure_table(bot)
    today = today or date.today()
    sent_count = 0
    rows = bot.db.query("SELECT * FROM plugin_vienna_reminders")
    for row in rows:
        expiry = parse_date(row["expiry_date"])
        if expiry is None:
            continue
        already = {int(x) for x in str(row["sent"]).split(",") if x.strip()}
        due = due_reminders(expiry, today, already)
        if not due:
            continue
        kind_name = ("KlimaTicket Ö" if row["kind"] == "klima"
                     else "Jahreskarte Wien")
        days_left = (expiry - today).days
        if row["payment"] == "monthly":
            renew = ("⚠️ У вас ежемесячное списание: проездной продлится "
                     "автоматически. Если продлевать не хотите — "
                     "отмените (kündigen) не позже чем за месяц до "
                     "окончания.")
        else:
            renew = ("Разовая оплата заканчивается сама — автопродления "
                     "нет, новый проездной нужно купить вручную.")
        url = KLIMATICKET_URL if row["kind"] == "klima" else WIENMOBIL_URL
        bot.send(
            row["telegram_id"],
            f"🚇 <b>{kind_name}</b> заканчивается {expiry.isoformat()} "
            f"(осталось дней: {days_left}).\n{renew}\n"
            f"Продлить/проверить: {url}",
            [[("🚇 Вена: транспорт", "plugin:vienna_transport")],
             [("🏠 Меню", "menu")]], edit=False)
        already.update(due)
        bot.db.execute(
            "UPDATE plugin_vienna_reminders SET sent = ? WHERE id = ?",
            (",".join(str(x) for x in sorted(already, reverse=True)),
             row["id"]))
        sent_count += 1
    sent_count += sweep_trips(bot)
    return sent_count



# ------------------------------------------------- trip reminder/reports
LINES = ("U1", "U2", "U3", "U4", "U6", "Tram", "Bus", "S-Bahn")
# Delay notifications are the top priority; then closed stations and
# repairs, then crowding.
REPORT_KINDS = {
    "delay": "⏰ Задержка",
    "closed": "🚫 Станция закрыта",
    "repair": "🔧 Ремонт / закрытый участок",
    "crowd": "👥 Толпа",
}
REPORT_PRIORITY = {kind: i for i, kind in enumerate(REPORT_KINDS)}
# Major Vienna stations (approx. coordinates) for geolocation route
# input: nearest station suggestion only, exact location not stored.
KNOWN_STATIONS = [
    ("Stephansplatz", "U1", 48.2082, 16.3738),
    ("Karlsplatz", "U1", 48.2003, 16.3695),
    ("Schwedenplatz", "U1", 48.2114, 16.3780),
    ("Praterstern", "U1", 48.2187, 16.3924),
    ("Kagran", "U1", 48.2436, 16.4487),
    ("Reumannplatz", "U1", 48.1747, 16.3789),
    ("Volkstheater", "U2", 48.2056, 16.3574),
    ("Museumsquartier", "U2", 48.2023, 16.3583),
    ("Stadion", "U2", 48.2112, 16.4211),
    ("Seestadt", "U2", 48.2267, 16.5026),
    ("Westbahnhof", "U3", 48.1965, 16.3375),
    ("Ottakring", "U3", 48.2112, 16.3095),
    ("Simmering", "U3", 48.1708, 16.4203),
    ("Landstraße", "U3", 48.2060, 16.3850),
    ("Hütteldorf", "U4", 48.1973, 16.2628),
    ("Schönbrunn", "U4", 48.1900, 16.3180),
    ("Heiligenstadt", "U4", 48.2497, 16.3660),
    ("Floridsdorf", "U6", 48.2573, 16.4003),
    ("Handelskai", "U6", 48.2419, 16.3877),
    ("Siebenhirten", "U6", 48.1348, 16.3060),
    ("Wien Hauptbahnhof", "S-Bahn", 48.1854, 16.3768),
]
REPORT_TTL_HOURS = 2
# Inspector-location reports are refused: this plugin helps riders keep
# a valid ticket handy, it does not help evade checks.
_BLOCKED_WORDS = ("контрол", "контролер", "контролёр", "проверк",
                  "inspector", "kontrolleur", "fahrscheinkontrolle",
                  "штраф", "зайц", "без билета", "безбілет")


def _ensure_trip_tables(bot) -> None:
    bot.db.execute(
        "CREATE TABLE IF NOT EXISTS plugin_vienna_trips ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "telegram_id INTEGER NOT NULL, line TEXT NOT NULL, "
        "station TEXT NOT NULL, remind_at TEXT NOT NULL, "
        "sent INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)")
    bot.db.execute(
        "CREATE TABLE IF NOT EXISTS plugin_vienna_routes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "telegram_id INTEGER NOT NULL, line TEXT NOT NULL, "
        "from_station TEXT NOT NULL, to_station TEXT NOT NULL, "
        "notify INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, "
        "UNIQUE(telegram_id, line, from_station, to_station))")
    bot.db.execute(
        "CREATE TABLE IF NOT EXISTS plugin_vienna_route_alerts ("
        "report_id INTEGER NOT NULL, telegram_id INTEGER NOT NULL, "
        "PRIMARY KEY(report_id, telegram_id))")
    bot.db.execute(
        "CREATE TABLE IF NOT EXISTS plugin_vienna_reports ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "telegram_id INTEGER NOT NULL, kind TEXT NOT NULL, "
        "line TEXT NOT NULL, station TEXT NOT NULL, "
        "created_at TEXT NOT NULL)")


def save_trip(bot, telegram_id: int, line: str, station: str,
              minutes: int, now: datetime | None = None) -> datetime:
    _ensure_trip_tables(bot)
    now = now or datetime.now()
    remind_at = now + timedelta(minutes=max(0, int(minutes)))
    bot.db.execute(
        "INSERT INTO plugin_vienna_trips "
        "(telegram_id, line, station, remind_at, sent, created_at) "
        "VALUES (?,?,?,?,0,?)",
        (telegram_id, line, station[:80], remind_at.isoformat(),
         now.isoformat(timespec="seconds")))
    return remind_at


def sweep_trips(bot, now: datetime | None = None) -> int:
    """Send due 'keep your ticket handy' reminders."""
    _ensure_trip_tables(bot)
    now = now or datetime.now()
    sent = 0
    rows = bot.db.query(
        "SELECT * FROM plugin_vienna_trips WHERE sent = 0 "
        "AND remind_at <= ?", (now.isoformat(),))
    for row in rows:
        renew_note = ""
        for item in reminders_of(bot, row["telegram_id"]):
            expiry = parse_date(item["expiry_date"])
            if expiry and 0 <= (expiry - now.date()).days <= 30:
                renew_note = (f"\n🔔 И не забудьте продлить проездной: "
                              f"заканчивается {expiry.isoformat()}.")
                break
        bot.send(
            row["telegram_id"],
            f"🎫 <b>Держите билет под рукой</b>\n"
            f"{_esc(row['line'])} → выход: {_esc(row['station'])}.\n"
            "Приготовьте билет или Jahreskarte/KlimaTicket и документ "
            f"с фото, если проездной именной.{renew_note}",
            [[("🚇 Вена: транспорт", "plugin:vienna_transport")],
             [("🏠 Меню", "menu")]], edit=False)
        bot.db.execute(
            "UPDATE plugin_vienna_trips SET sent = 1 WHERE id = ?",
            (row["id"],))
        sent += 1
    return sent


def add_report(bot, telegram_id: int, kind: str, line: str,
               station: str, now: datetime | None = None) -> bool:
    """Store a delay/crowd/closed-station report. False when refused
    (inspector-related text or rate limit)."""
    if kind not in REPORT_KINDS or line not in LINES:
        return False
    station = (station or "").strip()[:80]
    if not station:
        return False
    low = station.lower()
    if any(word in low for word in _BLOCKED_WORDS):
        return False
    _ensure_trip_tables(bot)
    now = now or datetime.now()
    hour_ago = (now - timedelta(hours=1)).isoformat()
    recent = bot.db.one(
        "SELECT COUNT(*) AS n FROM plugin_vienna_reports "
        "WHERE telegram_id = ? AND created_at >= ?",
        (telegram_id, hour_ago))
    if recent and recent["n"] >= 5:
        return False
    report_id = bot.db.execute(
        "INSERT INTO plugin_vienna_reports "
        "(telegram_id, kind, line, station, created_at) VALUES (?,?,?,?,?)",
        (telegram_id, kind, line, station,
         now.isoformat(timespec="seconds")))
    notify_route_subscribers(bot, report_id, telegram_id, kind, line,
                             station)
    return True


def recent_reports(bot, now: datetime | None = None) -> list[dict]:
    _ensure_trip_tables(bot)
    now = now or datetime.now()
    since = (now - timedelta(hours=REPORT_TTL_HOURS)).isoformat()
    items = bot.db.query(
        "SELECT * FROM plugin_vienna_reports WHERE created_at >= ? "
        "ORDER BY created_at DESC LIMIT 50", (since,))
    items.sort(key=lambda r: (REPORT_PRIORITY.get(r["kind"], 9),
                              ))
    return items[:20]



def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().replace("ß", "ss").split())


def station_matches(report_station: str, route_station: str) -> bool:
    a, b = _norm(report_station), _norm(route_station)
    return bool(a and b and (a in b or b in a))


def save_route(bot, telegram_id: int, line: str, from_station: str,
               to_station: str, now: datetime | None = None) -> bool:
    """Save a frequent route for delay/repair/closed notifications."""
    if line not in LINES:
        return False
    from_station = (from_station or "").strip()[:80]
    to_station = (to_station or "").strip()[:80]
    if not from_station or not to_station:
        return False
    low = f"{from_station} {to_station}".lower()
    if any(word in low for word in _BLOCKED_WORDS):
        return False
    _ensure_trip_tables(bot)
    existing = bot.db.one(
        "SELECT COUNT(*) AS n FROM plugin_vienna_routes "
        "WHERE telegram_id = ?", (telegram_id,))
    already = bot.db.one(
        "SELECT id FROM plugin_vienna_routes WHERE telegram_id = ? "
        "AND line = ? AND from_station = ? AND to_station = ?",
        (telegram_id, line, from_station, to_station))
    if not already and existing and existing["n"] >= 5:
        return False
    now = now or datetime.now()
    bot.db.execute(
        "INSERT INTO plugin_vienna_routes "
        "(telegram_id, line, from_station, to_station, notify, "
        "created_at) VALUES (?,?,?,?,1,?) "
        "ON CONFLICT(telegram_id, line, from_station, to_station) "
        "DO UPDATE SET notify = 1",
        (telegram_id, line, from_station, to_station,
         now.isoformat(timespec="seconds")))
    return True


def routes_of(bot, telegram_id: int) -> list[dict]:
    _ensure_trip_tables(bot)
    return bot.db.query(
        "SELECT * FROM plugin_vienna_routes WHERE telegram_id = ? "
        "ORDER BY id", (telegram_id,))


def delete_route(bot, telegram_id: int, route_id: int) -> None:
    _ensure_trip_tables(bot)
    bot.db.execute(
        "DELETE FROM plugin_vienna_routes WHERE id = ? "
        "AND telegram_id = ?", (route_id, telegram_id))


def toggle_route_notify(bot, telegram_id: int, route_id: int) -> None:
    _ensure_trip_tables(bot)
    bot.db.execute(
        "UPDATE plugin_vienna_routes SET notify = 1 - notify "
        "WHERE id = ? AND telegram_id = ?", (route_id, telegram_id))


def notify_route_subscribers(bot, report_id: int, author_id: int,
                             kind: str, line: str, station: str) -> int:
    """Push delay (top priority) / closed / repair / crowd reports to
    users whose saved frequent route uses this line and station."""
    _ensure_trip_tables(bot)
    sent = 0
    for route in bot.db.query(
            "SELECT * FROM plugin_vienna_routes WHERE line = ? "
            "AND notify = 1", (line,)):
        if route["telegram_id"] == author_id:
            continue
        if not (station_matches(station, route["from_station"]) or
                station_matches(station, route["to_station"])):
            continue
        seen = bot.db.one(
            "SELECT 1 AS x FROM plugin_vienna_route_alerts "
            "WHERE report_id = ? AND telegram_id = ?",
            (report_id, route["telegram_id"]))
        if seen:
            continue
        bot.db.execute(
            "INSERT OR IGNORE INTO plugin_vienna_route_alerts "
            "(report_id, telegram_id) VALUES (?,?)",
            (report_id, route["telegram_id"]))
        bot.send(
            route["telegram_id"],
            f"{REPORT_KINDS.get(kind, kind)} <b>на вашем маршруте</b>\n"
            f"{_esc(line)} · {_esc(station)}\n"
            f"Ваш маршрут: {_esc(route['from_station'])} → "
            f"{_esc(route['to_station'])}. Заложите extra время и "
            "держите билет под рукой 🎫",
            [[("⚠️ Отчёты", "plugin:vienna_transport:reports")],
             [("🏠 Меню", "menu")]], edit=False)
        sent += 1
    return sent


def parse_route_text(text: str):
    """'U1 Stephansplatz - Kagran' -> (line, from, to) or None."""
    raw = (text or "").strip()
    for sep in ("->", "→", " - ", " – ", " — "):
        if sep in raw:
            left, right = raw.split(sep, 1)
            break
    else:
        return None
    left, right = left.strip(), right.strip()
    for line in sorted(LINES, key=len, reverse=True):
        if left.lower().startswith(line.lower() + " "):
            return line, left[len(line):].strip(), right
    return None


def nearest_station(lat: float, lng: float):
    """Nearest known major station: (name, line, distance_km)."""
    import math
    best = None
    for name, line, slat, slng in KNOWN_STATIONS:
        dlat = math.radians(slat - lat)
        dlng = math.radians(slng - lng)
        a = (math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat)) *
             math.cos(math.radians(slat)) * math.sin(dlng / 2) ** 2)
        dist = 6371 * 2 * math.asin(math.sqrt(a))
        if best is None or dist < best[2]:
            best = (name, line, dist)
    return best


# ------------------------------------------------------------------- UI
def menu_rows(bot, chat_id):
    return [[("🚇 Вена: транспорт", "plugin:vienna_transport")]]


def _price_lines() -> str:
    p = PRICES
    return (
        f"Цены {PRICES_DATE} (digital; проверьте актуальные по ссылкам "
        f"ниже):\n"
        f"• Разовый: {eur(p['single'])}\n"
        f"• 24 часа: {eur(p['h24'])} · 7 дней: {eur(p['d7'])} · "
        f"31 день: {eur(p['d31'])}\n"
        f"• Jahreskarte: {eur(p['annual_digital'])} digital / "
        f"{eur(p['annual_card'])} карта\n"
        f"• Jahreskarte Jugend/Senior: "
        f"{eur(p['annual_reduced_digital'])} / "
        f"{eur(p['annual_reduced_card'])}\n"
        f"• KlimaTicket Ö (вся Австрия): {eur(p['klima'])}, "
        f"льготный {eur(p['klima_reduced'])}")


def show_home(bot, chat_id, user):
    rows = [
        [("🧮 Какой билет выгоднее?", "plugin:vienna_transport:calc")],
        [("🎫 Поездка: билет под рукой",
          "plugin:vienna_transport:trip")],
        [("⚠️ Задержки, толпа, закрытые станции",
          "plugin:vienna_transport:reports")],
        [("🔔 Мой маршрут: уведомления о задержках",
          "plugin:vienna_transport:routes")],
        [("🔔 Напоминание о продлении",
          "plugin:vienna_transport:reminders")],
        [("🎫 WienMobil (официально)", f"url:{WIENMOBIL_URL}")],
        [("🇦🇹 klimaticket.at", f"url:{KLIMATICKET_URL}")],
        bot.back_row(),
    ]
    # URL buttons are not plugin callbacks; keep them as plain links in
    # text instead so the generic keyboard builder stays simple.
    rows = [r for r in rows if not r[0][1].startswith("url:")]
    bot.send(
        chat_id,
        "🚇 <b>Вена: транспорт</b>\n"
        "Легальные билеты без переплат и напоминания о продлении.\n\n"
        f"{_price_lines()}\n\n"
        f"Купить/проверить цены: {WIENMOBIL_URL} · {KLIMATICKET_URL}\n"
        "Билеты внутри бота не продаём — только официальные ссылки.",
        rows)


def show_calc(bot, chat_id, reduced=False):
    suffix = ":r" if reduced else ""
    rows = [
        [(f"{n} поездок/нед", f"plugin:vienna_transport:trips:{n}{suffix}")
         for n in (1, 2, 4)],
        [(f"{n} поездок/нед", f"plugin:vienna_transport:trips:{n}{suffix}")
         for n in (6, 10, 14)],
        [("✍️ Другое число", f"plugin:vienna_transport:trips_custom{suffix}")],
        [("🎓 Мне положен льготный (до 26 / 65+)"
          if not reduced else "👤 Обычный тариф",
          "plugin:vienna_transport:calc" + ("" if reduced else ":r"))],
        [("🔙 Назад", "plugin:vienna_transport"), ("🏠 Меню", "menu")],
    ]
    bot.send(chat_id,
             "🧮 <b>Сколько поездок в неделю по Вене?</b>\n"
             "Одна поездка = один разовый билет с пересадками.",
             rows)


def show_result(bot, chat_id, trips: float, reduced=False):
    rec = recommend(trips, reduced)
    c = rec["costs"]
    bot.send(
        chat_id,
        f"🧮 <b>{trips:g} поездок/нед ≈ {c['trips_year']:.0f} в год</b>\n\n"
        f"✅ Выгоднее всего: <b>{rec['name']}</b> — "
        f"≈{eur(rec['cost'])}/год.\n\n"
        f"Сравнение за год:\n"
        f"• Разовые: {eur(c['single'])}\n"
        f"• 31 день × 12: {eur(c['d31_x12'])}\n"
        f"• Jahreskarte: {eur(c['annual'])}\n"
        f"• KlimaTicket Ö (если ездите по всей Австрии): "
        f"{eur(c['klima'])}\n\n"
        f"Jahreskarte окупается от "
        f"{rec['breakeven_trips_per_week']:.1f} поездок в неделю. "
        f"На короткий визит: 24ч {eur(PRICES['h24'])}, "
        f"7 дней {eur(PRICES['d7'])}.\n"
        f"Цены {PRICES_DATE}, проверить: {WIENMOBIL_URL}",
        [[("🔔 Напоминание о продлении",
           "plugin:vienna_transport:reminders")],
         [("🔙 Назад", "plugin:vienna_transport:calc"),
          ("🏠 Меню", "menu")]])


def show_reminders(bot, chat_id, user):
    items = reminders_of(bot, user["telegram_id"])
    lines = ["🔔 <b>Напоминания о продлении</b>",
             "Напомним за 30, 7 и 1 день до окончания."]
    rows = []
    for item in items:
        kind_name = ("KlimaTicket Ö" if item["kind"] == "klima"
                     else "Jahreskarte Wien")
        pay = ("ежемесячное списание" if item["payment"] == "monthly"
               else "разовая оплата")
        lines.append(f"• {kind_name} до {item['expiry_date']} ({pay})")
        rows.append([(f"🗑 Убрать {kind_name}",
                      f"plugin:vienna_transport:del:{item['kind']}")])
    if not items:
        lines.append("Пока пусто — добавьте дату окончания проездного.")
    lines.append("\n⚠️ Ежемесячное списание = автопродление: отмена не "
                 "позже чем за месяц до окончания. Разовая оплата "
                 "заканчивается сама.")
    rows += [
        [("➕ Jahreskarte Wien", "plugin:vienna_transport:add:annual")],
        [("➕ KlimaTicket Ö", "plugin:vienna_transport:add:klima")],
        [("🔙 Назад", "plugin:vienna_transport"), ("🏠 Меню", "menu")],
    ]
    bot.send(chat_id, "\n".join(lines), rows)



def _line_rows(prefix: str):
    rows = [[(line, f"plugin:vienna_transport:{prefix}:{line}")
             for line in LINES[:5]],
            [(line, f"plugin:vienna_transport:{prefix}:{line}")
             for line in LINES[5:]]]
    rows.append([("🔙 Назад", "plugin:vienna_transport"),
                 ("🏠 Меню", "menu")])
    return rows


def show_trip(bot, chat_id):
    bot.send(chat_id,
             "🎫 <b>Поездка: билет под рукой</b>\n"
             "Выберите линию, потом станцию выхода — напомним "
             "приготовить билет/Jahreskarte.\n"
             "Какая линия?",
             _line_rows("trip_line"))


def show_reports(bot, chat_id):
    items = recent_reports(bot)
    lines = ["⚠️ <b>Задержки, толпа, закрытые станции</b>",
             f"Отчёты пассажиров за последние {REPORT_TTL_HOURS} ч. "
             "Отметки контролёров здесь не публикуем — держите билет "
             "под рукой."]
    if items:
        for item in items:
            lines.append(
                f"• {REPORT_KINDS.get(item['kind'], item['kind'])} · "
                f"{_esc(item['line'])} · {_esc(item['station'])} · "
                f"{item['created_at'][11:16]}")
    else:
        lines.append("Пока тихо — отчётов нет.")
    rows = [[(label, f"plugin:vienna_transport:report:{kind}")]
            for kind, label in REPORT_KINDS.items()]
    rows.append([("🔙 Назад", "plugin:vienna_transport"),
                 ("🏠 Меню", "menu")])
    bot.send(chat_id, "\n".join(lines), rows)



def show_routes(bot, chat_id, user):
    items = routes_of(bot, user["telegram_id"])
    lines = ["🔔 <b>Мой частый маршрут</b>",
             "Уведомим о задержках (главный приоритет), закрытых "
             "станциях, ремонтах и толпе на вашем маршруте."]
    rows = []
    for item in items:
        bell = "🔔" if item["notify"] else "🔕"
        lines.append(f"• {bell} {_esc(item['line'])}: "
                     f"{_esc(item['from_station'])} → "
                     f"{_esc(item['to_station'])}")
        rows.append([
            (f"{bell} Уведомления",
             f"plugin:vienna_transport:route_toggle:{item['id']}"),
            ("🗑 Убрать",
             f"plugin:vienna_transport:route_del:{item['id']}")])
    if not items:
        lines.append("Пока пусто — добавьте маршрут ниже.")
    rows += [
        [("✍️ Текстом: U1 Stephansplatz - Kagran",
          "plugin:vienna_transport:route_add_text")],
        [("🚇 Выбрать линию и станции",
          "plugin:vienna_transport:route_add_line")],
        [("📍 От моей геолокации",
          "plugin:vienna_transport:route_add_geo")],
        [("🔙 Назад", "plugin:vienna_transport"), ("🏠 Меню", "menu")],
    ]
    bot.send(chat_id, "\n".join(lines), rows)


def _route_saved(bot, chat_id, user, line, from_station, to_station):
    if save_route(bot, user["telegram_id"], line, from_station,
                  to_station):
        bot.send(chat_id,
                 f"✅ Маршрут сохранён: {_esc(line)} "
                 f"{_esc(from_station)} → {_esc(to_station)}.\n"
                 "Уведомим о задержках, закрытых станциях и ремонтах "
                 "на нём.",
                 [[("🔔 Мои маршруты",
                    "plugin:vienna_transport:routes")],
                  [("🏠 Меню", "menu")]], edit=False)
    else:
        bot.send(chat_id,
                 "Не сохранили: проверьте линию и станции "
                 "(максимум 5 маршрутов).",
                 [[("🔔 Мои маршруты",
                    "plugin:vienna_transport:routes")],
                  [("🏠 Меню", "menu")]], edit=False)


def handle_callback(bot, chat_id, user, data):
    parts = data.split(":")
    action = parts[2] if len(parts) > 2 else ""
    if action == "":
        return show_home(bot, chat_id, user)
    if action == "calc":
        return show_calc(bot, chat_id, reduced=len(parts) > 3)
    if action == "trips":
        trips = float(parts[3])
        return show_result(bot, chat_id, trips, reduced=len(parts) > 4)
    if action == "trips_custom":
        bot.states[user["telegram_id"]] = {
            "step": "plugin:vienna_transport:trips",
            "reduced": len(parts) > 3}
        return bot.send(chat_id, "✍️ Напишите число поездок в неделю, "
                                 "например 5")
    if action == "trip":
        return show_trip(bot, chat_id)
    if action == "trip_line":
        line = parts[3] if len(parts) > 3 else ""
        if line not in LINES:
            return show_trip(bot, chat_id)
        bot.states[user["telegram_id"]] = {
            "step": "plugin:vienna_transport:trip_station", "line": line}
        return bot.send(chat_id,
                        f"🚉 {line}: на какой станции выходите?\n"
                        "Напишите название, например Stephansplatz")
    if action == "trip_when":
        # plugin:vienna_transport:trip_when:<minutes> (state has line/station)
        state = bot.states.get(user["telegram_id"]) or {}
        line, station = state.get("line"), state.get("station")
        if not line or not station:
            return show_trip(bot, chat_id)
        minutes = int(parts[3]) if len(parts) > 3 else 0
        bot.states.pop(user["telegram_id"], None)
        remind_at = save_trip(bot, user["telegram_id"], line, station,
                              minutes)
        if minutes <= 0:
            sweep_trips(bot)
            return
        return bot.send(
            chat_id,
            f"✅ Напомню в {remind_at.strftime('%H:%M')}: "
            f"{_esc(line)} → {_esc(station)}, билет под рукой.",
            [[("🚇 Вена: транспорт", "plugin:vienna_transport")],
             [("🏠 Меню", "menu")]], edit=False)
    if action == "routes":
        return show_routes(bot, chat_id, user)
    if action == "route_add_text":
        bot.states[user["telegram_id"]] = {
            "step": "plugin:vienna_transport:route_text"}
        return bot.send(
            chat_id,
            "✍️ Напишите маршрут одной строкой:\n"
            "U1 Stephansplatz - Kagran")
    if action == "route_add_line":
        return bot.send(chat_id, "🚇 Какая линия?",
                        _line_rows("route_line"))
    if action == "route_line":
        line = parts[3] if len(parts) > 3 else ""
        if line not in LINES:
            return show_routes(bot, chat_id, user)
        bot.states[user["telegram_id"]] = {
            "step": "plugin:vienna_transport:route_from", "line": line}
        return bot.send(chat_id,
                        f"🚉 {line}: станция отправления?")
    if action == "route_add_geo":
        bot.states[user["telegram_id"]] = {
            "step": "plugin:vienna_transport:route_geo"}
        if hasattr(bot, "send_location_request"):
            return bot.send_location_request(
                chat_id,
                "📍 Поделитесь локацией — определим ближайшую крупную "
                "станцию как начало маршрута. Точная локация не "
                "сохраняется.")
        return bot.send(chat_id, "📍 Поделитесь локацией кнопкой ниже.")
    if action == "route_del":
        delete_route(bot, user["telegram_id"],
                     int(parts[3]) if len(parts) > 3 else 0)
        return show_routes(bot, chat_id, user)
    if action == "route_toggle":
        toggle_route_notify(bot, user["telegram_id"],
                            int(parts[3]) if len(parts) > 3 else 0)
        return show_routes(bot, chat_id, user)
    if action == "reports":
        return show_reports(bot, chat_id)
    if action == "report":
        kind = parts[3] if len(parts) > 3 else ""
        if kind not in REPORT_KINDS:
            return show_reports(bot, chat_id)
        bot.states[user["telegram_id"]] = {
            "step": "plugin:vienna_transport:report_line", "kind": kind}
        return bot.send(
            chat_id,
            f"{REPORT_KINDS[kind]}: какая линия?",
            _line_rows("report_line"))
    if action == "report_line":
        line = parts[3] if len(parts) > 3 else ""
        state = bot.states.get(user["telegram_id"]) or {}
        if line not in LINES or state.get("kind") not in REPORT_KINDS:
            return show_reports(bot, chat_id)
        state["line"] = line
        state["step"] = "plugin:vienna_transport:report_station"
        bot.states[user["telegram_id"]] = state
        return bot.send(chat_id,
                        f"🚉 {line}: какая станция? Напишите название.")
    if action == "reminders":
        return show_reminders(bot, chat_id, user)
    if action == "add":
        kind = parts[3] if len(parts) > 3 else "annual"
        bot.states[user["telegram_id"]] = {
            "step": "plugin:vienna_transport:expiry", "kind": kind}
        kind_name = "KlimaTicket Ö" if kind == "klima" else "Jahreskarte"
        return bot.send(
            chat_id,
            f"📅 Когда заканчивается ваш {kind_name}?\n"
            "Напишите дату: 2027-03-31 или 31.03.2027")
    if action == "pay":
        # plugin:vienna_transport:pay:<kind>:<monthly|once>:<expiry>
        kind, payment, expiry_raw = parts[3], parts[4], parts[5]
        expiry = parse_date(expiry_raw)
        if expiry is None:
            return show_reminders(bot, chat_id, user)
        save_reminder(bot, user["telegram_id"], kind, expiry, payment)
        bot.send(chat_id,
                 f"✅ Напоминание сохранено: до {expiry.isoformat()}, "
                 "напомним за 30, 7 и 1 день.",
                 [[("🔔 Мои напоминания",
                    "plugin:vienna_transport:reminders")],
                  [("🏠 Меню", "menu")]], edit=False)
        return
    if action == "del":
        delete_reminder(bot, user["telegram_id"],
                        parts[3] if len(parts) > 3 else "")
        return show_reminders(bot, chat_id, user)
    return show_home(bot, chat_id, user)


def handle_text(bot, chat_id, user, text) -> bool:
    state = bot.states.get(user["telegram_id"]) or {}
    step = state.get("step") or ""
    if step == "plugin:vienna_transport:trips":
        try:
            trips = float(text.strip().replace(",", "."))
        except ValueError:
            bot.send(chat_id, "Нужно число, например 5")
            return True
        if not 0 < trips <= 200:
            bot.send(chat_id, "Число поездок в неделю: от 1 до 200.")
            return True
        reduced = bool(state.get("reduced"))
        bot.states.pop(user["telegram_id"], None)
        show_result(bot, chat_id, trips, reduced)
        return True
    if step == "plugin:vienna_transport:route_text":
        parsed = parse_route_text(text)
        if not parsed:
            bot.send(chat_id,
                     "Формат: U1 Stephansplatz - Kagran")
            return True
        bot.states.pop(user["telegram_id"], None)
        _route_saved(bot, chat_id, user, *parsed)
        return True
    if step == "plugin:vienna_transport:route_from":
        station = text.strip()[:80]
        if not station:
            bot.send(chat_id, "Напишите станцию отправления.")
            return True
        state["from_station"] = station
        state["step"] = "plugin:vienna_transport:route_to"
        bot.states[user["telegram_id"]] = state
        bot.send(chat_id, "🚉 Станция назначения?")
        return True
    if step == "plugin:vienna_transport:route_to":
        station = text.strip()[:80]
        if not station:
            bot.send(chat_id, "Напишите станцию назначения.")
            return True
        line = state.get("line") or ""
        from_station = state.get("from_station") or ""
        bot.states.pop(user["telegram_id"], None)
        _route_saved(bot, chat_id, user, line, from_station, station)
        return True
    if step == "plugin:vienna_transport:trip_station":
        station = text.strip()[:80]
        if not station:
            bot.send(chat_id, "Напишите название станции выхода.")
            return True
        state["station"] = station
        bot.states[user["telegram_id"]] = state
        bot.send(
            chat_id,
            f"🎫 {_esc(state.get('line') or '')} → {_esc(station)}. "
            "Когда напомнить держать билет под рукой?",
            [[("Сейчас", "plugin:vienna_transport:trip_when:0"),
              ("Через 10 мин", "plugin:vienna_transport:trip_when:10")],
             [("Через 30 мин", "plugin:vienna_transport:trip_when:30"),
              ("Через 60 мин", "plugin:vienna_transport:trip_when:60")],
             [("🔙 Назад", "plugin:vienna_transport:trip")]])
        return True
    if step == "plugin:vienna_transport:report_station":
        kind = state.get("kind") or ""
        line = state.get("line") or ""
        bot.states.pop(user["telegram_id"], None)
        if add_report(bot, user["telegram_id"], kind, line, text):
            bot.send(chat_id, "✅ Спасибо, отметка добавлена на "
                              f"{REPORT_TTL_HOURS} ч.",
                     [[("⚠️ Отчёты", "plugin:vienna_transport:reports")],
                      [("🏠 Меню", "menu")]], edit=False)
        else:
            bot.send(chat_id,
                     "Не добавили: здесь только задержки, толпа и "
                     "закрытые станции. Отметки контролёров не "
                     "публикуем — держите билет под рукой 🎫",
                     [[("⚠️ Отчёты", "plugin:vienna_transport:reports")],
                      [("🏠 Меню", "menu")]], edit=False)
        return True
    if step == "plugin:vienna_transport:expiry":
        expiry = parse_date(text)
        if expiry is None or expiry < date.today():
            bot.send(chat_id,
                     "Дата в будущем, формат 2027-03-31 или 31.03.2027")
            return True
        kind = state.get("kind") or "annual"
        bot.states.pop(user["telegram_id"], None)
        bot.send(
            chat_id,
            f"📅 Окончание: {expiry.isoformat()}. Как оплачивали?\n"
            "Ежемесячное списание = автопродление (отмена за месяц), "
            "разовая оплата заканчивается сама.",
            [[("💳 Ежемесячное списание (автопродление)",
               f"plugin:vienna_transport:pay:{kind}:monthly:"
               f"{expiry.isoformat()}")],
             [("💶 Разовая оплата (без автопродления)",
               f"plugin:vienna_transport:pay:{kind}:once:"
               f"{expiry.isoformat()}")],
             [("🔙 Назад", "plugin:vienna_transport:reminders")]])
        return True
    return False


def handle_location(bot, chat_id, user, location) -> bool:
    """Geolocation route input: nearest known station as route start.
    Exact coordinates are used in-memory only, never stored."""
    state = bot.states.get(user["telegram_id"]) or {}
    if state.get("step") != "plugin:vienna_transport:route_geo":
        return False
    try:
        lat = float(location.get("latitude"))
        lng = float(location.get("longitude"))
    except (TypeError, ValueError):
        bot.send(chat_id, "📍 Локация не распозналась.")
        return True
    name, line, dist = nearest_station(lat, lng)
    state["line"] = line
    state["from_station"] = name
    state["step"] = "plugin:vienna_transport:route_to"
    bot.states[user["telegram_id"]] = state
    if hasattr(bot, "send_remove_keyboard"):
        bot.send_remove_keyboard(chat_id, "📍 Локация принята.")
    bot.send(
        chat_id,
        f"📍 Ближайшая крупная станция: <b>{_esc(name)}</b> "
        f"({_esc(line)}, ≈{dist:.1f} км).\n"
        "🚉 Куда обычно едете? Напишите станцию назначения.")
    return True
