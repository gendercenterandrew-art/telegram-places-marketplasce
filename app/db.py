"""SQLite storage layer (stdlib sqlite3). One file, no migrations framework:
schema is created with CREATE TABLE IF NOT EXISTS, which is enough for a
prototype and easy to read for contributors."""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from contextlib import contextmanager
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
CREATE TABLE IF NOT EXISTS regions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    country_id INTEGER NOT NULL REFERENCES countries(id),
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 100,
    is_active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(country_id, name)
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
CREATE TABLE IF NOT EXISTS partnership_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',  -- new | replied | closed
    admin_reply TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    replied_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS support_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',  -- new | replied | closed
    admin_reply TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    replied_at TEXT DEFAULT ''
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
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS referrals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inviter_id INTEGER NOT NULL REFERENCES users(id),
    invitee_id INTEGER UNIQUE NOT NULL REFERENCES users(id),
    code TEXT NOT NULL,
    bound_at TEXT NOT NULL,
    first_purchase_id INTEGER REFERENCES purchases(id),
    first_purchase_at TEXT DEFAULT '',
    suspicious INTEGER NOT NULL DEFAULT 0,
    suspicious_reason TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS campaign_awards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    purchase_id INTEGER REFERENCES purchases(id),
    referral_id INTEGER REFERENCES referrals(id),
    award_type TEXT NOT NULL,
    amount_stars INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'credited', -- credited|pending_review|rejected
    reason TEXT DEFAULT '',
    idempotency_key TEXT UNIQUE NOT NULL,
    meta_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    decided_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS crypto_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    buyer_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    amount TEXT NOT NULL,
    fiat TEXT NOT NULL DEFAULT 'USD',
    asset TEXT NOT NULL DEFAULT 'USDT',
    invoice_id INTEGER UNIQUE,
    pay_url TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending', -- pending|paid|expired
    created_at TEXT NOT NULL,
    paid_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS moderation_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    seller_id INTEGER NOT NULL REFERENCES users(id),
    amount_stars INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', -- pending|paid|expired
    telegram_payment_charge_id TEXT UNIQUE,
    created_at TEXT NOT NULL,
    paid_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS balance_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    snapshot_at TEXT NOT NULL,
    balance_stars INTEGER NOT NULL,
    bonus_stars INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(campaign_id, user_id)
);
"""


def _safe_photos(raw) -> list:
    try:
        value = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []
    return [str(v)[:2048] for v in value[:10]] if isinstance(value, list) else []


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._tx_depth = 0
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
        user_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(users)")}
        if "referral_code" not in user_cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN referral_code TEXT")
        if "referred_by_id" not in user_cols:
            self.conn.execute(
                "ALTER TABLE users ADD COLUMN referred_by_id INTEGER REFERENCES users(id)")
        ledger_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(ledger)")}
        if "idempotency_key" not in ledger_cols:
            self.conn.execute("ALTER TABLE ledger ADD COLUMN idempotency_key TEXT")
        if "campaign_id" not in ledger_cols:
            self.conn.execute(
                "ALTER TABLE ledger ADD COLUMN campaign_id INTEGER REFERENCES campaigns(id)")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_code "
            "ON users(referral_code) WHERE referral_code IS NOT NULL")
        for table, column, ddl in [
            ("orders", "list_price_stars", "INTEGER"),
            ("orders", "global_discount_percent", "REAL DEFAULT 0"),
            ("orders", "discount_funded_by", "TEXT DEFAULT ''"),
            ("purchases", "list_price_stars", "INTEGER"),
            ("purchases", "global_discount_percent", "REAL DEFAULT 0"),
            ("purchases", "discount_funded_by", "TEXT DEFAULT ''"),
            ("purchases", "platform_subsidy_stars", "INTEGER DEFAULT 0"),
            ("listings", "product_type", "TEXT DEFAULT 'digital'"),
            ("listings", "price_amount", "TEXT DEFAULT ''"),
            ("listings", "price_currency", "TEXT DEFAULT 'USD'"),
            ("users", "instagram", "TEXT DEFAULT ''"),
            ("users", "is_blocked", "INTEGER DEFAULT 0"),
            ("users", "block_reason", "TEXT DEFAULT ''"),
            ("shops", "instagram", "TEXT DEFAULT ''"),
            ("listings", "moderation_reason", "TEXT DEFAULT ''"),
            ("listings", "expedited_at", "TEXT DEFAULT ''"),
            ("listings", "expedited_paid_stars", "INTEGER DEFAULT 0"),
            ("users", "tiktok", "TEXT DEFAULT ''"),
            ("users", "youtube", "TEXT DEFAULT ''"),
            ("users", "telegram_channel", "TEXT DEFAULT ''"),
            ("users", "website", "TEXT DEFAULT ''"),
            ("shops", "tiktok", "TEXT DEFAULT ''"),
            ("shops", "youtube", "TEXT DEFAULT ''"),
            ("shops", "telegram_channel", "TEXT DEFAULT ''"),
            ("shops", "website", "TEXT DEFAULT ''"),
            ("cities", "region_id", "INTEGER REFERENCES regions(id)"),
            ("listings", "region_id", "INTEGER REFERENCES regions(id)"),
            ("listings", "locality_name", "TEXT DEFAULT ''"),
            ("listings", "best_time", "TEXT DEFAULT ''"),
            ("listings", "difficulty", "TEXT DEFAULT ''"),
            ("listings", "access_status", "TEXT DEFAULT ''"),
            ("listings", "is_verified", "INTEGER DEFAULT 0"),
            ("listings", "verified_at", "TEXT DEFAULT ''"),
            ("users", "is_author", "INTEGER DEFAULT 0"),
            ("users", "is_seller", "INTEGER DEFAULT 0"),
            ("users", "active_role", "TEXT DEFAULT ''"),
            ("listings", "views_count", "INTEGER DEFAULT 0"),
            ("listings", "visibility", "TEXT DEFAULT 'both'"),
            ("users", "language", "TEXT DEFAULT 'ru'"),
        ]:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        self.conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_ledger_idempotency "
            "ON ledger(idempotency_key) WHERE idempotency_key IS NOT NULL")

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
            if self._tx_depth == 0:
                self.conn.commit()
            return cur.lastrowid

    @contextmanager
    def transaction(self):
        """Atomic multi-statement write (balance/coupon/purchase races).

        The RLock is held for the whole transaction, so concurrent bot /
        child-bot / admin threads cannot interleave check-then-write steps.
        """
        with self._lock:
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield
                finally:
                    self._tx_depth -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield
            except BaseException:
                self.conn.rollback()
                raise
            else:
                self.conn.commit()
            finally:
                self._tx_depth = 0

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
        username = str(username or "")[:64]
        first_name = str(first_name or "")[:128]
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

    def upsert_user_with_created(self, telegram_id: int, username: str = "",
                                 first_name: str = "") -> tuple[dict, bool]:
        existed = self.one("SELECT id FROM users WHERE telegram_id = ?",
                           (telegram_id,)) is not None
        return self.upsert_user(telegram_id, username, first_name), not existed

    def ensure_referral_code(self, user_id: int) -> str:
        with self.transaction():
            user = self.one("SELECT * FROM users WHERE id = ?", (user_id,))
            if not user:
                raise ValueError("user not found")
            if user.get("referral_code"):
                return user["referral_code"]
            for _ in range(20):
                code = secrets.token_hex(5)  # 10 hex chars, ref_<code> in link
                try:
                    self.execute(
                        "UPDATE users SET referral_code = ? WHERE id = ?",
                        (code, user_id))
                    return code
                except Exception:
                    continue
            raise RuntimeError("could not allocate referral code")

    def user_by_referral_code(self, code: str) -> dict | None:
        return self.one("SELECT * FROM users WHERE referral_code = ?",
                        (str(code or "").strip().lower(),))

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

    def regions(self, country_id: int, active_only: bool = True) -> list[dict]:
        where = "AND is_active = 1" if active_only else ""
        return self.query(
            f"SELECT * FROM regions WHERE country_id = ? {where} "
            "ORDER BY sort_order, name", (country_id,))

    def ensure_region(self, country_id: int, name: str,
                      sort_order: int = 100) -> dict:
        name = str(name or "").strip()[:120]
        existing = self.one(
            "SELECT * FROM regions WHERE country_id = ? AND name = ?",
            (country_id, name))
        if existing:
            return existing
        rid = self.execute(
            "INSERT INTO regions (country_id, name, sort_order) VALUES (?,?,?)",
            (country_id, name, sort_order))
        return self.one("SELECT * FROM regions WHERE id = ?", (rid,))

    def ensure_city(self, country_id: int, name: str,
                    region_id: int | None = None) -> dict:
        """City or village entered by the author: reuse or create so the
        listing is browsable in the catalog under that locality."""
        name = str(name or "").strip()[:120]
        existing = self.one(
            "SELECT * FROM cities WHERE country_id = ? AND lower(name) = lower(?)",
            (country_id, name))
        if existing:
            if region_id and not existing.get("region_id"):
                self.execute("UPDATE cities SET region_id = ? WHERE id = ?",
                             (region_id, existing["id"]))
                existing = self.one("SELECT * FROM cities WHERE id = ?",
                                    (existing["id"],))
            return existing
        cid = self.execute(
            "INSERT INTO cities (country_id, region_id, name, sort_order) "
            "VALUES (?,?,?,100)", (country_id, region_id, name))
        return self.one("SELECT * FROM cities WHERE id = ?", (cid,))

    def approved_count(self, column: str, value: int,
                       shop_id: int | None = None,
                       city_id: int | None = None,
                       category_ids: set[int] | None = None) -> int:
        if column not in ("country_id", "region_id", "city_id", "category_id"):
            raise ValueError("bad count column")
        sql = ("SELECT COUNT(*) AS n FROM listings WHERE status = 'approved' "
               f"AND {column} = ?")
        params: list = [value]
        if shop_id is not None:
            sql += " AND shop_id = ?"; params.append(shop_id)
        if city_id is not None:
            sql += " AND city_id = ?"; params.append(city_id)
        row = self.one(sql, tuple(params))
        n = row["n"] if row else 0
        if category_ids is not None:
            rows = self.query(
                "SELECT category_id FROM listings WHERE status = 'approved' "
                f"AND {column} = ?" + (" AND shop_id = ?" if shop_id is not None else "")
                + (" AND city_id = ?" if city_id is not None else ""), tuple(params))
            n = sum(1 for r in rows if r["category_id"] in category_ids)
        return n

    def set_listing_verified(self, listing_id: int, verified: bool) -> dict | None:
        self.execute(
            "UPDATE listings SET is_verified = ?, verified_at = ? WHERE id = ?",
            (1 if verified else 0, now_iso() if verified else "", listing_id))
        return self.listing(listing_id)

    def increment_listing_views(self, listing_id: int) -> None:
        self.execute(
            "UPDATE listings SET views_count = COALESCE(views_count,0) + 1 "
            "WHERE id = ?", (listing_id,))

    def listing_last_review_at(self, listing_id: int) -> str:
        row = self.one(
            "SELECT MAX(created_at) AS at FROM reviews WHERE listing_id = ?",
            (listing_id,))
        return (row or {}).get("at") or ""

    def author_analytics(self, author_id: int,
                         product_types: tuple | None = None) -> list[dict]:
        """Per-listing revenue/views/rating/dates for author/seller cabinet."""
        sql = (
            "SELECT l.*, "
            "(SELECT COUNT(*) FROM purchases p WHERE p.listing_id = l.id) AS sales, "
            "(SELECT COALESCE(SUM(p.amount_stars),0) FROM purchases p "
            " WHERE p.listing_id = l.id) AS revenue_stars, "
            "(SELECT COALESCE(SUM(p.author_amount_stars),0) FROM purchases p "
            " WHERE p.listing_id = l.id) AS author_income_stars, "
            "(SELECT COUNT(*) FROM reviews r WHERE r.listing_id = l.id) AS reviews_count, "
            "(SELECT AVG(r.rating) FROM reviews r WHERE r.listing_id = l.id) AS avg_rating, "
            "(SELECT MAX(r.created_at) FROM reviews r WHERE r.listing_id = l.id) AS last_review_at, "
            "(SELECT MAX(p.created_at) FROM purchases p WHERE p.listing_id = l.id) AS last_sale_at "
            "FROM listings l WHERE l.author_id = ?")
        params: list = [author_id]
        if product_types:
            sql += (" AND COALESCE(l.product_type,'digital') IN ("
                    + ",".join("?" for _ in product_types) + ")")
            params += list(product_types)
        rows = self.query(sql, tuple(params))
        for row in rows:
            views = int(row.get("views_count") or 0)
            row["views_count"] = views
            row["conversion"] = (row["sales"] / views) if views else None
            row["photos"] = _safe_photos(row.get("photo_urls"))
        return rows

    def balance_summary(self, user_id: int) -> dict:
        """Available / on hold (pending withdrawals) / total earned."""
        available = self.balance(user_id)
        hold = self.one(
            "SELECT COALESCE(SUM(amount_stars),0) AS n FROM withdrawal_requests "
            "WHERE user_id = ? AND status = 'pending'", (user_id,))
        earned = self.one(
            "SELECT COALESCE(SUM(amount_stars),0) AS n FROM ledger "
            "WHERE user_id = ? AND amount_stars > 0 "
            "AND type NOT LIKE '%expense%'", (user_id,))
        sales = self.one(
            "SELECT COALESCE(SUM(author_amount_stars),0) AS n, COUNT(*) AS c "
            "FROM purchases WHERE author_id = ?", (user_id,))
        return {"available_stars": available,
                "hold_stars": int((hold or {}).get("n") or 0),
                "total_earned_stars": int((earned or {}).get("n") or 0),
                "sales_income_stars": int((sales or {}).get("n") or 0),
                "sales_count": int((sales or {}).get("c") or 0)}

    def set_user_role(self, user_id: int, role: str) -> dict | None:
        if role not in ("author", "seller"):
            raise ValueError("bad role")
        column = "is_author" if role == "author" else "is_seller"
        self.execute(
            f"UPDATE users SET {column} = 1, active_role = ? WHERE id = ?",
            (role, user_id))
        return self.one("SELECT * FROM users WHERE id = ?", (user_id,))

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
                 shop_id: int | None = None,
                 visibility_scope=None) -> list[dict]:
        # visibility_scope: None = internal/no filter, "main" = main
        # marketplace showcase (main+both), int = that personal shop
        # (its personal+both listings only)."""
        sql = ("SELECT l.*, c.name AS city_name, co.name AS country_name, "
               "co.flag AS country_flag, rg.name AS region_name, cat.name AS category_name, cat.slug AS category_slug, "
               "u.username AS author_username, u.first_name AS author_name, "
               "u.instagram AS author_instagram, u.tiktok AS author_tiktok, "
               "u.youtube AS author_youtube, "
               "u.telegram_channel AS author_telegram_channel, "
               "u.website AS author_website "
               "FROM listings l "
               "JOIN countries co ON co.id = l.country_id "
               "LEFT JOIN cities c ON c.id = l.city_id LEFT JOIN regions rg ON rg.id = l.region_id "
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
        if visibility_scope == "main":
            sql += " AND COALESCE(l.visibility,'both') IN ('main','both')"
        elif isinstance(visibility_scope, int):
            sql += (" AND l.shop_id = ? AND "
                    "COALESCE(l.visibility,'both') IN ('personal','both')")
            params.append(visibility_scope)
        order = (" ORDER BY (l.expedited_at != '') DESC, l.expedited_at ASC, l.id ASC"
                 if status == "pending" else " ORDER BY l.id DESC")
        rows = self.query(sql + order, tuple(params))
        if category_ids is not None:
            rows = [r for r in rows if r["category_id"] in category_ids]
        for row in rows:
            row["photos"] = _safe_photos(row.get("photo_urls"))
        return rows

    def listing(self, listing_id: int) -> dict | None:
        rows = self.query(
            "SELECT l.*, c.name AS city_name, co.name AS country_name, "
            "co.flag AS country_flag, co.min_price_stars AS country_min_price, rg.name AS region_name, "
            "cat.name AS category_name, cat.slug AS category_slug, "
            "u.username AS author_username, u.first_name AS author_name, "
            "u.instagram AS author_instagram, u.tiktok AS author_tiktok, "
            "u.youtube AS author_youtube, "
            "u.telegram_channel AS author_telegram_channel, "
            "u.website AS author_website "
            "FROM listings l JOIN countries co ON co.id = l.country_id "
            "LEFT JOIN cities c ON c.id = l.city_id LEFT JOIN regions rg ON rg.id = l.region_id "
            "JOIN categories cat ON cat.id = l.category_id "
            "JOIN users u ON u.id = l.author_id WHERE l.id = ?",
            (listing_id,),
        )
        if not rows:
            return None
        row = rows[0]
        row["photos"] = _safe_photos(row.get("photo_urls"))
        return row

    _LISTING_COLUMNS = {
        "author_id", "shop_id", "country_id", "city_id", "category_id",
        "title", "district", "description", "price_stars",
        "coordinates_text", "full_details", "photo_urls", "status",
        "created_at", "product_type", "price_amount", "price_currency",
        "moderation_reason", "expedited_at", "expedited_paid_stars",
        "region_id", "locality_name", "best_time", "difficulty",
        "access_status", "is_verified", "verified_at", "visibility", "views_count",
    }

    def create_listing(self, **fields) -> int:
        unknown = set(fields) - self._LISTING_COLUMNS
        if unknown:
            raise ValueError(f"unknown listing fields: {sorted(unknown)}")
        if fields.get("status", "pending") not in (
                "pending", "approved", "rejected", "hidden"):
            raise ValueError("bad listing status")
        if fields.get("product_type", "digital") not in (
                "digital", "physical", "service"):
            raise ValueError("bad product type")
        fields.setdefault("status", "pending")
        fields.setdefault("created_at", now_iso())
        if isinstance(fields.get("photo_urls"), list):
            fields["photo_urls"] = json.dumps(fields["photo_urls"])
        columns = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        return self.execute(
            f"INSERT INTO listings ({columns}) VALUES ({marks})", tuple(fields.values())
        )

    # ---------------------------------------------------------- moderation
    def set_user_instagram(self, user_id: int, instagram: str) -> None:
        self.set_user_social(user_id, "instagram", instagram)

    def set_user_social(self, user_id: int, field: str, value: str) -> None:
        if field not in ("instagram", "tiktok", "youtube",
                         "telegram_channel", "website"):
            raise ValueError("bad social field")
        with self.transaction():
            self.execute(f"UPDATE users SET {field} = ? WHERE id = ?",
                         (value, user_id))
            self.execute(f"UPDATE shops SET {field} = ? WHERE owner_id = ?",
                         (value, user_id))

    def moderation_queue(self) -> list[dict]:
        """Pending listings, paid-expedited first (FIFO within groups)."""
        return self.listings(status="pending")

    def moderate_listing(self, listing_id: int, *, status: str | None = None,
                         product_type: str | None = None,
                         category_id: int | None = None,
                         reason: str = "") -> dict | None:
        """Move/reject/block/approve a listing; returns updated listing."""
        if status is not None and status not in (
                "pending", "approved", "rejected", "hidden", "blocked"):
            raise ValueError("bad listing status")
        if product_type is not None and product_type not in (
                "digital", "physical", "service"):
            raise ValueError("bad product type")
        with self.transaction():
            listing = self.listing(listing_id)
            if not listing:
                return None
            sets, params = [], []
            if status is not None:
                sets.append("status = ?"); params.append(status)
            if product_type is not None:
                sets.append("product_type = ?"); params.append(product_type)
            if category_id is not None:
                if not self.one("SELECT id FROM categories WHERE id = ?",
                                (category_id,)):
                    raise ValueError("category not found")
                sets.append("category_id = ?"); params.append(category_id)
            sets.append("moderation_reason = ?")
            params.append(str(reason or "")[:500])
            params.append(listing_id)
            self.execute(f"UPDATE listings SET {', '.join(sets)} WHERE id = ?",
                         tuple(params))
            return self.listing(listing_id)

    def set_seller_blocked(self, user_id: int, blocked: bool,
                           reason: str = "") -> dict | None:
        with self.transaction():
            user = self.one("SELECT * FROM users WHERE id = ?", (user_id,))
            if not user:
                return None
            self.execute(
                "UPDATE users SET is_blocked = ?, block_reason = ? WHERE id = ?",
                (1 if blocked else 0, str(reason or "")[:500] if blocked else "",
                 user_id))
            if blocked:
                self.execute(
                    "UPDATE listings SET status = 'blocked', "
                    "moderation_reason = ? WHERE author_id = ? "
                    "AND status IN ('pending','approved')",
                    (str(reason or "")[:500], user_id))
            return self.one("SELECT * FROM users WHERE id = ?", (user_id,))

    def create_moderation_payment(self, listing_id: int, seller_id: int,
                                  amount_stars: int) -> dict:
        with self.transaction():
            existing = self.one(
                "SELECT * FROM moderation_payments WHERE listing_id = ? "
                "AND status = 'paid' ORDER BY id DESC", (listing_id,))
            if existing:
                return existing
            pid = self.execute(
                "INSERT INTO moderation_payments (listing_id, seller_id, "
                "amount_stars, created_at) VALUES (?,?,?,?)",
                (listing_id, seller_id, int(amount_stars), now_iso()))
            return self.one("SELECT * FROM moderation_payments WHERE id = ?",
                            (pid,))

    def moderation_payment(self, payment_id: int) -> dict | None:
        return self.one(
            "SELECT mp.*, u.telegram_id AS seller_telegram_id, "
            "l.title AS listing_title, l.status AS listing_status "
            "FROM moderation_payments mp JOIN users u ON u.id = mp.seller_id "
            "JOIN listings l ON l.id = mp.listing_id WHERE mp.id = ?",
            (payment_id,))

    def mark_moderation_payment_paid(self, payment_id: int,
                                     charge_id: str) -> tuple[dict | None, bool]:
        """Idempotent: (payment, newly_paid). Raises listing in queue."""
        with self.transaction():
            payment = self.moderation_payment(payment_id)
            if not payment:
                return None, False
            if payment["status"] == "paid":
                return payment, False
            dupe = self.one(
                "SELECT id FROM moderation_payments "
                "WHERE telegram_payment_charge_id = ?", (charge_id,))
            if dupe:
                return self.moderation_payment(dupe["id"]), False
            self.execute(
                "UPDATE moderation_payments SET status = 'paid', "
                "telegram_payment_charge_id = ?, paid_at = ? WHERE id = ? "
                "AND status = 'pending'",
                (charge_id, now_iso(), payment_id))
            self.execute(
                "UPDATE listings SET expedited_at = ?, "
                "expedited_paid_stars = ? WHERE id = ?",
                (now_iso(), payment["amount_stars"], payment["listing_id"]))
            return self.moderation_payment(payment_id), True

    # -------------------------------------------------------------- promos
    def promo_by_code(self, code: str) -> dict | None:
        return self.one(
            "SELECT * FROM promocodes WHERE upper(code) = upper(?) AND is_active = 1",
            (code.strip(),),
        )


    def activate_promo(self, user_id: int, code: str) -> tuple[dict | None, str]:
        code = str(code or "").strip()[:64]
        with self.transaction():
            promo = self.promo_by_code(code)
            if not promo or not (1 <= promo["discount_percent"] <= 90):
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
                     shop_id: int | None = None,
                     list_price_stars: int | None = None,
                     global_discount_percent: float = 0,
                     discount_funded_by: str = "") -> dict:
        """Pending reservation created when the buyer taps Buy.

        Validates amount, listing state and coupon ownership atomically:
        a coupon can be held by only one pending order, and only by its
        owner. A new order for the same buyer+listing replaces the old one.
        Raises ValueError on invalid input.
        """
        amount_stars = int(amount_stars)
        if not (1 <= amount_stars <= 1_000_000):
            raise ValueError("bad amount")
        ttl_minutes = min(1440, max(1, int(ttl_minutes)))
        now = now or datetime.now(timezone.utc)
        with self.transaction():
            listing = self.one("SELECT * FROM listings WHERE id = ?", (listing_id,))
            if not listing or listing["status"] != "approved":
                raise ValueError("listing unavailable")
            if shop_id is None:
                shop_id = listing["shop_id"]
            elif listing["shop_id"] != shop_id:
                raise ValueError("listing belongs to another shop")
            self.execute(
                "UPDATE orders SET status = 'cancelled' WHERE buyer_id = ? "
                "AND listing_id = ? AND status = 'pending'",
                (buyer_id, listing_id),
            )
            if user_promo_id is not None:
                coupon = self.one(
                    "SELECT up.id, p.code, p.discount_percent, p.max_uses, "
                    "p.used_count, p.expires_at FROM user_promos up "
                    "JOIN promocodes p ON p.id = up.promo_id "
                    "WHERE up.id = ? AND up.user_id = ? AND up.used_at = '' "
                    "AND p.is_active = 1",
                    (user_promo_id, buyer_id),
                )
                if not coupon:
                    raise ValueError("coupon not owned or already used")
                if coupon["expires_at"] and \
                        coupon["expires_at"] < date.today().isoformat():
                    raise ValueError("coupon expired")
                if coupon["max_uses"] and coupon["used_count"] >= coupon["max_uses"]:
                    raise ValueError("coupon limit reached")
                held = self.one(
                    "SELECT id FROM orders WHERE status = 'pending' "
                    "AND user_promo_id = ?", (user_promo_id,))
                if held:
                    raise ValueError("coupon already held by another order")
                promo_code = coupon["code"]
            expires = now + timedelta(minutes=ttl_minutes)
            order_id = self.execute(
                "INSERT INTO orders (buyer_id, listing_id, amount_stars, promo_code, "
                "user_promo_id, intended_visit_date, status, expires_at, created_at, "
                "shop_id, list_price_stars, global_discount_percent, "
                "discount_funded_by) VALUES (?,?,?,?,?,?, 'pending', ?, ?, ?, ?, ?, ?)",
                (buyer_id, listing_id, amount_stars, promo_code, user_promo_id,
                 intended_visit_date, expires.isoformat(timespec="seconds"),
                 now.isoformat(timespec="seconds"), shop_id,
                 list_price_stars or amount_stars,
                 float(global_discount_percent or 0), discount_funded_by),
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
        """Sweep: cancel overdue pending orders, return them for notification."""
        now = now or datetime.now(timezone.utc)
        with self.transaction():
            rows = self.query(
                "SELECT o.*, l.title AS listing_title, u.telegram_id AS buyer_telegram_id "
                "FROM orders o JOIN listings l ON l.id = o.listing_id "
                "JOIN users u ON u.id = o.buyer_id "
                "WHERE o.status = 'pending' AND o.expires_at <= ?"
                + (" AND o.shop_id = ?" if shop_id is not None else ""),
                (now.isoformat(timespec="seconds"),)
                + ((shop_id,) if shop_id is not None else ()),
            )
            expired = []
            for row in rows:
                with self._lock:
                    cur = self.conn.execute(
                        "UPDATE orders SET status = 'expired' "
                        "WHERE id = ? AND status = 'pending'", (row["id"],))
                if cur.rowcount:
                    row["status"] = "expired"
                    expired.append(row)
            return expired

    def mark_order_notified(self, order_id: int) -> None:
        self.execute(
            "UPDATE orders SET notified_at = ? WHERE id = ?", (now_iso(), order_id)
        )


    def mark_order_paid(self, order_id: int) -> bool:
        """Atomically claim a pending order; False if already paid/closed."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE orders SET status = 'paid' "
                "WHERE id = ? AND status = 'pending'", (order_id,))
            if self._tx_depth == 0:
                self.conn.commit()
            return cur.rowcount > 0


    def record_purchase(self, *, buyer_id: int, listing: dict, amount_stars: int,
                        commission: int, author_amount: int, promo_code: str = "",
                        charge_id: str | None = None, payload: str = "",
                        user_promo_id: int | None = None,
                        list_price_stars: int | None = None,
                        global_discount_percent: float = 0,
                        discount_funded_by: str = "",
                        platform_subsidy_stars: int = 0) -> tuple[int, bool]:
        """Insert purchase + author ledger credit atomically.

        Idempotent on telegram_payment_charge_id; amounts must add up.
        Returns (purchase_id, created).
        """
        amount_stars, commission, author_amount = (
            int(amount_stars), int(commission), int(author_amount))
        platform_subsidy_stars = max(0, int(platform_subsidy_stars or 0))
        if amount_stars < 1 or commission < 0 or author_amount < 0 \
                or commission + author_amount != amount_stars + platform_subsidy_stars:
            raise ValueError("purchase amounts do not add up")
        with self.transaction():
            if charge_id:
                existing = self.one(
                    "SELECT id FROM purchases WHERE telegram_payment_charge_id = ?",
                    (charge_id,))
                if existing:
                    return existing["id"], False
            try:
                purchase_id = self.execute(
                    "INSERT INTO purchases (buyer_id, listing_id, author_id, amount_stars, "
                    "commission_stars, author_amount_stars, promo_code, "
                    "telegram_payment_charge_id, payload, created_at, "
                    "list_price_stars, global_discount_percent, "
                    "discount_funded_by, platform_subsidy_stars) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (buyer_id, listing["id"], listing["author_id"], amount_stars,
                     commission, author_amount, promo_code, charge_id, payload,
                     now_iso(), list_price_stars or amount_stars,
                     float(global_discount_percent or 0), discount_funded_by,
                     platform_subsidy_stars),
                )
            except sqlite3.IntegrityError:
                if charge_id:
                    existing = self.one(
                        "SELECT id FROM purchases "
                        "WHERE telegram_payment_charge_id = ?", (charge_id,))
                    if existing:
                        return existing["id"], False
                raise
            self.execute(
                "INSERT INTO ledger (user_id, type, amount_stars, description, "
                "purchase_id, created_at) VALUES (?,?,?,?,?,?)",
                (listing["author_id"], "sale", author_amount,
                 f"Продажа: {str(listing['title'])[:120]}", purchase_id, now_iso()),
            )
            if promo_code:
                self.execute(
                    "UPDATE promocodes SET used_count = used_count + 1 "
                    "WHERE upper(code) = upper(?)", (promo_code,))
            if user_promo_id:
                # Only the owner's still-unused coupon is consumed.
                self.execute(
                    "UPDATE user_promos SET used_at = ? "
                    "WHERE id = ? AND user_id = ? AND used_at = ''",
                    (now_iso(), user_promo_id, buyer_id))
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
        amount = int(amount)
        details = str(details or "").strip()[:500]
        if not details:
            return False, "Укажите реквизиты для выплаты."
        with self.transaction():
            if amount < max(1, int(min_amount)):
                return False, f"Минимальная сумма вывода — {min_amount} ⭐."
            balance = self.balance(user_id)
            if amount > balance:
                return False, f"Недостаточно средств: ваш баланс {balance} ⭐."
            self.execute(
                "INSERT INTO withdrawal_requests (user_id, amount_stars, details, "
                "created_at) VALUES (?,?,?,?)",
                (user_id, amount, details, now_iso()),
            )
            # Hold the funds in the same transaction: no double-spend race.
            self.execute(
                "INSERT INTO ledger (user_id, type, amount_stars, description, "
                "created_at) VALUES (?,?,?,?,?)",
                (user_id, "withdrawal_hold", -amount, "Заявка на вывод", now_iso()),
            )
            return True, "Заявка на вывод создана. Выплата делается вне Telegram после проверки."


    def set_withdrawal_status(self, request_id: int, status: str) -> None:
        if status not in ("paid", "rejected"):
            return
        with self.transaction():
            request = self.one(
                "SELECT * FROM withdrawal_requests WHERE id = ?", (request_id,))
            if not request or request["status"] != "pending":
                return
            with self._lock:
                cur = self.conn.execute(
                    "UPDATE withdrawal_requests SET status = ? "
                    "WHERE id = ? AND status = 'pending'", (status, request_id))
            if not cur.rowcount:
                return
            if status == "rejected":
                self.execute(
                    "INSERT INTO ledger (user_id, type, amount_stars, description, "
                    "created_at) VALUES (?,?,?,?,?)",
                    (request["user_id"], "withdrawal_refund",
                     request["amount_stars"],
                     "Возврат по отклонённой заявке на вывод", now_iso()),
                )
            else:
                self.execute(
                    "INSERT INTO ledger (user_id, type, amount_stars, description, "
                    "created_at) VALUES (?,?,?,?,?)",
                    (request["user_id"], "withdrawal_paid", 0,
                     "Вывод выплачен вне Telegram", now_iso()),
                )


    def add_review(self, purchase: dict, rating: int, text: str) -> None:
        rating = int(rating)
        if not (1 <= rating <= 5):
            raise ValueError("rating must be 1..5")
        self.execute(
            "INSERT OR REPLACE INTO reviews (purchase_id, buyer_id, listing_id, "
            "author_id, rating, text, created_at) VALUES (?,?,?,?,?,?,?)",
            (purchase["id"], purchase["buyer_id"], purchase["listing_id"],
             purchase["author_id"], rating, str(text or "")[:500], now_iso()),
        )

    def listing_rating(self, listing_id: int) -> tuple[float | None, int]:
        row = self.one(
            "SELECT AVG(rating) AS avg_rating, COUNT(*) AS n "
            "FROM reviews WHERE listing_id = ?", (listing_id,))
        if not row or not row["n"]:
            return None, 0
        return float(row["avg_rating"]), int(row["n"])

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


    # ------------------------------------------------------- partnership
    def add_partnership_proposal(self, user_id: int, text: str) -> int:
        text = str(text or "").strip()[:1000]
        if not text:
            raise ValueError("empty proposal")
        return self.execute(
            "INSERT INTO partnership_proposals (user_id, text, created_at) "
            "VALUES (?,?,?)", (user_id, text, now_iso()))

    def partnership_proposals(self, limit: int = 100) -> list[dict]:
        return self.query(
            "SELECT pp.*, u.username, u.first_name, u.telegram_id "
            "FROM partnership_proposals pp JOIN users u ON u.id = pp.user_id "
            "ORDER BY pp.id DESC LIMIT ?", (limit,))

    def reply_partnership_proposal(self, proposal_id: int, reply: str) -> dict | None:
        proposal = self.one(
            "SELECT pp.*, u.telegram_id FROM partnership_proposals pp "
            "JOIN users u ON u.id = pp.user_id WHERE pp.id = ?", (proposal_id,))
        if not proposal:
            return None
        self.execute(
            "UPDATE partnership_proposals SET status = 'replied', "
            "admin_reply = ?, replied_at = ? WHERE id = ?",
            (str(reply or "")[:2000], now_iso(), proposal_id))
        return proposal

    # ----------------------------------------------------------- support
    def add_support_request(self, user_id: int, text: str) -> int:
        text = str(text or "").strip()[:1000]
        if not text:
            raise ValueError("empty support request")
        return self.execute(
            "INSERT INTO support_requests (user_id, text, created_at) "
            "VALUES (?,?,?)", (user_id, text, now_iso()))

    def support_requests(self, limit: int = 100) -> list[dict]:
        return self.query(
            "SELECT sr.*, u.username, u.first_name, u.telegram_id "
            "FROM support_requests sr JOIN users u ON u.id = sr.user_id "
            "ORDER BY sr.id DESC LIMIT ?", (limit,))

    def reply_support_request(self, request_id: int, reply: str) -> dict | None:
        request = self.one(
            "SELECT sr.*, u.telegram_id FROM support_requests sr "
            "JOIN users u ON u.id = sr.user_id WHERE sr.id = ?", (request_id,))
        if not request:
            return None
        self.execute(
            "UPDATE support_requests SET status = 'replied', "
            "admin_reply = ?, replied_at = ? WHERE id = ?",
            (str(reply or "")[:2000], now_iso(), request_id))
        return request
