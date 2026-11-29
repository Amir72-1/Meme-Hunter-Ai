"""Stage 25 read-only paper decision dashboard. Offline. No live Solana."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.database import get_session_factory
from app.services.pumpswap_liquidity import GATO_MINT
from app.services.stage24_fee_aware_preview import STATUS_HISTORICAL
from app.services.stage25_paper_decision import (
    COST_UNKNOWN,
    HISTORICAL_ONLY,
    INSUFFICIENT_DATA,
    PAIR_UNVERIFIED,
    PRICE_STALE,
    READY_FOR_FURTHER_RESEARCH,
    SECURITY_BLOCKED,
    UNSUPPORTED_TOKEN,
    compose_paper_decision,
    historical_cost_evidence,
    paper_decision_summary,
    run_stage25_paper_decision,
)

OTHER = "Other1111111111111111111111111111111111112"


def _research(**overrides) -> dict:
    summary = {
        "token_address": overrides.pop("mint", OTHER),
        "symbol": "TST",
        "name": "Test",
        "tracked_pool": "pool",
        "liquidity_usd": 25000.0,
        "price_usd": 0.02,
        "snapshot_freshness": "FRESH",
        "snapshot_age_seconds": 12.0,
        "security_status": "scored",
        "security_confidence": 0.8,
        "security_completeness": 0.8,
        "security_band": "LOW",
        "security_score": 20.0,
        "opportunity_status": "SCORED",
        "opportunity_score": 40.0,
        "opportunity_confidence": 0.7,
        "opportunity_completeness": 0.7,
        "opportunity_stale": False,
        "identity_status": "VERIFIED",
        "identity_live_guarantee": False,
        "identity_matches_tracked_pool": True,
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
            }
        },
        "opportunity": {
            "latest": {
                "status": summary["opportunity_status"],
                "opportunity_score": summary["opportunity_score"],
                "confidence": summary["opportunity_confidence"],
                "data_completeness": summary["opportunity_completeness"],
            }
        },
        "identity": {"status": summary["identity_status"], "live_guarantee": False},
        "executable": False,
        "wrote_database": False,
    }
    payload.update(overrides)
    return payload


def _cost_unknown() -> dict:
    return historical_cost_evidence(OTHER)


def _cost_historical() -> dict:
    return historical_cost_evidence(
        GATO_MINT,
        preview_fn=lambda **_kwargs: {
            "status": STATUS_HISTORICAL,
            "source": "Stage 23 historical RPC evidence",
            "slot": 472647917,
            "estimated_round_trip_loss": "0.0148888",
            "break_even": {"minimum_gross_return_to_cover_modeled_round_trip": "0.015113"},
            "snapshot_age_seconds": 4000,
            "applicable_fee_tier": {"index": 10, "lp_fee_bps": 20, "protocol_fee_bps": 5, "creator_fee_bps": 50},
        },
    )


def test_missing_security_assessment() -> None:
    research = _research()
    research["security"]["latest"] = None
    research["summary"]["security_status"] = None
    research["summary"]["security_confidence"] = None
    research["summary"]["security_completeness"] = None
    out = compose_paper_decision(mint=OTHER, research=research, cost=_cost_unknown())
    assert out["status"] == INSUFFICIENT_DATA
    assert "MISSING_SECURITY_ASSESSMENT" in out["blockers"]
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False


def test_low_confidence_security() -> None:
    research = _research(summary={"security_status": "LOW_CONFIDENCE", "security_confidence": 0.1, "security_completeness": 0.9})
    out = compose_paper_decision(mint=OTHER, research=research, cost=_cost_unknown())
    assert out["status"] == SECURITY_BLOCKED
    assert "LOW_CONFIDENCE_SECURITY" in out["security"]["blockers"]
    assert out["trade_signal"] is False


def test_stale_price() -> None:
    research = _research(summary={"snapshot_freshness": "STALE", "snapshot_age_seconds": 9000})
    out = compose_paper_decision(mint=OTHER, research=research, cost=_cost_unknown())
    assert out["status"] == PRICE_STALE
    assert "STALE_PRICE" in out["price_freshness"]["blockers"]


def test_unknown_liquidity() -> None:
    research = _research(summary={"liquidity_usd": None})
    out = compose_paper_decision(mint=OTHER, research=research, cost=_cost_unknown())
    assert out["status"] == INSUFFICIENT_DATA
    assert "UNKNOWN_LIQUIDITY" in out["blockers"]
    assert out["liquidity"]["available"] is False


def test_unverified_pair() -> None:
    research = _research(summary={"identity_status": "MISSING"})
    out = compose_paper_decision(mint=OTHER, research=research, cost=_cost_unknown())
    assert out["status"] == PAIR_UNVERIFIED
    assert "UNVERIFIED_PAIR" in out["blockers"]
    assert out["pair_identity"]["live_guarantee"] is False


def test_missing_cost_evidence_not_gato() -> None:
    out = compose_paper_decision(mint=OTHER, research=_research(), cost=_cost_unknown())
    assert out["status"] == COST_UNKNOWN
    assert out["cost"]["gato_fee_tier_not_transferred"] is True
    assert "fee_tier" not in out["cost"]
    assert out["cost"]["network_fee"] == "UNKNOWN"


def test_historical_only_does_not_make_ready() -> None:
    research = _research()
    research["summary"]["security_status"] = None
    research["security"]["latest"] = None
    out = compose_paper_decision(mint=GATO_MINT, research=research, cost=_cost_historical())
    assert out["status"] == INSUFFICIENT_DATA
    assert out["status"] != READY_FOR_FURTHER_RESEARCH
    assert out["cost"]["status"] == HISTORICAL_ONLY


def test_historical_only_when_research_otherwise_complete() -> None:
    out = compose_paper_decision(mint=GATO_MINT, research=_research(mint=GATO_MINT), cost=_cost_historical())
    assert out["status"] == HISTORICAL_ONLY
    assert out["trading_authorized"] is False
    assert out["cost"]["fee_tier"]["creator_fee_bps"] == 50
    assert "Not a current executable quote" in out["explanation"] or "historical" in out["explanation"].lower()


def test_unsupported_token() -> None:
    out = compose_paper_decision(mint=OTHER, research=None, cost=_cost_unknown())
    assert out["status"] == UNSUPPORTED_TOKEN
    assert out["executable_quote"] is False


def test_gato_fees_not_copied() -> None:
    gato = historical_cost_evidence(GATO_MINT, preview_fn=lambda **_k: {"status": STATUS_HISTORICAL, "applicable_fee_tier": {"creator_fee_bps": 50}})
    other = historical_cost_evidence(OTHER)
    assert gato["status"] == HISTORICAL_ONLY
    assert other["status"] == COST_UNKNOWN
    assert other.get("fee_tier") is None


def test_no_executable_quote_promotion() -> None:
    out = compose_paper_decision(mint=GATO_MINT, research=_research(mint=GATO_MINT), cost=_cost_historical())
    assert out["executable_quote"] is False
    assert out["buy_sell"] is False
    assert out["quote_created"] is False


def test_api_no_db_write_or_network(client: TestClient) -> None:
    live = project_live_catalog_path()
    before = live.stat().st_mtime if live.exists() else None
    response = client.get(f"/api/v1/paper/decision-summary/{OTHER}")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == UNSUPPORTED_TOKEN
    assert body["wrote_database"] is False
    assert body["external_request"] is False
    assert body["live_solana_rpc"] is False
    assert body["scan"] is False
    assert body["executable_quote"] is False
    assert body["trading_authorized"] is False
    after = live.stat().st_mtime if live.exists() else None
    assert after == before


def test_service_no_network() -> None:
    session = get_session_factory()()
    try:
        payload = paper_decision_summary(session, OTHER, preview_fn=lambda **_k: {"status": "BLOCKED"})
    finally:
        session.close()
    assert payload["external_request"] is False
    assert payload["live_solana_rpc"] is False
    assert payload["scan"] is False
    assert payload["executable_quote"] is False


def test_stage25_report(tmp_path: Path) -> None:
    settings = get_settings()
    assert settings.paper_auto_entry_enabled is False
    envelope = run_stage25_paper_decision(
        settings=settings,
        gato_research=_research(mint=GATO_MINT),
        other_research=_research(),
        workdir=tmp_path,
    )
    assert envelope["catalog_unchanged"] is True
    assert envelope["gato"]["cost"]["status"] in {HISTORICAL_ONLY, COST_UNKNOWN}
    assert envelope["other_token"]["cost"]["status"] == COST_UNKNOWN
    assert envelope["executable_quote"] is False
    assert Decimal("0.01")
