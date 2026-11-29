"""Stage 24 fee-aware paper quote preview. PAPER_ONLY. Offline historical evidence.

Reads Stage 23 isolated RPC ledger only. No Solana RPC, no market HTTP, no
production writes, and no production quote-simulator changes. Never executable.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_amm_reference import raw_from_ui, ui_from_raw
from app.services.pumpswap_feeconfig_layout import (
    PUMP_FEE_PROGRAM_ID,
    UNSUPPORTED_FEE_CONFIG,
    inspect_fee_config,
    pump_amm_fee_config_pda,
)
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    assemble_onchain_liquidity,
    evaluate_slot_observation_age,
    parse_mint_supply,
)
from app.services.pumpswap_official_layout import decode_official_global_config
from app.services.pumpswap_official_pool_layout import (
    DEFAULT_PUBKEY,
    decode_official_pool,
    pump_pool_authority_pda,
)
from app.services.pumpswap_pair_identity import CHAIN_SOLANA, assemble_pair_identity
from app.services.pumpswap_pool_layout import pool_account_bytes
from app.services.pumpswap_sdk_reference import (
    EVIDENCE_SDK,
    SDK_PACKAGE,
    SDK_VERSION,
    SdkFees,
    buy_quote_input,
    compute_fees_bps,
    pool_market_cap,
    sell_base_input,
)
from app.services.pumpswap_virtual_reserves import UNKNOWN, effective_quote_reserves
from app.services.stage14_rpc_snapshot import (
    _calls_from_ledger,
    _hydrate_call,
    _parse_accounts,
    safety_preflight,
)
from app.services.stage18_live_fees import STAGE18_BASE_VAULT, STAGE18_GLOBAL_CONFIG, STAGE18_QUOTE_VAULT
from app.services.stage19_fee_audit import WSOL_TRADE_SIZES
from app.services.stage22_sdk_verification import sdk_provenance_integrity
from app.services.stage23_feeconfig_verification import (
    STAGE23_BASE_MINT,
    STAGE23_BASE_VAULT,
    STAGE23_GLOBAL_CONFIG,
    STAGE23_POOL,
    STAGE23_QUOTE_MINT,
    STAGE23_QUOTE_VAULT,
    isolated_stage23_dir,
    stage23_addresses,
    stage23_preflight,
)
from app.timeutil import as_utc, utc_now

STATUS_HISTORICAL = "HISTORICAL_ESTIMATE"
STATUS_BLOCKED = "BLOCKED"
SOURCE_STAGE23 = "Stage 23 historical RPC evidence"
PRODUCTION_SIMULATOR = "app/services/pumpswap_quote_simulation.py"
ALLOWED_QUOTE_SIZES = tuple(Decimal(str(size)) for size in WSOL_TRADE_SIZES)


def isolated_stage24_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage24_offline"


def default_stage23_ledger_path() -> Path:
    return isolated_stage23_dir() / "rpc_ledger.json"


def default_stage23_report_path() -> Path:
    return isolated_stage23_dir() / "report.json"


def fee_tier_index(tiers: list[Any], market_cap: int) -> int:
    if not tiers:
        raise ValueError("Fee tiers cannot be empty.")
    first_threshold = int(tiers[0].market_cap_lamports_threshold)
    if market_cap < first_threshold:
        return 0
    chosen = 0
    for index, tier in enumerate(tiers):
        if market_cap >= int(tier.market_cap_lamports_threshold):
            chosen = index
    return chosen


def _blocked(reason: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "status": STATUS_BLOCKED,
        "reject_reason": reason,
        "executable_quote": False,
        "source": SOURCE_STAGE23,
        "sdk_version": SDK_VERSION,
        "sdk_package": SDK_PACKAGE,
        "live_solana_rpc": False,
        "buy_sell": False,
        "automatic_recommendation": False,
        "production_writes": False,
        "used_production_simulator": False,
        "used_vault_only_simulator": False,
    }
    payload.update(extra)
    return payload


def _load_ledger(path: Path) -> dict[str, Any]:
    ledger = IsolatedRequestLedger(path, max_attempts=2)
    return ledger.load()


def load_stage23_historical_evidence(
    *,
    ledger_path: Path | str | None = None,
    report_path: Path | str | None = None,
    expected_mint: str = GATO_MINT,
    expected_pool: str = GATO_POOL,
) -> dict[str, Any]:
    """Read Stage 23 ledger (and optional report). No HTTP."""

    path = Path(ledger_path) if ledger_path is not None else default_stage23_ledger_path()
    report_file = Path(report_path) if report_path is not None else default_stage23_report_path()
    if not path.exists():
        return _blocked("MISSING_STAGE23_LEDGER", ledger_path=str(path))
    try:
        record = _load_ledger(path)
    except LedgerError as exc:
        return _blocked(exc.code, ledger_error=exc.message, ledger_path=str(path))
    if record.get("status") != "RECORDED":
        return _blocked("LEDGER_INCOMPLETE", ledger_status=record.get("status"), attempt_count=record.get("attempt_count"))
    calls = [_hydrate_call(item) for item in _calls_from_ledger(record)]
    methods = [str(item.get("method")) for item in calls]
    if methods != ["getMultipleAccounts", "getBlockTime"]:
        return _blocked("LEDGER_UNEXPECTED_METHODS", rpc_methods=methods)
    if any(not item.get("ok") for item in calls):
        return _blocked("LEDGER_RPC_FAILED")
    snap = next(item for item in calls if item.get("kind") == "snapshot" or item.get("method") == "getMultipleAccounts")
    time_call = next(item for item in calls if item.get("kind") == "block_time" or item.get("method") == "getBlockTime")
    slot, accounts, _ = _parse_accounts(snap.get("rpc_result"))
    if slot is None:
        return _blocked("MISSING_CONTEXT_SLOT")
    while len(accounts) < 7:
        accounts.append(None)
    block_time = None
    raw_time = time_call.get("rpc_result")
    if raw_time is not None:
        try:
            block_time = int(raw_time)
        except (TypeError, ValueError):
            return _blocked("INVALID_BLOCK_TIME")
    if block_time is None:
        return _blocked("MISSING_BLOCK_TIME")
    report_slot = None
    if report_file.exists():
        try:
            report = json.loads(report_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            return _blocked("STAGE23_REPORT_UNREADABLE", report_error=str(exc))
        report_slot = (report.get("snapshot") or {}).get("snapshot_slot")
        if report_slot is not None and int(report_slot) != int(slot):
            return _blocked(
                "CROSS_SLOT_EVIDENCE",
                ledger_slot=slot,
                report_slot=int(report_slot),
            )
    addresses = list(snap.get("addresses") or [])
    pda, _ = pump_amm_fee_config_pda()
    expected_addresses = stage23_addresses(pda)
    if addresses and addresses != expected_addresses:
        return _blocked("WRONG_POOL", addresses=addresses, expected=expected_addresses)
    if expected_mint != STAGE23_BASE_MINT or expected_pool != STAGE23_POOL:
        return _blocked("WRONG_POOL", requested_mint=expected_mint, requested_pool=expected_pool)
    return {
        "status": "LOADED",
        "reject_reason": None,
        "ledger_path": str(path.resolve()),
        "report_path": str(report_file.resolve()) if report_file.exists() else None,
        "attempt_count": int(record.get("attempt_count") or 0),
        "ledger_status": record.get("status"),
        "slot": int(slot),
        "block_time": int(block_time),
        "accounts": accounts,
        "addresses": expected_addresses,
        "fee_config_pda": pda,
        "executable_quote": False,
        "live_solana_rpc": False,
    }


def validate_stage23_evidence(
    loaded: dict[str, Any],
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Structural validation using capture-time clock so historical age is not a hard reject."""

    if loaded.get("status") != "LOADED":
        return loaded
    settings = settings or get_settings()
    display_now = as_utc(now) or utc_now()
    slot = int(loaded["slot"])
    block_time = int(loaded["block_time"])
    capture_now = datetime.fromtimestamp(block_time, tz=timezone.utc)
    pool, base_vault, quote_vault, base_mint, quote_mint, global_cfg, fee_cfg = loaded["accounts"][:7]
    pda = loaded["fee_config_pda"]
    identity = assemble_pair_identity(
        pool_address=STAGE23_POOL,
        expected_base_mint=STAGE23_BASE_MINT,
        expected_quote_mint=STAGE23_QUOTE_MINT,
        expected_chain=CHAIN_SOLANA,
        pool_account=pool,
        base_vault_account=base_vault,
        quote_vault_account=quote_vault,
        base_mint_account=base_mint,
        quote_mint_account=quote_mint,
        context_slot=slot,
        block_time=block_time,
        now=capture_now,
        settings=settings,
    )
    reserves = assemble_onchain_liquidity(
        pool_address=STAGE23_POOL,
        expected_base_mint=STAGE23_BASE_MINT,
        expected_quote_mint=STAGE23_QUOTE_MINT,
        pool_account=pool,
        base_vault_account=base_vault,
        quote_vault_account=quote_vault,
        base_mint_account=base_mint,
        quote_mint_account=quote_mint,
        context_slot=slot,
        block_time=block_time,
        now=capture_now,
        settings=settings,
        retrieved_at=capture_now,
    )
    if identity.base_vault_address != STAGE23_BASE_VAULT or identity.quote_vault_address != STAGE23_QUOTE_VAULT:
        return _blocked(
            "INCONSISTENT_ACCOUNT_SET",
            slot=slot,
            block_time=block_time,
        )
    pool_decoded = decode_official_pool(pool_account_bytes(pool))
    gc = decode_official_global_config(pool_account_bytes(global_cfg) or b"")
    fee = inspect_fee_config(fee_cfg, expected_address=pda)
    mint_supply = None
    mint_supply_reason = None
    try:
        mint_supply = parse_mint_supply(base_mint) if isinstance(base_mint, dict) else None
        if mint_supply is None:
            mint_supply_reason = "MISSING_MINT_SUPPLY"
    except Exception as exc:
        mint_supply_reason = getattr(exc, "reason", None) or str(exc)
    fields = pool_decoded.get("fields") or {}
    virtual = fields.get("virtual_quote_reserves")
    protocol_fees = fields.get("protocol_fees")
    creator_fees = fields.get("creator_fees")
    priced = None
    if reserves.quote_amount_raw is not None and virtual is not UNKNOWN and protocol_fees is not UNKNOWN:
        priced = effective_quote_reserves(
            quote_vault_balance=int(reserves.quote_amount_raw),
            virtual_quote_reserves=virtual,
            protocol_fees=protocol_fees,
            creator_fees=creator_fees,
        )
        if priced.status == "OK" and (
            priced.effective_quote_reserves is None or int(priced.effective_quote_reserves) <= 0
        ):
            priced.status = "REJECTED"
            priced.reject_reason = "NON_POSITIVE_EFFECTIVE_QUOTE"
            priced.effective_quote_reserves = None
    observed, age, ttl_reason, basis = evaluate_slot_observation_age(
        block_time=block_time, now=display_now, settings=settings
    )
    freshness_class = "HISTORICAL_WITHIN_TTL" if ttl_reason is None else (
        "STALE_HISTORICAL" if ttl_reason == "STALE_SLOT_TIME" else ttl_reason
    )
    reject = (
        identity.reject_reason
        if identity.status != "VERIFIED"
        else None
    ) or (
        reserves.reject_reason if reserves.status != "VERIFIED" else None
    ) or fee.get("reject_reason") or (
        None if fee.get("status") == "INSPECTED" else UNSUPPORTED_FEE_CONFIG
    ) or gc.get("reject_reason") or mint_supply_reason or (
        None if priced is not None and priced.status == "OK" else (None if priced is None else priced.reject_reason) or "VIRTUAL_RESERVE_REJECTED"
    ) or (None if pool_decoded.get("canonical_pump_pool") else "NONCANONICAL_POOL")
    if isinstance(pool, dict) and pool.get("owner") != PUMPSWAP_PROGRAM:
        reject = "WRONG_PROGRAM"
    if ttl_reason in {"MISSING_BLOCK_TIME", "INVALID_BLOCK_TIME"}:
        reject = ttl_reason
    sdk_pin = sdk_provenance_integrity()
    if not sdk_pin.get("ok"):
        reject = reject or "SDK_PROVENANCE_INVALID"
    if reject:
        return _blocked(
            str(reject),
            slot=slot,
            block_time=block_time,
            snapshot_age_seconds=age,
            freshness_class=freshness_class,
            fee_config=fee,
            identity_status=identity.status,
            reserve_status=reserves.status,
            canonical_pump_pool=pool_decoded.get("canonical_pump_pool"),
            sdk_pin_ok=sdk_pin.get("ok"),
        )
    return {
        "status": "VALID",
        "reject_reason": None,
        "slot": slot,
        "block_time": block_time,
        "slot_observed_at": observed.isoformat() if observed else None,
        "snapshot_age_seconds": age,
        "freshness_class": freshness_class,
        "freshness_basis": basis,
        "freshness_ttl_reason": ttl_reason,
        "source": SOURCE_STAGE23,
        "not_a_current_market_quote": True,
        "identity_status": identity.status,
        "reserve_status": reserves.status,
        "canonical_pump_pool": True,
        "pool_owner": None if not isinstance(pool, dict) else pool.get("owner"),
        "fee_config_owner": fee.get("owner"),
        "fee_config_revision": fee.get("revision"),
        "fee_config_discriminator_ok": fee.get("discriminator_ok"),
        "fee_config_data_len": fee.get("data_len"),
        "mint_supply": mint_supply,
        "base_decimals": reserves.base_decimals,
        "quote_decimals": reserves.quote_decimals,
        "base_reserve_raw": int(reserves.base_amount_raw or 0),
        "quote_reserve_raw": int(reserves.quote_amount_raw or 0),
        "virtual_quote_reserves": int(priced.virtual_quote_reserves or 0),
        "protocol_fees": int(priced.protocol_fees or 0),
        "creator_fees": int(priced.creator_fees or 0),
        "effective_quote_reserves": int(priced.effective_quote_reserves or 0),
        "sdk_fee_config": fee.get("sdk_fee_config"),
        "global_config_fields": gc.get("fields") or {},
        "pool_fields": fields,
        "sdk_pin": {
            "ok": sdk_pin.get("ok"),
            "package": sdk_pin.get("package"),
            "pinned_version": sdk_pin.get("pinned_version"),
            "license": sdk_pin.get("license"),
        },
        "executable_quote": False,
    }


def preview_historical_quote(
    *,
    quote_in_wsol: Decimal,
    evidence: dict[str, Any] | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    ledger_path: Path | str | None = None,
    report_path: Path | str | None = None,
    expected_mint: str = GATO_MINT,
) -> dict[str, Any]:
    settings = settings or get_settings()
    size = Decimal(str(quote_in_wsol))
    if size not in ALLOWED_QUOTE_SIZES:
        return _blocked("UNSUPPORTED_QUOTE_SIZE", quote_in_wsol=str(size), allowed=[str(item) for item in ALLOWED_QUOTE_SIZES])
    if expected_mint != GATO_MINT:
        return _blocked("WRONG_POOL", requested_mint=expected_mint)
    loaded = evidence if evidence and evidence.get("status") == "VALID" else None
    if loaded is None:
        raw = load_stage23_historical_evidence(
            ledger_path=ledger_path,
            report_path=report_path,
            expected_mint=expected_mint,
        )
        loaded = validate_stage23_evidence(raw, settings=settings, now=now)
    if loaded.get("status") != "VALID":
        return loaded

    fields = loaded["pool_fields"]
    gc_fields = loaded["global_config_fields"]
    sdk_config = loaded["sdk_fee_config"]
    coin_creator = str(fields.get("coin_creator") or "")
    creator = str(fields.get("creator") or "")
    quote_mint = str(fields.get("quote_mint") or "")
    fees = compute_fees_bps(
        lp_fee_bps=int(gc_fields.get("lp_fee_basis_points") or 0),
        protocol_fee_bps=int(gc_fields.get("protocol_fee_basis_points") or 0),
        creator_fee_bps=int(gc_fields.get("coin_creator_fee_basis_points") or 0),
        fee_config=sdk_config,
        creator=creator,
        base_mint=STAGE23_BASE_MINT,
        base_mint_supply=int(loaded["mint_supply"]),
        base_reserve=int(loaded["base_reserve_raw"]),
        quote_reserve=int(loaded["effective_quote_reserves"]),
        quote_mint=quote_mint,
        is_mayhem_mode=bool(fields.get("is_mayhem_mode")),
        pool_creator_fee_bps=None if fields.get("creator_fee_bps") is UNKNOWN else int(fields.get("creator_fee_bps") or 0),
        creator_fee_configurable=bool(gc_fields.get("creator_fee_configurable")),
    )
    charged_creator = 0 if coin_creator == DEFAULT_PUBKEY else fees.creator_fee_bps
    charged = SdkFees(fees.lp_fee_bps, fees.protocol_fee_bps, charged_creator)
    market_cap = pool_market_cap(
        base_mint_supply=int(loaded["mint_supply"]),
        base_reserve=int(loaded["base_reserve_raw"]),
        quote_reserve=int(loaded["effective_quote_reserves"]),
        is_mayhem_mode=bool(fields.get("is_mayhem_mode")),
    )
    tiers = list(sdk_config.fee_tiers)
    tier_i = fee_tier_index(tiers, market_cap)
    quote_decimals = int(loaded["quote_decimals"] or 9)
    base_decimals = int(loaded["base_decimals"] or 6)
    quote_in = raw_from_ui(size, quote_decimals)
    buy = buy_quote_input(
        quote=quote_in,
        base_reserve=int(loaded["base_reserve_raw"]),
        quote_reserve=int(loaded["quote_reserve_raw"]),
        virtual_quote_reserves=int(loaded["virtual_quote_reserves"]),
        fees=charged,
        coin_creator=coin_creator,
    )
    buckets = int(loaded["protocol_fees"]) + int(loaded["creator_fees"])
    sell = sell_base_input(
        base=buy["base"],
        base_reserve=int(loaded["base_reserve_raw"]) - buy["base"],
        quote_reserve=int(loaded["quote_reserve_raw"]) + buy["internal_quote_without_fees"],
        virtual_quote_reserves=int(loaded["virtual_quote_reserves"]),
        fees=charged,
        coin_creator=coin_creator,
        fee_buckets_total=buckets,
    )
    buy_ui = ui_from_raw(buy["base"], base_decimals)
    sell_ui = ui_from_raw(sell["ui_quote"], quote_decimals)
    mid_eff = Decimal(loaded["effective_quote_reserves"]) / Decimal(loaded["base_reserve_raw"])
    input_amount = int(buy["input_amount_minus_one"])
    amm_exec = Decimal(input_amount) / Decimal(buy["base"]) if buy["base"] else None
    amm_impact = (amm_exec / mid_eff - 1) if amm_exec is not None else None
    rt_factor = (sell_ui / size) if size else None
    rt_loss = (1 - rt_factor) if rt_factor is not None else None
    breakeven = (size / sell_ui - 1) if sell_ui else None
    return {
        "status": STATUS_HISTORICAL,
        "reject_reason": None,
        "executable_quote": False,
        "automatic_recommendation": False,
        "source": SOURCE_STAGE23,
        "sdk_package": SDK_PACKAGE,
        "sdk_version": SDK_VERSION,
        "evidence": EVIDENCE_SDK,
        "slot": loaded["slot"],
        "block_time": loaded["block_time"],
        "slot_observed_at": loaded["slot_observed_at"],
        "snapshot_age_seconds": loaded["snapshot_age_seconds"],
        "freshness_class": loaded["freshness_class"],
        "freshness_warning": (
            "Historical Stage 23 snapshot. Not a current executable market quote."
            + (
                " Capture is older than the paper quote TTL; age is informational only."
                if loaded["freshness_class"] == "STALE_HISTORICAL"
                else ""
            )
        ),
        "not_a_current_market_quote": True,
        "fee_config_revision": loaded["fee_config_revision"],
        "canonical_pump_pool": True,
        "quote_in_wsol": str(size),
        "estimated_base_out_ui": str(buy_ui),
        "estimated_round_trip_quote_ui": str(sell_ui),
        "estimated_round_trip_factor": str(rt_factor) if rt_factor is not None else None,
        "estimated_round_trip_loss": str(rt_loss) if rt_loss is not None else None,
        "applicable_fee_tier": {
            "index": tier_i,
            "market_cap_quote_atoms": market_cap,
            "threshold_lamports": int(tiers[tier_i].market_cap_lamports_threshold),
            "lp_fee_bps": charged.lp_fee_bps,
            "protocol_fee_bps": charged.protocol_fee_bps,
            "creator_fee_bps": charged.creator_fee_bps,
            "global_config_not_used_for_tier": True,
        },
        "fees": {
            "lp_fee_buy_raw": buy["lp_fee"],
            "protocol_fee_buy_raw": buy["protocol_fee"],
            "creator_fee_buy_raw": buy["coin_creator_fee"],
            "lp_fee_buy_ui": str(ui_from_raw(buy["lp_fee"], quote_decimals)),
            "protocol_fee_buy_ui": str(ui_from_raw(buy["protocol_fee"], quote_decimals)),
            "creator_fee_buy_ui": str(ui_from_raw(buy["coin_creator_fee"], quote_decimals)),
            "known_historical_pool_fees": True,
        },
        "price_impact": {
            "amm_price_impact": str(amm_impact) if amm_impact is not None else None,
            "reported_separately_from_fees": True,
            "mid_effective_quote_per_base_raw": str(mid_eff),
        },
        "break_even": {
            "minimum_gross_return_to_cover_modeled_round_trip": str(breakeven) if breakeven is not None else None,
            "covers": [
                "known_historical_pool_fees",
                "modeled_amm_price_impact",
            ],
            "does_not_cover": [
                "unknown_network_fees",
                "unknown_priority_fees",
                "unknown_future_slippage",
            ],
            "modeled_profitability_is_not_guaranteed": True,
            "automatic_buy_or_sell_recommendation": False,
        },
        "unknown_costs": {
            "network_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "future_slippage": UNKNOWN,
        },
        "used_production_simulator": False,
        "used_vault_only_simulator": False,
        "live_solana_rpc": False,
        "buy_sell": False,
        "pool_authority_pda": pump_pool_authority_pda(STAGE23_BASE_MINT),
        "global_config_address": STAGE18_GLOBAL_CONFIG,
        "quote_vault": STAGE18_QUOTE_VAULT,
        "base_vault": STAGE18_BASE_VAULT,
        "pump_fee_program_id": PUMP_FEE_PROGRAM_ID,
    }


def run_stage24_fee_aware_preview(
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    ledger_path: Path | str | None = None,
    report_path: Path | str | None = None,
    workdir: Path | str | None = None,
    quote_sizes: tuple[Decimal, ...] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage24_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    preflight = stage23_preflight()
    sdk_pin = sdk_provenance_integrity()
    loaded = load_stage23_historical_evidence(ledger_path=ledger_path, report_path=report_path)
    validated = validate_stage23_evidence(loaded, settings=settings, now=now)
    rows = []
    sizes = quote_sizes or ALLOWED_QUOTE_SIZES
    if validated.get("status") == "VALID":
        for size in sizes:
            rows.append(
                preview_historical_quote(
                    quote_in_wsol=size,
                    evidence=validated,
                    settings=settings,
                    now=now,
                )
            )
    envelope: dict[str, Any] = {
        "stage": 24,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "stage23_preflight": preflight,
        "sdk_pin": {
            "ok": sdk_pin.get("ok"),
            "pinned_version": sdk_pin.get("pinned_version"),
            "package": sdk_pin.get("package"),
        },
        "evidence": {
            "status": validated.get("status"),
            "reject_reason": validated.get("reject_reason"),
            "slot": validated.get("slot") or loaded.get("slot"),
            "block_time": validated.get("block_time") or loaded.get("block_time"),
            "freshness_class": validated.get("freshness_class"),
            "snapshot_age_seconds": validated.get("snapshot_age_seconds"),
            "fee_config_revision": validated.get("fee_config_revision"),
            "canonical_pump_pool": validated.get("canonical_pump_pool"),
            "mint_supply": validated.get("mint_supply"),
        },
        "previews": rows,
        "executable_quote": False,
        "live_solana_rpc": False,
        "scheduler": False,
        "buy_sell": False,
        "production_writes": False,
        "paper_auto_entry_enabled": settings.paper_auto_entry_enabled,
        "paper_auto_exit_enabled": settings.paper_auto_exit_enabled,
        "paper_fee_bps_unchanged": settings.paper_fee_bps,
        "paper_slippage_bps_unchanged": settings.paper_slippage_bps,
        "used_production_simulator": False,
        "catalog_before": before,
    }
    envelope["catalog_after"] = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope["catalog_unchanged"] = (
        envelope["catalog_before"].get("size_bytes") == envelope["catalog_after"].get("size_bytes")
        and envelope["catalog_before"].get("mtime_epoch") == envelope["catalog_after"].get("mtime_epoch")
    )
    report_file = root / "report.json"
    report_file.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_written"] = True
    envelope["isolated_report_path"] = str(report_file)
    return envelope
