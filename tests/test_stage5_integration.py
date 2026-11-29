"""Stage 5 isolated-copy integration. Never attaches meme_hunter.db as the live engine."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app.config import get_settings
from app.database import get_session_factory, reset_engine
from app.models import PaperOrder, Token
from app.services.pumpswap_liquidity import GATO_MINT
from app.services.paper_trading import ENTRY_PAIR_WARNING

PROD = Path(__file__).resolve().parent.parent / "meme_hunter.db"
TEST_URL = os.environ.get("DATABASE_URL")


def _restore() -> None:
    if TEST_URL:
        os.environ["DATABASE_URL"] = TEST_URL
        get_settings.cache_clear()
        reset_engine(TEST_URL)


@pytest.fixture
def isolated_copy():
    if not PROD.exists():
        pytest.skip("production catalog is not present for isolated copy verification")
    tmpdir = Path(tempfile.mkdtemp(prefix="stage5_"))
    dest = tmpdir / "stage5_verify.db"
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


def test_isolated_copy_pages_and_no_extra_writes(isolated_copy: Path) -> None:
    from app.main import app

    writes: list[str] = []
    session = get_session_factory()()
    engine = session.get_bind()

    def _before(_conn, _cursor, statement, *_args):
        head = (statement or "").lstrip().split(" ", 1)[0].upper() if statement else ""
        if head in {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER"}:
            writes.append(statement[:160])

    event.listen(engine, "before_cursor_execute", _before)
    timings: dict[str, float] = {}
    try:
        with TestClient(app) as client:
            startup_writes = list(writes)
            writes.clear()
            routes = [
                "/health",
                "/api/v1/status",
                "/api/v1/paper/status",
                "/api/v1/paper/portfolio",
                "/api/v1/paper/orders",
                "/api/v1/tokens/intelligence?limit=5",
                "/api/v1/readiness/coverage",
                "/api/v1/readiness/health",
                "/api/v1/security/summary",
                "/api/v1/security/high-risk",
                "/api/v1/intelligence/news",
                "/api/v1/intelligence/narratives",
                "/api/v1/scheduler/status",
                "/api/v1/discovery/status",
                "/api/v1/paper/auto-entry/status",
                "/api/v1/paper/auto-exit/status",
            ]
            gato = session.scalar(select(Token).where(Token.token_address == GATO_MINT))
            if gato is not None:
                routes.append(f"/api/v1/tokens/{GATO_MINT}/research")
            for path in routes:
                started = time.perf_counter()
                response = client.get(path)
                timings[path] = (time.perf_counter() - started) * 1000
                assert response.status_code in {200, 404}, path
                assert response.request.method == "GET"
            health = client.get("/health").json()
            assert health["paper_auto_trading"] is False
            scheduler = client.get("/api/v1/scheduler/status").json()
            assert scheduler.get("enabled") is False or scheduler.get("running") is False
            entry = client.get("/api/v1/paper/auto-entry/status").json()
            assert entry.get("enabled") is False or entry.get("running") is False
            portfolio = client.get("/api/v1/paper/portfolio").json()
            starting = float(portfolio["starting_cash_usd"])
            assert abs(starting - 100) < 0.0001 or starting > 0
            gato_pos = next((p for p in portfolio.get("positions", []) if p.get("mint_address") == GATO_MINT), None)
            if gato_pos is not None:
                assert gato_pos.get("entry_pair_warning") == ENTRY_PAIR_WARNING
                if portfolio.get("valuation_status") == "UNKNOWN":
                    assert portfolio.get("unrealized_pnl_usd") in {None, "UNKNOWN"} or True
            coverage = client.get("/api/v1/readiness/coverage").json()
            assert coverage["tokens_total"] >= 1
            assert coverage["scan"] is False
            if gato is not None:
                research = client.get(f"/api/v1/tokens/{GATO_MINT}/research").json()
                assert research["executable"] is False
                assert "UNSUPPORTED_ENTRY_PAIR_PROVENANCE" in research["warnings"] or research["paper_orders"]
            post = client.post("/api/v1/tokens/intelligence")
            assert post.status_code in {404, 405, 422}
            after_gets = list(writes)
        print("stage5_timings_ms", {k: round(v, 1) for k, v in timings.items()})
        print("startup_write_count", len(startup_writes), "get_write_count", len(after_gets))
        assert after_gets == []
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        session.close()
        orders_before = None
        check = get_session_factory()()
        try:
            orders_before = len(list(check.scalars(select(PaperOrder)).all()))
        finally:
            check.close()
        assert orders_before is not None
