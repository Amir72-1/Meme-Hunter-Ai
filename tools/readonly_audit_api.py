"""Isolated PAPER_ONLY API for the dashboard audit.

Opens the production catalog with SQLite mode=ro and PRAGMA query_only.
Does not call init_db, create a portfolio, start schedulers, or print credentials.
The existing writer on port 8000 is left running so its startup path is not repeated.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "meme_hunter.db"


def _blank_credentials() -> None:
    for key in (
        "REDDIT_CLIENT_ID",
        "REDDIT_CLIENT_SECRET",
        "REDDIT_USER_AGENT",
        "X_BEARER_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_PUBLIC_CHANNELS",
    ):
        os.environ[key] = ""


def configure_audit_environment() -> str:
    if not CATALOG.is_file():
        raise SystemExit("production catalog is missing; audit API was not started")
    database_url = f"sqlite:///file:{CATALOG.as_posix()}?mode=ro&uri=true"
    os.environ["MHA_AUDIT_READONLY"] = "1"
    os.environ["DATABASE_URL"] = database_url
    os.environ["APP_ENV"] = "development"
    os.environ["PAPER_TRADING_ENABLED"] = "true"
    os.environ["PAPER_AUTO_TRADING"] = "false"
    os.environ["PAPER_AUTO_ENTRY_ENABLED"] = "false"
    os.environ["PAPER_AUTO_EXIT_ENABLED"] = "false"
    os.environ["AUTO_DISCOVERY_ENABLED"] = "false"
    os.environ["SQLITE_BACKUP_ENABLED"] = "false"
    os.environ["SQLITE_BACKUP_ON_STARTUP"] = "false"
    _blank_credentials()
    return database_url


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Read-only MHA audit API")
    parser.add_argument("--port", type=int, default=8011)
    args = parser.parse_args()
    configure_audit_environment()
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=args.port,
        reload=False,
        log_level="info",
        factory=False,
    )
    del database_url


if __name__ == "__main__":
    main()
