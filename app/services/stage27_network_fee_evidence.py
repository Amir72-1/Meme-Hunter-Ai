"""Stage 27 offline Solana network and priority fee evidence. PAPER_ONLY.

Read-only model. Does not authorize trading, create quotes, or call RPC.
A documented formula is not a measured transaction fee. Missing fees stay
UNKNOWN and are never treated as zero.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage25_paper_decision import COST_UNKNOWN, HISTORICAL_ONLY as COST_HISTORICAL
from app.services.stage25_paper_decision import historical_cost_evidence
from app.timeutil import utc_now

VERIFIED_OBSERVATION = "VERIFIED_OBSERVATION"
DOCUMENTED_ESTIMATE = "DOCUMENTED_ESTIMATE"
HISTORICAL_ONLY = "HISTORICAL_ONLY"
UNKNOWN = "UNKNOWN"
UNSUPPORTED = "UNSUPPORTED"

PASS = "PASS"
FAIL = "FAIL"

INTENDED_SCENARIO = "pumpswap_buy_and_sell"
MICRO_LAMPORTS_PER_LAMPORT = 1_000_000
DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS = 5000
DOCUMENTED_FEE_PER_SIGNATURE_SOURCE = (
    "Solana protocol static base fee: 5000 lamports per signature. "
    "This is a documented rate, not a measured PumpSwap transaction fee, "
    "and not a current network observation."
)
PUMPSWAP_STRUCTURE = "pumpswap_swap"


def isolated_stage27_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage27_offline"


def _data_root() -> Path:
    return Path(__file__).resolve().parents[2] / "data"


def stored_fee_artifact_inventory() -> dict[str, Any]:
    """Catalog what isolated artifacts actually contain. Does not invent txs."""

    rows = [
        {
            "path": "data/stage15_live/rpc_ledger.json",
            "rpc_methods": ["getMultipleAccounts"],
            "transaction_base_fee": UNKNOWN,
            "signature_count": UNKNOWN,
            "compute_unit_limit": UNKNOWN,
            "compute_unit_price": UNKNOWN,
            "priority_fee": UNKNOWN,
            "transaction_version": UNKNOWN,
            "instruction_composition": UNKNOWN,
            "note": "Account snapshot only. No swap transaction.",
        },
        {
            "path": "data/stage18_live/rpc_ledger.json",
            "rpc_methods": ["getMultipleAccounts"],
            "transaction_base_fee": UNKNOWN,
            "signature_count": UNKNOWN,
            "compute_unit_limit": UNKNOWN,
            "compute_unit_price": UNKNOWN,
            "priority_fee": UNKNOWN,
            "transaction_version": UNKNOWN,
            "instruction_composition": UNKNOWN,
            "observation_slot": 472553429,
            "note": "GlobalConfig/pool accounts. No swap transaction.",
        },
        {
            "path": "data/stage23_offline/rpc_ledger.json",
            "rpc_methods": ["getMultipleAccounts"],
            "transaction_base_fee": UNKNOWN,
            "signature_count": UNKNOWN,
            "compute_unit_limit": UNKNOWN,
            "compute_unit_price": UNKNOWN,
            "priority_fee": UNKNOWN,
            "transaction_version": UNKNOWN,
            "instruction_composition": UNKNOWN,
            "observation_slot": 472647917,
            "note": "FeeConfig and vault accounts. No swap transaction.",
        },
        {
            "path": "data/stage24_offline/report.json",
            "transaction_base_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "note": "Historical pool-fee preview explicitly lists unknown_network_fees and unknown_priority_fees.",
        },
        {
            "path": "data/stage25_offline/report.json",
            "transaction_base_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "note": "Decision dashboard does not record network or priority observations.",
        },
        {
            "path": "data/stage26_offline/report.json",
            "transaction_base_fee": UNKNOWN,
            "priority_fee": UNKNOWN,
            "note": "Checklist items network_fee_estimated and priority_fee_estimated are UNKNOWN.",
        },
    ]
    return {
        "found_transaction_base_fee": False,
        "found_signature_count": False,
        "found_compute_unit_limit": False,
        "found_compute_unit_price": False,
        "found_priority_fee_observation": False,
        "found_transaction_version": False,
        "found_instruction_composition": False,
        "documented_fee_per_signature_lamports": DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS,
        "documented_fee_per_signature_status": DOCUMENTED_ESTIMATE,
        "documented_fee_per_signature_source": DOCUMENTED_FEE_PER_SIGNATURE_SOURCE,
        "artifacts": rows,
        "fabricated_observations": False,
        "missing_fees_treated_as_zero": False,
    }


def _as_int(value: Any) -> int | None:
    if value is None or value is False:
        return None
    if value is True:
        return None
    if isinstance(value, str) and value.strip().upper() in {"", UNKNOWN, "NONE"}:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number


def calculate_base_fee_lamports(
    signature_count: Any,
    fee_per_signature_lamports: Any,
) -> dict[str, Any]:
    missing: list[str] = []
    sigs = _as_int(signature_count)
    rate = _as_int(fee_per_signature_lamports)
    if sigs is None:
        missing.append("signature_count")
    if rate is None:
        missing.append("fee_per_signature_lamports")
    if missing:
        return {
            "status": UNKNOWN,
            "lamports": UNKNOWN,
            "missing_inputs": missing,
            "formula": "signature_count * documented_fee_per_signature",
        }
    if sigs < 1 or rate < 0:
        return {
            "status": UNSUPPORTED,
            "lamports": UNKNOWN,
            "missing_inputs": [],
            "invalid": True,
            "signature_count": sigs,
            "fee_per_signature_lamports": rate,
            "formula": "signature_count * documented_fee_per_signature",
        }
    return {
        "status": "CALCULATED",
        "lamports": sigs * rate,
        "missing_inputs": [],
        "signature_count": sigs,
        "fee_per_signature_lamports": rate,
        "formula": "signature_count * documented_fee_per_signature",
    }


def calculate_priority_fee_lamports(
    compute_unit_limit: Any,
    compute_unit_price_micro_lamports: Any,
) -> dict[str, Any]:
    missing: list[str] = []
    limit = _as_int(compute_unit_limit)
    price = _as_int(compute_unit_price_micro_lamports)
    if limit is None:
        missing.append("compute_unit_limit")
    if price is None:
        missing.append("compute_unit_price_micro_lamports")
    if missing:
        return {
            "status": UNKNOWN,
            "lamports": UNKNOWN,
            "missing_inputs": missing,
            "formula": "ceil(compute_unit_limit * compute_unit_price / 1_000_000)",
            "zero_not_assumed": True,
        }
    if limit < 0 or price < 0:
        return {
            "status": UNSUPPORTED,
            "lamports": UNKNOWN,
            "missing_inputs": [],
            "invalid": True,
            "compute_unit_limit": limit,
            "compute_unit_price_micro_lamports": price,
            "formula": "ceil(compute_unit_limit * compute_unit_price / 1_000_000)",
            "zero_not_assumed": True,
        }
    lamports = (limit * price + MICRO_LAMPORTS_PER_LAMPORT - 1) // MICRO_LAMPORTS_PER_LAMPORT
    return {
        "status": "CALCULATED",
        "lamports": lamports,
        "missing_inputs": [],
        "compute_unit_limit": limit,
        "compute_unit_price_micro_lamports": price,
        "formula": "ceil(compute_unit_limit * compute_unit_price / 1_000_000)",
        "micro_lamports_per_lamport": MICRO_LAMPORTS_PER_LAMPORT,
        "zero_not_assumed": True,
    }


def _structure_status(observation: dict[str, Any] | None) -> tuple[str, bool, list[str]]:
    if not observation:
        return UNKNOWN, False, ["transaction_structure"]
    composition = observation.get("instruction_composition")
    version = observation.get("transaction_version")
    if composition in {None, "", UNKNOWN} and version in {None, "", UNKNOWN}:
        return UNKNOWN, False, ["transaction_version", "instruction_composition"]
    if composition != PUMPSWAP_STRUCTURE:
        return UNSUPPORTED, False, []
    return str(observation.get("structure_status") or VERIFIED_OBSERVATION), True, []


def _applicability(mint: str, observation: dict[str, Any] | None, structure_ok: bool) -> dict[str, Any]:
    obs_mint = (observation or {}).get("mint")
    obs_pool = (observation or {}).get("pool")
    scenario = (observation or {}).get("scenario") or INTENDED_SCENARIO
    mint_ok = bool(obs_mint) and obs_mint == mint
    pool_ok = obs_pool in {None, UNKNOWN, "", GATO_POOL} if mint == GATO_MINT else (not obs_pool or obs_pool == (observation or {}).get("pool"))
    if observation and obs_mint and obs_mint != mint:
        return {
            "applicable": False,
            "status": UNSUPPORTED,
            "reason": "WRONG_TOKEN",
            "observation_mint": obs_mint,
            "evaluated_mint": mint,
            "scenario": scenario,
            "gato_fees_not_transferred": True,
        }
    current = bool((observation or {}).get("current_applicability"))
    applicable = bool(structure_ok and mint_ok and current and scenario == INTENDED_SCENARIO)
    if not observation:
        status = UNKNOWN
        reason = "NO_STORED_TRANSACTION_FEE_OBSERVATION"
    elif not mint_ok:
        status = UNKNOWN
        reason = "OBSERVATION_MINT_UNKNOWN"
    elif (observation or {}).get("historical") and not current:
        status = HISTORICAL_ONLY
        reason = "NOT_APPLICABLE_TO_INTENDED_PUMPSWAP_TRANSACTION"
    elif applicable:
        status = VERIFIED_OBSERVATION
        reason = None
    else:
        status = UNKNOWN
        reason = "NOT_APPLICABLE_TO_INTENDED_PUMPSWAP_TRANSACTION"
    return {
        "applicable": applicable,
        "status": status,
        "reason": reason,
        "observation_mint": obs_mint,
        "evaluated_mint": mint,
        "scenario": scenario,
        "pool": obs_pool,
        "current_applicability": current,
        "historical_versus_current": "HISTORICAL_ONLY" if (observation or {}).get("historical") else ("CURRENT" if current else "UNKNOWN"),
        "gato_fees_not_transferred": mint != GATO_MINT,
    }


def _component(
    *,
    kind: str,
    calc: dict[str, Any],
    observation: dict[str, Any] | None,
    applicability: dict[str, Any],
    provenance: str,
    structure_status: str,
) -> dict[str, Any]:
    missing = list(calc.get("missing_inputs") or [])
    if calc.get("status") == UNSUPPORTED or structure_status == UNSUPPORTED or applicability.get("status") == UNSUPPORTED:
        status = UNSUPPORTED
        lamports: Any = UNKNOWN
    elif missing or calc.get("status") != "CALCULATED":
        status = UNKNOWN
        lamports = UNKNOWN
    elif applicability.get("applicable") and (observation or {}).get("evidence_status") == VERIFIED_OBSERVATION:
        status = VERIFIED_OBSERVATION
        lamports = calc["lamports"]
    elif (observation or {}).get("historical"):
        status = HISTORICAL_ONLY
        lamports = calc["lamports"]
    else:
        status = DOCUMENTED_ESTIMATE if provenance == DOCUMENTED_ESTIMATE else UNKNOWN
        lamports = calc["lamports"] if status == DOCUMENTED_ESTIMATE else UNKNOWN
        if status == DOCUMENTED_ESTIMATE and not applicability.get("applicable"):
            # Formula applied to incomplete PumpSwap applicability is not a supported fee.
            status = UNKNOWN
            lamports = UNKNOWN
            if "intended_transaction_inputs" not in missing:
                missing.append("intended_transaction_inputs")
    confidence = (observation or {}).get("evidence_confidence")
    if confidence is None:
        confidence = UNKNOWN
    return {
        "kind": kind,
        "status": status,
        "lamports": lamports,
        "missing_inputs": missing,
        "observation_source": (observation or {}).get("observation_source") or provenance,
        "observation_slot": (observation or {}).get("observation_slot"),
        "observation_timestamp": (observation or {}).get("observation_timestamp"),
        "evidence_confidence": confidence,
        "applicability": applicability,
        "formula": calc.get("formula"),
        "calculation": {k: v for k, v in calc.items() if k != "status"},
        "documented_formula_is_not_measured_fee": True,
        "zero_not_assumed": True,
        "executable_quote": False,
    }


def checklist_result(component: dict[str, Any]) -> tuple[str, str]:
    status = component.get("status")
    if status == UNSUPPORTED:
        return FAIL, f"{component.get('kind')} evidence is invalid or unsupported for the intended transaction."
    if status == VERIFIED_OBSERVATION and component.get("lamports") not in {None, UNKNOWN} and (component.get("applicability") or {}).get("applicable"):
        return PASS, f"{component.get('kind')} is supported by a verified observation of {component.get('lamports')} lamports."
    if status in {UNKNOWN, DOCUMENTED_ESTIMATE, HISTORICAL_ONLY}:
        missing = component.get("missing_inputs") or []
        extra = f" Missing: {', '.join(missing)}." if missing else ""
        if status == HISTORICAL_ONLY:
            extra = " Historical observation is not current applicability." + extra
        if status == DOCUMENTED_ESTIMATE:
            extra = " Documented formula is not a measured PumpSwap fee." + extra
        return UNKNOWN, f"{component.get('kind')} required inputs are incomplete.{extra} Not treated as zero."
    return UNKNOWN, f"{component.get('kind')} is UNKNOWN and is not treated as zero."


def compose_network_fee_evidence(
    mint: str,
    *,
    observation: dict[str, Any] | None = None,
    use_documented_signature_rate: bool = True,
    cost: dict[str, Any] | None = None,
    buy_observation: dict[str, Any] | None = None,
    sell_observation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    inventory = stored_fee_artifact_inventory()
    obs = dict(observation or {})
    structure_status, structure_ok, structure_missing = _structure_status(obs or None)
    applicability = _applicability(mint, obs or None, structure_ok)

    rate = obs.get("fee_per_signature_lamports")
    rate_provenance = VERIFIED_OBSERVATION if _as_int(rate) is not None else UNKNOWN
    if rate is None and use_documented_signature_rate:
        rate = DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS
        rate_provenance = DOCUMENTED_ESTIMATE
    base_calc = calculate_base_fee_lamports(obs.get("signature_count"), rate)
    if structure_missing and "transaction_structure" not in (base_calc.get("missing_inputs") or []) and not structure_ok:
        base_calc.setdefault("missing_inputs", []).extend(structure_missing)

    prio_calc = calculate_priority_fee_lamports(
        obs.get("compute_unit_limit"),
        obs.get("compute_unit_price_micro_lamports"),
    )
    if not obs and "priority_fee_instruction" not in (prio_calc.get("missing_inputs") or []):
        prio_calc.setdefault("missing_inputs", []).append("priority_fee_instruction")

    base = _component(
        kind="base_network_fee",
        calc=base_calc,
        observation=obs or None,
        applicability=applicability,
        provenance=rate_provenance,
        structure_status=structure_status,
    )
    priority = _component(
        kind="priority_fee",
        calc=prio_calc,
        observation=obs or None,
        applicability=applicability,
        provenance=(obs.get("priority_fee_source") if obs else UNKNOWN) or UNKNOWN,
        structure_status=structure_status,
    )
    base_check, base_explain = checklist_result(base)
    prio_check, prio_explain = checklist_result(priority)

    def _side(side_obs: dict[str, Any] | None) -> dict[str, Any]:
        side = dict(side_obs or {})
        side_structure, side_ok, _miss = _structure_status(side or None)
        side_app = _applicability(mint, side or None, side_ok)
        side_rate = side.get("fee_per_signature_lamports")
        side_rate_prov = VERIFIED_OBSERVATION if _as_int(side_rate) is not None else UNKNOWN
        if side_rate is None and use_documented_signature_rate:
            side_rate = DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS
            side_rate_prov = DOCUMENTED_ESTIMATE
        b = calculate_base_fee_lamports(side.get("signature_count"), side_rate)
        p = calculate_priority_fee_lamports(side.get("compute_unit_limit"), side.get("compute_unit_price_micro_lamports"))
        return {
            "network_fee": _component(kind="base_network_fee", calc=b, observation=side or None, applicability=side_app, provenance=side_rate_prov, structure_status=side_structure),
            "priority_fee": _component(kind="priority_fee", calc=p, observation=side or None, applicability=side_app, provenance=UNKNOWN, structure_status=side_structure),
        }

    if buy_observation is not None or sell_observation is not None:
        buy_fees = _side(buy_observation)
        sell_fees = _side(sell_observation)
    else:
        buy_fees = {"network_fee": base, "priority_fee": priority}
        sell_fees = {"network_fee": base, "priority_fee": priority}

    pool_status = (cost or {}).get("status") or COST_UNKNOWN
    pool_known = pool_status == COST_HISTORICAL and mint == GATO_MINT
    missing_round_trip: list[str] = []
    known_round_trip: list[str] = []
    if pool_known:
        known_round_trip.append("historical_pool_trading_fees")
        if (cost or {}).get("estimated_round_trip_loss") is not None:
            known_round_trip.append("amm_price_impact_modeled_with_pool_fees")
    else:
        missing_round_trip.append("historical_pool_trading_fees")
        missing_round_trip.append("amm_price_impact")
    for label, component in (
        ("buy_transaction_network_fee", buy_fees["network_fee"]),
        ("buy_transaction_priority_fee", buy_fees["priority_fee"]),
        ("sell_transaction_network_fee", sell_fees["network_fee"]),
        ("sell_transaction_priority_fee", sell_fees["priority_fee"]),
    ):
        if component.get("lamports") in {None, UNKNOWN} or component.get("status") in {UNKNOWN, UNSUPPORTED, DOCUMENTED_ESTIMATE}:
            missing_round_trip.append(label)
        else:
            known_round_trip.append(label)
    missing_round_trip.append("future_slippage")

    expected_cost_result = FAIL
    if base_check == FAIL or prio_check == FAIL:
        expected_cost_result = FAIL
    elif base_check != PASS or prio_check != PASS:
        expected_cost_result = FAIL
    else:
        expected_cost_result = PASS

    round_trip = {
        "buy_transaction_network_fee": buy_fees["network_fee"].get("lamports"),
        "buy_transaction_priority_fee": buy_fees["priority_fee"].get("lamports"),
        "sell_transaction_network_fee": sell_fees["network_fee"].get("lamports"),
        "sell_transaction_priority_fee": sell_fees["priority_fee"].get("lamports"),
        "historical_pool_trading_fees": (cost or {}).get("estimated_round_trip_loss") if pool_known else UNKNOWN,
        "historical_pool_trading_fees_status": COST_HISTORICAL if pool_known else COST_UNKNOWN,
        "amm_price_impact": (cost or {}).get("estimated_round_trip_loss") if pool_known else UNKNOWN,
        "future_slippage": UNKNOWN,
        "known_components": known_round_trip,
        "missing_components": missing_round_trip,
        "partial_estimate": True,
        "complete_total": None,
        "complete_total_status": UNKNOWN,
        "collapsed_unknown_into_total": False,
        "note": "Partial estimate only. UNKNOWN components are listed and are not treated as zero.",
    }

    return {
        "mint": mint,
        "intended_scenario": INTENDED_SCENARIO,
        "base_fee": base,
        "priority_fee": priority,
        "compute_unit_limit": obs.get("compute_unit_limit") if obs else UNKNOWN,
        "compute_unit_price_micro_lamports": obs.get("compute_unit_price_micro_lamports") if obs else UNKNOWN,
        "signature_count": obs.get("signature_count") if obs else UNKNOWN,
        "transaction_structure": {
            "status": structure_status,
            "instruction_composition": (obs or {}).get("instruction_composition", UNKNOWN),
            "transaction_version": (obs or {}).get("transaction_version", UNKNOWN),
            "supported": structure_ok,
        },
        "documented_fee_per_signature": {
            "status": DOCUMENTED_ESTIMATE,
            "lamports": DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS,
            "source": DOCUMENTED_FEE_PER_SIGNATURE_SOURCE,
            "is_measured_transaction_fee": False,
        },
        "applicability": applicability,
        "historical_versus_current": applicability.get("historical_versus_current"),
        "inventory": {
            "found_transaction_base_fee": inventory["found_transaction_base_fee"],
            "found_signature_count": inventory["found_signature_count"],
            "found_compute_unit_limit": inventory["found_compute_unit_limit"],
            "found_compute_unit_price": inventory["found_compute_unit_price"],
            "found_priority_fee_observation": inventory["found_priority_fee_observation"],
        },
        "checklist": {
            "network_fee_estimated": {"result": base_check, "explanation": base_explain},
            "priority_fee_estimated": {"result": prio_check, "explanation": prio_explain},
            "expected_cost_not_understated": {
                "result": expected_cost_result,
                "explanation": (
                    "Known cost components are disclosed and network/priority evidence is verified for the intended transaction."
                    if expected_cost_result == PASS
                    else "Expected cost remains FAIL because network, priority, or other important components are missing, historical-only, or unsupported. A documented fee formula is not sufficient."
                ),
            },
        },
        "round_trip": round_trip,
        "missing_transaction_inputs": sorted(
            set((base.get("missing_inputs") or []) + (priority.get("missing_inputs") or []) + structure_missing)
        ),
        "trading_authorized": False,
        "executable_quote": False,
        "live_solana_rpc": False,
        "external_request": False,
        "wrote_database": False,
        "buy_sell": False,
    }


def run_stage27_network_fee_evidence(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    gato_observation: dict[str, Any] | None = None,
    other_observation: dict[str, Any] | None = None,
    other_mint: str = "Other1111111111111111111111111111111111113",
    gato_cost: dict[str, Any] | None = None,
    other_cost: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage27_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    inventory = stored_fee_artifact_inventory()
    gato_cost = gato_cost if gato_cost is not None else historical_cost_evidence(GATO_MINT)
    other_cost = other_cost if other_cost is not None else historical_cost_evidence(other_mint)
    gato = compose_network_fee_evidence(GATO_MINT, observation=gato_observation, cost=gato_cost)
    other = compose_network_fee_evidence(other_mint, observation=other_observation, cost=other_cost)
    envelope = {
        "stage": 27,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "inventory": inventory,
        "gato": gato,
        "other_token": other,
        "trading_authorized": False,
        "executable_quote": False,
        "live_solana_rpc": False,
        "buy_sell": False,
        "catalog_before": before,
        "evaluated_at": utc_now().isoformat(),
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


def paper_network_fee_evidence(
    session: Session | None,
    mint: str,
    *,
    settings: Settings | None = None,
    observation: dict[str, Any] | None = None,
    cost: dict[str, Any] | None = None,
) -> dict[str, Any]:
    del session  # read-only; no queries required for fee evidence
    settings = settings or get_settings()
    del settings
    cost = cost if cost is not None else historical_cost_evidence(mint)
    return compose_network_fee_evidence(mint, observation=observation, cost=cost)
