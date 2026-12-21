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
CREATE TABLE IF NOT EXISTS free_claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    claimer_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'pending', -- pending | taken | closed
    created_at TEXT NOT NULL,
    UNIQUE(listing_id, claimer_id)
);
CREATE TABLE IF NOT EXISTS escrow_deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    buyer_id INTEGER NOT NULL REFERENCES users(id),
    seller_id INTEGER NOT NULL REFERENCES users(id),
    amount_stars INTEGER NOT NULL,
    commission_stars INTEGER NOT NULL DEFAULT 0,
    seller_amount_stars INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending_payment',
    -- pending_payment|held|delivered|confirmed|disputed|released|refunded|split|cancelled
    telegram_payment_charge_id TEXT UNIQUE,
    secret_delivered INTEGER NOT NULL DEFAULT 0,
    paid_at TEXT DEFAULT '',
    delivered_at TEXT DEFAULT '',
    confirmed_at TEXT DEFAULT '',
    release_at TEXT DEFAULT '',
    dispute_by_id INTEGER REFERENCES users(id),
    dispute_reason TEXT DEFAULT '',
    admin_decision TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_custom_socials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_a_id INTEGER NOT NULL REFERENCES users(id),
    user_b_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER REFERENCES listings(id),
    created_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    UNIQUE(user_a_id, user_b_id, listing_id)
);
CREATE TABLE IF NOT EXISTS relay_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    sender_id INTEGER NOT NULL REFERENCES users(id),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_blocks (
    blocker_id INTEGER NOT NULL REFERENCES users(id),
    blocked_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    PRIMARY KEY(blocker_id, blocked_id)
);
CREATE TABLE IF NOT EXISTS verification_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    about TEXT NOT NULL DEFAULT '',
    socials TEXT NOT NULL DEFAULT '',
    docs_links TEXT NOT NULL DEFAULT '',
    price_stars INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending_review',
    charge_id TEXT UNIQUE,
    decision_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter_id INTEGER NOT NULL REFERENCES users(id),
    target_type TEXT NOT NULL DEFAULT 'listing',
    target_id INTEGER NOT NULL DEFAULT 0,
    target_user_id INTEGER REFERENCES users(id),
    category TEXT NOT NULL DEFAULT 'other',
    priority INTEGER NOT NULL DEFAULT 2,
    text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    decision TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS favorites (
    user_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    price_stars_at_add INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY(user_id, listing_id)
);
CREATE TABLE IF NOT EXISTS saved_searches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    city_id INTEGER REFERENCES cities(id),
    category_id INTEGER REFERENCES categories(id),
    keyword TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS author_subscriptions (
    subscriber_id INTEGER NOT NULL REFERENCES users(id),
    author_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    PRIMARY KEY(subscriber_id, author_id)
);
CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    buyer_id INTEGER NOT NULL REFERENCES users(id),
    amount_stars INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    counter_stars INTEGER NOT NULL DEFAULT 0,
    order_id INTEGER REFERENCES orders(id),
    expires_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS listing_holds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'active',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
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
            ("listings", "is_free", "INTEGER DEFAULT 0"),
            ("listings", "latitude", "REAL"),
            ("listings", "longitude", "REAL"),
            ("listings", "taken_at", "TEXT DEFAULT ''"),
            ("listings", "taken_by_id",
             "INTEGER REFERENCES users(id)"),
            ("listings", "is_escrow", "INTEGER DEFAULT 0"),
            ("listings", "secret_text", "TEXT DEFAULT ''"),
            ("listings", "secret_photo", "TEXT DEFAULT ''"),
            ("listings", "secret_release", "TEXT DEFAULT 'on_payment'"),
            ("users", "profile_emoji", "TEXT DEFAULT ''"),
            ("users", "custom_emoji_id", "TEXT DEFAULT ''"),
            ("users", "profile_sticker_id", "TEXT DEFAULT ''"),
            ("users", "is_verified", "INTEGER DEFAULT 0"),
            ("users", "verified_at", "TEXT DEFAULT ''"),
            ("listings", "promoted_until", "TEXT DEFAULT ''"),
            ("listings", "promotion_charge_id", "TEXT DEFAULT ''"),
            ("users", "notify_enabled", "INTEGER DEFAULT 1"),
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
        escrow_hold = self.one(
            "SELECT COALESCE(SUM(seller_amount_stars),0) AS n "
            "FROM escrow_deals WHERE seller_id = ? AND status IN "
            "('held','delivered','confirmed','disputed')", (user_id,))
        return {"available_stars": available,
                "hold_stars": int((hold or {}).get("n") or 0),
                "escrow_hold_stars": int((escrow_hold or {}).get("n") or 0),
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
        if status == "approved":
            sql += " AND COALESCE(l.taken_at, '') = ''"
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
            "u.website AS author_website, "
            "COALESCE(u.is_verified, 0) AS author_verified, "
            "COALESCE(u.profile_emoji, '') AS author_profile_emoji, "
            "COALESCE(u.custom_emoji_id, '') AS author_custom_emoji_id "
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
        "is_free", "latitude", "longitude", "taken_at", "taken_by_id",
        "is_escrow", "secret_text", "secret_photo", "secret_release",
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

    # ------------------------------------------------------ free giveaways
    def create_free_claim(self, listing_id: int,
                          claimer_id: int) -> tuple[dict | None, str]:
        """'Забрать' a free listing. Returns (claim, error). Idempotent
        per claimer; personal contacts are never exchanged here."""
        with self.transaction():
            listing = self.listing(listing_id)
            if not listing or listing["status"] != "approved" \
                    or not listing.get("is_free"):
                return None, "Объявление недоступно или не бесплатное."
            if listing.get("taken_at"):
                return None, "Уже забрали 🎁"
            if listing["author_id"] == claimer_id:
                return None, "Это ваше собственное объявление."
            existing = self.one(
                "SELECT * FROM free_claims WHERE listing_id = ? "
                "AND claimer_id = ?", (listing_id, claimer_id))
            if existing:
                return existing, ""
            claim_id = self.execute(
                "INSERT INTO free_claims (listing_id, claimer_id, created_at) "
                "VALUES (?,?,?)", (listing_id, claimer_id, now_iso()))
            return self.one("SELECT * FROM free_claims WHERE id = ?",
                            (claim_id,)), ""

    def free_claim(self, claim_id: int) -> dict | None:
        return self.one(
            "SELECT fc.*, l.title AS listing_title, l.author_id AS seller_id, "
            "su.telegram_id AS seller_telegram_id, "
            "cu.telegram_id AS claimer_telegram_id "
            "FROM free_claims fc JOIN listings l ON l.id = fc.listing_id "
            "JOIN users su ON su.id = l.author_id "
            "JOIN users cu ON cu.id = fc.claimer_id WHERE fc.id = ?",
            (claim_id,))

    def mark_listing_taken(self, listing_id: int, seller_id: int,
                           taken_by_id: int | None = None) -> bool:
        """Seller marks a free item as taken; it leaves catalog/nearby."""
        with self.transaction():
            listing = self.listing(listing_id)
            if not listing or listing["author_id"] != seller_id \
                    or listing.get("taken_at"):
                return False
            self.execute(
                "UPDATE listings SET taken_at = ?, taken_by_id = ?, "
                "status = 'hidden' WHERE id = ?",
                (now_iso(), taken_by_id, listing_id))
            self.execute(
                "UPDATE free_claims SET status = CASE WHEN claimer_id = ? "
                "THEN 'taken' ELSE 'closed' END WHERE listing_id = ?",
                (taken_by_id or -1, listing_id))
            return True

    # ------------------------------------------------------------ escrow
    def _ledger_once(self, user_id: int, type_: str, amount: int,
                     description: str, key: str) -> None:
        self.execute(
            "INSERT OR IGNORE INTO ledger (user_id, type, amount_stars, "
            "description, created_at, idempotency_key) VALUES (?,?,?,?,?,?)",
            (user_id, type_, int(amount), description, now_iso(), key))

    def create_escrow_deal(self, *, listing: dict, buyer_id: int,
                           amount_stars: int, commission: int,
                           seller_amount: int) -> dict:
        if amount_stars < 1 or commission + seller_amount != amount_stars:
            raise ValueError("escrow amounts do not add up")
        with self.transaction():
            self.execute(
                "UPDATE escrow_deals SET status = 'cancelled', updated_at = ? "
                "WHERE buyer_id = ? AND listing_id = ? "
                "AND status = 'pending_payment'",
                (now_iso(), buyer_id, listing["id"]))
            deal_id = self.execute(
                "INSERT INTO escrow_deals (listing_id, buyer_id, seller_id, "
                "amount_stars, commission_stars, seller_amount_stars, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (listing["id"], buyer_id, listing["author_id"], amount_stars,
                 commission, seller_amount, now_iso(), now_iso()))
            return self.escrow_deal(deal_id)

    def escrow_deal(self, deal_id: int) -> dict | None:
        return self.one(
            "SELECT d.*, l.title AS listing_title, "
            "bu.telegram_id AS buyer_telegram_id, "
            "su.telegram_id AS seller_telegram_id "
            "FROM escrow_deals d JOIN listings l ON l.id = d.listing_id "
            "JOIN users bu ON bu.id = d.buyer_id "
            "JOIN users su ON su.id = d.seller_id WHERE d.id = ?",
            (deal_id,))

    def escrow_deals(self, status: str | None = None) -> list[dict]:
        sql = ("SELECT d.*, l.title AS listing_title, "
               "bu.username AS buyer_username, su.username AS seller_username "
               "FROM escrow_deals d JOIN listings l ON l.id = d.listing_id "
               "JOIN users bu ON bu.id = d.buyer_id "
               "JOIN users su ON su.id = d.seller_id")
        params: tuple = ()
        if status:
            sql += " WHERE d.status = ?"
            params = (status,)
        return self.query(sql + " ORDER BY d.id DESC", params)

    def mark_escrow_paid(self, deal_id: int, charge_id: str) -> tuple[dict | None, bool]:
        """Payment lands on the bot balance; seller is NOT credited yet.
        Hold is internal accounting (0-Star ledger markers). Idempotent."""
        with self.transaction():
            deal = self.escrow_deal(deal_id)
            if not deal:
                return None, False
            if deal["status"] != "pending_payment":
                return deal, False
            self.execute(
                "UPDATE escrow_deals SET status = 'held', paid_at = ?, "
                "telegram_payment_charge_id = ?, updated_at = ? WHERE id = ?",
                (now_iso(), charge_id, now_iso(), deal_id))
            for user_id, who in ((deal["buyer_id"], "buyer"),
                                 (deal["seller_id"], "seller")):
                self._ledger_once(
                    user_id, "escrow_hold", 0,
                    f"🔒 Эскроу №{deal_id}: {deal['amount_stars']} ⭐ на "
                    f"холде площадки до подтверждения",
                    f"escrow_hold:{deal_id}:{who}")
            return self.escrow_deal(deal_id), True

    def escrow_transition(self, deal_id: int, *, from_statuses: tuple,
                          to_status: str, fields: dict | None = None) -> bool:
        sets = ["status = ?", "updated_at = ?"]
        params: list = [to_status, now_iso()]
        for key, value in (fields or {}).items():
            if key not in ("delivered_at", "confirmed_at", "release_at",
                           "dispute_by_id", "dispute_reason",
                           "admin_decision", "secret_delivered"):
                raise ValueError("bad escrow field")
            sets.append(f"{key} = ?")
            params.append(value)
        marks = ",".join("?" for _ in from_statuses)
        params += [deal_id, *from_statuses]
        with self._lock:
            cur = self.conn.execute(
                f"UPDATE escrow_deals SET {', '.join(sets)} "
                f"WHERE id = ? AND status IN ({marks})", tuple(params))
            if self._tx_depth == 0:
                self.conn.commit()
            return cur.rowcount > 0

    def release_escrow(self, deal_id: int,
                       seller_credit: int | None = None) -> tuple[dict | None, bool]:
        """Credit the seller (minus commission, booked at deal creation).
        Idempotent: only from held/delivered/confirmed/disputed."""
        with self.transaction():
            deal = self.escrow_deal(deal_id)
            if not deal or deal["status"] in (
                    "released", "refunded", "split", "cancelled",
                    "pending_payment"):
                return deal, False
            credit = (deal["seller_amount_stars"] if seller_credit is None
                      else max(0, int(seller_credit)))
            status = "released" if seller_credit is None else "split"
            self.execute(
                "UPDATE escrow_deals SET status = ?, updated_at = ? "
                "WHERE id = ?", (status, now_iso(), deal_id))
            self._ledger_once(
                deal["seller_id"], "escrow_release", credit,
                f"🔓 Эскроу №{deal_id} освобождён: {credit} ⭐ "
                f"(комиссия площадки {deal['commission_stars']} ⭐)",
                f"escrow_release:{deal_id}")
            return self.escrow_deal(deal_id), True

    def refund_escrow(self, deal_id: int, *, compensation: bool,
                      decision: str = "refund") -> tuple[dict | None, bool]:
        """Refund buyer. compensation=True credits internal balance when
        Telegram refundStarPayment is unavailable/failed."""
        with self.transaction():
            deal = self.escrow_deal(deal_id)
            if not deal or deal["status"] in (
                    "released", "refunded", "split", "cancelled",
                    "pending_payment"):
                return deal, False
            self.execute(
                "UPDATE escrow_deals SET status = 'refunded', "
                "admin_decision = ?, updated_at = ? WHERE id = ?",
                (decision, now_iso(), deal_id))
            self._ledger_once(
                deal["buyer_id"],
                "escrow_refund_compensation" if compensation
                else "escrow_refund",
                deal["amount_stars"] if compensation else 0,
                f"↩️ Эскроу №{deal_id}: возврат {deal['amount_stars']} ⭐"
                + (" на внутренний баланс" if compensation
                   else " через Telegram"),
                f"escrow_refund:{deal_id}")
            return self.escrow_deal(deal_id), True

    def split_escrow(self, deal_id: int, seller_percent: int,
                     *, compensation: bool = True) -> tuple[dict | None, bool, int, int]:
        """Admin split: seller_percent of seller amount to seller, rest
        (minus proportional commission) back to buyer."""
        seller_percent = min(100, max(0, int(seller_percent)))
        with self.transaction():
            deal = self.escrow_deal(deal_id)
            if not deal or deal["status"] != "disputed":
                return deal, False, 0, 0
            seller_credit = round(
                deal["seller_amount_stars"] * seller_percent / 100)
            commission_share = round(
                deal["commission_stars"] * seller_percent / 100)
            buyer_back = max(
                0, deal["amount_stars"] - seller_credit - commission_share)
            self.execute(
                "UPDATE escrow_deals SET admin_decision = ?, updated_at = ? "
                "WHERE id = ?",
                (f"split:{seller_percent}", now_iso(), deal_id))
            _deal, done = self.release_escrow(deal_id, seller_credit)
            if done and buyer_back:
                self._ledger_once(
                    deal["buyer_id"], "escrow_refund_compensation",
                    buyer_back if compensation else 0,
                    f"↩️ Эскроу №{deal_id}: частичный возврат "
                    f"{buyer_back} ⭐ по решению админа",
                    f"escrow_split_refund:{deal_id}")
            return self.escrow_deal(deal_id), done, seller_credit, buyer_back

    def due_escrow_releases(self, now: datetime | None = None,
                            auto_confirm_hours: float = 72) -> list[dict]:
        """Confirmed deals past release_at + delivered deals the buyer
        never confirmed within auto_confirm_hours (0 disables the latter)."""
        now = now or datetime.now(timezone.utc)
        rows = self.query(
            "SELECT * FROM escrow_deals WHERE status IN "
            "('confirmed', 'delivered') ORDER BY id")
        due = []
        for row in rows:
            try:
                if row["status"] == "confirmed" and row.get("release_at"):
                    when = datetime.fromisoformat(row["release_at"])
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    if when <= now:
                        due.append(row)
                elif row["status"] == "delivered" and auto_confirm_hours > 0 \
                        and row.get("delivered_at"):
                    when = datetime.fromisoformat(row["delivered_at"])
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    if when + timedelta(hours=auto_confirm_hours) <= now:
                        due.append(row)
            except ValueError:
                continue
        return due

    # -------------------------------------- verification, reports, top
    def create_verification_request(self, user_id: int, about: str,
                                    socials: str, docs_links: str,
                                    price_stars: int) -> dict:
        status = "pending_payment" if price_stars > 0 else "pending_review"
        with self.transaction():
            self.execute(
                "UPDATE verification_requests SET status = 'cancelled' "
                "WHERE user_id = ? AND status IN "
                "('pending_payment', 'pending_review')", (user_id,))
            request_id = self.execute(
                "INSERT INTO verification_requests (user_id, about, "
                "socials, docs_links, price_stars, status, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (user_id, about[:2000], socials[:1000],
                 docs_links[:2000], int(price_stars), status, now_iso()))
        return self.verification_request(request_id)

    def verification_request(self, request_id: int) -> dict | None:
        return self.one(
            "SELECT v.*, u.telegram_id AS user_telegram_id, "
            "u.username AS user_username FROM verification_requests v "
            "JOIN users u ON u.id = v.user_id WHERE v.id = ?",
            (request_id,))

    def verification_requests(self, status: str | None = None) -> list[dict]:
        sql = ("SELECT v.*, u.telegram_id AS user_telegram_id, "
               "u.username AS user_username FROM verification_requests v "
               "JOIN users u ON u.id = v.user_id ")
        if status:
            return self.query(sql + "WHERE v.status = ? ORDER BY v.id DESC",
                              (status,))
        return self.query(sql + "ORDER BY v.id DESC")

    def latest_verification_request(self, user_id: int) -> dict | None:
        return self.one(
            "SELECT * FROM verification_requests WHERE user_id = ? "
            "ORDER BY id DESC LIMIT 1", (user_id,))

    def mark_verification_paid(self, request_id: int,
                               charge_id: str) -> bool:
        with self.transaction():
            existing = self.one(
                "SELECT id FROM verification_requests WHERE charge_id = ?",
                (charge_id,))
            if existing:
                return existing["id"] == request_id
            with self._lock:
                cur = self.conn.execute(
                    "UPDATE verification_requests SET "
                    "status = 'pending_review', charge_id = ? "
                    "WHERE id = ? AND status = 'pending_payment'",
                    (charge_id, request_id))
                return cur.rowcount > 0

    def decide_verification(self, request_id: int, approve: bool,
                            note: str = "") -> dict | None:
        with self.transaction():
            request = self.verification_request(request_id)
            if not request or request["status"] != "pending_review":
                return None
            self.execute(
                "UPDATE verification_requests SET status = ?, "
                "decision_note = ?, decided_at = ? WHERE id = ?",
                ("approved" if approve else "rejected", note[:500],
                 now_iso(), request_id))
            if approve:
                self.execute(
                    "UPDATE users SET is_verified = 1, verified_at = ? "
                    "WHERE id = ?", (now_iso(), request["user_id"]))
            return self.verification_request(request_id)

    def create_report(self, reporter_id: int, target_type: str,
                      target_id: int, target_user_id: int | None,
                      category: str, priority: int, text: str) -> dict:
        report_id = self.execute(
            "INSERT INTO reports (reporter_id, target_type, target_id, "
            "target_user_id, category, priority, text, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (reporter_id, target_type, int(target_id or 0),
             target_user_id, category, int(priority), text[:2000],
             now_iso()))
        return self.report(report_id)

    def report(self, report_id: int) -> dict | None:
        return self.one(
            "SELECT r.*, u.telegram_id AS reporter_telegram_id, "
            "t.telegram_id AS target_telegram_id FROM reports r "
            "JOIN users u ON u.id = r.reporter_id "
            "LEFT JOIN users t ON t.id = r.target_user_id WHERE r.id = ?",
            (report_id,))

    def reports(self, status: str | None = "open") -> list[dict]:
        sql = ("SELECT r.*, u.telegram_id AS reporter_telegram_id, "
               "t.telegram_id AS target_telegram_id FROM reports r "
               "JOIN users u ON u.id = r.reporter_id "
               "LEFT JOIN users t ON t.id = r.target_user_id ")
        if status:
            return self.query(
                sql + "WHERE r.status = ? ORDER BY r.priority ASC, "
                "r.created_at ASC, r.id ASC", (status,))
        return self.query(
            sql + "ORDER BY CASE WHEN r.status = 'open' THEN 0 ELSE 1 END, "
            "r.priority ASC, r.created_at ASC, r.id ASC")

    def decide_report(self, report_id: int, decision: str) -> dict | None:
        with self.transaction():
            report = self.report(report_id)
            if not report or report["status"] != "open":
                return None
            self.execute(
                "UPDATE reports SET status = 'resolved', decision = ?, "
                "decided_at = ? WHERE id = ?",
                (decision[:500], now_iso(), report_id))
            return self.report(report_id)

    def top_listings(self, shop_id: int | None, limit: int = 10) -> list[dict]:
        """Promoted first, then sales, rating, views. No coordinates."""
        rows = self.query(
            "SELECT l.id, l.title, l.price_stars, l.price_amount, "
            "l.price_currency, l.product_type, l.is_free, l.is_escrow, "
            "l.district, l.views_count, l.promoted_until, l.author_id, "
            "c.name AS city_name, "
            "(SELECT COUNT(*) FROM purchases p WHERE p.listing_id = l.id) "
            "AS sales_count, "
            "(SELECT COALESCE(AVG(r.rating), 0) FROM reviews r "
            "WHERE r.listing_id = l.id) AS avg_rating, "
            "(SELECT COUNT(*) FROM reviews r WHERE r.listing_id = l.id) "
            "AS reviews_count, "
            "COALESCE(u.is_verified, 0) AS author_verified "
            "FROM listings l LEFT JOIN cities c ON c.id = l.city_id "
            "LEFT JOIN users u ON u.id = l.author_id "
            "WHERE l.status = 'approved' "
            "AND COALESCE(l.taken_at, '') = '' "
            "AND (l.shop_id IS ? OR l.shop_id = ?) "
            "ORDER BY CASE WHEN COALESCE(l.promoted_until, '') > ? "
            "THEN 0 ELSE 1 END, sales_count DESC, avg_rating DESC, "
            "l.views_count DESC, l.id DESC LIMIT ?",
            (shop_id, shop_id, now_iso(), int(limit)))
        return rows

    def mark_listing_promoted(self, listing_id: int, until_iso: str,
                              charge_id: str) -> bool:
        with self.transaction():
            existing = self.one(
                "SELECT id FROM listings WHERE promotion_charge_id = ?",
                (charge_id,))
            if existing:
                return existing["id"] == listing_id
            with self._lock:
                cur = self.conn.execute(
                    "UPDATE listings SET promoted_until = ?, "
                    "promotion_charge_id = ? WHERE id = ?",
                    (until_iso, charge_id, listing_id))
                return cur.rowcount > 0

    # ------------------------------- favorites, search, offers, holds
    def toggle_favorite(self, user_id: int, listing_id: int) -> bool:
        with self.transaction():
            existing = self.one(
                "SELECT 1 AS x FROM favorites WHERE user_id = ? "
                "AND listing_id = ?", (user_id, listing_id))
            if existing:
                self.execute(
                    "DELETE FROM favorites WHERE user_id = ? "
                    "AND listing_id = ?", (user_id, listing_id))
                return False
            listing = self.listing(listing_id)
            self.execute(
                "INSERT INTO favorites (user_id, listing_id, "
                "price_stars_at_add, created_at) VALUES (?,?,?,?)",
                (user_id, listing_id,
                 int(listing["price_stars"]) if listing else 0, now_iso()))
            return True

    def is_favorite(self, user_id: int, listing_id: int) -> bool:
        return bool(self.one(
            "SELECT 1 AS x FROM favorites WHERE user_id = ? "
            "AND listing_id = ?", (user_id, listing_id)))

    def favorites_of(self, user_id: int) -> list[dict]:
        return self.query(
            "SELECT l.id, l.title, l.price_stars, l.price_amount, "
            "l.price_currency, l.product_type, l.is_free, l.is_escrow, "
            "l.district, f.price_stars_at_add FROM favorites f "
            "JOIN listings l ON l.id = f.listing_id "
            "WHERE f.user_id = ? AND l.status = 'approved' "
            "ORDER BY f.created_at DESC", (user_id,))

    def favorite_users(self, listing_id: int) -> list[dict]:
        return self.query(
            "SELECT u.id, u.telegram_id, f.price_stars_at_add "
            "FROM favorites f JOIN users u ON u.id = f.user_id "
            "WHERE f.listing_id = ? AND COALESCE(u.notify_enabled,1) = 1",
            (listing_id,))

    def add_saved_search(self, user_id: int, city_id=None,
                         category_id=None, keyword: str = "") -> int:
        return self.execute(
            "INSERT INTO saved_searches (user_id, city_id, category_id, "
            "keyword, created_at) VALUES (?,?,?,?,?)",
            (user_id, city_id, category_id, keyword[:80], now_iso()))

    def saved_searches_of(self, user_id: int) -> list[dict]:
        return self.query(
            "SELECT s.*, c.name AS city_name, cat.name AS category_name "
            "FROM saved_searches s LEFT JOIN cities c ON c.id = s.city_id "
            "LEFT JOIN categories cat ON cat.id = s.category_id "
            "WHERE s.user_id = ? ORDER BY s.id DESC", (user_id,))

    def delete_saved_search(self, search_id: int, user_id: int) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM saved_searches WHERE id = ? AND user_id = ?",
                (search_id, user_id))
            if self._tx_depth == 0:
                self.conn.commit()
            return cur.rowcount > 0

    def saved_search_matches(self, listing: dict) -> list[dict]:
        rows = self.query(
            "SELECT s.*, u.telegram_id FROM saved_searches s "
            "JOIN users u ON u.id = s.user_id "
            "WHERE COALESCE(u.notify_enabled,1) = 1 AND s.user_id != ?",
            (listing["author_id"],))
        matches = []
        haystack = f"{listing.get('title') or ''} " \
                   f"{listing.get('description') or ''}".lower()
        for row in rows:
            if row.get("city_id") and row["city_id"] != listing.get("city_id"):
                continue
            if row.get("category_id") and \
                    row["category_id"] != listing.get("category_id"):
                continue
            if row.get("keyword") and \
                    row["keyword"].lower() not in haystack:
                continue
            matches.append(row)
        return matches

    def toggle_subscription(self, subscriber_id: int,
                            author_id: int) -> bool:
        with self.transaction():
            existing = self.one(
                "SELECT 1 AS x FROM author_subscriptions "
                "WHERE subscriber_id = ? AND author_id = ?",
                (subscriber_id, author_id))
            if existing:
                self.execute(
                    "DELETE FROM author_subscriptions "
                    "WHERE subscriber_id = ? AND author_id = ?",
                    (subscriber_id, author_id))
                return False
            self.execute(
                "INSERT INTO author_subscriptions (subscriber_id, "
                "author_id, created_at) VALUES (?,?,?)",
                (subscriber_id, author_id, now_iso()))
            return True

    def is_subscribed(self, subscriber_id: int, author_id: int) -> bool:
        return bool(self.one(
            "SELECT 1 AS x FROM author_subscriptions "
            "WHERE subscriber_id = ? AND author_id = ?",
            (subscriber_id, author_id)))

    def subscribers_of(self, author_id: int) -> list[dict]:
        return self.query(
            "SELECT u.id, u.telegram_id FROM author_subscriptions s "
            "JOIN users u ON u.id = s.subscriber_id "
            "WHERE s.author_id = ? AND COALESCE(u.notify_enabled,1) = 1",
            (author_id,))

    def create_offer(self, listing_id: int, buyer_id: int,
                     amount_stars: int, ttl_hours: int = 48) -> dict:
        expires = (datetime.now(timezone.utc)
                   + timedelta(hours=ttl_hours)).isoformat()
        with self.transaction():
            self.execute(
                "UPDATE offers SET status = 'cancelled' "
                "WHERE listing_id = ? AND buyer_id = ? "
                "AND status = 'pending'", (listing_id, buyer_id))
            offer_id = self.execute(
                "INSERT INTO offers (listing_id, buyer_id, amount_stars, "
                "expires_at, created_at) VALUES (?,?,?,?,?)",
                (listing_id, buyer_id, int(amount_stars), expires,
                 now_iso()))
        return self.offer(offer_id)

    def offer(self, offer_id: int) -> dict | None:
        return self.one(
            "SELECT o.*, l.title AS listing_title, l.author_id, "
            "b.telegram_id AS buyer_telegram_id, "
            "s.telegram_id AS seller_telegram_id FROM offers o "
            "JOIN listings l ON l.id = o.listing_id "
            "JOIN users b ON b.id = o.buyer_id "
            "JOIN users s ON s.id = l.author_id WHERE o.id = ?",
            (offer_id,))

    def decide_offer(self, offer_id: int, status: str,
                     counter_stars: int = 0,
                     order_id: int | None = None) -> dict | None:
        with self.transaction():
            offer = self.offer(offer_id)
            if not offer or offer["status"] != "pending":
                return None
            if offer.get("expires_at") and offer["expires_at"] < now_iso():
                self.execute(
                    "UPDATE offers SET status = 'expired' WHERE id = ?",
                    (offer_id,))
                return None
            self.execute(
                "UPDATE offers SET status = ?, counter_stars = ?, "
                "order_id = ?, decided_at = ? WHERE id = ?",
                (status, int(counter_stars), order_id, now_iso(),
                 offer_id))
            return self.offer(offer_id)

    def create_hold(self, listing_id: int, user_id: int,
                    hours: int = 48) -> dict | None:
        expires = (datetime.now(timezone.utc)
                   + timedelta(hours=hours)).isoformat()
        with self.transaction():
            self.execute(
                "UPDATE listing_holds SET status = 'expired' "
                "WHERE listing_id = ? AND status = 'active' "
                "AND expires_at < ?", (listing_id, now_iso()))
            active = self.one(
                "SELECT * FROM listing_holds WHERE listing_id = ? "
                "AND status = 'active'", (listing_id,))
            if active:
                return active if active["user_id"] == user_id else None
            hold_id = self.execute(
                "INSERT INTO listing_holds (listing_id, user_id, "
                "expires_at, created_at) VALUES (?,?,?,?)",
                (listing_id, user_id, expires, now_iso()))
            return self.one("SELECT * FROM listing_holds WHERE id = ?",
                            (hold_id,))

    def active_hold(self, listing_id: int) -> dict | None:
        return self.one(
            "SELECT * FROM listing_holds WHERE listing_id = ? "
            "AND status = 'active' AND expires_at > ?",
            (listing_id, now_iso()))

    def similar_listings(self, listing: dict, limit: int = 3) -> list[dict]:
        return self.query(
            "SELECT l.id, l.title, l.price_stars, l.price_amount, "
            "l.price_currency, l.product_type, l.is_free, l.is_escrow, "
            "l.district FROM listings l WHERE l.status = 'approved' "
            "AND COALESCE(l.taken_at, '') = '' AND l.id != ? "
            "AND (l.category_id = ? OR l.city_id = ?) "
            "ORDER BY CASE WHEN l.category_id = ? AND l.city_id = ? "
            "THEN 0 WHEN l.category_id = ? THEN 1 ELSE 2 END, "
            "l.views_count DESC LIMIT ?",
            (listing["id"], listing.get("category_id"),
             listing.get("city_id"), listing.get("category_id"),
             listing.get("city_id"), listing.get("category_id"),
             int(limit)))

    def trust_badges(self, user_id: int) -> dict:
        sales = self.one(
            "SELECT COUNT(*) AS n FROM purchases p "
            "JOIN listings l ON l.id = p.listing_id "
            "WHERE l.author_id = ?", (user_id,))["n"]
        escrow = self.query(
            "SELECT status, COUNT(*) AS n FROM escrow_deals "
            "WHERE seller_id = ? GROUP BY status", (user_id,))
        released = sum(r["n"] for r in escrow
                       if r["status"] in ("released", "split"))
        finished = sum(r["n"] for r in escrow if r["status"] in
                       ("released", "split", "refunded"))
        success_percent = (round(100 * released / finished)
                           if finished else None)
        # Average first-reply time in relay dialogs (hours), approx.
        rows = self.query(
            "SELECT c.id, c.created_at, "
            "(SELECT MIN(m.created_at) FROM relay_messages m "
            "WHERE m.conversation_id = c.id AND m.sender_id = ?) "
            "AS first_reply FROM conversations c "
            "WHERE c.user_b_id = ? OR c.user_a_id = ?",
            (user_id, user_id, user_id))
        deltas = []
        for row in rows:
            if not row.get("first_reply"):
                continue
            try:
                start = datetime.fromisoformat(row["created_at"])
                reply = datetime.fromisoformat(row["first_reply"])
            except ValueError:
                continue
            hours = (reply - start).total_seconds() / 3600
            if 0 <= hours <= 24 * 30:
                deltas.append(hours)
        avg_reply_hours = (round(sum(deltas) / len(deltas), 1)
                           if deltas else None)
        badges = []
        if sales >= 10:
            badges.append("🏅 Топ-продавец")
        if avg_reply_hours is not None and avg_reply_hours <= 3:
            badges.append("⚡ Быстрый ответ")
        if success_percent is not None and success_percent >= 90 \
                and finished >= 3:
            badges.append("🤝 Надёжный продавец")
        return {"sales": sales, "success_percent": success_percent,
                "avg_reply_hours": avg_reply_hours, "badges": badges}

    # ------------------------------------------- custom socials & relay
    def add_custom_social(self, user_id: int, name: str, url: str) -> int:
        return self.execute(
            "INSERT INTO user_custom_socials (user_id, name, url, "
            "created_at) VALUES (?,?,?,?)",
            (user_id, name[:40], url[:500], now_iso()))

    def custom_socials(self, user_id: int) -> list[dict]:
        return self.query(
            "SELECT * FROM user_custom_socials WHERE user_id = ? "
            "ORDER BY id", (user_id,))

    def delete_custom_social(self, social_id: int, user_id: int) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "DELETE FROM user_custom_socials WHERE id = ? AND user_id = ?",
                (social_id, user_id))
            if self._tx_depth == 0:
                self.conn.commit()
            return cur.rowcount > 0

    def is_blocked_between(self, first_id: int, second_id: int) -> bool:
        return bool(self.one(
            "SELECT 1 AS x FROM user_blocks WHERE "
            "(blocker_id = ? AND blocked_id = ?) OR "
            "(blocker_id = ? AND blocked_id = ?)",
            (first_id, second_id, second_id, first_id)))

    def block_user(self, blocker_id: int, blocked_id: int) -> None:
        self.execute(
            "INSERT OR IGNORE INTO user_blocks (blocker_id, blocked_id, "
            "created_at) VALUES (?,?,?)",
            (blocker_id, blocked_id, now_iso()))

    def get_or_create_conversation(self, first_id: int, second_id: int,
                                   listing_id: int | None = None) -> dict:
        a, b = sorted((first_id, second_id))
        existing = self.one(
            "SELECT * FROM conversations WHERE user_a_id = ? "
            "AND user_b_id = ? AND listing_id IS ?",
            (a, b, listing_id))
        if existing:
            return existing
        conv_id = self.execute(
            "INSERT INTO conversations (user_a_id, user_b_id, listing_id, "
            "created_at, last_at) VALUES (?,?,?,?,?)",
            (a, b, listing_id, now_iso(), now_iso()))
        return self.one("SELECT * FROM conversations WHERE id = ?",
                        (conv_id,))

    def conversation(self, conversation_id: int) -> dict | None:
        return self.one(
            "SELECT c.*, l.title AS listing_title, "
            "ua.telegram_id AS user_a_telegram_id, "
            "ub.telegram_id AS user_b_telegram_id "
            "FROM conversations c LEFT JOIN listings l ON l.id = c.listing_id "
            "JOIN users ua ON ua.id = c.user_a_id "
            "JOIN users ub ON ub.id = c.user_b_id WHERE c.id = ?",
            (conversation_id,))

    def conversations_of(self, user_id: int) -> list[dict]:
        return self.query(
            "SELECT c.*, l.title AS listing_title, "
            "(SELECT text FROM relay_messages m WHERE "
            " m.conversation_id = c.id ORDER BY m.id DESC LIMIT 1) "
            "AS last_text FROM conversations c "
            "LEFT JOIN listings l ON l.id = c.listing_id "
            "WHERE c.user_a_id = ? OR c.user_b_id = ? "
            "ORDER BY c.last_at DESC", (user_id, user_id))

    def relay_messages(self, conversation_id: int,
                       limit: int = 20) -> list[dict]:
        rows = self.query(
            "SELECT * FROM relay_messages WHERE conversation_id = ? "
            "ORDER BY id DESC LIMIT ?", (conversation_id, limit))
        return list(reversed(rows))

    def add_relay_message(self, conversation_id: int, sender_id: int,
                          text: str) -> int:
        with self.transaction():
            message_id = self.execute(
                "INSERT INTO relay_messages (conversation_id, sender_id, "
                "text, created_at) VALUES (?,?,?,?)",
                (conversation_id, sender_id, text[:2000], now_iso()))
            self.execute(
                "UPDATE conversations SET last_at = ? WHERE id = ?",
                (now_iso(), conversation_id))
            return message_id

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
