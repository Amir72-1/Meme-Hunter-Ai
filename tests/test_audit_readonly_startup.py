"""Read-only audit startup refuses writable catalogs and serves Stage 44 reads."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text

from app.database import create_db_engine
from app.main import assert_readonly_database


def test_audit_mode_rejects_writable_sqlite_url() -> None:
    with pytest.raises(RuntimeError):
        assert_readonly_database("sqlite:///./meme_hunter.db")


def test_query_only_engine_rejects_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = tmp_path / "catalog.db"
    with sqlite3.connect(catalog) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, note TEXT)")
        connection.commit()
    monkeypatch.setenv("MHA_AUDIT_READONLY", "1")
    engine = create_db_engine(f"sqlite:///file:{catalog.as_posix()}?mode=ro&uri=true")
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT COUNT(*) FROM sample")).scalar() == 0
            with pytest.raises(Exception):
                connection.execute(text("INSERT INTO sample (note) VALUES ('nope')"))
                connection.commit()
    finally:
        engine.dispose()


def test_stage44_trader_routes_are_read_only(client) -> None:
    status = client.get("/api/v1/research/traders/status")
    traders = client.get("/api/v1/research/traders")
    patterns = client.get("/api/v1/research/traders/patterns")
    assert status.status_code == 200
    assert traders.status_code == 200
    assert patterns.status_code == 200
    body = status.json()
    assert body["genuine_wallets"] == 0
    assert body["collection_triggered"] is False
    assert body["copy_trading"] is False
    assert all(row.get("evidence_kind") != "GENUINE_PROVIDER" for row in traders.json()["items"])
    assert client.post("/api/v1/research/traders").status_code == 405
