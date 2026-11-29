"""Stage 6 isolated-copy latency. Never attaches meme_hunter.db as the live engine."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.config import get_settings
from app.database import get_session_factory, reset_engine

PROD = Path(__file__).resolve().parent.parent / "meme_hunter.db"
TEST_URL = os.environ.get("DATABASE_URL")

# Stage 5 isolated-catalog wall times (same copy source: meme_hunter.db).
STAGE5_MS = {
    "/api/v1/readiness/health": 16865.7,
    "/api/v1/tokens/intelligence?limit=5": 5249.4,
    "/api/v1/security/summary": 2760.5,
    "/api/v1/paper/portfolio": 452.5,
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
    tmpdir = Path(tempfile.mkdtemp(prefix="stage6_"))
    dest = tmpdir / "stage6_verify.db"
    shutil.copy2(PROD, dest)
    url = f"sqlite:///{dest.as_posix()}"
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    reset_engine(url)
    try:
        yield dest
    finally:
        _restore()
        try:
            dest.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            pass


def test_isolated_copy_latency_after_stage6(isolated_copy: Path) -> None:
    from app.main import app

    session = get_session_factory()()
    engine = session.get_bind()
    sql_ms: list[float] = []
    sql_count = {"n": 0}
    started_sql = {"t": 0.0}

    def _before(*_args):
        started_sql["t"] = time.perf_counter()

    def _after(*_args):
        sql_ms.append((time.perf_counter() - started_sql["t"]) * 1000)
        sql_count["n"] += 1

    event.listen(engine, "before_cursor_execute", _before)
    event.listen(engine, "after_cursor_execute", _after)
    routes = [
        "/api/v1/readiness/health",
        "/api/v1/tokens/intelligence?limit=5",
        "/api/v1/security/summary",
        "/api/v1/paper/portfolio",
    ]
    report: dict[str, dict[str, float | int]] = {}
    try:
        with TestClient(app) as client:
            client.get("/health")
            for path in routes:
                sql_ms.clear()
                sql_count["n"] = 0
                wall0 = time.perf_counter()
                response = client.get(path)
                wall = (time.perf_counter() - wall0) * 1000
                assert response.status_code == 200, path
                sql_total = sum(sql_ms)
                report[path] = {
                    "wall_ms": round(wall, 1),
                    "sql_ms": round(sql_total, 1),
                    "python_ms": round(max(wall - sql_total, 0), 1),
                    "queries": sql_count["n"],
                    "stage5_wall_ms": STAGE5_MS[path],
                }
        print("stage6_perf", report)
        for path, row in report.items():
            assert float(row["wall_ms"]) > 0
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        event.remove(engine, "after_cursor_execute", _after)
        session.close()
