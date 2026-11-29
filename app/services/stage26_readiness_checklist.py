"""Stage 26 paper-trading readiness checklist. PAPER_ONLY. Read-only.

Informational operator checklist for a future manually authorized paper-order
experiment. Does not create orders, enable auto-trading, or authorize trades.
UNKNOWN is never treated as PASS. RESEARCH_READY is not trading authorization.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.models import PaperPosition
from app.services.paper_money import ZERO, money
from app.services.paper_quote_service import FRESHNESS_PROVIDER
from app.services.paper_trading import _daily_realized_loss, _open_positions, get_default_portfolio
from app.services.pumpswap_liquidity import GATO_MINT
from app.services.pumpswap_sdk_reference import SDK_PACKAGE, SDK_VERSION
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage25_paper_decision import (
    COST_UNKNOWN,
    HISTORICAL_ONLY,
    HIGH_RISK_BANDS,
    historical_cost_evidence,
)
from app.services.stage27_network_fee_evidence import compose_network_fee_evidence
from app.services.token_research import get_token_research
from app.timeutil import as_utc, utc_now


def _stamp(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return as_utc(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return as_utc(parsed)
    return None

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"
NOT_APPLICABLE = "NOT_APPLICABLE"

BLOCKED = "BLOCKED"
INCOMPLETE = "INCOMPLETE"
RESEARCH_READY = "RESEARCH_READY"

STAGE26_APPROVAL_ABSENT = True


def isolated_stage26_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage26_offline"


def _item(item_id: str, group: str, result: str, explanation: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": item_id,
        "group": group,
        "result": result,
        "explanation": explanation,
        "evidence": evidence or {},
    }


def _read_portfolio_snapshot(session: Session | None, settings: Settings, now: datetime) -> dict[str, Any]:
    if session is None:
        return {"initialized": False}
    portfolio = get_default_portfolio(session)
    if portfolio is None:
        return {"initialized": False}
    rows = list(session.scalars(select(PaperPosition).where(PaperPosition.portfolio_id == portfolio.id)))
    open_rows = _open_positions(rows)
    basis = ZERO
    for row in open_rows:
        try:
            basis += money(row.cost_basis_usd)
        except Exception:
            return {"initialized": True, "unreadable": True}
    try:
        cash = money(portfolio.cash_available_usd)
        starting = money(portfolio.starting_cash_usd)
        loss = _daily_realized_loss(session, portfolio.id, now)
    except Exception:
        return {"initialized": True, "unreadable": True}
    return {
        "initialized": True,
        "unreadable": False,
        "cash_available_usd": str(cash),
        "starting_cash_usd": str(starting),
        "open_positions": len(open_rows),
        "position_cost_basis_usd": str(basis),
        "daily_realized_loss_usd": str(loss),
        "max_open_positions": int(settings.paper_max_open_positions),
        "max_exposure_pct": float(settings.paper_max_exposure_pct),
        "max_daily_realized_loss_usd": float(settings.paper_max_daily_realized_loss_usd),
    }


def compose_readiness_checklist(
    *,
    mint: str,
    research: dict[str, Any] | None,
    cost: dict[str, Any],
    settings: Settings | None = None,
    now: datetime | None = None,
    portfolio: dict[str, Any] | None = None,
    manual_approval_present: bool = False,
    fee_evidence: dict[str, Any] | None = None,
    fee_observation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    ttl = float(settings.paper_max_quote_age_seconds)
    items: list[dict[str, Any]] = []

    if research is None:
        items.append(_item("token_in_catalog", "identity", FAIL, "Mint is not in the stored catalog.", {"mint": mint}))
        items.append(_item("tracked_pair_known", "identity", FAIL, "No catalog token, so no tracked pair.", {}))
        items.append(_item("pair_identity_verified", "identity", FAIL, "No stored pair-identity row.", {}))
        items.append(_item("evidence_matches_tracked_pair", "identity", UNKNOWN, "Cannot compare pair evidence without a catalog token.", {}))
        items.append(_item("identity_sufficiently_recent", "identity", FAIL, "No identity timestamp within the paper quote TTL.", {"ttl_seconds": ttl}))
        summary: dict[str, Any] = {}
        security = None
        quote = None
        identity = {}
        snapshots: list[Any] = []
    else:
        summary = research.get("summary") or {}
        security = (research.get("security") or {}).get("latest")
        quote = research.get("quote")
        identity = research.get("identity") or {}
        snapshots = list(research.get("snapshots") or [])
        latest_identity = identity.get("latest") if isinstance(identity.get("latest"), dict) else None
        tracked = (summary.get("tracked_pool") or summary.get("pair_address") or "").strip()
        items.append(_item("token_in_catalog", "identity", PASS, "Token exists in the stored catalog.", {"mint": mint}))
        items.append(
            _item(
                "tracked_pair_known",
                "identity",
                PASS if tracked else FAIL,
                "Tracked pair is recorded." if tracked else "Tracked pair address is missing.",
                {"tracked_pool": tracked or None},
            )
        )
        ident_status = str(summary.get("identity_status") or identity.get("status") or "")
        items.append(
            _item(
                "pair_identity_verified",
                "identity",
                PASS if ident_status == "VERIFIED" else FAIL,
                f"Stored identity status is {ident_status or 'MISSING'}. Historical VERIFIED is not a live guarantee.",
                {"identity_status": ident_status or None, "live_guarantee": False},
            )
        )
        matches = summary.get("identity_matches_tracked_pool")
        if latest_identity is not None:
            matches = latest_identity.get("matches_tracked_pool", matches)
        if matches is None:
            items.append(_item("evidence_matches_tracked_pair", "identity", UNKNOWN, "Pair-match flag is missing.", {"tracked_pool": tracked or None}))
        else:
            items.append(
                _item(
                    "evidence_matches_tracked_pair",
                    "identity",
                    PASS if matches else FAIL,
                    "Identity evidence refers to the tracked pair." if matches else "Identity evidence does not match the tracked pair.",
                    {"matches_tracked_pool": matches, "tracked_pool": tracked or None},
                )
            )
        verified_at = None
        if latest_identity:
            verified_at = _stamp(latest_identity.get("verified_at") or latest_identity.get("ingested_at"))
        if verified_at is None:
            items.append(_item("identity_sufficiently_recent", "identity", FAIL, "No identity observation timestamp.", {"ttl_seconds": ttl}))
        else:
            age = (now - verified_at).total_seconds()
            items.append(
                _item(
                    "identity_sufficiently_recent",
                    "identity",
                    PASS if 0 <= age <= ttl else FAIL,
                    f"Identity evidence age {age:.1f}s vs TTL {ttl:.0f}s. Not a live guarantee.",
                    {"verified_at": verified_at.isoformat(), "age_seconds": age, "ttl_seconds": ttl},
                )
            )

    unknown_cats = list((security or {}).get("unknown_categories") or summary.get("security_unknown_categories") or [])
    sec_status = str((security or {}).get("status") or summary.get("security_status") or "")
    if research is None or (security is None and not sec_status):
        items.append(_item("security_assessment_exists", "security", FAIL, "No stored security assessment.", {}))
        items.append(_item("security_completeness", "security", FAIL, "Completeness cannot be evaluated without an assessment.", {}))
        items.append(_item("security_confidence", "security", FAIL, "Confidence cannot be evaluated without an assessment.", {}))
        items.append(_item("no_blocking_security_risk", "security", UNKNOWN, "Blocking risk is unknown without an assessment.", {}))
        items.append(_item("missing_security_categories_disclosed", "security", FAIL, "Missing categories cannot be disclosed.", {}))
    else:
        items.append(_item("security_assessment_exists", "security", PASS, "A stored security assessment exists.", {"status": sec_status}))
        comp = float((security or {}).get("completeness") if security and security.get("completeness") is not None else summary.get("security_completeness") or 0)
        conf = float((security or {}).get("confidence") if security and security.get("confidence") is not None else summary.get("security_confidence") or 0)
        items.append(
            _item(
                "security_completeness",
                "security",
                PASS if comp >= float(settings.security_min_completeness) else FAIL,
                f"Completeness {comp:.2f} vs required {settings.security_min_completeness:.2f}.",
                {"completeness": comp, "required": settings.security_min_completeness},
            )
        )
        items.append(
            _item(
                "security_confidence",
                "security",
                PASS if conf >= float(settings.security_min_confidence) else FAIL,
                f"Confidence {conf:.2f} vs required {settings.security_min_confidence:.2f}.",
                {"confidence": conf, "required": settings.security_min_confidence},
            )
        )
        band = str((security or {}).get("risk_band") or summary.get("security_band") or "").upper()
        score = (security or {}).get("risk_score")
        if score is None:
            score = summary.get("security_score")
        blocking = band in HIGH_RISK_BANDS or (
            score is not None and float(score) >= float(settings.security_high_risk_threshold)
        )
        if sec_status in {"INSUFFICIENT_DATA", "LOW_CONFIDENCE"} or conf < float(settings.security_min_confidence) or comp < float(settings.security_min_completeness):
            items.append(_item("no_blocking_security_risk", "security", FAIL, "Security is insufficient or low-confidence; missing evidence is not safe.", {"status": sec_status, "band": band or None}))
        elif blocking:
            items.append(_item("no_blocking_security_risk", "security", FAIL, "Stored security is in a blocking risk band or above the high-risk threshold.", {"band": band, "score": score}))
        else:
            items.append(_item("no_blocking_security_risk", "security", PASS, "No confirmed high-risk band on the stored assessment. Not a safety certification.", {"band": band or None, "score": score}))
        items.append(
            _item(
                "missing_security_categories_disclosed",
                "security",
                PASS,
                "Unknown categories are listed." if unknown_cats else "No UNKNOWN security categories were recorded.",
                {"unknown_categories": unknown_cats},
            )
        )

    tracked = str((summary or {}).get("tracked_pool") or (summary or {}).get("pair_address") or "").strip()
    quote_ok = isinstance(quote, dict) and not quote.get("unsupported_provenance")
    provider_ts = None
    quote_age = None
    if quote_ok:
        provider_ts = quote.get("market_observed_at")
        quote_age = quote.get("quote_age_seconds")
        basis = quote.get("freshness_basis")
        if basis != FRESHNESS_PROVIDER or provider_ts is None:
            items.append(_item("price_provider_timestamp", "market", FAIL, "Stored quote lacks a provider observation timestamp.", {"freshness_basis": basis}))
        else:
            items.append(_item("price_provider_timestamp", "market", PASS, "Stored quote has a provider observation timestamp.", {"market_observed_at": str(provider_ts), "freshness_basis": basis}))
        if quote_age is None:
            items.append(_item("price_age_within_ttl", "market", UNKNOWN, "Quote age is missing.", {"ttl_seconds": ttl}))
        else:
            items.append(
                _item(
                    "price_age_within_ttl",
                    "market",
                    PASS if float(quote_age) <= ttl else FAIL,
                    f"Price observation age {float(quote_age):.1f}s vs TTL {ttl:.0f}s.",
                    {"quote_age_seconds": quote_age, "ttl_seconds": ttl},
                )
            )
        q_pair = str(quote.get("pair_address") or "").strip()
        liq = quote.get("liquidity_usd")
    else:
        items.append(_item("price_provider_timestamp", "market", UNKNOWN, "No stored paper quote with trustworthy provider timestamp. Snapshot recorded_at is not a provider timestamp.", {"snapshot_freshness": (summary or {}).get("snapshot_freshness")}))
        freshness = str((summary or {}).get("snapshot_freshness") or "")
        age = (summary or {}).get("snapshot_age_seconds")
        if freshness.upper() == "STALE" or (age is not None and float(age) > ttl):
            items.append(_item("price_age_within_ttl", "market", FAIL, f"Stored market snapshot is stale or older than {ttl:.0f}s.", {"snapshot_age_seconds": age, "ttl_seconds": ttl}))
        elif age is None:
            items.append(_item("price_age_within_ttl", "market", UNKNOWN, "Price age is unknown.", {"ttl_seconds": ttl}))
        else:
            items.append(_item("price_age_within_ttl", "market", PASS if float(age) <= ttl else FAIL, f"Snapshot age {float(age):.1f}s vs TTL {ttl:.0f}s (collection clock, not provider).", {"snapshot_age_seconds": age, "ttl_seconds": ttl}))
        q_pair = ""
        if snapshots:
            q_pair = str((snapshots[-1] if snapshots else {}).get("pair_address") or "").strip()
        liq = (summary or {}).get("liquidity_usd")

    if liq is None:
        items.append(_item("liquidity_known", "market", FAIL, "Liquidity is UNKNOWN.", {}))
        items.append(_item("liquidity_meets_threshold", "market", FAIL, "Cannot meet the paper liquidity threshold without a known value.", {"required_usd": settings.paper_min_liquidity_usd}))
    else:
        items.append(_item("liquidity_known", "market", PASS, "Liquidity is present on stored evidence.", {"liquidity_usd": liq}))
        items.append(
            _item(
                "liquidity_meets_threshold",
                "market",
                PASS if float(liq) >= float(settings.paper_min_liquidity_usd) else FAIL,
                f"Liquidity {liq} vs paper_min_liquidity_usd {settings.paper_min_liquidity_usd}.",
                {"liquidity_usd": liq, "required_usd": settings.paper_min_liquidity_usd},
            )
        )
    if not tracked or not q_pair:
        items.append(_item("price_liquidity_same_pair", "market", UNKNOWN, "Cannot confirm price and liquidity refer to the tracked pair.", {"tracked_pool": tracked or None, "evidence_pair": q_pair or None}))
    else:
        items.append(
            _item(
                "price_liquidity_same_pair",
                "market",
                PASS if q_pair == tracked else FAIL,
                "Price/liquidity pair matches the tracked pool." if q_pair == tracked else "Price/liquidity pair differs from the tracked pool.",
                {"tracked_pool": tracked, "evidence_pair": q_pair},
            )
        )

    cost_status = str(cost.get("status") or COST_UNKNOWN)
    historical = cost_status == HISTORICAL_ONLY
    items.append(
        _item(
            "feeconfig_known",
            "fees",
            PASS if historical else FAIL,
            "Stage 23/24 FeeConfig is historically verified." if historical else "No verified FeeConfig for this mint. GATO fees are not transferred.",
            {"cost_status": cost_status, "revision": cost.get("fee_config_revision"), "slot": cost.get("slot")},
        )
    )
    tier = cost.get("fee_tier") if historical else None
    items.append(
        _item(
            "fee_tier_from_valid_evidence",
            "fees",
            PASS if historical and isinstance(tier, dict) else FAIL,
            "Fee tier comes from same-slot Stage 23 evidence." if historical and isinstance(tier, dict) else "Fee tier is not derived from verified evidence.",
            {"fee_tier": tier, "slot": cost.get("slot")},
        )
    )
    items.append(
        _item(
            "sdk_quote_model_supported",
            "fees",
            PASS if historical else FAIL,
            f"SDK-compatible reference {SDK_PACKAGE}@{SDK_VERSION} is used for historical estimates." if historical else "SDK fee-aware preview is not available for this mint.",
            {"sdk_package": SDK_PACKAGE, "sdk_version": SDK_VERSION},
        )
    )
    evidence = fee_evidence or compose_network_fee_evidence(mint, observation=fee_observation, cost=cost)
    net_item = (evidence.get("checklist") or {}).get("network_fee_estimated") or {}
    prio_item = (evidence.get("checklist") or {}).get("priority_fee_estimated") or {}
    expected_item = (evidence.get("checklist") or {}).get("expected_cost_not_understated") or {}
    base_fee = evidence.get("base_fee") or {}
    prio_fee = evidence.get("priority_fee") or {}
    items.append(
        _item(
            "network_fee_estimated",
            "fees",
            net_item.get("result") or UNKNOWN,
            net_item.get("explanation") or "Network fee is UNKNOWN; it is not estimated from evidence.",
            {
                "status": base_fee.get("status") or UNKNOWN,
                "lamports": base_fee.get("lamports") if base_fee.get("lamports") not in {None} else UNKNOWN,
                "missing_inputs": base_fee.get("missing_inputs") or evidence.get("missing_transaction_inputs") or [],
                "observation_source": base_fee.get("observation_source"),
                "historical_versus_current": evidence.get("historical_versus_current"),
            },
        )
    )
    items.append(
        _item(
            "priority_fee_estimated",
            "fees",
            prio_item.get("result") or UNKNOWN,
            prio_item.get("explanation") or "Priority fee is UNKNOWN; it is not estimated from evidence. Missing priority-fee instructions are not treated as zero.",
            {
                "status": prio_fee.get("status") or UNKNOWN,
                "lamports": prio_fee.get("lamports") if prio_fee.get("lamports") not in {None} else UNKNOWN,
                "missing_inputs": prio_fee.get("missing_inputs") or [],
                "observation_source": prio_fee.get("observation_source"),
                "zero_not_assumed": True,
            },
        )
    )
    items.append(
        _item(
            "slippage_assumptions_disclosed",
            "fees",
            PASS,
            "Paper slippage is a disclosed assumption, not an on-chain measurement.",
            {"paper_slippage_bps": settings.paper_slippage_bps, "future_slippage": cost.get("future_slippage") or "UNKNOWN"},
        )
    )
    items.append(
        _item(
            "expected_cost_not_understated",
            "fees",
            expected_item.get("result") or FAIL,
            expected_item.get("explanation")
            or "Round-trip pool fees omit UNKNOWN network and priority costs, so a complete expected cost is not claimed.",
            {
                "round_trip": evidence.get("round_trip"),
                "round_trip_loss": cost.get("estimated_round_trip_loss"),
                "network_fee": base_fee.get("lamports") if base_fee.get("lamports") not in {None} else UNKNOWN,
                "priority_fee": prio_fee.get("lamports") if prio_fee.get("lamports") not in {None} else UNKNOWN,
            },
        )
    )

    book = portfolio if portfolio is not None else {"initialized": False}
    if not book.get("initialized") or book.get("unreadable"):
        reason = "Paper book is not initialized; cash and limits are UNKNOWN." if not book.get("initialized") else "Paper book fields could not be parsed."
        for key, title in (
            ("paper_cash_sufficient", "Paper cash"),
            ("position_limits", "Position limits"),
            ("max_exposure", "Maximum exposure"),
            ("daily_loss_limits", "Daily loss limits"),
            ("position_count", "Position count"),
        ):
            items.append(_item(key, "risk", UNKNOWN, reason, {"initialized": bool(book.get("initialized"))}))
    else:
        cash = money(book["cash_available_usd"])
        items.append(
            _item(
                "paper_cash_sufficient",
                "risk",
                PASS if cash > ZERO else FAIL,
                f"Available paper cash is {cash}.",
                {"cash_available_usd": str(cash)},
            )
        )
        open_n = int(book.get("open_positions") or 0)
        max_n = int(book.get("max_open_positions") or settings.paper_max_open_positions)
        items.append(
            _item(
                "position_limits",
                "risk",
                FAIL if open_n >= max_n else PASS,
                f"Open positions {open_n} vs max {max_n}.",
                {"open_positions": open_n, "max_open_positions": max_n},
            )
        )
        items.append(
            _item(
                "position_count",
                "risk",
                FAIL if open_n >= max_n else PASS,
                f"Position count {open_n} is {'at or above' if open_n >= max_n else 'within'} the limit.",
                {"open_positions": open_n, "max_open_positions": max_n},
            )
        )
        starting = money(book.get("starting_cash_usd") or 0)
        basis = money(book.get("position_cost_basis_usd") or 0)
        cap = starting * Decimal(str(settings.paper_max_exposure_pct))
        items.append(
            _item(
                "max_exposure",
                "risk",
                FAIL if basis > cap else PASS,
                f"Position cost basis {basis} vs max exposure {cap}.",
                {"position_cost_basis_usd": str(basis), "max_exposure_usd": str(cap)},
            )
        )
        loss = money(book.get("daily_realized_loss_usd") or 0)
        max_loss = money(settings.paper_max_daily_realized_loss_usd)
        items.append(
            _item(
                "daily_loss_limits",
                "risk",
                FAIL if loss <= -max_loss and max_loss > ZERO else PASS,
                f"Daily realized loss {loss} vs limit -{max_loss}.",
                {"daily_realized_loss_usd": str(loss), "max_daily_realized_loss_usd": str(max_loss)},
            )
        )

    items.append(
        _item(
            "manual_approval_absent",
            "authorization",
            FAIL if manual_approval_present else PASS,
            "No Stage 26 manual paper-order approval is present." if not manual_approval_present else "A manual approval flag is present; this checklist still does not create orders.",
            {"manual_approval_present": manual_approval_present},
        )
    )
    auto_off = not (settings.paper_auto_entry_enabled or settings.paper_auto_exit_enabled or settings.paper_auto_trading)
    items.append(
        _item(
            "automatic_trading_disabled",
            "authorization",
            PASS if auto_off else FAIL,
            "Auto-entry, auto-exit, and auto-trading are disabled." if auto_off else "Automatic trading flags are enabled.",
            {
                "paper_auto_entry_enabled": settings.paper_auto_entry_enabled,
                "paper_auto_exit_enabled": settings.paper_auto_exit_enabled,
                "paper_auto_trading": settings.paper_auto_trading,
            },
        )
    )
    items.append(_item("no_executable_quote", "authorization", PASS, "executable_quote remains false. Historical estimates are not promoted.", {"executable_quote": False}))
    items.append(_item("no_order_creation_permitted", "authorization", PASS, "This checklist cannot create paper or live orders.", {"buy_sell": False}))

    fails = [item for item in items if item["result"] == FAIL]
    unknowns = [item for item in items if item["result"] == UNKNOWN]
    passes = [item for item in items if item["result"] == PASS]
    if fails:
        overall = BLOCKED
    elif unknowns:
        overall = INCOMPLETE
    else:
        overall = RESEARCH_READY

    timestamps = {
        "evaluated_at": now.isoformat(),
        "identity_verified_at": None,
        "security_scanned_at": (security or {}).get("scanned_at") or summary.get("security_scanned_at"),
        "quote_market_observed_at": None if not isinstance(quote, dict) else quote.get("market_observed_at"),
        "fee_slot_observed_at": cost.get("slot_observed_at"),
        "fee_slot": cost.get("slot"),
    }
    latest_identity = (identity or {}).get("latest") if isinstance((identity or {}).get("latest"), dict) else None
    if latest_identity:
        timestamps["identity_verified_at"] = latest_identity.get("verified_at") or latest_identity.get("ingested_at")

    return {
        "overall": overall,
        "research_classification": True,
        "trading_authorized": False,
        "executable_quote": False,
        "automatic_recommendation": False,
        "buy_sell": False,
        "quote_created": False,
        "mint": mint,
        "items": items,
        "passed": [item["id"] for item in passes],
        "failed": [item["id"] for item in fails],
        "unknown": [item["id"] for item in unknowns],
        "blockers": [item["id"] for item in fails] + [item["id"] for item in unknowns],
        "timestamps": timestamps,
        "cost": {"status": cost_status, "slot": cost.get("slot"), "fee_tier": tier},
        "network_fee_evidence": evidence,
        "explanation": (
            "RESEARCH_READY means stored research items are PASS or NOT_APPLICABLE. "
            "It is not trading authorization. executable_quote=false."
            if overall == RESEARCH_READY
            else (
                "Checklist is BLOCKED by FAIL items. UNKNOWN is not treated as PASS. Trading is not authorized."
                if overall == BLOCKED
                else "Checklist is INCOMPLETE because required evidence is UNKNOWN. UNKNOWN is not PASS. Trading is not authorized."
            )
        ),
        "wrote_database": False,
        "external_request": False,
        "scan": False,
        "live_solana_rpc": False,
    }


def paper_readiness_checklist(
    session: Session,
    mint: str,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    preview_fn: Callable[..., dict[str, Any]] | None = None,
    portfolio: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    research = get_token_research(session, settings, mint, now=now)
    cost = historical_cost_evidence(mint, now=now, preview_fn=preview_fn)
    book = portfolio if portfolio is not None else _read_portfolio_snapshot(session, settings, now)
    return compose_readiness_checklist(
        mint=mint,
        research=research,
        cost=cost,
        settings=settings,
        now=now,
        portfolio=book,
        manual_approval_present=not STAGE26_APPROVAL_ABSENT,
        fee_evidence=compose_network_fee_evidence(mint, cost=cost),
    )


def run_stage26_readiness_checklist(
    *,
    settings: Settings | None = None,
    gato_research: dict[str, Any] | None = None,
    other_research: dict[str, Any] | None = None,
    other_mint: str = "Other1111111111111111111111111111111111113",
    workdir: Path | str | None = None,
    now: datetime | None = None,
    gato_cost: dict[str, Any] | None = None,
    other_cost: dict[str, Any] | None = None,
    portfolio: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage26_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    now = as_utc(now) or utc_now()
    gato = compose_readiness_checklist(
        mint=GATO_MINT,
        research=gato_research,
        cost=gato_cost if gato_cost is not None else historical_cost_evidence(GATO_MINT, now=now),
        settings=settings,
        now=now,
        portfolio=portfolio,
    )
    other = compose_readiness_checklist(
        mint=other_mint,
        research=other_research,
        cost=other_cost if other_cost is not None else historical_cost_evidence(other_mint, now=now),
        settings=settings,
        now=now,
        portfolio=portfolio,
    )
    envelope = {
        "stage": 26,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "gato": gato,
        "other_token": other,
        "trading_authorized": False,
        "executable_quote": False,
        "live_solana_rpc": False,
        "buy_sell": False,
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
