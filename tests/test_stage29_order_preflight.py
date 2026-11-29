"""Stage 29 read-only paper-order preflight. Offline. No orders."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.database import get_session_factory
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage25_paper_decision import COST_UNKNOWN, HISTORICAL_ONLY
from app.services.stage26_readiness_checklist import FAIL, PASS, UNKNOWN
from app.services.stage29_order_preflight import (
    NOT_GRANTED,
    compose_order_preflight,
    paper_order_preflight,
    parse_instruction,
    parse_size,
    run_stage29_order_preflight,
)

OTHER = "Other1111111111111111111111111111111111113"
NOW = datetime(2026, 11, 22, 19, 30, tzinfo=timezone.utc)


def _research(**overrides) -> dict:
    summary = {
        "token_address": overrides.pop("mint", OTHER),
        "tracked_pool": GATO_POOL,
        "pair_address": GATO_POOL,
        "liquidity_usd": 25000.0,
        "price_usd": 0.02,
        "security_status": "scored",
        "security_confidence": 0.8,
        "security_completeness": 0.8,
        "security_band": "LOW",
        "identity_status": "VERIFIED",
        "identity_matches_tracked_pool": True,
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
                "scanned_at": NOW,
            }
        },
        "identity": {
            "status": summary["identity_status"],
            "latest": {"matches_tracked_pool": True, "verified_at": NOW.isoformat(), "pool_address": GATO_POOL},
        },
        "quote": {
            "status": "ACCEPTED",
            "freshness_basis": "PROVIDER_TIMESTAMP",
            "market_observed_at": NOW.isoformat(),
            "quote_age_seconds": 12.0,
            "pair_address": GATO_POOL,
            "liquidity_usd": summary["liquidity_usd"],
            "price_usd": summary["price_usd"],
        },
    }
    payload.update(overrides)
    return payload


def _historical_cost() -> dict:
    return {
        "status": HISTORICAL_ONLY,
        "slot": 472647917,
        "estimated_round_trip_loss": "0.0148888",
        "network_fee": "UNKNOWN",
        "priority_fee": "UNKNOWN",
    }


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


def _by_id(payload: dict, gate_id: str) -> dict:
    return next(item for item in payload["gates"] if item["id"] == gate_id)


def _base(**kwargs):
    params = {
        "mint": GATO_MINT,
        "research": _research(mint=GATO_MINT),
        "cost": _historical_cost(),
        "now": NOW,
        "portfolio": _book(),
    }
    params.update(kwargs)
    return compose_order_preflight(**params)


def test_buy_and_sell_scenarios() -> None:
    buy = _base(direction="BUY")
    sell = _base(direction="SELL")
    assert buy["direction"] == "BUY"
    assert sell["direction"] == "SELL"
    assert buy["human_authorization_status"] == NOT_GRANTED
    assert sell["trading_authorized"] is False
    assert buy["order_created"] is False
    assert sell["transaction_constructed"] is False


def test_invalid_mint_and_order_size(client: TestClient) -> None:
    short = client.get("/api/v1/paper/order-preflight/short")
    assert short.status_code == 422
    bad_size = client.get(f"/api/v1/paper/order-preflight/{GATO_MINT}", params={"size": "-1"})
    assert bad_size.status_code == 422
    with pytest.raises(ValueError):
        parse_size("0")
    with pytest.raises(ValueError):
        parse_size("not-a-number")


def test_unknown_instruction_variant() -> None:
    with pytest.raises(ValueError, match="UNKNOWN_INSTRUCTION_VARIANT"):
        parse_instruction("swap_everything", "BUY")
    out = _base(instruction=None)
    assert _by_id(out, "instruction_variant_eligibility")["result"] == UNKNOWN
    assert out["instruction_variant_uncertainty"] is True


def test_cashback_v2_incompatibility() -> None:
    out = _base(instruction="buy_v2", extras={"pool_observation": {"is_cashback_coin": True}})
    assert _by_id(out, "instruction_variant_eligibility")["result"] == FAIL
    unknown_cashback = _base(instruction="buy_v2")
    assert _by_id(unknown_cashback, "instruction_variant_eligibility")["result"] == UNKNOWN


def test_missing_ata_evidence() -> None:
    out = _base(instruction="buy", extras={"ata_observation": {}})
    evidence = _by_id(out, "transaction_account_requirements")["evidence"]
    assert evidence["ata_existence"] == UNKNOWN
    assert "user_ata_existence" in evidence["missing"]
    missing = _base(instruction="buy", extras={"ata_observation": {"user_output_ata_exists": False}})
    assert _by_id(missing, "transaction_account_requirements")["result"] == FAIL


def test_missing_wsol_requirements() -> None:
    out = _base(instruction="buy")
    evidence = _by_id(out, "transaction_account_requirements")["evidence"]
    assert evidence["wsol_required"] is True
    assert evidence["wsol_ready"] == UNKNOWN
    assert "wsol_wrap_or_unwrap" in evidence["missing"]


def test_missing_signature_count_and_compute() -> None:
    out = _base()
    evidence = _by_id(out, "transaction_account_requirements")["evidence"]
    assert evidence["signature_count"] == UNKNOWN
    assert evidence["compute_unit_limit"] == UNKNOWN
    assert evidence["compute_unit_price"] == UNKNOWN
    assert _by_id(out, "network_fee_evidence")["result"] == UNKNOWN
    assert _by_id(out, "priority_fee_evidence")["result"] == UNKNOWN


def test_historical_feeconfig() -> None:
    out = _base()
    assert _by_id(out, "feeconfig_applicability")["result"] == PASS
    assert _by_id(out, "feeconfig_applicability")["evidence"]["historical_only"] is True
    assert out["feeconfig_status"] == HISTORICAL_ONLY
    other = compose_order_preflight(
        mint=OTHER, research=_research(), cost={"status": COST_UNKNOWN}, now=NOW, portfolio=_book()
    )
    assert _by_id(other, "feeconfig_applicability")["result"] == FAIL


def test_stale_price() -> None:
    research = _research(mint=GATO_MINT)
    research["quote"]["quote_age_seconds"] = 120.0
    out = _base(research=research)
    assert _by_id(out, "market_freshness")["result"] == FAIL


def test_low_confidence_security() -> None:
    out = _base(research=_research(mint=GATO_MINT, summary={"security_confidence": 0.1, "security_completeness": 0.1}))
    assert _by_id(out, "security")["result"] == FAIL


def test_insufficient_paper_cash_and_risk_limits() -> None:
    cash = _base(size="90", portfolio=_book(cash_available_usd="10"))
    assert _by_id(cash, "paper_risk_limits")["result"] == FAIL
    assert "insufficient_paper_cash" in _by_id(cash, "paper_risk_limits")["evidence"]["reasons"]
    positions = _base(portfolio=_book(open_positions=3))
    assert _by_id(positions, "paper_risk_limits")["result"] == FAIL


def test_no_human_authorization() -> None:
    out = _base()
    assert out["human_authorization_status"] == NOT_GRANTED
    assert _by_id(out, "human_authorization")["result"] == FAIL
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert out["order_created"] is False
    assert out["transaction_signed"] is False
    assert out["transaction_submitted"] is False


def test_no_database_writes(client: TestClient) -> None:
    live = project_live_catalog_path()
    before = live.stat().st_mtime if live.exists() else None
    response = client.get(f"/api/v1/paper/order-preflight/{GATO_MINT}", params={"direction": "SELL", "size": "0.01"})
    assert response.status_code == 200
    body = response.json()
    assert body["wrote_database"] is False
    assert body["human_authorization_status"] == NOT_GRANTED
    after = live.stat().st_mtime if live.exists() else None
    assert after == before


def test_no_external_network_or_construction() -> None:
    session = get_session_factory()()
    try:
        payload = paper_order_preflight(session, OTHER, preview_fn=lambda **_k: {"status": "BLOCKED"})
    finally:
        session.close()
    assert payload["live_solana_rpc"] is False
    assert payload["external_request"] is False
    assert payload["transaction_constructed"] is False
    assert payload["executable_quote"] is False


def test_stage29_report(tmp_path: Path) -> None:
    settings = get_settings()
    assert settings.paper_auto_entry_enabled is False
    envelope = run_stage29_order_preflight(
        settings=settings,
        workdir=tmp_path,
        gato_research=_research(mint=GATO_MINT),
        other_research=_research(),
        gato_cost=_historical_cost(),
        other_cost={"status": COST_UNKNOWN},
        portfolio=_book(),
        now=NOW,
    )
    assert envelope["catalog_unchanged"] is True
    assert envelope["gato_buy"]["direction"] == "BUY"
    assert envelope["gato_sell"]["direction"] == "SELL"
    assert envelope["other_token"]["feeconfig_status"] == COST_UNKNOWN
    assert envelope["human_authorization"] == NOT_GRANTED
    assert envelope["executable_quote"] is False
