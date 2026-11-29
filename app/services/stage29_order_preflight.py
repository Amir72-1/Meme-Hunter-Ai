"""Stage 29 manual paper-order authorization preflight. PAPER_ONLY. Read-only.

Evidence report for a hypothetical future paper order. Does not grant authorization,
construct transactions, or create orders. UNKNOWN is never PASS.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.paper_money import ZERO, money
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage25_paper_decision import (
    COST_UNKNOWN,
    HISTORICAL_ONLY,
    HIGH_RISK_BANDS,
    historical_cost_evidence,
)
from app.services.stage26_readiness_checklist import _read_portfolio_snapshot
from app.services.stage27_network_fee_evidence import compose_network_fee_evidence
from app.services.stage28_transaction_shape import (
    DOCUMENTED_CONDITIONAL,
    NOT_ESTABLISHED,
    TRADE_INSTRUCTIONS,
    VERIFIED_PINNED_SOURCE,
    instruction_matrix,
    load_sdk_bundled_idl,
    v1_sdk_remaining_accounts,
)
from app.services.token_research import get_token_research
from app.timeutil import as_utc, utc_now

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"
NOT_APPLICABLE = "NOT_APPLICABLE"

NOT_GRANTED = "NOT_GRANTED"
DIRECTIONS = ("BUY", "SELL")
V2_INSTRUCTIONS = {"buy_v2", "buy_exact_quote_in_v2", "sell_v2"}
BUY_INSTRUCTIONS = {"buy", "buy_exact_quote_in", "buy_v2", "buy_exact_quote_in_v2"}
SELL_INSTRUCTIONS = {"sell", "sell_v2"}
DEFAULT_SIZE = "0.01"
MAX_SIZE = Decimal("1000000")
WSOL_MINT = "So11111111111111111111111111111111111111112"

_IDL_CACHE: dict[str, Any] | None = None


def isolated_stage29_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage29_offline"


def _idl() -> dict[str, Any]:
    global _IDL_CACHE
    if _IDL_CACHE is None:
        _IDL_CACHE = load_sdk_bundled_idl()
    return _IDL_CACHE


def _gate(gate_id: str, result: str, explanation: str, evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": gate_id, "result": result, "explanation": explanation, "evidence": evidence or {}}


def parse_direction(value: str | None) -> str:
    text = (value or "BUY").strip().upper()
    if text not in DIRECTIONS:
        raise ValueError("INVALID_DIRECTION")
    return text


def parse_size(value: str | None) -> Decimal:
    raw = (value or DEFAULT_SIZE).strip()
    try:
        amount = Decimal(raw)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("INVALID_ORDER_SIZE") from exc
    if amount <= ZERO or not amount.is_finite() or amount > MAX_SIZE:
        raise ValueError("INVALID_ORDER_SIZE")
    return amount


def parse_instruction(value: str | None, direction: str) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    name = str(value).strip()
    if name not in TRADE_INSTRUCTIONS:
        raise ValueError("UNKNOWN_INSTRUCTION_VARIANT")
    if direction == "BUY" and name not in BUY_INSTRUCTIONS:
        raise ValueError("INSTRUCTION_DIRECTION_MISMATCH")
    if direction == "SELL" and name not in SELL_INSTRUCTIONS:
        raise ValueError("INSTRUCTION_DIRECTION_MISMATCH")
    return name


def _forced_safety() -> dict[str, Any]:
    return {
        "human_authorization": NOT_GRANTED,
        "trading_authorized": False,
        "executable_quote": False,
        "order_created": False,
        "quote_created": False,
        "transaction_constructed": False,
        "transaction_signed": False,
        "transaction_submitted": False,
        "buy_sell": False,
        "wrote_database": False,
        "external_request": False,
        "live_solana_rpc": False,
        "scan": False,
    }


def compose_order_preflight(
    *,
    mint: str,
    direction: str = "BUY",
    size: Decimal | str | None = DEFAULT_SIZE,
    instruction: str | None = None,
    research: dict[str, Any] | None = None,
    cost: dict[str, Any] | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    portfolio: dict[str, Any] | None = None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    direction = parse_direction(direction)
    size_dec = parse_size(str(size) if size is not None else DEFAULT_SIZE)
    instruction = parse_instruction(instruction, direction)
    extras = extras or {}
    ttl = float(settings.paper_max_quote_age_seconds)
    summary = (research or {}).get("summary") or {}
    identity = (research or {}).get("identity") or {}
    security = ((research or {}).get("security") or {}).get("latest")
    quote = (research or {}).get("quote")
    tracked = str(summary.get("tracked_pool") or summary.get("pair_address") or "").strip()
    cost = cost if cost is not None else {}
    fee_ev = compose_network_fee_evidence(mint, observation=extras.get("fee_observation"), cost=cost)
    book = portfolio if portfolio is not None else {"initialized": False}
    pool_obs = extras.get("pool_observation") or {}
    ata_obs = extras.get("ata_observation") or {}
    wsol_obs = extras.get("wsol_observation") or {}

    gates: list[dict[str, Any]] = []

    if research is None:
        gates.append(_gate("token_identity", FAIL, "Mint is not in the stored catalog.", {"mint": mint}))
        gates.append(_gate("pool_identity", FAIL, "No catalog token, so no tracked pool.", {}))
    else:
        gates.append(_gate("token_identity", PASS, "Token exists in the stored catalog.", {"mint": mint}))
        ident_status = str(summary.get("identity_status") or identity.get("status") or "")
        latest_ident = identity.get("latest") if isinstance(identity.get("latest"), dict) else None
        matches = bool((latest_ident or {}).get("matches_tracked_pool") or summary.get("identity_matches_tracked_pool"))
        if ident_status == "VERIFIED" and tracked and matches:
            gates.append(
                _gate(
                    "pool_identity",
                    PASS,
                    "Stored identity is VERIFIED for the tracked pool. Not a live guarantee.",
                    {"tracked_pool": tracked, "identity_status": ident_status, "live_guarantee": False},
                )
            )
        elif not tracked:
            gates.append(_gate("pool_identity", FAIL, "Tracked pool is missing.", {}))
        else:
            gates.append(
                _gate(
                    "pool_identity",
                    FAIL,
                    "Pair identity is not verified for the tracked pool.",
                    {"identity_status": ident_status or None, "tracked_pool": tracked},
                )
            )

    if not security and not (summary.get("security_status")):
        gates.append(_gate("security", FAIL, "No stored security assessment.", {}))
    else:
        conf = float((security or {}).get("confidence") if (security or {}).get("confidence") is not None else summary.get("security_confidence") or 0)
        comp = float((security or {}).get("completeness") if (security or {}).get("completeness") is not None else summary.get("security_completeness") or 0)
        band = str((security or {}).get("risk_band") or summary.get("security_band") or "").upper()
        min_conf = float(settings.security_min_confidence)
        min_comp = float(settings.security_min_completeness)
        if conf < min_conf or comp < min_comp:
            gates.append(
                _gate(
                    "security",
                    FAIL,
                    f"Security confidence {conf} or completeness {comp} is below {min_conf}/{min_comp}.",
                    {"confidence": conf, "completeness": comp},
                )
            )
        elif band in HIGH_RISK_BANDS:
            gates.append(_gate("security", FAIL, "Stored security is in a blocking risk band.", {"band": band}))
        else:
            gates.append(_gate("security", PASS, "Stored security meets informational completeness/confidence floors. Not a certification.", {"confidence": conf, "completeness": comp, "band": band or None}))

    quote_age = None
    if isinstance(quote, dict):
        quote_age = quote.get("quote_age_seconds")
        if quote.get("freshness_basis") != "PROVIDER_TIMESTAMP" or quote.get("market_observed_at") is None:
            gates.append(_gate("market_freshness", FAIL, "No trustworthy provider observation timestamp.", {"freshness_basis": quote.get("freshness_basis")}))
        elif quote_age is None:
            gates.append(_gate("market_freshness", UNKNOWN, "Quote age is missing.", {"ttl_seconds": ttl}))
        elif float(quote_age) > ttl:
            gates.append(_gate("market_freshness", FAIL, f"Price age {float(quote_age):.1f}s exceeds TTL {ttl:.0f}s.", {"quote_age_seconds": quote_age, "ttl_seconds": ttl}))
        else:
            gates.append(_gate("market_freshness", PASS, f"Provider price age {float(quote_age):.1f}s is within TTL {ttl:.0f}s.", {"quote_age_seconds": quote_age}))
    else:
        age = summary.get("snapshot_age_seconds")
        freshness = str(summary.get("snapshot_freshness") or "")
        if freshness.upper() == "STALE" or (age is not None and float(age) > ttl):
            gates.append(_gate("market_freshness", FAIL, "Stored market snapshot is stale.", {"snapshot_age_seconds": age}))
        elif age is None:
            gates.append(_gate("market_freshness", UNKNOWN, "Market freshness is unknown.", {}))
        else:
            gates.append(_gate("market_freshness", PASS if float(age) <= ttl else FAIL, "Snapshot age vs TTL (collection clock).", {"snapshot_age_seconds": age}))

    liq = None
    if isinstance(quote, dict) and quote.get("liquidity_usd") is not None:
        liq = quote.get("liquidity_usd")
    else:
        liq = summary.get("liquidity_usd")
    if liq is None:
        gates.append(_gate("liquidity", FAIL, "Liquidity is UNKNOWN.", {}))
    elif float(liq) < float(settings.paper_min_liquidity_usd):
        gates.append(_gate("liquidity", FAIL, f"Liquidity {liq} is below paper_min_liquidity_usd {settings.paper_min_liquidity_usd}.", {"liquidity_usd": liq}))
    else:
        gates.append(_gate("liquidity", PASS, f"Liquidity {liq} meets the paper threshold.", {"liquidity_usd": liq}))

    cost_status = str(cost.get("status") or COST_UNKNOWN)
    if cost_status == HISTORICAL_ONLY and mint == GATO_MINT:
        gates.append(
            _gate(
                "feeconfig_applicability",
                PASS,
                "GATO FeeConfig is historically verified. Historical-only is not a current live fee.",
                {"status": HISTORICAL_ONLY, "slot": cost.get("slot"), "historical_only": True},
            )
        )
    elif cost_status == HISTORICAL_ONLY:
        gates.append(_gate("feeconfig_applicability", FAIL, "Historical FeeConfig does not transfer to this mint.", {"status": cost_status}))
    else:
        gates.append(_gate("feeconfig_applicability", FAIL, "No verified FeeConfig for this mint.", {"status": cost_status}))

    cashback = pool_obs.get("is_cashback_coin")
    matrix = instruction_matrix(_idl(), instruction) if instruction else None
    variant_evidence = {
        "requested": instruction,
        "idl_known": instruction in TRADE_INSTRUCTIONS if instruction else False,
        "is_cashback_coin": cashback if cashback is not None else UNKNOWN,
        "v2": instruction in V2_INSTRUCTIONS if instruction else False,
        "status": VERIFIED_PINNED_SOURCE if matrix and matrix.get("ok") else NOT_ESTABLISHED,
        "note": "IDL presence is not eligibility.",
    }
    if instruction is None:
        gates.append(_gate("instruction_variant_eligibility", UNKNOWN, "No instruction variant selected. IDL listing is not eligibility.", variant_evidence))
    elif not matrix or not matrix.get("ok"):
        gates.append(_gate("instruction_variant_eligibility", FAIL, "Instruction variant is not in the pinned IDL.", variant_evidence))
    elif instruction in V2_INSTRUCTIONS and cashback is True:
        gates.append(_gate("instruction_variant_eligibility", FAIL, "v2 is unsupported for cashback coins (supportsTradeV2 is false).", variant_evidence))
    elif instruction in V2_INSTRUCTIONS and cashback is None:
        gates.append(_gate("instruction_variant_eligibility", UNKNOWN, "v2 eligibility needs isCashbackCoin; it is not stored.", variant_evidence))
    else:
        gates.append(_gate("instruction_variant_eligibility", UNKNOWN, "Pinned IDL documents the variant; pool-specific usability is not verified.", variant_evidence))

    quote_mint = pool_obs.get("quote_mint") or extras.get("quote_mint") or WSOL_MINT
    wsol_needed = quote_mint == WSOL_MINT
    ata_known = ata_obs.get("user_output_ata_exists")
    wsol_known = wsol_obs.get("wrap_ready")
    account_missing: list[str] = []
    if ata_known is None:
        account_missing.append("user_ata_existence")
    if wsol_needed and wsol_known is None:
        account_missing.append("wsol_wrap_or_unwrap")
    account_missing.extend(["signature_count", "compute_unit_limit", "compute_unit_price", "transaction_version", "fee_payer_assumption"])
    if instruction is None:
        account_status = UNKNOWN
        account_explain = "Transaction accounts cannot be confirmed without a selected, eligible instruction variant."
    elif ata_known is False:
        account_status = FAIL
        account_explain = "Required user ATA is documented as missing."
    else:
        account_status = UNKNOWN
        account_explain = "ATA, WSOL extras, remaining accounts, signature count, and CU budget are not established from stored evidence."
    gates.append(
        _gate(
            "transaction_account_requirements",
            account_status,
            account_explain,
            {
                "signer": "user" if instruction else UNKNOWN,
                "signer_status": VERIFIED_PINNED_SOURCE if instruction else UNKNOWN,
                "fee_payer": NOT_ESTABLISHED,
                "ata_existence": UNKNOWN if ata_known is None else ata_known,
                "wsol_required": wsol_needed,
                "wsol_ready": UNKNOWN if wsol_known is None else wsol_known,
                "remaining_accounts": v1_sdk_remaining_accounts() if instruction and instruction not in V2_INSTRUCTIONS else [],
                "remaining_accounts_status": DOCUMENTED_CONDITIONAL,
                "compute_unit_limit": UNKNOWN,
                "compute_unit_price": UNKNOWN,
                "signature_count": UNKNOWN,
                "transaction_version": UNKNOWN,
                "missing": account_missing,
            },
        )
    )

    net = (fee_ev.get("checklist") or {}).get("network_fee_estimated") or {}
    prio = (fee_ev.get("checklist") or {}).get("priority_fee_estimated") or {}
    gates.append(_gate("network_fee_evidence", net.get("result") or UNKNOWN, net.get("explanation") or "Network fee is UNKNOWN.", {"lamports": (fee_ev.get("base_fee") or {}).get("lamports")}))
    gates.append(_gate("priority_fee_evidence", prio.get("result") or UNKNOWN, prio.get("explanation") or "Priority fee is UNKNOWN.", {"lamports": (fee_ev.get("priority_fee") or {}).get("lamports"), "zero_not_assumed": True}))
    gates.append(
        _gate(
            "total_cost_completeness",
            FAIL,
            "Estimated total transaction cost is incomplete. Historical pool fees are not a complete all-in cost. Network and priority remain UNKNOWN.",
            {
                "estimated_total_transaction_cost": UNKNOWN,
                "historical_pool_fees": cost.get("estimated_round_trip_loss") if cost_status == HISTORICAL_ONLY else UNKNOWN,
                "network_fee": UNKNOWN,
                "priority_fee": UNKNOWN,
                "complete": False,
            },
        )
    )

    if not book.get("initialized") or book.get("unreadable"):
        gates.append(_gate("paper_risk_limits", UNKNOWN, "Paper book is not initialized; cash and limits are UNKNOWN.", {}))
    else:
        cash = money(book.get("cash_available_usd"))
        opens = int(book.get("open_positions") or 0)
        max_open = int(book.get("max_open_positions") or settings.paper_max_open_positions)
        starting = money(book.get("starting_cash_usd") or 0)
        basis = money(book.get("position_cost_basis_usd") or 0)
        max_exposure = starting * Decimal(str(settings.paper_max_exposure_pct))
        loss = money(book.get("daily_realized_loss_usd") or 0)
        max_loss = money(settings.paper_max_daily_realized_loss_usd)
        reasons = []
        if direction == "BUY" and cash < size_dec:
            reasons.append("insufficient_paper_cash")
        if direction == "BUY" and opens >= max_open:
            reasons.append("position_count")
        if direction == "BUY" and (basis + size_dec) > max_exposure:
            reasons.append("max_exposure")
        if loss <= -max_loss and max_loss > ZERO:
            reasons.append("daily_loss")
        if reasons:
            gates.append(_gate("paper_risk_limits", FAIL, "Paper risk limits are not satisfied for this hypothetical size.", {"cash_available_usd": str(cash), "size": str(size_dec), "reasons": reasons, "open_positions": opens}))
        else:
            gates.append(_gate("paper_risk_limits", PASS, "Stored paper cash and limits do not reject this hypothetical size. Not authorization.", {"cash_available_usd": str(cash), "size": str(size_dec), "open_positions": opens}))

    gates.append(
        _gate(
            "human_authorization",
            FAIL,
            "Human authorization is NOT_GRANTED. This stage cannot grant it and exposes no approval API.",
            {"status": NOT_GRANTED, "grant_mechanism": False},
        )
    )

    fails = [g for g in gates if g["result"] == FAIL]
    unknowns = [g for g in gates if g["result"] == UNKNOWN]
    overall = "BLOCKED" if fails else ("INCOMPLETE" if unknowns else "INCOMPLETE")
    safety = _forced_safety()
    payload = {
        "research_only": True,
        "banner": "RESEARCH ONLY — NO ORDER WILL BE CREATED",
        "mint": mint,
        "tracked_pool": tracked or None,
        "direction": direction,
        "hypothetical_order_size": str(size_dec),
        "instruction_variant": instruction,
        "instruction_variant_uncertainty": next(g["result"] for g in gates if g["id"] == "instruction_variant_eligibility") != PASS,
        "evidence_source": "stored_research_and_pinned_sdk_idl",
        "evaluated_at": now.isoformat(),
        "pool_identity_status": str(summary.get("identity_status") or identity.get("status") or UNKNOWN),
        "feeconfig_status": cost_status,
        "security_status": (security or {}).get("status") or summary.get("security_status"),
        "market_freshness_status": next((g["result"] for g in gates if g["id"] == "market_freshness"), UNKNOWN),
        "liquidity_status": next((g["result"] for g in gates if g["id"] == "liquidity"), UNKNOWN),
        "estimated_total_transaction_cost": UNKNOWN,
        "paper_cash_and_limits": next((g["result"] for g in gates if g["id"] == "paper_risk_limits"), UNKNOWN),
        "human_authorization_status": NOT_GRANTED,
        "gates": gates,
        "passed": [g["id"] for g in gates if g["result"] == PASS],
        "failed": [g["id"] for g in fails],
        "unknown": [g["id"] for g in unknowns],
        "missing_evidence": sorted({item for g in gates for item in (g.get("evidence") or {}).get("missing") or []} | {g["id"] for g in unknowns}),
        "risk_limit_blockers": ((next((g for g in gates if g["id"] == "paper_risk_limits"), None) or {}).get("evidence") or {}).get("reasons") or [],
        "fee_completeness": "INCOMPLETE",
        "overall": overall,
        "explanation": "Preflight is an evidence report, not an order ticket. Authorization is NOT_GRANTED. UNKNOWN is not PASS.",
        "network_fee_evidence": fee_ev,
        **safety,
    }
    ident_ts = None
    latest_ident = identity.get("latest") if isinstance(identity.get("latest"), dict) else None
    if latest_ident:
        ident_ts = latest_ident.get("verified_at")
    payload["evidence_timestamp"] = ident_ts or (quote.get("market_observed_at") if isinstance(quote, dict) else None)
    payload["feeconfig_slot"] = cost.get("slot")
    return payload


def paper_order_preflight(
    session: Session,
    mint: str,
    *,
    direction: str = "BUY",
    size: str | None = None,
    instruction: str | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    preview_fn: Callable[..., dict[str, Any]] | None = None,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    now = as_utc(now) or utc_now()
    research = get_token_research(session, settings, mint, now=now)
    cost = historical_cost_evidence(mint, now=now, preview_fn=preview_fn)
    book = _read_portfolio_snapshot(session, settings, now)
    return compose_order_preflight(
        mint=mint,
        direction=direction,
        size=size,
        instruction=instruction,
        research=research,
        cost=cost,
        settings=settings,
        now=now,
        portfolio=book,
        extras=extras,
    )


def run_stage29_order_preflight(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    gato_research: dict[str, Any] | None = None,
    other_research: dict[str, Any] | None = None,
    other_mint: str = "Other1111111111111111111111111111111111113",
    gato_cost: dict[str, Any] | None = None,
    other_cost: dict[str, Any] | None = None,
    portfolio: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage29_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    now = as_utc(now) or utc_now()
    gato_buy = compose_order_preflight(
        mint=GATO_MINT,
        direction="BUY",
        size=DEFAULT_SIZE,
        research=gato_research,
        cost=gato_cost if gato_cost is not None else historical_cost_evidence(GATO_MINT, now=now),
        settings=settings,
        now=now,
        portfolio=portfolio,
    )
    gato_sell = compose_order_preflight(
        mint=GATO_MINT,
        direction="SELL",
        size=DEFAULT_SIZE,
        research=gato_research,
        cost=gato_cost if gato_cost is not None else historical_cost_evidence(GATO_MINT, now=now),
        settings=settings,
        now=now,
        portfolio=portfolio,
    )
    other = compose_order_preflight(
        mint=other_mint,
        direction="BUY",
        size=DEFAULT_SIZE,
        research=other_research,
        cost=other_cost if other_cost is not None else historical_cost_evidence(other_mint, now=now),
        settings=settings,
        now=now,
        portfolio=portfolio,
    )
    envelope = {
        "stage": 29,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "gato_buy": gato_buy,
        "gato_sell": gato_sell,
        "other_token": other,
        "tracked_pool": GATO_POOL,
        "trading_authorized": False,
        "executable_quote": False,
        "human_authorization": NOT_GRANTED,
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
