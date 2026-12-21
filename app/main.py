"""Entry point.

    python3 -m app.main setup   # first-run wizard (physical goods? yes/no)
    python3 -m app.main seed    # create DB + seed data only
    python3 -m app.main bot     # run the Telegram bot (needs BOT_TOKEN)
    python3 -m app.main admin   # run the admin panel only
    python3 -m app.main both    # bot + admin panel together
    python3 -m app.main export backup.json   # JSON export of the whole DB
    python3 -m app.main import backup.json   # replace DB contents from export
    python3 -m app.main backup-db copy.db    # copy the SQLite file
"""
from __future__ import annotations

import sys
import threading

from .admin import run_admin
from .backup import backup_sqlite_file, read_import, write_export
from .bot import Bot
from .config import Config
from .db import Database
from .seed import seed
from .setup_wizard import maybe_run_wizard, run_wizard


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    mode = argv[0] if argv else "both"
    config = Config.from_env()
    db = Database(config.db_path)
    if seed(db):
        print(f"[seed] catalog seeded into {config.db_path}")

    if mode == "export" and len(argv) > 1:
        print("[export]", write_export(db, argv[1]))
        return 0
    if mode == "import" and len(argv) > 1:
        print("[import]", read_import(db, argv[1]))
        return 0
    if mode == "backup-db" and len(argv) > 1:
        print("[backup-db]", backup_sqlite_file(config.db_path, argv[1]))
        return 0
    if mode == "setup":
        run_wizard(db)
        return 0
    if mode == "seed":
        print("[seed] done")
        return 0
    if mode == "admin":
        run_admin(config, db).serve_forever()
        return 0
    if mode in ("bot", "both", "admin"):
        maybe_run_wizard(db, interactive=sys.stdin.isatty())
    if mode in ("bot", "both"):
        if not config.bot_token and not config.telegram_connector:
            print("BOT_TOKEN is not set. Copy .env.example to .env and fill it in "
                  "(create a bot in @BotFather), or set TELEGRAM_CONNECTOR. "
                  "Admin panel can run without it: python3 -m app.main admin")
            return 2
        if mode == "both":
            server = run_admin(config, db)
            threading.Thread(target=server.serve_forever, daemon=True).start()
        Bot(config, db).run()
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
