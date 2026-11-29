"""Stage 18 live PumpSwap GlobalConfig + pool snapshot. PAPER_ONLY. Max two RPC POSTs."""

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
from app.services.pumpswap_fee_config import (
    CROSS_SLOT_FEE_EVIDENCE,
    GLOBAL_CONFIG_DISCRIMINATOR,
    MIN_GLOBAL_CONFIG_BYTES,
    UNSUPPORTED_CONFIG_LAYOUT,
    inspect_pumpswap_global_config,
    match_fee_slot_to_snapshot,
    pumpswap_global_config_pda,
)
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
    assemble_onchain_liquidity,
    evaluate_slot_observation_age,
)
from app.services.pumpswap_pair_identity import CHAIN_SOLANA, assemble_pair_identity
from app.services.pumpswap_pool_layout import pool_account_bytes as pool_bytes
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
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
from app.timeutil import as_utc, utc_now

STAGE18_APPROVAL = "CONFIRM_STAGE18_LIVE_PUMPSWAP_FEE_VERIFICATION"
MAX_RPC_ATTEMPTS = 2
WSOL_TRADE_SIZES = (Decimal("0.01"), Decimal("0.05"), Decimal("0.10"), Decimal("0.25"))
STAGE18_POOL = GATO_POOL
STAGE18_BASE_VAULT = "GH91CTk66aLp2eqcjMUFBmYCQzBonGSpFFoqbt7ZJVbv"
STAGE18_QUOTE_VAULT = "3pcj98B9o7gWRKQs1bwnMYr2Cc3mnRhC4mFpEJMKweud"
STAGE18_BASE_MINT = GATO_MINT
STAGE18_QUOTE_MINT = WSOL_MINT
STAGE18_GLOBAL_CONFIG = "ADyA8hdefvWN2dbGGWFotbzWxrAvLW83WG6QCVXvJKqw"
STAGE18_ADDRESSES = [
    STAGE18_POOL,
    STAGE18_BASE_VAULT,
    STAGE18_QUOTE_VAULT,
    STAGE18_BASE_MINT,
    STAGE18_QUOTE_MINT,
    STAGE18_GLOBAL_CONFIG,
]


def isolated_stage18_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage18_live"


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
            "payload": {"kind": "stage18_rpc", "calls": prior + [_serialize_call(raw)]},
            "retrieved_at": raw["retrieved_at"],
        }
    )
    return _hydrate_call(_serialize_call(raw))


def run_stage18_fee_snapshot(
    *,
    approval: str,
    ledger_path: Path | str | None,
    settings: Settings | None = None,
    transport=None,
    allow_network: bool = False,
    now: datetime | None = None,
    report_hook: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    preflight = safety_preflight(settings)
    pda, _bump = pumpswap_global_config_pda()
    report: dict[str, Any] = {
        "preflight": preflight,
        "http_attempts": 0,
        "max_rpc_attempts": MAX_RPC_ATTEMPTS,
        "retries": MAX_RETRIES,
        "rpc_methods": [],
        "addresses": list(STAGE18_ADDRESSES),
        "expected_global_config_pda": pda,
        "live_solana_rpc": False,
        "production_writes": False,
        "buy_sell": False,
        "paper_quote_created": False,
        "executable_quote": False,
        "scheduler": False,
        "security_scan": False,
        "provider_request_issued": False,
        "recovered_from_ledger": False,
    }
    if approval != STAGE18_APPROVAL:
        report["aborted"] = "APPROVAL_REQUIRED"
        return report
    if pda != STAGE18_GLOBAL_CONFIG:
        report["aborted"] = "GLOBAL_CONFIG_PDA_MISMATCH"
        return report
    if allow_network and transport is not None:
        report["aborted"] = "LIVE_RPC_MIXED_TRANSPORT"
        return report
    if not allow_network and transport is None:
        report["aborted"] = "TRANSPORT_REQUIRED"
        return report
    if not preflight["ok"]:
        report["aborted"] = "PREFLIGHT_FAILED"
        return report
    if ledger_path is None:
        report["aborted"] = "LEDGER_REQUIRED"
        return report

    rpc_url = settings.solana_rpc_url
    host = (urlparse(rpc_url).hostname or "").lower()
    report["rpc_host"] = host
    report["rpc_url"] = rpc_url
    report["live_solana_rpc"] = bool(allow_network and transport is None)
    if allow_network and transport is None:
        if urlparse(rpc_url).scheme not in {"https", "http"} or not host:
            report["aborted"] = "HOST_NOT_ALLOWED"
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
                        [list(STAGE18_ADDRESSES), {"encoding": "jsonParsed", "commitment": "confirmed"}],
                        kind="snapshot",
                        addresses=list(STAGE18_ADDRESSES),
                    )
                    issued = True
                    calls.append(raw)
                    if not raw.get("ok"):
                        report["http_attempts"] = int(ledger.load()["attempt_count"])
                        report["rpc_methods"] = [str(item.get("method")) for item in calls]
                        report["provider_request_issued"] = issued
                        report["rpc_error"] = raw.get("error")
                        report["reject_reason"] = raw.get("error")
                        report["executable_quote"] = False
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
    return _finalize_stage18(report, calls=calls, settings=settings, now=now)


def _finalize_stage18(
    report: dict[str, Any],
    *,
    calls: list[dict[str, Any]],
    settings: Settings,
    now: datetime | None,
) -> dict[str, Any]:
    evaluate_at = as_utc(now) or utc_now()
    failed = next((item for item in calls if not item.get("ok")), None)
    if failed is not None:
        report["rpc_error"] = failed.get("error")
        report["reject_reason"] = failed.get("error")
        report["executable_quote"] = False
        return report
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    time_call = next((item for item in calls if item.get("kind") == "block_time"), None)
    if snap is None:
        report["reject_reason"] = "MISSING_ACCOUNT"
        return report
    slot, accounts, _ = _parse_accounts(snap.get("rpc_result"))
    while len(accounts) < 6:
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

    pool, base_vault, quote_vault, base_mint, quote_mint, global_cfg = accounts[:6]
    identity = assemble_pair_identity(
        pool_address=STAGE18_POOL,
        expected_base_mint=STAGE18_BASE_MINT,
        expected_quote_mint=STAGE18_QUOTE_MINT,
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
        pool_address=STAGE18_POOL,
        expected_base_mint=STAGE18_BASE_MINT,
        expected_quote_mint=STAGE18_QUOTE_MINT,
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
    if identity.base_vault_address != STAGE18_BASE_VAULT or identity.quote_vault_address != STAGE18_QUOTE_VAULT:
        identity.status = "REJECTED"
        identity.reject_reason = identity.reject_reason or "INCONSISTENT_ACCOUNT_SET"
        reserves.status = "REJECTED"
        reserves.reject_reason = reserves.reject_reason or "INCONSISTENT_ACCOUNT_SET"

    config = inspect_pumpswap_global_config(
        global_cfg,
        context_slot=slot,
        expected_address=STAGE18_GLOBAL_CONFIG,
    )
    if config.reject_reason == "UNSUPPORTED_POOL_VERSION":
        config.reject_reason = UNSUPPORTED_CONFIG_LAYOUT
        config.status = "REJECTED"
    raw_cfg = pool_bytes(global_cfg) if global_cfg is not None else None
    report["global_config"] = {
        "address": STAGE18_GLOBAL_CONFIG,
        "owner": str(global_cfg.get("owner") or "") if isinstance(global_cfg, dict) else None,
        "data_len": config.data_len,
        "space": (global_cfg.get("space") if isinstance(global_cfg, dict) else None),
        "discriminator_hex": GLOBAL_CONFIG_DISCRIMINATOR.hex(),
        "discriminator_ok": bool(raw_cfg and raw_cfg[:8] == GLOBAL_CONFIG_DISCRIMINATOR),
        "min_bytes": MIN_GLOBAL_CONFIG_BYTES,
        "status": config.status,
        "reject_reason": config.reject_reason,
        "lp_fee_basis_points": config.lp_fee_basis_points,
        "protocol_fee_basis_points": config.protocol_fee_basis_points,
        "coin_creator_fee_basis_points": config.coin_creator_fee_basis_points,
        "disable_flags": config.disable_flags,
        "protocol_fee_recipients": config.protocol_fee_recipients,
        "extra_undocumented_bytes": config.extra_undocumented_bytes,
        "raw_base64": (global_cfg.get("data")[0] if isinstance(global_cfg, dict) and isinstance(global_cfg.get("data"), list) and global_cfg.get("data") else None),
        "layout_status": config.layout_status,
    }
    slot_mismatch = match_fee_slot_to_snapshot(snapshot_slot=slot, fee_slot=slot)
    report["fee_slot_match"] = slot_mismatch
    observation = compose_onchain_observation(
        identity=identity,
        reserves=reserves,
        expected_mint=STAGE18_BASE_MINT,
        expected_pool=STAGE18_POOL,
        settings=settings,
        now=evaluate_at,
        identity_certificate_ref="stage18_six_account_snapshot",
    )
    observation.executable_quote = False
    report["identity_status"] = identity.status
    report["identity_reject"] = identity.reject_reason
    report["reserve_status"] = reserves.status
    report["reserve_reject"] = reserves.reject_reason
    report["observation"] = _observation_public(observation)
    report["verification_status"] = observation.verification_status
    config_ok = config.status == "INSPECTED" and config.reject_reason is None
    pool_ok = observation.verification_status == "VERIFIED"
    sim_rows = []
    if config_ok and pool_ok:
        lp = config.lp_fee_basis_points
        protocol = config.protocol_fee_basis_points
        creator = config.coin_creator_fee_basis_points
        model_ok = lp == DOCUMENTED_LP_FEE_BPS and protocol == DOCUMENTED_PROTOCOL_FEE_BPS
        report["swap_model_supports_fees"] = model_ok
        report["on_chain_fees"] = {"lp_bps": lp, "protocol_bps": protocol, "creator_bps": creator}
        for size in WSOL_TRADE_SIZES:
            sim = simulate_pumpswap_round_trip(
                observation,
                quote_in_ui=size,
                settings=settings,
                now=evaluate_at,
                lp_fee_bps=lp,
                protocol_fee_bps=protocol,
                creator_fee_bps=creator,
                virtual_quote_reserves=None,
            )
            sim_rows.append(
                {
                    "quote_in_wsol": str(size),
                    "status": sim.status,
                    "reject_reason": sim.reject_reason,
                    "buy_base_ui": str(sim.buy_base_ui) if sim.buy_base_ui is not None else None,
                    "sell_quote_ui": str(sim.sell_quote_ui) if sim.sell_quote_ui is not None else None,
                    "price_impact": sim.price_impact,
                    "pool_trading_fees": sim.pool_trading_fees,
                    "network_fee": sim.network_fee,
                    "priority_fee": sim.priority_fee,
                    "executable_quote": False,
                }
            )
    else:
        report["swap_model_supports_fees"] = False
        report["on_chain_fees"] = None
        report["reject_reason"] = (
            config.reject_reason
            or (observation.reject_reasons[0] if observation.reject_reasons else None)
            or identity.reject_reason
            or reserves.reject_reason
            or freshness_reason
        )
    report["wsol_simulations"] = sim_rows
    report["executable_quote"] = False
    report["paper_fee_bps_unchanged"] = settings.paper_fee_bps
    report["paper_slippage_bps_unchanged"] = settings.paper_slippage_bps
    return report


def run_stage18_live_fees(
    *,
    approval: str,
    settings: Settings | None = None,
    allow_network: bool = False,
    transport=None,
    workdir: Path | str | None = None,
    now: datetime | None = None,
    report_hook: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    root = Path(workdir) if workdir is not None else isolated_stage18_dir()
    root.mkdir(parents=True, exist_ok=True)
    ledger_path = root / "rpc_ledger.json"
    report_path = root / "report.json"
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope: dict[str, Any] = {
        "stage": 18,
        "approval_phrase": STAGE18_APPROVAL,
        "catalog_before": before,
        "ledger_path": str(ledger_path.resolve()),
        "fastapi_lifespan_started": False,
        "market_http": False,
    }
    snapshot = run_stage18_fee_snapshot(
        approval=approval,
        ledger_path=ledger_path,
        settings=settings,
        transport=transport,
        allow_network=allow_network,
        now=now,
        report_hook=report_hook,
    )
    envelope["snapshot"] = snapshot
    envelope["aborted"] = snapshot.get("aborted")
    try:
        envelope["gato_readonly"] = _gato_readonly()
    except Exception as exc:
        envelope["gato_readonly"] = {"error": str(exc), "token_lookup_column": "token_address", "production_writes": False}
    envelope["catalog_after"] = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope["catalog_unchanged"] = (
        envelope["catalog_before"].get("size_bytes") == envelope["catalog_after"].get("size_bytes")
        and envelope["catalog_before"].get("mtime_epoch") == envelope["catalog_after"].get("mtime_epoch")
    )
    envelope["executable_quote"] = False
    envelope["buy_sell"] = False
    envelope["production_writes"] = False
    report_path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_written"] = True
    return envelope
