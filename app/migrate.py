"""Migration plan / script: move the marketplace to a new bot.

If the bot is blocked or the owner wants a fresh one:

1. Create a new bot in @BotFather (enable Bot Management Mode if you
   use personal shop bots), copy its token.
2. Put the new token into ``.env`` as ``BOT_TOKEN=...`` on the server
   (never commit it). Keep ``TOKEN_ENCRYPTION_KEY`` and
   ``ADMIN_PASSWORD`` from the old install.
3. Export a backup from the old install (admin panel or
   ``python3 -m app.main export backup.json``).
4. Import it into the new database:
   ``python3 -m app.migrate backup.json marketplace.db``
5. Start the bot: ``python3 -m app.main both`` — users, listings,
   orders, balances, reviews, campaigns and settings are all in the
   backup. Child-bot tokens never travel in backups: personal shops
   are recreated/relinked by their owners.
6. Announce the new bot: admin panel → «План переезда» can broadcast
   to all users through the OLD bot (while it still works) or post to
   your channel.

Honest limit: listing photos are Telegram ``file_id`` values and may
not survive a bot change. Run the optional photo download into the
backup folder before moving (admin panel, needs a direct BOT_TOKEN).
"""
from __future__ import annotations

import sys

from .backup import read_import
from .db import Database


def migrate(backup_path: str, db_path: str) -> dict:
    db = Database(db_path)
    counts = read_import(db, backup_path)
    return counts


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        print("Usage: python3 -m app.migrate <backup.json> <db_path>")
        return 2
    counts = migrate(argv[1], argv[2])
    total = sum(counts.values())
    print(f"Imported {total} rows into {argv[2]}:")
    for table, count in counts.items():
        if count:
            print(f"  {table}: {count}")
    print("Next: put the new BOT_TOKEN into .env and start "
          "`python3 -m app.main both`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
