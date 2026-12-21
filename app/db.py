"""SQLite storage layer (stdlib sqlite3). One file, no migrations framework:
schema is created with CREATE TABLE IF NOT EXISTS, which is enough for a
prototype and easy to read for contributors."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS countries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    flag TEXT DEFAULT '',
    min_price_stars INTEGER NOT NULL DEFAULT 500,
    sort_order INTEGER NOT NULL DEFAULT 100,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS cities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    country_id INTEGER NOT NULL REFERENCES countries(id),
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 100,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id INTEGER REFERENCES shops(id),
    parent_id INTEGER REFERENCES categories(id),
    name TEXT NOT NULL,
    slug TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 100,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER UNIQUE NOT NULL,
    username TEXT DEFAULT '',
    first_name TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    managed_bot_id INTEGER REFERENCES managed_bots(id),
    template TEXT NOT NULL DEFAULT 'places',
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    is_main_marketplace INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id INTEGER NOT NULL REFERENCES users(id),
    shop_id INTEGER REFERENCES shops(id),
    country_id INTEGER NOT NULL REFERENCES countries(id),
    city_id INTEGER REFERENCES cities(id),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    title TEXT NOT NULL,
    district TEXT DEFAULT '',
    description TEXT DEFAULT '',
    price_stars INTEGER NOT NULL,
    coordinates_text TEXT DEFAULT '',
    full_details TEXT DEFAULT '',
    photo_urls TEXT DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | hidden
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS promocodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    discount_percent INTEGER NOT NULL,
    max_uses INTEGER NOT NULL DEFAULT 0,     -- 0 = unlimited
    used_count INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS user_promos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    promo_id INTEGER NOT NULL REFERENCES promocodes(id),
    activated_at TEXT NOT NULL,
    used_at TEXT DEFAULT '',
    UNIQUE(user_id, promo_id)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buyer_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    amount_stars INTEGER NOT NULL,
    promo_code TEXT DEFAULT '',
    user_promo_id INTEGER REFERENCES user_promos(id),
    intended_visit_date TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | paid | expired | cancelled
    expires_at TEXT NOT NULL,
    notified_at TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buyer_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    author_id INTEGER NOT NULL REFERENCES users(id),
    amount_stars INTEGER NOT NULL,
    commission_stars INTEGER NOT NULL,
    author_amount_stars INTEGER NOT NULL,
    promo_code TEXT DEFAULT '',
    telegram_payment_charge_id TEXT UNIQUE,
    payload TEXT DEFAULT '',
    visit_date TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    type TEXT NOT NULL,  -- sale | withdrawal_hold | withdrawal_paid | withdrawal_refund
    amount_stars INTEGER NOT NULL,
    description TEXT DEFAULT '',
    purchase_id INTEGER REFERENCES purchases(id),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS withdrawal_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    amount_stars INTEGER NOT NULL,
    details TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | paid | rejected
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_id INTEGER UNIQUE REFERENCES purchases(id),
    buyer_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    author_id INTEGER NOT NULL REFERENCES users(id),
    rating INTEGER NOT NULL,
    text TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS managed_bots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id INTEGER REFERENCES users(id),
    bot_telegram_id INTEGER,
    username TEXT DEFAULT '',
    name TEXT DEFAULT '',
    -- Child-bot token, encrypted at rest (app/crypto.py, enc:v1:...).
    -- Plaintext from early prototypes is migrated on startup when
    -- TOKEN_ENCRYPTION_KEY is set; exports never include it.
    token TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        with self._lock:
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()

    def _migrate(self) -> None:
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(orders)")}
        if "shop_id" not in cols:
            self.conn.execute(
                "ALTER TABLE orders ADD COLUMN shop_id INTEGER REFERENCES shops(id)")
        # Backfill shop scope for orders/listings created before child shops.
        self.conn.execute(
            "UPDATE orders SET shop_id = (SELECT shop_id FROM listings "
            "WHERE listings.id = orders.listing_id) WHERE shop_id IS NULL")
        self.conn.execute(
            "UPDATE listings SET shop_id = (SELECT id FROM shops "
            "WHERE is_main_marketplace = 1 LIMIT 1) WHERE shop_id IS NULL "
            "AND EXISTS (SELECT 1 FROM shops WHERE is_main_marketplace = 1)")

    # ------------------------------------------------------------- helpers
    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur.lastrowid

    # ------------------------------------------------------------ settings
    def get_setting(self, key: str, default: str = "") -> str:
        row = self.one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row and row["value"] != "" else default

    def set_setting(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def all_settings(self) -> dict:
        return {r["key"]: r["value"] for r in self.query("SELECT * FROM settings")}

    # --------------------------------------------------------------- users
    def upsert_user(self, telegram_id: int, username: str = "", first_name: str = "") -> dict:
        existing = self.one("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))
        if existing:
            if username or first_name:
                self.execute(
                    "UPDATE users SET username = ?, first_name = ? WHERE id = ?",
                    (username or existing["username"], first_name or existing["first_name"],
                     existing["id"]),
                )
                return self.one("SELECT * FROM users WHERE id = ?", (existing["id"],))
            return existing
        uid = self.execute(
            "INSERT INTO users (telegram_id, username, first_name, created_at) VALUES (?,?,?,?)",
            (telegram_id, username, first_name, now_iso()),
        )
        return self.one("SELECT * FROM users WHERE id = ?", (uid,))

    # ------------------------------------------------------------- catalog
    def countries(self, active_only: bool = True) -> list[dict]:
        where = "WHERE is_active = 1" if active_only else ""
        return self.query(f"SELECT * FROM countries {where} ORDER BY sort_order, name")

    def cities(self, country_id: int, active_only: bool = True) -> list[dict]:
        where = "AND is_active = 1" if active_only else ""
        return self.query(
            f"SELECT * FROM cities WHERE country_id = ? {where} ORDER BY sort_order, name",
            (country_id,),
        )

    def categories(self, active_only: bool = True,
                   shop_id: int | None = None) -> list[dict]:
        clauses, params = [], []
        if active_only:
            clauses.append("is_active = 1")
        if shop_id is not None:
            # Global categories plus this shop's own topics/subtopics.
            clauses.append("(shop_id IS NULL OR shop_id = ?)")
            params.append(shop_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        return self.query(
            f"SELECT * FROM categories {where} ORDER BY sort_order, name",
            tuple(params))

    def listings(self, city_id: int | None = None, category_ids: set[int] | None = None,
                 author_id: int | None = None, status: str = "approved",
                 shop_id: int | None = None) -> list[dict]:
        sql = ("SELECT l.*, c.name AS city_name, co.name AS country_name, "
               "co.flag AS country_flag, cat.name AS category_name, cat.slug AS category_slug, "
               "u.username AS author_username, u.first_name AS author_name "
               "FROM listings l "
               "JOIN countries co ON co.id = l.country_id "
               "LEFT JOIN cities c ON c.id = l.city_id "
               "JOIN categories cat ON cat.id = l.category_id "
               "JOIN users u ON u.id = l.author_id WHERE l.status = ?")
        params: list = [status]
        if city_id is not None:
            sql += " AND l.city_id = ?"
            params.append(city_id)
        if author_id is not None:
            sql += " AND l.author_id = ?"
            params.append(author_id)
        if shop_id is not None:
            sql += " AND l.shop_id = ?"
            params.append(shop_id)
        rows = self.query(sql + " ORDER BY l.id DESC", tuple(params))
        if category_ids is not None:
            rows = [r for r in rows if r["category_id"] in category_ids]
        for row in rows:
            row["photos"] = json.loads(row.get("photo_urls") or "[]")
        return rows

    def listing(self, listing_id: int) -> dict | None:
        rows = self.query(
            "SELECT l.*, c.name AS city_name, co.name AS country_name, "
            "co.flag AS country_flag, co.min_price_stars AS country_min_price, "
            "cat.name AS category_name, cat.slug AS category_slug, "
            "u.username AS author_username, u.first_name AS author_name "
            "FROM listings l JOIN countries co ON co.id = l.country_id "
            "LEFT JOIN cities c ON c.id = l.city_id "
            "JOIN categories cat ON cat.id = l.category_id "
            "JOIN users u ON u.id = l.author_id WHERE l.id = ?",
            (listing_id,),
        )
        if not rows:
            return None
        row = rows[0]
        row["photos"] = json.loads(row.get("photo_urls") or "[]")
        return row

    def create_listing(self, **fields) -> int:
        fields.setdefault("status", "pending")
        fields.setdefault("created_at", now_iso())
        if isinstance(fields.get("photo_urls"), list):
            fields["photo_urls"] = json.dumps(fields["photo_urls"])
        columns = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        return self.execute(
            f"INSERT INTO listings ({columns}) VALUES ({marks})", tuple(fields.values())
        )

    # -------------------------------------------------------------- promos
    def promo_by_code(self, code: str) -> dict | None:
        return self.one(
            "SELECT * FROM promocodes WHERE upper(code) = upper(?) AND is_active = 1",
            (code.strip(),),
        )

    def activate_promo(self, user_id: int, code: str) -> tuple[dict | None, str]:
        promo = self.promo_by_code(code)
        if not promo:
            return None, "Промокод не найден или неактивен."
        if promo["expires_at"] and promo["expires_at"] < date.today().isoformat():
            return None, "Срок действия промокода истёк."
        if promo["max_uses"] and promo["used_count"] >= promo["max_uses"]:
            return None, "Лимит использований промокода исчерпан."
        existing = self.one(
            "SELECT * FROM user_promos WHERE user_id = ? AND promo_id = ?",
            (user_id, promo["id"]),
        )
        if existing and existing["used_at"]:
            return None, "Этот промокод вы уже использовали."
        if existing:
            return promo, "Промокод уже активирован и ждёт покупки."
        self.execute(
            "INSERT INTO user_promos (user_id, promo_id, activated_at) VALUES (?,?,?)",
            (user_id, promo["id"], now_iso()),
        )
        return promo, f"Промокод активирован: скидка {promo['discount_percent']}% на следующую покупку."

    def best_active_coupon(self, user_id: int) -> dict | None:
        """Largest activated-but-unused coupon of the user, if any."""
        return self.one(
            "SELECT p.*, up.id AS user_promo_id FROM user_promos up "
            "JOIN promocodes p ON p.id = up.promo_id "
            "WHERE up.user_id = ? AND up.used_at = '' AND p.is_active = 1 "
            "AND up.id NOT IN (SELECT user_promo_id FROM orders "
            "WHERE status = 'pending' AND user_promo_id IS NOT NULL) "
            "ORDER BY p.discount_percent DESC LIMIT 1",
            (user_id,),
        )

    def user_coupons(self, user_id: int) -> list[dict]:
        return self.query(
            "SELECT p.*, up.activated_at, up.used_at FROM user_promos up "
            "JOIN promocodes p ON p.id = up.promo_id WHERE up.user_id = ? "
            "ORDER BY up.id DESC",
            (user_id,),
        )

    # -------------------------------------------------------------- orders
    def create_order(self, *, buyer_id: int, listing_id: int, amount_stars: int,
                     ttl_minutes: int = 30, promo_code: str = "",
                     user_promo_id: int | None = None,
                     intended_visit_date: str = "",
                     now: datetime | None = None,
                     shop_id: int | None = None) -> dict:
        """Pending reservation created when the buyer taps Buy.

        It holds the activated coupon/discount (see best_active_coupon) and,
        when set, the intended visit date, until it is paid or expires.
        A new order for the same buyer+listing replaces the old pending one.
        """
        now = now or datetime.now(timezone.utc)
        self.execute(
            "UPDATE orders SET status = 'cancelled' WHERE buyer_id = ? "
            "AND listing_id = ? AND status = 'pending'",
            (buyer_id, listing_id),
        )
        if shop_id is None:
            row = self.one("SELECT shop_id FROM listings WHERE id = ?",
                           (listing_id,))
            shop_id = row["shop_id"] if row else None
        expires = now + timedelta(minutes=ttl_minutes)
        order_id = self.execute(
            "INSERT INTO orders (buyer_id, listing_id, amount_stars, promo_code, "
            "user_promo_id, intended_visit_date, status, expires_at, created_at, "
            "shop_id) VALUES (?,?,?,?,?,?, 'pending', ?, ?, ?)",
            (buyer_id, listing_id, amount_stars, promo_code, user_promo_id,
             intended_visit_date, expires.isoformat(timespec="seconds"),
             now.isoformat(timespec="seconds"), shop_id),
        )
        return self.one("SELECT * FROM orders WHERE id = ?", (order_id,))

    def order(self, order_id: int) -> dict | None:
        return self.one(
            "SELECT o.*, l.title AS listing_title, u.telegram_id AS buyer_telegram_id "
            "FROM orders o JOIN listings l ON l.id = o.listing_id "
            "JOIN users u ON u.id = o.buyer_id WHERE o.id = ?",
            (order_id,),
        )

    @staticmethod
    def order_is_expired(order: dict, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        try:
            expires = datetime.fromisoformat(order["expires_at"])
        except (ValueError, TypeError):
            return True
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return order["status"] != "pending" or expires <= now

    def expire_orders(self, now: datetime | None = None,
                      shop_id: int | None = None) -> list[dict]:
        """Sweep: cancel overdue pending orders, return them for notification.

        Expiring releases the coupon/discount hold and any intended-date
        hold automatically, because both are derived from pending orders.
        """
        now = now or datetime.now(timezone.utc)
        rows = self.query(
            "SELECT o.*, l.title AS listing_title, u.telegram_id AS buyer_telegram_id "
            "FROM orders o JOIN listings l ON l.id = o.listing_id "
            "JOIN users u ON u.id = o.buyer_id "
            "WHERE o.status = 'pending' AND o.expires_at <= ?"
            + (" AND o.shop_id = ?" if shop_id is not None else ""),
            (now.isoformat(timespec="seconds"),)
            + ((shop_id,) if shop_id is not None else ()),
        )
        for row in rows:
            self.execute("UPDATE orders SET status = 'expired' WHERE id = ?", (row["id"],))
            row["status"] = "expired"
        return rows

    def mark_order_notified(self, order_id: int) -> None:
        self.execute(
            "UPDATE orders SET notified_at = ? WHERE id = ?", (now_iso(), order_id)
        )

    def mark_order_paid(self, order_id: int) -> None:
        self.execute("UPDATE orders SET status = 'paid' WHERE id = ?", (order_id,))

    # ----------------------------------------------------------- purchases
    def record_purchase(self, *, buyer_id: int, listing: dict, amount_stars: int,
                        commission: int, author_amount: int, promo_code: str = "",
                        charge_id: str | None = None, payload: str = "",
                        user_promo_id: int | None = None) -> tuple[int, bool]:
        """Insert purchase + author ledger credit. Returns (purchase_id, created).

        Idempotent on telegram_payment_charge_id so a redelivered
        successful_payment update never credits the author twice.
        """
        if charge_id:
            existing = self.one(
                "SELECT id FROM purchases WHERE telegram_payment_charge_id = ?", (charge_id,)
            )
            if existing:
                return existing["id"], False
        purchase_id = self.execute(
            "INSERT INTO purchases (buyer_id, listing_id, author_id, amount_stars, "
            "commission_stars, author_amount_stars, promo_code, "
            "telegram_payment_charge_id, payload, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (buyer_id, listing["id"], listing["author_id"], amount_stars, commission,
             author_amount, promo_code, charge_id, payload, now_iso()),
        )
        self.execute(
            "INSERT INTO ledger (user_id, type, amount_stars, description, purchase_id, "
            "created_at) VALUES (?,?,?,?,?,?)",
            (listing["author_id"], "sale", author_amount,
             f"Продажа: {listing['title']}", purchase_id, now_iso()),
        )
        if promo_code:
            self.execute(
                "UPDATE promocodes SET used_count = used_count + 1 WHERE upper(code) = upper(?)",
                (promo_code,),
            )
        if user_promo_id:
            self.execute(
                "UPDATE user_promos SET used_at = ? WHERE id = ?", (now_iso(), user_promo_id)
            )
        return purchase_id, True

    def purchases_of_buyer(self, buyer_id: int) -> list[dict]:
        return self.query(
            "SELECT p.*, l.title AS listing_title FROM purchases p "
            "JOIN listings l ON l.id = p.listing_id WHERE p.buyer_id = ? ORDER BY p.id DESC",
            (buyer_id,),
        )

    def other_visit_dates(self, listing_id: int, exclude_purchase_id: int) -> list[date]:
        rows = self.query(
            "SELECT visit_date FROM purchases WHERE listing_id = ? AND id != ? "
            "AND visit_date != ''",
            (listing_id, exclude_purchase_id),
        )
        result = []
        for row in rows:
            try:
                result.append(date.fromisoformat(row["visit_date"]))
            except ValueError:
                continue
        return result

    def set_visit_date(self, purchase_id: int, visit: date) -> None:
        self.execute(
            "UPDATE purchases SET visit_date = ? WHERE id = ?",
            (visit.isoformat(), purchase_id),
        )

    # -------------------------------------------------------------- money
    def balance(self, user_id: int) -> int:
        row = self.one(
            "SELECT COALESCE(SUM(amount_stars), 0) AS total FROM ledger WHERE user_id = ?",
            (user_id,),
        )
        return int(row["total"]) if row else 0

    def ledger_of(self, user_id: int) -> list[dict]:
        return self.query(
            "SELECT * FROM ledger WHERE user_id = ? ORDER BY id DESC LIMIT 50", (user_id,)
        )

    def request_withdrawal(self, user_id: int, amount: int, details: str,
                           min_amount: int) -> tuple[bool, str]:
        if amount < min_amount:
            return False, f"Минимальная сумма вывода — {min_amount} ⭐."
        if amount > self.balance(user_id):
            return False, f"Недостаточно средств: ваш баланс {self.balance(user_id)} ⭐."
        self.execute(
            "INSERT INTO withdrawal_requests (user_id, amount_stars, details, created_at) "
            "VALUES (?,?,?,?)",
            (user_id, amount, details, now_iso()),
        )
        # Hold the funds immediately so they cannot be requested twice.
        self.execute(
            "INSERT INTO ledger (user_id, type, amount_stars, description, created_at) "
            "VALUES (?,?,?,?,?)",
            (user_id, "withdrawal_hold", -amount, "Заявка на вывод", now_iso()),
        )
        return True, "Заявка на вывод создана. Выплата делается вне Telegram после проверки."

    def set_withdrawal_status(self, request_id: int, status: str) -> None:
        request = self.one("SELECT * FROM withdrawal_requests WHERE id = ?", (request_id,))
        if not request or request["status"] != "pending":
            return
        self.execute(
            "UPDATE withdrawal_requests SET status = ? WHERE id = ?", (status, request_id)
        )
        if status == "rejected":
            self.execute(
                "INSERT INTO ledger (user_id, type, amount_stars, description, created_at) "
                "VALUES (?,?,?,?,?)",
                (request["user_id"], "withdrawal_refund", request["amount_stars"],
                 "Возврат по отклонённой заявке на вывод", now_iso()),
            )
        elif status == "paid":
            self.execute(
                "INSERT INTO ledger (user_id, type, amount_stars, description, created_at) "
                "VALUES (?,?,?,?,?)",
                (request["user_id"], "withdrawal_paid", 0,
                 "Вывод выплачен вне Telegram", now_iso()),
            )

    # ------------------------------------------------------------- reviews
    def add_review(self, purchase: dict, rating: int, text: str) -> None:
        self.execute(
            "INSERT OR REPLACE INTO reviews (purchase_id, buyer_id, listing_id, author_id, "
            "rating, text, created_at) VALUES (?,?,?,?,?,?,?)",
            (purchase["id"], purchase["buyer_id"], purchase["listing_id"],
             purchase["author_id"], rating, text, now_iso()),
        )

    def reviews(self, listing_id: int | None = None, author_id: int | None = None,
                limit: int = 20) -> list[dict]:
        sql = ("SELECT r.*, l.title AS listing_title, u.username AS buyer_username, "
               "u.first_name AS buyer_name FROM reviews r "
               "JOIN listings l ON l.id = r.listing_id JOIN users u ON u.id = r.buyer_id "
               "WHERE 1 = 1")
        params: list = []
        if listing_id is not None:
            sql += " AND r.listing_id = ?"
            params.append(listing_id)
        if author_id is not None:
            sql += " AND r.author_id = ?"
            params.append(author_id)
        return self.query(sql + " ORDER BY r.id DESC LIMIT ?", tuple(params + [limit]))

    # --------------------------------------------------------- managed bots
    def register_managed_bot(self, owner_user_id: int | None, bot_telegram_id: int | None,
                             username: str, name: str, token: str) -> int:
        existing = None
        if bot_telegram_id:
            existing = self.one(
                "SELECT id FROM managed_bots WHERE bot_telegram_id = ?", (bot_telegram_id,)
            )
        if existing:
            self.execute(
                "UPDATE managed_bots SET owner_user_id = ?, username = ?, name = ?, "
                "token = ? WHERE id = ?",
                (owner_user_id, username, name, token, existing["id"]),
            )
            return existing["id"]
        return self.execute(
            "INSERT INTO managed_bots (owner_user_id, bot_telegram_id, username, name, "
            "token, created_at) VALUES (?,?,?,?,?,?)",
            (owner_user_id, bot_telegram_id, username, name, token, now_iso()),
        )

    # ---------------------------------------------------------------- shops
    def create_shop(self, owner_id: int, name: str, template: str = "places",
                    managed_bot_id: int | None = None, description: str = "",
                    is_main_marketplace: bool = False) -> int:
        from .templates import is_valid_template
        if not is_valid_template(template):
            raise ValueError(f"Неизвестный шаблон магазина: {template}")
        return self.execute(
            "INSERT INTO shops (owner_id, managed_bot_id, template, name, "
            "description, is_main_marketplace, created_at) VALUES (?,?,?,?,?,?,?)",
            (owner_id, managed_bot_id, template, name, description,
             1 if is_main_marketplace else 0, now_iso()),
        )

    def shops(self, owner_id: int | None = None) -> list[dict]:
        sql = ("SELECT s.*, u.username AS owner_username, u.first_name AS owner_name, "
               "mb.username AS bot_username, "
               "(SELECT COUNT(*) FROM listings l WHERE l.shop_id = s.id) AS listings_count "
               "FROM shops s JOIN users u ON u.id = s.owner_id "
               "LEFT JOIN managed_bots mb ON mb.id = s.managed_bot_id")
        params: tuple = ()
        if owner_id is not None:
            sql += " WHERE s.owner_id = ?"
            params = (owner_id,)
        return self.query(sql + " ORDER BY s.is_main_marketplace DESC, s.id", params)

    def main_shop(self) -> dict | None:
        return self.one("SELECT * FROM shops WHERE is_main_marketplace = 1 LIMIT 1")

    def update_managed_bot_token(self, managed_bot_id: int, stored: str) -> None:
        self.execute("UPDATE managed_bots SET token = ? WHERE id = ?",
                     (stored, managed_bot_id))

    def active_managed_shops(self) -> list[dict]:
        """Personal shops whose child bot should be polling. Includes the
        encrypted token; callers must never log or display it."""
        return self.query(
            "SELECT s.id AS shop_id, s.name AS shop_name, s.owner_id, "
            "mb.id AS managed_bot_id, mb.username AS bot_username, "
            "mb.name AS bot_name, mb.token AS stored_token "
            "FROM shops s JOIN managed_bots mb ON mb.id = s.managed_bot_id "
            "WHERE s.is_active = 1 AND s.is_main_marketplace = 0 "
            "AND mb.token != '' ORDER BY s.id")

    def managed_bots_of(self, owner_user_id: int) -> list[dict]:
        return self.query(
            "SELECT id, bot_telegram_id, username, name, created_at FROM managed_bots "
            "WHERE owner_user_id = ? ORDER BY id DESC",
            (owner_user_id,),
        )
