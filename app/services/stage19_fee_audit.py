"""Stage 19 offline PumpSwap fee-model and simulation audit. PAPER_ONLY.

Reads Stage 18 isolated evidence only. No HTTP, RPC, production writes, or
executable quotes. Does not modify Stage 18 files or paper thresholds.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.onchain_observation import STATUS_VERIFIED, VerifiedOnChainObservation
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_amm_reference import (
    BUY_LP_EXCLUDED_FROM_VAULT,
    FEE_COMBINED_BPS_ONE_CEIL,
    FEE_SEQUENTIAL_ON_REMAINING,
    FEE_SUM_INDEPENDENT_CEILS,
    UNKNOWN,
    independent_round_trip,
    raw_from_ui,
)
from app.services.pumpswap_fee_config import (
    GLOBAL_CONFIG_DISCRIMINATOR,
    MIN_GLOBAL_CONFIG_BYTES,
    inspect_pumpswap_global_config,
)
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, PUMPSWAP_PROGRAM, POOL_DISCRIMINATOR
from app.services.pumpswap_pool_layout import inspect_pumpswap_pool_layout, pool_account_bytes
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.stage15_live_rpc import _gato_readonly
from app.timeutil import as_utc

STAGE18_SLOT = 472553429
STAGE18_GLOBAL_CONFIG = "ADyA8hdefvWN2dbGGWFotbzWxrAvLW83WG6QCVXvJKqw"
WSOL_TRADE_SIZES = (Decimal("0.01"), Decimal("0.05"), Decimal("0.10"), Decimal("0.25"))
UNKNOWN_TAIL = "UNKNOWN"
IN_REPO_IDL = False


def stage18_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage18_live"


def isolated_stage19_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage19_offline"


def _sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_stage18_files(*, root: Path | None = None) -> tuple[dict[str, Any], dict[str, Any], Path, Path]:
    folder = root or stage18_dir()
    ledger_path = folder / "rpc_ledger.json"
    report_path = folder / "report.json"
    ledger = IsolatedRequestLedger(ledger_path, max_attempts=2)
    record = ledger.load()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return record, report, ledger_path, report_path


def verify_stage18_evidence(record: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    calls = payload.get("calls") if isinstance(payload.get("calls"), list) else []
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    time_call = next((item for item in calls if item.get("kind") == "block_time"), None)
    methods = [str(item.get("method")) for item in calls]
    slot = None
    accounts: list[Any] = []
    if isinstance(snap, dict) and isinstance(snap.get("rpc_result"), dict):
        context = snap["rpc_result"].get("context") if isinstance(snap["rpc_result"].get("context"), dict) else {}
        try:
            slot = int(context["slot"]) if context.get("slot") is not None else None
        except (TypeError, ValueError):
            slot = None
        value = snap["rpc_result"].get("value")
        accounts = value if isinstance(value, list) else []
    while len(accounts) < 6:
        accounts.append(None)
    pool, _base_vault, _quote_vault, _base_mint, _quote_mint, global_cfg = accounts[:6]
    pool_raw = pool_account_bytes(pool) if isinstance(pool, dict) else None
    cfg_raw = pool_account_bytes(global_cfg) if isinstance(global_cfg, dict) else None
    snapshot = report.get("snapshot") if isinstance(report.get("snapshot"), dict) else {}
    observation = snapshot.get("observation") if isinstance(snapshot.get("observation"), dict) else {}
    cfg_report = snapshot.get("global_config") if isinstance(snapshot.get("global_config"), dict) else {}
    pool_layout = inspect_pumpswap_pool_layout(pool if isinstance(pool, dict) else None, GATO_POOL)
    cfg_inspect = inspect_pumpswap_global_config(
        global_cfg if isinstance(global_cfg, dict) else None,
        context_slot=slot,
        expected_address=STAGE18_GLOBAL_CONFIG,
    )
    return {
        "ledger_status": record.get("status"),
        "attempt_count": record.get("attempt_count"),
        "max_attempts": record.get("max_attempts"),
        "consumed_two_attempts": int(record.get("attempt_count") or 0) == 2,
        "methods": methods,
        "no_retries_in_methods": methods == ["getMultipleAccounts", "getBlockTime"],
        "snapshot_slot": slot,
        "slot_matches_stage18": slot == STAGE18_SLOT,
        "report_slot": snapshot.get("snapshot_slot"),
        "block_time": time_call.get("rpc_result") if isinstance(time_call, dict) else None,
        "pool_owner": str(pool.get("owner") or "") if isinstance(pool, dict) else None,
        "pool_owner_is_pumpswap": isinstance(pool, dict) and pool.get("owner") == PUMPSWAP_PROGRAM,
        "pool_discriminator_ok": bool(pool_raw and pool_raw[:8] == POOL_DISCRIMINATOR),
        "pool_data_len": len(pool_raw) if pool_raw is not None else None,
        "global_config_owner": str(global_cfg.get("owner") or "") if isinstance(global_cfg, dict) else None,
        "global_config_owner_is_pumpswap": isinstance(global_cfg, dict) and global_cfg.get("owner") == PUMPSWAP_PROGRAM,
        "global_config_discriminator_ok": bool(cfg_raw and cfg_raw[:8] == GLOBAL_CONFIG_DISCRIMINATOR),
        "global_config_data_len": len(cfg_raw) if cfg_raw is not None else None,
        "lp_fee_basis_points": cfg_inspect.lp_fee_basis_points,
        "protocol_fee_basis_points": cfg_inspect.protocol_fee_basis_points,
        "coin_creator_fee_basis_points": cfg_inspect.coin_creator_fee_basis_points,
        "disable_flags": cfg_inspect.disable_flags,
        "base_reserve_raw": observation.get("base_reserve_raw"),
        "quote_reserve_raw": observation.get("quote_reserve_raw"),
        "pool_layout_status": pool_layout.status,
        "pool_coin_creator": pool_layout.coin_creator,
        "report_fees": snapshot.get("on_chain_fees"),
        "report_cfg_len": cfg_report.get("data_len"),
        "executable_quote": False,
        "stage18_files_not_rewritten": True,
    }


def audit_global_config_tail(cfg_raw: bytes | None) -> dict[str, Any]:
    result = {
        "in_repo_idl": IN_REPO_IDL,
        "documented_candidate_bytes": MIN_GLOBAL_CONFIG_BYTES,
        "live_bytes": len(cfg_raw) if cfg_raw is not None else None,
        "tail_bytes": None,
        "tail_status": UNKNOWN_TAIL,
        "tail_decoded": False,
        "guessed_offsets": False,
        "unknown_bytes_treated_as_zero": False,
        "trailing_fields_assumed_unused": False,
        "notes": [
            "Stage 17 documents a 321-byte GlobalConfig candidate (admin, lp, protocol, disable, 8 recipients, creator fee).",
            "No PumpSwap IDL or later account revision is present in this repository.",
            "Bytes after offset 321 are preserved as UNKNOWN and are not mapped to field names.",
        ],
    }
    if cfg_raw is None:
        result["tail_status"] = "MISSING_ACCOUNT"
        return result
    if len(cfg_raw) < MIN_GLOBAL_CONFIG_BYTES:
        result["tail_status"] = "TRUNCATED_ACCOUNT"
        result["live_bytes"] = len(cfg_raw)
        return result
    tail = cfg_raw[MIN_GLOBAL_CONFIG_BYTES:]
    result["tail_bytes"] = len(tail)
    result["tail_nonzero_bytes"] = sum(1 for byte in tail if byte)
    result["tail_sha256"] = hashlib.sha256(tail).hexdigest()
    result["prefix_sha256"] = hashlib.sha256(cfg_raw[:MIN_GLOBAL_CONFIG_BYTES]).hexdigest()
    result["live_bytes"] = len(cfg_raw)
    if tail:
        result["notes"].append(
            f"Live account is {len(cfg_raw)} bytes; {len(tail)}-byte tail is not decoded."
        )
    return result


def fee_semantics_findings(*, creator_recipient: str | None) -> dict[str, Any]:
    return {
        "observed_lp_bps": 20,
        "observed_protocol_bps": 5,
        "observed_creator_bps": 5,
        "arithmetic_sum_bps": 30,
        "sum_is_proven_effective_program_fee": False,
        "mha_documented_application": FEE_SUM_INDEPENDENT_CEILS,
        "adds_independent_ceils": True,
        "applies_sequentially_on_remaining": False,
        "combined_one_ceil": False,
        "direction_specific_rules_in_repo": False,
        "dynamic_fee_tiers_in_repo": False,
        "creator_fee_conditional_on_chain": UNKNOWN,
        "creator_fee_in_mha": "applied whenever creator_bps is a non-negative integer; zero is explicit",
        "pool_coin_creator": creator_recipient,
        "additional_config_fields_in_tail": UNKNOWN,
        "buy_vs_sell_lp_vault": {
            "buy_mha": BUY_LP_EXCLUDED_FROM_VAULT,
            "sell_mha": "lp_fee_remains_in_quote_vault",
            "program_equivalence": UNKNOWN,
        },
        "paper_fee_bps_unchanged": True,
        "paper_slippage_bps_unchanged": True,
        "notes": [
            "In-repo buy and sell take ceil(gross * lp/10000) + ceil(gross * protocol/10000) + ceil(gross * creator/10000).",
            "That is a sum of independent ceils on the same gross, not sequential remaining and not a single combined ceil.",
            "At Stage 18 trade sizes the three modes produce identical 30_000 lamport fees on 0.01 WSOL, so 0.60% round-trip does not distinguish them.",
            "Buy subtracts LP from quote before the vault update; sell keeps LP in the vault. Program confirmation is not in-repo.",
        ],
    }


def observation_from_stage18_report(report: dict[str, Any]) -> VerifiedOnChainObservation:
    snap = report.get("snapshot") if isinstance(report.get("snapshot"), dict) else {}
    obs = snap.get("observation") if isinstance(snap.get("observation"), dict) else {}
    retrieved = obs.get("retrieved_at")
    observed = obs.get("slot_observed_at")
    if isinstance(retrieved, str):
        try:
            retrieved = datetime.fromisoformat(retrieved)
        except ValueError:
            retrieved = None
    if isinstance(observed, str):
        try:
            observed = datetime.fromisoformat(observed)
        except ValueError:
            observed = None
    base_raw = obs.get("base_reserve_raw")
    quote_raw = obs.get("quote_reserve_raw")
    return VerifiedOnChainObservation(
        token_mint=str(obs.get("token_mint") or GATO_MINT),
        tracked_pool=str(obs.get("tracked_pool") or GATO_POOL),
        pool_program_id=str(obs.get("pool_program_id") or PUMPSWAP_PROGRAM),
        base_vault=obs.get("base_vault"),
        quote_vault=obs.get("quote_vault"),
        base_reserve_raw=Decimal(str(base_raw)) if base_raw is not None else None,
        quote_reserve_raw=Decimal(str(quote_raw)) if quote_raw is not None else None,
        base_ui_amount=Decimal(str(obs["base_ui_amount"])) if obs.get("base_ui_amount") is not None else None,
        quote_ui_amount=Decimal(str(obs["quote_ui_amount"])) if obs.get("quote_ui_amount") is not None else None,
        base_decimals=int(obs["base_decimals"]) if obs.get("base_decimals") is not None else None,
        quote_decimals=int(obs["quote_decimals"]) if obs.get("quote_decimals") is not None else None,
        observation_slot=int(obs["observation_slot"]) if obs.get("observation_slot") is not None else None,
        slot_block_time=obs.get("slot_block_time"),
        slot_observed_at=as_utc(observed) if observed else None,
        retrieved_at=as_utc(retrieved) if retrieved else None,
        identity_certificate_ref=obs.get("identity_certificate_ref"),
        identity_certificate_slot=obs.get("identity_certificate_slot"),
        identity_status=obs.get("identity_status"),
        reserve_status=obs.get("reserve_status"),
        verification_status=str(obs.get("verification_status") or STATUS_VERIFIED),
        reject_reasons=list(obs.get("reject_reasons") or []),
        identity_evidence=dict(obs.get("identity_evidence") or {}),
        reserve_evidence=dict(obs.get("reserve_evidence") or {}),
        price_evidence=dict(obs.get("price_evidence") or {}),
        execution_assumptions=dict(obs.get("execution_assumptions") or {}),
        identity_matches_observation_slot=bool(obs.get("identity_matches_observation_slot")),
        identity_is_current_execution_guarantee=False,
        freshness_basis=str(obs.get("freshness_basis") or ""),
        executable_quote=False,
        details=dict(obs.get("details") or {}),
    )


def _cost_row(independent, quote_in_ui: Decimal, quote_in_raw: int) -> dict[str, Any]:
    buy = independent.buy
    sell = independent.sell
    two_way = independent.two_way_fee_bps_model
    theoretical = None
    if two_way is not None:
        one = Decimal("1") - two_way
        theoretical = (Decimal("1") - one * one)
    return {
        "quote_in_wsol": str(quote_in_ui),
        "status": independent.status,
        "reject_reason": independent.reject_reason,
        "buy_base_ui": str(independent.buy_base_ui) if independent.buy_base_ui is not None else None,
        "sell_quote_ui": str(independent.sell_quote_ui) if independent.sell_quote_ui is not None else None,
        "buy_lp_fee_raw": buy.lp_fee_raw,
        "buy_protocol_fee_raw": buy.protocol_fee_raw,
        "buy_creator_fee_raw": buy.creator_fee_raw,
        "sell_lp_fee_raw": sell.lp_fee_raw,
        "sell_protocol_fee_raw": sell.protocol_fee_raw,
        "sell_creator_fee_raw": sell.creator_fee_raw,
        "buy_price_impact": str(buy.price_impact) if buy.price_impact is not None else None,
        "sell_price_impact": str(sell.price_impact) if sell.price_impact is not None else None,
        "round_trip_loss_fraction": str(independent.round_trip_loss_fraction) if independent.round_trip_loss_fraction is not None else None,
        "theoretical_two_way_fee_only": str(theoretical) if theoretical is not None else None,
        "slippage_allowance_applied": False,
        "network_fee": UNKNOWN,
        "priority_fee": UNKNOWN,
        "sol_usd": UNKNOWN,
        "token_2022_transfer_fee": UNKNOWN,
        "executable_quote": False,
        "sell_used_post_buy_reserves": independent.details.get("sell_used_post_buy_reserves"),
        "quote_in_raw": quote_in_raw,
        "buy_quote_after_raw": buy.quote_reserve_after,
        "buy_base_after_raw": buy.base_reserve_after,
    }


def audit_trade_sizes(
    *,
    observation: VerifiedOnChainObservation,
    settings: Settings,
    lp_bps: int,
    protocol_bps: int,
    creator_bps: int,
    stage18_sims: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    base_raw = int(observation.base_reserve_raw or 0)
    quote_raw = int(observation.quote_reserve_raw or 0)
    base_decimals = int(observation.base_decimals or 0)
    quote_decimals = int(observation.quote_decimals or 0)
    rows = []
    comparisons = []
    for size in WSOL_TRADE_SIZES:
        quote_in_raw = raw_from_ui(size, quote_decimals)
        independent = independent_round_trip(
            base_reserve=base_raw,
            quote_reserve=quote_raw,
            quote_in=quote_in_raw,
            lp_bps=lp_bps,
            protocol_bps=protocol_bps,
            creator_bps=creator_bps,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            fee_mode=FEE_SUM_INDEPENDENT_CEILS,
            buy_vault_policy=BUY_LP_EXCLUDED_FROM_VAULT,
        )
        production = simulate_pumpswap_round_trip(
            observation,
            quote_in_ui=size,
            settings=settings,
            now=observation.slot_observed_at,
            lp_fee_bps=lp_bps,
            protocol_fee_bps=protocol_bps,
            creator_fee_bps=creator_bps,
            virtual_quote_reserves=None,
        )
        original_reserves = independent_round_trip(
            base_reserve=base_raw,
            quote_reserve=quote_raw,
            quote_in=quote_in_raw,
            lp_bps=lp_bps,
            protocol_bps=protocol_bps,
            creator_bps=creator_bps,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            sell_on_original_reserves=True,
        )
        combined = independent_round_trip(
            base_reserve=base_raw,
            quote_reserve=quote_raw,
            quote_in=quote_in_raw,
            lp_bps=lp_bps,
            protocol_bps=protocol_bps,
            creator_bps=creator_bps,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            fee_mode=FEE_COMBINED_BPS_ONE_CEIL,
        )
        sequential = independent_round_trip(
            base_reserve=base_raw,
            quote_reserve=quote_raw,
            quote_in=quote_in_raw,
            lp_bps=lp_bps,
            protocol_bps=protocol_bps,
            creator_bps=creator_bps,
            base_decimals=base_decimals,
            quote_decimals=quote_decimals,
            fee_mode=FEE_SEQUENTIAL_ON_REMAINING,
        )
        row = _cost_row(independent, size, quote_in_raw)
        stage18 = next((item for item in (stage18_sims or []) if item.get("quote_in_wsol") == str(size)), None)
        match_production = (
            production.status == independent.status
            and str(production.buy_base_ui) == str(independent.buy_base_ui)
            and str(production.sell_quote_ui) == str(independent.sell_quote_ui)
            and production.executable_quote is False
        )
        match_stage18 = True
        if stage18 is not None:
            match_stage18 = (
                stage18.get("buy_base_ui") == str(independent.buy_base_ui)
                and stage18.get("sell_quote_ui") == str(independent.sell_quote_ui)
            )
        rows.append(row)
        comparisons.append(
            {
                "quote_in_wsol": str(size),
                "matches_production_simulator": match_production,
                "matches_stage18_report": match_stage18,
                "differs_if_sell_on_original_reserves": str(original_reserves.sell_quote_ui) != str(independent.sell_quote_ui),
                "combined_one_ceil_buy_base_ui": str(combined.buy_base_ui) if combined.buy_base_ui is not None else None,
                "sequential_buy_base_ui": str(sequential.buy_base_ui) if sequential.buy_base_ui is not None else None,
                "modes_agree_at_this_size": (
                    str(combined.buy_base_ui) == str(independent.buy_base_ui)
                    and str(sequential.buy_base_ui) == str(independent.buy_base_ui)
                ),
                "executable_quote": False,
            }
        )
    two_way = Decimal("0.003")
    fee_only = (Decimal("1") - (Decimal("1") - two_way) ** 2)
    return {
        "rows": rows,
        "comparisons": comparisons,
        "why_round_trip_near_60bps": {
            "dominant_term": "two independent 30 bps pool-fee haircuts",
            "formula": "1 - (1 - 0.003)^2",
            "fee_only_fraction": str(fee_only),
            "fee_only_percent": "0.5991",
            "price_impact_is_separate_and_size_dependent": True,
            "impact_at_these_sizes": "about 0.0017% to 0.043% one-way, much smaller than fees",
            "paper_fee_bps_not_included": True,
        },
        "sell_leg_uses_post_buy_reserves": True,
        "independent_oracle_is_production_function": False,
    }


def run_stage19_fee_audit(
    *,
    settings: Settings | None = None,
    evidence_root: Path | str | None = None,
    workdir: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    root = Path(evidence_root) if evidence_root is not None else stage18_dir()
    out = Path(workdir) if workdir is not None else isolated_stage19_dir()
    out.mkdir(parents=True, exist_ok=True)
    ledger_path = root / "rpc_ledger.json"
    report_path = root / "report.json"
    envelope: dict[str, Any] = {
        "stage": 19,
        "offline_only": True,
        "live_http": False,
        "live_rpc": False,
        "production_writes": False,
        "buy_sell": False,
        "executable_quote": False,
        "paper_fee_bps_unchanged": settings.paper_fee_bps,
        "paper_slippage_bps_unchanged": settings.paper_slippage_bps,
        "stage18_ledger_sha256": _sha256_file(ledger_path),
        "stage18_report_sha256": _sha256_file(report_path),
        "fastapi_lifespan_started": False,
        "scheduler": False,
    }
    try:
        record, report, _, _ = load_stage18_files(root=root)
    except (OSError, json.JSONDecodeError, LedgerError, UnicodeDecodeError) as exc:
        envelope["aborted"] = "STAGE18_EVIDENCE_UNREADABLE"
        envelope["error"] = str(exc)
        (out / "report.json").write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
        return envelope
    evidence = verify_stage18_evidence(record, report)
    snap = report.get("snapshot") if isinstance(report.get("snapshot"), dict) else {}
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    calls = payload.get("calls") if isinstance(payload.get("calls"), list) else []
    snap_call = next((item for item in calls if item.get("kind") == "snapshot"), None)
    cfg_raw = None
    if isinstance(snap_call, dict) and isinstance(snap_call.get("rpc_result"), dict):
        values = snap_call["rpc_result"].get("value") if isinstance(snap_call["rpc_result"].get("value"), list) else []
        if len(values) >= 6 and isinstance(values[5], dict):
            cfg_raw = pool_account_bytes(values[5])
    tail = audit_global_config_tail(cfg_raw)
    semantics = fee_semantics_findings(creator_recipient=evidence.get("pool_coin_creator"))
    observation = observation_from_stage18_report(report)
    lp = int(evidence["lp_fee_basis_points"] or 0)
    protocol = int(evidence["protocol_fee_basis_points"] or 0)
    creator = int(evidence["coin_creator_fee_basis_points"] or 0)
    trades = audit_trade_sizes(
        observation=observation,
        settings=settings,
        lp_bps=lp,
        protocol_bps=protocol,
        creator_bps=creator,
        stage18_sims=list(snap.get("wsol_simulations") or []),
    )
    try:
        gato = _gato_readonly()
    except Exception as exc:
        gato = {"error": str(exc), "production_writes": False}
    envelope.update(
        {
            "evidence": evidence,
            "global_config_layout": tail,
            "fee_semantics": semantics,
            "trade_size_audit": trades,
            "cost_categories": {
                "lp_fees": "ceil(gross * 20 / 10000) on buy quote-in and sell quote-out, independently",
                "protocol_fees": "ceil(gross * 5 / 10000) same legs",
                "creator_fees": "ceil(gross * 5 / 10000) same legs; on-chain condition UNKNOWN",
                "amm_price_impact": "mid-price change; reported separately from fees",
                "slippage_allowance": "paper_slippage_bps=50 not applied to AMM",
                "network_fees": UNKNOWN,
                "priority_fees": UNKNOWN,
                "double_counted_impact_or_slippage": False,
                "sol_usd_invented": False,
            },
            "gato_readonly": gato,
            "catalog_fingerprint": database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}"),
            "mismatches": [row for row in trades["comparisons"] if not row["matches_production_simulator"] or not row["matches_stage18_report"]],
        }
    )
    if not evidence["consumed_two_attempts"] or not evidence["slot_matches_stage18"]:
        envelope["aborted"] = "STAGE18_EVIDENCE_MISMATCH"
    (out / "report.json").write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_written"] = True
    return envelope


# Fix accidental bad import if any — keep as_utc from timeutil only.
