"""Stage 6: dashboard GET routes must not mutate storage or start collection."""

from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app.database import get_session_factory
from app.models import OpportunityAssessment, Token
from app.services.pumpswap_liquidity import GATO_MINT

DASHBOARD_GETS = [
    "/health",
    "/api/v1/status",
    "/api/v1/paper/status",
    "/api/v1/paper/portfolio",
    "/api/v1/paper/orders",
    "/api/v1/tokens/intelligence?limit=5",
    "/api/v1/opportunities",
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


def _write_head(statement: str) -> str:
    return (statement or "").lstrip().split(" ", 1)[0].upper() if statement else ""


def test_dashboard_gets_do_not_mutate_or_call_out(client: TestClient) -> None:
    writes: list[str] = []
    outbound: list[str] = []
    session = get_session_factory()()
    engine = session.get_bind()

    def _before(_conn, _cursor, statement, *_args):
        head = _write_head(statement)
        if head in {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER"}:
            writes.append(statement[:200])

    def _rpc_boom(*_args, **_kwargs):
        outbound.append("solana_rpc")
        raise AssertionError("dashboard GET must not call Solana RPC")

    def _http_boom(*_args, **_kwargs):
        outbound.append("dex_http")
        raise AssertionError("dashboard GET must not call DexScreener/Gecko HTTP")

    event.listen(engine, "before_cursor_execute", _before)
    try:
        with (
            patch("app.services.solana_rpc.SolanaRpcClient.rpc", side_effect=_rpc_boom),
            patch("app.services.dexscreener_client.DexScreenerClient._request_json", side_effect=_http_boom),
            patch("app.services.geckoterminal_trades.GeckoTerminalClient._get_json", side_effect=_http_boom),
        ):
            writes.clear()
            opp_before = session.scalar(select(OpportunityAssessment.id).limit(1))
            for path in DASHBOARD_GETS:
                response = client.get(path)
                assert response.status_code in {200, 404}, path
            gato = session.scalar(select(Token).where(Token.token_address == GATO_MINT))
            if gato is not None:
                research = client.get(f"/api/v1/tokens/{GATO_MINT}/research")
                assert research.status_code == 200
            after = list(writes)
            opp_after_count = len(list(session.scalars(select(OpportunityAssessment.id)).all()))
        assert outbound == []
        assert after == [], after
        if opp_before is None:
            assert opp_after_count == 0
    finally:
        event.remove(engine, "before_cursor_execute", _before)
        session.close()
    scheduler = client.get("/api/v1/scheduler/status").json()
    assert scheduler.get("enabled") is False
    assert scheduler.get("running") is False
    assert scheduler.get("catchup_pending") is False
    assert scheduler.get("next_run_at") in {None, ""}
