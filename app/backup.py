"""JSON export/import and SQLite file backup.

The database itself lives on the server/laptop in SQLite. A backup file can
be kept anywhere the admin likes (including, if they wish, as a document in a
private Telegram group) — but the live database is never the group chat.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .db import Database

TABLES = [
    "settings", "countries", "regions", "cities", "categories", "users", "managed_bots",
    "shops", "listings",
    "promocodes", "user_promos", "orders", "purchases", "ledger",
    "withdrawal_requests", "reviews", "partnership_proposals",
    "campaigns", "referrals", "campaign_awards", "balance_snapshots",
    "crypto_orders", "support_requests", "moderation_payments",
]


def export_json(db: Database) -> dict:
    return {
        "format": "telegram-places-marketplace",
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # Child-bot tokens (even encrypted) never leave in an export;
        # after import the owner recreates/relinks the personal bot.
        "tables": {
            table: [
                {**row, "token": ""} if table == "managed_bots" else row
                for row in db.query(f"SELECT * FROM {table}")
            ]
            for table in TABLES
        },
    }


def import_json(db: Database, data: dict) -> dict:
    """Replace all table contents with the export. Returns row counts."""
    if data.get("format") != "telegram-places-marketplace":
        raise ValueError("Неизвестный формат экспорта")
    tables = data.get("tables") or {}
    if not isinstance(tables, dict):
        raise ValueError("tables must be an object")
    counts = {}
    with db.transaction():
        db.conn.execute("PRAGMA foreign_keys = OFF")
        try:
            for table in reversed(TABLES):
                db.conn.execute(f"DELETE FROM {table}")
            for table in TABLES:
                rows = tables.get(table) or []
                if not isinstance(rows, list):
                    raise ValueError(f"{table}: rows must be a list")
                # Column names come from the schema, never from the file:
                # a crafted export cannot inject SQL through a key name.
                allowed = {r[1] for r in db.conn.execute(
                    f"PRAGMA table_info({table})")}
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError(f"{table}: row must be an object")
                    clean = {k: v for k, v in row.items() if k in allowed}
                    if table == "managed_bots":
                        clean["token"] = ""  # tokens never travel in backups
                    if not clean:
                        continue
                    columns = ", ".join(clean)
                    marks = ", ".join("?" for _ in clean)
                    db.conn.execute(
                        f"INSERT INTO {table} ({columns}) VALUES ({marks})",
                        tuple(clean.values()),
                    )
                counts[table] = len(rows)
        finally:
            db.conn.execute("PRAGMA foreign_keys = ON")
    return counts


def backup_sqlite_file(db_path: str, destination: str) -> str:
    """Copy the SQLite file (stop the bot or accept a point-in-time copy)."""
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(db_path, dest)
    return str(dest)


def write_export(db: Database, destination: str) -> str:
    Path(destination).write_text(
        json.dumps(export_json(db), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return destination


def read_import(db: Database, source: str) -> dict:
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    return import_json(db, data)
