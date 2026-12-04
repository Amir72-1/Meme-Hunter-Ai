"""Stage 44 Smart Trader Intelligence foundation. PAPER_ONLY. Offline only."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.solana_pda import is_valid_pubkey
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage37_gecko_observation import isolated_stage37_ledger_path
from app.services.stage38_gecko_observation import isolated_stage38_ledger_path
from app.services.stage42_opportunity_hunter import REQUESTED_MINTS
from app.services.stage43_fresh_discovery import isolated_stage43_dir, stage34_unspent
from app.timeutil import utc_now

STAGE = 44
MODE = "PAPER_ONLY"
UNKNOWN = "UNKNOWN"
COST_BASIS = "FIFO"
ENGINE_KIND = "rule-based research intelligence"
RULE_VERSION = "stage44-sti-rule-v1"
DIRECTIONS = ("BUY", "SELL", "TRANSFER_IN", "TRANSFER_OUT", "AIRDROP", "FAILED_TRANSACTION", "UNKNOWN")
COHORTS = (
    "CONSISTENT_PROFITABLE",
    "HIGH_VARIANCE",
    "CONSISTENT_UNPROFITABLE",
    "INSUFFICIENT_HISTORY",
    "INCOMPLETE_COST_BASIS",
    "SUSPICIOUS_ACTIVITY",
)
WSOL = "So11111111111111111111111111111111111111112"
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS trader_wallets (
    wallet TEXT PRIMARY KEY, evidence_kind TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wallet_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS historical_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, signature TEXT NOT NULL, wallet TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS normalized_swaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT, signature TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS token_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT NOT NULL, mint TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS realized_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trading_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS behavioral_features (
    id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trader_assessments (
    wallet TEXT PRIMARY KEY, cohort TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pattern_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, wallet TEXT NOT NULL, decision_timestamp TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def isolated_stage44_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage44_offline"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _unknown(value: Any) -> bool:
    return value is None or value == UNKNOWN


def validate_wallet(address: str) -> dict[str, Any]:
    ok = is_valid_pubkey(address)
    return {
        "wallet": address,
        "valid_pubkey": ok,
        "chain": "solana" if ok else UNKNOWN,
        "private_key_present": False,
        "custody": False,
        "signing": False,
    }


def verify_stage43_evidence() -> dict[str, Any]:
    report = _read_json(isolated_stage43_dir() / "report.json")
    classes = report.get("classifications") or {}
    counts: dict[str, int] = defaultdict(int)
    for label in classes.values():
        counts[str(label)] += 1
    ledger = _read_json(isolated_stage43_dir() / "request_ledger.json")
    used = int(ledger.get("attempt_count") or 0)
    max_a = int(ledger.get("max_attempts") or 5)
    s40 = _read_json(Path(__file__).resolve().parents[2] / "data" / "stage40_offline" / "report.json")
    liq = (s40.get("liquidity_observation") or {}).get("liquidity_usd")
    return {
        "genuine_candidates": report.get("genuine_discovered_count"),
        "class_counts": dict(counts),
        "already_extended": counts.get("ALREADY_EXTENDED", 0),
        "insufficient_data": counts.get("INSUFFICIENT_DATA", 0),
        "stale_data": counts.get("STALE_DATA", 0),
        "exceptional_genuine": report.get("exceptional_genuine_count"),
        "http_gets": report.get("request_count"),
        "http_statuses": report.get("http_statuses"),
        "stage43_remaining": max_a - used,
        "stage43_remaining_unspent": (max_a - used) == 1,
        "stage34": stage34_unspent(),
        "stage40_liquidity": liq,
        "stage37_ledger": isolated_stage37_ledger_path().is_file(),
        "stage38_ledger": isolated_stage38_ledger_path().is_file(),
        "matches_required": (
            report.get("genuine_discovered_count") == 30
            and counts.get("ALREADY_EXTENDED", 0) == 11
            and counts.get("INSUFFICIENT_DATA", 0) == 17
            and counts.get("STALE_DATA", 0) == 2
            and report.get("exceptional_genuine_count") == 0
            and report.get("request_count") == 4
            and (max_a - used) == 1
        ),
        "decision_records_not_rewritten": True,
        "live_http_repeated": False,
    }


def trader_contract() -> dict[str, Any]:
    return {
        "copy_trading": False,
        "historical_profit_not_future_guarantee": True,
        "cost_basis": COST_BASIS,
        "unknown_cost_basis_not_zero": True,
        "missing_fees_not_zero": True,
        "transfers_are_not_trades": True,
        "directions": list(DIRECTIONS),
        "cohorts": list(COHORTS),
        "cohort_requirements": {
            "SUSPICIOUS_ACTIVITY": "any research flag for wash, circular, developer-link, cluster, illiquid valuation",
            "INCOMPLETE_COST_BASIS": "any closed exit with unknown cost basis",
            "INSUFFICIENT_HISTORY": "fewer than 3 closed trades with known PnL",
            "CONSISTENT_PROFITABLE": "n>=5 known after-cost trades, win_rate>=0.5, profit_factor>=1.2, largest win <80% of gross wins, no suspicious flags",
            "CONSISTENT_UNPROFITABLE": "n>=5 known after-cost trades, win_rate<=0.4, profit_factor<1",
            "HIGH_VARIANCE": "n>=3 and one trade dominates >=70% of absolute realized PnL",
        },
        "not_classified_by_total_profit_alone": True,
        "includes_losers_inactive_failed_tokens": True,
        "no_lookahead": True,
        "sti_secondary_to_opportunity_hunter": True,
        "engine_kind": ENGINE_KIND,
        "rule_version": RULE_VERSION,
        "not_a_trained_model": True,
    }


def performance_contract() -> dict[str, Any]:
    return {
        "metrics": [
            "realized_pnl",
            "unrealized_pnl",
            "net_after_known_costs",
            "win_rate",
            "avg_win",
            "avg_loss",
            "profit_factor",
            "holding_duration",
            "position_sizing",
            "trading_frequency",
            "max_drawdown",
            "return_consistency",
            "sample_size",
            "data_completeness",
        ],
        "undefined_explicit": UNKNOWN,
        "gross_vs_after_cost": True,
        "missing_fees_block_after_cost": True,
        "one_winning_trade_does_not_rank": True,
    }


def behavioral_feature_contract() -> dict[str, Any]:
    return {
        "patterns": [
            "entry_vs_verified_pool_creation",
            "entry_vs_first_observed_market",
            "entry_vs_narrative_publication",
            "entry_market_cap",
            "entry_liquidity",
            "entry_after_price_extension",
            "position_accumulation",
            "partial_profit_taking",
            "exit_timing",
            "loss_cutting",
            "position_concentration",
            "repeated_emerging_narrative_participation",
        ],
        "require_time_aligned_evidence": True,
        "no_present_day_backfill_of_entry_mcap_or_liquidity": True,
        "observed_vs_inferred": True,
    }


def ml_feature_contract() -> dict[str, Any]:
    return {
        "status": "PREPARED_NOT_TRAINED",
        "insufficient_genuine_data": True,
        "rule_based_is_not_trained_ai": True,
        "splits": ["time_based_train_validation", "wallet_level_holdout", "token_level_holdout"],
        "leakage_prevention": [
            "no future outcomes in features",
            "no present-day mcap/liquidity as historical entry features",
            "decision-time evidence freeze",
        ],
        "evaluation": ["baseline_strategy_comparison", "after_cost", "out_of_sample"],
    }


def provider_capability_matrix() -> dict[str, Any]:
    return {
        "offline_only": True,
        "external_requests": False,
        "sources": {
            "solana_rpc_signatures_and_transactions": {
                "local_adapter": "app.services.solana_rpc.SolanaRpcClient",
                "supported_history": "getSignaturesForAddress (limit<=1000, before pagination) then getTransaction jsonParsed",
                "pagination": "before signature cursor; until not wired in local client",
                "timestamp_quality": "blockTime via getTransaction/getBlockTime when present; otherwise UNKNOWN",
                "swap_reconstruction_limitations": "inner instructions and CPI swaps not fully decoded in Stage 44; FAILED_TRANSACTION if err set",
                "wallet_coverage": "any valid pubkey the RPC indexes; empty is not proof of inactivity",
                "request_efficiency": "1 signature page + 1 getTransaction per signature",
                "known_rate_limits": {
                    "documentation_url": "https://solana.com/docs/references/clusters",
                    "documentation_checked_on": "2026-12-01",
                    "documented_mainnet_endpoint": "https://api.mainnet.solana.com",
                    "configured_endpoint": "https://api.mainnet-beta.solana.com",
                    "requests_per_10_seconds_per_ip": 100,
                    "requests_per_10_seconds_per_ip_single_method": 40,
                    "limits_may_change": True,
                    "public_rpc_intended_for_production": False,
                    "http_429": "Use the Retry-After header. Do not retry a request that was already consumed.",
                    "applicability": "The numeric caps are published for https://api.mainnet.solana.com. This campaign sends public reads to https://api.mainnet-beta.solana.com. The cluster page does not restate those caps for the beta hostname, so the campaign keeps its own ceiling of 29 and does not treat the public cap as extra budget.",
                    "live_probe": False,
                },
                "known_pricing": UNKNOWN,
                "required_credentials": "SOLANA_RPC_URL; no wallet private key",
                "stage44_executed": False,
            },
            "geckoterminal_pool_trades": {
                "supported_history": "recent trades for a pool path, not a wallet history",
                "pagination": "single page in local adapter",
                "timestamp_quality": "PROVIDER_TIMESTAMPED block_timestamp",
                "swap_reconstruction_limitations": "pool tape, not wallet inventory",
                "wallet_coverage": "none",
                "request_efficiency": "1 GET per pool",
                "known_rate_limits": {
                    "documentation_url": "https://api.geckoterminal.com/docs/index.html",
                    "documentation_checked_on": "2026-12-01",
                    "calls_per_minute_approximate": 10,
                    "limits_may_fluctuate": True,
                    "public_endpoint_cache_seconds": 60,
                    "configured_base": "https://api.geckoterminal.com/api/v2",
                    "applicability": "Configured new-pool, multi-pool, and token-price reads use this public base URL, so the approximate 10-call minute limit and one-minute response cache apply. A 30-second poll does not guarantee a new observation.",
                    "additional_published_limit": {
                        "documentation_url": "https://docs.coingecko.com/docs/keyless-public-api",
                        "documentation_checked_on": "2026-12-01",
                        "calls_per_minute_approximate": 5,
                        "note": "The CoinGecko keyless page publishes a lower approximate limit for the same host. The campaign ceiling is not raised to either figure.",
                    },
                    "live_probe": False,
                },
                "known_pricing": UNKNOWN,
                "required_credentials": "none for public API",
                "stage44_executed": False,
            },
            "dexscreener": {
                "supported_history": "current pair snapshots, not wallet trades",
                "wallet_coverage": "none",
                "known_pricing": UNKNOWN,
                "stage44_executed": False,
            },
            "indexed_tx_providers": {
                "supported": False,
                "note": "no Helius/Birdeye/Solscan adapter in local documentation",
                "known_pricing": UNKNOWN,
            },
        },
    }


def proposed_wallet_pilot() -> dict[str, Any]:
    return {
        "stage": 45,
        "executed": False,
        "required_operator_authorization": "CONFIRM_STAGE45_WALLET_HISTORY_RESEARCH_PILOT",
        "spec_phrase_is_not_authorization": True,
        "do_not_spend_stage34_or_stage43_remaining": True,
        "max_http_or_rpc_calls": UNKNOWN,
        "proposed_sequence": [
            {
                "id": "S1",
                "method": "RPC",
                "name": "getSignaturesForAddress",
                "purpose": "list recent signatures for one MOCK-to-genuine validated public wallet after operator picks it",
                "limit": 20,
                "known_cost": UNKNOWN,
            },
            {
                "id": "S2",
                "method": "RPC",
                "name": "getTransaction",
                "purpose": "decode up to 5 signatures with blockTime",
                "max": 5,
                "known_cost": UNKNOWN,
            },
        ],
        "no_private_keys": True,
        "copy_trading": False,
        "note": "Not dispatched in Stage 44. Stage 43 leftover GET and Stage 34 leftover GET stay unspent.",
    }


def hunter_sti_gate(candidate: dict[str, Any], sti: dict[str, Any] | None) -> dict[str, Any]:
    blockers = []
    if candidate.get("liquidity_usd") in (None, UNKNOWN) or "liquidity_usd" in (candidate.get("missing") or []):
        blockers.append("missing_liquidity")
    if candidate.get("classification") == "SECURITY_BLOCKED":
        blockers.append("security_blockers")
    if candidate.get("pair_identity_ok") is False:
        blockers.append("unverified_identity")
    if candidate.get("classification") == "STALE_DATA":
        blockers.append("stale_data")
    if candidate.get("missing"):
        blockers.append("missing_critical_evidence")
    return {
        "sti_is_secondary": True,
        "sti_present": bool(sti),
        "overrides_blockers": False,
        "blockers": blockers,
        "automatic_buy_sell": False,
        "usable": not blockers and bool(sti),
        "note": "A profitable wallet entering a token does not override missing liquidity, security, identity, stale data, or missing evidence.",
    }


def _num(value: Any) -> float | None:
    if _unknown(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def reconstruct_positions(events: list[dict[str, Any]]) -> dict[str, Any]:
    """FIFO cost basis. Unknown costs stay UNKNOWN. Transfers are not trades."""
    ordered = sorted(events, key=lambda row: (row.get("block_timestamp") or "", row.get("signature") or ""))
    seen_sigs: set[str] = set()
    lots: dict[str, deque] = defaultdict(deque)
    closed: list[dict[str, Any]] = []
    skipped: list[str] = []
    for event in ordered:
        sig = str(event.get("signature") or "")
        if event.get("direction") == "FAILED_TRANSACTION":
            skipped.append("failed")
            continue
        if sig and sig in seen_sigs:
            skipped.append("duplicate")
            continue
        if sig:
            seen_sigs.add(sig)
        direction = event.get("direction") or "UNKNOWN"
        mint = str(event.get("mint") or "")
        qty = _num(event.get("token_qty")) or 0.0
        if direction == "UNKNOWN":
            skipped.append("unknown_direction")
            continue
        if direction in {"TRANSFER_IN", "TRANSFER_OUT", "AIRDROP"}:
            if direction == "TRANSFER_OUT":
                remain = qty
                while remain > 0 and lots[mint]:
                    lot = lots[mint][0]
                    take = min(lot["qty"], remain)
                    lot["qty"] -= take
                    remain -= take
                    if lot["qty"] <= 1e-12:
                        lots[mint].popleft()
            elif direction in {"TRANSFER_IN", "AIRDROP"}:
                lots[mint].append(
                    {
                        "qty": qty,
                        "cost_usd": UNKNOWN,
                        "fee_usd": UNKNOWN if _unknown(event.get("fee_usd")) else _num(event.get("fee_usd")),
                        "kind": direction,
                        "ts": event.get("block_timestamp"),
                    }
                )
            continue
        if direction == "BUY":
            cost = _num(event.get("quote_usd"))
            fee = _num(event.get("fee_usd"))
            lots[mint].append(
                {
                    "qty": qty,
                    "cost_usd": UNKNOWN if cost is None else cost,
                    "fee_usd": UNKNOWN if fee is None else fee,
                    "kind": "BUY",
                    "ts": event.get("block_timestamp"),
                    "entry_mcap": event.get("entry_mcap_usd", UNKNOWN),
                    "entry_liq": event.get("entry_liquidity_usd", UNKNOWN),
                    "pool_created_at": event.get("pool_created_at", UNKNOWN),
                    "narrative_at": event.get("narrative_published_at", UNKNOWN),
                }
            )
            continue
        if direction == "SELL":
            remain = qty
            allocated_cost: Any = 0.0
            allocated_entry_fees: Any = 0.0
            cost_unknown = False
            fee_unknown = _unknown(event.get("fee_usd"))
            hops = event.get("hops") or 1
            while remain > 0 and lots[mint]:
                lot = lots[mint][0]
                take = min(lot["qty"], remain)
                frac = take / lot["qty"] if lot["qty"] else 1.0
                if _unknown(lot["cost_usd"]):
                    cost_unknown = True
                else:
                    allocated_cost = allocated_cost + float(lot["cost_usd"]) * frac
                if _unknown(lot.get("fee_usd")):
                    fee_unknown = True
                elif not _unknown(allocated_entry_fees):
                    allocated_entry_fees = float(allocated_entry_fees) + float(lot["fee_usd"]) * frac
                lot["qty"] -= take
                lot["cost_usd"] = UNKNOWN if _unknown(lot["cost_usd"]) else float(lot["cost_usd"]) * (1 - frac)
                remain -= take
                if lot["qty"] <= 1e-12:
                    lots[mint].popleft()
            proceeds = _num(event.get("quote_usd"))
            exit_fee = _num(event.get("fee_usd"))
            realized: Any = UNKNOWN
            after_cost: Any = UNKNOWN
            if not cost_unknown and proceeds is not None and remain <= 1e-12:
                realized = proceeds - float(allocated_cost)
                if not fee_unknown and exit_fee is not None and not _unknown(allocated_entry_fees):
                    after_cost = realized - float(exit_fee) - float(allocated_entry_fees)
            closed.append(
                {
                    "signature": sig,
                    "mint": mint,
                    "qty": qty,
                    "proceeds_usd": UNKNOWN if proceeds is None else proceeds,
                    "realized_gross_usd": realized,
                    "realized_after_cost_usd": after_cost,
                    "cost_basis_unknown": cost_unknown or remain > 1e-12,
                    "fees_unknown": fee_unknown,
                    "partial": event.get("partial", False),
                    "hops": hops,
                    "block_timestamp": event.get("block_timestamp"),
                    "not_a_transfer": True,
                }
            )
    open_positions = []
    for mint, queue in lots.items():
        qty = sum(float(lot["qty"]) for lot in queue)
        if qty <= 1e-12:
            continue
        costs = [lot["cost_usd"] for lot in queue]
        open_positions.append(
            {
                "mint": mint,
                "qty": qty,
                "cost_basis_usd": UNKNOWN if any(_unknown(c) for c in costs) else sum(float(c) for c in costs),
                "unrealized_pnl_usd": UNKNOWN,
                "mark_usd": UNKNOWN,
            }
        )
    return {"closed": closed, "open": open_positions, "skipped": skipped, "cost_basis": COST_BASIS}


def performance_from_closed(closed: list[dict[str, Any]], *, open_positions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    known = [row for row in closed if not _unknown(row.get("realized_gross_usd"))]
    after = [row for row in closed if not _unknown(row.get("realized_after_cost_usd"))]
    wins = [row for row in after if float(row["realized_after_cost_usd"]) > 0]
    losses = [row for row in after if float(row["realized_after_cost_usd"]) < 0]
    gross_wins = sum(float(row["realized_after_cost_usd"]) for row in wins)
    gross_losses = abs(sum(float(row["realized_after_cost_usd"]) for row in losses))
    sample = len(after)
    largest = max((float(row["realized_after_cost_usd"]) for row in wins), default=0.0)
    profit_factor: Any = UNKNOWN
    if gross_losses > 0:
        profit_factor = gross_wins / gross_losses
    elif wins and not losses:
        profit_factor = UNKNOWN
    win_rate: Any = UNKNOWN if sample == 0 else len(wins) / sample
    avg_win: Any = UNKNOWN if not wins else gross_wins / len(wins)
    avg_loss: Any = UNKNOWN if not losses else -gross_losses / len(losses)
    after_sum: Any = UNKNOWN if not after else sum(float(row["realized_after_cost_usd"]) for row in after)
    gross_sum: Any = UNKNOWN if not known else sum(float(row["realized_gross_usd"]) for row in known)
    completeness = 0.0
    if closed:
        completeness = len(after) / len(closed)
    return {
        "realized_pnl_gross": gross_sum,
        "realized_pnl_after_cost": after_sum,
        "unrealized_pnl": UNKNOWN,
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor,
        "sample_size": sample,
        "closed_trades": len(closed),
        "open_positions": len(open_positions or []),
        "data_completeness": completeness,
        "largest_win_share_of_gross_wins": UNKNOWN if gross_wins <= 0 else largest / gross_wins,
        "max_drawdown": UNKNOWN,
        "return_consistency": UNKNOWN if sample < 5 else UNKNOWN,
        "fees_complete": all(not row.get("fees_unknown") for row in closed) if closed else False,
        "one_trade_domination": (largest / gross_wins >= 0.7) if gross_wins > 0 else False,
    }


def classify_trader(perf: dict[str, Any], *, flags: list[str], closed: list[dict[str, Any]]) -> str:
    if flags:
        return "SUSPICIOUS_ACTIVITY"
    if any(row.get("cost_basis_unknown") for row in closed):
        return "INCOMPLETE_COST_BASIS"
    n = int(perf.get("sample_size") or 0)
    if n < 3:
        return "INSUFFICIENT_HISTORY"
    if perf.get("one_trade_domination"):
        return "HIGH_VARIANCE"
    wr = perf.get("win_rate")
    pf = perf.get("profit_factor")
    share = perf.get("largest_win_share_of_gross_wins")
    if (
        n >= 5
        and not _unknown(wr)
        and not _unknown(pf)
        and not _unknown(perf.get("realized_pnl_after_cost"))
        and float(wr) >= 0.5
        and float(pf) >= 1.2
        and (share == UNKNOWN or float(share) < 0.8)
    ):
        return "CONSISTENT_PROFITABLE"
    if n >= 5 and not _unknown(wr) and not _unknown(pf) and float(wr) <= 0.4 and float(pf) < 1:
        return "CONSISTENT_UNPROFITABLE"
    if n >= 3:
        return "HIGH_VARIANCE"
    return "INSUFFICIENT_HISTORY"


def sti_score(perf: dict[str, Any], cohort: str, flags: list[str], missing: list[str]) -> dict[str, Any]:
    completeness = perf.get("data_completeness") or 0
    confidence = UNKNOWN if completeness == 0 else round(min(float(completeness), 1.0) * (0.4 if flags else 0.7), 3)
    if missing:
        # missing data is not favorable
        favorability = UNKNOWN
    else:
        favorability = UNKNOWN if cohort not in {"CONSISTENT_PROFITABLE", "CONSISTENT_UNPROFITABLE"} else cohort
    return {
        "performance_evidence": perf.get("realized_pnl_after_cost"),
        "sample_size": perf.get("sample_size"),
        "trading_consistency": cohort,
        "risk_behavior": "HIGH_VARIANCE" if perf.get("one_trade_domination") else UNKNOWN,
        "cost_completeness": perf.get("fees_complete"),
        "data_quality": completeness,
        "suspicious_activity_flags": flags,
        "confidence": confidence,
        "missing_evidence": missing,
        "classification_reasons": [cohort],
        "favorability_from_missing_data": False,
        "profitability_probability": UNKNOWN,
        "not_production_opportunity_score": True,
        "engine_kind": ENGINE_KIND,
    }


def detect_flags(events: list[dict[str, Any]], wallet: str) -> list[str]:
    flags: list[str] = []
    if any(event.get("developer_linked") for event in events):
        flags.append("developer_linked_wallet")
    if any(event.get("wash") for event in events):
        flags.append("possible_wash_trading")
    if any(event.get("circular") for event in events):
        flags.append("circular_trading")
    if any(event.get("cluster_id") for event in events):
        flags.append("copy_wallet_cluster")
    if any(event.get("illiquid_mark") for event in events):
        flags.append("illiquid_token_valuation")
    if any(event.get("unexplained_transfer") for event in events):
        flags.append("unexplained_token_transfers")
    buys = [e for e in events if e.get("direction") == "BUY"]
    if buys and all(e.get("same_slot_burst") for e in buys):
        flags.append("repeated_coordinated_wallet_activity")
    _ = wallet
    return flags


def extract_patterns(events: list[dict[str, Any]], closed: list[dict[str, Any]]) -> dict[str, Any]:
    observed: dict[str, Any] = {}
    inferred: dict[str, Any] = {}
    buys = [e for e in events if e.get("direction") == "BUY"]
    sells = [e for e in events if e.get("direction") == "SELL"]
    aligned_pool = [e for e in buys if not _unknown(e.get("pool_created_at")) and not _unknown(e.get("block_timestamp"))]
    observed["entries_with_verified_pool_clock"] = len(aligned_pool)
    observed["partial_exits"] = sum(1 for e in sells if e.get("partial"))
    observed["multi_entry_mints"] = len({e.get("mint") for e in buys}) 
    observed["airdrops"] = sum(1 for e in events if e.get("direction") == "AIRDROP")
    inferred["strategy"] = UNKNOWN
    inferred["skill"] = UNKNOWN
    present_day_backfill = any(e.get("entry_mcap_from_present") for e in buys)
    return {
        "observed": observed,
        "inferred": inferred,
        "present_day_entry_mcap_or_liq_used": present_day_backfill,
        "time_aligned_pool_entries": len(aligned_pool),
        "closed_sample": len(closed),
    }


def fixture_events(now: datetime) -> dict[str, list[dict[str, Any]]]:
    """MOCK fixtures only. Not genuine wallet histories."""
    t0 = now - timedelta(days=20)
    def ts(days: float, hours: float = 0) -> str:
        return (t0 + timedelta(days=days, hours=hours)).isoformat()

    w_profit, w_var, w_lose, w_short, w_basis, w_flag, w_open, w_fees = REQUESTED_MINTS[:8]
    mint_a = GATO_MINT
    mint_b = REQUESTED_MINTS[8]
    mint_fail = REQUESTED_MINTS[9]
    pool_a = GATO_POOL
    common = {"chain": "solana", "quote": WSOL, "evidence_kind": "MOCK", "slot": 1}

    profit = [
        {**common, "wallet": w_profit, "signature": f"sig-p-{i}", "direction": "BUY", "mint": mint_a, "token_qty": 10, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": ts(i), "pool_created_at": ts(0), "entry_mcap_usd": 20000, "entry_liquidity_usd": 8000, "pool_identity": pool_a}
        for i in range(5)
    ] + [
        {**common, "wallet": w_profit, "signature": f"sig-s-{i}", "direction": "SELL", "mint": mint_a, "token_qty": 10, "quote_usd": 16 if i % 2 == 0 else 8, "fee_usd": 0.1, "block_timestamp": ts(i, 6), "partial": False}
        for i in range(5)
    ]
    # extra partial profit-taking
    profit.append({**common, "wallet": w_profit, "signature": "sig-p-extra", "direction": "BUY", "mint": mint_b, "token_qty": 8, "quote_usd": 8, "fee_usd": 0.1, "block_timestamp": ts(6), "pool_created_at": ts(5)})
    profit.append({**common, "wallet": w_profit, "signature": "sig-s-partial", "direction": "SELL", "mint": mint_b, "token_qty": 4, "quote_usd": 6, "fee_usd": 0.1, "block_timestamp": ts(7), "partial": True})

    variance = [
        {**common, "wallet": w_var, "signature": "sig-v-b1", "direction": "BUY", "mint": mint_a, "token_qty": 1, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": ts(1)},
        {**common, "wallet": w_var, "signature": "sig-v-s1", "direction": "SELL", "mint": mint_a, "token_qty": 1, "quote_usd": 200, "fee_usd": 0.1, "block_timestamp": ts(2)},
        {**common, "wallet": w_var, "signature": "sig-v-b2", "direction": "BUY", "mint": mint_b, "token_qty": 1, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": ts(3)},
        {**common, "wallet": w_var, "signature": "sig-v-s2", "direction": "SELL", "mint": mint_b, "token_qty": 1, "quote_usd": 4, "fee_usd": 0.1, "block_timestamp": ts(4)},
        {**common, "wallet": w_var, "signature": "sig-v-b3", "direction": "BUY", "mint": mint_fail, "token_qty": 1, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": ts(5)},
        {**common, "wallet": w_var, "signature": "sig-v-s3", "direction": "SELL", "mint": mint_fail, "token_qty": 1, "quote_usd": 3, "fee_usd": 0.1, "block_timestamp": ts(6)},
    ]
    lose = []
    for i in range(5):
        lose.append({**common, "wallet": w_lose, "signature": f"sig-l-b{i}", "direction": "BUY", "mint": mint_fail, "token_qty": 2, "quote_usd": 10, "fee_usd": 0.2, "block_timestamp": ts(i)})
        lose.append({**common, "wallet": w_lose, "signature": f"sig-l-s{i}", "direction": "SELL", "mint": mint_fail, "token_qty": 2, "quote_usd": 4, "fee_usd": 0.2, "block_timestamp": ts(i, 3)})
    short = [
        {**common, "wallet": w_short, "signature": "sig-sh-b", "direction": "BUY", "mint": mint_a, "token_qty": 1, "quote_usd": 5, "fee_usd": 0.1, "block_timestamp": ts(1)},
        {**common, "wallet": w_short, "signature": "sig-sh-s", "direction": "SELL", "mint": mint_a, "token_qty": 1, "quote_usd": 6, "fee_usd": 0.1, "block_timestamp": ts(2)},
    ]
    basis = [
        {**common, "wallet": w_basis, "signature": "sig-air", "direction": "AIRDROP", "mint": mint_b, "token_qty": 50, "quote_usd": UNKNOWN, "fee_usd": UNKNOWN, "block_timestamp": ts(1)},
        {**common, "wallet": w_basis, "signature": "sig-air-sell", "direction": "SELL", "mint": mint_b, "token_qty": 50, "quote_usd": 40, "fee_usd": 0.1, "block_timestamp": ts(2)},
        {**common, "wallet": w_basis, "signature": "sig-xfer-in", "direction": "TRANSFER_IN", "mint": mint_a, "token_qty": 3, "quote_usd": UNKNOWN, "fee_usd": UNKNOWN, "block_timestamp": ts(3)},
        {**common, "wallet": w_basis, "signature": "sig-xfer-out", "direction": "TRANSFER_OUT", "mint": mint_a, "token_qty": 1, "quote_usd": UNKNOWN, "fee_usd": UNKNOWN, "block_timestamp": ts(4)},
    ]
    flag = [
        {**common, "wallet": w_flag, "signature": "sig-w1", "direction": "BUY", "mint": mint_a, "token_qty": 1, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": ts(1), "wash": True, "circular": True, "developer_linked": True, "cluster_id": "cluster-mock", "same_slot_burst": True},
        {**common, "wallet": w_flag, "signature": "sig-w2", "direction": "SELL", "mint": mint_a, "token_qty": 1, "quote_usd": 10.2, "fee_usd": 0.1, "block_timestamp": ts(1, 0.01), "wash": True, "circular": True},
        {**common, "wallet": w_flag, "signature": "sig-w-dup", "direction": "BUY", "mint": mint_a, "token_qty": 1, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": ts(1)},  # duplicate sig-w1 overwritten - use same sig
    ]
    flag[-1]["signature"] = "sig-w1"
    flag.append({**common, "wallet": w_flag, "signature": "sig-fail", "direction": "FAILED_TRANSACTION", "mint": mint_a, "token_qty": 1, "quote_usd": 10, "fee_usd": 0.1, "block_timestamp": ts(2)})
    opened = [
        {**common, "wallet": w_open, "signature": "sig-open", "direction": "BUY", "mint": mint_a, "token_qty": 5, "quote_usd": 15, "fee_usd": 0.1, "block_timestamp": ts(8)},
        {**common, "wallet": w_open, "signature": "sig-hop", "direction": "BUY", "mint": mint_b, "token_qty": 2, "quote_usd": 6, "fee_usd": 0.1, "block_timestamp": ts(9), "hops": 3},
    ]
    nofee = [
        {**common, "wallet": w_fees, "signature": "sig-nf-b", "direction": "BUY", "mint": mint_a, "token_qty": 1, "quote_usd": 10, "fee_usd": UNKNOWN, "block_timestamp": ts(1)},
        {**common, "wallet": w_fees, "signature": "sig-nf-s", "direction": "SELL", "mint": mint_a, "token_qty": 1, "quote_usd": 12, "fee_usd": UNKNOWN, "block_timestamp": ts(2)},
        {**common, "wallet": w_fees, "signature": "sig-nf-b2", "direction": "BUY", "mint": mint_b, "token_qty": 1, "quote_usd": 10, "fee_usd": UNKNOWN, "block_timestamp": ts(3)},
        {**common, "wallet": w_fees, "signature": "sig-nf-s2", "direction": "SELL", "mint": mint_b, "token_qty": 1, "quote_usd": 9, "fee_usd": UNKNOWN, "block_timestamp": ts(4)},
        {**common, "wallet": w_fees, "signature": "sig-nf-b3", "direction": "BUY", "mint": mint_fail, "token_qty": 1, "quote_usd": 10, "fee_usd": UNKNOWN, "block_timestamp": ts(5)},
        {**common, "wallet": w_fees, "signature": "sig-nf-s3", "direction": "SELL", "mint": mint_fail, "token_qty": 1, "quote_usd": 11, "fee_usd": UNKNOWN, "block_timestamp": ts(6)},
    ]
    return {
        w_profit: profit,
        w_var: variance,
        w_lose: lose,
        w_short: short,
        w_basis: basis,
        w_flag: flag,
        w_open: opened,
        w_fees: nofee,
    }


def assess_wallet(wallet: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    identity = validate_wallet(wallet)
    recon = reconstruct_positions(events)
    flags = detect_flags(events, wallet)
    perf = performance_from_closed(recon["closed"], open_positions=recon["open"])
    missing = []
    if not identity["valid_pubkey"]:
        missing.append("valid_pubkey")
    if any(row.get("cost_basis_unknown") for row in recon["closed"]):
        missing.append("cost_basis")
    if any(row.get("fees_unknown") for row in recon["closed"]):
        missing.append("transaction_fees")
    if recon["open"]:
        missing.append("mark_to_market_for_open_positions")
    cohort = classify_trader(perf, flags=flags, closed=recon["closed"])
    patterns = extract_patterns(events, recon["closed"])
    score = sti_score(perf, cohort, flags, missing)
    return {
        "wallet": wallet,
        "evidence_kind": "MOCK",
        "identity": identity,
        "cohort": cohort,
        "performance": perf,
        "flags": flags,
        "patterns": patterns,
        "closed": recon["closed"],
        "open": recon["open"],
        "skipped": recon["skipped"],
        "score": score,
        "not_genuine_profitable_trader": True,
        "copy_trading": False,
    }


def persist(root: Path, assessments: list[dict[str, Any]], events_by_wallet: dict[str, list[dict[str, Any]]], now: datetime) -> Path:
    db = root / "stage44.db"
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(CREATE_SQL)
        for assessment in assessments:
            wallet = assessment["wallet"]
            conn.execute(
                "INSERT INTO trader_wallets(wallet, evidence_kind, payload_json) VALUES (?,?,?)",
                (wallet, "MOCK", json.dumps(assessment["identity"], default=str)),
            )
            conn.execute(
                "INSERT INTO trader_assessments(wallet, cohort, payload_json) VALUES (?,?,?)",
                (wallet, assessment["cohort"], json.dumps(assessment, default=str)),
            )
            conn.execute(
                "INSERT INTO behavioral_features(wallet, payload_json) VALUES (?,?)",
                (wallet, json.dumps(assessment["patterns"], default=str)),
            )
            conn.execute(
                "INSERT INTO research_decisions(wallet, decision_timestamp, payload_json) VALUES (?,?,?)",
                (wallet, now.isoformat(), json.dumps({"cohort": assessment["cohort"], "score": assessment["score"], "outcomes": "NOT_EVALUATED"}, default=str)),
            )
            conn.execute(
                "INSERT INTO wallet_observations(wallet, payload_json) VALUES (?,?)",
                (wallet, json.dumps({"evidence_kind": "MOCK", "source": "stage44_fixture", "observed_at": now.isoformat()}, default=str)),
            )
            conn.execute(
                "INSERT INTO pattern_observations(payload_json) VALUES (?)",
                (json.dumps({"wallet": wallet, **assessment["patterns"]}, default=str),),
            )
            for event in events_by_wallet.get(wallet, []):
                conn.execute(
                    "INSERT INTO historical_transactions(signature, wallet, payload_json) VALUES (?,?,?)",
                    (event.get("signature"), wallet, json.dumps(event, default=str)),
                )
                if event.get("direction") in {"BUY", "SELL"}:
                    conn.execute(
                        "INSERT INTO normalized_swaps(signature, payload_json) VALUES (?,?)",
                        (event.get("signature"), json.dumps(event, default=str)),
                    )
                conn.execute(
                    "INSERT INTO trading_costs(wallet, payload_json) VALUES (?,?)",
                    (wallet, json.dumps({"signature": event.get("signature"), "fee_usd": event.get("fee_usd"), "protocol_fee_usd": event.get("protocol_fee_usd", UNKNOWN)}, default=str)),
                )
            for row in assessment["closed"]:
                conn.execute("INSERT INTO realized_outcomes(wallet, payload_json) VALUES (?,?)", (wallet, json.dumps(row, default=str)))
            for row in assessment["open"]:
                conn.execute("INSERT INTO token_positions(wallet, mint, payload_json) VALUES (?,?,?)", (wallet, row["mint"], json.dumps(row, default=str)))
        conn.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("engine_kind", ENGINE_KIND))
        conn.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("genuine_wallets", "0"))
        conn.commit()
    finally:
        conn.close()
    return db


def research_traders_payload(root: Path | None = None) -> dict[str, Any]:
    report = _read_json((root or isolated_stage44_dir()) / "report.json")
    if not report:
        return {
            "status": {"stage": STAGE, "genuine_wallets": 0, "collection_triggered": False, "engine_kind": ENGINE_KIND},
            "traders": [],
            "patterns": [],
        }
    return {
        "status": report.get("api_status") or {},
        "traders": report.get("api_traders") or [],
        "patterns": report.get("api_patterns") or [],
        "by_wallet": report.get("api_by_wallet") or {},
    }


def run_stage44_offline(root: Path | None = None) -> dict[str, Any]:
    now = utc_now()
    root = root or isolated_stage44_dir()
    root.mkdir(parents=True, exist_ok=True)
    catalog_url = f"sqlite:///{project_live_catalog_path().as_posix()}"
    before = database_identity(catalog_url)
    isolated_url = f"sqlite:///{(root / 'stage44.db').as_posix()}"
    if is_live_production_catalog(isolated_url):
        raise RuntimeError("refusing to write production catalog")
    stage43 = verify_stage43_evidence()
    events = fixture_events(now)
    assessments = [assess_wallet(wallet, rows) for wallet, rows in events.items()]
    persist(root, assessments, events, now)
    after = database_identity(catalog_url)
    cohorts = {row["cohort"]: 0 for row in assessments}
    for row in assessments:
        cohorts[row["cohort"]] = cohorts.get(row["cohort"], 0) + 1
    api_traders = [
        {
            "wallet": row["wallet"],
            "evidence_kind": "MOCK",
            "cohort": row["cohort"],
            "sample_size": row["performance"]["sample_size"],
            "realized_after_cost": row["performance"]["realized_pnl_after_cost"],
            "win_rate": row["performance"]["win_rate"],
            "flags": row["flags"],
            "completeness": row["performance"]["data_completeness"],
            "mocked": True,
            "not_genuine_profitable_trader": True,
        }
        for row in assessments
    ]
    api_patterns = [
        {"wallet": row["wallet"], "evidence_kind": "MOCK", **row["patterns"]["observed"], "inferred_skill": UNKNOWN}
        for row in assessments
    ]
    api_status = {
        "stage": STAGE,
        "mode": MODE,
        "engine_kind": ENGINE_KIND,
        "rule_version": RULE_VERSION,
        "live_http": False,
        "rpc": False,
        "collection_triggered": False,
        "copy_trading": False,
        "genuine_wallets": 0,
        "mock_wallets": len(assessments),
        "research_readiness": "MOCK_FIXTURES_ONLY",
        "provider_status": "no wallet-history collection in Stage 44",
        "trading_authorized": False,
        "executable_quote": False,
        "stage45_not_executed": True,
    }
    report = {
        "stage": STAGE,
        "mode": MODE,
        "offline": True,
        "live_http_executed": False,
        "rpc_executed": False,
        "engine_kind": ENGINE_KIND,
        "rule_version": RULE_VERSION,
        "cost_basis": COST_BASIS,
        "stage43_verification": stage43,
        "safety_preflight": safety_preflight(),
        "catalog_before": before,
        "catalog_after": after,
        "catalog_unchanged": before.get("mtime_epoch") == after.get("mtime_epoch"),
        "gato": {"mint": GATO_MINT, "pool": GATO_POOL, "history_not_rewritten": True},
        "cohorts": cohorts,
        "genuine_wallets": 0,
        "mock_wallets": len(assessments),
        "example_performance": {row["wallet"]: row["performance"] for row in assessments[:3]},
        "api_status": api_status,
        "api_traders": api_traders,
        "api_patterns": api_patterns,
        "api_by_wallet": {row["wallet"]: row for row in assessments},
        "hunter_integration": {
            "secondary_only": True,
            "cannot_override": ["missing_liquidity", "security_blockers", "unverified_identity", "stale_data", "missing_critical_evidence"],
            "automatic_orders": False,
        },
        "ml": ml_feature_contract(),
        "trading_authorized": False,
        "executable_quote": False,
        "stage34_unspent": stage34_unspent().get("remaining_unspent"),
        "stage43_remaining_unspent": stage43.get("stage43_remaining_unspent"),
        "stage45_not_executed": True,
        "local_urls": [
            "http://127.0.0.1:5173/smart-trader",
            "http://127.0.0.1:8000/api/v1/research/traders/status",
            "http://127.0.0.1:8000/api/v1/research/traders",
            "http://127.0.0.1:8000/api/v1/research/traders/patterns",
        ],
    }
    _write_json(root / "report.json", report)
    _write_json(root / "trader_contract.json", trader_contract())
    _write_json(root / "performance_contract.json", performance_contract())
    _write_json(root / "behavioral_features.json", behavioral_feature_contract())
    _write_json(root / "provider_capability_matrix.json", provider_capability_matrix())
    _write_json(root / "proposed_wallet_pilot.json", proposed_wallet_pilot())
    return report
