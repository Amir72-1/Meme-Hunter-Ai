"""Read-only catalog coverage. Isolated test DB only."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory
from app.models import MarketSnapshot, OpportunityAssessment, Token, TokenRiskAssessment, utc_now
from app.services.catalog_coverage import get_catalog_coverage

MINT_A = "CovA11111111111111111111111111111111111111"
MINT_B = "CovB22222222222222222222222222222222222222"
MINT_C = "CovC33333333333333333333333333333333333333"


def _session() -> Session:
    return get_session_factory()()


def _clean() -> None:
    session = _session()
    session.execute(delete(OpportunityAssessment))
    session.execute(delete(TokenRiskAssessment))
    session.execute(delete(MarketSnapshot))
    session.execute(delete(Token))
    session.commit()
    session.close()


def _seed() -> None:
    _clean()
    session = _session()
    now = utc_now()
    a = Token(token_address=MINT_A, symbol="A", name="Alpha", chain="solana", last_discovered_at=now)
    b = Token(token_address=MINT_B, symbol="B", name="Beta", chain="solana", last_discovered_at=now)
    c = Token(token_address=MINT_C, symbol="C", name="Gamma", chain="solana", last_discovered_at=now)
    session.add_all([a, b, c])
    session.flush()
    session.add(
        MarketSnapshot(token_id=a.id, price_usd=1, liquidity_usd=1000, recorded_at=now - timedelta(minutes=2))
    )
    session.add(
        MarketSnapshot(token_id=b.id, price_usd=1, liquidity_usd=None, recorded_at=now - timedelta(hours=5))
    )
    session.add(
        TokenRiskAssessment(
            token_id=a.id,
            scanned_at=now,
            status="scored",
            observed_risk=10,
            observed_risk_band="lower",
            risk_score=10,
            risk_band="lower",
            confidence=0.9,
            completeness=0.9,
            explanation="observed lower",
        )
    )
    session.add(
        TokenRiskAssessment(
            token_id=b.id,
            scanned_at=now,
            status="INSUFFICIENT_DATA",
            confidence=0.1,
            completeness=0.1,
            explanation="incomplete",
        )
    )
    session.add(
        OpportunityAssessment(
            token_id=a.id,
            assessed_at=now,
            status="SCORED",
            ranking_label="WATCH",
            opportunity_score=40,
            positive_opportunity_score=40,
            confidence=0.8,
            data_completeness=0.8,
            explanation="scored",
        )
    )
    session.commit()
    session.close()


def test_coverage_distinguishes_unassessed_and_lower_band(client: TestClient) -> None:
    _seed()
    body = client.get("/api/v1/readiness/coverage").json()
    assert body["tokens_total"] == 3
    assert body["security"]["assessed"] == 2
    assert body["security"]["unassessed"] == 1
    assert body["security"]["observed_lower_band"] == 1
    assert body["security"]["insufficient_or_low_confidence"] == 1
    assert body["opportunity"]["evaluated"] == 1
    assert body["opportunity"]["unassessed"] == 2
    assert body["market"]["latest_snapshot_fresh"] == 1
    assert body["market"]["latest_snapshot_stale"] == 1
    assert body["market"]["latest_snapshot_missing"] == 1
    assert body["market"]["latest_missing_liquidity"] == 1
    assert body["executable"] is False
    assert body["wrote_database"] is False
    assert body["scan"] is False


def test_coverage_read_only_and_bounded_queries(client: TestClient, monkeypatch) -> None:
    _seed()
    session = _session()
    engine = session.get_bind()
    count = {"n": 0}

    def _before(*_args, **_kwargs) -> None:
        count["n"] += 1

    def _scan(*_args, **_kwargs):
        raise AssertionError("scan is not allowed")

    monkeypatch.setattr("app.services.opportunity_scan.assess_stored_token", _scan, raising=False)
    monkeypatch.setattr("app.services.security_scan.scan_tokens", _scan, raising=False)
    event.listen(engine, "before_cursor_execute", _before)
    try:
        get_catalog_coverage(session, get_settings())
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        session.close()
    assert count["n"] <= 24

    before = _session()
    tokens = len(list(before.scalars(select(Token)).all()))
    before.close()
    response = client.get("/api/v1/readiness/coverage")
    assert response.status_code == 200
    assert response.request.method == "GET"
    after = _session()
    assert len(list(after.scalars(select(Token)).all())) == tokens
    after.close()
    post = client.post("/api/v1/readiness/coverage")
    assert post.status_code in {404, 405, 422}
