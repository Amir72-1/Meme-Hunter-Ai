"""Verify Stage 7 query indexes on an isolated SQLite copy. Never migrates live meme_hunter.db."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import create_engine, text

from app.services.query_index_migration import INDEXES, MIGRATION_ID, apply_query_index_migration
from app.services.sqlite_backup import copy_sqlite_online, verify_sqlite_integrity

HISTORICAL_TABLES = (
    "tokens",
    "market_snapshots",
    "token_risk_assessments",
    "opportunity_assessments",
    "token_security_scans",
    "holder_analyses",
    "wallet_activities",
    "liquidity_analyses",
    "token_narrative_matches",
    "paper_portfolios",
    "paper_positions",
    "paper_orders",
    "paper_trades",
)

EXPLAIN_QUERIES = (
    (
        "latest_snapshot",
        "EXPLAIN QUERY PLAN SELECT token_id, recorded_at FROM market_snapshots "
        "WHERE token_id = 1 ORDER BY recorded_at DESC, id DESC LIMIT 1",
    ),
    (
        "tokens_last_discovered",
        "EXPLAIN QUERY PLAN SELECT id, symbol FROM tokens ORDER BY last_discovered_at DESC, id DESC LIMIT 5",
    ),
    (
        "latest_risk",
        "EXPLAIN QUERY PLAN SELECT token_id, scanned_at FROM token_risk_assessments "
        "WHERE token_id = 1 ORDER BY scanned_at DESC, id DESC LIMIT 1",
    ),
)

PRODUCTION_INDEX_MIGRATION_CHECKLIST = {
    "never_on_this_stage": "Do not apply indexes to live meme_hunter.db during Stage 8.",
    "preflight": [
        "Confirm PAPER_ONLY and no scheduler/scan in progress.",
        "Create a verified SQLite online-backup copy of meme_hunter.db.",
        "Run PRAGMA integrity_check = ok on the copy.",
        "Record table row-count checksums (count, max(id), sum(id)).",
        "Apply CREATE INDEX IF NOT EXISTS on the copy only.",
        "Re-run the migration and confirm ALREADY_PRESENT (idempotent).",
        "Compare EXPLAIN QUERY PLAN and timed hot-path GETs on the copy.",
        "Measure page_count/file-size overhead.",
        "Confirm historical checksums unchanged.",
    ],
    "production_apply_later": [
        "Take a fresh online backup immediately before apply.",
        "Apply the same additive CREATE INDEX IF NOT EXISTS statements.",
        "Do not DROP tables, rewrite rows, or run this from init_db/uvicorn reload.",
        "Re-check integrity and a read-only GET smoke list.",
    ],
    "rollback": [
        "Indexes are additive; rollback is DROP INDEX IF EXISTS for each Stage 7 name.",
        "Never DROP TABLE or DELETE historical rows as a rollback.",
        "Restore is not required for index rollback; the catalog file stays the source of truth.",
        "If the catalog file itself is damaged, restore from a verified backup — never from this dry-run copy in place of a planned restore procedure without operator confirmation.",
    ],
    "index_names": [name for name, _table, _cols in INDEXES],
    "migration_id": MIGRATION_ID,
}


@dataclass
class IndexMigrationReadiness:
    source_path: str
    copy_path: str
    integrity: str
    row_checksums_before: dict[str, dict[str, int | None]]
    row_checksums_after: dict[str, dict[str, int | None]]
    first_status: str
    second_status: str
    created: list[str]
    already_present: list[str]
    query_plans: dict[str, list[str]]
    page_count_before: int
    page_count_after: int
    page_size: int
    file_bytes_before: int
    file_bytes_after: int
    historical_rows_unchanged: bool
    live_source_untouched: bool
    note: str = ""
    extras: dict = field(default_factory=dict)


def table_checksums(connection: sqlite3.Connection) -> dict[str, dict[str, int | None]]:
    names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    out: dict[str, dict[str, int | None]] = {}
    for table in HISTORICAL_TABLES:
        if table not in names:
            out[table] = {"present": 0, "count": None, "max_id": None, "sum_id": None}
            continue
        count, max_id, sum_id = connection.execute(
            f"SELECT COUNT(*), MAX(id), SUM(id) FROM {table}"
        ).fetchone()
        out[table] = {
            "present": 1,
            "count": int(count or 0),
            "max_id": int(max_id) if max_id is not None else None,
            "sum_id": int(sum_id) if sum_id is not None else None,
        }
    return out


def _pragma_pages(connection: sqlite3.Connection) -> tuple[int, int]:
    page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
    page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
    return page_count, page_size


def verify_query_index_migration_on_copy(source: Path, destination: Path) -> IndexMigrationReadiness:
    """Online-backup the catalog, migrate only the copy, and compare checksums."""

    source = source.resolve()
    destination = destination.resolve()
    if destination == source:
        raise RuntimeError("Refusing to migrate in place of the source catalog.")
    copy_sqlite_online(source, destination)
    integrity = verify_sqlite_integrity(destination)
    source_mtime = source.stat().st_mtime
    source_size = source.stat().st_size

    raw = sqlite3.connect(str(destination), timeout=30)
    try:
        checksums_before = table_checksums(raw)
        pages_before, page_size = _pragma_pages(raw)
        file_before = destination.stat().st_size
    finally:
        raw.close()

    url = f"sqlite:///{destination.as_posix()}"
    engine = create_engine(url)
    try:
        first = apply_query_index_migration(url, engine)
        second = apply_query_index_migration(url, engine)
        plans: dict[str, list[str]] = {}
        with engine.connect() as connection:
            for name, sql in EXPLAIN_QUERIES:
                plans[name] = [str(row) for row in connection.execute(text(sql)).all()]
    finally:
        engine.dispose()

    raw = sqlite3.connect(str(destination), timeout=30)
    try:
        checksums_after = table_checksums(raw)
        pages_after, _ = _pragma_pages(raw)
        file_after = destination.stat().st_size
        post_integrity = verify_sqlite_integrity(destination)
    finally:
        raw.close()

    unchanged = checksums_before == checksums_after
    live_untouched = source.stat().st_mtime == source_mtime and source.stat().st_size == source_size
    return IndexMigrationReadiness(
        source_path=str(source),
        copy_path=str(destination),
        integrity=post_integrity if integrity == "ok" else integrity,
        row_checksums_before=checksums_before,
        row_checksums_after=checksums_after,
        first_status=first.status,
        second_status=second.status,
        created=list(first.created),
        already_present=list(second.already_present),
        query_plans=plans,
        page_count_before=pages_before,
        page_count_after=pages_after,
        page_size=page_size,
        file_bytes_before=file_before,
        file_bytes_after=file_after,
        historical_rows_unchanged=unchanged,
        live_source_untouched=live_untouched,
        note=(
            f"{MIGRATION_ID} verified on isolated copy only. "
            "Live catalog was not migrated. Index overhead is additive pages, not rewritten history."
        ),
        extras={
            "first_created": first.created,
            "first_already": first.already_present,
            "index_bytes_estimate": (pages_after - pages_before) * page_size,
            "checklist": PRODUCTION_INDEX_MIGRATION_CHECKLIST,
        },
    )
