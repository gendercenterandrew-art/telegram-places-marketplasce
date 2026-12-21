"""Local admin panel on http.server (stdlib only).

The admin adds countries, cities, topics/subtopics, listings and promos,
moderates listings and sees sales, withdrawals, reviews and managed bots.

Auth: HTTP Basic, user "admin", password from ADMIN_PASSWORD env.
Binds to 127.0.0.1 by default — put it behind a reverse proxy with TLS
before exposing it anywhere.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .config import Config
from .db import Database
from .backup import export_json, import_json
from . import promos as promo_engine
from .payments import CryptoPayProvider
from .setup_wizard import (HIDE_WARNING, apply_template, current_template,
                           feature_enabled, save_choice, sells_physical,
                           set_feature)
from .templates import ALL_FEATURES, BUSINESS_TEMPLATES, FEATURE_LABELS
from .logic import (flatten_categories, google_maps_url, is_safe_https_url, normalize_instagram,
                    normalize_social,
                    validate_price)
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
        self._csrf_secret = secrets.token_bytes(32)
        self._login_failures: dict[str, deque] = defaultdict(deque)

    def csrf_token(self) -> str:
        return hmac.new(self._csrf_secret, b"admin-csrf",
                        hashlib.sha256).hexdigest()

    def csrf_ok(self, form: dict) -> bool:
        token = (form.get("csrf") or [""])[0]
        return secrets.compare_digest(token, self.csrf_token())

    def login_rate_limited(self, ip: str) -> bool:
        now = time.monotonic()
        hits = self._login_failures[ip]
        while hits and hits[0] <= now - 300:
            hits.popleft()
        return len(hits) >= 10

    def note_login_failure(self, ip: str):
        self._login_failures[ip].append(time.monotonic())

    # ------------------------------------------------------------ rendering
    def page(self, title: str, body: str) -> bytes:
        nav = "".join(
            f'<a href="{href}">{label}</a>'
            for href, label in [
                ("/", "Главная"), ("/settings", "Настройки"), ("/countries", "Страны"), ("/regions", "Области"), ("/cities", "Города"),
                ("/categories", "Темы"), ("/listings", "Объявления"),
                ("/promos", "Промокоды"), ("/campaigns", "🎁 Акции и скидки"), ("/sales", "Продажи и заказы"),
                ("/withdrawals", "Выводы"), ("/reviews", "Отзывы"),
                ("/shops", "Магазины"), ("/managed-bots", "Персональные боты"),
                ("/partnerships", "🤝 Сотрудничество"),
                ("/support", "🆘 Поддержка"), ("/escrow", "🔒 Эскроу"),
                ("/verification", "✅ Верификация"),
                ("/reports", "⚠️ Жалобы"),
            ]
        )
        body = re.sub(
            r"(<form[^>]*method=post[^>]*>)",
            r"\1" + f'<input type=hidden name=csrf value={self.csrf_token()}>',
            body)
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
        ("commission_fixed_stars", "Комиссия: фикс. Stars", "0"),
        ("commission_percent", "Комиссия: процент", "15"),
        ("reservation_ttl_minutes", "TTL резервации без оплаты, минут", "30"),
        ("platform_instagram", "Instagram площадки (username, пусто = не показывать)", ""),
        ("expedited_moderation_price_stars",
         "🚨 Ускоренная модерация: цена, Stars (необязательная опция)", "100"),
        ("expedited_moderation_enabled",
         "🚨 Ускоренная модерация включена (1/0)", "1"),
        ("platform_tiktok", "TikTok площадки (username, пусто = не показывать)", ""),
        ("platform_youtube", "YouTube площадки (ссылка/@handle, пусто = скрыто)", ""),
        ("platform_telegram_channel", "Telegram-канал площадки (username, пусто = скрыто)", ""),
        ("platform_website", "Сайт площадки (https, пусто = скрыто)", ""),
        ("main_country_codes",
         "🌍 Главные страны меню по порядку (коды через запятую, напр. UA,AT,SK,DE; ALL = все)",
         "UA,AT,SK,DE"),
        ("affiliate_enabled", "⭐ Telegram Affiliate Program включена владельцем (1/0)", "0"),
        ("affiliate_percent", "⭐ Affiliate: комиссия, % (0 = выключено; потом только повышать!)", "0"),
        ("affiliate_duration_months", "⭐ Affiliate: срок, месяцев (0 = не задан)", "0"),
        ("escrow_release_hours",
         "🔒 Эскроу: часы после подтверждения до освобождения (0 = сразу)", "24"),
        ("escrow_auto_confirm_hours",
         "🔒 Эскроу: авто-освобождение, если покупатель молчит после передачи, часов (0 = выкл)", "72"),
        ("verification_price_stars",
         "✅ Верификация продавца: полная цена, Stars", "50000"),
        ("verification_free_until",
         "✅ Верификация бесплатно до даты (YYYY-MM-DD, Киев)", "2027-01-01"),
        ("verification_discount70_until",
         "✅ Верификация −70% до даты", "2027-02-01"),
        ("verification_discount10_until",
         "✅ Верификация −10% до даты", "2027-03-01"),
        ("promotion_price_stars",
         "💎 Продвижение объявления в топ: цена, Stars", "500"),
        ("promotion_days", "💎 Продвижение в топ: дней", "7"),
        ("plugins_enabled",
         "🧩 Включённые плагины (имена через запятую; по умолчанию "
         "vienna_transport для шаблона мест с Австрией, пусто = выключить)",
         "vienna_transport"),
        ("moderation_ai_enabled",
         "🤖 AI-модерация владельца включена (1/0; нужен плагин с хуком moderation; нелегальное сейчас ловит ручная модерация и жалобы)", "0"),
    ]

    def notify_user(self, telegram_id, text: str) -> bool:
        if not telegram_id or int(telegram_id) <= 0:
            return False
        if not (self.config.bot_token or self.config.telegram_connector):
            return False
        try:
            TelegramAPI(self.config.bot_token,
                        connector=self.config.telegram_connector).send_message(
                            int(telegram_id), text)
            return True
        except (TelegramError, ValueError):
            return False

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
        tpl_slug = current_template(self.db)
        tpl_options = "".join(
            f'<option value={s}{" selected" if s == tpl_slug else ""}>'
            f'{esc(t["button"])} — {esc(t["description"])}</option>'
            for s, t in BUSINESS_TEMPLATES.items())
        feature_boxes = "".join(
            f'<label><input type=checkbox name=feature_{f} value=1'
            f'{" checked" if feature_enabled(self.db, f) else ""}> '
            f'{esc(FEATURE_LABELS[f])}</label><br>' for f in ALL_FEATURES)
        body += f"""<fieldset><legend>🧩 Шаблон бизнеса и разделы (настройки босса)</legend>
        <p>Сейчас: <b>{esc(BUSINESS_TEMPLATES[tpl_slug]['button'])}</b>.
        Применение шаблона включает его категории/оплату/тексты и скрывает
        лишние разделы (feature flags; код не удаляется).</p>
        <p class=err>{esc(HIDE_WARNING)}</p>
        <form method=post action=/settings/template>
        <select name=template>{tpl_options}</select>
        <label><input type=checkbox name=confirm value=1 required>
        Понимаю: остальные разделы будут скрыты</label>
        <button>Применить шаблон</button></form>
        <form method=post action=/settings/features>
        <p>Разделы вручную (вернуть скрытое):</p>{feature_boxes}
        <button>Сохранить разделы</button></form></fieldset>"""
        physical = sells_physical(self.db)
        body += f"""<fieldset><legend>Тип товаров и оплата (мастер настройки)</legend>
        <p>Сейчас: <b>{'физические товары / реальные услуги разрешены' if physical else 'только цифровые товары'}</b>.</p>
        <p>Цифровые товары внутри Telegram-бота по правилам Telegram
        оплачиваются <b>только Telegram Stars</b>; оплата картой/криптой за
        цифровые карточки может привести к блокировке бота, поэтому она
        принудительно выключена для цифровых товаров при любых настройках.</p>
        <p>Если вы продаёте физические товары или реальные услуги, можно
        подключить Bitcoin/крипту через CryptoBot Crypto Pay (BTC, USDT,
        TON) только для таких объявлений. Токен: @CryptoBot → Crypto Pay →
        Create App, затем CRYPTO_PAY_TOKEN в .env (не в чат, не в git).
        Статус токена: {'настроен' if self.config.crypto_pay_token else 'не настроен'}.</p>
        <form method=post action=/settings/goods>
        <label><input type=radio name=physical value=no{' checked' if not physical else ''}>
        Нет, только цифровые товары (Stars)</label><br>
        <label><input type=radio name=physical value=yes{' checked' if physical else ''}>
        Да, есть физические товары / реальные услуги (можно Crypto Pay)</label><br>
        <label><input type=checkbox name=confirm value=1 required>
        Понимаю: цифровые карточки всё равно только за Stars</label><br>
        <button>Сохранить тип товаров</button></form></fieldset>"""
        body += """<fieldset><legend>⭐ Telegram Stars Affiliate Program</legend>
        <p>Официальная партнёрская программа Telegram для mini app/ботов.
        Включение — <b>только вручную владельцем</b>: профиль бота/mini app в
        Telegram → Affiliate Program → задать комиссию и срок. В Bot API
        метода создания программы нет. Пользователи присоединяются в
        Settings → My Stars и получают уникальную ссылку; комиссии Stars
        начисляет сам Telegram автоматически.</p>
        <p>⚠️ Комиссию и срок потом можно <b>только повышать</b>. По умолчанию
        здесь 0/выключено, пока владелец не задаст значения выше и не включит
        программу в профиле бота.</p></fieldset>"""
        body += """<fieldset><legend>Резервная копия и план переезда</legend>
        <p>Автоматический бэкап: ежедневно в папку <code>backups/</code>
        (ротация 14 файлов). Экспорт включает пользователей, объявления,
        заказы, балансы (ledger), отзывы, акции и настройки.</p>
        <p><a href="/export.json">Скачать экспорт базы (JSON)</a> — его можно
        хранить где угодно, в том числе документом в приватной Telegram-группе.
        Живая база при этом остаётся в SQLite на сервере/ноутбуке.</p>
        <p>⚠️ Фото объявлений хранятся как Telegram file_id и могут не
        пережить смену бота. Опционально скачайте файлы фото в бэкап
        (нужен прямой BOT_TOKEN в .env):</p>
        <form method=post action=/backup/photos>
        <button>Скачать фото в backups/photos</button></form>
        <form method=post action=/import>
        <textarea name=data rows=6 cols=80 placeholder="Вставьте JSON экспорта для импорта (заменит все данные!)"></textarea><br>
        <button onclick="return confirm('Импорт заменит все данные. Продолжить?')">Импортировать</button>
        </form>
        <h3>🚚 План переезда на нового бота</h3>
        <ol>
        <li>Создайте нового бота в @BotFather (Bot Management Mode — если
        используете персональные магазины).</li>
        <li>Вставьте новый токен в <code>.env</code> как BOT_TOKEN
        (TOKEN_ENCRYPTION_KEY и ADMIN_PASSWORD оставьте прежние).</li>
        <li>Импортируйте бэкап: формой выше или
        <code>python3 -m app.migrate backup.json marketplace.db</code>.</li>
        <li>Запустите <code>python3 -m app.main both</code> — все данные
        на месте. Токены персональных ботов в бэкап не попадают:
        владельцы пересоздадут/перепривяжут магазины.</li>
        <li>Сообщите пользователям о новом боте рассылкой ниже (через
        старого бота, пока он работает) или постом в канале.</li>
        </ol>
        <form method=post action=/migrate/broadcast>
        <input name=new_bot placeholder="@new_bot_username" size=40>
        <button onclick="return confirm('Разослать всем пользователям?')">📣 Рассылка о новом боте</button>
        </form></fieldset>"""
        return self.page("Настройки маркетплейса", body)

    def countries_page(self, message: str = "") -> bytes:
        main_codes = [x.strip().upper() for x in
                      self.db.get_setting("main_country_codes",
                                          "UA,AT,SK,DE").split(",")]
        rows = []
        for c in self.db.countries(active_only=False):
            icon = esc(c["flag"] or "📍")
            rows.append([icon, esc(c["name"]), esc(c["code"]),
                         str(c["min_price_stars"]),
                         f'<form class=inline method=post action=/countries/update>'
                         f'<input type=hidden name=id value={c["id"]}>'
                         f'<input name=sort_order type=number value={c["sort_order"]} size=4>'
                         f'<label><input type=checkbox name=main value=1'
                         f'{" checked" if c["code"] in main_codes else ""}> главная</label>'
                         f'<button>Сохранить</button></form>',
                         "да" if c["is_active"] else "нет",
                         self.delete_form("/countries/delete", c["id"])])
        body = (message + self.table(
            ["", "Страна", "Код", "Мин. цена ⭐", "Порядок / главная в меню", "Активна", ""], rows)
            + "<p>Главные страны показываются в главном меню бота в порядке "
              "списка кодов (Настройки → main_country_codes), остальные — в "
              "«🌍 Другие страны». Вместо флагов — нейтральные инклюзивные "
              "иконки (🌻🏔️🏰🌲☀️🌾🌙🌍), иконку каждой страны можно "
              "поменять здесь.</p>"
            + """<fieldset><legend>Добавить страну</legend>
            <form method=post action=/countries/add>
            <input name=name placeholder="Название" required>
            <input name=code placeholder="Код (UA)" size=6 required>
            <input name=flag placeholder="Флаг-эмодзи" size=4>
            <input name=min_price_stars type=number value=500 title="Минимум цены">
            <input name=sort_order type=number value=100 title="Порядок">
            <button>Добавить</button></form></fieldset>""")
        return self.page("Страны", body)

    def regions_page(self, message: str = "") -> bytes:
        countries = self.db.countries(active_only=False)
        options = "".join(f'<option value={c["id"]}>{esc(c["name"])}</option>'
                          for c in countries)
        rows = []
        for r in self.db.query(
                "SELECT rg.*, co.name AS country_name FROM regions rg "
                "JOIN countries co ON co.id = rg.country_id "
                "ORDER BY co.sort_order, rg.sort_order, rg.name"):
            n = self.db.approved_count("region_id", r["id"])
            rows.append([esc(r["country_name"]), esc(r["name"]),
                         f"📍 {n} мест" if n else "🌱 пусто",
                         "да" if r["is_active"] else "нет",
                         self.delete_form("/regions/delete", r["id"])])
        body = (message + self.table(
            ["Страна", "Область / регион", "Заполненность", "Активна", ""], rows)
            + f"""<fieldset><legend>Добавить область</legend>
            <form method=post action=/regions/add>
            <select name=country_id>{options}</select>
            <input name=name placeholder="Днепропетровская" required>
            <input name=sort_order type=number value=100>
            <button>Добавить</button></form></fieldset>""")
        return self.page("Области и регионы", body)

    def cities_page(self, message: str = "") -> bytes:
        countries = self.db.countries(active_only=False)
        options = "".join(f'<option value={c["id"]}>{esc(c["name"])}</option>'
                          for c in countries)
        rows = []
        for city in self.db.query(
                "SELECT ci.*, co.name AS country_name, rg.name AS region_name "
                "FROM cities ci JOIN countries co ON co.id = ci.country_id "
                "LEFT JOIN regions rg ON rg.id = ci.region_id "
                "ORDER BY co.sort_order, ci.sort_order"):
            rows.append([esc(city["country_name"]),
                         esc(city.get("region_name") or "—"), esc(city["name"]),
                         str(city["sort_order"]),
                         self.delete_form("/cities/delete", city["id"])])
        body = (message + self.table(["Страна", "Область", "Город/село", "Порядок", ""], rows)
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
        categories_all = self.db.categories(active_only=False)
        for status in ("pending", "approved", "rejected", "hidden", "blocked"):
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
                type_opts = "".join(
                    f'<option value={t}{" selected" if l.get("product_type", "digital") == t else ""}>{t}</option>'
                    for t in ("digital", "physical", "service"))
                cat_opts_m = "".join(
                    f'<option value={cat["id"]}{" selected" if cat["id"] == l["category_id"] else ""}>'
                    f'{"— " * depth}{esc(cat["name"])}</option>'
                    for cat, depth in flatten_categories(categories_all))
                actions += (
                    f'<form method=post action=/listings/moderate>'
                    f'<input type=hidden name=id value={l["id"]}>'
                    f'<select name=product_type>{type_opts}</select>'
                    f'<select name=category_id>{cat_opts_m}</select>'
                    f'<select name=status>'
                    + "".join(f'<option value={st}{" selected" if status == st else ""}>{st}</option>'
                              for st in ("pending", "approved", "rejected", "hidden", "blocked"))
                    + f'</select><input name=reason placeholder="Причина (увидит продавец)" size=28>'
                    f'<button>Применить / переместить</button></form>'
                    f'<form class=inline method=post action=/sellers/block>'
                    f'<input type=hidden name=user_id value={l["author_id"]}>'
                    f'<input name=reason placeholder="Причина блокировки продавца" size=24>'
                    f'<button>⛔ Заблокировать продавца</button></form> '
                    f'<form class=inline method=post action=/sellers/unblock>'
                    f'<input type=hidden name=user_id value={l["author_id"]}>'
                    f'<button>Разблокировать продавца</button></form>')
                maps = google_maps_url(l.get("coordinates_text") or "")
                verified = ("✅ <b>Верифицировано</b>"
                            + (f" ({esc(str(l.get('verified_at') or '')[:10])})"
                               if l.get("verified_at") else "")
                            if l.get("is_verified")
                            else "⏳ Не верифицировано")
                verify_form = (
                    f'<form class=inline method=post action=/listings/verify>'
                    f'<input type=hidden name=id value={l["id"]}>'
                    f'<input type=hidden name=verified value={0 if l.get("is_verified") else 1}>'
                    f'<button>{"Снять верификацию" if l.get("is_verified") else "✅ Верифицировать"}</button></form> ')
                if maps:
                    verify_form += (f'<a href="{esc(maps)}" target=_blank '
                                    f'rel="noopener noreferrer">🗺 Проверить в '
                                    f'Google Maps</a> ')
                expedited = ("🚨 <b>Оплачена ускоренная модерация</b> "
                             f"({l.get('expedited_paid_stars') or 0} ⭐)<br>"
                             if l.get("expedited_at") else "")
                rows.append([photo, expedited + verified + "<br>" + verify_form
                              + f"<br><b>{esc(l['title'])}</b><br>{esc(l['description'])}"
                              f"<br><small>{esc(l['coordinates_text'])}</small>"
                              + (f"<br><small>Причина модерации: {esc(l['moderation_reason'])}</small>"
                                 if l.get("moderation_reason") else ""),
                             f"{esc(l['country_name'])}"
                             + (f", {esc(l['region_name'])} обл." if l.get("region_name") else "")
                             + f", {esc(l['city_name'] or l.get('locality_name') or '')}"
                             f"<br>{esc(l['district'])}<br>{esc(l['category_name'])}"
                             f"<br>тип: {esc(l.get('product_type') or 'digital')}",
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
        body = (message + "<p>🕵 Очередь модерации: сначала 🚨 оплаченная "
                "ускоренная, затем обычная по времени. Физические товары и "
                "услуги публикуются только после модерации. Несоответствие "
                "типа можно исправить перемещением в другой тип/категорию "
                "или заблокировать объявление/продавца с причиной — продавец "
                "получит уведомление в боте.</p>" + self.table(
            ["Фото", "Объявление", "Где", "Цена", "Автор", "Статус", "Действия"], rows)
            + f"""<fieldset><legend>Добавить объявление (от имени админа)</legend>
            <form method=post action=/listings/add>
            <input name=title placeholder="Название" required size=40><br>
            <select name=country_id>{country_opts}</select>
            <select name=city_id>{city_opts}</select>
            <select name=category_id>{cat_opts}</select><br>
            <input name=district placeholder="Район">
            <input name=price_stars type=number value=500 title="Цена в Stars">
            <select name=product_type>
            <option value=digital>цифровой товар (только Stars)</option>
            <option value=physical>физический товар (можно крипту)</option>
            <option value=service>реальная услуга (можно крипту)</option></select>
            <input name=price_amount placeholder="Цена физ. товара, напр. 10.00" size=12>
            <input name=price_currency value=USD size=4 title="Валюта цены физ. товара"><br>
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

    def campaigns_page(self, message: str = "") -> bytes:
        """Promo campaigns: full history (expired stay), editable
        dates/params, awards ledger and suspicious-referral review."""
        promo_engine.ensure_campaigns(self.db, self.config)
        from datetime import datetime
        zone = promo_engine.tz(self.config)
        now = datetime.now(zone)
        body = message
        rows = []
        for c in self.db.query("SELECT * FROM campaigns ORDER BY id"):
            active = promo_engine.campaign_is_active(c, now, zone)
            totals = self.db.one(
                "SELECT COALESCE(SUM(amount_stars),0) AS total, COUNT(*) AS n "
                "FROM campaign_awards WHERE campaign_id = ? "
                "AND status = 'credited'", (c["id"],)) or {}
            edit = (
                f'<form method=post action=/campaigns/save>'
                f'<input type=hidden name=id value={c["id"]}>'
                f'<input name=title value="{esc(c["title"])}" size=28><br>'
                f'<textarea name=description rows=3 cols=40>{esc(c["description"])}</textarea><br>'
                f'с <input name=starts_at value="{esc(c["starts_at"])}" size=24> '
                f'до <input name=ends_at value="{esc(c["ends_at"])}" size=24><br>'
                f'<textarea name=params_json rows=4 cols=40>{esc(c["params_json"])}</textarea><br>'
                f'<label><input type=checkbox name=is_active value=1'
                f'{" checked" if c["is_active"] else ""}> включена</label> '
                + (f'<label>скидку финансирует: <select name=funded_by>'
                   f'<option value=platform{" selected" if promo_engine.campaign_params(c).get("funded_by") != "author" else ""}>платформа (автор 85% полной цены)</option>'
                   f'<option value=author{" selected" if promo_engine.campaign_params(c).get("funded_by") == "author" else ""}>автор (85% цены со скидкой)</option>'
                   f'</select></label> '
                   if c["slug"] == promo_engine.SLUG_PURCHASE_DISCOUNT else "")
                + f'<button>Сохранить</button></form>')
            rows.append([esc(c["slug"]),
                         "🟢 активна" if active else "⚪ не активна/истекла",
                         f"{esc(c['starts_at'][:16])} → {esc(c['ends_at'][:16])}",
                         f"{totals.get('n', 0)} начисл., {totals.get('total', 0)} ⭐",
                         edit])
        body += "<h2>Кампании (история сохраняется, истёкшие скрываются из бота)</h2>"
        body += self.table(["Slug", "Статус", "Период (Europe/Kyiv)",
                            "Выплачено бонусами", "Редактировать"], rows)
        awards = self.db.query(
            "SELECT a.*, c.slug, u.username, u.first_name FROM campaign_awards a "
            "JOIN campaigns c ON c.id = a.campaign_id "
            "JOIN users u ON u.id = a.user_id ORDER BY a.id DESC LIMIT 100")
        rows = []
        for a in awards:
            action = ""
            if a["status"] == "pending_review":
                action = (
                    f'<form class=inline method=post action=/campaigns/award>'
                    f'<input type=hidden name=id value={a["id"]}>'
                    f'<button name=decision value=approve>Подтвердить</button>'
                    f'<button name=decision value=reject>Отклонить</button></form>')
            rows.append([str(a["id"]), esc(a["slug"]),
                         esc(a["username"] or a["first_name"]),
                         esc(a["award_type"]), f"{a['amount_stars']} ⭐",
                         esc(a["status"]), esc(a["reason"]),
                         esc(a["created_at"][:16]), action])
        body += "<h2>Начисления (обязательства площадки)</h2>"
        body += self.table(["#", "Акция", "Пользователь", "Тип", "Сумма",
                            "Статус", "Причина", "Дата", ""], rows)
        refs = self.db.query(
            "SELECT r.*, ui.username AS inviter_name, ui.telegram_id AS inviter_tg, "
            "ue.username AS invitee_name, ue.telegram_id AS invitee_tg, "
            "COALESCE((SELECT SUM(amount_stars) FROM campaign_awards "
            "WHERE referral_id = r.id AND status = 'credited'),0) AS awarded "
            "FROM referrals r JOIN users ui ON ui.id = r.inviter_id "
            "JOIN users ue ON ue.id = r.invitee_id ORDER BY r.id DESC LIMIT 100")
        body += "<h2>Рефералы: чья ссылка, кто кого привёл, начисления</h2>"
        body += self.table(
            ["#", "Владелец ссылки (кого привёл →)", "Код ссылки", "Друг",
             "Привязка", "Первая покупка", "Начислено владельцу", "Флаг"],
            [[str(r["id"]),
              esc("@" + r["inviter_name"] if r["inviter_name"] else r["inviter_tg"]),
              esc("ref_" + r["code"]),
              esc("@" + r["invitee_name"] if r["invitee_name"] else r["invitee_tg"]),
              esc(r["bound_at"][:16]), esc(r["first_purchase_at"][:16]),
              f"{r['awarded']} ⭐",
              ("⚠️ " + esc(r["suspicious_reason"])) if r["suspicious"] else ""]
             for r in refs])
        body += ("<p>5000 ⭐ за друга начисляются только после его первой "
                 "оплаченной покупки; подозрительные (покупка у самого "
                 "пригласившего / ниже минимума) ждут подтверждения здесь.</p>")
        return self.page("🎁 Акции и скидки (настройки босса)", body)

    def partnerships_page(self, message: str = "") -> bytes:
        rows = []
        for prop in self.db.partnership_proposals():
            reply_form = (
                f'<form method=post action=/partnerships/reply>'
                f'<input type=hidden name=id value={prop["id"]}>'
                f'<textarea name=reply rows=2 cols=40 '
                f'placeholder="Ответ пользователю через бота"></textarea>'
                f'<button>Ответить в боте</button></form>')
            rows.append([str(prop["id"]),
                         esc(prop["username"] or prop["first_name"]),
                         esc(prop["text"]), esc(prop["status"]),
                         esc(prop["admin_reply"]), esc(prop["created_at"][:16]),
                         reply_form])
        body = message + self.table(
            ["#", "Пользователь", "Предложение", "Статус", "Ваш ответ",
             "Дата", "Ответить"], rows)
        body += ("<p>Общение только через бота: ответ уйдёт пользователю "
                 "сообщением от @places_market_bot, личные контакты не "
                 "показываются.</p>")
        return self.page("🤝 Предложения сотрудничества", body)

    def support_page(self, message: str = "") -> bytes:
        rows = []
        for req in self.db.support_requests():
            reply_form = (
                f'<form method=post action=/support/reply>'
                f'<input type=hidden name=id value={req["id"]}>'
                f'<textarea name=reply rows=2 cols=40 '
                f'placeholder="Ответ пользователю через бота"></textarea>'
                f'<button>Ответить в боте</button></form>')
            rows.append([str(req["id"]),
                         esc(req["username"] or req["first_name"]),
                         esc(req["text"]), esc(req["status"]),
                         esc(req["admin_reply"]), esc(req["created_at"][:16]),
                         reply_form])
        body = message + self.table(
            ["#", "Пользователь", "Обращение", "Статус", "Ваш ответ",
             "Дата", "Ответить"], rows)
        body += ("<p>Обращения из кнопки «🆘 Поддержка» в боте. Ответ "
                 "уйдёт пользователю сообщением от бота, личные контакты "
                 "не показываются.</p>")
        return self.page("🆘 Поддержка", body)

    def escrow_page(self, message: str = "") -> bytes:
        rows = []
        for deal in self.db.escrow_deals():
            actions = ""
            if deal["status"] in ("held", "delivered", "confirmed",
                                  "disputed"):
                actions = (
                    f'<form method=post action=/escrow/resolve>'
                    f'<input type=hidden name=id value={deal["id"]}>'
                    f'<select name=decision>'
                    f'<option value=refund>↩️ Вернуть покупателю</option>'
                    f'<option value=seller>🔓 Отдать продавцу</option>'
                    + ('<option value=split>⚖️ Разделить</option>'
                       if deal["status"] == "disputed" else "")
                    + '</select>'
                    f'<input name=seller_percent type=number value=50 '
                    f'min=0 max=100 title="% продавцу при разделе">'
                    f'<button>Решить</button></form>')
            rows.append([
                str(deal["id"]), esc(deal["listing_title"]),
                esc(deal["buyer_username"] or deal["buyer_id"]),
                esc(deal["seller_username"] or deal["seller_id"]),
                f"{deal['amount_stars']} ⭐ (продавцу "
                f"{deal['seller_amount_stars']}, комиссия "
                f"{deal['commission_stars']})",
                esc(deal["status"]),
                esc(deal.get("dispute_reason") or ""),
                esc(deal.get("admin_decision") or ""),
                actions])
        body = message + self.table(
            ["#", "Объявление", "Покупатель", "Продавец", "Сумма",
             "Статус", "Спор", "Решение", "Действие"], rows)
        body += ("<p>🔒 Stars физически на балансе бота, холд — внутренний "
                 "учёт площадки. Возврат покупателю: сначала пробуем "
                 "Telegram refundStarPayment, если не вышло — компенсация "
                 "на внутренний баланс покупателя. Секретная выдача "
                 "(адрес/код) здесь не показывается.</p>")
        return self.page("🔒 Эскроу-сделки", body)

    def verification_page(self, message: str = "") -> bytes:
        rows = []
        for req in self.db.verification_requests():
            actions = ""
            if req["status"] == "pending_review":
                actions = (
                    f'<form method=post action=/verification/resolve>'
                    f'<input type=hidden name=id value={req["id"]}>'
                    f'<select name=decision>'
                    f'<option value=approve>✅ Одобрить (бейдж)</option>'
                    f'<option value=reject>❌ Отклонить</option></select>'
                    f'<input name=note placeholder="причина/комментарий">'
                    f'<button>Решить</button></form>')
            rows.append([
                str(req["id"]),
                esc(req.get("user_username") or req["user_id"]),
                esc(req.get("about") or ""),
                esc(req.get("socials") or ""),
                esc(req.get("docs_links") or ""),
                f"{req['price_stars']} ⭐",
                esc(req["status"]),
                esc(req.get("decision_note") or ""),
                actions])
        body = message + self.table(
            ["#", "Пользователь", "Кто вы", "Соцсети", "Ссылки/описание",
             "Цена", "Статус", "Решение", "Действие"], rows)
        body += ("<p>✅ Оплата не гарантирует одобрение. При отказе "
                 "возврат Stars вручную через refundStarPayment или "
                 "компенсацией по правилам площадки. Паспорта в бот не "
                 "принимаются — только ссылки/описание.</p>")
        return self.page("✅ Верификация продавцов", body)

    def reports_page(self, message: str = "") -> bytes:
        labels = {"fraud": "🚨 Мошенничество (критично)",
                  "wrong": "📍 Неверные координаты/описание",
                  "spam": "📢 Спам", "abuse": "🤬 Оскорбления",
                  "other": "❓ Другое"}
        rows = []
        for report in self.db.reports(status=None):
            actions = ""
            if report["status"] == "open":
                actions = (
                    f'<form method=post action=/reports/resolve>'
                    f'<input type=hidden name=id value={report["id"]}>'
                    f'<input name=decision placeholder="решение">'
                    f'<button>Закрыть с решением</button></form>')
            rows.append([
                str(report["id"]),
                labels.get(report["category"], esc(report["category"])),
                f"{esc(report['target_type'])} #{report['target_id']}",
                esc(report.get("text") or ""),
                esc(report["status"]),
                esc(str(report.get("created_at") or "")[:16]),
                esc(report.get("decision") or ""),
                actions])
        body = message + self.table(
            ["#", "Категория", "Цель", "Текст", "Статус", "Дата",
             "Решение", "Действие"], rows)
        body += ("<p>⚠️ Очередь: критичные (мошенничество) сверху, "
                 "затем по важности и дате. О решении бот уведомляет "
                 "автора жалобы.</p>")
        return self.page("⚠️ Жалобы", body)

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
            channel_url = val("channel_url")
            if channel_url and not is_safe_https_url(channel_url):
                return "/settings", '<p class=err>Ссылка на канал должна быть https.</p>'
            logo_url = val("logo_url")
            if logo_url and "://" in logo_url and not is_safe_https_url(logo_url):
                return "/settings", '<p class=err>Логотип: https-URL или Telegram file_id.</p>'
            for key, _label, _default in self.SETTING_FIELDS:
                value = val(key)[:2000]
                if key == "commission_fixed_stars":
                    value = str(min(100000, max(0, num(key, 5))))
                elif key == "commission_percent":
                    try:
                        value = str(min(100.0, max(0.0, float(value or 1))))
                    except ValueError:
                        value = "1"
                elif key == "reservation_ttl_minutes":
                    value = str(min(1440, max(1, num(key, 30))))
                elif key == "platform_instagram":
                    normalized = normalize_instagram(value)
                    if normalized is None:
                        return "/settings", ('<p class=err>Instagram площадки: '
                                             'неверный username.</p>')
                    value = normalized
                elif key == "expedited_moderation_price_stars":
                    value = str(min(100000, max(0, num(key, 100))))
                elif key == "expedited_moderation_enabled":
                    value = "1" if value in ("1", "true", "yes", "да") else "0"
                elif key.startswith("platform_") and key != "platform_instagram":
                    field = key.removeprefix("platform_")
                    normalized = normalize_social(field, value)
                    if normalized is None:
                        return "/settings", (f'<p class=err>{esc(key)}: '
                                             'неверный username/ссылка.</p>')
                    value = normalized
                elif key == "affiliate_enabled":
                    value = "1" if value in ("1", "true", "yes", "да") else "0"
                elif key == "affiliate_percent":
                    try:
                        value = str(min(100.0, max(0.0, float(value or 0))))
                    except ValueError:
                        return "/settings", '<p class=err>Affiliate % — число 0-100.</p>'
                elif key == "affiliate_duration_months":
                    value = str(min(120, max(0, num(key, 0))))
                db.set_setting(key, value)
            db.set_setting("setup_done", "1")
            return "/settings", '<p class=ok>Настройки сохранены.</p>'
        if path == "/settings/template":
            if not val("confirm"):
                return "/settings", f'<p class=err>{esc(HIDE_WARNING)}</p>'
            slug = val("template")
            if slug not in BUSINESS_TEMPLATES:
                return "/settings", '<p class=err>Неизвестный шаблон.</p>'
            summary = apply_template(db, slug)
            return "/settings", (
                f'<p class=ok>Шаблон «{esc(BUSINESS_TEMPLATES[slug]["name"])}» '
                f'применён: категорий {summary["categories"]}, примеров '
                f'{summary["examples_created"]}. Лишние разделы скрыты — '
                'вернуть можно тумблерами ниже.</p>')
        if path == "/settings/features":
            for feature in ALL_FEATURES:
                set_feature(db, feature, val(f"feature_{feature}") == "1")
            return "/settings", '<p class=ok>Разделы сохранены.</p>'
        if path == "/settings/goods":
            if not val("confirm"):
                return "/settings", '<p class=err>Подтвердите понимание правил Stars.</p>'
            save_choice(db, val("physical") == "yes")
            return "/settings", ('<p class=ok>Тип товаров сохранён. '
                                  'Цифровые карточки — только Stars.</p>')
        if path == "/import":
            try:
                counts = import_json(db, json.loads(val("data")))
            except (ValueError, TypeError) as exc:
                return "/settings", f'<p class=err>Импорт отклонён: {esc(exc)}</p>' 
            total = sum(counts.values())
            return "/settings", f'<p class=ok>Импорт завершён: {total} строк.</p>'
        if path == "/listings/publish":
            listing = db.listing(num("id"))
            channel_id = db.get_setting("showcase_channel_id",
                                        self.config.showcase_channel_id)
            if not listing or not channel_id or not (
                    self.config.bot_token or self.config.telegram_connector):
                return "/listings", ('<p class=err>Нужны токен бота и ID '
                                     'канала-витрины в настройках.</p>')
            api = TelegramAPI(self.config.bot_token,
                              connector=self.config.telegram_connector)
            description = listing["description"] or ""
            # Secret delivery / paid coordinates never reach the channel,
            # even if a seller pasted them into the description.
            for hidden in (listing.get("secret_text") or "",
                           listing.get("coordinates_text") or ""):
                if hidden.strip():
                    description = description.replace(hidden.strip(),
                                                      "[скрыто]")
            from .logic import redact_coordinates
            description = redact_coordinates(description)
            text = (f"📍 <b>{esc(listing['title'])}</b>\n"
                    f"{esc(listing['country_name'])}, {esc(listing['city_name'] or '')}\n"
                    f"{esc(description)}\n"
                    f"💰 В боте: {listing['price_stars']} ⭐")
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
            if not re.fullmatch(r"[A-Za-z]{2,3}", val("code")) or not val("name"):
                return "/countries", '<p class=err>Код страны — 2-3 буквы, название обязательно.</p>'
            db.execute("INSERT INTO countries (code,name,flag,min_price_stars,sort_order) "
                       "VALUES (?,?,?,?,?)",
                       (val("code").upper(), val("name")[:80], val("flag")[:8],
                        min(1000000, max(1, num("min_price_stars", 500))),
                        num("sort_order", 100)))
            return "/countries", '<p class=ok>Страна добавлена.</p>'
        if path == "/countries/update":
            country = db.one("SELECT * FROM countries WHERE id = ?", (num("id"),))
            if country:
                db.execute("UPDATE countries SET sort_order = ?, flag = ? "
                           "WHERE id = ?",
                           (num("sort_order", 100),
                            (val("icon") or country["flag"])[:8], num("id")))
                codes = [x.strip().upper() for x in
                         db.get_setting("main_country_codes",
                                        "UA,AT,SK,DE").split(",") if x.strip()]
                if val("main") and country["code"] not in codes:
                    codes.append(country["code"])
                if not val("main") and country["code"] in codes:
                    codes.remove(country["code"])
                db.set_setting("main_country_codes",
                               ",".join(codes) if codes else "ALL")
            return "/countries", '<p class=ok>Порядок стран обновлён.</p>'
        if path == "/countries/delete":
            db.execute("UPDATE countries SET is_active = 0 WHERE id = ?", (num("id"),))
            return "/countries", '<p class=ok>Страна скрыта.</p>'
        if path == "/regions/add":
            if not val("name"):
                return "/regions", '<p class=err>Название области обязательно.</p>'
            db.ensure_region(num("country_id"), val("name")[:120],
                             sort_order=num("sort_order", 100))
            return "/regions", '<p class=ok>Область добавлена.</p>'
        if path == "/regions/delete":
            db.execute("UPDATE regions SET is_active = 0 WHERE id = ?", (num("id"),))
            return "/regions", '<p class=ok>Область скрыта.</p>'
        if path == "/cities/add":
            db.ensure_city(num("country_id"), val("name")[:120],
                           num("region_id") or None)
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
            if val("photo_url") and not is_safe_https_url(val("photo_url")):
                return "/listings", '<p class=err>Фото должно быть https-URL.</p>'
            photos = [val("photo_url")[:2048]] if val("photo_url") else []
            db.create_listing(
                author_id=admin["id"], country_id=num("country_id"),
                city_id=num("city_id") or None, category_id=num("category_id"),
                title=val("title")[:120], district=val("district")[:120],
                description=val("description")[:1000], price_stars=price,
                coordinates_text=val("coordinates_text")[:500],
                full_details=val("full_details")[:2000], photo_urls=photos,
                product_type=val("product_type") if val("product_type") in
                ("digital", "physical", "service") else "digital",
                price_amount=val("price_amount")[:32],
                price_currency=(val("price_currency") or "USD").upper()[:8],
                status="approved" if val("approve") else "pending")
            return "/listings", '<p class=ok>Объявление добавлено.</p>'
        if path == "/listings/status":
            if val("status") in ("approved", "rejected", "hidden", "pending"):
                before = db.listing(num("id"))
                db.execute("UPDATE listings SET status = ? WHERE id = ?",
                           (val("status"), num("id")))
                if val("status") == "approved" and before and \
                        before.get("status") != "approved":
                    listing = db.listing(num("id"))
                    seen = set()
                    text = (f"🔔 <b>Новое объявление</b>\n"
                            f"{esc(listing['title'][:80])}")
                    for match in db.saved_search_matches(listing):
                        if match["telegram_id"] not in seen:
                            seen.add(match["telegram_id"])
                            self.notify_user(match["telegram_id"], text)
                    for sub in db.subscribers_of(listing["author_id"]):
                        if sub["telegram_id"] not in seen:
                            seen.add(sub["telegram_id"])
                            self.notify_user(sub["telegram_id"], text)
            return "/listings", '<p class=ok>Статус обновлён.</p>'
        if path == "/listings/verify":
            listing = db.set_listing_verified(num("id"), val("verified") == "1")
            if listing and listing.get("is_verified"):
                author = db.one("SELECT telegram_id FROM users WHERE id = ?",
                                (listing["author_id"],))
                if author:
                    self.notify_user(
                        author["telegram_id"],
                        f"✅ Ваше место «{esc(listing['title'])}» "
                        "верифицировано площадкой: координаты проверены.")
            return "/listings", '<p class=ok>Верификация обновлена.</p>'
        if path == "/listings/delete":
            db.execute("UPDATE listings SET status = 'hidden' WHERE id = ?", (num("id"),))
            return "/listings", '<p class=ok>Объявление скрыто.</p>'
        if path == "/promos/add":
            discount = num("discount_percent", 10)
            if not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", val("code")) \
                    or not (1 <= discount <= 90) or num("max_uses") < 0:
                return "/promos", ('<p class=err>Код 3-32 символа, скидка 1-90%, '
                                   'лимит не отрицательный.</p>')
            if val("expires_at") and not re.fullmatch(
                    r"\d{4}-\d{2}-\d{2}", val("expires_at")):
                return "/promos", '<p class=err>Дата окончания — ГГГГ-ММ-ДД.</p>'
            db.execute("INSERT INTO promocodes (code,discount_percent,max_uses,expires_at) "
                       "VALUES (?,?,?,?)",
                       (val("code").upper(), discount,
                        num("max_uses"), val("expires_at")))
            return "/promos", '<p class=ok>Промокод добавлен.</p>'
        if path == "/promos/delete":
            db.execute("UPDATE promocodes SET is_active = 0 WHERE id = ?", (num("id"),))
            return "/promos", '<p class=ok>Промокод отключён.</p>'
        if path == "/campaigns/save":
            try:
                params = json.loads(val("params_json") or "{}")
                if not isinstance(params, dict):
                    raise ValueError
                from datetime import datetime
                if val("starts_at"):
                    datetime.fromisoformat(val("starts_at"))
                if val("ends_at"):
                    datetime.fromisoformat(val("ends_at"))
                if val("funded_by") in ("platform", "author"):
                    params["funded_by"] = val("funded_by")
            except ValueError:
                return "/campaigns", '<p class=err>Даты — ISO (пустая дата окончания = вручную без авто-завершения), параметры — JSON-объект.</p>'
            db.execute(
                "UPDATE campaigns SET title = ?, description = ?, "
                "starts_at = ?, ends_at = ?, params_json = ?, is_active = ?, "
                "updated_at = ? WHERE id = ?",
                (val("title")[:200], val("description")[:2000],
                 val("starts_at"), val("ends_at"),
                 json.dumps(params, ensure_ascii=False),
                 1 if val("is_active") else 0,
                 promo_engine.now_iso(), num("id")))
            return "/campaigns", '<p class=ok>Акция сохранена.</p>'
        if path == "/campaigns/award":
            if val("decision") == "approve":
                promo_engine.approve_award(db, num("id"))
                return "/campaigns", '<p class=ok>Начисление подтверждено и зачислено.</p>'
            promo_engine.reject_award(db, num("id"))
            return "/campaigns", '<p class=ok>Начисление отклонено.</p>'
        if path == "/partnerships/reply":
            proposal = db.reply_partnership_proposal(num("id"), val("reply"))
            if not proposal:
                return "/partnerships", '<p class=err>Предложение не найдено.</p>'
            if not (self.config.bot_token or self.config.telegram_connector):
                return "/partnerships", ('<p class=err>Ответ сохранён, но токен '
                                         'бота не настроен для отправки.</p>')
            api = TelegramAPI(self.config.bot_token,
                              connector=self.config.telegram_connector)
            try:
                api.send_message(
                    int(proposal["telegram_id"]),
                    f"🤝 <b>Ответ на ваше предложение сотрудничества "
                    f"№{proposal['id']}</b>\n\n{esc(val('reply')[:2000])}")
            except TelegramError as exc:
                return "/partnerships", f'<p class=err>Telegram: {esc(exc)}</p>'
            return "/partnerships", '<p class=ok>Ответ отправлен пользователю в боте.</p>'
        if path == "/support/reply":
            request = db.reply_support_request(num("id"), val("reply"))
            if not request:
                return "/support", '<p class=err>Обращение не найдено.</p>'
            if not (self.config.bot_token or self.config.telegram_connector):
                return "/support", ('<p class=err>Ответ сохранён, но токен '
                                    'бота не настроен для отправки.</p>')
            api = TelegramAPI(self.config.bot_token,
                              connector=self.config.telegram_connector)
            try:
                api.send_message(
                    int(request["telegram_id"]),
                    f"🆘 <b>Ответ поддержки на обращение "
                    f"№{request['id']}</b>\n\n{esc(val('reply')[:2000])}")
            except TelegramError as exc:
                return "/support", f'<p class=err>Telegram: {esc(exc)}</p>'
            return "/support", '<p class=ok>Ответ отправлен пользователю в боте.</p>'
        if path == "/backup/photos":
            from .backup import download_photos
            result = download_photos(db, self.config.bot_token)
            return "/settings", (f'<p class=ok>Фото: скачано '
                                 f'{result["downloaded"]}, пропущено '
                                 f'{result["skipped"]}. '
                                 f'{esc(result["note"])}</p>')
        if path == "/migrate/broadcast":
            new_bot = val("new_bot").lstrip("@")
            if not re.fullmatch(r"[A-Za-z0-9_]{5,64}", new_bot or ""):
                return "/settings", '<p class=err>Укажите username нового бота.</p>'
            sent = 0
            api = TelegramAPI(self.config.bot_token,
                              connector=self.config.telegram_connector)
            for row in db.query(
                    "SELECT telegram_id FROM users "
                    "WHERE COALESCE(notify_enabled, 1) = 1"):
                try:
                    api.send_message(
                        int(row["telegram_id"]),
                        f"🚚 <b>Мы переехали!</b>\nМаркетплейс теперь "
                        f"здесь: https://t.me/{new_bot}\nВаши объявления, "
                        "баланс и история сохранены.")
                    sent += 1
                except TelegramError:
                    continue
            return "/settings", f'<p class=ok>Рассылка отправлена: {sent} пользователям.</p>'
        if path == "/verification/resolve":
            approve = val("decision") == "approve"
            request = db.decide_verification(num("id"), approve,
                                             val("note"))
            if not request:
                return "/verification", ('<p class=err>Заявка не найдена '
                                         'или уже решена.</p>')
            refund_note = ""
            if not approve and request.get("charge_id") and (
                    self.config.bot_token
                    or self.config.telegram_connector):
                try:
                    TelegramAPI(
                        self.config.bot_token,
                        connector=self.config.telegram_connector
                    ).refund_star_payment(request["user_telegram_id"],
                                          request["charge_id"])
                    refund_note = " Stars возвращены через Telegram."
                except TelegramError:
                    refund_note = (" Возврат Stars не прошёл автоматически "
                                   "— верните вручную по правилам.")
            try:
                TelegramAPI(self.config.bot_token,
                            connector=self.config.telegram_connector
                            ).send_message(
                    int(request["user_telegram_id"]),
                    ("✅ <b>Верификация одобрена!</b> Бейдж «✅ "
                     "Верифицированный продавец» уже в профиле и "
                     "карточках." if approve else
                     "❌ <b>Верификация отклонена.</b> "
                     + esc(val("note")) + refund_note))
            except TelegramError:
                pass
            return "/verification", '<p class=ok>Решение сохранено, пользователь уведомлён.</p>'
        if path == "/reports/resolve":
            report = db.decide_report(num("id"), val("decision")
                                      or "Рассмотрено модерацией.")
            if not report:
                return "/reports", '<p class=err>Жалоба не найдена или уже закрыта.</p>'
            try:
                TelegramAPI(self.config.bot_token,
                            connector=self.config.telegram_connector
                            ).send_message(
                    int(report["reporter_telegram_id"]),
                    f"⚠️ <b>Жалоба №{report['id']} рассмотрена.</b>\n"
                    f"Решение: {esc(report['decision'])}")
            except TelegramError:
                pass
            return "/reports", '<p class=ok>Жалоба закрыта, автор уведомлён.</p>'
        if path == "/escrow/resolve":
            deal = db.escrow_deal(num("id"))
            if not deal or deal["status"] not in (
                    "held", "delivered", "confirmed", "disputed"):
                return "/escrow", '<p class=err>Сделка не найдена или уже завершена.</p>'
            decision = val("decision")
            note = ""
            if decision == "seller":
                _deal, done = db.release_escrow(deal["id"])
                db.execute("UPDATE escrow_deals SET admin_decision = "
                           "'seller' WHERE id = ?", (deal["id"],))
                note = (f"🔓 Эскроу №{deal['id']}: админ отдал деньги "
                        f"продавцу (+{deal['seller_amount_stars']} ⭐).")
            elif decision == "split":
                percent = min(100, max(0, num("seller_percent", 50)))
                _deal, done, seller_credit, buyer_back = db.split_escrow(
                    deal["id"], percent, compensation=True)
                note = (f"⚖️ Эскроу №{deal['id']} разделён админом: "
                        f"продавцу {seller_credit} ⭐, покупателю "
                        f"{buyer_back} ⭐ на внутренний баланс.")
            elif decision == "refund":
                refunded_via_telegram = False
                if deal.get("telegram_payment_charge_id") and (
                        self.config.bot_token
                        or self.config.telegram_connector):
                    try:
                        TelegramAPI(
                            self.config.bot_token,
                            connector=self.config.telegram_connector
                        ).refund_star_payment(
                            deal["buyer_telegram_id"],
                            deal["telegram_payment_charge_id"])
                        refunded_via_telegram = True
                    except TelegramError:
                        refunded_via_telegram = False
                _deal, done = db.refund_escrow(
                    deal["id"], compensation=not refunded_via_telegram)
                note = (f"↩️ Эскроу №{deal['id']}: возврат покупателю "
                        f"{deal['amount_stars']} ⭐ "
                        + ("через Telegram." if refunded_via_telegram
                           else "компенсацией на внутренний баланс "
                                "(refundStarPayment недоступен)."))
            else:
                return "/escrow", '<p class=err>Неизвестное решение.</p>'
            if not done:
                return "/escrow", '<p class=err>Сделка уже завершена.</p>'
            for tg_id in (deal["buyer_telegram_id"],
                          deal["seller_telegram_id"]):
                self.notify_user(tg_id, note)
            return "/escrow", f'<p class=ok>{esc(note)}</p>'
        if path == "/withdrawals/status":
            if val("status") in ("paid", "rejected"):
                db.set_withdrawal_status(num("id"), val("status"))
            return "/withdrawals", '<p class=ok>Заявка обновлена.</p>'
        return "/", ""

    def render(self, path: str, message: str = "") -> bytes:
        pages = {
            "/": self.dashboard, "/settings": lambda: self.settings_page(message),
            "/countries": lambda: self.countries_page(message),
            "/regions": lambda: self.regions_page(message),
            "/cities": lambda: self.cities_page(message),
            "/categories": lambda: self.categories_page(message),
            "/listings": lambda: self.listings_page(message),
            "/promos": lambda: self.promos_page(message),
            "/campaigns": lambda: self.campaigns_page(message),
            "/sales": self.sales_page,
            "/withdrawals": lambda: self.withdrawals_page(message),
            "/reviews": self.reviews_page, "/shops": lambda: self.shops_page(message),
            "/managed-bots": self.managed_bots_page,
            "/partnerships": lambda: self.partnerships_page(message),
            "/support": lambda: self.support_page(message),
            "/escrow": lambda: self.escrow_page(message),
            "/verification": lambda: self.verification_page(message),
            "/reports": lambda: self.reports_page(message),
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

        def _security_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src https: data:; "
                "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")

        def _send(self, body: bytes, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)

        def _require_auth(self) -> bool:
            ip = self.client_address[0] if self.client_address else "?"
            if app.login_rate_limited(ip):
                self._send("Слишком много неудачных входов. "
                           "Подождите 5 минут.".encode(), status=429)
                return False
            if self._authorized():
                return True
            if self.headers.get("Authorization"):
                app.note_login_failure(ip)
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="admin"')
            self._security_headers()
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
                self._security_headers()
                self.end_headers()
                self.wfile.write(body)
                return
            self._send(app.render(urlparse(self.path).path))

        def do_POST(self):
            if urlparse(self.path).path == "/webhooks/cryptobot":
                return self._cryptobot_webhook()
            if not self._require_auth():
                return
            origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
            host = self.headers.get("Host") or ""
            if origin and host and host not in origin:
                return self._send("CSRF: чужой Origin.".encode(), status=403)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 5_000_000:
                return self._send("Тело запроса слишком большое.".encode(),
                                  status=413)
            form = parse_qs(self.rfile.read(length).decode("utf-8"))
            if not app.csrf_ok(form):
                return self._send("CSRF: обновите страницу админки.".encode(),
                                  status=403)
            try:
                redirect, message = app.handle_post(urlparse(self.path).path, form)
            except Exception as exc:
                redirect, message = "/", f'<p class=err>Ошибка: {esc(exc)}</p>'
            self._send(app.render(redirect, message))

        def _cryptobot_webhook(self):
            """Crypto Pay webhook: signature-verified, idempotent.
            No admin auth — the HMAC signature is the credential."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > 1_000_000:
                return self._send(b"bad length", status=413)
            body = self.rfile.read(length)
            provider = CryptoPayProvider(app.config.crypto_pay_token,
                                         app.config.crypto_pay_testnet)
            signature = self.headers.get("crypto-pay-api-signature", "")
            if not provider.verify_webhook(body, signature):
                return self._send(b"bad signature", status=403)
            try:
                update = json.loads(body.decode("utf-8"))
                invoice = update.get("payload") or {}
                invoice_id = int(invoice.get("invoice_id") or 0)
            except (ValueError, TypeError):
                return self._send(b"bad json", status=400)
            if update.get("update_type") == "invoice_paid" and invoice_id:
                with app.db.transaction():
                    app.db.execute(
                        "UPDATE crypto_orders SET status = 'paid', "
                        "paid_at = datetime('now') WHERE invoice_id = ? "
                        "AND status = 'pending'", (invoice_id,))
            return self._send(b"ok")

    return Handler


def run_admin(config: Config, db: Database) -> ThreadingHTTPServer:
    loopback = config.admin_host in ("127.0.0.1", "localhost", "::1")
    if not loopback and config.admin_password in ("", "change-me"):
        raise RuntimeError(
            "ADMIN_HOST is not loopback but ADMIN_PASSWORD is default; "
            "set a strong ADMIN_PASSWORD or bind to 127.0.0.1")
    if config.admin_password in ("", "change-me"):
        print("[admin] WARNING: default ADMIN_PASSWORD; set a strong one in .env")
    server = ThreadingHTTPServer((config.admin_host, config.admin_port),
                                 make_handler(AdminApp(config, db)))
    print(f"[admin] http://{config.admin_host}:{config.admin_port} "
          f"(login: admin, password: ADMIN_PASSWORD)")
    return server
