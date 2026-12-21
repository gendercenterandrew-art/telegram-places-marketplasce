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
    "free_claims", "escrow_deals", "user_custom_socials",
    "conversations", "relay_messages", "user_blocks",
    "verification_requests", "reports",
    "favorites", "saved_searches", "author_subscriptions",
    "offers", "listing_holds",
]

# Honest note: listing photos are Telegram file_id values. They usually
# keep working for the same bot, but may NOT survive moving to a new
# bot. download_photos() below optionally saves the actual files into
# the backup folder (needs a direct BOT_TOKEN; in connector mode the
# token never reaches this process, so photos cannot be downloaded).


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


def auto_backup(db: Database, directory: str = "backups",
                keep: int = 14) -> str:
    """Daily JSON backup with rotation (called from the bot sweep).

    One file per day: backup-YYYY-MM-DD.json; older files beyond
    ``keep`` are deleted. Returns the path written (or today's
    existing file — idempotent within a day).
    """
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).date().isoformat()
    destination = folder / f"backup-{today}.json"
    if not destination.exists():
        write_export(db, str(destination))
    files = sorted(folder.glob("backup-*.json"))
    for old in files[:-max(1, keep)] if len(files) > keep else []:
        old.unlink(missing_ok=True)
    return str(destination)


def download_photos(db: Database, bot_token: str,
                    directory: str = "backups/photos") -> dict:
    """Optionally download listing photos (file_id) into the backup.

    Needs a direct BOT_TOKEN (self-host mode). In connector mode the
    token is not available to this process and photos stay as file_id
    only — they may not survive moving to a new bot.
    """
    import urllib.request

    from .telegram_api import TelegramAPI, TelegramError

    if not bot_token:
        return {"downloaded": 0, "skipped": 0,
                "note": "Нет прямого BOT_TOKEN: фото остались file_id "
                        "и могут не пережить смену бота."}
    api = TelegramAPI(bot_token)
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    downloaded = skipped = 0
    seen: set[str] = set()
    for row in db.query("SELECT photo_urls, secret_photo FROM listings"):
        file_ids = []
        try:
            file_ids += [p for p in json.loads(row["photo_urls"] or "[]")
                         if isinstance(p, str) and not p.startswith("http")]
        except ValueError:
            pass
        if row.get("secret_photo") and not str(
                row["secret_photo"]).startswith("http"):
            file_ids.append(row["secret_photo"])
        for file_id in file_ids:
            if file_id in seen:
                continue
            seen.add(file_id)
            try:
                info = api.call("getFile", file_id=file_id)
                file_path = (info or {}).get("file_path") or ""
                if not file_path:
                    skipped += 1
                    continue
                url = (f"https://api.telegram.org/file/bot{bot_token}/"
                       f"{file_path}")
                target = folder / Path(file_path).name
                with urllib.request.urlopen(url, timeout=30) as response:
                    target.write_bytes(response.read())
                downloaded += 1
            except (TelegramError, OSError, ValueError):
                skipped += 1
    return {"downloaded": downloaded, "skipped": skipped,
            "note": "Фото сохранены рядом с бэкапом."}
