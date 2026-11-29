"""Read-only GET /api/v1/tokens/{mint}/research. Isolated test DB only."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory
from app.models import (
    MarketSnapshot,
    OpportunityAssessment,
    PaperOrder,
    PaperPairIdentityEvidence,
    Token,
    TokenRiskAssessment,
    utc_now,
)
from app.services.paper_trading import ENTRY_PAIR_WARNING, ensure_default_portfolio
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.token_research import get_token_research
from tests.test_combined_quote_evidence import OTHER_POOL

MINT = "RschA1111111111111111111111111111111111111"
STALE_MINT = "RschB2222222222222222222222222222222222222"


def _session() -> Session:
    return get_session_factory()()


def _clean() -> None:
    session = _session()
    session.execute(delete(PaperOrder))
    session.execute(delete(OpportunityAssessment))
    session.execute(delete(TokenRiskAssessment))
    session.execute(delete(MarketSnapshot))
    if session.get_bind() is not None:
        from sqlalchemy import inspect as sa_inspect

        if sa_inspect(session.get_bind()).has_table("paper_pair_identity_evidence"):
            session.execute(delete(PaperPairIdentityEvidence))
    session.execute(delete(Token))
    session.commit()
    session.close()


def test_research_404(client: TestClient) -> None:
    _clean()
    response = client.get(f"/api/v1/tokens/{MINT}/research")
    assert response.status_code == 404


def test_research_missing_and_stale_evidence(client: TestClient) -> None:
    _clean()
    session = _session()
    now = utc_now()
    fresh = Token(token_address=MINT, symbol="RSH", name="Research", chain="solana", pair_address="pool-r", last_discovered_at=now)
    stale = Token(
        token_address=STALE_MINT, symbol="STL", name="Stale", chain="solana", pair_address="pool-s", last_discovered_at=now
    )
    session.add_all([fresh, stale])
    session.flush()
    session.add(
        MarketSnapshot(token_id=fresh.id, price_usd=0.1, liquidity_usd=1000, recorded_at=now - timedelta(minutes=2))
    )
    session.add(
        MarketSnapshot(token_id=stale.id, price_usd=None, liquidity_usd=None, recorded_at=now - timedelta(hours=8))
    )
    session.add(
        TokenRiskAssessment(
            token_id=stale.id,
            scanned_at=now - timedelta(days=3),
            status="INSUFFICIENT_DATA",
            confidence=0.1,
            completeness=0.1,
            explanation="incomplete",
            category_scores_json='[{"name":"lock","status":"UNKNOWN"}]',
        )
    )
    session.commit()
    session.close()

    missing = client.get(f"/api/v1/tokens/{MINT}/research").json()
    assert missing["summary"]["snapshot_freshness"] in {"FRESH", "STALE"}
    assert missing["executable"] is False
    assert missing["wrote_database"] is False
    assert missing["external_request"] is False
    assert missing["scan"] is False
    assert missing["quote"] is None
    assert "UNSUPPORTED_QUOTE_PROVENANCE" in missing["warnings"]
    assert missing["identity"]["live_guarantee"] is False
    assert missing["identity"]["executable"] is False

    stale_body = client.get(f"/api/v1/tokens/{STALE_MINT}/research").json()
    assert stale_body["summary"]["snapshot_freshness"] == "STALE"
    assert "STALE_DATA" in stale_body["warnings"]
    assert "INSUFFICIENT_SECURITY_CONFIDENCE" in stale_body["warnings"]
    assert "MISSING_MARKET_OBSERVATIONS" not in stale_body["warnings"] or stale_body["summary"]["price_usd"] is None
    assert "price" in stale_body["missing"] or stale_body["summary"]["price_usd"] is None
    assert stale_body["summary"]["security_status"] != "SAFE"


def test_bounded_history_and_no_n_plus_one() -> None:
    _clean()
    session = _session()
    now = utc_now()
    token = Token(token_address=MINT, symbol="RSH", name="Research", chain="solana", last_discovered_at=now)
    session.add(token)
    session.flush()
    session.add_all(
        [
            MarketSnapshot(token_id=token.id, price_usd=float(i), liquidity_usd=10, recorded_at=now - timedelta(minutes=i))
            for i in range(60)
        ]
    )
    session.commit()
    engine = session.get_bind()
    count = {"n": 0}

    def _before(*_args, **_kwargs) -> None:
        count["n"] += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        payload = get_token_research(session, get_settings(), MINT, history_limit=20)
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        session.close()
    assert payload is not None
    assert len(payload["snapshots"]) == 20
    assert payload["snapshot_truncated"] is True
    assert payload["snapshot_count"] == 60
    assert count["n"] <= 12


def test_no_writes_external_calls_or_scans(client: TestClient, monkeypatch) -> None:
    _clean()
    session = _session()
    token = Token(token_address=MINT, symbol="RSH", name="Research", chain="solana", last_discovered_at=utc_now())
    session.add(token)
    session.commit()
    session.close()

    calls: list[str] = []

    def _scan(*_args, **_kwargs):
        calls.append("scan")
        raise AssertionError("scan is not allowed")

    monkeypatch.setattr("app.services.opportunity_scan.assess_stored_token", _scan, raising=False)
    monkeypatch.setattr("app.services.security_scan.scan_tokens", _scan, raising=False)
    monkeypatch.setattr("app.services.paper_auto_entry.run_auto_entry_cycle", _scan, raising=False)
    monkeypatch.setattr("app.services.paper_auto_exit.run_auto_exit_cycle", _scan, raising=False)

    before = _session()
    token_count = len(list(before.scalars(select(Token)).all()))
    snap_count = len(list(before.scalars(select(MarketSnapshot)).all()))
    risk_count = len(list(before.scalars(select(TokenRiskAssessment)).all()))
    before.close()

    response = client.get(f"/api/v1/tokens/{MINT}/research")
    assert response.status_code == 200
    assert response.request.method == "GET"
    assert calls == []
    body = response.json()
    assert body["wrote_database"] is False
    assert body["external_request"] is False
    assert body["scan"] is False
    assert body["executable"] is False

    after = _session()
    assert len(list(after.scalars(select(Token)).all())) == token_count
    assert len(list(after.scalars(select(MarketSnapshot)).all())) == snap_count
    assert len(list(after.scalars(select(TokenRiskAssessment)).all())) == risk_count
    after.close()

    post = client.post(f"/api/v1/tokens/{MINT}/research")
    assert post.status_code in {404, 405, 422}

    status = client.get("/api/v1/scheduler/status").json()
    assert status.get("enabled") is False or status.get("running") is False
    auto = client.get("/api/v1/paper/auto-entry/status").json()
    assert auto.get("enabled") is False or auto.get("running") is False


def test_gato_paper_order_assumptions_not_rewritten(client: TestClient) -> None:
    _clean()
    session = _session()
    now = utc_now()
    token = Token(
        token_address=GATO_MINT,
        symbol="GATO",
        name="Gato",
        chain="solana",
        pair_address=GATO_POOL,
        last_discovered_at=now,
    )
    session.add(token)
    session.flush()
    portfolio = ensure_default_portfolio(session, get_settings())
    import json

    order = PaperOrder(
        portfolio_id=portfolio.id,
        client_order_id="research-gato",
        token_id=token.id,
        mint_address=GATO_MINT,
        side="BUY",
        status="FILLED",
        observed_price_usd="1.01000000",
        simulated_price_usd="1.01505000",
        fill_quantity="4.9",
        fill_notional_usd="4.98",
        fee_usd="0.014",
        slippage_usd="0.024",
        fee_bps="30.00000000",
        slippage_bps="50.00000000",
        assumptions_json=json.dumps(
            {
                "execution": "hypothetical_paper_fill",
                "proves_tradeability": False,
                "observed_price_field": "dexscreener_on_demand",
                "quote_pair_address": OTHER_POOL,
            }
        ),
        created_at=now,
        filled_at=now,
    )
    session.add(order)
    session.commit()
    observed = order.observed_price_usd
    session.close()

    body = client.get(f"/api/v1/tokens/{GATO_MINT}/research").json()
    assert body["paper_orders"]
    item = body["paper_orders"][0]
    assert item["recorded_entry_price"] == observed
    assert item["pool_address"] == OTHER_POOL
    assert item["tracked_pool"] == GATO_POOL
    assert item["entry_pair_warning"] == ENTRY_PAIR_WARNING
    assert item["rewritten"] is False
    assert item["fee_bps"] == "30.00000000"
    assert item["slippage_bps"] == "50.00000000"
    assert item["assumptions"]["quote_pair_address"] == OTHER_POOL
    assert any("different pool" in note.lower() for note in item["notes"])
    assert "UNSUPPORTED_ENTRY_PAIR_PROVENANCE" in body["warnings"]
    after = _session()
    stored = after.scalar(select(PaperOrder).where(PaperOrder.client_order_id == "research-gato"))
    assert stored is not None
    assert stored.observed_price_usd == observed
    after.close()
