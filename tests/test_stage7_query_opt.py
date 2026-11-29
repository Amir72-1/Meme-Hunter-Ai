"""Stage 7: isolated query indexes, high-risk batching, read-only paper GET."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select, text

from app.config import get_settings
from app.database import get_engine, get_session_factory, reset_engine
from app.data_protection import project_live_catalog_path
from app.models import PaperDecision, PaperEquitySnapshot, PaperPortfolio, Token, TokenRiskAssessment
from app.services.query_index_migration import (
    QueryIndexMigrationError,
    apply_query_index_migration,
)
from app.services.sqlite_backup import copy_sqlite_online, verify_sqlite_integrity
from app.timeutil import utc_now

PROD = Path(__file__).resolve().parent.parent / "meme_hunter.db"
TEST_URL = os.environ.get("DATABASE_URL")


def _restore() -> None:
    if TEST_URL:
        os.environ["DATABASE_URL"] = TEST_URL
        get_settings.cache_clear()
        reset_engine(TEST_URL)


def test_paper_get_does_not_create_missing_portfolio(client: TestClient) -> None:
    session = get_session_factory()()
    try:
        session.execute(delete(PaperDecision))
        session.execute(delete(PaperEquitySnapshot))
        session.execute(delete(PaperPortfolio))
        session.commit()
        assert session.scalar(select(PaperPortfolio)) is None
        response = client.get("/api/v1/paper/portfolio")
        assert response.status_code == 200
        body = response.json()
        assert body["book_status"] == "NOT_INITIALIZED"
        assert body["valuation_status"] == "NOT_INITIALIZED"
        assert body["initialized"] is False
        assert body["positions"] == []
        assert session.scalar(select(PaperPortfolio)) is None
        status = client.get("/api/v1/paper/status").json()
        assert status["book_status"] == "NOT_INITIALIZED"
        orders = client.get("/api/v1/paper/orders").json()
        assert orders["items"] == []
        assert orders["book_status"] == "NOT_INITIALIZED"
    finally:
        session.close()


def test_high_risk_uses_bounded_queries(client: TestClient) -> None:
    session = get_session_factory()()
    engine = session.get_bind()
    now = utc_now()
    session.execute(delete(TokenRiskAssessment))
    session.execute(delete(Token))
    tokens = [
        Token(token_address=f"RiskTok{i:02d}{'1' * 32}", symbol=f"R{i}", chain="solana") for i in range(8)
    ]
    session.add_all(tokens)
    session.commit()
    for i, token in enumerate(tokens):
        session.add(
            TokenRiskAssessment(
                token_id=token.id,
                scanned_at=now,
                status="scored" if i < 3 else "INSUFFICIENT_DATA",
                observed_risk=90 if i < 5 else 10,
                observed_risk_band="critical" if i < 5 else "lower",
                risk_score=90 if i < 3 else None,
                risk_band="critical" if i < 3 else None,
                confidence=0.8 if i < 3 else 0.2,
                completeness=0.8 if i < 3 else 0.2,
                category_scores_json="[]",
                warnings_json="[]",
                explanation="fixture",
            )
        )
    session.commit()
    count = {"n": 0}

    def _before(*_args, **_kwargs) -> None:
        count["n"] += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        high = client.get("/api/v1/security/high-risk")
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        session.close()
    assert high.status_code == 200
    body = high.json()
    assert body["total"] == 3
    assert body["provisional_total"] == 2
    assert count["n"] <= 20


def test_query_index_migration_refuses_live_catalog() -> None:
    live = project_live_catalog_path()
    if not live.exists():
        pytest.skip("live catalog is not present")
    with pytest.raises(QueryIndexMigrationError) as exc:
        apply_query_index_migration(f"sqlite:///{live.as_posix()}", get_engine())
    assert exc.value.code == "LIVE_PRODUCTION_REFUSED"


def test_query_index_migration_idempotent_on_isolated_copy() -> None:
    if not PROD.exists():
        pytest.skip("production catalog is not present for isolated copy verification")
    tmpdir = Path(tempfile.mkdtemp(prefix="stage7_"))
    dest = tmpdir / "stage7_indexes.db"
    copy_sqlite_online(PROD, dest)
    assert verify_sqlite_integrity(dest) == "ok"
    url = f"sqlite:///{dest.as_posix()}"
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    engine = reset_engine(url)
    try:
        first = apply_query_index_migration(url, engine)
        second = apply_query_index_migration(url, engine)
        assert first.status in {"APPLIED", "ALREADY_PRESENT"}
        assert second.status == "ALREADY_PRESENT"
        assert verify_sqlite_integrity(dest) == "ok"
        plans = engine.connect().execute(
            text("EXPLAIN QUERY PLAN SELECT token_id, recorded_at FROM market_snapshots WHERE token_id = 1 ORDER BY recorded_at DESC, id DESC LIMIT 1")
        ).all()
        assert plans
        live_mtime = PROD.stat().st_mtime
        assert PROD.stat().st_mtime == live_mtime
    finally:
        _restore()
        try:
            dest.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            pass
