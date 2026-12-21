"""Local admin panel on http.server (stdlib only).

The admin adds countries, cities, topics/subtopics, listings and promos,
moderates listings and sees sales, withdrawals, reviews and managed bots.

Auth: HTTP Basic, user "admin", password from ADMIN_PASSWORD env.
Binds to 127.0.0.1 by default — put it behind a reverse proxy with TLS
before exposing it anywhere.
"""
from __future__ import annotations

import base64
import html
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .config import Config
from .db import Database
from .backup import export_json, import_json
from .logic import flatten_categories, validate_price
from .telegram_api import TelegramAPI, TelegramError

CSS = """
body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:1000px;padding:0 1rem;color:#222}
nav a{margin-right:1rem} table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{border:1px solid #ddd;padding:.4rem .6rem;text-align:left;vertical-align:top}
form.inline{display:inline} input,select,textarea{margin:.2rem;padding:.35rem}
fieldset{margin:1rem 0} .ok{color:green}.err{color:#b00} img{max-width:160px}
"""


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""))


class AdminApp:
    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db

    # ------------------------------------------------------------ rendering
    def page(self, title: str, body: str) -> bytes:
        nav = "".join(
            f'<a href="{href}">{label}</a>'
            for href, label in [
                ("/", "Главная"), ("/settings", "Настройки"), ("/countries", "Страны"), ("/cities", "Города"),
                ("/categories", "Темы"), ("/listings", "Объявления"),
                ("/promos", "Промокоды"), ("/sales", "Продажи и заказы"),
                ("/withdrawals", "Выводы"), ("/reviews", "Отзывы"),
                ("/shops", "Магазины"), ("/managed-bots", "Персональные боты"),
            ]
        )
        doc = (f"<!doctype html><html lang=ru><head><meta charset=utf-8>"
               f"<title>{esc(title)}</title><style>{CSS}</style></head><body>"
               f"<nav>{nav}</nav><h1>{esc(title)}</h1>{body}</body></html>")
        return doc.encode("utf-8")

    @staticmethod
    def table(headers: list[str], rows: list[list[str]]) -> str:
        head = "".join(f"<th>{esc(h)}</th>" for h in headers)
        body = "".join(
            "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
            for row in rows
        )
        return f"<table><tr>{head}</tr>{body}</table>"

    @staticmethod
    def delete_form(action: str, row_id: int) -> str:
        return (f'<form class=inline method=post action="{action}">'
                f'<input type=hidden name=id value={row_id}>'
                f'<button onclick="return confirm(\'Удалить?\')">Удалить</button></form>')

    # ---------------------------------------------------------------- pages
    def dashboard(self) -> bytes:
        counts = {}
        for label, table in [("Страны", "countries"), ("Города", "cities"),
                             ("Темы", "categories"), ("Объявления", "listings"),
                             ("На модерации", "listings WHERE status='pending'"),
                             ("Продажи", "purchases"), ("Заказы pending",
                              "orders WHERE status='pending'"),
                             ("Отзывы", "reviews"), ("Персональные боты", "managed_bots")]:
            row = self.db.one(f"SELECT COUNT(*) AS n FROM {table}")
            counts[label] = row["n"]
        body = ""
        if not self.db.get_setting("setup_done"):
            body += ('<p class=err><b>Первый запуск:</b> пройдите '
                     '<a href="/settings">мастер настройки</a> — название, логотип, '
                     'приветствие, канал, реклама, комиссия и TTL резервации. '
                     'Покупатель после этого сразу переходит к покупке.</p>')
        body += self.table(["Раздел", "Количество"],
                          [[esc(k), str(v)] for k, v in counts.items()])
        body += ("<p>Комиссия площадки: "
                 f"{self.config.commission_fixed_stars} ⭐ + "
                 f"{self.config.commission_percent}% (настраивается в .env). "
                 f"Резервация без оплаты отменяется через "
                 f"{self.config.reservation_ttl_minutes} минут.</p>")
        return self.page("Админка маркетплейса мест", body)

    SETTING_FIELDS = [
        ("marketplace_name", "Название маркетплейса", "Маркетплейс мест"),
        ("logo_url", "Картинка/логотип (URL или Telegram file_id)", ""),
        ("greeting", "Приветствие покупателю",
         "Красивые места, пейзажи и заброшки от авторов и гидов. "
         "Превью бесплатно, координаты — за Stars."),
        ("channel_url", "Ссылка на Telegram-канал", ""),
        ("showcase_channel_id", "ID канала-витрины для публикации карточек", ""),
        ("telegram_log_chat_id", "ID приватной группы-журнала (лог продаж/модерации)", ""),
        ("support_contact", "Контакт поддержки", ""),
        ("ads_contact", "Контакт по рекламе", ""),
        ("ads_text", "Текст блока рекламы", "Здесь может быть ваша реклама."),
        ("commission_fixed_stars", "Комиссия: фикс. Stars", "5"),
        ("commission_percent", "Комиссия: процент", "1"),
        ("reservation_ttl_minutes", "TTL резервации без оплаты, минут", "30"),
    ]

    def settings_page(self, message: str = "") -> bytes:
        first = not self.db.get_setting("setup_done")
        fields = ""
        for key, label, default in self.SETTING_FIELDS:
            value = self.db.get_setting(key, default)
            fields += (f'<label>{esc(label)}<br>'
                       f'<input name={key} value="{esc(value)}" size=70></label><br>')
        body = message
        if first:
            body += ("<p><b>Мастер первой настройки.</b> Заполните поля один раз — "
                     "покупатель в боте сразу увидит название, приветствие и "
                     "перейдёт к выбору страны и покупке без лишних шагов.</p>")
        body += (f'<form method=post action=/settings/save>{fields}'
                 '<button>Сохранить настройки</button></form>')
        body += """<fieldset><legend>Резервная копия</legend>
        <p><a href="/export.json">Скачать экспорт базы (JSON)</a> — его можно
        хранить где угодно, в том числе документом в приватной Telegram-группе.
        Живая база при этом остаётся в SQLite на сервере/ноутбуке.</p>
        <form method=post action=/import>
        <textarea name=data rows=6 cols=80 placeholder="Вставьте JSON экспорта для импорта (заменит все данные!)"></textarea><br>
        <button onclick="return confirm('Импорт заменит все данные. Продолжить?')">Импортировать</button>
        </form></fieldset>"""
        return self.page("Настройки маркетплейса", body)

    def countries_page(self, message: str = "") -> bytes:
        rows = [[esc(c["flag"]), esc(c["name"]), esc(c["code"]),
                 str(c["min_price_stars"]), str(c["sort_order"]),
                 "да" if c["is_active"] else "нет",
                 self.delete_form("/countries/delete", c["id"])]
                for c in self.db.countries(active_only=False)]
        body = (message + self.table(
            ["", "Страна", "Код", "Мин. цена ⭐", "Порядок", "Активна", ""], rows)
            + """<fieldset><legend>Добавить страну</legend>
            <form method=post action=/countries/add>
            <input name=name placeholder="Название" required>
            <input name=code placeholder="Код (UA)" size=6 required>
            <input name=flag placeholder="Флаг-эмодзи" size=4>
            <input name=min_price_stars type=number value=500 title="Минимум цены">
            <input name=sort_order type=number value=100 title="Порядок">
            <button>Добавить</button></form></fieldset>""")
        return self.page("Страны", body)

    def cities_page(self, message: str = "") -> bytes:
        countries = self.db.countries(active_only=False)
        options = "".join(f'<option value={c["id"]}>{esc(c["name"])}</option>'
                          for c in countries)
        rows = []
        for city in self.db.query(
                "SELECT ci.*, co.name AS country_name FROM cities ci "
                "JOIN countries co ON co.id = ci.country_id "
                "ORDER BY co.sort_order, ci.sort_order"):
            rows.append([esc(city["country_name"]), esc(city["name"]),
                         str(city["sort_order"]),
                         self.delete_form("/cities/delete", city["id"])])
        body = (message + self.table(["Страна", "Город", "Порядок", ""], rows)
                + f"""<fieldset><legend>Добавить город</legend>
                <form method=post action=/cities/add>
                <select name=country_id>{options}</select>
                <input name=name placeholder="Город" required>
                <input name=sort_order type=number value=100>
                <button>Добавить</button></form></fieldset>""")
        return self.page("Города", body)

    def categories_page(self, message: str = "") -> bytes:
        categories = self.db.categories(active_only=False)
        rows = [[("&nbsp;&nbsp;" * depth) + esc(cat["name"]), esc(cat["slug"]),
                 self.delete_form("/categories/delete", cat["id"])]
                for cat, depth in flatten_categories(categories)]
        options = '<option value="">— тема верхнего уровня —</option>' + "".join(
            f'<option value={cat["id"]}>{"— " * depth}{esc(cat["name"])}</option>'
            for cat, depth in flatten_categories(categories))
        body = (message + self.table(["Тема / подтема", "Slug", ""], rows)
                + f"""<fieldset><legend>Добавить тему или подтему</legend>
                <form method=post action=/categories/add>
                <select name=parent_id>{options}</select>
                <input name=name placeholder="Название" required>
                <input name=slug placeholder="slug (latin)" required>
                <input name=sort_order type=number value=100>
                <button>Добавить</button></form></fieldset>""")
        return self.page("Темы и подтемы", body)

    def listings_page(self, message: str = "") -> bytes:
        rows = []
        for status in ("pending", "approved", "rejected", "hidden"):
            for l in self.db.listings(status=status):
                photo = (f'<img src="{esc(l["photos"][0])}">' if l["photos"] else "")
                actions = ""
                for new_status, label in [("approved", "Одобрить"),
                                          ("rejected", "Отклонить"),
                                          ("hidden", "Скрыть")]:
                    if status != new_status:
                        actions += (f'<form class=inline method=post '
                                    f'action=/listings/status>'
                                    f'<input type=hidden name=id value={l["id"]}>'
                                    f'<input type=hidden name=status value={new_status}>'
                                    f'<button>{label}</button></form> ')
                if status == "approved":
                    actions += (f'<form class=inline method=post '
                                f'action=/listings/publish>'
                                f'<input type=hidden name=id value={l["id"]}>'
                                f'<button>В канал-витрину</button></form> ')
                actions += self.delete_form("/listings/delete", l["id"])
                rows.append([photo, f"<b>{esc(l['title'])}</b><br>{esc(l['description'])}"
                              f"<br><small>{esc(l['coordinates_text'])}</small>",
                             f"{esc(l['country_name'])}, {esc(l['city_name'] or '')}"
                             f"<br>{esc(l['district'])}<br>{esc(l['category_name'])}",
                             f"{l['price_stars']} ⭐",
                             esc(l["author_username"] or l["author_name"]),
                             esc(status), actions])
        countries = self.db.countries(active_only=False)
        cities = self.db.query("SELECT * FROM cities ORDER BY name")
        categories = self.db.categories(active_only=False)
        country_opts = "".join(f'<option value={c["id"]}>{esc(c["name"])}</option>'
                               for c in countries)
        city_opts = '<option value="">— без города —</option>' + "".join(
            f'<option value={c["id"]}>{esc(c["name"])}</option>' for c in cities)
        cat_opts = "".join(
            f'<option value={cat["id"]}>{"— " * depth}{esc(cat["name"])}</option>'
            for cat, depth in flatten_categories(categories))
        body = (message + self.table(
            ["Фото", "Объявление", "Где", "Цена", "Автор", "Статус", "Действия"], rows)
            + f"""<fieldset><legend>Добавить объявление (от имени админа)</legend>
            <form method=post action=/listings/add>
            <input name=title placeholder="Название" required size=40><br>
            <select name=country_id>{country_opts}</select>
            <select name=city_id>{city_opts}</select>
            <select name=category_id>{cat_opts}</select><br>
            <input name=district placeholder="Район">
            <input name=price_stars type=number value=500 title="Цена в Stars"><br>
            <textarea name=description placeholder="Описание превью" rows=3 cols=60></textarea><br>
            <input name=coordinates_text placeholder="Координаты (видны после оплаты)" size=60><br>
            <textarea name=full_details placeholder="Детали после оплаты" rows=2 cols=60></textarea><br>
            <input name=photo_url placeholder="URL фото-превью" size=60><br>
            <label><input type=checkbox name=approve checked> сразу одобрить</label>
            <button>Добавить</button></form></fieldset>""")
        return self.page("Объявления и модерация", body)

    def promos_page(self, message: str = "") -> bytes:
        rows = [[esc(p["code"]), f"-{p['discount_percent']}%", str(p["used_count"]),
                 str(p["max_uses"] or "∞"), esc(p["expires_at"]),
                 "да" if p["is_active"] else "нет",
                 self.delete_form("/promos/delete", p["id"])]
                for p in self.db.query("SELECT * FROM promocodes ORDER BY id DESC")]
        body = (message + self.table(
            ["Код", "Скидка", "Использовано", "Лимит", "До даты", "Активен", ""], rows)
            + """<fieldset><legend>Добавить промокод</legend>
            <form method=post action=/promos/add>
            <input name=code placeholder="CODE" required>
            <input name=discount_percent type=number value=10 min=1 max=90>
            <input name=max_uses type=number value=0 title="0 = без лимита">
            <input name=expires_at type=date>
            <button>Добавить</button></form></fieldset>""")
        return self.page("Промокоды и купоны", body)

    def sales_page(self) -> bytes:
        purchases = self.db.query(
            "SELECT p.*, l.title, bu.username AS buyer, au.username AS author "
            "FROM purchases p JOIN listings l ON l.id = p.listing_id "
            "JOIN users bu ON bu.id = p.buyer_id JOIN users au ON au.id = p.author_id "
            "ORDER BY p.id DESC LIMIT 100")
        rows = [[str(p["id"]), esc(p["title"]), esc(p["buyer"] or ""),
                 f"{p['amount_stars']} ⭐", f"{p['commission_stars']} ⭐",
                 f"{p['author_amount_stars']} ⭐", esc(p["promo_code"]),
                 esc(p["visit_date"]), esc(p["created_at"][:16])]
                for p in purchases]
        body = "<h2>Продажи</h2>" + self.table(
            ["#", "Место", "Покупатель", "Сумма", "Комиссия", "Автору", "Промо",
             "Визит", "Дата"], rows)
        orders = self.db.query(
            "SELECT o.*, l.title, u.username AS buyer FROM orders o "
            "JOIN listings l ON l.id = o.listing_id JOIN users u ON u.id = o.buyer_id "
            "ORDER BY o.id DESC LIMIT 100")
        rows = [[str(o["id"]), esc(o["title"]), esc(o["buyer"] or ""),
                 f"{o['amount_stars']} ⭐", esc(o["status"]), esc(o["expires_at"][:16]),
                 esc(o["notified_at"][:16])]
                for o in orders]
        body += "<h2>Заказы / резервации</h2>" + self.table(
            ["#", "Место", "Покупатель", "Сумма", "Статус", "Истекает",
             "Уведомлён"], rows)
        return self.page("Продажи и заказы", body)

    def withdrawals_page(self, message: str = "") -> bytes:
        requests = self.db.query(
            "SELECT w.*, u.username, u.first_name FROM withdrawal_requests w "
            "JOIN users u ON u.id = w.user_id ORDER BY w.id DESC")
        rows = []
        for w in requests:
            actions = ""
            if w["status"] == "pending":
                for status, label in [("paid", "Выплачено"), ("rejected", "Отклонить")]:
                    actions += (f'<form class=inline method=post action=/withdrawals/status>'
                                f'<input type=hidden name=id value={w["id"]}>'
                                f'<input type=hidden name=status value={status}>'
                                f'<button>{label}</button></form> ')
            rows.append([str(w["id"]), esc(w["username"] or w["first_name"]),
                         f"{w['amount_stars']} ⭐", esc(w["details"]),
                         esc(w["status"]), esc(w["created_at"][:16]), actions])
        body = message + self.table(
            ["#", "Автор", "Сумма", "Реквизиты", "Статус", "Дата", ""], rows)
        body += ("<p>Выплата делается вне Telegram вручную; здесь только учёт. "
                 "При отклонении сумма возвращается на внутренний баланс автора.</p>")
        return self.page("Заявки на вывод", body)

    def reviews_page(self) -> bytes:
        rows = [[esc(r["listing_title"]), "⭐" * r["rating"], esc(r["text"]),
                 esc(r["buyer_username"] or r["buyer_name"]), esc(r["created_at"][:10])]
                for r in self.db.reviews(limit=100)]
        return self.page("Отзывы", self.table(
            ["Место", "Оценка", "Текст", "Покупатель", "Дата"], rows))

    def shops_page(self, message: str = "") -> bytes:
        from .templates import TEMPLATES, template_name
        rows = [[esc(shop["name"]),
                 "главный маркетплейс" if shop["is_main_marketplace"] else "персональный",
                 esc(template_name(shop["template"])),
                 esc(shop["owner_username"] or shop["owner_name"]),
                 ("@" + esc(shop["bot_username"])) if shop["bot_username"] else "—",
                 str(shop["listings_count"])]
                for shop in self.db.shops()]
        body = message + self.table(
            ["Магазин", "Тип", "Шаблон", "Владелец", "Бот", "Товаров"], rows)
        template_opts = "".join(
            f'<option value={slug}>{esc(t["name"])}</option>'
            for slug, t in TEMPLATES.items())
        body += f"""<fieldset><legend>Создать магазин вручную</legend>
        <form method=post action=/shops/add>
        <input name=name placeholder="Название магазина" required>
        <select name=template>{template_opts}</select>
        <input name=description placeholder="Описание" size=40>
        <button>Создать</button></form>
        <p>Обычно магазин создаётся автоматически, когда пользователь делает
        персонального бота кнопкой «Персональный бот» в главном боте.</p></fieldset>"""
        return self.page("Магазины (multi-tenant)", body)

    def managed_bots_page(self) -> bytes:
        bots = self.db.query(
            "SELECT mb.*, u.username AS owner FROM managed_bots mb "
            "LEFT JOIN users u ON u.id = mb.owner_user_id ORDER BY mb.id DESC")
        rows = [[esc(b["username"]), esc(b["name"]), esc(b["owner"] or ""),
                 "есть (скрыт)" if b["token"] else "нет",
                 esc(b["created_at"][:16])] for b in bots]
        body = self.table(["Бот", "Название", "Владелец", "Токен", "Создан"], rows)
        body += ("<p>Токены дочерних ботов не показываются в админке и хранятся "
                 "в SQLite зашифрованными (ключ TOKEN_ENCRYPTION_KEY в .env, "
                 "см. README). Работающий персональный магазин запускается "
                 "главным ботом автоматически.</p>")
        return self.page("Персональные боты", body)

    # ---------------------------------------------------------------- posts
    def handle_post(self, path: str, form: dict) -> tuple[str, str]:
        """Returns (redirect_path, message_html)."""
        def val(name: str, default: str = "") -> str:
            return (form.get(name) or [default])[0].strip()

        def num(name: str, default: int = 0) -> int:
            try:
                return int(val(name) or default)
            except ValueError:
                return default

        db = self.db
        if path == "/settings/save":
            for key, _label, _default in self.SETTING_FIELDS:
                db.set_setting(key, val(key))
            db.set_setting("setup_done", "1")
            return "/settings", '<p class=ok>Настройки сохранены.</p>'
        if path == "/import":
            counts = import_json(db, json.loads(val("data")))
            total = sum(counts.values())
            return "/settings", f'<p class=ok>Импорт завершён: {total} строк.</p>'
        if path == "/listings/publish":
            listing = db.listing(num("id"))
            channel_id = db.get_setting("showcase_channel_id",
                                        self.config.showcase_channel_id)
            if not listing or not channel_id or not self.config.bot_token:
                return "/listings", ('<p class=err>Нужны BOT_TOKEN и ID канала-витрины '
                                     'в настройках.</p>')
            api = TelegramAPI(self.config.bot_token)
            text = (f"📍 <b>{esc(listing['title'])}</b>\n"
                    f"{esc(listing['country_name'])}, {esc(listing['city_name'] or '')}\n"
                    f"{esc(listing['description'])}\n"
                    f"💰 Координаты: {listing['price_stars']} ⭐ в боте")
            try:
                if listing["photos"]:
                    api.send_photo(int(channel_id), listing["photos"][0], text)
                else:
                    api.send_message(int(channel_id), text)
            except TelegramError as exc:
                return "/listings", f'<p class=err>Telegram: {esc(exc)}</p>'
            return "/listings", '<p class=ok>Карточка опубликована в канал-витрину.</p>'
        if path == "/shops/add":
            admin = db.upsert_user(-1, "admin", "Администратор")
            db.create_shop(owner_id=admin["id"], name=val("name"),
                           template=val("template") or "places",
                           description=val("description"))
            return "/shops", '<p class=ok>Магазин создан.</p>'
        if path == "/countries/add":
            db.execute("INSERT INTO countries (code,name,flag,min_price_stars,sort_order) "
                       "VALUES (?,?,?,?,?)",
                       (val("code").upper(), val("name"), val("flag"),
                        num("min_price_stars", 500), num("sort_order", 100)))
            return "/countries", '<p class=ok>Страна добавлена.</p>'
        if path == "/countries/delete":
            db.execute("UPDATE countries SET is_active = 0 WHERE id = ?", (num("id"),))
            return "/countries", '<p class=ok>Страна скрыта.</p>'
        if path == "/cities/add":
            db.execute("INSERT INTO cities (country_id,name,sort_order) VALUES (?,?,?)",
                       (num("country_id"), val("name"), num("sort_order", 100)))
            return "/cities", '<p class=ok>Город добавлен.</p>'
        if path == "/cities/delete":
            db.execute("UPDATE cities SET is_active = 0 WHERE id = ?", (num("id"),))
            return "/cities", '<p class=ok>Город скрыт.</p>'
        if path == "/categories/add":
            parent = num("parent_id") or None
            db.execute("INSERT INTO categories (parent_id,name,slug,sort_order) "
                       "VALUES (?,?,?,?)",
                       (parent, val("name"), val("slug").lower(), num("sort_order", 100)))
            return "/categories", '<p class=ok>Тема добавлена.</p>'
        if path == "/categories/delete":
            db.execute("UPDATE categories SET is_active = 0 WHERE id = ?", (num("id"),))
            return "/categories", '<p class=ok>Тема скрыта.</p>'
        if path == "/listings/add":
            country = db.one("SELECT * FROM countries WHERE id = ?", (num("country_id"),))
            price = num("price_stars")
            error = validate_price(price, country["min_price_stars"]) if country else "Нет страны"
            if error:
                return "/listings", f'<p class=err>{esc(error)}</p>'
            admin = db.upsert_user(-1, "admin", "Администратор")
            photos = [val("photo_url")] if val("photo_url") else []
            db.create_listing(
                author_id=admin["id"], country_id=num("country_id"),
                city_id=num("city_id") or None, category_id=num("category_id"),
                title=val("title"), district=val("district"),
                description=val("description"), price_stars=price,
                coordinates_text=val("coordinates_text"),
                full_details=val("full_details"), photo_urls=photos,
                status="approved" if val("approve") else "pending")
            return "/listings", '<p class=ok>Объявление добавлено.</p>'
        if path == "/listings/status":
            if val("status") in ("approved", "rejected", "hidden", "pending"):
                db.execute("UPDATE listings SET status = ? WHERE id = ?",
                           (val("status"), num("id")))
            return "/listings", '<p class=ok>Статус обновлён.</p>'
        if path == "/listings/delete":
            db.execute("UPDATE listings SET status = 'hidden' WHERE id = ?", (num("id"),))
            return "/listings", '<p class=ok>Объявление скрыто.</p>'
        if path == "/promos/add":
            db.execute("INSERT INTO promocodes (code,discount_percent,max_uses,expires_at) "
                       "VALUES (?,?,?,?)",
                       (val("code").upper(), num("discount_percent", 10),
                        num("max_uses"), val("expires_at")))
            return "/promos", '<p class=ok>Промокод добавлен.</p>'
        if path == "/promos/delete":
            db.execute("UPDATE promocodes SET is_active = 0 WHERE id = ?", (num("id"),))
            return "/promos", '<p class=ok>Промокод отключён.</p>'
        if path == "/withdrawals/status":
            if val("status") in ("paid", "rejected"):
                db.set_withdrawal_status(num("id"), val("status"))
            return "/withdrawals", '<p class=ok>Заявка обновлена.</p>'
        return "/", ""

    def render(self, path: str, message: str = "") -> bytes:
        pages = {
            "/": self.dashboard, "/settings": lambda: self.settings_page(message),
            "/countries": lambda: self.countries_page(message),
            "/cities": lambda: self.cities_page(message),
            "/categories": lambda: self.categories_page(message),
            "/listings": lambda: self.listings_page(message),
            "/promos": lambda: self.promos_page(message),
            "/sales": self.sales_page,
            "/withdrawals": lambda: self.withdrawals_page(message),
            "/reviews": self.reviews_page, "/shops": lambda: self.shops_page(message),
            "/managed-bots": self.managed_bots_page,
        }
        handler = pages.get(path)
        if handler is None:
            return self.page("404", "<p>Страница не найдена.</p>")
        return handler()


def make_handler(app: AdminApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet
            pass

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization", "")
            if not header.startswith("Basic "):
                return False
            try:
                decoded = base64.b64decode(header[6:]).decode("utf-8")
            except Exception:
                return False
            username, _, password = decoded.partition(":")
            return (username == "admin"
                    and secrets.compare_digest(password, app.config.admin_password))

        def _send(self, body: bytes, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _require_auth(self) -> bool:
            if self._authorized():
                return True
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="admin"')
            self.end_headers()
            self.wfile.write("Требуется пароль администратора.".encode())
            return False

        def do_GET(self):
            if not self._require_auth():
                return
            if urlparse(self.path).path == "/export.json":
                body = json.dumps(export_json(app.db), ensure_ascii=False,
                                  indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Disposition",
                                 'attachment; filename="marketplace-export.json"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._send(app.render(urlparse(self.path).path))

        def do_POST(self):
            if not self._require_auth():
                return
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            try:
                redirect, message = app.handle_post(urlparse(self.path).path, form)
            except Exception as exc:
                redirect, message = "/", f'<p class=err>Ошибка: {esc(exc)}</p>'
            self._send(app.render(redirect, message))

    return Handler


def run_admin(config: Config, db: Database) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((config.admin_host, config.admin_port),
                                 make_handler(AdminApp(config, db)))
    print(f"[admin] http://{config.admin_host}:{config.admin_port} "
          f"(login: admin, password: ADMIN_PASSWORD)")
    return server
