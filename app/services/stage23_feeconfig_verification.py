"""Stage 23 FeeConfig and canonical-pool verification. PAPER_ONLY.

Phase A is offline. Phase B live RPC runs only with the Stage 23 approval phrase
and an explicit allow_network/transport. Max two POSTs. No production writes.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.onchain_observation import compose_onchain_observation
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_amm_reference import raw_from_ui, ui_from_raw
from app.services.pumpswap_fee_config import (
    match_fee_slot_to_snapshot,
    pumpswap_global_config_pda,
)
from app.services.pumpswap_feeconfig_layout import (
    FEE_CONFIG_DISCRIMINATOR,
    FEE_CONFIG_SIZE_POST_EXOTIC,
    FEE_CONFIG_SIZE_POST_STABLE,
    FEE_CONFIG_SIZE_PRE_STABLE,
    PUMP_FEE_PROGRAM_ID,
    SDK_GOLDEN_PUMP_AMM_FEE_CONFIG,
    decode_fee_config,
    inspect_fee_config,
    load_sdk_mainnet_feeconfig_bytes,
    pump_amm_fee_config_pda,
    pump_bonding_fee_config_pda,
)
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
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
    SdkFees,
    buy_quote_input,
    compute_fees_bps,
    pool_market_cap,
    sell_base_input,
)
from app.services.pumpswap_virtual_reserves import UNKNOWN, effective_quote_reserves
from app.services.stage12_pair_probe import read_gato_catalog_readonly
from app.services.stage14_rpc_snapshot import (
    MAX_RETRIES,
    OneShotJsonRpc,
    _calls_from_ledger,
    _hydrate_call,
    _observation_public,
    _parse_accounts,
    _serialize_call,
    safety_preflight,
)
from app.services.stage15_live_rpc import _gato_readonly
from app.services.stage18_live_fees import STAGE18_BASE_VAULT, STAGE18_GLOBAL_CONFIG, STAGE18_QUOTE_VAULT
from app.services.stage19_fee_audit import WSOL_TRADE_SIZES, load_stage18_files
from app.timeutil import as_utc, utc_now

STAGE23_APPROVAL = "CONFIRM_STAGE23_LIVE_FEECONFIG_VERIFICATION"
MAX_RPC_ATTEMPTS = 2
ALLOWED_RPC_HOST = "api.mainnet-beta.solana.com"
STAGE23_POOL = GATO_POOL
STAGE23_BASE_VAULT = STAGE18_BASE_VAULT
STAGE23_QUOTE_VAULT = STAGE18_QUOTE_VAULT
STAGE23_BASE_MINT = GATO_MINT
STAGE23_QUOTE_MINT = WSOL_MINT
STAGE23_GLOBAL_CONFIG = STAGE18_GLOBAL_CONFIG


def isolated_stage23_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage23_offline"


def stage23_addresses(fee_config_pda: str) -> list[str]:
    return [
        STAGE23_POOL,
        STAGE23_BASE_VAULT,
        STAGE23_QUOTE_VAULT,
        STAGE23_BASE_MINT,
        STAGE23_QUOTE_MINT,
        STAGE23_GLOBAL_CONFIG,
        fee_config_pda,
    ]


def stage23_preflight(*, root: Path | None = None) -> dict[str, Any]:
    """Offline FeeConfig PDA, program, decoder, and one-shot account list. No HTTP."""

    pda, bump = pump_amm_fee_config_pda()
    bonding_pda, _ = pump_bonding_fee_config_pda()
    global_pda, _ = pumpswap_global_config_pda()
    addresses = stage23_addresses(pda)
    fixture_ok = False
    fixture_len = None
    fixture_disc_ok = False
    fixture_error = None
    try:
        fixture = load_sdk_mainnet_feeconfig_bytes(root)
        fixture_len = len(fixture)
        decoded = decode_fee_config(fixture)
        fixture_disc_ok = bool(decoded.get("discriminator_ok"))
        fixture_ok = decoded.get("status") == "INSPECTED" and len(decoded.get("fields", {}).get("fee_tiers") or []) == 25
    except Exception as exc:
        fixture_error = str(exc)
        decoded = {"status": "REJECTED"}
    pda_matches_sdk = pda == SDK_GOLDEN_PUMP_AMM_FEE_CONFIG
    wrong_program_rejected = bonding_pda != pda
    one_gma = {
        "encoding": "jsonParsed",
        "commitment": "confirmed",
        "returns_program_accounts_as_base64": True,
        "returns_mints_and_vaults_as_jsonParsed": True,
        "base_mint_supply": "jsonParsed mint.info.supply",
        "base_mint_decimals": "jsonParsed mint.info.decimals",
        "vault_amounts": "jsonParsed tokenAmount.amount",
        "virtual_reserves": "Pool bytes in the same response",
        "fee_config": "FeeConfig bytes in the same response",
    }
    extra_accounts = {
        "sharing_config": "Not an input to computeFeesBps / feesForQuoteMint.",
        "bonding_curve_fee_config": bonding_pda,
        "bonding_curve_fee_config_used_for_pumpswap": False,
    }
    blocked_reasons: list[str] = []
    if not pda_matches_sdk:
        blocked_reasons.append("DERIVED_PDA_MISMATCH_SDK_GOLDEN")
    if not fixture_ok:
        blocked_reasons.append("FEECONFIG_DECODER_FAILED_SDK_FIXTURE")
    if not wrong_program_rejected:
        blocked_reasons.append("BONDING_FEECONFIG_COLLIDES")
    if global_pda != STAGE23_GLOBAL_CONFIG:
        blocked_reasons.append("GLOBAL_CONFIG_PDA_MISMATCH")
    ok = not blocked_reasons
    return {
        "ok": ok,
        "status": "READY" if ok else "PREFLIGHT_BLOCKED",
        "blocked_reasons": blocked_reasons,
        "live_rpc": False,
        "live_http": False,
        "pump_fee_program_id": PUMP_FEE_PROGRAM_ID,
        "fee_config_seeds": ["fee_config", PUMPSWAP_PROGRAM],
        "fee_config_pda": pda,
        "fee_config_bump": bump,
        "sdk_golden_fee_config": SDK_GOLDEN_PUMP_AMM_FEE_CONFIG,
        "pda_matches_sdk_golden": pda_matches_sdk,
        "bonding_curve_fee_config_pda": bonding_pda,
        "global_config_pda": global_pda,
        "discriminator_hex": FEE_CONFIG_DISCRIMINATOR.hex(),
        "sizes": {
            "PRE_STABLE": FEE_CONFIG_SIZE_PRE_STABLE,
            "POST_STABLE": FEE_CONFIG_SIZE_POST_STABLE,
            "POST_EXOTIC": FEE_CONFIG_SIZE_POST_EXOTIC,
        },
        "fixture_bytes": fixture_len,
        "fixture_decoder_ok": fixture_ok,
        "fixture_discriminator_ok": fixture_disc_ok,
        "fixture_error": fixture_error,
        "fixture_revision": decoded.get("revision") if isinstance(decoded, dict) else None,
        "account_list": addresses,
        "account_roles": [
            "pool",
            "base_vault",
            "quote_vault",
            "base_mint",
            "quote_mint",
            "global_config",
            "fee_config",
        ],
        "one_getMultipleAccounts": one_gma,
        "additional_config_accounts_required": False,
        "extra_accounts": extra_accounts,
        "fee_tier_algorithm": "Official SDK 2.1.0 computeFeesBps / feesForQuoteMint / calculateFeeTier",
        "vault_addresses_source": "Tracked GATO pool identity; verified against Pool bytes in the new slot",
        "executable_quote": False,
    }


def _complete(calls: list[dict[str, Any]]) -> bool:
    methods = [str(item.get("method")) for item in calls]
    if any(not item.get("ok") for item in calls):
        return True
    return "getMultipleAccounts" in methods and "getBlockTime" in methods


def _issue(client: OneShotJsonRpc, ledger: IsolatedRequestLedger, rpc_url: str, method: str, params: list[Any], *, kind: str, addresses: list[str] | None = None) -> dict[str, Any]:
    ledger.reserve_attempt(url=rpc_url, preserve_payload=True)
    raw = client.post_once(method, params)
    raw["kind"] = kind
    raw["addresses"] = addresses
    prior = _calls_from_ledger(ledger.load())
    ledger.record_response(
        {
            "ok": raw["ok"],
            "error": raw["error"],
            "http_status": raw["http_status"],
            "payload": {"kind": "stage23_rpc", "calls": prior + [_serialize_call(raw)]},
            "retrieved_at": raw["retrieved_at"],
        }
    )
    return _hydrate_call(_serialize_call(raw))


def _sdk_round_trip(
    *,
    base_raw: int,
    quote_raw: int,
    virtual: int,
    buckets: int,
    quote_in: int,
    fees: SdkFees,
    coin_creator: str,
    base_decimals: int,
    quote_decimals: int,
) -> dict[str, Any]:
    buy = buy_quote_input(
        quote=quote_in,
        base_reserve=base_raw,
        quote_reserve=quote_raw,
        virtual_quote_reserves=virtual,
        fees=fees,
        coin_creator=coin_creator,
    )
    sell = sell_base_input(
        base=buy["base"],
        base_reserve=base_raw - buy["base"],
        quote_reserve=quote_raw + buy["internal_quote_without_fees"],
        virtual_quote_reserves=virtual,
        fees=fees,
        coin_creator=coin_creator,
        fee_buckets_total=buckets,
    )
    return {
        "buy_base_ui": str(ui_from_raw(buy["base"], base_decimals)),
        "sell_quote_ui": str(ui_from_raw(sell["ui_quote"], quote_decimals)),
        "buy_base_raw": buy["base"],
        "sell_quote_raw": sell["ui_quote"],
        "internal_quote_without_fees": buy["internal_quote_without_fees"],
        "lp_fee_buy": buy["lp_fee"],
        "protocol_fee_buy": buy["protocol_fee"],
        "creator_fee_buy": buy["coin_creator_fee"],
        "executable_quote": False,
        "status": "ESTIMATED",
        "network_fee": UNKNOWN,
        "priority_fee": UNKNOWN,
        "evidence": EVIDENCE_SDK,
    }


def historical_comparison(stage23_rows: list[dict[str, Any]] | None, stage23_slot: int | None) -> dict[str, Any]:
    stage18_sims = []
    stage18_slot = None
    try:
        _record, report18, _, _ = load_stage18_files()
        stage18_sims = ((report18.get("snapshot") or {}).get("wsol_simulations")) or []
        stage18_slot = (report18.get("snapshot") or {}).get("snapshot_slot")
    except Exception as exc:
        return {"status": "BLOCKED", "reason": f"stage18_unreadable:{exc}", "executable_quote": False}
    stage22_rows = []
    try:
        stage22 = json.loads((Path(__file__).resolve().parents[2] / "data" / "stage22_offline" / "report.json").read_text(encoding="utf-8"))
        stage22_rows = ((stage22.get("historical_simulation") or {}).get("rows")) or []
        stage22_slot = stage18_slot
    except Exception:
        stage22_rows = []
        stage22_slot = stage18_slot
    rows = []
    for size in WSOL_TRADE_SIZES:
        mha = next((item for item in stage18_sims if item.get("quote_in_wsol") == str(size)), None)
        s22 = next((item for item in stage22_rows if item.get("quote_in_wsol") == str(size)), None)
        s23 = next((item for item in (stage23_rows or []) if item.get("quote_in_wsol") == str(size)), None)
        rows.append(
            {
                "quote_in_wsol": str(size),
                "stage18_mha": {
                    "slot": stage18_slot,
                    "evidence": "Stage 18 MHA simulation",
                    "buy_base_ui": None if mha is None else mha.get("buy_base_ui"),
                    "sell_quote_ui": None if mha is None else mha.get("sell_quote_ui"),
                },
                "stage22_sdk_globalconfig_fallback": {
                    "slot": stage22_slot,
                    "evidence": "Stage 22 SDK GlobalConfig fallback on Stage 18 bytes",
                    "buy_base_ui": None if s22 is None else s22.get("sdk_buy_base_ui"),
                    "sell_quote_ui": None if s22 is None else s22.get("sdk_sell_quote_ui"),
                    "note": "Not a reconstruction of a live FeeConfig schedule.",
                },
                "stage23_sdk_feeconfig": {
                    "slot": stage23_slot,
                    "evidence": "Stage 23 SDK FeeConfig at the new snapshot slot" if s23 else "BLOCKED",
                    "buy_base_ui": None if s23 is None else s23.get("buy_base_ui"),
                    "sell_quote_ui": None if s23 is None else s23.get("sell_quote_ui"),
                    "status": None if s23 is None else s23.get("status"),
                },
                "new_snapshot_is_not_stage18_reconstruction": True,
                "executable_quote": False,
            }
        )
    return {
        "status": "COMPARED" if stage23_rows else "STAGE23_SIM_BLOCKED",
        "rows": rows,
        "executable_quote": False,
    }


def run_stage23_snapshot(
    *,
    approval: str,
    ledger_path: Path | str | None,
    settings: Settings | None = None,
    transport=None,
    allow_network: bool = False,
    now: datetime | None = None,
    report_hook: Callable[[dict[str, Any]], None] | None = None,
    preflight: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    preflight = preflight or stage23_preflight()
    safety = safety_preflight(settings)
    pda = preflight["fee_config_pda"]
    addresses = list(preflight["account_list"])
    report: dict[str, Any] = {
        "preflight": preflight,
        "safety_preflight": safety,
        "http_attempts": 0,
        "max_rpc_attempts": MAX_RPC_ATTEMPTS,
        "retries": MAX_RETRIES,
        "rpc_methods": [],
        "addresses": addresses,
        "fee_config_pda": pda,
        "live_solana_rpc": False,
        "buy_sell": False,
        "paper_quote_created": False,
        "executable_quote": False,
        "scheduler": False,
        "rpc_authorization": "NOT_APPROVED",
    }
    if preflight.get("status") != "READY":
        report["aborted"] = "PREFLIGHT_BLOCKED"
        report["rpc_authorization"] = "NOT_ATTEMPTED"
        return report
    if approval != STAGE23_APPROVAL:
        report["aborted"] = "APPROVAL_REQUIRED"
        report["rpc_authorization"] = "NOT_APPROVED"
        return report
    if not safety.get("ok"):
        report["aborted"] = "SAFETY_PREFLIGHT"
        return report
    rpc_url = str(settings.solana_rpc_url)
    host = (urlparse(rpc_url).hostname or "").lower()
    report["rpc_host"] = host
    report["rpc_url"] = rpc_url
    live = bool(allow_network and transport is None)
    report["live_solana_rpc"] = live
    if live:
        if host != ALLOWED_RPC_HOST or urlparse(rpc_url).scheme not in {"https", "http"}:
            report["aborted"] = "HOST_NOT_ALLOWED"
            report["rpc_authorization"] = "HOST_NOT_ALLOWED"
            return report
        report["rpc_authorization"] = "APPROVED_TWO_POST"
    else:
        report["rpc_authorization"] = "APPROVED_MOCKED" if transport is not None else "NOT_APPROVED"
        if transport is None:
            report["aborted"] = "NETWORK_NOT_ENABLED"
            return report

    ledger = IsolatedRequestLedger(Path(ledger_path), max_attempts=MAX_RPC_ATTEMPTS)
    try:
        record = ledger.load()
    except LedgerError as exc:
        report["aborted"] = exc.code
        report["http_attempts"] = None
        report["ledger_error"] = exc.message
        return report

    calls = [_hydrate_call(item) for item in _calls_from_ledger(record)]
    report["http_attempts"] = int(record["attempt_count"])
    issued = False
    if not _complete(calls):
        try:
            with OneShotJsonRpc(
                url=rpc_url,
                timeout_seconds=float(settings.solana_rpc_timeout_seconds),
                transport=transport,
            ) as client:
                if not any(item.get("kind") == "snapshot" for item in calls):
                    raw = _issue(
                        client,
                        ledger,
                        rpc_url,
                        "getMultipleAccounts",
                        [list(addresses), {"encoding": "jsonParsed", "commitment": "confirmed"}],
                        kind="snapshot",
                        addresses=list(addresses),
                    )
                    issued = True
                    calls.append(raw)
                    if not raw.get("ok"):
                        report["http_attempts"] = int(ledger.load()["attempt_count"])
                        report["rpc_methods"] = [str(item.get("method")) for item in calls]
                        report["provider_request_issued"] = issued
                        report["rpc_error"] = raw.get("error")
                        report["reject_reason"] = raw.get("error")
                        return report
                snap = next(item for item in calls if item.get("kind") == "snapshot")
                slot, _accounts, _ = _parse_accounts(snap.get("rpc_result"))
                if slot is None:
                    report["http_attempts"] = int(ledger.load()["attempt_count"])
                    report["rpc_methods"] = [str(item.get("method")) for item in calls]
                    report["provider_request_issued"] = issued
                    report["reject_reason"] = "MISSING_CONTEXT_SLOT"
                    report["freshness_reject"] = "MISSING_BLOCK_TIME"
                    return report
                if not any(item.get("kind") == "block_time" for item in calls):
                    raw = _issue(client, ledger, rpc_url, "getBlockTime", [int(slot)], kind="block_time")
                    issued = True
                    calls.append(raw)
        except LedgerError as exc:
            report["aborted"] = exc.code
            report["http_attempts"] = int(ledger.load()["attempt_count"])
            report["ledger_error"] = exc.message
            return report

    report["http_attempts"] = int(ledger.load()["attempt_count"])
    report["rpc_methods"] = [str(item.get("method")) for item in calls]
    report["provider_request_issued"] = issued
    report["recovered_from_ledger"] = (not issued) and bool(calls)
    if report_hook is not None:
        report_hook(report)
    return _finalize_stage23(report, calls=calls, settings=settings, now=now, pda=pda)


def _finalize_stage23(
    report: dict[str, Any],
    *,
    calls: list[dict[str, Any]],
    settings: Settings,
    now: datetime | None,
    pda: str,
) -> dict[str, Any]:
    evaluate_at = as_utc(now) or utc_now()
    failed = next((item for item in calls if not item.get("ok")), None)
    if failed is not None:
        report["rpc_error"] = failed.get("error")
        report["reject_reason"] = failed.get("error")
        report["historical_comparison"] = historical_comparison(None, None)
        return report
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    time_call = next((item for item in calls if item.get("kind") == "block_time"), None)
    if snap is None:
        report["reject_reason"] = "MISSING_ACCOUNT"
        report["historical_comparison"] = historical_comparison(None, None)
        return report
    slot, accounts, _ = _parse_accounts(snap.get("rpc_result"))
    while len(accounts) < 7:
        accounts.append(None)
    retrieved = snap.get("retrieved_at")
    if isinstance(retrieved, str):
        try:
            retrieved = datetime.fromisoformat(retrieved)
        except ValueError:
            retrieved = evaluate_at
    retrieved = as_utc(retrieved) or evaluate_at
    block_time = None
    if time_call is not None and time_call.get("ok"):
        raw_time = time_call.get("rpc_result")
        if raw_time is not None:
            try:
                block_time = int(raw_time)
            except (TypeError, ValueError):
                block_time = None
    report["snapshot_slot"] = slot
    report["context_slot"] = slot
    report["accounts_share_one_http_envelope"] = True
    report["block_time"] = block_time
    report["retrieved_at"] = retrieved.isoformat()
    observed, age, freshness_reason, basis = evaluate_slot_observation_age(
        block_time=block_time, now=evaluate_at, settings=settings
    )
    report["slot_observed_at"] = observed.isoformat() if observed else None
    report["observation_age_seconds"] = age
    report["freshness_basis"] = basis
    report["freshness_reject"] = freshness_reason
    report["freshness_class"] = "FRESH" if freshness_reason is None and observed is not None else (freshness_reason or "TIMESTAMP_UNPROVEN")

    pool, base_vault, quote_vault, base_mint, quote_mint, global_cfg, fee_cfg = accounts[:7]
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
        now=evaluate_at,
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
        now=evaluate_at,
        settings=settings,
        retrieved_at=retrieved,
    )
    if identity.base_vault_address != STAGE23_BASE_VAULT or identity.quote_vault_address != STAGE23_QUOTE_VAULT:
        identity.status = "REJECTED"
        identity.reject_reason = identity.reject_reason or "INCONSISTENT_ACCOUNT_SET"
        reserves.status = "REJECTED"
        reserves.reject_reason = reserves.reject_reason or "INCONSISTENT_ACCOUNT_SET"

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

    report["pool"] = {
        "owner": None if not isinstance(pool, dict) else pool.get("owner"),
        "decode": pool_decoded,
        "canonical_pump_pool": pool_decoded.get("canonical_pump_pool"),
        "pool_authority_pda": pump_pool_authority_pda(STAGE23_BASE_MINT),
    }
    report["global_config"] = {
        "address": STAGE23_GLOBAL_CONFIG,
        "status": gc.get("status"),
        "reject_reason": gc.get("reject_reason"),
        "lp_fee_basis_points": (gc.get("fields") or {}).get("lp_fee_basis_points"),
        "protocol_fee_basis_points": (gc.get("fields") or {}).get("protocol_fee_basis_points"),
        "coin_creator_fee_basis_points": (gc.get("fields") or {}).get("coin_creator_fee_basis_points"),
        "creator_fee_configurable": (gc.get("fields") or {}).get("creator_fee_configurable"),
        "not_substituted_from_stage18": True,
    }
    report["fee_config"] = {
        "address": pda,
        "program_id": PUMP_FEE_PROGRAM_ID,
        "status": fee.get("status"),
        "reject_reason": fee.get("reject_reason"),
        "owner": fee.get("owner"),
        "data_len": fee.get("data_len"),
        "revision": fee.get("revision"),
        "discriminator_ok": fee.get("discriminator_ok"),
        "flat_fees": fee.get("fields", {}).get("flat_fees"),
        "fee_tier_count": len(fee.get("fields", {}).get("fee_tiers") or []),
        "stable_tier_count": len(fee.get("fields", {}).get("stable_fee_tiers") or []),
        "exotic_unset": fee.get("fields", {}).get("exotic_unset"),
    }
    report["base_mint_supply"] = mint_supply
    report["base_mint_supply_reject"] = mint_supply_reason
    report["fee_slot_match"] = match_fee_slot_to_snapshot(snapshot_slot=slot, fee_slot=slot)
    observation = compose_onchain_observation(
        identity=identity,
        reserves=reserves,
        expected_mint=STAGE23_BASE_MINT,
        expected_pool=STAGE23_POOL,
        settings=settings,
        now=evaluate_at,
        identity_certificate_ref="stage23_seven_account_snapshot",
    )
    observation.executable_quote = False
    report["identity_status"] = identity.status
    report["identity_reject"] = identity.reject_reason
    report["reserve_status"] = reserves.status
    report["reserve_reject"] = reserves.reject_reason
    report["observation"] = _observation_public(observation)

    fields = pool_decoded.get("fields") or {}
    virtual = fields.get("virtual_quote_reserves")
    protocol_fees = fields.get("protocol_fees")
    creator_fees = fields.get("creator_fees")
    coin_creator = fields.get("coin_creator")
    creator = fields.get("creator")
    quote_mint = fields.get("quote_mint")
    is_mayhem = fields.get("is_mayhem_mode")
    pool_creator_fee_bps = fields.get("creator_fee_bps")
    sdk_config = fee.get("sdk_fee_config")
    priced = None
    if observation.quote_reserve_raw is not None and virtual is not UNKNOWN and protocol_fees is not UNKNOWN:
        priced = effective_quote_reserves(
            quote_vault_balance=int(observation.quote_reserve_raw),
            virtual_quote_reserves=virtual,
            protocol_fees=protocol_fees,
            creator_fees=creator_fees,
        )
    report["virtual_reserves"] = None if priced is None else {
        "status": priced.status,
        "effective_quote_reserves": priced.effective_quote_reserves,
        "real_quote_liquidity": priced.real_quote_liquidity,
        "virtual_quote_reserves": priced.virtual_quote_reserves,
        "protocol_fees": priced.protocol_fees,
        "creator_fees": priced.creator_fees,
    }

    sim_rows = []
    applicable = None
    required_ok = (
        observation.verification_status == "VERIFIED"
        and fee.get("status") == "INSPECTED"
        and sdk_config is not None
        and mint_supply is not None
        and priced is not None
        and priced.status == "OK"
        and gc.get("status") == "INSPECTED"
        and isinstance(creator, str)
        and isinstance(coin_creator, str)
        and isinstance(quote_mint, str)
        and priced.effective_quote_reserves is not None
    )
    if required_ok:
        fees = compute_fees_bps(
            lp_fee_bps=int((gc.get("fields") or {}).get("lp_fee_basis_points") or 0),
            protocol_fee_bps=int((gc.get("fields") or {}).get("protocol_fee_basis_points") or 0),
            creator_fee_bps=int((gc.get("fields") or {}).get("coin_creator_fee_basis_points") or 0),
            fee_config=sdk_config,
            creator=str(creator),
            base_mint=STAGE23_BASE_MINT,
            base_mint_supply=int(mint_supply),
            base_reserve=int(observation.base_reserve_raw or 0),
            quote_reserve=int(priced.effective_quote_reserves),
            quote_mint=str(quote_mint),
            is_mayhem_mode=bool(is_mayhem),
            pool_creator_fee_bps=None if pool_creator_fee_bps is UNKNOWN else int(pool_creator_fee_bps or 0),
            creator_fee_configurable=bool((gc.get("fields") or {}).get("creator_fee_configurable")),
        )
        market_cap = pool_market_cap(
            base_mint_supply=int(mint_supply),
            base_reserve=int(observation.base_reserve_raw or 0),
            quote_reserve=int(priced.effective_quote_reserves),
            is_mayhem_mode=bool(is_mayhem),
        )
        applicable = {
            "lp_fee_bps": fees.lp_fee_bps,
            "protocol_fee_bps": fees.protocol_fee_bps,
            "creator_fee_bps": fees.creator_fee_bps,
            "creator_fee_charged_bps": 0 if coin_creator == DEFAULT_PUBKEY else fees.creator_fee_bps,
            "canonical": pool_decoded.get("canonical_pump_pool"),
            "market_cap_quote_atoms": market_cap,
            "quote_mint": quote_mint,
            "coin_creator": coin_creator,
            "evidence": EVIDENCE_SDK,
            "slot": slot,
            "stage18_fees_not_used": True,
        }
        charged = SdkFees(fees.lp_fee_bps, fees.protocol_fee_bps, applicable["creator_fee_charged_bps"])
        buckets = int(priced.protocol_fees or 0) + int(priced.creator_fees or 0)
        for size in WSOL_TRADE_SIZES:
            quote_in = raw_from_ui(size, int(observation.quote_decimals or 9))
            row = _sdk_round_trip(
                base_raw=int(observation.base_reserve_raw or 0),
                quote_raw=int(observation.quote_reserve_raw or 0),
                virtual=int(priced.virtual_quote_reserves or 0),
                buckets=buckets,
                quote_in=quote_in,
                fees=charged,
                coin_creator=str(coin_creator),
                base_decimals=int(observation.base_decimals or 6),
                quote_decimals=int(observation.quote_decimals or 9),
            )
            buy_mid_before = Decimal(observation.quote_reserve_raw) / Decimal(observation.base_reserve_raw) if observation.base_reserve_raw else None
            row["quote_in_wsol"] = str(size)
            row["price_impact_reported_separately"] = True
            row["mid_before"] = str(buy_mid_before) if buy_mid_before is not None else None
            sim_rows.append(row)
        report["verification_status"] = "VERIFIED"
    else:
        report["verification_status"] = "REJECTED"
        report["reject_reason"] = (
            mint_supply_reason
            or fee.get("reject_reason")
            or gc.get("reject_reason")
            or pool_decoded.get("reject_reason")
            or identity.reject_reason
            or reserves.reject_reason
            or (None if priced is None else priced.reject_reason)
            or freshness_reason
        )
    report["applicable_fee_tier"] = applicable
    report["wsol_simulations"] = sim_rows
    report["historical_comparison"] = historical_comparison(sim_rows or None, slot if sim_rows else None)
    report["executable_quote"] = False
    report["paper_fee_bps_unchanged"] = settings.paper_fee_bps
    report["paper_slippage_bps_unchanged"] = settings.paper_slippage_bps
    report["stage18_fees_not_substituted"] = True
    return report


def run_stage23_feeconfig_verification(
    *,
    approval: str = "",
    settings: Settings | None = None,
    allow_network: bool = False,
    transport=None,
    workdir: Path | str | None = None,
    now: datetime | None = None,
    report_hook: Callable[[dict[str, Any]], None] | None = None,
    ledger_path: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    root = Path(workdir) if workdir is not None else isolated_stage23_dir()
    root.mkdir(parents=True, exist_ok=True)
    path = Path(ledger_path) if ledger_path is not None else root / "rpc_ledger.json"
    report_path = root / "report.json"
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    preflight = stage23_preflight()
    envelope: dict[str, Any] = {
        "stage": 23,
        "approval_phrase": STAGE23_APPROVAL,
        "catalog_before": before,
        "ledger_path": str(path.resolve()),
        "fastapi_lifespan_started": False,
        "market_http": False,
        "scheduler": False,
        "buy_sell": False,
        "production_writes": False,
        "executable_quote": False,
        "preflight": preflight,
    }
    snapshot = run_stage23_snapshot(
        approval=approval,
        ledger_path=path,
        settings=settings,
        transport=transport,
        allow_network=allow_network,
        now=now,
        report_hook=report_hook,
        preflight=preflight,
    )
    if snapshot.get("aborted") in {"APPROVAL_REQUIRED", "NETWORK_NOT_ENABLED", "PREFLIGHT_BLOCKED"}:
        snapshot["historical_comparison"] = historical_comparison(None, None)
    envelope["snapshot"] = snapshot
    envelope["rpc_authorization"] = snapshot.get("rpc_authorization")
    envelope["http_attempts"] = snapshot.get("http_attempts")
    envelope["aborted"] = snapshot.get("aborted")
    try:
        envelope["gato_readonly"] = _gato_readonly()
        envelope["gato_catalog"] = read_gato_catalog_readonly()
    except Exception as exc:
        envelope["gato_readonly"] = {"error": str(exc), "production_writes": False}
    envelope["catalog_after"] = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope["catalog_unchanged"] = (
        envelope["catalog_before"].get("size_bytes") == envelope["catalog_after"].get("size_bytes")
        and envelope["catalog_before"].get("mtime_epoch") == envelope["catalog_after"].get("mtime_epoch")
    )
    envelope["paper_fee_bps_unchanged"] = settings.paper_fee_bps
    envelope["paper_slippage_bps_unchanged"] = settings.paper_slippage_bps
    envelope["paper_auto_entry_enabled"] = settings.paper_auto_entry_enabled
    envelope["paper_auto_exit_enabled"] = settings.paper_auto_exit_enabled
    report_path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_written"] = True
    return envelope
