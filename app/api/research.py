"""Read-only isolated Stage 42 research API. Does not collect, scan, or write production data."""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.services.stage43_fresh_discovery import research_api_payload
from app.services.stage44_sti_foundation import research_traders_payload
from app.services.stage46_early_discovery import research_stage46_payload
from app.services.stage47_continuous_agent import research_stage47_payload
from app.services.stage47_dashboard import research_dashboard_payload
from app.services.stage48_engine import research_stage48_payload
from app.services.stage49_paper import research_stage49_payload
from app.services.stage49a4_runner import research_stage49a4_payload

router = APIRouter(prefix="/api/v1/research", tags=["research"])


def _payload() -> dict:
    return research_api_payload()


@router.get("/coverage")
def research_coverage(stage: int = Query(default=43), source: str = Query(default="isolated")) -> dict:
    payload = _payload()
    coverage = dict(payload.get("coverage") or {})
    coverage["stage"] = stage
    coverage["source"] = source
    coverage["read_only"] = True
    coverage["collection_triggered"] = False
    coverage["wired_to_production_catalog"] = False
    coverage["mocked_displayed_as_live"] = False
    return coverage


@router.get("/candidates")
def research_candidates(evidence_kind: str | None = Query(default=None)) -> dict:
    payload = _payload()
    items = list(payload.get("candidates") or [])
    if evidence_kind:
        wanted = evidence_kind.strip().upper()
        items = [row for row in items if str(row.get("evidence_kind") or "").upper() == wanted]
    return {
        "items": items,
        "count": len(items),
        "read_only": True,
        "collection_triggered": False,
        "not_buy_sell_recommendations": True,
        "mocked_displayed_as_live": False,
        "engine_kind": (payload.get("status") or {}).get("engine_kind"),
    }


@router.get("/stage46")
def research_stage46() -> dict:
    payload = research_stage46_payload()
    payload["collection_triggered"] = False
    payload["read_only"] = True
    return payload


@router.get("/dashboard")
def research_dashboard() -> dict:
    payload = research_dashboard_payload()
    payload["collection_triggered"] = False
    payload["read_only"] = True
    return payload


@router.get("/stage47")
def research_stage47() -> dict:
    payload = research_stage47_payload()
    payload["collection_triggered"] = False
    payload["read_only"] = True
    return payload


@router.get("/stage48")
def research_stage48() -> dict:
    payload = research_stage48_payload()
    payload["collection_triggered"] = False
    payload["read_only"] = True
    payload["orders_enabled"] = False
    return payload


@router.get("/stage49")
def research_stage49() -> dict:
    payload = research_stage49_payload()
    payload["collection_triggered"] = False
    payload["read_only"] = True
    payload["orders_enabled"] = False
    return payload


@router.get("/stage49a4")
def research_stage49a4() -> dict:
    payload = research_stage49a4_payload()
    payload["collection_triggered"] = False
    payload["read_only"] = True
    payload["orders_enabled"] = False
    payload["controls_enabled"] = False
    return payload


@router.get("/status")
def research_status() -> dict:
    payload = _payload()
    status = dict(payload.get("status") or {})
    status["read_only"] = True
    status["collection_triggered"] = False
    status["forward"] = payload.get("forward") or {}
    return status


def _traders() -> dict:
    return research_traders_payload()


@router.get("/traders/status")
def traders_status() -> dict:
    status = dict(_traders().get("status") or {})
    status["read_only"] = True
    status["collection_triggered"] = False
    status["copy_trading"] = False
    status["engine_kind"] = status.get("engine_kind") or "rule-based research intelligence"
    return status


@router.get("/traders/patterns")
def traders_patterns() -> dict:
    payload = _traders()
    items = list(payload.get("patterns") or [])
    return {
        "items": items,
        "count": len(items),
        "read_only": True,
        "collection_triggered": False,
        "genuine_patterns": 0,
        "mocked_displayed_as_live": False,
        "observed_vs_inferred": True,
    }


@router.get("/traders/{wallet}")
def trader_detail(wallet: str) -> dict:
    payload = _traders()
    row = (payload.get("by_wallet") or {}).get(wallet)
    return {
        "wallet": wallet,
        "found": bool(row),
        "item": row,
        "read_only": True,
        "collection_triggered": False,
        "copy_trading": False,
        "not_genuine_unless_labeled": True,
    }


@router.get("/traders")
def traders_list() -> dict:
    payload = _traders()
    items = list(payload.get("traders") or [])
    return {
        "items": items,
        "count": len(items),
        "genuine_wallets": 0,
        "read_only": True,
        "collection_triggered": False,
        "copy_trading": False,
        "mocked_displayed_as_live": False,
        "historical_profit_not_future_guarantee": True,
    }
