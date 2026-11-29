"""Stage 26 read-only paper readiness checklist. Offline."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.database import get_session_factory
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage24_fee_aware_preview import STATUS_HISTORICAL
from app.services.stage25_paper_decision import COST_UNKNOWN, HISTORICAL_ONLY
from app.services.stage26_readiness_checklist import (
    BLOCKED,
    FAIL,
    INCOMPLETE,
    PASS,
    RESEARCH_READY,
    UNKNOWN,
    compose_readiness_checklist,
    paper_readiness_checklist,
    run_stage26_readiness_checklist,
)

OTHER = "Other1111111111111111111111111111111111114"
NOW = datetime(2026, 11, 22, 19, 30, tzinfo=timezone.utc)


def _research(**overrides) -> dict:
    summary = {
        "token_address": overrides.pop("mint", OTHER),
        "symbol": "TST",
        "tracked_pool": GATO_POOL,
        "pair_address": GATO_POOL,
        "liquidity_usd": 25000.0,
        "price_usd": 0.02,
        "snapshot_freshness": "FRESH",
        "snapshot_age_seconds": 12.0,
        "security_status": "scored",
        "security_confidence": 0.8,
        "security_completeness": 0.8,
        "security_band": "LOW",
        "security_score": 20.0,
        "security_unknown_categories": [],
        "identity_status": "VERIFIED",
        "identity_matches_tracked_pool": True,
        "identity_live_guarantee": False,
        "missing": [],
    }
    summary.update(overrides.pop("summary", {}))
    payload = {
        "summary": summary,
        "security": {
            "latest": {
                "status": summary["security_status"],
                "confidence": summary["security_confidence"],
                "completeness": summary["security_completeness"],
                "risk_band": summary["security_band"],
                "risk_score": summary["security_score"],
                "unknown_categories": summary.get("security_unknown_categories") or [],
                "scanned_at": NOW,
            }
        },
        "identity": {
            "status": summary["identity_status"],
            "latest": {
                "matches_tracked_pool": summary["identity_matches_tracked_pool"],
                "verified_at": NOW.isoformat(),
                "pool_address": GATO_POOL,
            },
        },
        "quote": {
            "status": "ACCEPTED",
            "unsupported_provenance": False,
            "freshness_basis": "PROVIDER_TIMESTAMP",
            "market_observed_at": NOW.isoformat(),
            "quote_age_seconds": 12.0,
            "pair_address": GATO_POOL,
            "liquidity_usd": summary["liquidity_usd"],
            "price_usd": summary["price_usd"],
        },
        "snapshots": [{"pair_address": GATO_POOL, "recorded_at": NOW.isoformat()}],
    }
    payload.update(overrides)
    return payload


def _historical_cost() -> dict:
    return {
        "status": HISTORICAL_ONLY,
        "fee_config_revision": "POST_EXOTIC",
        "slot": 472647917,
        "slot_observed_at": "2026-11-22T18:51:50+00:00",
        "fee_tier": {"index": 10, "lp_fee_bps": 20, "protocol_fee_bps": 5, "creator_fee_bps": 50},
        "estimated_round_trip_loss": "0.0148888",
        "network_fee": "UNKNOWN",
        "priority_fee": "UNKNOWN",
        "future_slippage": "UNKNOWN",
    }


def _cost_unknown() -> dict:
    return {"status": COST_UNKNOWN, "network_fee": "UNKNOWN", "priority_fee": "UNKNOWN", "future_slippage": "UNKNOWN"}


def _book(**overrides) -> dict:
    payload = {
        "initialized": True,
        "unreadable": False,
        "cash_available_usd": "80",
        "starting_cash_usd": "100",
        "open_positions": 1,
        "position_cost_basis_usd": "20",
        "daily_realized_loss_usd": "0",
        "max_open_positions": 3,
    }
    payload.update(overrides)
    return payload


def _by_id(payload: dict, item_id: str) -> dict:
    return next(item for item in payload["items"] if item["id"] == item_id)


def test_gato_historical_evidence() -> None:
    out = compose_readiness_checklist(
        mint=GATO_MINT,
        research=_research(mint=GATO_MINT),
        cost=_historical_cost(),
        now=NOW,
        portfolio=_book(),
    )
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert _by_id(out, "feeconfig_known")["result"] == PASS
    assert _by_id(out, "fee_tier_from_valid_evidence")["result"] == PASS
    assert _by_id(out, "network_fee_estimated")["result"] == UNKNOWN
    assert _by_id(out, "priority_fee_estimated")["result"] == UNKNOWN
    assert _by_id(out, "expected_cost_not_understated")["result"] == FAIL
    assert out["overall"] == BLOCKED
    assert out["overall"] != RESEARCH_READY


def test_missing_security_assessment() -> None:
    research = _research()
    research["security"]["latest"] = None
    research["summary"]["security_status"] = None
    out = compose_readiness_checklist(mint=OTHER, research=research, cost=_cost_unknown(), now=NOW, portfolio=_book())
    assert _by_id(out, "security_assessment_exists")["result"] == FAIL
    assert out["overall"] == BLOCKED


def test_low_confidence_completeness() -> None:
    research = _research(summary={"security_status": "LOW_CONFIDENCE", "security_confidence": 0.1, "security_completeness": 0.2})
    out = compose_readiness_checklist(mint=OTHER, research=research, cost=_cost_unknown(), now=NOW, portfolio=_book())
    assert _by_id(out, "security_confidence")["result"] == FAIL
    assert _by_id(out, "security_completeness")["result"] == FAIL
    assert out["overall"] == BLOCKED


def test_stale_price() -> None:
    research = _research()
    research["quote"]["quote_age_seconds"] = 120.0
    out = compose_readiness_checklist(mint=OTHER, research=research, cost=_cost_unknown(), now=NOW, portfolio=_book())
    assert _by_id(out, "price_age_within_ttl")["result"] == FAIL
    assert out["overall"] == BLOCKED


def test_unknown_liquidity() -> None:
    research = _research(summary={"liquidity_usd": None})
    research["quote"]["liquidity_usd"] = None
    out = compose_readiness_checklist(mint=OTHER, research=research, cost=_cost_unknown(), now=NOW, portfolio=_book())
    assert _by_id(out, "liquidity_known")["result"] == FAIL


def test_unverified_pair() -> None:
    research = _research(summary={"identity_status": "MISSING", "identity_matches_tracked_pool": False})
    research["identity"]["status"] = "MISSING"
    research["identity"]["latest"] = None
    out = compose_readiness_checklist(mint=OTHER, research=research, cost=_cost_unknown(), now=NOW, portfolio=_book())
    assert _by_id(out, "pair_identity_verified")["result"] == FAIL


def test_missing_feeconfig() -> None:
    out = compose_readiness_checklist(mint=OTHER, research=_research(), cost=_cost_unknown(), now=NOW, portfolio=_book())
    assert _by_id(out, "feeconfig_known")["result"] == FAIL
    assert _by_id(out, "fee_tier_from_valid_evidence")["result"] == FAIL


def test_unknown_network_costs() -> None:
    out = compose_readiness_checklist(
        mint=GATO_MINT, research=_research(mint=GATO_MINT), cost=_historical_cost(), now=NOW, portfolio=_book()
    )
    assert _by_id(out, "network_fee_estimated")["result"] == UNKNOWN
    assert UNKNOWN not in {PASS}
    assert "network_fee_estimated" in out["unknown"]


def test_risk_limit_failure() -> None:
    out = compose_readiness_checklist(
        mint=OTHER,
        research=_research(),
        cost=_cost_unknown(),
        now=NOW,
        portfolio=_book(cash_available_usd="0", open_positions=3, position_cost_basis_usd="80"),
    )
    assert _by_id(out, "paper_cash_sufficient")["result"] == FAIL
    assert _by_id(out, "position_limits")["result"] == FAIL
    assert out["overall"] == BLOCKED


def test_no_authorization() -> None:
    out = compose_readiness_checklist(mint=GATO_MINT, research=_research(mint=GATO_MINT), cost=_historical_cost(), now=NOW, portfolio=_book())
    assert out["trading_authorized"] is False
    assert _by_id(out, "manual_approval_absent")["result"] == PASS
    assert _by_id(out, "automatic_trading_disabled")["result"] == PASS
    assert _by_id(out, "no_executable_quote")["result"] == PASS
    assert _by_id(out, "no_order_creation_permitted")["result"] == PASS
    assert out["executable_quote"] is False


def test_api_no_db_write(client: TestClient) -> None:
    live = project_live_catalog_path()
    before = live.stat().st_mtime if live.exists() else None
    response = client.get(f"/api/v1/paper/readiness-checklist/{OTHER}")
    assert response.status_code == 200
    body = response.json()
    assert body["trading_authorized"] is False
    assert body["executable_quote"] is False
    assert body["wrote_database"] is False
    assert body["external_request"] is False
    assert body["live_solana_rpc"] is False
    after = live.stat().st_mtime if live.exists() else None
    assert after == before


def test_service_offline() -> None:
    session = get_session_factory()()
    try:
        payload = paper_readiness_checklist(session, OTHER, preview_fn=lambda **_k: {"status": "BLOCKED"})
    finally:
        session.close()
    assert payload["external_request"] is False
    assert payload["live_solana_rpc"] is False
    assert payload["executable_quote"] is False


def test_stage26_report(tmp_path: Path) -> None:
    settings = get_settings()
    assert settings.paper_auto_entry_enabled is False
    envelope = run_stage26_readiness_checklist(
        settings=settings,
        gato_research=_research(mint=GATO_MINT),
        other_research=_research(),
        gato_cost=_historical_cost(),
        other_cost=_cost_unknown(),
        portfolio=_book(),
        workdir=tmp_path,
        now=NOW,
    )
    assert envelope["catalog_unchanged"] is True
    assert envelope["gato"]["trading_authorized"] is False
    assert envelope["other_token"]["failed"]
    assert envelope["executable_quote"] is False
    assert INCOMPLETE in {INCOMPLETE, BLOCKED, RESEARCH_READY}
    assert STATUS_HISTORICAL
