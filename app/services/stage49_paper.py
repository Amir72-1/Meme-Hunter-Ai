"""Stage 49A offline paper-trading readiness. Importing this module sends nothing."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.pumpswap_official_pool_layout import OFFICIAL_POOL_FIELDS
from app.services.stage27_network_fee_evidence import DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS, DOCUMENTED_FEE_PER_SIGNATURE_SOURCE
from app.services.stage47_continuous_agent import UNKNOWN
from app.services.stage47_worker import UNKNOWN_OWNERSHIP, VERIFIED_BURN, VERIFIED_LIQUIDITY_VAULT, classify_account_ownership
from app.services.stage48_engine import (
    DEFAULT_PROFILE,
    PORTFOLIO_USD,
    PROFILES,
    STRATEGY_VERSION,
    _security_at_checkpoint,
    evaluate_checkpoint,
    load_pool_series,
)

STAGE49_VERSION = "stage49a2-holder-intel-v1"
FREG_ACCOUNT = "GW9KbcUq6jLS32YT5Y1YGRbffK95Q5XvyssvSs3hWLNx"
FREG_POOL = "4K2Mx5mxQzuyiL3LHVb8iBTtH3FeYhUAf3ovQ6QxUTrM"
SIZES = (Decimal("1"), Decimal("2"), Decimal("3"), Decimal("5"), Decimal("7.50"), Decimal("10"))
SYNTHETIC = "SYNTHETIC"
INEFFICIENT_ROUND_TRIP = Decimal("0.08")
ASSUMED_NEW_ACCOUNT_SOL = Decimal("0.002")


def _synthetic_scenario(label: str, dex: str, protocol: str, creator: str, tolerance: str, priority: str) -> dict[str, Any]:
    """Sensitivity case only. These rates were not read from a current pool."""

    return {
        "label": label,
        "verified": False,
        "kind": "SYNTHETIC_SENSITIVITY",
        "dex_fee_bps_per_side": Decimal(dex),
        "protocol_fee_bps_per_side": Decimal(protocol),
        "creator_fee_bps_per_side": Decimal(creator),
        "slippage_tolerance_bps": Decimal(tolerance),
        "priority_fee_usd": Decimal(priority),
        "assumed_sol_usd": Decimal("100"),
        "signatures_per_attempt": 1,
        "new_account_sol": ASSUMED_NEW_ACCOUNT_SOL,
        "sol_price_is_assumed": True,
        "rent_sol_verified": False,
        "note": "Labeled sensitivity case. Not an observed pool fee and not a verified executable cost.",
    }


LOW_COST = _synthetic_scenario("stage49a1-low-synthetic", "25", "5", "0", "30", "0.01")
MEDIUM_COST = _synthetic_scenario("stage49a1-medium-synthetic", "30", "5", "5", "50", "0.05")
HIGH_COST = _synthetic_scenario("stage49a1-high-synthetic", "100", "25", "25", "100", "0.50")
CONSERVATIVE_SYNTHETIC = MEDIUM_COST
COST_SCENARIOS = {"low": LOW_COST, "medium": MEDIUM_COST, "high": HIGH_COST}


def isolated_stage49_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage49_offline"


def cost_coverage() -> dict[str, Any]:
    """Separate verified, documented, historical, and unknown costs. No provider call."""

    base = {
        "status": "DOCUMENTED_ESTIMATE",
        "lamports_per_signature": DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS,
        "source": DOCUMENTED_FEE_PER_SIGNATURE_SOURCE,
        "usd": UNKNOWN,
        "applies_to_every_current_pool": False,
    }
    unknown_pool = {
        "dex_trading_fee": UNKNOWN,
        "protocol_fee": UNKNOWN,
        "creator_fee": UNKNOWN,
        "price_impact": UNKNOWN,
        "slippage": UNKNOWN,
        "priority_fee": UNKNOWN,
        "account_creation": UNKNOWN,
        "failed_transaction_retains_base_fee": True,
        "failed_transaction_usd": UNKNOWN,
        "historical_schedule_applies_to_every_pool": False,
    }
    return {
        "pump_fun": {**unknown_pool, "coverage": "UNKNOWN", "reason": "No current bonding-curve fee config is verified for an arbitrary mint."},
        "pumpswap": {
            **unknown_pool,
            "coverage": "PARTIAL",
            "base_transaction_fee": base,
            "reason": "Stage 23-24 decoded one historical fee config. That schedule is not a current fee for every PumpSwap pool. Stage 27 documents the 5000-lamport signature rate only.",
        },
        "other_solana_venues": {**unknown_pool, "coverage": "UNKNOWN"},
        "verified_executable_round_trip_usd": UNKNOWN,
        "double_count_rule": "Slippage tolerance is a limit. Modeled price impact is the execution loss. A quote adds impact only when it is within the tolerance, and never adds the tolerance itself.",
        "recoverable_rent": {"status": "UNVERIFIED_ASSUMPTION", "sol": format(ASSUMED_NEW_ACCOUNT_SOL, "f"), "usd": UNKNOWN, "counted_as_permanent_cost": False},
        "nonrecoverable": ["dex fee", "protocol fee", "creator fee", "base signature fee", "priority fee", "modeled price impact within tolerance"],
        "failed_transaction": "Base fee and priority fee only. No pool fee and no rent when the account is not created.",
    }


def _impact_bps(size: Decimal, reserve: Decimal | None) -> Decimal | None:
    if reserve is None or reserve <= 0:
        return None
    return (size / reserve) * Decimal("10000")


def quote_trade(size: Decimal, reserve: Decimal | None, assumptions: dict[str, Any] | None, *, opening_account: bool) -> dict[str, Any]:
    """Price one side. Slippage tolerance is not added to price impact."""

    impact = _impact_bps(size, reserve)
    if assumptions is None:
        return {"status": UNKNOWN, "total_usd": UNKNOWN, "permanent_cost_usd": UNKNOWN, "price_impact_bps": None if impact is None else format(impact, "f"), "verified": False, "slippage_counted_as_cost": False}
    dex = size * assumptions["dex_fee_bps_per_side"] / Decimal("10000")
    protocol = size * assumptions["protocol_fee_bps_per_side"] / Decimal("10000")
    creator = size * assumptions["creator_fee_bps_per_side"] / Decimal("10000")
    impact_usd = Decimal("0") if impact is None else size * impact / Decimal("10000")
    within = impact is not None and impact <= assumptions["slippage_tolerance_bps"]
    base = assumptions["assumed_sol_usd"] * Decimal(DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS) / Decimal("1000000000") * assumptions["signatures_per_attempt"]
    rent = assumptions["assumed_sol_usd"] * assumptions["new_account_sol"] if opening_account else Decimal("0")
    charged_impact = impact_usd if within else Decimal("0")
    permanent = dex + protocol + creator + base + assumptions["priority_fee_usd"] + charged_impact
    failed = base + assumptions["priority_fee_usd"]
    return {
        "status": "SYNTHETIC_SENSITIVITY",
        "verified": False,
        "dex_fee_usd": format(dex, "f"),
        "protocol_fee_usd": format(protocol, "f"),
        "creator_fee_usd": format(creator, "f"),
        "base_fee_usd_at_assumed_sol_price": format(base, "f"),
        "priority_fee_usd": format(assumptions["priority_fee_usd"], "f"),
        "modeled_price_impact_usd": format(impact_usd, "f"),
        "modeled_price_impact_bps": None if impact is None else format(impact, "f"),
        "slippage_tolerance_bps": format(assumptions["slippage_tolerance_bps"], "f"),
        "slippage_counted_as_cost": False,
        "impact_within_tolerance": within,
        "recoverable_rent_usd": format(rent, "f"),
        "rent_counted_as_permanent_cost": False,
        "failed_attempt_usd": format(failed, "f"),
        "permanent_cost_usd": format(permanent, "f"),
        "total_usd": format(permanent, "f"),
        "assumption_label": assumptions["label"],
    }


def viable_sizes(reserve: Decimal | None = Decimal("20000")) -> list[dict[str, Any]]:
    rows = []
    for size in SIZES:
        scenarios = {
            name: {
                "existing_account": _round_trip(size, reserve, assumptions, opening_account=False),
                "new_account": _round_trip(size, reserve, assumptions, opening_account=True),
            }
            for name, assumptions in COST_SCENARIOS.items()
        }
        rows.append(
            {
                "position_usd": format(size, "f"),
                "verified": quote_trade(size, reserve, None, opening_account=True),
                "scenarios": scenarios,
                "raise_size_to_overcome_fees": False,
                "exposure_limits_unchanged": True,
                "decision_if_no_viable_size": "WAIT",
            }
        )
    return rows


def minimum_viable_positions(rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Report the smallest tested size inside each profile cap. Never raise the cap."""

    table = rows or viable_sizes()
    by_profile = {}
    for profile, settings in PROFILES.items():
        cap = PORTFOLIO_USD * settings["max_position_fraction"]
        choices = {}
        for scenario in COST_SCENARIOS:
            for account in ("existing_account", "new_account"):
                allowed = [
                    row
                    for row in table
                    if Decimal(row["position_usd"]) <= cap and row["scenarios"][scenario][account]["economically_inefficient"] is False
                ]
                smallest = min(allowed, key=lambda row: Decimal(row["position_usd"])) if allowed else None
                choices[f"{scenario}_{account}"] = "WAIT" if smallest is None else smallest["position_usd"]
        by_profile[profile] = {"cap_usd": format(cap, "f"), "cap_was_increased": False, "smallest_viable_or_wait": choices}
    return by_profile


def _round_trip(size: Decimal, reserve: Decimal | None, assumptions: dict[str, Any], *, opening_account: bool = True) -> dict[str, Any]:
    entry = quote_trade(size, reserve, assumptions, opening_account=opening_account)
    exit_quote = quote_trade(size, reserve, assumptions, opening_account=False)
    if entry["permanent_cost_usd"] == UNKNOWN or exit_quote["permanent_cost_usd"] == UNKNOWN:
        return {"status": UNKNOWN, "economically_inefficient": True, "verified_executable_return": False, "label": SYNTHETIC}
    entry_total = Decimal(entry["permanent_cost_usd"])
    exit_total = Decimal(exit_quote["permanent_cost_usd"])
    rent = Decimal(entry["recoverable_rent_usd"])
    combined = entry_total + exit_total
    pct = combined / size
    within = entry["impact_within_tolerance"] is True and exit_quote["impact_within_tolerance"] is True
    inefficient = (not within) or pct > INEFFICIENT_ROUND_TRIP or entry_total > size * Decimal("0.25")
    return {
        "entry_permanent_usd": format(entry_total, "f"),
        "exit_permanent_usd": format(exit_total, "f"),
        "entry_cost_usd": format(entry_total, "f"),
        "exit_cost_usd": format(exit_total, "f"),
        "recoverable_rent_usd": format(rent, "f"),
        "rent_counted_as_permanent_cost": False,
        "slippage_counted_as_cost": False,
        "round_trip_pct": format(pct, "f"),
        "break_even_price_movement": format(pct, "f"),
        "failed_attempt_round_trip_usd": format(Decimal(entry["failed_attempt_usd"]) + Decimal(exit_quote["failed_attempt_usd"]), "f"),
        "impact_within_tolerance": within,
        "potential_loss_includes_full_position": True,
        "liquidity_relative_impact_bps": entry["modeled_price_impact_bps"],
        "economically_inefficient": inefficient,
        "verified_executable_return": False,
        "label": SYNTHETIC,
    }


def investigate_freg_account() -> dict[str, Any]:
    """The stored largest-account row has an address and an amount, not an owner."""

    classification = classify_account_ownership(FREG_ACCOUNT)
    return {
        "address": FREG_ACCOUNT,
        "stored_evidence": "data/stage47d_offline/evidence/security-4K2Mx5mxQzuyiL3LHVb8iBTtH3FeYhUAf3ovQ6QxUTrM-getTokenLargestAccounts.json",
        "stored_fields": ["address", "amount", "uiAmount", "decimals"],
        "owner": UNKNOWN,
        "classification": classification,
        "excluded_from_concentration": classification in {VERIFIED_BURN, VERIFIED_LIQUIDITY_VAULT},
        "assumed_developer": False,
        "assumed_pool_vault": False,
        "verification_method": {
            "canonical_pool_vault": "Decode the PumpSwap pool account with the existing official layout and compare pool_base_token_account. A matching address is a verified vault.",
            "burn": "Compare with the recorded burn addresses only.",
            "program_controlled": "getAccountInfo on the token account, then on its owner, and accept a program owner only when that owner account is executable.",
            "ordinary_holder": "Accept only when the owner account is verified and is not a program or a known vault.",
            "not_executed": True,
        },
    }


def ownership_manifest() -> dict[str, Any]:
    payload = {
        "campaign_id": "stage49a-ownership-preview",
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "activated": False,
        "requests": [
            {
                "method": "getAccountInfo",
                "params": [FREG_POOL, {"encoding": "base64"}],
                "purpose": "Decode the PumpSwap pool and read the canonical base vault.",
            },
            {
                "method": "getAccountInfo",
                "params": [FREG_ACCOUNT, {"encoding": "jsonParsed"}],
                "purpose": "Read the owner of the largest freg token account.",
            },
        ],
        "max_requests": 2,
        "followup_owner_account_not_included": True,
        "provider_requests_sent": 0,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    payload["manifest_sha256"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return payload


def _bar(price: str, reserve: str, *, security: str = "complete", share: str = "0.10") -> dict[str, Any]:
    return {"price_usd": price, "reserve_usd": reserve, "security": security, "largest_account_share": share, "transactions": {"m5": {"buys": 8, "sells": 3, "buyers": 6}}}


def scenarios() -> dict[str, list[dict[str, Any]]]:
    return {
        "sustained_growth": [_bar("1", "20000"), _bar("1.3", "24000"), _bar("2.2", "30000"), _bar("2.0", "26000")],
        "gradual_decline": [_bar("1", "20000"), _bar("1.2", "21000"), _bar("1.05", "19000"), _bar("0.9", "16000")],
        "liquidity_collapse": [_bar("1", "20000"), _bar("1.4", "25000"), _bar("0.2", "0.2")],
        "price_up_liquidity_down": [_bar("1", "20000"), _bar("1.8", "12000"), _bar("2.4", "5000")],
        "false_momentum": [_bar("1", "20000"), _bar("1.6", "22000"), _bar("0.8", "16000")],
        "unknown_security": [_bar("1", "20000", security="unknown"), _bar("2", "30000", security="unknown"), _bar("3", "40000", security="unknown")],
        "excessive_concentration": [_bar("1", "20000", share="0.955381"), _bar("1.5", "24000", share="0.955381")],
        "unavailable_exit": [_bar("1", "20000"), _bar("1.5", "24000"), _bar("2", "0")],
        "high_costs": [_bar("1", "20000"), _bar("1.2", "21000")],
        "no_opportunity": [_bar("1", "50", security="unknown") for _ in range(4)],
        "two_positions": [
            {**_bar("1", "20000"), "symbol": "one"},
            {**_bar("1", "20000"), "symbol": "two"},
            {**_bar("1.4", "24000"), "symbol": "one"},
            {**_bar("1.4", "24000"), "symbol": "two"},
            {**_bar("0.7", "12000"), "symbol": "one"},
            {**_bar("1.2", "22000"), "symbol": "two"},
        ],
    }


class PaperBook:
    """Isolated virtual book. It does not touch the production portfolio."""

    def __init__(self, profile: str) -> None:
        self.profile = profile
        self.cash = PORTFOLIO_USD
        self.positions: list[dict[str, Any]] = []
        self.realized = Decimal("0")
        self.peak = PORTFOLIO_USD
        self.day_loss = Decimal("0")
        self.emergency = False
        self.events: list[dict[str, Any]] = []
        self.rejected: list[str] = []

    def equity(self, price: Decimal) -> Decimal:
        marked = sum((Decimal(item["quantity"]) * price for item in self.positions), Decimal("0"))
        return self.cash + marked

    def snapshot(self) -> dict[str, Any]:
        return {
            "cash": format(self.cash, "f"),
            "positions": json.loads(json.dumps(self.positions)),
            "realized": format(self.realized, "f"),
            "emergency": self.emergency,
        }

    def restore(self, snapshot: dict[str, Any]) -> None:
        self.cash = Decimal(snapshot["cash"])
        self.positions = snapshot["positions"]
        self.realized = Decimal(snapshot["realized"])
        self.emergency = bool(snapshot["emergency"])


def _costs_for(name: str) -> dict[str, Any] | None:
    if name == "high_costs":
        return HIGH_COST
    if name in {"unknown_security", "no_opportunity"}:
        return None
    return CONSERVATIVE_SYNTHETIC


def simulate_profile(profile: str, name: str, bars: list[dict[str, Any]]) -> dict[str, Any]:
    book = PaperBook(profile)
    settings = PROFILES[profile]
    assumptions = _costs_for(name)
    peak = PORTFOLIO_USD
    max_drawdown = Decimal("0")
    for index, bar in enumerate(bars):
        price = Decimal(bar["price_usd"])
        reserve = Decimal(bar["reserve_usd"])
        equity = book.equity(price)
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)
        if book.day_loss >= PORTFOLIO_USD * settings["daily_loss_fraction"]:
            book.emergency = True
        if book.emergency:
            book.events.append({"bar": index, "action": "EMERGENCY_STOP"})
            continue
        symbol = str(bar.get("symbol") or "asset")
        held = next((item for item in book.positions if item["symbol"] == symbol), None)
        if held is not None:
            _manage_open(book, held, bar, index, assumptions, settings)
        else:
            own = [item for item in bars[: index + 1] if str(item.get("symbol") or "asset") == symbol]
            _consider_entry(book, own, index, assumptions, settings, name, symbol)
        for other in list(book.positions):
            if other["symbol"] != symbol:
                other["bars"] = int(other["bars"]) + 1
    stuck = [item for item in book.positions if item.get("exit_failed")]
    return {
        "label": SYNTHETIC,
        "profile": profile,
        "scenario": name,
        "verified_executable_return": False,
        "trades": sum(1 for event in book.events if event["action"] in {"ENTER", "PARTIAL_EXIT", "FULL_EXIT"}),
        "entries": sum(1 for event in book.events if event["action"] == "ENTER"),
        "cash": format(book.cash, "f"),
        "open_positions": len(book.positions),
        "realized_pnl": format(book.realized, "f"),
        "unrealized_pnl": format(book.equity(Decimal(bars[-1]["price_usd"])) - book.cash - sum(Decimal(item["cost"]) for item in book.positions), "f"),
        "max_drawdown": format(max_drawdown, "f"),
        "failed_exits": len(stuck),
        "emergency_stop": book.emergency,
        "rejected": book.rejected,
        "events": book.events,
        "human_intervention": False,
    }


def _consider_entry(book: PaperBook, history: list[dict[str, Any]], index: int, assumptions: dict[str, Any] | None, settings: dict[str, Any], scenario: str, symbol: str) -> None:
    current = history[-1]
    if current["security"] != "complete" or Decimal(current["largest_account_share"]) > settings["max_token_account_share"]:
        book.rejected.append(f"bar {index}: security or concentration")
        book.events.append({"bar": index, "action": "WAIT", "reason": "security_or_concentration"})
        return
    if assumptions is None or scenario == "high_costs":
        book.rejected.append(f"bar {index}: costs")
        book.events.append({"bar": index, "action": "WAIT", "reason": "costs"})
        return
    if len(book.positions) >= settings["max_positions"]:
        book.events.append({"bar": index, "action": "WAIT", "reason": "position_limit"})
        return
    reserve = Decimal(current["reserve_usd"])
    if reserve < settings["min_reserve_usd"]:
        book.events.append({"bar": index, "action": "WAIT", "reason": "liquidity"})
        return
    size = min(PORTFOLIO_USD * settings["max_position_fraction"], book.cash)
    quote = _round_trip(size, reserve, assumptions, opening_account=False)
    if quote["economically_inefficient"] or size < Decimal("1"):
        book.events.append({"bar": index, "action": "WAIT", "reason": "economically_inefficient"})
        return
    if len(history) < settings["min_observations"]:
        book.events.append({"bar": index, "action": "WAIT", "reason": "not_enough_observations"})
        return
    start = Decimal(history[0]["price_usd"])
    multiple = Decimal(current["price_usd"]) / start
    previous = Decimal(history[-2]["price_usd"]) if len(history) > 1 else start
    if multiple <= 1 or Decimal(current["price_usd"]) <= previous:
        book.events.append({"bar": index, "action": "WAIT", "reason": "momentum"})
        return
    if multiple > settings["max_entry_multiple"]:
        book.rejected.append(f"bar {index}: extended")
        book.events.append({"bar": index, "action": "WAIT", "reason": "extended"})
        return
    entry_cost = Decimal(quote_trade(size, reserve, assumptions, opening_account=False)["total_usd"])
    if book.cash < size + entry_cost:
        book.events.append({"bar": index, "action": "WAIT", "reason": "cash"})
        return
    book.cash -= size + entry_cost
    quantity = size / Decimal(current["price_usd"])
    book.positions.append({"symbol": symbol, "quantity": format(quantity, "f"), "entry": current["price_usd"], "entry_reserve": current["reserve_usd"], "cost": format(size + entry_cost, "f"), "bars": 0, "exit_failed": False})
    book.events.append({"bar": index, "action": "ENTER", "reason": "synthetic_policy", "size": format(size, "f")})


def _manage_open(book: PaperBook, position: dict[str, Any], bar: dict[str, Any], index: int, assumptions: dict[str, Any] | None, settings: dict[str, Any]) -> None:
    price = Decimal(bar["price_usd"])
    reserve = Decimal(bar["reserve_usd"])
    position["bars"] = int(position["bars"]) + 1
    entry = Decimal(position["entry"])
    exit_now = False
    partial = False
    reason = "hold"
    if reserve <= 0 or assumptions is None:
        position["exit_failed"] = True
        book.events.append({"bar": index, "action": "EXIT_FAILED", "reason": "unavailable_liquidity_or_unknown_cost", "stop_guaranteed": False})
        return
    entry_reserve = Decimal(position.get("entry_reserve") or "0")
    if reserve < Decimal("100") or (entry_reserve > 0 and reserve < entry_reserve * Decimal("0.5")) or price < entry * Decimal("0.8") or position["bars"] >= 2 and price < entry:
        exit_now = True
        reason = "risk_or_momentum"
    elif price >= entry * Decimal("1.5"):
        partial = True
        reason = "partial_profit"
    elif int(position["bars"]) * 300 >= settings["max_hold_seconds"]:
        exit_now = True
        reason = "max_hold"
    if not exit_now and not partial:
        book.events.append({"bar": index, "action": "HOLD", "reason": reason, "stop_guaranteed": False})
        return
    fraction = Decimal("0.5") if partial else Decimal("1")
    quantity = Decimal(position["quantity"]) * fraction
    gross = quantity * price
    cost = Decimal(quote_trade(gross, reserve, assumptions, opening_account=False)["total_usd"])
    proceeds = gross - cost
    if proceeds <= 0:
        position["exit_failed"] = True
        book.events.append({"bar": index, "action": "EXIT_FAILED", "reason": "costs_consume_proceeds", "stop_guaranteed": False})
        return
    book.cash += proceeds
    basis = Decimal(position["cost"]) * fraction
    pnl = proceeds - basis
    book.realized += pnl
    if pnl < 0:
        book.day_loss += -pnl
    if fraction == 1:
        book.positions.remove(position)
        action = "FULL_EXIT"
    else:
        position["quantity"] = format(Decimal(position["quantity"]) - quantity, "f")
        position["cost"] = format(Decimal(position["cost"]) - basis, "f")
        action = "PARTIAL_EXIT"
    book.events.append({"bar": index, "action": action, "reason": reason, "stop_guaranteed": False})


def run_simulations() -> dict[str, Any]:
    catalog = scenarios()
    results = [simulate_profile(profile, name, bars) for profile in PROFILES for name, bars in catalog.items()]
    restart = PaperBook(DEFAULT_PROFILE)
    restart.cash = Decimal("80")
    restart.positions.append({"quantity": "1", "entry": "1", "cost": "20", "bars": 0, "exit_failed": False})
    restored = PaperBook(DEFAULT_PROFILE)
    restored.restore(restart.snapshot())
    return {
        "label": SYNTHETIC,
        "results": results,
        "profiles_tested": list(PROFILES),
        "entered_without_human": any(item["entries"] > 0 for item in results),
        "exited_without_human": any(any(event["action"] in {"PARTIAL_EXIT", "FULL_EXIT"} for event in item["events"]) for item in results),
        "unknown_security_entries": sum(item["entries"] for item in results if item["scenario"] == "unknown_security"),
        "concentration_entries": sum(item["entries"] for item in results if item["scenario"] == "excessive_concentration"),
        "multiple_positions_opened": any(item["scenario"] == "two_positions" and item["entries"] >= 2 for item in results),
        "quiet_entries": sum(item["entries"] for item in results if item["scenario"] == "no_opportunity"),
        "collapse_failed_or_exited": any(item["scenario"] == "liquidity_collapse" and (item["failed_exits"] or item["trades"]) for item in results),
        "restart_recovered": restored.snapshot() == restart.snapshot(),
        "stop_loss_guarantees_exit": False,
        "production_portfolio_modified": False,
        "orders_created": False,
    }


def validate_ownership_manifest() -> dict[str, Any]:
    """Check the unactivated preview. This does not send the requests."""

    manifest = ownership_manifest()
    names = {name for name, _kind, _size in OFFICIAL_POOL_FIELDS}
    finding = investigate_freg_account()
    pool_request = manifest["requests"][0]
    account_request = manifest["requests"][1]
    return {
        "activated": manifest["activated"] is False,
        "provider_requests_sent": 0,
        "manifest_sha256": manifest["manifest_sha256"],
        "one_pool_account_decodes_both_vaults": {"pool_base_token_account", "pool_quote_token_account"} <= names,
        "pool_request_method": pool_request["method"],
        "pool_request_encoding": pool_request["params"][1]["encoding"],
        "token_account_encoding": account_request["params"][1]["encoding"],
        "unknown_account_stays_in_concentration": finding["classification"] == UNKNOWN_OWNERSHIP and finding["excluded_from_concentration"] is False,
        "exact_evidence_required_before_exclusion": [
            "Pool account bytes that decode pool_base_token_account and pool_quote_token_account.",
            "A token-account address equal to one of those vaults, before calling it a vault.",
            "A token-account address equal to a recorded burn address, before calling it burned.",
            "jsonParsed owner of the token account.",
            "A separate owner-account read showing executable before calling that owner a program.",
            "No exclusion while any of those checks is missing.",
        ],
        "executed": False,
    }


def stored_freg_early_detection() -> dict[str, Any]:
    """Walk the stored Stage 47C series one checkpoint at a time."""

    evidence = Path(__file__).resolve().parents[2] / "data" / "stage47c_offline" / "evidence"
    series = load_pool_series(evidence).get(FREG_POOL, [])
    rows = []
    for index, _observation in enumerate(series):
        history = series[: index + 1]
        current = history[-1]
        security = _security_at_checkpoint(evidence, FREG_POOL, str(current.get("file") or ""))
        decision = evaluate_checkpoint(history, security, DEFAULT_PROFILE, news_match=False)
        opportunity = decision["opportunity"]
        rows.append(
            {
                "file": current.get("file"),
                "observations_used": len(history),
                "token_quality": opportunity["token_quality"],
                "early_momentum": opportunity["early_momentum"],
                "entry_attractiveness": opportunity["entry_attractiveness"],
                "price_extension": opportunity["price_extension"],
                "liquidity_stability": opportunity["liquidity_stability"],
                "security_confidence": opportunity["security_confidence"],
                "execution_readiness": opportunity["execution_readiness"],
                "decision": decision["decision"],
                "uses_future_outcome": False,
            }
        )
    signal = next((row for row in rows if row["entry_attractiveness"] >= 60 and row["early_momentum"] >= 55 and row["price_extension"] < 100), None)
    return {
        "pool": FREG_POOL,
        "source": "stored_stage47c" if rows else "NO_STORED_SERIES",
        "checkpoints": rows,
        "earliest_research_signal": None if signal is None else signal["file"],
        "earliest_execution_ready_checkpoint": next((row["file"] for row in rows if row["execution_readiness"] > 0), None),
        "no_checkpoint_before_first_stored_file": True,
        "look_ahead": False,
        "strategy_refit_to_this_token": False,
        "note": "A signal can appear only on a stored file. Missing minutes between files are not filled in.",
    }


def _sha256_payload(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _ownership_summary() -> dict[str, Any]:
    path = isolated_stage49_dir() / "ownership_evidence" / "summary.json"
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def current_ownership_observation() -> dict[str, Any]:
    """Read the saved Stage 49A.3 responses. This does not send a request."""

    from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM
    from app.services.pumpswap_official_pool_layout import POOL_ACCOUNT_NEW_SIZE, POOL_SIZE, decode_official_pool, pump_pool_authority_pda
    from app.services.pumpswap_pool_layout import pool_account_bytes

    summary = _ownership_summary()
    evidence = isolated_stage49_dir() / "ownership_evidence"
    pool_path = evidence / "request-1.json"
    token_path = evidence / "request-2.json"
    if not summary or not pool_path.is_file() or not token_path.is_file():
        return {
            "available": False,
            "requests_sent": int(summary.get("requests_sent") or 0),
            "current_owner_proves_historical_owner": False,
            "current_security_decision": "REQUEST_MORE_EVIDENCE",
            "execution_ready": False,
        }
    pool_body = json.loads(pool_path.read_text(encoding="utf-8")).get("body")
    token_body = json.loads(token_path.read_text(encoding="utf-8")).get("body")
    pool_value = (pool_body.get("result") or {}).get("value") if isinstance(pool_body, dict) else None
    decoded = decode_official_pool(pool_account_bytes(pool_value if isinstance(pool_value, dict) else None))
    fields = decoded.get("fields") if isinstance(decoded.get("fields"), dict) else {}
    token_value = (token_body.get("result") or {}).get("value") if isinstance(token_body, dict) else None
    parsed: dict[str, Any] = {}
    if isinstance(token_value, dict):
        try:
            parsed = token_value["data"]["parsed"]["info"]
        except (TypeError, KeyError):
            parsed = {}
    amount = (parsed.get("tokenAmount") or {}).get("amount") if isinstance(parsed, dict) else None
    stored_amount = None
    stored_path = Path(__file__).resolve().parents[2] / "data" / "stage47d_offline" / "evidence" / f"security-{FREG_POOL}-getTokenLargestAccounts.json"
    if stored_path.is_file():
        stored_body = json.loads(stored_path.read_text(encoding="utf-8")).get("body")
        stored_rows = (stored_body.get("result") or {}).get("value") if isinstance(stored_body, dict) else None
        if isinstance(stored_rows, list) and stored_rows and isinstance(stored_rows[0], dict):
            stored_amount = stored_rows[0].get("amount")
    base_mint = fields.get("base_mint")
    authority = pump_pool_authority_pda(base_mint) if isinstance(base_mint, str) else None
    base_vault = fields.get("pool_base_token_account")
    quote_vault = fields.get("pool_quote_token_account")
    owner = parsed.get("owner") if isinstance(parsed, dict) else None
    records = summary.get("records") if isinstance(summary.get("records"), list) else []
    return {
        "available": True,
        "result_class": "CURRENT_OBSERVATION",
        "manifest_sha256": summary.get("manifest_sha256"),
        "hash_matched": summary.get("hash_matched") is True,
        "requests_sent": int(summary.get("requests_sent") or 0),
        "retries": int(summary.get("retries") or 0),
        "fallback_provider": False,
        "endpoint": summary.get("endpoint"),
        "http_status": [item.get("http_status") for item in records if isinstance(item, dict)],
        "provider_slots": [item.get("provider_slot") for item in records if isinstance(item, dict)],
        "retrieved_at": [item.get("retrieved_at") for item in records if isinstance(item, dict)],
        "pool_program_owner": pool_value.get("owner") if isinstance(pool_value, dict) else None,
        "pool_program_matches_pumpswap": isinstance(pool_value, dict) and pool_value.get("owner") == PUMPSWAP_PROGRAM,
        "pool_decode_status": decoded.get("status"),
        "pool_reject_reason": decoded.get("reject_reason"),
        "pool_data_len": decoded.get("data_len"),
        "documented_prefix_bytes": POOL_SIZE,
        "known_newer_account_size": POOL_ACCOUNT_NEW_SIZE,
        "uninterpreted_trailing_bytes": decoded.get("unknown_trailing_bytes"),
        "layout_fully_accepted": decoded.get("reject_reason") is None,
        "canonical_pump_pool": decoded.get("canonical_pump_pool"),
        "pool_authority_pda_for_decoded_base_mint": authority,
        "decoded_creator": fields.get("creator"),
        "decoded_base_mint": base_mint,
        "decoded_quote_mint": fields.get("quote_mint"),
        "decoded_coin_creator": fields.get("coin_creator"),
        "prefix_decoded_base_vault": base_vault,
        "prefix_decoded_quote_vault": quote_vault,
        "creator_fee_bps_field": fields.get("creator_fee_bps"),
        "accrued_protocol_fees_field": fields.get("protocol_fees"),
        "accrued_creator_fees_field": fields.get("creator_fees"),
        "fee_fields_are_rates": False,
        "token_account": FREG_ACCOUNT,
        "token_account_mint": parsed.get("mint") if isinstance(parsed, dict) else None,
        "token_account_wallet_owner": owner,
        "token_account_program_owner": token_value.get("owner") if isinstance(token_value, dict) else None,
        "token_account_amount": amount,
        "stored_stage47d_amount": stored_amount,
        "raw_amount_matches_stored_stage47d": amount is not None and amount == stored_amount,
        "current_supply_reread": False,
        "token_account_equals_prefix_base_vault": base_vault == FREG_ACCOUNT,
        "token_account_equals_prefix_quote_vault": quote_vault == FREG_ACCOUNT,
        "owner_account_was_read": False,
        "owner_is_decoded_pool_creator": owner == fields.get("creator"),
        "classification": UNKNOWN_OWNERSHIP,
        "assumed_developer": False,
        "assumed_pool_vault": False,
        "current_security_decision": "BLOCK_ENTRY",
        "current_security_reason": "The current token-account owner address is known. The account is not either prefix-decoded vault and is not a recorded burn address. The owner account itself was not read, so its beneficial class stays UNKNOWN_OWNERSHIP. The raw balance matches the stored Stage 47D amount, but supply was not read again, so the current share is not a new measurement. Unresolved concentration from the stored sample remains above the 20% entry block.",
        "historical_stage47c_decision": "REQUEST_MORE_EVIDENCE",
        "historical_stage47d_decision": "BLOCK_ENTRY",
        "historical_files_rewritten": False,
        "current_owner_proves_historical_owner": False,
        "execution_ready": False,
        "orders_enabled": False,
    }


def ownership_followup_manifest() -> dict[str, Any]:
    """One unread owner-account lookup. This function does not send it."""

    observation = current_ownership_observation()
    owner = observation.get("token_account_wallet_owner")
    payload: dict[str, Any] = {
        "campaign_id": "stage49a3-owner-account-preview",
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "activated": False,
        "provider_requests_sent": 0,
        "retries": 0,
        "fallback_providers": False,
        "endpoint": "https://api.mainnet-beta.solana.com",
        "current_owner_proves_historical_owner": False,
        "requests": [],
        "max_requests": 0,
    }
    if isinstance(owner, str) and owner:
        payload["requests"] = [
            {
                "method": "getAccountInfo",
                "params": [owner, {"encoding": "base64"}],
                "purpose": "Read whether the current controlling owner of GW9KbcUq6jLS32YT5Y1YGRbffK95Q5XvyssvSs3hWLNx is an executable account. A current result does not prove historical ownership.",
            }
        ]
        payload["max_requests"] = 1
    encoded = {key: value for key, value in payload.items() if key != "manifest_sha256"}
    payload["manifest_sha256"] = _sha256_payload(encoded)
    return payload


def execution_cost_manifest() -> dict[str, Any]:
    """Bounded read-only cost manifest. Importing or calling it sends nothing."""

    from app.services.pumpswap_feeconfig_layout import pump_amm_fee_config_pda, pump_bonding_fee_config_pda
    from app.services.pumpswap_liquidity import SPL_TOKEN_ACCOUNT_SIZE
    from app.services.stage47_worker import GECKO_MULTI, SOLANA_RPC

    observation = current_ownership_observation()
    amm_pda, _amm_bump = pump_amm_fee_config_pda()
    bonding_pda, _bonding_bump = pump_bonding_fee_config_pda()
    base_vault = observation.get("prefix_decoded_base_vault")
    quote_vault = observation.get("prefix_decoded_quote_vault")
    requests: list[dict[str, Any]] = [
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": SOLANA_RPC,
            "rpc_method": "getAccountInfo",
            "params": [amm_pda, {"encoding": "base64"}],
            "max_count": 1,
            "purpose": "Read the PumpSwap global fee-config account.",
            "evidence_class": "DOCUMENTED_SCHEDULE",
            "pool_specific": False,
        },
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": SOLANA_RPC,
            "rpc_method": "getAccountInfo",
            "params": [bonding_pda, {"encoding": "base64"}],
            "max_count": 1,
            "purpose": "Read the Pump.fun bonding-curve fee-config account. This is not a PumpSwap swap fee.",
            "evidence_class": "DOCUMENTED_SCHEDULE",
            "pool_specific": False,
        },
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": SOLANA_RPC,
            "rpc_method": "getTokenAccountBalance",
            "params": [base_vault],
            "max_count": 1,
            "purpose": "Read the prefix-decoded base vault balance. The pool layout still has uninterpreted trailing bytes.",
            "evidence_class": "CURRENT_POOL_OBSERVATION",
            "pool_specific": True,
        },
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": SOLANA_RPC,
            "rpc_method": "getTokenAccountBalance",
            "params": [quote_vault],
            "max_count": 1,
            "purpose": "Read the prefix-decoded quote vault balance. The pool layout still has uninterpreted trailing bytes.",
            "evidence_class": "CURRENT_POOL_OBSERVATION",
            "pool_specific": True,
        },
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": SOLANA_RPC,
            "rpc_method": "getRecentPrioritizationFees",
            "params": [],
            "max_count": 1,
            "purpose": "Estimate recent prioritization fees. This is not an incurred swap fee and is not a method the runner currently calls.",
            "evidence_class": "ESTIMATE_NOT_INCURRED",
            "pool_specific": False,
        },
        {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": SOLANA_RPC,
            "rpc_method": "getMinimumBalanceForRentExemption",
            "params": [SPL_TOKEN_ACCOUNT_SIZE],
            "max_count": 1,
            "purpose": "Read the rent-exempt minimum for the documented 165-byte SPL token account. This is not a measured historical rent payment.",
            "evidence_class": "RENT_EXEMPT_MINIMUM",
            "pool_specific": False,
        },
        {
            "provider": "gecko",
            "method": "GET",
            "endpoint": GECKO_MULTI + FREG_POOL,
            "max_count": 1,
            "purpose": "Read the current published reserve and price for exit-liquidity context. This is not a swap and not a verified executable quote.",
            "evidence_class": "EXIT_LIQUIDITY_OBSERVATION",
            "pool_specific": True,
        },
    ]
    payload: dict[str, Any] = {
        "campaign_id": "stage49a3-execution-cost-preview",
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "activated": False,
        "provider_requests_sent": 0,
        "retries": 0,
        "fallback_providers": False,
        "follow_redirects": False,
        "requests": requests,
        "max_requests": len(requests),
        "already_retrieved": {
            "pool_account": FREG_POOL,
            "source": "stage49a-ownership-preview request 1",
            "creator_fee_bps_field": observation.get("creator_fee_bps_field"),
            "accrued_protocol_fees_field": observation.get("accrued_protocol_fees_field"),
            "accrued_creator_fees_field": observation.get("accrued_creator_fees_field"),
            "these_fields_are_not_lp_or_protocol_rates": True,
        },
        "not_in_this_manifest": {
            "sol_usd_endpoint": "NOT_ESTABLISHED",
            "base_signature_fee": f"DOCUMENTED_{DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS}_LAMPORTS_PER_SIGNATURE",
            "base_signature_source": DOCUMENTED_FEE_PER_SIGNATURE_SOURCE,
            "base_fee_measurement_transaction": False,
            "incurred_priority_fee": "NOT_MEASURED",
            "modeled_price_impact": "COMPUTED_AFTER_RESERVE_EVIDENCE",
        },
    }
    payload["manifest_sha256"] = _sha256_payload({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def sol_usd_manifest() -> dict[str, Any]:
    """One wrapped-SOL price read. It is not part of the seven-request cost manifest."""

    from app.services.pumpswap_sdk_reference import WSOL_MINT

    endpoint = "https://api.geckoterminal.com/api/v2/simple/networks/solana/token_price/" + WSOL_MINT
    payload: dict[str, Any] = {
        "campaign_id": "stage49a4-sol-usd-preview",
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "wallet_connected": False,
        "activated": False,
        "provider_requests_sent": 0,
        "retries": 0,
        "fallback_providers": False,
        "follow_redirects": False,
        "max_requests": 1,
        "separate_from_execution_cost_manifest": "dc0544d30433c0584849b51ed0bffc984643c604902f6951b0afdba23d822bfd",
        "requests": [
            {
                "provider": "gecko",
                "method": "GET",
                "endpoint": endpoint,
                "max_count": 1,
                "purpose": "Read one wrapped-SOL USD print for paper conversion of lamport fees. This is not a swap quote.",
                "evidence_class": "SOL_USD_PRINT",
                "pool_specific": False,
            }
        ],
    }
    payload["manifest_sha256"] = _sha256_payload({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


_STRATEGY_SLIPPAGE_BPS = Decimal("50")


def _evidence_spec(record: dict[str, Any]) -> dict[str, Any]:
    nested = record.get("request") if isinstance(record.get("request"), dict) else {}
    params = record.get("params") if "params" in record else nested.get("params")
    return {
        "rpc_method": record.get("rpc_method") or nested.get("rpc_method"),
        "endpoint": record.get("endpoint") or nested.get("endpoint"),
        "params": params,
        "method": record.get("method") or nested.get("method"),
    }


def _evidence_body(record: dict[str, Any]) -> dict[str, Any]:
    response = record.get("response")
    if isinstance(response, dict) and isinstance(response.get("body"), dict):
        return response["body"]
    return response if isinstance(response, dict) else {}


def _evidence_rows(records: list[dict[str, Any]] | None, *, rpc_method: str | None = None, endpoint: str | None = None) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    rows = []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        spec = _evidence_spec(record)
        if rpc_method is not None and spec["rpc_method"] != rpc_method:
            continue
        if endpoint is not None and spec["endpoint"] != endpoint:
            continue
        rows.append((spec, _evidence_body(record)))
    return rows


def evidence_paper_cost(records: list[dict[str, Any]] | None, *, pool: str, size: Decimal, reserve_usd: Any = None) -> dict[str, Any]:
    """Build a paper quote from stored reads. Missing critical evidence stays UNKNOWN and blocks entry."""

    from app.services.pumpswap_feeconfig_layout import PUMP_FEE_PROGRAM_ID, inspect_fee_config, pump_amm_fee_config_pda, pump_bonding_fee_config_pda
    from app.services.pumpswap_sdk_reference import WSOL_MINT
    from app.services.stage47_worker import GECKO_MULTI

    missing: list[str] = []
    observation = current_ownership_observation()
    amm_pda, _amm_bump = pump_amm_fee_config_pda()
    bonding_pda, _bonding_bump = pump_bonding_fee_config_pda()
    sol_endpoint = sol_usd_manifest()["requests"][0]["endpoint"]
    pool_endpoint = GECKO_MULTI + pool
    fees = None
    fee_source = "MISSING"
    if pool != FREG_POOL:
        missing.append("pool_specific_evidence")
    elif observation.get("canonical_pump_pool") is not False:
        missing.append("pumpswap_fee_bps")
        fee_source = "CANONICAL_TIER_UNRESOLVED"
    else:
        amm_rows = [row for row in _evidence_rows(records, rpc_method="getAccountInfo") if isinstance(row[0]["params"], list) and row[0]["params"] and row[0]["params"][0] == amm_pda]
        account = ((amm_rows[0][1].get("result") or {}) if amm_rows else {}).get("value") if amm_rows else None
        decoded = inspect_fee_config(account if isinstance(account, dict) else None, expected_address=amm_pda)
        flat = (decoded.get("fields") or {}).get("flat_fees")
        if decoded.get("status") == "INSPECTED" and decoded.get("owner") == PUMP_FEE_PROGRAM_ID and flat is not None:
            fees = flat
            fee_source = "AMM_FLAT_FEES_NON_CANONICAL_POOL"
        else:
            missing.append("pumpswap_fee_bps")
    bonding_rows = [row for row in _evidence_rows(records, rpc_method="getAccountInfo") if isinstance(row[0]["params"], list) and row[0]["params"] and row[0]["params"][0] == bonding_pda]
    if not bonding_rows or "result" not in bonding_rows[0][1]:
        missing.append("bonding_fee_config_read")
    sol = None
    sol_rows = _evidence_rows(records, endpoint=sol_endpoint)
    if sol_rows:
        prices = ((sol_rows[-1][1].get("data") or {}).get("attributes") or {}).get("token_prices")
        if isinstance(prices, dict):
            sol = _decimal_cost(prices.get(WSOL_MINT))
    if sol is None or sol <= 0:
        missing.append("sol_usd")
        sol = None
    base_vault = observation.get("prefix_decoded_base_vault")
    quote_vault = observation.get("prefix_decoded_quote_vault")
    vault_rows = _evidence_rows(records, rpc_method="getTokenAccountBalance")
    seen_vaults = set()
    for spec, body in vault_rows:
        params = spec["params"] if isinstance(spec["params"], list) else []
        amount = ((body.get("result") or {}).get("value") or {}).get("amount") if isinstance(body.get("result"), dict) else None
        if params and str(amount or "").isdigit():
            seen_vaults.add(params[0])
    if pool == FREG_POOL and (base_vault not in seen_vaults or quote_vault not in seen_vaults):
        missing.append("vault_balances")
    evidence_reserve = None
    gecko_rows = _evidence_rows(records, endpoint=pool_endpoint)
    if gecko_rows:
        data = gecko_rows[-1][1].get("data")
        attributes = data[0].get("attributes") if isinstance(data, list) and data and isinstance(data[0], dict) else {}
        evidence_reserve = _decimal_cost((attributes or {}).get("reserve_in_usd"))
    current_reserve = _decimal_cost(reserve_usd)
    if evidence_reserve is None or evidence_reserve <= 0 or current_reserve is None or current_reserve <= 0:
        missing.append("reserve_usd")
    reserve = current_reserve if current_reserve is not None and current_reserve > 0 else evidence_reserve
    priority = None
    priority_source = "MISSING"
    priority_rows = _evidence_rows(records, rpc_method="getRecentPrioritizationFees")
    samples = priority_rows[-1][1].get("result") if priority_rows else None
    if isinstance(samples, list) and samples and all(isinstance(item, dict) and isinstance(item.get("prioritizationFee"), int) for item in samples):
        if all(int(item["prioritizationFee"]) == 0 for item in samples):
            priority = Decimal("0")
            priority_source = "ZERO_RATE_SENSITIVITY_ESTIMATE"
        else:
            missing.append("priority_fee_usd")
            priority_source = "POSITIVE_SAMPLE_WITHOUT_SINGLE_POOL_COMPUTE_LIMIT"
    else:
        missing.append("priority_fee_usd")
    rent_usd = UNKNOWN
    rent_rows = _evidence_rows(records, rpc_method="getMinimumBalanceForRentExemption")
    rent_lamports = rent_rows[-1][1].get("result") if rent_rows else None
    if sol is not None and isinstance(rent_lamports, int):
        rent_usd = format(sol * Decimal(rent_lamports) / Decimal("1000000000"), "f")
    failed = UNKNOWN if sol is None or priority is None else format(sol * Decimal(DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS) / Decimal("1000000000") + priority, "f")
    unique_missing = list(dict.fromkeys(missing))
    blocked = {
        "status": UNKNOWN,
        "verified": False,
        "verified_execution": False,
        "entry_supported": False,
        "permanent_cost_usd": UNKNOWN,
        "failed_attempt_usd": failed,
        "impact_within_tolerance": False,
        "missing_critical": unique_missing,
        "fee_source": fee_source,
        "recoverable_rent_usd": rent_usd,
        "rent_counted_as_permanent_cost": False,
        "slippage_counted_as_cost": False,
        "slippage_tolerance_source": "STRATEGY_LIMIT_NOT_OBSERVED",
        "synthetic_cost_model_used": False,
        "result_class": "GENUINE_DATA_PAPER",
        "orders_enabled": False,
        "wallet_connected": False,
        "priority_fee_source": priority_source,
        "priority_fee_guarantees_future_samples": False,
        "priority_fee_is_incurred_transaction_fee": False,
        "compute_unit_limit": "NOT_ESTABLISHED",
    }
    if unique_missing or fees is None or sol is None or priority is None or reserve is None or size <= 0:
        return blocked
    assumptions = {
        "label": "genuine-evidence",
        "dex_fee_bps_per_side": Decimal(fees.lp_fee_bps),
        "protocol_fee_bps_per_side": Decimal(fees.protocol_fee_bps),
        "creator_fee_bps_per_side": Decimal(fees.creator_fee_bps),
        "slippage_tolerance_bps": _STRATEGY_SLIPPAGE_BPS,
        "priority_fee_usd": priority,
        "assumed_sol_usd": sol,
        "signatures_per_attempt": 1,
        "new_account_sol": Decimal("0"),
    }
    quote = quote_trade(size, reserve, assumptions, opening_account=False)
    supported = quote.get("impact_within_tolerance") is True and quote.get("permanent_cost_usd") not in (None, UNKNOWN)
    quote.update(
        {
            "status": "GENUINE_EVIDENCE" if supported else UNKNOWN,
            "verified": False,
            "verified_execution": False,
            "entry_supported": supported,
            "missing_critical": [] if supported else ["impact_outside_tolerance"],
            "fee_source": fee_source,
            "recoverable_rent_usd": rent_usd,
            "slippage_tolerance_source": "STRATEGY_LIMIT_NOT_OBSERVED",
            "synthetic_cost_model_used": False,
            "result_class": "GENUINE_DATA_PAPER",
            "orders_enabled": False,
            "wallet_connected": False,
            "priority_fee_source": priority_source,
            "priority_fee_guarantees_future_samples": False,
            "priority_fee_is_incurred_transaction_fee": False,
            "compute_unit_limit": "NOT_ESTABLISHED",
            "sol_price_is_assumed": False,
        }
    )
    if pool == FREG_POOL:
        historical = freg_historical_liquidity()
        if historical.get("blocks_entry") is True:
            quote["sensitivity_permanent_cost_usd"] = quote.get("permanent_cost_usd")
            quote["permanent_cost_usd"] = UNKNOWN
            quote["entry_supported"] = False
            quote["executable_quote"] = False
            quote["liquidity"] = historical
            quote["missing_critical"] = ["historical_freg_liquidity"]
            quote["status"] = UNKNOWN
    return quote


def classify_liquidity(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """Compare a published reserve with vault balances. A discrepancy is not a rug-pull finding."""

    if not isinstance(snapshot, dict):
        return {
            "classification": "MISSING_LIQUIDITY",
            "applies": False,
            "blocks_entry": False,
            "rug_pull": False,
            "disagreement": False,
            "applies_to_other_candidates": False,
        }
    provider = _decimal_cost(snapshot.get("provider_reserve_usd"))
    vault = _decimal_cost(snapshot.get("vault_reserve_usd"))
    noncomparable = snapshot.get("provider_reserve_is_not_real_liquidity") is True
    disagreement = False
    if provider is not None and vault is not None and not noncomparable:
        baseline = max(abs(provider), abs(vault), Decimal("1"))
        disagreement = abs(provider - vault) / baseline > Decimal("0.25")
    verified_identity = all(
        snapshot.get(flag) is True
        for flag in (
            "pool_identity_verified",
            "base_mint_verified",
            "quote_mint_verified",
            "vault_addresses_verified",
            "decimals_verified",
            "layout_applicable",
            "reserve_valuation_supported",
        )
    )
    if snapshot.get("timestamps_compatible") is False:
        classification = "STALE_LIQUIDITY"
    elif snapshot.get("vault_addresses_verified") is not True or snapshot.get("layout_applicable") is not True:
        classification = "UNVERIFIED_VAULT_IDENTITY"
    elif vault is None or snapshot.get("reserve_valuation_supported") is not True or (provider is None and not noncomparable):
        classification = "MISSING_LIQUIDITY"
    elif disagreement or not verified_identity:
        classification = "LIQUIDITY_DISCREPANCY" if disagreement else "MISSING_LIQUIDITY"
    elif snapshot.get("timestamps_compatible") is not True:
        classification = "UNKNOWN_LIQUIDITY_FRESHNESS"
    else:
        classification = "VERIFIED_LIQUIDITY"
    blocks = classification != "VERIFIED_LIQUIDITY"
    return {
        "classification": classification,
        "applies": True,
        "blocks_entry": blocks,
        "rug_pull": False,
        "disagreement": disagreement,
        "disagreement_classification": "LIQUIDITY_DISCREPANCY" if disagreement else None,
        "provider_reserve_usd": None if provider is None else format(provider, "f"),
        "vault_reserve_usd": None if vault is None else format(vault, "f"),
        "reserve_measures_comparable": not noncomparable,
        "external_reserve_authorizes_entry": not noncomparable,
        "applies_to_other_candidates": snapshot.get("applies_to_other_candidates") is True,
        "historical_case": snapshot.get("historical_case") is True,
    }


def freg_historical_liquidity() -> dict[str, Any]:
    """The stored freg pool blocks entry. It does not qualify any other candidate."""

    observation = current_ownership_observation()
    result = classify_liquidity(
        {
            "pool_identity_verified": observation.get("layout_fully_accepted") is True,
            "base_mint_verified": observation.get("layout_fully_accepted") is True,
            "quote_mint_verified": observation.get("layout_fully_accepted") is True,
            "vault_addresses_verified": observation.get("layout_fully_accepted") is True,
            "decimals_verified": observation.get("layout_fully_accepted") is True,
            "layout_applicable": observation.get("layout_fully_accepted") is True,
            "timestamps_compatible": None,
            "reserve_valuation_supported": False,
            "provider_reserve_usd": "68816.0215",
            "vault_reserve_usd": "0.000001614",
            "historical_case": True,
            "applies_to_other_candidates": False,
        }
    )
    result["pool"] = FREG_POOL
    result["security_decision"] = observation.get("current_security_decision")
    result["beneficial_ownership"] = "UNKNOWN_OWNERSHIP"
    result["controlling_account_class"] = "NATIVE_SYSTEM_ACCOUNT"
    result["applicable_swap_fee"] = UNKNOWN
    result["exit_liquidity"] = UNKNOWN
    result["used_for_unrelated_candidates"] = False
    return result


def _bonding_curve_paper_cost(row: dict[str, Any], *, pool: str, size: Decimal, liquidity: dict[str, Any] | None) -> dict[str, Any]:
    """Price a bonding curve from its integer reserves. PumpSwap impact is not used."""

    from app.services.pump_bonding_curve import quote_buy_and_sell

    missing: list[str] = []
    curve = row.get("bonding_curve") if isinstance(row.get("bonding_curve"), dict) else None
    if row.get("pool") != pool or not isinstance(curve, dict):
        missing.append("bonding_curve")
    fees = row.get("fee_bps") if isinstance(row.get("fee_bps"), dict) else None
    protocol_bps = creator_bps = None
    if not isinstance(fees, dict) or fees.get("lp_fee_applies") is True:
        missing.append("applicable_fee_bps")
    else:
        for name in ("dex", "protocol", "creator"):
            value = fees.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0 or (name == "dex" and value != 0):
                missing.append("applicable_fee_bps")
                protocol_bps = creator_bps = None
                break
        else:
            protocol_bps = int(fees["protocol"])
            creator_bps = int(fees["creator"])
    sol = _decimal_cost(row.get("sol_usd"))
    if sol is None or sol <= 0:
        missing.append("sol_usd")
        sol = None
    samples = row.get("priority_samples")
    priority = None
    priority_source = "MISSING"
    if isinstance(samples, list) and samples and all(isinstance(item, int) and not isinstance(item, bool) for item in samples):
        if all(item == 0 for item in samples):
            priority = Decimal("0")
            priority_source = "ZERO_RATE_SENSITIVITY_ESTIMATE"
        else:
            missing.append("priority_fee_usd")
            priority_source = "POSITIVE_SAMPLE_WITHOUT_SINGLE_POOL_COMPUTE_LIMIT"
    else:
        missing.append("priority_fee_usd")
    snapshot = liquidity if isinstance(liquidity, dict) else row.get("liquidity") if isinstance(row.get("liquidity"), dict) else None
    liquidity_result = classify_liquidity(snapshot)
    if liquidity_result.get("classification") != "VERIFIED_LIQUIDITY":
        missing.append("verified_liquidity")
    quoted = None
    if not missing and isinstance(curve, dict) and sol is not None and protocol_bps is not None and creator_bps is not None and size > 0:
        budget = int(size / sol * Decimal("1000000000"))
        quoted = quote_buy_and_sell(curve, budget_lamports=budget, protocol_bps=protocol_bps, creator_bps=creator_bps)
        if quoted.get("supported") is not True:
            missing.append(str(quoted.get("reason") or "BONDING_CURVE_QUOTE_UNAVAILABLE"))
    unique_missing = list(dict.fromkeys(missing))
    blocked = {
        "status": UNKNOWN,
        "verified": False,
        "verified_execution": False,
        "entry_supported": False,
        "permanent_cost_usd": UNKNOWN,
        "failed_attempt_usd": UNKNOWN,
        "impact_within_tolerance": False,
        "missing_critical": unique_missing,
        "fee_source": "BONDING_CURVE_FEE_CONFIG" if "applicable_fee_bps" not in unique_missing else "MISSING",
        "protocol": "pump_fun_bonding_curve",
        "virtual_reserves_are_withdrawable": False,
        "synthetic_cost_model_used": False,
        "result_class": "GENUINE_DATA_PAPER",
        "orders_enabled": False,
        "wallet_connected": False,
        "priority_fee_source": priority_source,
        "compute_unit_limit": "NOT_ESTABLISHED",
        "liquidity": liquidity_result,
        "used_freg_evidence": False,
    }
    if unique_missing or quoted is None or sol is None or priority is None:
        return blocked
    fee_lamports = int(quoted["buy_protocol_fee"]) + int(quoted["buy_creator_fee"]) + int(quoted["sell_protocol_fee"]) + int(quoted["sell_creator_fee"])
    signature = sol * Decimal(DOCUMENTED_FEE_PER_SIGNATURE_LAMPORTS) / Decimal("1000000000")
    fee_usd = sol * Decimal(fee_lamports) / Decimal("1000000000")
    impact_bps = Decimal(int(quoted["price_impact_bps"]))
    within = impact_bps <= _STRATEGY_SLIPPAGE_BPS
    permanent = fee_usd + signature + priority
    return {
        **blocked,
        "status": "GENUINE_EVIDENCE" if within else UNKNOWN,
        "entry_supported": within,
        "permanent_cost_usd": format(permanent, "f"),
        "failed_attempt_usd": format(signature + priority, "f"),
        "impact_within_tolerance": within,
        "missing_critical": [] if within else ["impact_outside_tolerance"],
        "protocol_fee_usd": format(sol * Decimal(int(quoted["buy_protocol_fee"]) + int(quoted["sell_protocol_fee"])) / Decimal("1000000000"), "f"),
        "creator_fee_usd": format(sol * Decimal(int(quoted["buy_creator_fee"]) + int(quoted["sell_creator_fee"])) / Decimal("1000000000"), "f"),
        "dex_fee_usd": "0",
        "tokens_out": str(quoted["tokens_out"]),
        "sell_proceeds_quote": str(quoted["sell_proceeds_quote"]),
        "break_even_quote_multiple": format(Decimal(str(quoted["break_even_quote_multiple"])), "f"),
        "real_quote_reserves": str(quoted["real_quote_reserves"]),
        "price_impact_bps": format(impact_bps, "f"),
        "slippage_counted_as_cost": False,
        "pumpswap_fee_model_used": False,
    }


def fresh_pool_paper_cost(
    records: dict[str, Any] | None,
    *,
    pool: str,
    size: Decimal,
    reserve_usd: Any = None,
    liquidity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Price a newly collected pool from its own evidence. freg records are not reused."""

    row = records if isinstance(records, dict) else {}
    if row.get("protocol") == "pump_fun_bonding_curve":
        return _bonding_curve_paper_cost(row, pool=pool, size=size, liquidity=liquidity)
    missing: list[str] = []
    if pool in ("", FREG_POOL) or row.get("pool") != pool:
        missing.append("pool_specific_evidence")
    fees = row.get("fee_bps") if isinstance(row.get("fee_bps"), dict) else None
    fee_values: dict[str, Decimal] = {}
    if fees is None:
        missing.append("applicable_fee_bps")
    else:
        for name in ("dex", "protocol", "creator"):
            value = fees.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                missing.append("applicable_fee_bps")
                break
            fee_values[name] = Decimal(value)
    sol = _decimal_cost(row.get("sol_usd"))
    if sol is None or sol <= 0:
        missing.append("sol_usd")
        sol = None
    reserve = _decimal_cost(reserve_usd if reserve_usd not in (None, "", UNKNOWN) else row.get("reserve_usd"))
    if reserve is None or reserve <= 0:
        missing.append("reserve_usd")
        reserve = None
    samples = row.get("priority_samples")
    priority = None
    priority_source = "MISSING"
    if isinstance(samples, list) and samples and all(isinstance(item, int) and not isinstance(item, bool) for item in samples):
        if all(item == 0 for item in samples):
            priority = Decimal("0")
            priority_source = "ZERO_RATE_SENSITIVITY_ESTIMATE"
        else:
            missing.append("priority_fee_usd")
            priority_source = "POSITIVE_SAMPLE_WITHOUT_SINGLE_POOL_COMPUTE_LIMIT"
    else:
        missing.append("priority_fee_usd")
    snapshot = liquidity if isinstance(liquidity, dict) else row.get("liquidity") if isinstance(row.get("liquidity"), dict) else None
    liquidity_result = classify_liquidity(snapshot)
    if liquidity_result.get("classification") != "VERIFIED_LIQUIDITY":
        missing.append("verified_liquidity")
    unique_missing = list(dict.fromkeys(missing))
    blocked = {
        "status": UNKNOWN,
        "verified": False,
        "verified_execution": False,
        "entry_supported": False,
        "permanent_cost_usd": UNKNOWN,
        "failed_attempt_usd": UNKNOWN,
        "impact_within_tolerance": False,
        "missing_critical": unique_missing,
        "fee_source": "FRESH_POOL_EVIDENCE" if "applicable_fee_bps" not in unique_missing else "MISSING",
        "recoverable_rent_usd": UNKNOWN,
        "rent_counted_as_permanent_cost": False,
        "slippage_counted_as_cost": False,
        "slippage_tolerance_source": "STRATEGY_LIMIT_NOT_OBSERVED",
        "synthetic_cost_model_used": False,
        "result_class": "GENUINE_DATA_PAPER",
        "orders_enabled": False,
        "wallet_connected": False,
        "priority_fee_source": priority_source,
        "priority_fee_guarantees_future_samples": False,
        "priority_fee_is_incurred_transaction_fee": False,
        "compute_unit_limit": "NOT_ESTABLISHED",
        "liquidity": liquidity_result,
        "used_freg_evidence": False,
    }
    if unique_missing or sol is None or priority is None or reserve is None or size <= 0 or len(fee_values) != 3:
        return blocked
    assumptions = {
        "label": "fresh-pool-evidence",
        "dex_fee_bps_per_side": fee_values["dex"],
        "protocol_fee_bps_per_side": fee_values["protocol"],
        "creator_fee_bps_per_side": fee_values["creator"],
        "slippage_tolerance_bps": _STRATEGY_SLIPPAGE_BPS,
        "priority_fee_usd": priority,
        "assumed_sol_usd": sol,
        "signatures_per_attempt": 1,
        "new_account_sol": Decimal("0"),
    }
    quote = quote_trade(size, reserve, assumptions, opening_account=False)
    supported = quote.get("impact_within_tolerance") is True and quote.get("permanent_cost_usd") not in (None, UNKNOWN)
    quote.update(
        {
            "status": "GENUINE_EVIDENCE" if supported else UNKNOWN,
            "verified": False,
            "verified_execution": False,
            "entry_supported": supported,
            "missing_critical": [] if supported else ["impact_outside_tolerance"],
            "fee_source": "FRESH_POOL_EVIDENCE",
            "recoverable_rent_usd": UNKNOWN,
            "rent_counted_as_permanent_cost": False,
            "slippage_tolerance_source": "STRATEGY_LIMIT_NOT_OBSERVED",
            "synthetic_cost_model_used": False,
            "result_class": "GENUINE_DATA_PAPER",
            "orders_enabled": False,
            "wallet_connected": False,
            "priority_fee_source": priority_source,
            "priority_fee_guarantees_future_samples": False,
            "priority_fee_is_incurred_transaction_fee": False,
            "compute_unit_limit": "NOT_ESTABLISHED",
            "sol_price_is_assumed": False,
            "liquidity": liquidity_result,
            "used_freg_evidence": False,
        }
    )
    return quote


def _decimal_cost(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value in (None, "", UNKNOWN):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def discovery_interval_comparison() -> dict[str, Any]:
    duration = 7200
    monitors = 2
    gecko_budget = 26
    rows = []
    for interval in (30, 60, 120, 300):
        discoveries = duration // interval
        total = discoveries + monitors
        rows.append(
            {
                "interval_seconds": interval,
                "discoveries_for_full_window": discoveries,
                "monitor_requests": monitors,
                "gecko_requests_for_full_window": total,
                "fits_current_gecko_budget": total <= gecko_budget,
                "max_observation_delay_seconds": interval,
                "covered_seconds_if_capped_at_budget": (gecko_budget - monitors) * interval,
            }
        )
    return {
        "duration_seconds": duration,
        "gecko_budget": gecko_budget,
        "monitors_reserved": monitors,
        "rows": rows,
        "adaptive_within_budget": "Spend part of the same 26 Gecko calls on candidates that already look promising. Twelve discoveries and fourteen monitors stay inside the budget. A 30-second loop cannot cover two hours without a separate budget increase.",
        "executed": False,
    }


def runner_readiness() -> dict[str, Any]:
    proposal = campaign_proposal()
    expected = "22968f1b83536309453cb9a16a51c9f99c6ba00903a2e570bb29a093694135bf"
    return {
        "manifest_sha256": proposal["manifest_sha256"],
        "expected_manifest_sha256": expected,
        "hash_matches_expected": proposal["manifest_sha256"] == expected,
        "activated": proposal["activated"] is False,
        "live_runner_exists": False,
        "dispatch": "PILOT_NOT_ACTIVATED",
        "live_capabilities": {name: False for name in (
            "discover_new_tokens_automatically",
            "prioritize_exceptional_opportunities",
            "collect_security_evidence",
            "verify_holder_ownership",
            "evaluate_wallet_concentration",
            "calculate_position_size",
            "evaluate_trading_economics",
            "enter_simulated_positions",
            "monitor_positions",
            "take_partial_profits",
            "attempt_emergency_exits",
            "recover_after_interruption",
            "respect_provider_budgets",
            "finish_with_zero_trades",
        )},
        "offline_simulator": {
            "scope": "Synthetic bars only. No provider discovery and no production book.",
            "calculate_position_size": True,
            "evaluate_trading_economics": True,
            "enter_simulated_positions": True,
            "monitor_positions": True,
            "take_partial_profits": True,
            "attempt_emergency_exits": True,
            "recover_after_interruption": True,
            "finish_with_zero_trades": True,
            "discover_new_tokens_automatically": False,
        },
        "request_budget_includes_execution_cost_evidence": False,
        "mandatory_security_relaxed": False,
        "zero_trades_is_success": True,
        "orders_enabled": False,
        "wallet_connected": False,
    }


def budget_assessment() -> dict[str, Any]:
    old = {"discovery_interval_seconds": 900, "duration_seconds": 7200, "gecko": 8, "solana_rpc": 8, "news_rss": 4, "combined": 20}
    discovery_slots = old["duration_seconds"] // old["discovery_interval_seconds"]
    return {
        "previous_budget_can_finish_one_eligible_entry": False,
        "reasons": [
            f"A {old['discovery_interval_seconds']}s discovery interval uses {discovery_slots} Gecko calls across {old['duration_seconds']}s, which consumes the entire Gecko budget and leaves no monitor.",
            "A 15-minute discovery gap can miss the first few minutes of a memecoin move. No earlier checkpoint is invented to fill that gap.",
            "One eligible security and ownership check needs the mint, the largest accounts, the pool account, the large token account, and, when the owner is another account, that owner. That is five RPC calls before any fee-config account.",
            "The pool account can show creator_fee_bps. It does not show the current LP or protocol fee rate. Priority fee and the SOL price in USD stay UNKNOWN.",
        ],
        "zero_trades_remain_valid": True,
        "activated": False,
    }


def freg_score_split() -> list[dict[str, Any]]:
    """Show why a flat quality score can stay high while a new entry does not."""

    points = [("discovery", "1", "19664"), ("+5", "1.4987", "23899"), ("+15", "4.126", "39266"), ("+60", "31.448", "64005")]
    history: list[dict[str, Any]] = []
    rows = []
    for label, price, reserve in points:
        history.append({"pool": FREG_POOL, "mint": "freg", "symbol": "freg", "name": "freg", "price_usd": price, "reserve_usd": reserve, "transactions": {"m5": {"buys": 20, "sells": 8, "buyers": 10}}, "file": label})
        decision = evaluate_checkpoint(history, {"available": False, "authorities": UNKNOWN}, DEFAULT_PROFILE, news_match=False)
        opportunity = decision["opportunity"]
        rows.append(
            {
                "checkpoint": label,
                "quality": opportunity["quality"],
                "entry_attractiveness": opportunity["entry_attractiveness"],
                "momentum": opportunity["momentum"],
                "hold_attractiveness": opportunity["hold_attractiveness"],
                "exit_urgency": opportunity["exit_urgency"],
                "security_risk": opportunity["security_risk"],
                "execution_readiness": opportunity["execution_readiness"],
                "decision": decision["decision"],
                "score_is_not_probability": True,
            }
        )
    return rows


def campaign_proposal() -> dict[str, Any]:
    proposal = {
        "campaign_id": "stage49b-prospective-paper",
        "mode": "PAPER_ONLY",
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "revision": "stage49a2",
        "supersedes_budget": {"gecko": 26, "solana_rpc": 6, "news_rss": 4, "social": 0, "combined": 36, "discovery_interval_seconds": 300},
        "duration_seconds": 7200,
        "discovery_interval_seconds": 300,
        "monitor_offsets_seconds": [300, 900],
        "max_pools_fully_verified": 1,
        "budgets": {"gecko": 26, "solana_rpc": 20, "news_rss": 4, "social": 0, "combined": 50},
        "budget_math": "Gecko stays at 24 discoveries plus 2 monitors. RPC adds the mint, three largest-account snapshots, the pool account, up to 10 token-account owner reads, and up to 5 owner-account reads. Unused reads stay unused.",
        "budget_increase_reason": "Six RPC calls can identify one token account. They cannot check the accounts at or above 5% or repeat the holder sample after entry. The cap is 10 token accounts and 5 owners; anything past the cap remains unresolved and blocks entry.",
        "provider_spacing_seconds": 10,
        "strategy": DEFAULT_PROFILE,
        "starting_virtual_usd": "100",
        "portfolio_isolated": True,
        "zero_trades_is_success": True,
        "security_required": ["parsed mint and freeze authorities", "token program", "extensions", "verified owner of any token account above the profile share"],
        "execution_cost_required": ["current pool fee config", "slippage or modeled impact", "priority fee", "base fee in USD at a stated SOL price"],
        "position_limits": {"max_position_fraction": "0.05", "max_positions": 3, "max_total_exposure": "0.20", "daily_loss_fraction": "0.05"},
        "entry_policy": "Balanced thresholds. Extended multiples are not new entries. Unknown security or cost waits.",
        "exit_policy": "Partial profit, momentum or liquidity deterioration, max hold. A stop does not guarantee a fill.",
        "ledger": {"status": "UNUSED", "dispatched": False, "attempt_count": 0},
        "restart": "Reload the isolated book and skip spent ledger keys.",
        "emergency_stop": "Block new entries and record the reason. Do not invent an exit fill.",
        "reporting": "After-cost synthetic or paper results stay labeled and are not verified executable returns until every cost is verified.",
        "still_insufficient_for_a_verified_fill": "LP fee, protocol fee, priority fee, and SOL/USD remain UNKNOWN until a response contains them. This budget does not invent those values.",
        "provider_requests_sent": 0,
    }
    encoded = json.dumps({key: value for key, value in proposal.items() if key != "manifest_sha256"}, sort_keys=True, default=str)
    proposal["manifest_sha256"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return proposal


def dispatch_stage49(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    raise RuntimeError("PILOT_NOT_ACTIVATED")


def compile_stage49_report(dest: Path | None = None) -> dict[str, Any]:
    from app.services.stage49_holder_intel import freg_holder_gate, holder_dashboard_payload, run_adversarial_suite

    target = dest or isolated_stage49_dir()
    sizes = viable_sizes()
    holder_review = freg_holder_gate()
    adversarial = run_adversarial_suite()
    report = {
        "version": STAGE49_VERSION,
        "parent_strategy": STRATEGY_VERSION,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "execution_ready": False,
        "provider_requests_sent": 0,
        "production_portfolio_modified": False,
        "score_split": freg_score_split(),
        "early_detection": stored_freg_early_detection(),
        "cost_coverage": cost_coverage(),
        "viable_sizes": sizes,
        "minimum_viable_positions": minimum_viable_positions(sizes),
        "budget_assessment": budget_assessment(),
        "ownership_validation": validate_ownership_manifest(),
        "holder_review": holder_review,
        "holder_dashboard": holder_dashboard_payload(holder_review),
        "adversarial": {"label": adversarial["label"], "profiles_agree_on_security": adversarial["profiles_agree_on_security"], "aggressive_bypassed_block": adversarial["aggressive_bypassed_block"], "orders_created": False},
        "ownership": investigate_freg_account(),
        "ownership_manifest": ownership_manifest(),
        "simulation": run_simulations(),
        "campaign_proposal": campaign_proposal(),
        "current_ownership": current_ownership_observation(),
        "ownership_followup_manifest": ownership_followup_manifest(),
        "execution_cost_manifest": execution_cost_manifest(),
        "discovery_intervals": discovery_interval_comparison(),
        "runner_readiness": runner_readiness(),
        "virtual_portfolio": {
            "starting_usd": "100",
            "cash": "100",
            "open_positions": 0,
            "realized_pnl": "0",
            "unrealized_pnl": "0",
            "label": "PROSPECTIVE_NOT_STARTED",
            "result_class": "prospective",
        },
        "waiting_reason": "No prospective campaign is authorized. Verified round-trip cost is UNKNOWN.",
        "missing_evidence": [
            "current PumpSwap LP and protocol fee rates",
            "priority fee estimate and any incurred priority fee",
            "SOL price in USD",
            "owner account of the current freg token-account owner",
            "current vault balances and exit liquidity",
        ],
    }
    target.mkdir(parents=True, exist_ok=True)
    (target / "report.json").write_text(json.dumps(report, default=str), encoding="utf-8")
    (target / "request_ledger.json").write_text(json.dumps(report["campaign_proposal"]["ledger"], indent=2) + "\n", encoding="utf-8")
    (target / "ownership_manifest.json").write_text(json.dumps(report["ownership_manifest"], indent=2) + "\n", encoding="utf-8")
    (target / "campaign_proposal.json").write_text(json.dumps(report["campaign_proposal"], indent=2) + "\n", encoding="utf-8")
    (target / "ownership_followup_manifest.json").write_text(json.dumps(report["ownership_followup_manifest"], indent=2) + "\n", encoding="utf-8")
    (target / "execution_cost_manifest.json").write_text(json.dumps(report["execution_cost_manifest"], indent=2) + "\n", encoding="utf-8")
    return report


def research_stage49_payload(root: Path | None = None) -> dict[str, Any]:
    path = (root or isolated_stage49_dir()) / "report.json"
    if not path.is_file():
        observation = current_ownership_observation()
        return {
            "available": False,
            "mode": "PAPER_ONLY",
            "orders_enabled": False,
            "execution_ready": False,
            "current_decision": "WAIT",
            "provider_requests_sent": 0,
            "current_security_decision": observation.get("current_security_decision"),
            "ownership_requests_sent": observation.get("requests_sent", 0),
        }
    report = json.loads(path.read_text(encoding="utf-8"))
    simulation = report.get("simulation") or {}
    results = simulation.get("results") or []
    example = next((item for item in results if item.get("profile") == DEFAULT_PROFILE and item.get("scenario") == "sustained_growth"), {})
    portfolio = report.get("virtual_portfolio") or {}
    viability = (report.get("minimum_viable_positions") or {}).get(DEFAULT_PROFILE) or {}
    medium_existing = (viability.get("smallest_viable_or_wait") or {}).get("medium_existing_account", "WAIT")
    detection = report.get("early_detection") or {}
    latest = (detection.get("checkpoints") or [None])[-1] or {}
    holder = report.get("holder_dashboard") or {}
    observation = report.get("current_ownership") or current_ownership_observation()
    cost = report.get("execution_cost_manifest") or execution_cost_manifest()
    proposal = report.get("campaign_proposal") or {}
    return {
        "available": True,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "execution_ready": False,
        "strategy": DEFAULT_PROFILE,
        "starting_capital": portfolio.get("starting_usd", "100"),
        "virtual_cash": portfolio.get("cash"),
        "open_positions": portfolio.get("open_positions"),
        "minimum_viable_position": medium_existing,
        "permanent_trading_expenses": "UNKNOWN verified. Synthetic permanent costs exclude recoverable rent and do not add slippage tolerance.",
        "recoverable_account_rent": "UNVERIFIED_ASSUMPTION",
        "entry_attractiveness": latest.get("entry_attractiveness"),
        "execution_readiness": latest.get("execution_readiness", 0),
        "missing_evidence": report.get("missing_evidence") or [],
        "realized_pnl": portfolio.get("realized_pnl"),
        "unrealized_pnl": portfolio.get("unrealized_pnl"),
        "drawdown": example.get("max_drawdown"),
        "waiting_reason": report.get("waiting_reason"),
        "estimated_costs": "UNKNOWN verified; synthetic assumptions are labeled separately",
        "synthetic_example": {"scenario": example.get("scenario"), "entries": example.get("entries"), "realized_pnl": example.get("realized_pnl"), "label": SYNTHETIC, "result_class": "synthetic"},
        "historical_entry_attractiveness": latest.get("entry_attractiveness"),
        "historical_result_class": "historical",
        "prospective_result_class": "prospective",
        "rejected_examples": example.get("rejected", [])[:3],
        "score_split": report.get("score_split"),
        "provider_requests_sent": 0,
        "ownership_requests_sent": observation.get("requests_sent", 0),
        "current_security_decision": observation.get("current_security_decision"),
        "current_owner_proves_historical_owner": False,
        "holder_concentration": "UNRESOLVED",
        "provider_budgets": proposal.get("budgets"),
        "strategy_decision": "WAIT",
        "emergency_exit_status": holder.get("emergency_exit_status", "NO_OPEN_PAPER_POSITION"),
        "execution_cost_manifest_sha256": cost.get("manifest_sha256"),
        "execution_cost_manifest_activated": False,
        "execution_cost_requests_sent": 0,
        "collection_triggered": False,
        "historical_results_are_not_this_portfolio": True,
        "holder_intelligence": holder,
    }
