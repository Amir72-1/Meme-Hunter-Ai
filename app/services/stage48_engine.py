"""Stage 48 offline research decisions. Importing this module sends nothing and places no order."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.stage47_continuous_agent import UNKNOWN
from app.services.stage47_worker import (
    classify_largest_account_ownership,
    classify_solana_rpc_response,
    recover_stored_news,
    security_inputs_from_rpc,
)
from app.services.stage47d_validation import KNOWN_MINT, KNOWN_POOL, _attributes

STRATEGY_VERSION = "stage48-research-v1"
PORTFOLIO_USD = Decimal("100")
DECISIONS = (
    "WAIT",
    "MONITOR",
    "REQUEST_MORE_EVIDENCE",
    "REJECT",
    "PAPER_ENTRY_CANDIDATE",
    "HOLD_CANDIDATE",
    "REDUCE_CANDIDATE",
    "PAPER_EXIT_CANDIDATE",
)
PROFILES: dict[str, dict[str, Any]] = {
    "conservative": {
        "min_observations": 3,
        "min_reserve_usd": Decimal("5000"),
        "min_reserve_ratio": Decimal("1"),
        "max_entry_multiple": Decimal("3"),
        "max_token_account_share": Decimal("0.25"),
        "max_position_fraction": Decimal("0.02"),
        "max_positions": 2,
        "max_total_exposure": Decimal("0.10"),
        "daily_loss_fraction": Decimal("0.02"),
        "max_hold_seconds": 3600,
    },
    "balanced": {
        "min_observations": 2,
        "min_reserve_usd": Decimal("500"),
        "min_reserve_ratio": Decimal("0.5"),
        "max_entry_multiple": Decimal("8"),
        "max_token_account_share": Decimal("0.40"),
        "max_position_fraction": Decimal("0.05"),
        "max_positions": 3,
        "max_total_exposure": Decimal("0.20"),
        "daily_loss_fraction": Decimal("0.05"),
        "max_hold_seconds": 7200,
    },
    "aggressive": {
        "min_observations": 1,
        "min_reserve_usd": Decimal("100"),
        "min_reserve_ratio": Decimal("0.5"),
        "max_entry_multiple": Decimal("15"),
        "max_token_account_share": Decimal("0.40"),
        "max_position_fraction": Decimal("0.01"),
        "max_positions": 4,
        "max_total_exposure": Decimal("0.15"),
        "daily_loss_fraction": Decimal("0.08"),
        "max_hold_seconds": 3600,
    },
}
DEFAULT_PROFILE = "balanced"
COMPARISON_SYMBOLS = ("freg", "triplet", "diablo", "nvidia", "mystoil")


def isolated_stage48_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage48_offline"


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value in (None, "", UNKNOWN):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _window(transactions: Any) -> dict[str, Any]:
    if not isinstance(transactions, dict):
        return {}
    for name in ("m5", "m15", "h1"):
        row = transactions.get(name)
        if isinstance(row, dict):
            return row
    return {}


def _observation_order(name: str) -> tuple[int, int, str]:
    parts = name.split("-")
    if name.startswith("discover-") and parts[1].split(".")[0].isdigit():
        return (0, int(parts[1].split(".")[0]), name)
    if name.startswith("monitor-batch-") and len(parts) > 2 and parts[2].isdigit():
        return (1, int(parts[2]), name)
    tail = parts[-1].split(".")[0]
    if name.startswith("monitor-") and tail.isdigit():
        return (1, int(tail), name)
    return (9, 0, name)


def _rows_in(path: Path) -> list[tuple[str, dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return []
    body = payload.get("body") if isinstance(payload.get("body"), dict) else payload
    data = body.get("data") if isinstance(body, dict) else None
    rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    found: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        attributes = row.get("attributes") if isinstance(row, dict) and isinstance(row.get("attributes"), dict) else {}
        address = attributes.get("address")
        if not isinstance(address, str) or not isinstance(body, dict):
            continue
        parsed = _attributes(body, address)
        if parsed is not None:
            parsed["file"] = path.name
            found.append((address, parsed))
    return found


def load_pool_series(evidence: Path) -> dict[str, list[dict[str, Any]]]:
    """Read stored pool files in filename order. This does not write or request providers."""

    if not evidence.is_dir():
        return {}
    series: dict[str, list[dict[str, Any]]] = {}
    files = [path for path in evidence.glob("*.json") if path.name.startswith(("discover-", "monitor-", "G", "S"))]
    for path in sorted(files, key=lambda item: _observation_order(item.name)):
        try:
            found = _rows_in(path)
        except (OSError, json.JSONDecodeError):
            continue
        for address, parsed in found:
            parsed["checkpoint_index"] = len(series.get(address, []))
            series.setdefault(address, []).append(parsed)
    return series


def _security_at_checkpoint(evidence: Path, pool: str, file_name: str) -> dict[str, Any]:
    """Use only this campaign's security file. Discovery checkpoints do not see a later security job."""

    if file_name.startswith("discover-"):
        return {"available": False, "reason": "NOT_YET_COLLECTED", "authorities": UNKNOWN, "token_program": UNKNOWN}
    path = evidence / f"security-{pool}-getAccountInfo.json"
    if not path.is_file():
        return {"available": False, "reason": "NOT_COLLECTED", "authorities": UNKNOWN, "token_program": UNKNOWN}
    stored = json.loads(path.read_text(encoding="utf-8"))
    body = stored.get("body") if isinstance(stored, dict) else None
    classified = classify_solana_rpc_response(body, request_id=1, method="getAccountInfo")
    if classified.get("error_class"):
        return {
            "available": True,
            "http_status": stored.get("status"),
            "json_rpc_success": False,
            "error_class": classified.get("error_class"),
            "authorities": UNKNOWN,
            "token_program": UNKNOWN,
            "extensions": UNKNOWN,
            "source_file": path.name,
        }
    evidence_row, extensions = security_inputs_from_rpc("getAccountInfo", "", body if isinstance(body, dict) else None, [], error_class=None)
    return {
        "available": True,
        "http_status": stored.get("status"),
        "json_rpc_success": True,
        "error_class": None,
        "authorities": {
            "mint": evidence_row.get("mint_authority_status"),
            "freeze": evidence_row.get("freeze_authority_status"),
        },
        "token_program": evidence_row.get("token_program"),
        "extensions": extensions.get("extensions", UNKNOWN),
        "source_file": path.name,
    }


def capital_policy(profile: str, *, costs_known: bool, security_complete: bool) -> dict[str, Any]:
    settings = PROFILES[profile]
    proposed = (PORTFOLIO_USD * settings["max_position_fraction"]).quantize(Decimal("0.01"))
    executable = Decimal("0") if not costs_known or not security_complete else proposed
    return {
        "portfolio_usd": format(PORTFOLIO_USD, "f"),
        "portfolio_is_isolated_from_production": True,
        "proposed_position_usd": format(proposed, "f"),
        "executable_position_usd": format(executable, "f"),
        "max_positions": settings["max_positions"],
        "max_total_exposure": format(settings["max_total_exposure"], "f"),
        "daily_loss_fraction": format(settings["daily_loss_fraction"], "f"),
        "costs": UNKNOWN,
        "missing_liquidity_is_not_zero": True,
        "thresholds_are_unvalidated_hypotheses": True,
    }


def exit_policy(history: list[dict[str, Any]], profile: str) -> dict[str, Any]:
    """Evaluate an exit only as a hypothesis. No stop is assumed to fill in a collapse."""

    settings = PROFILES[profile]
    first = history[0]
    last = history[-1]
    start = _decimal(first.get("reserve_usd"))
    end = _decimal(last.get("reserve_usd"))
    start_price = _decimal(first.get("price_usd"))
    end_price = _decimal(last.get("price_usd"))
    reasons: list[str] = []
    state = "HOLD_CANDIDATE"
    if end is None:
        state = "REQUEST_MORE_EVIDENCE"
        reasons.append("MISSING_LIQUIDITY")
    elif start is not None and start > 0 and end < start * Decimal("0.01") and end < Decimal("100"):
        state = "PAPER_EXIT_CANDIDATE"
        reasons.append("LIQUIDITY_COLLAPSE")
    elif start is not None and start > 0 and end < start * Decimal("0.5"):
        state = "REDUCE_CANDIDATE"
        reasons.append("MOMENTUM_OR_LIQUIDITY_DETERIORATION")
    if start_price and end_price and start_price > 0 and end_price < start_price * Decimal("0.5") and state == "HOLD_CANDIDATE":
        state = "PAPER_EXIT_CANDIDATE"
        reasons.append("INVALIDATED_ENTRY_THESIS")
    hold_seconds = settings["max_hold_seconds"]
    return {
        "state": state,
        "reasons": reasons or ["NO_EXIT_TRIGGER_IN_OBSERVED_SAMPLE"],
        "max_hold_seconds": hold_seconds,
        "trailing_protection": "HYPOTHESIS_ONLY",
        "partial_profit_taking": "HYPOTHESIS_ONLY",
        "stop_can_fail_during_collapse": True,
        "unavailable_exit_can_lose_the_position": True,
        "guaranteed_protection": False,
        "order_placed": False,
    }


def evaluate_checkpoint(
    history: list[dict[str, Any]],
    security: dict[str, Any],
    profile: str,
    *,
    news_match: bool,
    costs_known: bool = False,
    owners_verified: bool = False,
) -> dict[str, Any]:
    """Decide from observations up to this checkpoint. Later rows are not an input."""

    settings = PROFILES[profile]
    current = history[-1]
    first = history[0]
    price = _decimal(current.get("price_usd"))
    start_price = _decimal(first.get("price_usd"))
    reserve = _decimal(current.get("reserve_usd"))
    start_reserve = _decimal(first.get("reserve_usd"))
    multiple = None if not price or not start_price or start_price == 0 else price / start_price
    reserve_ratio = None if reserve is None or not start_reserve or start_reserve == 0 else reserve / start_reserve
    window = _window(current.get("transactions"))
    buys = window.get("buys")
    sells = window.get("sells")
    buyers = window.get("buyers")
    risks = []
    missing = []
    unavailable = ["smart_trader_evidence", "social_evidence"]
    if not news_match:
        unavailable.append("matching_news_not_required")
    if reserve is None:
        missing.append("liquidity")
        risks.append("MISSING_LIQUIDITY")
    if security.get("available") is not True or security.get("json_rpc_success") is not True:
        missing.append("security")
    if security.get("authorities") in (None, UNKNOWN) or (isinstance(security.get("authorities"), dict) and UNKNOWN in security["authorities"].values()):
        missing.append("mint_or_freeze_authority")
    share = _decimal(security.get("largest_account_share"))
    if not owners_verified:
        missing.append("beneficial_ownership")
    if share is not None and share > settings["max_token_account_share"]:
        risks.append("TOKEN_ACCOUNT_CONCENTRATION")
        missing.append("verified_owner_of_large_account")
    if not costs_known:
        missing.append("trading_costs")
    opportunity = 0
    if multiple is not None and multiple > 1 and reserve_ratio is not None and reserve_ratio >= settings["min_reserve_ratio"]:
        opportunity += 40
    if isinstance(buys, int) and isinstance(sells, int) and buys > sells and isinstance(buyers, int) and buyers > 1:
        opportunity += 20
    if reserve is not None and reserve >= settings["min_reserve_usd"]:
        opportunity += 20
    if len(history) >= settings["min_observations"]:
        opportunity += 20
    extended = multiple is not None and multiple > settings["max_entry_multiple"]
    if extended:
        risks.append("EXCESSIVE_EXTENSION")
    extension_penalty = 80 if extended else 40 if multiple is not None and multiple > settings["max_entry_multiple"] / 2 else 0
    entry_attractiveness = max(0, opportunity - extension_penalty)
    previous_price = _decimal(history[-2].get("price_usd")) if len(history) > 1 else None
    step = None if not price or not previous_price or previous_price == 0 else price / previous_price
    momentum = 80 if step is not None and step > Decimal("1.2") else 55 if step is not None and step > 1 else 25 if step is not None and step >= Decimal("0.9") else 0
    structural = 0
    if isinstance(buys, int) and isinstance(sells, int) and buys > sells and isinstance(buyers, int) and buyers > 1:
        structural += 20
    if reserve is not None and reserve >= settings["min_reserve_usd"]:
        structural += 20
    if len(history) >= settings["min_observations"]:
        structural += 20
    price_extension = 100 if extended else 60 if multiple is not None and multiple > settings["max_entry_multiple"] / 2 else 25 if multiple is not None and multiple > Decimal("1.5") else 0
    liquidity_stability = 80 if reserve_ratio is not None and reserve_ratio >= Decimal("0.9") else 45 if reserve_ratio is not None and reserve_ratio >= Decimal("0.5") else 0
    hold_attractiveness = 70 if reserve_ratio is not None and reserve_ratio >= 1 and momentum >= 55 else 30 if reserve_ratio is not None and reserve_ratio >= Decimal("0.5") else 0
    collapse = reserve is not None and start_reserve is not None and start_reserve > 0 and reserve <= start_reserve * Decimal("0.01") and reserve < Decimal("100")
    exit_urgency = 100 if collapse else 70 if reserve_ratio is not None and reserve_ratio < Decimal("0.5") else 15
    critical = security.get("security_blocked") is True or "VERIFIED_PRESENT" in str(security.get("authorities"))
    security_confidence = 0 if critical or "security" in missing else 25 if "beneficial_ownership" in missing else 70
    if critical:
        decision = "REJECT"
        rationale = "critical security evidence blocks entry"
    elif collapse:
        decision = "REJECT"
        rationale = "liquidity collapsed; missing liquidity was not treated as zero"
    elif extended and "security" not in missing:
        decision = "REJECT"
        rationale = "price extension exceeds the unvalidated profile limit"
    elif missing:
        decision = "MONITOR" if entry_attractiveness >= 40 and "security" in missing and profile == "aggressive" else "REQUEST_MORE_EVIDENCE"
        rationale = "opportunity evidence does not override missing security, ownership, or costs"
    elif entry_attractiveness >= 60 and len(history) >= settings["min_observations"]:
        decision = "PAPER_ENTRY_CANDIDATE"
        rationale = "research candidate only; costs are still required before any executable size"
    else:
        decision = "WAIT"
        rationale = "no profile threshold was met"
    security_complete = "security" not in missing and "mint_or_freeze_authority" not in missing and "beneficial_ownership" not in missing and "verified_owner_of_large_account" not in missing and not critical
    if not costs_known and decision == "PAPER_ENTRY_CANDIDATE":
        decision = "REQUEST_MORE_EVIDENCE"
        rationale = "costs are unknown, so the candidate is not execution-eligible"
    if critical:
        decision = "REJECT"
    policy = capital_policy(profile, costs_known=costs_known, security_complete=security_complete)
    return {
        "timestamp": UNKNOWN,
        "observed_file": current.get("file"),
        "token": {"mint": current.get("mint", UNKNOWN), "symbol": current.get("symbol", UNKNOWN), "name": current.get("name", UNKNOWN)},
        "pool": current.get("pool"),
        "profile": profile,
        "strategy_version": STRATEGY_VERSION,
        "decision": decision,
        "evidence_available": {"observations": len(history), "security": security, "news_match": news_match, "social": UNKNOWN, "smart_trader": UNKNOWN},
        "opportunity": {
            "score": opportunity,
            "quality": opportunity,
            "token_quality": structural,
            "early_momentum": momentum,
            "entry_attractiveness": entry_attractiveness,
            "price_extension": price_extension,
            "liquidity_stability": liquidity_stability,
            "security_confidence": security_confidence,
            "momentum": momentum,
            "hold_attractiveness": hold_attractiveness,
            "exit_urgency": exit_urgency,
            "security_risk": 100 if critical or (share is not None and share > Decimal("0.5")) else 70 if "security" in missing else 25,
            "execution_readiness": 0 if not security_complete or not costs_known else 80,
            "score_is_not_probability": True,
            "quality_is_not_entry_attractiveness": True,
            "flat_quality_reason": "Quality adds four binary conditions. They can all stay true after the first rise, so quality does not fall when the move becomes extended.",
            "price_multiple_vs_first": None if multiple is None else format(multiple, "f"),
            "reserve_ratio_vs_first": None if reserve_ratio is None else format(reserve_ratio, "f"),
            "news_required": False,
        },
        "security": security,
        "confidence": "LOW",
        "confidence_is_not_probability": True,
        "missing_evidence": missing + unavailable,
        "risk_factors": risks,
        "proposed_position_usd": policy["proposed_position_usd"],
        "executable_position_usd": policy["executable_position_usd"],
        "rationale": rationale,
        "execution_ready": False,
        "order_placed": False,
        "uses_future_outcome": False,
        "exit_policy_if_position_existed": exit_policy(history, profile),
        "thresholds_are_unvalidated_hypotheses": True,
    }


def replay_campaign(evidence: Path, *, label: str) -> dict[str, Any]:
    series = load_pool_series(evidence)
    highlighted = []
    decisions = []
    reserves = []
    missing_reserves = 0
    for address, rows in sorted(series.items()):
        symbol = str(rows[0].get("symbol") or "")
        for index in range(len(rows)):
            history = rows[: index + 1]
            security = _security_at_checkpoint(evidence, address, str(history[-1].get("file") or ""))
            if str(history[-1].get("file") or "").startswith("discover-"):
                security = {"available": False, "reason": "NOT_YET_COLLECTED", "authorities": UNKNOWN, "token_program": UNKNOWN, "excluded_stage47d": True}
            decision = evaluate_checkpoint(history, security, DEFAULT_PROFILE, news_match=False)
            decisions.append({"pool": address, "symbol": symbol, "checkpoint": index, "decision": decision["decision"], "opportunity_score": decision["opportunity"]["score"]})
            reserve = history[-1].get("reserve_usd")
            if reserve in (None, "", UNKNOWN):
                missing_reserves += 1
            else:
                reserves.append(reserve)
        if symbol.lower() in COMPARISON_SYMBOLS or address == KNOWN_POOL:
            checkpoints = []
            for index in range(len(rows)):
                history = rows[: index + 1]
                security = _security_at_checkpoint(evidence, address, str(history[-1].get("file") or ""))
                if str(history[-1].get("file") or "").startswith("discover-"):
                    security = {"available": False, "reason": "NOT_YET_COLLECTED", "authorities": UNKNOWN, "token_program": UNKNOWN, "excluded_stage47d": True}
                checkpoints.append(evaluate_checkpoint(history, security, DEFAULT_PROFILE, news_match=False))
            highlighted.append({"pool": address, "symbol": symbol, "checkpoints": checkpoints})
    sample = len(reserves) + missing_reserves
    return {
        "campaign": label,
        "pools": len(series),
        "decisions": len(decisions),
        "decision_counts": {name: sum(1 for item in decisions if item["decision"] == name) for name in DECISIONS},
        "execution_eligible": 0,
        "executable_position_usd": "0",
        "realized_simulated_return": None,
        "realized_returns_not_invented": True,
        "liquidity_samples": len(reserves),
        "missing_liquidity_observations": missing_reserves,
        "missing_liquidity_rate": None if sample == 0 else format(Decimal(missing_reserves) / Decimal(sample), "f"),
        "highlighted": highlighted,
        "stage47d_security_used": False,
        "orders_created": False,
    }


def freg_provider_validation_case(evidence: Path) -> dict[str, Any]:
    """Read Stage 47D security files as a later validation case. This is not a Stage 47C input."""

    account_path = evidence / f"security-{KNOWN_POOL}-getAccountInfo.json"
    largest_path = evidence / f"security-{KNOWN_POOL}-getTokenLargestAccounts.json"
    if not account_path.is_file() or not largest_path.is_file():
        return {"available": False}
    account = json.loads(account_path.read_text(encoding="utf-8"))
    largest = json.loads(largest_path.read_text(encoding="utf-8"))
    body = largest.get("body") if isinstance(largest.get("body"), dict) else {}
    accounts = body.get("result", {}).get("value") if isinstance(body.get("result"), dict) else []
    accounts = accounts if isinstance(accounts, list) else []
    evidence_row, extensions = security_inputs_from_rpc(
        "getTokenLargestAccounts",
        KNOWN_MINT,
        body,
        [item for item in accounts if isinstance(item, dict)],
        error_class=None,
        prior_mint=account.get("body") if isinstance(account.get("body"), dict) else None,
    )
    ownership = classify_largest_account_ownership(
        [item for item in accounts if isinstance(item, dict)],
        supply=int(str(_parsed_supply(account.get("body")))),
    )
    return {
        "available": True,
        "used_as_stage47c_history": False,
        "mint": KNOWN_MINT,
        "pool": KNOWN_POOL,
        "token_program": evidence_row.get("token_program"),
        "mint_authority_status": evidence_row.get("mint_authority_status"),
        "freeze_authority_status": evidence_row.get("freeze_authority_status"),
        "extensions": extensions.get("extensions"),
        "method_support": extensions.get("token_2022_method_support"),
        "largest_account_share": ownership["largest_included_share"],
        "largest_account_ownership": ownership["accounts"][0]["ownership"] if ownership["accounts"] else UNKNOWN,
        "largest_account_excluded": bool(ownership["accounts"] and ownership["accounts"][0]["excluded_from_concentration"]),
        "assumed_developer": False,
        "assumed_liquidity_pool": False,
        "beneficial_owner_concentration": UNKNOWN,
        "safe": False,
        "execution_ready": False,
    }


def _parsed_supply(body: Any) -> str:
    if not isinstance(body, dict):
        return "0"
    try:
        supply = body["result"]["value"]["data"]["parsed"]["info"]["supply"]
    except (KeyError, TypeError):
        return "0"
    return str(supply) if str(supply).isdigit() else "0"


def replay_news(evidence: Path) -> dict[str, Any]:
    """Reparse stored feed files. The source files are not rewritten."""

    if not evidence.is_dir():
        return {"available": False, "files_written": 0}
    before = {path.name: path.stat().st_mtime_ns for path in evidence.glob("news-*.json")}
    recovered = recover_stored_news(evidence)
    after = {path.name: path.stat().st_mtime_ns for path in evidence.glob("news-*.json")}
    return {
        "available": True,
        "recovered_unique_articles": recovered.get("recovered_historical_unique_articles", 0),
        "campaign_saved_unique_articles": recovered.get("campaign_saved_unique_articles", 0),
        "new_observations": recovered.get("new_observations", 0),
        "files_unchanged": before == after,
        "files_written": 0,
        "dedupe": "canonical URL and feed id, with a title fingerprint only when the URL is missing",
    }


def strategy_comparison() -> list[dict[str, Any]]:
    rows = []
    for name, settings in PROFILES.items():
        rows.append(
            {
                "profile": name,
                "default": name == DEFAULT_PROFILE,
                "min_observations": settings["min_observations"],
                "min_reserve_usd": format(settings["min_reserve_usd"], "f"),
                "max_entry_multiple": format(settings["max_entry_multiple"], "f"),
                "max_token_account_share": format(settings["max_token_account_share"], "f"),
                "max_position_fraction": format(settings["max_position_fraction"], "f"),
                "can_wait_indefinitely": True,
                "bypasses_critical_security": False,
                "thresholds_are_unvalidated_hypotheses": True,
                "executable_size_when_cost_or_security_unknown": "0",
            }
        )
    return rows


def learning_framework(replays: list[dict[str, Any]]) -> dict[str, Any]:
    eligible = sum(int(item.get("execution_eligible") or 0) for item in replays)
    return {
        "trained_model": False,
        "statistical_significance": False,
        "sample_is_small": True,
        "execution_eligible": eligible,
        "false_positive_execution_candidates": 0,
        "blocked_exceptional_cases_are_not_counted_as_trades": True,
        "future_evaluation": "prospective and out of sample, not fitted to freg",
        "measures": [
            "opportunity_detection_timing",
            "false_positive_candidates",
            "missed_opportunities",
            "security_rejection_reasons",
            "liquidity_collapse_avoidance",
            "decision_consistency",
            "evidence_completeness",
            "execution_eligibility",
            "after_cost_profitability",
        ],
    }


def stage49_requirements() -> list[str]:
    return [
        "A new campaign with its own unused ledger and explicit authorization.",
        "Verified costs: trading fee, slippage, network fee, and priority fee must be known before a non-zero executable size.",
        "Security assessments must carry parsed authorities, token program, extensions, and ownership class for any account above the profile share.",
        "Beneficial-owner concentration must be verified or the executable size stays zero.",
        "Paper orders, if later authorized, stay isolated from the production portfolio and from this $100 research hypothesis.",
        "No wallet connection, no live order, and no automatic execution in the first paper campaign.",
        "Prospective out-of-sample logging before any claim of profitability.",
        "Stage 47D remains closed and is not redispatched.",
    ]


def compile_stage48_report(dest: Path, *, roots: dict[str, Path] | None = None) -> dict[str, Any]:
    """Write one isolated report. Historical campaign directories are only read."""

    project = Path(__file__).resolve().parents[2]
    selected = roots or {
        "stage46": project / "data" / "stage46_offline",
        "stage47b": project / "data" / "stage47_offline" / "evidence",
        "stage47c": project / "data" / "stage47c_offline" / "evidence",
        "stage47d": project / "data" / "stage47d_offline" / "evidence",
    }
    report = {
        "strategy_version": STRATEGY_VERSION,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "execution_ready": False,
        "trading_authorized": False,
        "provider_requests_sent": 0,
        "default_profile": DEFAULT_PROFILE,
        "profiles": strategy_comparison(),
        "capital": capital_policy(DEFAULT_PROFILE, costs_known=False, security_complete=False),
        "stage46": {
            "contract_files": len(list(selected["stage46"].glob("*.json"))) if selected["stage46"].is_dir() else 0,
            "market_replay": replay_campaign(selected["stage46"] / "gecko_v2", label="stage46") if (selected["stage46"] / "gecko_v2").is_dir() else {"available": False},
        },
        "stage47b": replay_campaign(selected["stage47b"], label="stage47b") if selected["stage47b"].is_dir() else {"available": False},
        "stage47c": replay_campaign(selected["stage47c"], label="stage47c") if selected["stage47c"].is_dir() else {"available": False},
        "news": {
            "stage47c": replay_news(selected["stage47c"]) if selected["stage47c"].is_dir() else {"available": False},
            "stage47d": replay_news(selected["stage47d"]) if selected["stage47d"].is_dir() else {"available": False},
        },
        "freg_stage47d_validation_not_used_in_stage47c_replay": freg_provider_validation_case(selected["stage47d"]) if selected["stage47d"].is_dir() else {"available": False},
        "learning": {},
        "stage49_requirements": stage49_requirements(),
        "current_decision": "WAIT",
        "waiting_reason": "No historical checkpoint had complete security, verified ownership, and known costs.",
    }
    report["learning"] = learning_framework([item for item in (report["stage47b"], report["stage47c"]) if isinstance(item, dict)])
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "report.json").write_text(json.dumps(report, default=str), encoding="utf-8")
    return report


def research_stage48_payload(root: Path | None = None) -> dict[str, Any]:
    """Read the isolated report. A missing report does not scan providers."""

    target = root or isolated_stage48_dir()
    path = target / "report.json"
    if not path.is_file():
        return {
            "available": False,
            "mode": "PAPER_ONLY",
            "orders_enabled": False,
            "execution_ready": False,
            "current_decision": "WAIT",
            "default_profile": DEFAULT_PROFILE,
            "waiting_reason": "Stage 48 report has not been compiled.",
            "provider_requests_sent": 0,
        }
    report = json.loads(path.read_text(encoding="utf-8"))
    stage47c = report.get("stage47c") if isinstance(report.get("stage47c"), dict) else {}
    highlighted = stage47c.get("highlighted") if isinstance(stage47c.get("highlighted"), list) else []
    freg = next((item for item in highlighted if str(item.get("symbol") or "").lower() == "freg" or item.get("pool") == KNOWN_POOL), {})
    checkpoints = freg.get("checkpoints") if isinstance(freg, dict) else []
    last = checkpoints[-1] if isinstance(checkpoints, list) and checkpoints else {}
    return {
        "available": True,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "execution_ready": False,
        "strategy_version": report.get("strategy_version"),
        "default_profile": report.get("default_profile"),
        "profiles": report.get("profiles"),
        "current_decision": report.get("current_decision", "WAIT"),
        "waiting_reason": report.get("waiting_reason"),
        "freg_last_decision": last.get("decision") if isinstance(last, dict) else None,
        "freg_checkpoints": [
            {"file": item.get("observed_file"), "decision": item.get("decision"), "opportunity_score": (item.get("opportunity") or {}).get("score"), "executable_position_usd": item.get("executable_position_usd")}
            for item in checkpoints
            if isinstance(item, dict)
        ] if isinstance(checkpoints, list) else [],
        "decision_counts": stage47c.get("decision_counts"),
        "execution_eligible": stage47c.get("execution_eligible", 0),
        "missing_liquidity_rate": stage47c.get("missing_liquidity_rate"),
        "security_note": "Stage 47D freg security is excluded from the Stage 47C replay.",
        "stage49_requirements": report.get("stage49_requirements"),
        "provider_requests_sent": 0,
        "collection_triggered": False,
    }
