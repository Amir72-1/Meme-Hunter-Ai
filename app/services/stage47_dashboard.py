"""Read-only dashboard view of stored Stage 45–47 evidence. Does not collect."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.services.stage45_wallet_preflight import isolated_stage45_dir
from app.services.stage46_early_discovery import isolated_stage46_dir
from app.services.stage46_gecko_discovery import _mint_security, parse_multi_pools, select_candidates
from app.services.stage47_continuous_agent import PRESERVED_QUOTE_CHANGES, classify_token2022, research_stage47_payload

UNKNOWN = "UNKNOWN"


def _read(path: Path) -> Any:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _age(created: str, retrieved: str) -> str:
    try:
        start = datetime.fromisoformat(created.replace("Z", "+00:00"))
        end = datetime.fromisoformat(retrieved)
        seconds = int((end - start).total_seconds())
    except (TypeError, ValueError):
        return UNKNOWN
    if seconds < 0:
        return UNKNOWN
    minutes, sec = divmod(seconds, 60)
    if minutes:
        return f"{minutes}m {sec}s"
    return f"{sec}s"


def _pct(start: Any, end: Any) -> float | str:
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or isinstance(start, bool) or start == 0:
        return UNKNOWN
    return round((float(end) / float(start) - 1) * 100, 2)


def _campaign_rows() -> dict[str, Any]:
    root = isolated_stage46_dir()
    ledger = _read(root / "request_ledger_v2.json")
    dex_ledger = _read(root / "request_ledger.json")
    report = _read(root / "gecko_live_report.json")
    times = {row.get("id"): row.get("recorded_at") for row in ledger.get("calls") or [] if isinstance(row, dict)}
    discovery_at = times.get("G1") or ""
    files = {"discovery": "G1.json", "+5 min": "G2.json", "+15 min": "G3.json", "+60 min": "G4.json"}
    snaps: dict[str, dict[str, Any]] = {}
    for label, name in files.items():
        payload = _read(root / "gecko_v2" / name)
        if not payload:
            continue
        when = times.get({"discovery": "G1", "+5 min": "G2", "+15 min": "G3", "+60 min": "G4"}[label]) or discovery_at
        snaps[label] = parse_multi_pools(payload, retrieved_at=str(when)).get("by_address") or {}
    discovery = snaps.get("discovery") or {}
    records = list(discovery.values())
    selection = select_candidates(records) if records else {"selected": [], "rejected": []}
    decisions = {
        row.get("pool_address"): row
        for row in report.get("decisions") or []
        if isinstance(row, dict)
    }
    monitored = []
    for index, pool in enumerate(selection.get("selected") or [], start=1):
        address = pool["pool_address"]
        latest = (snaps.get("+60 min") or {}).get(address) or pool
        security_payload = _read(root / "gecko_v2" / f"S1-{index}.json")
        mint_security = _mint_security(security_payload if security_payload else None)
        extensions = classify_token2022(pool.get("base_token_mint") or "", security_payload or None)
        symbol = pool.get("token_symbol") or UNKNOWN
        change = _pct(pool.get("price_usd"), latest.get("price_usd"))
        preserved = PRESERVED_QUOTE_CHANGES.get(symbol)
        monitored.append(
            {
                "name": pool.get("token_name") or UNKNOWN,
                "symbol": symbol,
                "mint": pool.get("base_token_mint") or UNKNOWN,
                "pool": address,
                "dex": pool.get("dex") or UNKNOWN,
                "pool_created_at": pool.get("pool_created_at") or UNKNOWN,
                "token_created_at": UNKNOWN,
                "pool_age_at_discovery": _age(str(pool.get("pool_created_at")), str(discovery_at)),
                "discovery_retrieved_at": discovery_at or UNKNOWN,
                "latest_retrieved_at": times.get("G4") or UNKNOWN,
                "initial_price_usd": pool.get("price_usd", UNKNOWN),
                "latest_price_usd": latest.get("price_usd", UNKNOWN),
                "observed_price_change_pct": change,
                "preserved_quote_change_pct": preserved if preserved is not None else UNKNOWN,
                "quote_change_is_executable_return": False,
                "initial_liquidity_usd": pool.get("reserve_in_usd", UNKNOWN),
                "latest_liquidity_usd": latest.get("reserve_in_usd", UNKNOWN),
                "market_cap_usd": pool.get("market_cap_usd", UNKNOWN),
                "fdv_usd": pool.get("fdv_usd", UNKNOWN),
                "mint_authority": mint_security.get("mint_authority_status", UNKNOWN),
                "freeze_authority": mint_security.get("freeze_authority_status", UNKNOWN),
                "token_program": mint_security.get("token_program", UNKNOWN),
                "holder_concentration": UNKNOWN,
                "extension_risks": extensions.get("trading_extensions_present") or [],
                "security_complete": False,
                "safe": False,
                "missing_evidence": ["holder_concentration", "token_age", "market_cap", "interval_volume", "developer_activity"],
                "agent_decision": (decisions.get(address) or {}).get("decision") or "REQUEST_MORE_EVIDENCE",
                "decision_reason": (decisions.get(address) or {}).get("reason") or "missing_critical_evidence",
            }
        )
    discovered = []
    for pool in records:
        reasons = []
        for row in (selection.get("selected") or []) + (selection.get("rejected") or []):
            if row.get("pool_address") == pool.get("pool_address"):
                reasons = list(row.get("rejection_reasons") or [])
                break
        state = "monitored" if not reasons else "ineligible" if "quote_not_wsol_or_usdc" in reasons else "waiting"
        discovered.append(
            {
                "name": pool.get("token_name") or UNKNOWN,
                "symbol": pool.get("token_symbol") or UNKNOWN,
                "pool": pool.get("pool_address") or UNKNOWN,
                "dex": pool.get("dex") or UNKNOWN,
                "pool_created_at": pool.get("pool_created_at") or UNKNOWN,
                "quote": "WSOL" if pool.get("quote_token_mint") == "So11111111111111111111111111111111111111112" else "other",
                "cohort": state,
                "rejection_reasons": reasons,
            }
        )
    return {
        "gecko_status": report.get("status") or UNKNOWN,
        "gecko_executed": report.get("status") == "COLLECTED",
        "gecko_attempts": ledger.get("attempt_count", 0),
        "gecko_max": ledger.get("max_attempts", 14),
        "dex_status": "RESERVED_NOT_DISPATCHED" if int(dex_ledger.get("attempt_count") or 0) == 0 else dex_ledger.get("status") or UNKNOWN,
        "dex_executed": int(dex_ledger.get("attempt_count") or 0) > 0,
        "genuine_new_pools": report.get("genuine_new_pools_collected", len(records)) if report else len(records),
        "monitored": monitored,
        "discovered": discovered,
        "provider_health": report.get("provider_health") or UNKNOWN,
        "quote_changes_are_executable_returns": False,
    }


def _stage45() -> dict[str, Any]:
    root = isolated_stage45_dir()
    live = _read(root / "live_report.json")
    review = _read(isolated_stage46_dir() / "decoder_review.json")
    transactions = review.get("transactions")
    if not isinstance(transactions, int):
        transactions = len(live.get("selected_signatures") or [])
    return {
        "genuine_wallets": 1 if live.get("wallet") else 0,
        "wallet": live.get("wallet") or UNKNOWN,
        "genuine_transactions": transactions,
        "verified_swaps": review.get("verified_reconstructed_swaps", live.get("trade_count", UNKNOWN)),
        "profitability": review.get("profitability") or live.get("profitability_classification") or UNKNOWN,
        "not_a_verified_profitable_trader": True,
        "decoder_limitations": [
            "A balance change is not a verified swap unless a known AMM program explains it.",
            "Fee payer is not treated as the token owner.",
            "USD fees and quote valuation stayed UNKNOWN.",
            "The studied wallet is not classified as profitable.",
        ],
    }


def research_dashboard_payload() -> dict[str, Any]:
    agent = research_stage47_payload()
    campaign = _campaign_rows()
    return {
        "read_only": True,
        "collection_triggered": False,
        "live_http": False,
        "agent_state": agent.get("agent_state"),
        "worker_health": agent.get("worker_health"),
        "stored_worker_state": agent.get("stored_worker_state"),
        "heartbeat_age_seconds": agent.get("heartbeat_age_seconds"),
        "crash_reason": agent.get("crash_reason"),
        "restart_count": agent.get("restart_count", 0),
        "failed_provider_jobs": agent.get("failed_provider_jobs", 0),
        "campaign_coverage": agent.get("campaign_coverage"),
        "last_heartbeat": agent.get("last_heartbeat"),
        "agent_decision": agent.get("latest_decision") or "WAIT",
        "agent_explanation": "Worker health is separate from the stored campaign row. This page does not collect and cannot start the worker.",
        "active_candidates": agent.get("active_candidates", 0),
        "qualified_opportunities": 0,
        "security_blockers": agent.get("security_blockers"),
        "provider_health": campaign.get("provider_health") or agent.get("provider_health"),
        "budgets_remaining": agent.get("budgets_remaining"),
        "stage46": campaign,
        "stage45": _stage45(),
        "narrative_monitoring": "PREPARED_NOT_COLLECTING",
        "social_providers": "reddit, x, and telegram NOT_CONFIGURED",
        "recent_activity": "Stage 46 gecko campaign collected 14 stored responses. Stage 47 has not started.",
        "orders_enabled": False,
    }
