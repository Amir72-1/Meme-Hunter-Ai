"""Stage 16 offline PumpSwap fee/reserve analysis. PAPER_ONLY.

Reads the Stage 15 isolated ledger/report only. No live HTTP or RPC.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.services.onchain_observation import compose_onchain_observation
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
    assemble_onchain_liquidity,
)
from app.services.pumpswap_pair_identity import assemble_pair_identity
from app.services.pumpswap_pool_layout import UNKNOWN, inspect_pumpswap_pool_layout
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.timeutil import as_utc

WSOL_TRADE_SIZES = (Decimal("0.01"), Decimal("0.05"), Decimal("0.10"), Decimal("0.25"))
USD_TRADE_SIZES = (Decimal("1"), Decimal("5"), Decimal("10"), Decimal("25"))


def stage15_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage15_live"


def load_stage15_files(*, root: Path | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    folder = root or stage15_dir()
    ledger_path = folder / "rpc_ledger.json"
    report_path = folder / "report.json"
    ledger = IsolatedRequestLedger(ledger_path, max_attempts=3)
    record = ledger.load()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return record, report


def verify_stage15_evidence(record: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    calls = payload.get("calls") if isinstance(payload.get("calls"), list) else []
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    time_call = next((item for item in calls if item.get("kind") == "block_time"), None)
    disc = next((item for item in calls if item.get("kind") == "discovery"), None)
    pool = None
    if isinstance(snap, dict):
        result = snap.get("rpc_result") if isinstance(snap.get("rpc_result"), dict) else {}
        values = result.get("value") if isinstance(result.get("value"), list) else []
        pool = values[0] if values else None
        slot = None
        context = result.get("context") if isinstance(result.get("context"), dict) else {}
        try:
            slot = int(context["slot"]) if context.get("slot") is not None else None
        except (TypeError, ValueError):
            slot = None
    else:
        slot = None
    owner = str(pool.get("owner") or "") if isinstance(pool, dict) else None
    methods = [str(item.get("method")) for item in calls]
    return {
        "ledger_status": record.get("status"),
        "attempt_count": record.get("attempt_count"),
        "max_attempts": record.get("max_attempts"),
        "methods": methods,
        "pool_address": GATO_POOL,
        "context_slot": slot,
        "pool_owner": owner,
        "pool_owner_is_pumpswap": owner == PUMPSWAP_PROGRAM,
        "block_time": time_call.get("rpc_result") if isinstance(time_call, dict) else None,
        "discovery_present": disc is not None,
        "snapshot_present": snap is not None,
        "report_mint": (report.get("mint") if isinstance(report, dict) else None),
        "report_pool": (report.get("tracked_pool") if isinstance(report, dict) else None),
        "consumed_three_attempts": int(record.get("attempt_count") or 0) == 3,
        "no_retries_in_methods": methods == ["getMultipleAccounts", "getMultipleAccounts", "getBlockTime"],
    }


def _snapshot_accounts(record: dict[str, Any]) -> tuple[int | None, list[Any], int | None]:
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    calls = payload.get("calls") if isinstance(payload.get("calls"), list) else []
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    time_call = next((item for item in calls if item.get("kind") == "block_time"), None)
    if not isinstance(snap, dict):
        return None, [], None
    result = snap.get("rpc_result") if isinstance(snap.get("rpc_result"), dict) else {}
    context = result.get("context") if isinstance(result.get("context"), dict) else {}
    try:
        slot = int(context["slot"]) if context.get("slot") is not None else None
    except (TypeError, ValueError):
        slot = None
    values = result.get("value") if isinstance(result.get("value"), list) else []
    block_time = None
    if isinstance(time_call, dict) and time_call.get("rpc_result") is not None:
        try:
            block_time = int(time_call["rpc_result"])
        except (TypeError, ValueError):
            block_time = None
    return slot, list(values), block_time


def analyze_stage16_fees(
    *,
    settings: Settings | None = None,
    root: Path | None = None,
    sol_usd: Decimal | None = None,
    creator_fee_bps: int | None = None,
    virtual_quote_reserves: int | None = None,
    historical_clock: datetime | None = None,
) -> dict[str, Any]:
    """Offline analysis. Default fee inputs stay UNKNOWN; zeros are never implied."""

    settings = settings or get_settings()
    record, report = load_stage15_files(root=root)
    evidence = verify_stage15_evidence(record, report)
    slot, accounts, block_time = _snapshot_accounts(record)
    while len(accounts) < 5:
        accounts.append(None)
    layout = inspect_pumpswap_pool_layout(accounts[0] if accounts else None, GATO_POOL)
    observed = None
    if block_time is not None:
        observed = datetime.fromtimestamp(int(block_time), tz=timezone.utc)
    evaluate_at = as_utc(historical_clock) or (
        observed + timedelta(seconds=1) if observed is not None else datetime.now(timezone.utc)
    )
    identity = assemble_pair_identity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=accounts[0],
        base_vault_account=accounts[1],
        quote_vault_account=accounts[2],
        base_mint_account=accounts[3],
        quote_mint_account=accounts[4],
        context_slot=slot,
        block_time=block_time,
        now=evaluate_at,
        settings=settings,
    )
    reserves = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=accounts[0],
        base_vault_account=accounts[1],
        quote_vault_account=accounts[2],
        base_mint_account=accounts[3],
        quote_mint_account=accounts[4],
        context_slot=slot,
        block_time=block_time,
        now=evaluate_at,
        settings=settings,
        retrieved_at=evaluate_at,
    )
    observation = compose_onchain_observation(
        identity=identity,
        reserves=reserves,
        expected_mint=GATO_MINT,
        expected_pool=GATO_POOL,
        settings=settings,
        now=evaluate_at,
        identity_certificate_ref="stage15_ledger_historical",
    )
    observation.executable_quote = False
    observation.identity_is_current_execution_guarantee = False
    observation.details["historical_snapshot"] = True
    observation.details["not_a_current_executable_quote"] = True

    decoded_fees = {
        "lp_fee_bps": layout.lp_fee_bps,
        "protocol_fee_bps": layout.protocol_fee_bps,
        "creator_fee_bps": layout.creator_fee_bps if creator_fee_bps is None else creator_fee_bps,
        "virtual_quote_reserves": layout.virtual_quote_reserves
        if virtual_quote_reserves is None
        else virtual_quote_reserves,
        "lp_protocol_source": "mha_documented_program_constants",
        "creator_source": UNKNOWN,
        "virtual_source": UNKNOWN,
    }
    if creator_fee_bps is not None:
        decoded_fees["creator_source"] = "explicit_test_or_caller_override"
    if virtual_quote_reserves is not None:
        decoded_fees["virtual_source"] = "explicit_test_or_caller_override"

    usd_scenarios = []
    for usd in USD_TRADE_SIZES:
        usd_scenarios.append(
            {
                "requested_usd": str(usd),
                "status": "REJECTED",
                "reject_reason": "MISSING_SOL_USD" if sol_usd is None else None,
                "executable_quote": False,
            }
        )
        if sol_usd is None:
            usd_scenarios[-1]["note"] = "No independently verified SOL/USD at the Stage 15 slot."
    if sol_usd is None:
        usd_scenarios = [
            {
                "requested_sizes_usd": [str(item) for item in USD_TRADE_SIZES],
                "status": "REJECTED",
                "reject_reason": "MISSING_SOL_USD",
                "executable_quote": False,
                "note": "USD sizes are not converted. WSOL sizes are used instead.",
            }
        ]

    wsol_scenarios = []
    for size in WSOL_TRADE_SIZES:
        sim = simulate_pumpswap_round_trip(
            observation,
            quote_in_ui=size,
            settings=settings,
            now=evaluate_at,
            lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
            protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
            creator_fee_bps=creator_fee_bps,
            virtual_quote_reserves=virtual_quote_reserves,
            sol_usd=sol_usd,
        )
        wsol_scenarios.append(
            {
                "quote_in_wsol": str(size),
                "status": sim.status,
                "reject_reason": sim.reject_reason,
                "buy_base_ui": str(sim.buy_base_ui) if sim.buy_base_ui is not None else None,
                "sell_quote_ui": str(sim.sell_quote_ui) if sim.sell_quote_ui is not None else None,
                "pool_trading_fees": sim.pool_trading_fees,
                "price_impact": sim.price_impact,
                "network_fee": sim.network_fee,
                "priority_fee": sim.priority_fee,
                "round_trip_break_even": sim.round_trip_break_even,
                "executable_quote": False,
                "historical_only": True,
            }
        )

    return {
        "stage": 16,
        "live_http": False,
        "live_rpc": False,
        "production_writes": False,
        "buy_sell": False,
        "executable_quote": False,
        "stage15_evidence": evidence,
        "layout": {
            "status": layout.status,
            "reject_reason": layout.reject_reason,
            "data_len": layout.data_len,
            "pool_version": layout.pool_version,
            "lp_supply": layout.lp_supply,
            "coin_creator": layout.coin_creator,
            "extra_undocumented_bytes": layout.extra_undocumented_bytes,
            "lp_fee_bps": layout.lp_fee_bps,
            "protocol_fee_bps": layout.protocol_fee_bps,
            "creator_fee_bps": layout.creator_fee_bps,
            "virtual_quote_reserves": layout.virtual_quote_reserves,
            "fee_config_account_present": layout.fee_config_account_present,
            "notes": layout.notes,
            "details": layout.details,
            "identity_base_mint": layout.documented_identity.base_mint if layout.documented_identity else None,
            "identity_quote_mint": layout.documented_identity.quote_mint if layout.documented_identity else None,
            "identity_base_vault": layout.documented_identity.pool_base_token_account
            if layout.documented_identity
            else None,
            "identity_quote_vault": layout.documented_identity.pool_quote_token_account
            if layout.documented_identity
            else None,
        },
        "decoded_fee_parameters": decoded_fees,
        "observation_status": observation.verification_status,
        "observation_reject": observation.reject_reasons,
        "identity_status": identity.status,
        "reserve_status": reserves.status,
        "base_reserve_raw": str(reserves.base_amount_raw) if reserves.base_amount_raw is not None else None,
        "quote_reserve_raw": str(reserves.quote_amount_raw) if reserves.quote_amount_raw is not None else None,
        "usd_trade_sizes": usd_scenarios,
        "wsol_trade_sizes": wsol_scenarios,
        "unknown_costs": {
            "creator_fee_bps": UNKNOWN if creator_fee_bps is None else creator_fee_bps,
            "virtual_quote_reserves": UNKNOWN if virtual_quote_reserves is None else virtual_quote_reserves,
            "network_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "sol_usd": UNKNOWN if sol_usd is None else str(sol_usd),
            "all_in_round_trip": UNKNOWN,
        },
        "paper_fee_bps_unchanged": settings.paper_fee_bps,
        "paper_slippage_bps_unchanged": settings.paper_slippage_bps,
        "historical_evaluation_clock": evaluate_at.isoformat(),
        "not_current_executable_quote": True,
    }


def analyze_layout_only(account: dict[str, Any] | None, pool_address: str = GATO_POOL) -> dict[str, Any]:
    layout = inspect_pumpswap_pool_layout(account, pool_address)
    return {
        "status": layout.status,
        "reject_reason": layout.reject_reason,
        "data_len": layout.data_len,
        "creator_fee_bps": layout.creator_fee_bps,
        "virtual_quote_reserves": layout.virtual_quote_reserves,
        "lp_supply": layout.lp_supply,
        "pool_version": layout.pool_version,
        "extra_undocumented_bytes": layout.extra_undocumented_bytes,
        "executable_quote": False,
    }
