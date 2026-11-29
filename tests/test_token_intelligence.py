"""Read-only unified token intelligence API."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory
from app.models import MarketSnapshot, OpportunityAssessment, Token, TokenRiskAssessment, utc_now
from app.services.token_intelligence import list_token_intelligence
MINT_A = "IntelA111111111111111111111111111111111111"
MINT_B = "IntelB222222222222222222222222222222222222"
MINT_C = "IntelC333333333333333333333333333333333333"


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


def _add_token(session: Session, mint: str, symbol: str, name: str, discovered) -> Token:
    token = Token(
        token_address=mint,
        symbol=symbol,
        name=name,
        chain="solana",
        pair_address=f"pool-{symbol}",
        last_discovered_at=discovered,
    )
    session.add(token)
    session.flush()
    return token


def _seed() -> None:
    _clean()
    session = _session()
    now = utc_now()
    alpha = _add_token(session, MINT_A, "ALP", "Alpha", now)
    beta = _add_token(session, MINT_B, "BET", "Beta", now - timedelta(hours=1))
    gamma = _add_token(session, MINT_C, "GAM", "Gamma", now - timedelta(hours=2))
    session.add_all(
        [
            MarketSnapshot(
                token_id=alpha.id,
                price_usd=0.00001234,
                liquidity_usd=25000,
                market_cap=100000,
                recorded_at=now - timedelta(minutes=5),
            ),
            MarketSnapshot(
                token_id=alpha.id,
                price_usd=0.00001,
                liquidity_usd=20000,
                recorded_at=now - timedelta(hours=3),
            ),
            MarketSnapshot(
                token_id=beta.id,
                price_usd=1.5,
                liquidity_usd=None,
                recorded_at=now - timedelta(hours=5),
            ),
            OpportunityAssessment(
                token_id=alpha.id,
                assessed_at=now - timedelta(minutes=5),
                status="SCORED",
                ranking_label="HIGH_OPPORTUNITY",
                opportunity_score=80,
                positive_opportunity_score=82,
                security_adjustment=-2,
                confidence=0.72,
                data_completeness=0.8,
                explanation="stored scored",
                snapshot_count=2,
                last_snapshot_at=now - timedelta(minutes=5),
            ),
            OpportunityAssessment(
                token_id=beta.id,
                assessed_at=now - timedelta(hours=6),
                status="SCORED",
                ranking_label="HIGH_OPPORTUNITY",
                opportunity_score=90,
                positive_opportunity_score=90,
                security_adjustment=0,
                confidence=0.8,
                data_completeness=0.8,
                explanation="stale stored",
                snapshot_count=1,
                last_snapshot_at=now - timedelta(hours=10),
            ),
            TokenRiskAssessment(
                token_id=alpha.id,
                scanned_at=now - timedelta(minutes=4),
                observed_at=now - timedelta(minutes=4),
                status="scored",
                observed_risk=40,
                observed_risk_band="moderate",
                risk_score=40,
                risk_band="moderate",
                confidence=0.7,
                completeness=0.7,
                category_scores_json="[]",
                explanation="ok",
            ),
            TokenRiskAssessment(
                token_id=gamma.id,
                scanned_at=now,
                observed_at=now,
                status="insufficient_data",
                observed_risk=None,
                risk_score=None,
                confidence=0.1,
                completeness=0.1,
                category_scores_json='[{"name":"lock","status":"UNKNOWN"}]',
                explanation="thin",
            ),
        ]
    )
    session.commit()
    session.close()


def test_intelligence_route_not_captured_by_mint_path(client: TestClient) -> None:
    _seed()
    response = client.get("/api/v1/tokens/intelligence")
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 3
    assert payload["limit"] == 20
    mints = {item["token_address"] for item in payload["items"]}
    assert mints == {MINT_A, MINT_B, MINT_C}


def test_pagination_search_and_sort(client: TestClient) -> None:
    _seed()
    page = client.get("/api/v1/tokens/intelligence", params={"limit": 1, "offset": 0, "sort": "symbol", "order": "asc"})
    assert page.status_code == 200
    body = page.json()
    assert body["total"] == 3
    assert len(body["items"]) == 1
    assert body["items"][0]["symbol"] == "ALP"
    page2 = client.get("/api/v1/tokens/intelligence", params={"limit": 1, "offset": 1, "sort": "symbol", "order": "asc"})
    assert page2.json()["items"][0]["symbol"] == "BET"
    search = client.get("/api/v1/tokens/intelligence", params={"q": "gamma"})
    assert search.json()["total"] == 1
    assert search.json()["items"][0]["symbol"] == "GAM"
    liq = client.get("/api/v1/tokens/intelligence", params={"min_liquidity": 10000})
    assert {item["symbol"] for item in liq.json()["items"]} == {"ALP"}


def test_missing_stale_and_latest_snapshot(client: TestClient) -> None:
    _seed()
    payload = client.get("/api/v1/tokens/intelligence", params={"q": "ALP"}).json()["items"][0]
    assert payload["price_usd"] == 0.00001234
    assert payload["liquidity_usd"] == 25000
    assert payload["opportunity_status"] == "SCORED"
    assert payload["opportunity_classification"] == "HIGH_OPPORTUNITY"
    assert payload["opportunity_stale"] is False
    assert payload["security_status"] == "scored" or payload["security_status"] == "SCORED"
    beta = client.get("/api/v1/tokens/intelligence", params={"q": "BET"}).json()["items"][0]
    assert beta["liquidity_usd"] is None
    assert "liquidity" in beta["missing"]
    assert beta["snapshot_freshness"] == "STALE"
    assert beta["opportunity_stale"] is True
    assert beta["opportunity_score"] is None or beta["opportunity_stale"] is True
    gamma = client.get("/api/v1/tokens/intelligence", params={"q": "GAM"}).json()["items"][0]
    assert gamma["opportunity_status"] is None
    assert "opportunity" in gamma["missing"]
    assert gamma["security_score"] is None
    assert "lock" in gamma["security_unknown_categories"]
    assert gamma["identity_status"] in {"MISSING", "IDENTITY_NOT_CONFIGURED"}
    assert gamma["identity_live_guarantee"] is False
    assert gamma["identity_configured"] is (gamma["identity_status"] != "IDENTITY_NOT_CONFIGURED")


def test_insufficient_is_not_high_opportunity(client: TestClient) -> None:
    _clean()
    session = _session()
    token = _add_token(session, MINT_A, "LOW", "Low", utc_now())
    session.add(
        OpportunityAssessment(
            token_id=token.id,
            assessed_at=utc_now(),
            status="INSUFFICIENT_DATA",
            ranking_label="HIGH_OPPORTUNITY",
            opportunity_score=99,
            positive_opportunity_score=None,
            security_adjustment=0,
            confidence=0.1,
            data_completeness=0.1,
            explanation="bad stored label",
            snapshot_count=0,
        )
    )
    session.commit()
    session.close()
    item = client.get("/api/v1/tokens/intelligence").json()["items"][0]
    assert item["opportunity_status"] == "INSUFFICIENT_DATA"
    assert item["opportunity_classification"] != "HIGH_OPPORTUNITY"
    assert item["opportunity_score"] is None


def test_bounded_queries_not_n_plus_one() -> None:
    _seed()
    session = _session()
    engine = session.get_bind()
    count = {"n": 0}

    def _before(*_args, **_kwargs) -> None:
        count["n"] += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        list_token_intelligence(session, get_settings(), limit=20, offset=0)
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        session.close()
    assert count["n"] <= 8


def test_get_is_read_only_and_does_not_call_out(client: TestClient, monkeypatch) -> None:
    _seed()
    calls: list[str] = []

    def _forbidden(*_args, **_kwargs):
        calls.append("http")
        raise AssertionError("external request is not allowed")

    monkeypatch.setattr("app.services.dexscreener_client.httpx.AsyncClient.request", _forbidden, raising=False)
    before = _session()
    token_count = len(list(before.scalars(select(Token)).all()))
    snap_count = len(list(before.scalars(select(MarketSnapshot)).all()))
    before.close()
    response = client.get("/api/v1/tokens/intelligence")
    assert response.status_code == 200
    assert response.request.method == "GET"
    assert calls == []
    after = _session()
    assert len(list(after.scalars(select(Token)).all())) == token_count
    assert len(list(after.scalars(select(MarketSnapshot)).all())) == snap_count
    after.close()
    status = client.get("/api/v1/scheduler/status").json()
    assert status.get("enabled") is False or status.get("running") is False
