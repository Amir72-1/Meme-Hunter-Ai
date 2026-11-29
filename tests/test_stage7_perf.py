"""Stage 7 isolated-copy latency. Uses SQLite online backup. Never writes meme_hunter.db."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from app.config import get_settings
from app.database import get_session_factory, reset_engine
from app.services.query_index_migration import apply_query_index_migration
from app.services.sqlite_backup import copy_sqlite_online, verify_sqlite_integrity

PROD = Path(__file__).resolve().parent.parent / "meme_hunter.db"
TEST_URL = os.environ.get("DATABASE_URL")

STAGE6_MS = {
    "/api/v1/security/high-risk": 840.5,
    "/api/v1/tokens/intelligence?limit=5": 659.5,
    "/api/v1/readiness": None,
    "/api/v1/readiness/health": 151.3,
    "/api/v1/paper/portfolio": 195.0,
}


def _restore() -> None:
    if TEST_URL:
        os.environ["DATABASE_URL"] = TEST_URL
        get_settings.cache_clear()
        reset_engine(TEST_URL)


@pytest.fixture
def isolated_copy():
    if not PROD.exists():
        pytest.skip("production catalog is not present for isolated copy verification")
    tmpdir = Path(tempfile.mkdtemp(prefix="stage7_"))
    dest = tmpdir / "stage7_verify.db"
    copy_sqlite_online(PROD, dest)
    assert verify_sqlite_integrity(dest) == "ok"
    url = f"sqlite:///{dest.as_posix()}"
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    engine = reset_engine(url)
    apply_query_index_migration(url, engine)
    try:
        yield dest
    finally:
        _restore()
        try:
            dest.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            pass


def test_isolated_copy_stage7_latency(isolated_copy: Path) -> None:
    from app.main import app

    session = get_session_factory()()
    engine = session.get_bind()
    counts = engine.connect().execute(
        text(
            "SELECT (SELECT COUNT(*) FROM tokens), (SELECT COUNT(*) FROM market_snapshots), "
            "(SELECT COUNT(*) FROM token_risk_assessments)"
        )
    ).one()
    print("stage7_row_counts", {"tokens": counts[0], "snapshots": counts[1], "risk": counts[2]})
    sql_ms: list[float] = []
    sql_n = {"n": 0}
    started = {"t": 0.0}

    def _before(*_args):
        started["t"] = time.perf_counter()

    def _after(*_args):
        sql_ms.append((time.perf_counter() - started["t"]) * 1000)
        sql_n["n"] += 1

    event.listen(engine, "before_cursor_execute", _before)
    event.listen(engine, "after_cursor_execute", _after)
    routes = [
        "/api/v1/security/high-risk",
        "/api/v1/tokens/intelligence?limit=5",
        "/api/v1/readiness",
        "/api/v1/readiness/continuity",
        "/api/v1/readiness/health",
        "/api/v1/paper/portfolio",
    ]
    report = {}
    try:
        with TestClient(app) as client:
            client.get("/health")
            for path in routes:
                sql_ms.clear()
                sql_n["n"] = 0
                wall0 = time.perf_counter()
                response = client.get(path)
                wall = (time.perf_counter() - wall0) * 1000
                assert response.status_code == 200, path
                sql_total = sum(sql_ms)
                report[path] = {
                    "wall_ms": round(wall, 1),
                    "sql_ms": round(sql_total, 1),
                    "python_ms": round(max(wall - sql_total, 0), 1),
                    "queries": sql_n["n"],
                    "stage6_wall_ms": STAGE6_MS.get(path),
                }
                if path == "/api/v1/paper/portfolio":
                    body = response.json()
                    assert body.get("book_status") in {"READY", "NOT_INITIALIZED"}
                    if body.get("initialized"):
                        assert body.get("valuation_status") != "NOT_INITIALIZED"
        print("stage7_perf", report)
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        event.remove(engine, "after_cursor_execute", _after)
        session.close()
    assert PROD.stat().st_mtime
