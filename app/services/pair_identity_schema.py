"""Explicit additive migration for paper_pair_identity_evidence.

Never invoked by uvicorn --reload / init_db on the protected catalog.
Never drops tables. Refuses the live production meme_hunter.db path.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.engine.url import URL

from app.data_protection import (
    is_live_production_catalog,
    is_protected_catalog,
    project_live_catalog_path,
)
from app.services.pumpswap_pair_identity import TABLE_NAME

logger = logging.getLogger("meme_hunter.pair_identity_schema")

MIGRATION_ID = "2B.1.25_paper_pair_identity_evidence"

REQUIRED_COLUMNS: dict[str, str] = {
    "id": "INTEGER",
    "token_id": "INTEGER",
    "mint_address": "VARCHAR",
    "pool_address": "VARCHAR",
    "chain": "VARCHAR",
    "program_id": "VARCHAR",
    "pool_discriminator": "VARCHAR",
    "expected_base_mint": "VARCHAR",
    "verified_base_mint": "VARCHAR",
    "expected_quote_mint": "VARCHAR",
    "verified_quote_mint": "VARCHAR",
    "base_vault": "VARCHAR",
    "quote_vault": "VARCHAR",
    "base_vault_token_program": "VARCHAR",
    "quote_vault_token_program": "VARCHAR",
    "base_vault_owner": "VARCHAR",
    "quote_vault_owner": "VARCHAR",
    "base_vault_mint": "VARCHAR",
    "quote_vault_mint": "VARCHAR",
    "base_decimals": "INTEGER",
    "quote_decimals": "INTEGER",
    "context_slot": "INTEGER",
    "block_time": "INTEGER",
    "slot_observed_at": "DATETIME",
    "verified_at": "DATETIME",
    "status": "VARCHAR",
    "reject_reason": "VARCHAR",
    "evidence_source": "VARCHAR",
    "slot_time_basis": "VARCHAR",
    "identity_freshness_policy": "VARCHAR",
    "previous_evidence_id": "INTEGER",
    "notes": "TEXT",
    "details_json": "TEXT",
    "ingested_at": "DATETIME",
}

REQUIRED_INDEXES = (
    "ix_paper_pair_identity_mint_ingested",
    "ix_paper_pair_identity_mint",
)

CREATE_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
    id INTEGER PRIMARY KEY,
    token_id INTEGER,
    mint_address VARCHAR(88) NOT NULL,
    pool_address VARCHAR(88) NOT NULL,
    chain VARCHAR(32) NOT NULL DEFAULT 'solana',
    program_id VARCHAR(88),
    pool_discriminator VARCHAR(32),
    expected_base_mint VARCHAR(88) NOT NULL,
    verified_base_mint VARCHAR(88),
    expected_quote_mint VARCHAR(88) NOT NULL,
    verified_quote_mint VARCHAR(88),
    base_vault VARCHAR(88),
    quote_vault VARCHAR(88),
    base_vault_token_program VARCHAR(88),
    quote_vault_token_program VARCHAR(88),
    base_vault_owner VARCHAR(88),
    quote_vault_owner VARCHAR(88),
    base_vault_mint VARCHAR(88),
    quote_vault_mint VARCHAR(88),
    base_decimals INTEGER,
    quote_decimals INTEGER,
    context_slot INTEGER,
    block_time INTEGER,
    slot_observed_at DATETIME,
    verified_at DATETIME NOT NULL,
    status VARCHAR(32) NOT NULL,
    reject_reason VARCHAR(64),
    evidence_source VARCHAR(64) NOT NULL,
    slot_time_basis VARCHAR(32),
    identity_freshness_policy VARCHAR(32) NOT NULL DEFAULT 'NO_MARKET_QUOTE_TTL',
    previous_evidence_id INTEGER,
    notes TEXT,
    details_json TEXT,
    ingested_at DATETIME NOT NULL
)
"""

CREATE_TABLE_WITH_FK_SQL = (
    CREATE_TABLE_SQL.rstrip()[:-1]
    + ",\n    FOREIGN KEY(token_id) REFERENCES tokens(id) ON DELETE SET NULL\n)\n"
)

CREATE_INDEX_SQL = (
    f"CREATE INDEX IF NOT EXISTS ix_paper_pair_identity_mint_ingested "
    f"ON {TABLE_NAME} (mint_address, ingested_at)",
    f"CREATE INDEX IF NOT EXISTS ix_paper_pair_identity_mint ON {TABLE_NAME} (mint_address)",
)

TRIGGER_SQL = (
    f"CREATE TRIGGER IF NOT EXISTS protect_delete_{TABLE_NAME} "
    f"BEFORE DELETE ON {TABLE_NAME} BEGIN SELECT RAISE(ABORT, "
    f"'DESTRUCTIVE_OP_BLOCKED: {TABLE_NAME} rows are preserved'); END;",
    f"CREATE TRIGGER IF NOT EXISTS protect_update_{TABLE_NAME} "
    f"BEFORE UPDATE ON {TABLE_NAME} BEGIN SELECT RAISE(ABORT, "
    f"'DESTRUCTIVE_OP_BLOCKED: {TABLE_NAME} is append-only'); END;",
)


class PairIdentityMigrationError(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass
class PairIdentityMigrationResult:
    migration_id: str = MIGRATION_ID
    database_url: str = ""
    table_existed: bool = False
    created_table: bool = False
    indexes_ensured: bool = False
    triggers_installed: bool = False
    compatible: bool = False
    status: str = "NOT_RUN"
    note: str = ""
    columns: list[str] = field(default_factory=list)

    def as_public(self) -> dict[str, object]:
        return {
            "migration_id": self.migration_id,
            "table": TABLE_NAME,
            "table_existed": self.table_existed,
            "created_table": self.created_table,
            "indexes_ensured": self.indexes_ensured,
            "triggers_installed": self.triggers_installed,
            "compatible": self.compatible,
            "status": self.status,
            "columns": self.columns,
            "dropped_tables": False,
            "rewrote_history": False,
            "note": self.note,
        }


def _normalize_type(raw: str | None) -> str:
    value = (raw or "").upper().split("(")[0].strip()
    aliases = {
        "INT": "INTEGER",
        "TINYINT": "INTEGER",
        "SMALLINT": "INTEGER",
        "BIGINT": "INTEGER",
        "TIMESTAMP": "DATETIME",
        "DATE": "DATETIME",
        "CHAR": "VARCHAR",
        "NVARCHAR": "VARCHAR",
        "CLOB": "TEXT",
    }
    return aliases.get(value, value)


def verify_pair_identity_schema(engine: Engine) -> tuple[bool, list[str], str | None]:
    inspector = inspect(engine)
    if TABLE_NAME not in inspector.get_table_names():
        return False, [], "MISSING_TABLE"
    columns = inspector.get_columns(TABLE_NAME)
    names = [str(column["name"]) for column in columns]
    present = {name: _normalize_type(str(column.get("type", ""))) for name, column in ((c["name"], c) for c in columns)}
    missing = [name for name in REQUIRED_COLUMNS if name not in present]
    if missing:
        return False, names, f"MISSING_COLUMNS:{','.join(missing)}"
    mismatched = [
        name
        for name, expected in REQUIRED_COLUMNS.items()
        if present.get(name) and expected and present[name] not in {expected, ""}
    ]
    # SQLite type affinity can report VARCHAR as VARCHAR; INTEGER PK as INTEGER.
    # Empty type strings are treated as compatible (rare).
    if mismatched:
        # Allow DATETIME vs TIMESTAMP already aliased. INTEGER vs NUMERIC fail.
        real = []
        for name in mismatched:
            got = present[name]
            expected = REQUIRED_COLUMNS[name]
            if expected == "VARCHAR" and got in {"TEXT", "VARCHAR"}:
                continue
            if expected == "TEXT" and got in {"TEXT", "VARCHAR", "CLOB"}:
                continue
            if expected == "DATETIME" and got in {"DATETIME", "TIMESTAMP"}:
                continue
            real.append(f"{name}:{got}")
        if real:
            return False, names, f"TYPE_MISMATCH:{','.join(real)}"
    return True, names, None


def apply_pair_identity_schema(
    database_url: str,
    engine: Engine,
    *,
    cwd: Path | None = None,
) -> PairIdentityMigrationResult:
    """Create the identity table if absent. Idempotent. Never drops history."""

    result = PairIdentityMigrationResult(database_url=database_url)
    url = make_url(database_url) if not isinstance(database_url, URL) else database_url
    if str(url.drivername) != "sqlite":
        raise PairIdentityMigrationError("UNSUPPORTED_DATABASE", "Identity migration is SQLite-only.")
    if is_live_production_catalog(str(database_url), cwd=cwd):
        raise PairIdentityMigrationError(
            "LIVE_PRODUCTION_REFUSED",
            f"Refusing to migrate live production catalog {project_live_catalog_path()}. "
            "Use an isolated copy.",
        )
    compatible, columns, problem = verify_pair_identity_schema(engine)
    result.columns = columns
    inspector = inspect(engine)
    existed = TABLE_NAME in inspector.get_table_names()
    result.table_existed = existed
    if existed and not compatible:
        raise PairIdentityMigrationError(
            "SCHEMA_INCOMPATIBLE",
            f"Existing {TABLE_NAME} is not a valid identity schema ({problem}). "
            "The table is not dropped or rewritten.",
        )
    if existed and compatible:
        with engine.begin() as connection:
            for sql in CREATE_INDEX_SQL:
                connection.exec_driver_sql(sql)
            if is_protected_catalog(str(database_url), cwd=cwd):
                for sql in TRIGGER_SQL:
                    connection.exec_driver_sql(sql)
                result.triggers_installed = True
        result.indexes_ensured = True
        result.compatible = True
        result.created_table = False
        result.status = "ALREADY_PRESENT"
        result.note = "Compatible identity table left unchanged. Indexes/triggers ensured."
        result.columns = verify_pair_identity_schema(engine)[1]
        return result

    tables = set(inspect(engine).get_table_names())
    create_sql = CREATE_TABLE_WITH_FK_SQL if "tokens" in tables else CREATE_TABLE_SQL
    with engine.begin() as connection:
        connection.exec_driver_sql(create_sql)
        for sql in CREATE_INDEX_SQL:
            connection.exec_driver_sql(sql)
        if is_protected_catalog(str(database_url), cwd=cwd):
            for sql in TRIGGER_SQL:
                connection.exec_driver_sql(sql)
            result.triggers_installed = True
    compatible, columns, problem = verify_pair_identity_schema(engine)
    if not compatible:
        raise PairIdentityMigrationError(
            "SCHEMA_INCOMPATIBLE",
            f"Identity table create did not yield a compatible schema ({problem}).",
        )
    result.created_table = True
    result.indexes_ensured = True
    result.compatible = True
    result.columns = columns
    result.status = "CREATED"
    result.note = (
        "Additive create only. No historical tables were dropped. "
        "This function is not called from uvicorn reload."
    )
    logger.info("Applied %s created=%s protected_triggers=%s", MIGRATION_ID, True, result.triggers_installed)
    return result


def live_catalog_untouched_snapshot() -> dict[str, object]:
    path = project_live_catalog_path()
    exists = path.exists()
    return {
        "path": str(path),
        "exists": exists,
        "size_bytes": int(path.stat().st_size) if exists else None,
        "mtime_epoch": path.stat().st_mtime if exists else None,
        "migrated_this_stage": False,
    }
