"""Additive read-index migration. Never runs on uvicorn startup. Never touches live meme_hunter.db."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.engine.url import URL

from app.data_protection import is_live_production_catalog, project_live_catalog_path

logger = logging.getLogger("meme_hunter.query_indexes")

MIGRATION_ID = "stage7_query_indexes_v1"

# Composite (token, time, id) matches latest-row window ORDER BY time DESC, id DESC.
INDEXES: tuple[tuple[str, str, str], ...] = (
    ("ix_tokens_last_discovered_at", "tokens", "last_discovered_at"),
    (
        "ix_market_snapshots_token_recorded_id",
        "market_snapshots",
        "token_id, recorded_at, id",
    ),
    (
        "ix_token_risk_assessments_token_scanned_id",
        "token_risk_assessments",
        "token_id, scanned_at, id",
    ),
    (
        "ix_opportunity_assessments_token_assessed_id",
        "opportunity_assessments",
        "token_id, assessed_at, id",
    ),
    (
        "ix_token_security_scans_token_scanned_id",
        "token_security_scans",
        "token_id, scanned_at, id",
    ),
)


class QueryIndexMigrationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class QueryIndexMigrationResult:
    database_url: str
    status: str = "NOT_APPLIED"
    created: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    skipped_missing_table: list[str] = field(default_factory=list)
    note: str = ""


def apply_query_index_migration(
    database_url: str,
    engine: Engine,
    *,
    cwd: Path | None = None,
) -> QueryIndexMigrationResult:
    """CREATE INDEX IF NOT EXISTS. Idempotent. Refuses the live production catalog."""

    result = QueryIndexMigrationResult(database_url=database_url)
    url = make_url(database_url) if not isinstance(database_url, URL) else database_url
    if str(url.drivername) != "sqlite":
        raise QueryIndexMigrationError("UNSUPPORTED_DATABASE", "Query index migration is SQLite-only.")
    if is_live_production_catalog(str(database_url), cwd=cwd):
        raise QueryIndexMigrationError(
            "LIVE_PRODUCTION_REFUSED",
            f"Refusing to migrate live production catalog {project_live_catalog_path()}. "
            "Use an isolated copy.",
        )
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    existing_indexes: set[str] = set()
    for table in tables:
        for item in inspector.get_indexes(table):
            name = item.get("name")
            if name:
                existing_indexes.add(str(name))
    with engine.begin() as connection:
        for name, table, columns in INDEXES:
            if table not in tables:
                result.skipped_missing_table.append(name)
                continue
            if name in existing_indexes:
                result.already_present.append(name)
                continue
            connection.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})"))
            result.created.append(name)
            existing_indexes.add(name)
    result.status = "APPLIED" if result.created else "ALREADY_PRESENT"
    result.note = (
        f"{MIGRATION_ID}: additive indexes only. No tables dropped or rewritten. "
        "Not invoked from init_db or uvicorn reload."
    )
    logger.info(
        "Query index migration status=%s created=%s already=%s",
        result.status,
        result.created,
        result.already_present,
    )
    return result
