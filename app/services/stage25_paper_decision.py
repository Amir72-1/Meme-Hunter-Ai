"""Stage 25 read-only paper decision dashboard. PAPER_ONLY.

Composes stored research with optional Stage 24 historical cost evidence.
No scans, RPC, market HTTP, quote creation, or database writes.
Never a trade signal. executable_quote is always false.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.pumpswap_liquidity import GATO_MINT
from app.services.pumpswap_virtual_reserves import UNKNOWN
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage24_fee_aware_preview import STATUS_HISTORICAL, preview_historical_quote
from app.services.token_research import get_token_research
from app.timeutil import as_utc, utc_now

INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
SECURITY_BLOCKED = "SECURITY_BLOCKED"
PRICE_STALE = "PRICE_STALE"
PAIR_UNVERIFIED = "PAIR_UNVERIFIED"
COST_UNKNOWN = "COST_UNKNOWN"
HISTORICAL_ONLY = "HISTORICAL_ONLY"
READY_FOR_FURTHER_RESEARCH = "READY_FOR_FURTHER_RESEARCH"
UNSUPPORTED_TOKEN = "UNSUPPORTED_TOKEN"

DECISION_STATES = (
    INSUFFICIENT_DATA,
    SECURITY_BLOCKED,
    PRICE_STALE,
    PAIR_UNVERIFIED,
    COST_UNKNOWN,
    HISTORICAL_ONLY,
    READY_FOR_FURTHER_RESEARCH,
)

HIGH_RISK_BANDS = {"HIGH", "CRITICAL", "SEVERE"}
SCORED_STATUSES = {"scored", "SCORED"}

TRADING_NOT_AUTHORIZED = (
    "Trading is not authorized. This dashboard is PAPER_ONLY research. "
    "Stored evidence is not a live market quote, not a safety certification, "
    "and not a buy or sell signal. executable_quote=false."
)


def isolated_stage25_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage25_offline"


def _pct(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return str(Decimal(value) * Decimal("100"))
    except Exception:
        return value


def historical_cost_evidence(
    mint: str,
    *,
    now: datetime | None = None,
    preview_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """GATO only. Other mints stay COST_UNKNOWN. GATO tiers are never copied."""

    if mint != GATO_MINT:
        return {
            "status": COST_UNKNOWN,
            "reason": "NO_VERIFIED_HISTORICAL_FEE_EVIDENCE",
            "gato_fee_tier_not_transferred": True,
            "network_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "future_slippage": UNKNOWN,
            "executable_quote": False,
        }
    loader = preview_fn or preview_historical_quote
    preview = loader(quote_in_wsol=Decimal("0.01"), expected_mint=mint, now=now)
    if preview.get("status") != STATUS_HISTORICAL:
        return {
            "status": COST_UNKNOWN,
            "reason": preview.get("reject_reason") or "HISTORICAL_PREVIEW_UNAVAILABLE",
            "gato_fee_tier_not_transferred": True,
            "network_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "future_slippage": UNKNOWN,
            "executable_quote": False,
        }
    tier = preview.get("applicable_fee_tier") or {}
    return {
        "status": HISTORICAL_ONLY,
        "reason": None,
        "source": preview.get("source"),
        "slot": preview.get("slot"),
        "block_time": preview.get("block_time"),
        "slot_observed_at": preview.get("slot_observed_at"),
        "snapshot_age_seconds": preview.get("snapshot_age_seconds"),
        "freshness_class": preview.get("freshness_class"),
        "fee_config_revision": preview.get("fee_config_revision"),
        "fee_tier": {
            "index": tier.get("index"),
            "lp_fee_bps": tier.get("lp_fee_bps"),
            "protocol_fee_bps": tier.get("protocol_fee_bps"),
            "creator_fee_bps": tier.get("creator_fee_bps"),
        },
        "quote_in_wsol": preview.get("quote_in_wsol"),
        "estimated_round_trip_loss": preview.get("estimated_round_trip_loss"),
        "break_even_gross_return": (preview.get("break_even") or {}).get(
            "minimum_gross_return_to_cover_modeled_round_trip"
        ),
        "network_fee": UNKNOWN,
        "priority_fee": UNKNOWN,
        "future_slippage": UNKNOWN,
        "not_a_current_market_quote": True,
        "gato_fee_tier_not_transferred": True,
        "executable_quote": False,
    }


def compose_paper_decision(
    *,
    mint: str,
    research: dict[str, Any] | None,
    cost: dict[str, Any],
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Informational classification over stored rows. Not a trade signal."""

    settings = settings or get_settings()
    blockers: list[str] = []
    missing: list[str] = []
    security_blockers: list[str] = []
    freshness_blockers: list[str] = []

    if research is None:
        return {
            "status": UNSUPPORTED_TOKEN,
            "research_classification": True,
            "trade_signal": False,
            "trading_authorized": False,
            "executable_quote": False,
            "mint": mint,
            "identity": None,
            "opportunity": None,
            "security": None,
            "liquidity": None,
            "price_freshness": None,
            "pair_identity": None,
            "cost": cost,
            "missing": ["token"],
            "blockers": [UNSUPPORTED_TOKEN],
            "explanation": "Mint is not in the stored catalog. " + TRADING_NOT_AUTHORIZED,
            "wrote_database": False,
            "external_request": False,
            "scan": False,
            "live_solana_rpc": False,
        }

    summary = research.get("summary") or {}
    security = (research.get("security") or {}).get("latest")
    opportunity = (research.get("opportunity") or {}).get("latest")
    identity = research.get("identity") or {}
    missing.extend(list(summary.get("missing") or []))

    liquidity = summary.get("liquidity_usd")
    price = summary.get("price_usd")
    freshness = str(summary.get("snapshot_freshness") or "")
    identity_status = str(summary.get("identity_status") or identity.get("status") or "")
    live_guarantee = bool(summary.get("identity_live_guarantee") or identity.get("live_guarantee"))
    sec_status = str((security or {}).get("status") or summary.get("security_status") or "")
    sec_conf = (security or {}).get("confidence")
    if sec_conf is None:
        sec_conf = summary.get("security_confidence")
    sec_comp = (security or {}).get("completeness")
    if sec_comp is None:
        sec_comp = summary.get("security_completeness")
    sec_band = str((security or {}).get("risk_band") or summary.get("security_band") or "").upper()
    sec_score = (security or {}).get("risk_score")
    if sec_score is None:
        sec_score = summary.get("security_score")

    if security is None and not summary.get("security_status"):
        missing.append("security")
        security_blockers.append("MISSING_SECURITY_ASSESSMENT")
        blockers.append("MISSING_SECURITY_ASSESSMENT")
    else:
        conf = float(sec_conf or 0.0)
        comp = float(sec_comp or 0.0)
        if sec_status in {INSUFFICIENT_DATA, "INSUFFICIENT_DATA"} or comp < float(settings.security_min_completeness):
            security_blockers.append("INSUFFICIENT_SECURITY_COMPLETENESS")
            blockers.append("INSUFFICIENT_SECURITY_COMPLETENESS")
        if sec_status == "LOW_CONFIDENCE" or conf < float(settings.security_min_confidence):
            security_blockers.append("LOW_CONFIDENCE_SECURITY")
            blockers.append("LOW_CONFIDENCE_SECURITY")
        high = sec_band in HIGH_RISK_BANDS
        if sec_score is not None and float(sec_score) >= float(settings.security_high_risk_threshold):
            high = True
        if high:
            security_blockers.append("HIGH_RISK_SECURITY")
            blockers.append("HIGH_RISK_SECURITY")

    if opportunity is None and not summary.get("opportunity_status"):
        missing.append("opportunity")
        blockers.append("MISSING_OPPORTUNITY_ASSESSMENT")

    if price is None:
        missing.append("price")
        freshness_blockers.append("MISSING_PRICE")
        blockers.append("MISSING_PRICE")
    if liquidity is None:
        missing.append("liquidity")
        blockers.append("UNKNOWN_LIQUIDITY")
    if freshness.upper() == "STALE":
        freshness_blockers.append("STALE_PRICE")
        blockers.append("STALE_PRICE")
    if not freshness:
        freshness_blockers.append("MISSING_PRICE_FRESHNESS")
        blockers.append("MISSING_PRICE_FRESHNESS")

    if identity_status != "VERIFIED":
        blockers.append("UNVERIFIED_PAIR")
    if live_guarantee:
        # Stored research never treats identity as a live execution guarantee.
        blockers.append("LIVE_IDENTITY_CLAIM_REJECTED")

    cost_status = str(cost.get("status") or COST_UNKNOWN)
    if cost_status == HISTORICAL_ONLY:
        blockers.append("HISTORICAL_COST_ONLY")
    elif cost_status == COST_UNKNOWN:
        blockers.append("COST_UNKNOWN")

    unique_blockers: list[str] = []
    seen: set[str] = set()
    for item in blockers:
        if item not in seen:
            seen.add(item)
            unique_blockers.append(item)

    insufficient = any(
        code in unique_blockers
        for code in (
            "MISSING_SECURITY_ASSESSMENT",
            "MISSING_OPPORTUNITY_ASSESSMENT",
            "MISSING_PRICE",
            "UNKNOWN_LIQUIDITY",
            "MISSING_PRICE_FRESHNESS",
        )
    ) or "security" in missing or "token" in missing
    security_blocked = any(
        code in unique_blockers
        for code in ("INSUFFICIENT_SECURITY_COMPLETENESS", "LOW_CONFIDENCE_SECURITY", "HIGH_RISK_SECURITY")
    )

    if insufficient:
        status = INSUFFICIENT_DATA
    elif security_blocked:
        status = SECURITY_BLOCKED
    elif "STALE_PRICE" in unique_blockers:
        status = PRICE_STALE
    elif "UNVERIFIED_PAIR" in unique_blockers:
        status = PAIR_UNVERIFIED
    elif cost_status == HISTORICAL_ONLY:
        status = HISTORICAL_ONLY
    elif "COST_UNKNOWN" in unique_blockers:
        status = COST_UNKNOWN
    else:
        status = READY_FOR_FURTHER_RESEARCH

    if status == HISTORICAL_ONLY and insufficient:
        status = INSUFFICIENT_DATA

    explanation = TRADING_NOT_AUTHORIZED
    if status == INSUFFICIENT_DATA:
        explanation = "Stored research is incomplete. " + TRADING_NOT_AUTHORIZED
    elif status == SECURITY_BLOCKED:
        explanation = "Security evidence is insufficient or blocked. Missing evidence is not safe. " + TRADING_NOT_AUTHORIZED
    elif status == PRICE_STALE:
        explanation = "Stored price observations are stale. " + TRADING_NOT_AUTHORIZED
    elif status == PAIR_UNVERIFIED:
        explanation = "Pool identity is not stored as VERIFIED. Historical VERIFIED is not a live guarantee. " + TRADING_NOT_AUTHORIZED
    elif status == COST_UNKNOWN:
        explanation = "Verified historical trading-cost evidence is missing for this mint. GATO fees are not reused. " + TRADING_NOT_AUTHORIZED
    elif status == HISTORICAL_ONLY:
        explanation = (
            "Fee evidence is a Stage 23/24 historical estimate, not a current executable quote. "
            + TRADING_NOT_AUTHORIZED
        )
    elif status == READY_FOR_FURTHER_RESEARCH:
        explanation = "Stored research is complete enough to continue investigation. " + TRADING_NOT_AUTHORIZED

    return {
        "status": status,
        "research_classification": True,
        "trade_signal": False,
        "trading_authorized": False,
        "automatic_recommendation": False,
        "executable_quote": False,
        "mint": mint,
        "symbol": summary.get("symbol"),
        "name": summary.get("name"),
        "tracked_pool": summary.get("tracked_pool") or summary.get("pair_address"),
        "identity": {
            "token_address": summary.get("token_address") or mint,
            "symbol": summary.get("symbol"),
            "tracked_pool": summary.get("tracked_pool") or summary.get("pair_address"),
        },
        "opportunity": {
            "status": (opportunity or {}).get("status") or summary.get("opportunity_status"),
            "score": (opportunity or {}).get("opportunity_score")
            if (opportunity or {}).get("opportunity_score") is not None
            else summary.get("opportunity_score"),
            "confidence": (opportunity or {}).get("confidence") or summary.get("opportunity_confidence"),
            "completeness": (opportunity or {}).get("data_completeness") or summary.get("opportunity_completeness"),
            "stale": summary.get("opportunity_stale"),
        },
        "security": {
            "status": sec_status or None,
            "confidence": sec_conf,
            "completeness": sec_comp,
            "risk_band": summary.get("security_band") or (security or {}).get("risk_band"),
            "risk_score": sec_score,
            "blockers": security_blockers,
        },
        "liquidity": {
            "usd": liquidity,
            "available": liquidity is not None,
        },
        "price_freshness": {
            "class": freshness or None,
            "age_seconds": summary.get("snapshot_age_seconds"),
            "price_usd": price,
            "blockers": freshness_blockers,
        },
        "pair_identity": {
            "status": identity_status or None,
            "live_guarantee": False,
            "matches_tracked_pool": summary.get("identity_matches_tracked_pool"),
            "historical_verified_is_not_live": True,
        },
        "cost": cost,
        "missing": list(dict.fromkeys(missing)),
        "blockers": unique_blockers,
        "explanation": explanation,
        "paper_auto_entry_enabled": settings.paper_auto_entry_enabled,
        "paper_auto_exit_enabled": settings.paper_auto_exit_enabled,
        "wrote_database": False,
        "external_request": False,
        "scan": False,
        "live_solana_rpc": False,
        "quote_created": False,
        "buy_sell": False,
    }


def paper_decision_summary(
    session: Session,
    mint: str,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    preview_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    research = get_token_research(session, settings, mint, now=now)
    cost = historical_cost_evidence(mint, now=now, preview_fn=preview_fn)
    payload = compose_paper_decision(mint=mint, research=research, cost=cost, settings=settings)
    payload["safety_preflight"] = {
        "paper_auto_entry_enabled": settings.paper_auto_entry_enabled,
        "paper_auto_exit_enabled": settings.paper_auto_exit_enabled,
        "paper_auto_trading": settings.paper_auto_trading,
    }
    return payload


def run_stage25_paper_decision(
    *,
    settings: Settings | None = None,
    gato_research: dict[str, Any] | None = None,
    other_research: dict[str, Any] | None = None,
    other_mint: str = "Other1111111111111111111111111111111111111",
    workdir: Path | str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage25_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    gato_cost = historical_cost_evidence(GATO_MINT, now=now)
    other_cost = historical_cost_evidence(other_mint, now=now)
    gato = compose_paper_decision(mint=GATO_MINT, research=gato_research, cost=gato_cost, settings=settings)
    other = compose_paper_decision(mint=other_mint, research=other_research, cost=other_cost, settings=settings)
    envelope = {
        "stage": 25,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "gato": gato,
        "other_token": other,
        "executable_quote": False,
        "live_solana_rpc": False,
        "scheduler": False,
        "buy_sell": False,
        "production_writes": False,
        "catalog_before": before,
    }
    envelope["catalog_after"] = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope["catalog_unchanged"] = (
        envelope["catalog_before"].get("size_bytes") == envelope["catalog_after"].get("size_bytes")
        and envelope["catalog_before"].get("mtime_epoch") == envelope["catalog_after"].get("mtime_epoch")
    )
    path = root / "report.json"
    path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    return envelope
