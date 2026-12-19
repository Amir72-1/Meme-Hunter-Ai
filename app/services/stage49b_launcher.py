"""Guarded Stage 49B launcher. Importing this module sends nothing and launches nothing."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage47_worker import GECKO_MULTI, SOLANA_RPC
from app.services.stage47c_reliability import HELIUS_RPC_ORIGIN, helius_provider_contract
from app.services.stage48_engine import DEFAULT_PROFILE, STRATEGY_VERSION
from app.services.stage49a4_evidence import evidence_ledger_path
from app.services.stage49a4_runner import (
    GenuineCampaignProvider,
    ProspectiveRunner,
    STALE_LOCK_SECONDS,
    ScriptedProvider,
    _migrate,
    _now_text,
    _parse_time,
    _sha,
    campaign_request_permitted,
    campaign_rpc_post_url,
    campaign_status,
    gecko_request_ceiling_source,
    initialize_campaign,
    monitoring_requirement,
    preliminary_stage49b_manifest,
    revised_stage49b_manifest,
)
from app.services.stage49_paper import campaign_proposal
from app.services.stage49b1_qualification import (
    EXIT_LIQUIDITY_REFRESHES,
    FRESHNESS_SECONDS,
    HELIUS_QUALIFICATION_PACKAGES,
    LIQUIDITY_REFRESH_RPC,
    QUALIFICATION_SCORE_MINIMUM,
    RPC_POST_ENTRY_RESERVE,
    DISCOVERY_JOB_PRIORITY,
    RPC_QUALIFICATION_READS,
    RPC_QUALIFICATION_RECOVERY,
    TRADE_OBSERVATION_CEILING,
    MAX_PROVIDER_RESPONSE_BYTES,
    rpc_configuration_capacity,
)
from app.services.stage49b1_reliability import NEWS_INTERVAL_SECONDS, NEWS_LIMIT, UNQUALIFIED_MARKET_LIMIT

AUTHORIZATION_PHRASE = "AUTHORIZE STAGE49B PROSPECTIVE PAPER"
STAGE49B1_PHRASE = "AUTHORIZE STAGE49B1 PROSPECTIVE PAPER"
STAGE49B2_PHRASE = "AUTHORIZE STAGE49B2 PROSPECTIVE PAPER"
STAGE49B2H_PHRASE = "AUTHORIZE STAGE49B2H PROSPECTIVE PAPER"
STAGE49B3_PHRASE = "AUTHORIZE STAGE49B3 PROSPECTIVE PAPER"
STAGE49B4_PHRASE = "AUTHORIZE STAGE49B4 PROSPECTIVE PAPER"
STAGE49B6_PHRASE = "AUTHORIZE STAGE49B6 PROSPECTIVE PAPER"
STAGE49B6_BRANCH = "main"
STAGE49B6_CAMPAIGN_ID = "stage49b6-prospective-paper"
STAGE49B6_DATABASE = "data/stage49b6_offline/prospective.db"
STAGE49B6_LEDGER = "data/stage49_offline/stage49b6_authorization.json"
STAGE49B7_PHRASE = "AUTHORIZE STAGE49B7 PROSPECTIVE PAPER"
STAGE49B7_CAMPAIGN_ID = "stage49b7-two-hour-prospective-paper"
STAGE49B7_DATABASE = "data/stage49b7_offline/prospective.db"
STAGE49B7_LEDGER = "data/stage49_offline/stage49b7_authorization.json"
HISTORICAL_CAMPAIGN_DATABASES = frozenset(
    {
        "data/stage49a4_offline/prospective.db",
        "data/stage49b1_offline/prospective.db",
        "data/stage49b2_offline/prospective.db",
        "data/stage49b2h_offline/prospective.db",
        "data/stage49b3_offline/prospective.db",
        "data/stage49b4_offline/prospective.db",
    }
)
PROTECTED_DATABASES = {"meme_hunter.db", "prospective.db"}


def final_stage49b_manifest() -> dict[str, Any]:
    """Unactivated proposal. The ceilings are not applied to the runner."""

    ceiling = gecko_request_ceiling_source()
    full = monitoring_requirement(7200, 7200)
    payload: dict[str, Any] = {
        "campaign_id": "stage49b-prospective-paper",
        "revision": "stage49b-operational-proposal",
        "preserves_sha256": [
            campaign_proposal()["manifest_sha256"],
            revised_stage49b_manifest()["manifest_sha256"],
            "39e88c93b6e782b1da79c76d0bed518f3c95c152c2cb8d26ee02518b0dc49771",
            preliminary_stage49b_manifest()["manifest_sha256"],
        ],
        "replaces_prior_manifests": False,
        "mode": "PAPER_ONLY",
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "execution_ready": False,
        "duration_seconds": 7200,
        "starting_virtual_usd": "100",
        "strategy": "balanced",
        "maximum_simultaneous_positions": 1,
        "zero_trades_is_success": True,
        "trades_guaranteed": False,
        "authorization_phrase": AUTHORIZATION_PHRASE,
        "budgets": {"gecko": 258, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 291},
        "budgets_applied": False,
        "ceilings_increased_beyond_proposal": False,
        "provider_requests_sent": 0,
        "allocation": {
            "discovery": 12,
            "urgent_position_checks_30s": full["urgent_checks"],
            "exit_liquidity": 1,
            "failed_exit_observation": 1,
            "normal_60s_checks_included_in_urgent_budget": full["normal_checks"],
            "sol_usd_observation": 1,
            "sol_usd_fill_refreshes": 3,
            "news": 4,
            "social": 0,
        },
        "fully_investigated_candidates_supported": 1,
        "second_full_hold_supported": False,
        "candidate_rejection_leaves_remainder": True,
        "budget_conclusion": "One fully investigated candidate and one open position fit. Rejecting a candidate before the hold is reserved leaves the remainder available for another candidate. A second full monitoring window does not fit.",
        "rpc_composition": {
            "complete_holder_package": 20,
            "execution_cost_rpc": 6,
            "post_entry_reserve": 3,
            "total": 29,
        },
        "sol_usd_refresh": {
            "inside_gecko_ceiling": True,
            "requests_included": 4,
            "added_beyond_258": False,
        },
        "gecko_ceiling_source": ceiling,
        "historical_gecko_cap_150": "INTERNAL_STAGE47B_CAMPAIGN_RESTRICTION",
        "provider_rate_limit_documentation_needed": [
            "GeckoTerminal API rate-limit documentation from CoinGecko. The repository only records known_rate_limits as UNKNOWN.",
            "The Solana RPC provider's published rate-limit or acceptable-use terms. The public mainnet endpoint has no verified campaign SLA in this repository.",
        ],
        "live_rate_limit_probe": False,
        "provider_spacing_seconds_documented_internal_floor": 10,
        "commands": {
            "preflight": "python -m tools.stage49b_launcher --preflight",
            "authorization": "python -m tools.stage49b_launcher --authorize --phrase \"AUTHORIZE STAGE49B PROSPECTIVE PAPER\" --manifest-hash <manifest_sha256> --ledger <isolated-ledger.json>",
            "launch": "python -m tools.stage49b_launcher --launch --confirm-launch --phrase \"AUTHORIZE STAGE49B PROSPECTIVE PAPER\" --manifest-hash <manifest_sha256>",
            "status": "python -m tools.stage49b_launcher --status",
            "logs": "python -m tools.stage49b_launcher --logs --database <isolated-campaign.db>",
            "stop": "python -m tools.stage49b_launcher --stop --database <isolated-campaign.db>",
            "emergency_stop": "python -m tools.stage49b_launcher --emergency-stop --database <isolated-campaign.db>",
            "report": "python -m tools.stage49b_launcher --report",
        },
    }
    payload["manifest_sha256"] = _sha(payload)
    return payload


def final_stage49b1_manifest() -> dict[str, Any]:
    """Unactivated reliability correction. It does not replace or relaunch Stage 49B."""

    payload: dict[str, Any] = {
        "campaign_id": "stage49b1-prospective-paper",
        "revision": "stage49b1-operational-proposal",
        "preserves_completed_campaign": "stage49b-prospective-paper",
        "preserves_sha256": [
            final_stage49b_manifest()["manifest_sha256"],
            "df62b18abf98a2e75ec4e949e9b07e804cd712a14acafdc245f3571b22d437ad",
            "a7f934571905bcfadfb01299b6bfc730acbefca71923c79e0671f101539af5f2",
            "e8da9d9925919868e5fcc4244c69a1283961d28f039fc6233c89d5fe8c5cd654",
        ],
        "replaces_prior_manifests": False,
        "activated": False,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "wallet_connected": False,
        "execution_ready": False,
        "duration_seconds": 7200,
        "starting_virtual_usd": "100",
        "strategy": "balanced",
        "maximum_simultaneous_positions": 1,
        "zero_trades_is_success": True,
        "trades_guaranteed": False,
        "authorization_phrase": STAGE49B1_PHRASE,
        "budgets": {"gecko": 258, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 291},
        "budgets_applied": False,
        "ceilings_increased_beyond_proposal": False,
        "provider_requests_sent": 0,
        "gecko_pacing": {
            "rolling_requests_per_minute": 5,
            "minimum_spacing_seconds": 12,
            "public_endpoint_cache_seconds": 60,
            "ceiling_unchanged": True,
        },
        "discovery_schedule": {"allowance": 12, "interval_seconds": 600, "independent_of_one_candidate": True},
        "news_schedule": {"allowance": 4, "interval_seconds": 1800, "independent_of_entry": True},
        "rpc_limitation": (
            "29 Solana RPC calls support one complete unbatched assessment: a 20-call holder package, "
            "6 execution-cost reads, and a 3-call post-entry reserve. A second complete assessment does not fit. "
            "Supported getMultipleAccounts batching keeps the same account evidence and reduces one qualification "
            "to 11 RPC reads, with 3 RPC calls reserved for post-entry monitoring. "
            "Liquidity freshness is a separate confirmed getMultipleAccounts of both vaults plus getBlockTime of that context slot: "
            "2 calls before entry and 8 calls reserved for exit refreshes. SOL/USD has no provider timestamp, so its retrieval is bounded to 60 seconds and three fill refreshes are reserved. "
            "Another candidate can be partially evaluated only when an earlier candidate stops before that package is spent."
        ),
        "qualification": {
            "ranking_minimum": 40,
            "missing_data_is_favorable": False,
            "rpc_reads_per_complete_candidate": 11,
            "post_entry_rpc_reserve": 3,
            "gecko_sol_usd_reads": 1,
            "batched_method": "getMultipleAccounts",
        },
        "permitted_gecko_endpoints": {
            "discovery": "https://api.geckoterminal.com/api/v2/networks/solana/new_pools",
            "trades": "https://api.geckoterminal.com/api/v2/networks/solana/pools/{pool}/trades",
            "sol_usd": "https://api.geckoterminal.com/api/v2/simple/networks/solana/token_price/So11111111111111111111111111111111111111112",
        },
        "request_allocation": {
            "gecko_discovery_pool_snapshots": 12,
            "gecko_trade_observations_full_hold": 242,
            "gecko_liquidity_refreshes": 0,
            "gecko_sol_usd": 1,
            "gecko_sol_usd_fill_refreshes": 3,
            "gecko_unallocated": 0,
            "gecko_total": 258,
            "trade_reads_replace_pool_snapshot_monitors": True,
            "liquidity_refresh_endpoint": "solana_rpc getMultipleAccounts confirmed + getBlockTime",
            "liquidity_provider_time": "getBlockTime of the vault context slot",
            "sol_usd_provider_time_supported": False,
            "solana_rpc_qualification": 11,
            "solana_rpc_pre_entry_liquidity": 2,
            "solana_rpc_exit_liquidity": 8,
            "solana_rpc_post_entry": 3,
            "solana_rpc_unallocated": 5,
            "solana_rpc_total": 29,
            "news": 4,
            "combined": 291,
            "shortfall": None,
        },
        "fully_investigated_candidates_supported": 1,
        "second_complete_assessment_supported": False,
        "database": "data/stage49b1_offline/prospective.db",
        "ledger": "data/stage49_offline/stage49b1_authorization.json",
        "commands": {
            "preflight": "python -m tools.stage49b_launcher --preflight --campaign stage49b1",
            "authorization": "python -m tools.stage49b_launcher --authorize --phrase \"AUTHORIZE STAGE49B1 PROSPECTIVE PAPER\" --manifest-hash <stage49b1_manifest_sha256> --deadline <short-iso-deadline> --ledger data/stage49_offline/stage49b1_authorization.json --database data/stage49b1_offline/prospective.db",
            "launch": "python -m tools.stage49b_launcher --launch --confirm-launch --phrase \"AUTHORIZE STAGE49B1 PROSPECTIVE PAPER\" --manifest-hash <stage49b1_manifest_sha256> --ledger data/stage49_offline/stage49b1_authorization.json --database data/stage49b1_offline/prospective.db",
            "status": "python -m tools.stage49b_launcher --status --database data/stage49b1_offline/prospective.db",
            "report": "python -m tools.stage49b_launcher --report --database data/stage49b1_offline/prospective.db",
        },
    }
    payload["manifest_sha256"] = _sha({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def final_stage49b2_manifest() -> dict[str, Any]:
    """Unactivated recovery proposal. It does not launch and does not raise the ceilings."""

    previous = final_stage49b1_manifest()
    allocation = dict(previous["request_allocation"])
    allocation["solana_rpc_qualification_recovery"] = 2
    allocation["solana_rpc_unallocated"] = 3
    payload: dict[str, Any] = {
        key: value
        for key, value in previous.items()
        if key != "manifest_sha256"
    }
    payload.update(
        {
            "campaign_id": "stage49b2-prospective-paper",
            "revision": "stage49b2-operational-proposal",
            "preserves_completed_campaign": previous["campaign_id"],
            "preserves_sha256": list(previous["preserves_sha256"]) + [previous["manifest_sha256"]],
            "authorization_phrase": STAGE49B2_PHRASE,
            "request_allocation": allocation,
            "database": "data/stage49b2_offline/prospective.db",
            "ledger": "data/stage49_offline/stage49b2_authorization.json",
            "activated": False,
            "ceilings_increased_beyond_proposal": False,
            "provider_requests_sent": 0,
            "solana_rpc_endpoint": "https://api.mainnet-beta.solana.com",
            "provider_proposal": {
                "applied": False,
                "reason": (
                    "The public Solana RPC returned HTTP 429 on the second genuine read while this process "
                    "had sent only one earlier RPC call. Other tenants share that endpoint. Configured Helius "
                    "read-only infrastructure exists and is not activated."
                ),
                "current_endpoint": "https://api.mainnet-beta.solana.com",
                "candidate_origin": "https://mainnet.helius-rpc.com",
                "methods": "the same read-only account, holder, fee, rent, and block-time methods",
                "ceiling_change": None,
            },
            "commands": {
                "preflight": "python -m tools.stage49b_launcher --preflight --campaign stage49b2",
                "authorization": "python -m tools.stage49b_launcher --authorize --phrase \"AUTHORIZE STAGE49B2 PROSPECTIVE PAPER\" --manifest-hash <stage49b2_manifest_sha256> --deadline <short-iso-deadline> --ledger data/stage49_offline/stage49b2_authorization.json --database data/stage49b2_offline/prospective.db",
                "launch": "python -m tools.stage49b_launcher --launch --confirm-launch --phrase \"AUTHORIZE STAGE49B2 PROSPECTIVE PAPER\" --manifest-hash <stage49b2_manifest_sha256> --ledger data/stage49_offline/stage49b2_authorization.json --database data/stage49b2_offline/prospective.db",
                "status": "python -m tools.stage49b_launcher --status --database data/stage49b2_offline/prospective.db",
                "report": "python -m tools.stage49b_launcher --report --database data/stage49b2_offline/prospective.db",
            },
        }
    )
    payload["manifest_sha256"] = _sha({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def final_stage49b2h_manifest() -> dict[str, Any]:
    """Inactive Helius proposal. It does not authorize the larger RPC ceiling."""

    previous = final_stage49b2_manifest()
    contract = helius_provider_contract()
    configurations = {
        "existing_29": rpc_configuration_capacity(29),
        "proposed_60": rpc_configuration_capacity(60),
        "expanded_100": rpc_configuration_capacity(100),
    }
    recommended = configurations["proposed_60"]
    allocation = dict(previous["request_allocation"])
    allocation.update(
        {
            "solana_rpc_qualification": recommended["complete_qualifications"] * 11,
            "solana_rpc_qualification_recovery": recommended["recovery_allowance"],
            "solana_rpc_pre_entry_liquidity": recommended["pre_entry_liquidity_rpc"],
            "solana_rpc_exit_liquidity": recommended["exit_reserve_rpc"],
            "solana_rpc_post_entry": recommended["post_entry_security_rpc"],
            "solana_rpc_mint_screens": recommended["preliminary_mint_screens"],
            "solana_rpc_unallocated": 0,
            "solana_rpc_total": 60,
            "combined": recommended["provider_request_ceiling"],
            "shortfall": None,
        }
    )
    payload: dict[str, Any] = {
        key: value
        for key, value in previous.items()
        if key != "manifest_sha256"
    }
    payload.update(
        {
            "campaign_id": "stage49b2h-prospective-paper",
            "revision": "stage49b2h-helius-proposal",
            "preserves_completed_campaign": previous["preserves_completed_campaign"],
            "preserves_public_rpc_manifest": previous["campaign_id"],
            "preserves_sha256": list(previous["preserves_sha256"]) + [previous["manifest_sha256"]],
            "authorization_phrase": STAGE49B2H_PHRASE,
            "budgets": {
                "gecko": 258,
                "solana_rpc": 60,
                "news_rss": 4,
                "social": 0,
                "combined": recommended["provider_request_ceiling"],
            },
            "request_allocation": allocation,
            "fully_investigated_candidates_supported": recommended["complete_qualifications"],
            "second_complete_assessment_supported": recommended["complete_qualifications"] >= 2,
            "database": "data/stage49b2h_offline/prospective.db",
            "ledger": "data/stage49_offline/stage49b2h_authorization.json",
            "activated": False,
            "ceilings_increased_beyond_proposal": True,
            "increase_authorized": False,
            "provider_requests_sent": 0,
            "solana_rpc_endpoint": HELIUS_RPC_ORIGIN,
            "rpc_limitation": (
                "Sixty Helius read-only calls fund three complete 11-read qualifications, "
                "six recovery calls, one protected pre-entry liquidity refresh, eight protected exit refreshes, "
                "three post-entry security reads, and eight preliminary mint screens. "
                "A mint screen is not a completed qualification. The exit reserve is not spent on another candidate."
            ),
            "rpc_configurations": configurations,
            "recommended_rpc_ceiling": 60,
            "helius_contract": {
                "plan": contract["plan"],
                "endpoint": contract["endpoint"],
                "api_key_in_manifest": False,
                "documented_methods": contract["methods"],
                "documented_credits_per_call": contract["credits_per_call"],
                "unpriced_methods": [
                    "getMultipleAccounts",
                    "getBlockTime",
                    "getRecentPrioritizationFees",
                    "getMinimumBalanceForRentExemption",
                ],
                "estimated_credit_consumption": "UNKNOWN",
                "credit_assumption_not_in_stored_contract": (
                    "If every campaign RPC call cost the documented 1 credit, "
                    "29, 60, and 100 calls would consume 29, 60, and 100 credits."
                ),
                "free_plan_monthly_credits": contract["free_plan_monthly_credits"],
                "free_plan_requests_per_second": contract["free_plan_requests_per_second"],
                "campaign_spacing_seconds": 12,
                "cooldown": "max(Retry-After, 10 seconds)",
                "stored_response_samples": ["getAccountInfo", "getTokenLargestAccounts"],
                "samples_absent": [
                    "getMultipleAccounts",
                    "getBlockTime",
                    "getRecentPrioritizationFees",
                    "getMinimumBalanceForRentExemption",
                ],
            },
            "provider_proposal": {
                "applied": False,
                "increase_authorized": False,
                "public_manifest_sha256": previous["manifest_sha256"],
                "current_public_endpoint": "https://api.mainnet-beta.solana.com",
                "candidate_origin": HELIUS_RPC_ORIGIN,
                "api_key_in_manifest": False,
                "ceiling_change": {"solana_rpc": {"from": 29, "to": 60}, "combined": {"from": 291, "to": 322}},
            },
            "commands": {
                "preflight": "python -m tools.stage49b_launcher --preflight --campaign stage49b2h",
                "authorization": "python -m tools.stage49b_launcher --authorize --phrase \"AUTHORIZE STAGE49B2H PROSPECTIVE PAPER\" --manifest-hash <stage49b2h_manifest_sha256> --deadline <short-iso-deadline> --ledger data/stage49_offline/stage49b2h_authorization.json --database data/stage49b2h_offline/prospective.db",
                "launch": "python -m tools.stage49b_launcher --launch --confirm-launch --phrase \"AUTHORIZE STAGE49B2H PROSPECTIVE PAPER\" --manifest-hash <stage49b2h_manifest_sha256> --ledger data/stage49_offline/stage49b2h_authorization.json --database data/stage49b2h_offline/prospective.db",
                "status": "python -m tools.stage49b_launcher --status --database data/stage49b2h_offline/prospective.db",
                "report": "python -m tools.stage49b_launcher --report --database data/stage49b2h_offline/prospective.db",
            },
        }
    )
    payload["manifest_sha256"] = _sha({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def final_stage49b3_manifest() -> dict[str, Any]:
    """Inactive paper proposal. Pool-owner routing does not raise the request ceilings."""

    previous = final_stage49b2h_manifest()
    payload: dict[str, Any] = {key: value for key, value in previous.items() if key != "manifest_sha256"}
    payload.update(
        {
            "campaign_id": "stage49b3-prospective-paper",
            "revision": "stage49b3-pool-routing",
            "preserves_completed_campaign": "data/stage49b2h_offline/prospective.db",
            "preserves_helius_manifest": previous["campaign_id"],
            "preserves_sha256": list(previous["preserves_sha256"]) + [previous["manifest_sha256"]],
            "authorization_phrase": STAGE49B3_PHRASE,
            "database": "data/stage49b3_offline/prospective.db",
            "ledger": "data/stage49_offline/stage49b3_authorization.json",
            "activated": False,
            "increase_authorized": False,
            "provider_requests_sent": 0,
            "pool_routing": {
                "supported_pool_program": "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",
                "supported_decoder": "inspect_pumpswap_pool_layout",
                "unsupported_reason": "UNSUPPORTED_POOL_PROGRAM",
                "discovery_dex_is_proof": False,
                "owner_verified_before_decoder": True,
                "full_package_reserved_before_owner_check": False,
                "observed_unsupported_program": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
                "observed_protocol": "pump_fun_bonding_curve",
                "bonding_curve_decoder": False,
                "pumpswap_fees_applied_to_other_programs": False,
            },
            "commands": {
                "preflight": "python -m tools.stage49b_launcher --preflight --campaign stage49b3",
                "authorization": "python -m tools.stage49b_launcher --authorize --phrase \"AUTHORIZE STAGE49B3 PROSPECTIVE PAPER\" --manifest-hash <stage49b3_manifest_sha256> --deadline <short-iso-deadline> --ledger data/stage49_offline/stage49b3_authorization.json --database data/stage49b3_offline/prospective.db",
                "launch": "python -m tools.stage49b_launcher --launch --confirm-launch --phrase \"AUTHORIZE STAGE49B3 PROSPECTIVE PAPER\" --manifest-hash <stage49b3_manifest_sha256> --ledger data/stage49_offline/stage49b3_authorization.json --database data/stage49b3_offline/prospective.db",
                "status": "python -m tools.stage49b_launcher --status --database data/stage49b3_offline/prospective.db",
                "report": "python -m tools.stage49b_launcher --report --database data/stage49b3_offline/prospective.db",
            },
        }
    )
    payload["manifest_sha256"] = _sha({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def final_stage49b4_manifest() -> dict[str, Any]:
    """Inactive paper proposal. Bonding-curve support does not raise the request ceilings."""

    previous = final_stage49b3_manifest()
    payload: dict[str, Any] = {key: value for key, value in previous.items() if key != "manifest_sha256"}
    payload.update(
        {
            "campaign_id": "stage49b4-prospective-paper",
            "revision": "stage49b4.2-verified-vault-liquidity",
            "preserves_completed_campaign": "data/stage49b2h_offline/prospective.db",
            "preserves_helius_manifest": previous["campaign_id"],
            "preserves_sha256": list(previous["preserves_sha256"]) + [previous["manifest_sha256"]],
            "authorization_phrase": STAGE49B4_PHRASE,
            "database": "data/stage49b4_offline/prospective.db",
            "ledger": "data/stage49_offline/stage49b4_authorization.json",
            "activated": False,
            "increase_authorized": False,
            "provider_requests_sent": 0,
            "bonding_curve": {
                "program_id": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
                "docs_commit": "e244b35ba70864c029411e81ed1bbd4dee4d2926",
                "sdk": "@pump-fun/pump-sdk",
                "sdk_version": "4.3.1",
                "decoder": "inspect_pump_bonding_curve",
                "current_account_length": 206,
                "quote_execution": "SOL",
                "usdc_valuation": "UNSUPPORTED_QUOTE_VALUATION",
                "virtual_reserves_are_withdrawable": False,
                "pumpswap_fees_used": False,
                "fee_config_required": True,
                "budget_increase": False,
                "entry_liquidity": "real_quote_reserves_usd",
                "gecko_reserve_authorizes_entry": False,
                "gecko_reserve_comparable": False,
                "virtual_reserves_count_as_liquidity": False,
                "accumulated_fees_count_as_liquidity": False,
                "rent_counts_as_liquidity": False,
            },
            "pumpswap_liquidity": {
                "entry_liquidity": "verified_vault_reserve_usd",
                "published_reserve_threshold_retained": True,
                "disagreement_threshold": "0.25",
                "published_reserve_authorizes_entry_alone": False,
                "minimum_usd": {"conservative": "5000", "balanced": "500", "aggressive": "100"},
            },
            "commands": {
                "preflight": "python -m tools.stage49b_launcher --preflight --campaign stage49b4",
                "authorization": "python -m tools.stage49b_launcher --authorize --phrase \"AUTHORIZE STAGE49B4 PROSPECTIVE PAPER\" --manifest-hash <stage49b4_manifest_sha256> --deadline <short-iso-deadline> --ledger data/stage49_offline/stage49b4_authorization.json --database data/stage49b4_offline/prospective.db",
                "launch": "python -m tools.stage49b_launcher --launch --confirm-launch --phrase \"AUTHORIZE STAGE49B4 PROSPECTIVE PAPER\" --manifest-hash <stage49b4_manifest_sha256> --ledger data/stage49_offline/stage49b4_authorization.json --database data/stage49b4_offline/prospective.db",
                "status": "python -m tools.stage49b_launcher --status --database data/stage49b4_offline/prospective.db",
                "report": "python -m tools.stage49b_launcher --report --database data/stage49b4_offline/prospective.db",
            },
        }
    )
    payload["pool_routing"] = {
        **payload["pool_routing"],
        "bonding_curve_decoder": True,
        "bonding_curve_program": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
        "pumpswap_fees_applied_to_other_programs": False,
    }
    payload["manifest_sha256"] = _sha({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def final_stage49b6_manifest() -> dict[str, Any]:
    """Inactive paper proposal. Preparation does not authorize or launch the campaign."""

    previous = final_stage49b4_manifest()
    payload: dict[str, Any] = {key: value for key, value in previous.items() if key != "manifest_sha256"}
    payload.update(
        {
            "campaign_id": STAGE49B6_CAMPAIGN_ID,
            "revision": "stage49b6-preparation",
            "preserves_completed_campaign": "data/stage49b4_offline/prospective.db",
            "preserves_helius_manifest": previous["campaign_id"],
            "preserves_sha256": list(previous["preserves_sha256"]) + [previous["manifest_sha256"]],
            "authorization_phrase": STAGE49B6_PHRASE,
            "database": STAGE49B6_DATABASE,
            "ledger": STAGE49B6_LEDGER,
            "activated": False,
            "increase_authorized": False,
            "provider_requests_sent": 0,
            "preparation_launches": False,
            "preparation_authorizes": False,
            "preparation_state": "PREPARED",
            "retained_limits": {
                "qualification_packages": HELIUS_QUALIFICATION_PACKAGES,
                "unqualified_market_limit": UNQUALIFIED_MARKET_LIMIT,
                "trade_observation_ceiling": TRADE_OBSERVATION_CEILING,
                "qualification_score_minimum": QUALIFICATION_SCORE_MINIMUM,
                "freshness_seconds": FRESHNESS_SECONDS,
                "rpc_qualification_reads": RPC_QUALIFICATION_READS,
                "rpc_qualification_recovery": RPC_QUALIFICATION_RECOVERY,
                "rpc_post_entry_reserve": RPC_POST_ENTRY_RESERVE,
                "liquidity_refresh_rpc": LIQUIDITY_REFRESH_RPC,
                "exit_liquidity_refreshes": EXIT_LIQUIDITY_REFRESHES,
                "exit_reserve_spent_on_new_candidates": False,
            },
            "commands": {
                "preflight": "python -m tools.stage49b_launcher --preflight --campaign stage49b6",
                "prepare": "python -m tools.stage49b_launcher --prepare --phrase \"AUTHORIZE STAGE49B6 PROSPECTIVE PAPER\" --manifest-hash <stage49b6_manifest_sha256> --database data/stage49b6_offline/prospective.db",
                "authorization": "NOT_ENABLED",
                "launch": "SEPARATE_CONFIRMATION_REQUIRED",
            },
        }
    )
    payload["manifest_sha256"] = _sha({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def final_stage49b7_manifest() -> dict[str, Any]:
    """Inactive two-hour paper proposal. Preparation does not authorize or launch."""

    previous = final_stage49b6_manifest()
    payload: dict[str, Any] = {key: value for key, value in previous.items() if key != "manifest_sha256"}
    payload.update(
        {
            "campaign_id": STAGE49B7_CAMPAIGN_ID,
            "revision": "stage49b7-preparation",
            "preserves_completed_campaign": STAGE49B6_DATABASE,
            "preserves_helius_manifest": previous["campaign_id"],
            "preserves_sha256": list(previous["preserves_sha256"]) + [previous["manifest_sha256"]],
            "authorization_phrase": STAGE49B7_PHRASE,
            "database": STAGE49B7_DATABASE,
            "ledger": STAGE49B7_LEDGER,
            "activated": False,
            "increase_authorized": False,
            "provider_requests_sent": 0,
            "preparation_launches": False,
            "preparation_authorizes": False,
            "preparation_state": "PREPARED",
            "duration_seconds": 7200,
            "starting_virtual_usd": "100",
            "retained_limits": {
                **previous["retained_limits"],
                "max_provider_response_bytes": MAX_PROVIDER_RESPONSE_BYTES,
            },
            "commands": {
                "preflight": "python -m tools.stage49b_launcher --preflight --campaign stage49b7",
                "prepare": "python -m tools.stage49b_launcher --prepare --phrase \"AUTHORIZE STAGE49B7 PROSPECTIVE PAPER\" --manifest-hash <stage49b7_manifest_sha256> --database data/stage49b7_offline/prospective.db --ledger data/stage49_offline/stage49b7_authorization.json",
                "authorization": "NOT_ENABLED",
                "launch": "SEPARATE_CONFIRMATION_REQUIRED",
            },
        }
    )
    payload["manifest_sha256"] = _sha({key: value for key, value in payload.items() if key != "manifest_sha256"})
    return payload


def _repository_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _absolute_without_following(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _repository_relative_exact(path: Path) -> str | None:
    """Case-sensitive repository path. This does not follow a symlink or junction."""

    absolute = os.path.normpath(str(_absolute_without_following(path)))
    root = os.path.normpath(str(_absolute_without_following(_repository_root())))
    prefix = root + os.sep
    if not absolute.casefold().startswith(prefix.casefold()):
        return None
    return absolute[len(prefix):].replace("\\", "/")


def _is_reparse_point(path: Path) -> bool:
    try:
        attributes = os.lstat(path).st_file_attributes
    except OSError:
        return False
    if attributes is None:
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _reject_reparse_ancestors(path: Path) -> None:
    absolute = _absolute_without_following(path)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        if _is_reparse_point(current):
            raise RuntimeError("DATABASE_LINK_REJECTED")


def classify_stage49b6_database(path: Path, *, isolated_test_database: bool = False) -> str:
    """Accept the canonical Stage 49B.6 database. Isolated paths require the test-only argument."""

    if path.name.casefold() == "meme_hunter.db":
        raise RuntimeError("PRODUCTION_PORTFOLIO_PROTECTED")
    _reject_reparse_ancestors(path)
    relative = _repository_relative_exact(path)
    if relative in HISTORICAL_CAMPAIGN_DATABASES:
        raise RuntimeError("HISTORICAL_DATABASE_REJECTED")
    if relative == STAGE49B6_DATABASE:
        if isolated_test_database:
            raise RuntimeError("DATABASE_PATH_REJECTED")
        return "new"
    if relative is None and isolated_test_database:
        return "isolated"
    raise RuntimeError("DATABASE_PATH_REJECTED")


def classify_stage49b7_database(path: Path, *, isolated_test_database: bool = False) -> str:
    """Accept the canonical Stage 49B.7 database. Isolated paths require the test-only argument."""

    if path.name.casefold() == "meme_hunter.db":
        raise RuntimeError("PRODUCTION_PORTFOLIO_PROTECTED")
    _reject_reparse_ancestors(path)
    relative = _repository_relative_exact(path)
    if relative in HISTORICAL_CAMPAIGN_DATABASES or relative == STAGE49B6_DATABASE:
        raise RuntimeError("HISTORICAL_DATABASE_REJECTED")
    if relative == STAGE49B7_DATABASE:
        if isolated_test_database:
            raise RuntimeError("DATABASE_PATH_REJECTED")
        return "new"
    if relative is None and isolated_test_database:
        return "isolated"
    raise RuntimeError("DATABASE_PATH_REJECTED")


def _require_preparation_platform() -> None:
    """Windows is the only platform that can pin the parent directory against replacement."""

    if os.name != "nt":
        raise RuntimeError("UNSUPPORTED_PREPARATION_PLATFORM")


class _HeldFile:
    """The exclusively created file, identified by its handle rather than its path."""

    def __init__(self, handle: int, identity: tuple[int, int]) -> None:
        self.handle = handle
        self.identity = identity

    def close(self) -> None:
        handle = self.handle
        if handle is None:
            return
        self.handle = None
        _close_created_file(handle)


class _HeldDirectory:
    """A directory held open so its name cannot be deleted, renamed, or replaced."""

    def __init__(self, handle: int, identity: tuple[int, int]) -> None:
        self.handle = handle
        self.identity = identity

    def close(self) -> None:
        handle = self.handle
        if handle is None:
            return
        self.handle = None
        _close_created_file(handle)


def _invalid_win_handle(handle: int) -> bool:
    return int(handle) in {-1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF}


def _win_kernel32() -> ctypes.WinDLL:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = ctypes.wintypes.HANDLE
    kernel32.GetFileInformationByHandle.argtypes = [ctypes.wintypes.HANDLE, ctypes.c_void_p]
    kernel32.GetFileInformationByHandle.restype = ctypes.wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL
    return kernel32


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", ctypes.wintypes.DWORD),
        ("ftCreationTime", ctypes.wintypes.FILETIME),
        ("ftLastAccessTime", ctypes.wintypes.FILETIME),
        ("ftLastWriteTime", ctypes.wintypes.FILETIME),
        ("dwVolumeSerialNumber", ctypes.wintypes.DWORD),
        ("nFileSizeHigh", ctypes.wintypes.DWORD),
        ("nFileSizeLow", ctypes.wintypes.DWORD),
        ("nNumberOfLinks", ctypes.wintypes.DWORD),
        ("nFileIndexHigh", ctypes.wintypes.DWORD),
        ("nFileIndexLow", ctypes.wintypes.DWORD),
    ]


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ushort),
        ("MaximumLength", ctypes.c_ushort),
        ("Buffer", ctypes.c_wchar_p),
    ]


class _OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ulong),
        ("RootDirectory", ctypes.wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UNICODE_STRING)),
        ("Attributes", ctypes.c_ulong),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IO_STATUS_BLOCK(ctypes.Structure):
    class _Status(ctypes.Union):
        _fields_ = [
            ("Status", ctypes.c_long),
            ("Pointer", ctypes.c_void_p),
        ]

    _anonymous_ = ("_status",)
    _fields_ = [
        ("_status", _Status),
        ("Information", ctypes.c_size_t),
    ]


def _identity_from_handle(handle: int) -> tuple[int, int]:
    if os.name == "nt":
        info = _BY_HANDLE_FILE_INFORMATION()
        if not _win_kernel32().GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
        if info.dwFileAttributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError("DATABASE_LINK_REJECTED")
        file_index = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
        volume = int(info.dwVolumeSerialNumber)
        if volume == 0 or file_index == 0:
            raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
        return volume, file_index
    raise RuntimeError("UNSUPPORTED_PREPARATION_PLATFORM")


def _open_existing_for_identity(path: Path) -> int:
    return _open_existing_file(path, share_delete=True)


def _open_existing_no_delete(path: Path) -> int:
    """Hold an existing file so its directory entry cannot be replaced."""

    return _open_existing_file(path, share_delete=False)


def _open_existing_file(path: Path, *, share_delete: bool) -> int:
    _require_preparation_platform()
    generic_read = 0x80000000
    file_share_read = 0x00000001
    file_share_write = 0x00000002
    file_share_delete = 0x00000004
    open_existing = 3
    file_flag_backup_semantics = 0x02000000
    file_flag_open_reparse_point = 0x00200000
    share = file_share_read | file_share_write
    if share_delete:
        share |= file_share_delete
    handle = _win_kernel32().CreateFileW(
        str(path),
        generic_read,
        share,
        None,
        open_existing,
        file_flag_backup_semantics | file_flag_open_reparse_point,
        None,
    )
    if _invalid_win_handle(handle):
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    return int(handle)


def _single_file_component(name: str) -> str:
    if not name or name in {".", ".."} or any(mark in name for mark in ("\\", "/", ":", "\x00")):
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    return name


def _require_same_directory(parent: _HeldDirectory) -> None:
    """Reject a parent handle whose directory object changed or became a reparse point."""

    if parent is None or parent.handle is None:
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    if _identity_from_handle(parent.handle) != parent.identity:
        raise RuntimeError("DATABASE_LINK_REJECTED")


def _close_created_file(handle: int) -> None:
    _require_preparation_platform()
    _win_kernel32().CloseHandle(handle)


def _win_ntdll() -> ctypes.WinDLL:
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    ntdll.NtCreateFile.argtypes = [
        ctypes.POINTER(ctypes.wintypes.HANDLE),
        ctypes.wintypes.DWORD,
        ctypes.POINTER(_OBJECT_ATTRIBUTES),
        ctypes.POINTER(_IO_STATUS_BLOCK),
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
    ]
    ntdll.NtCreateFile.restype = ctypes.c_long
    ntdll.NtQueryInformationFile.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.POINTER(_IO_STATUS_BLOCK),
        ctypes.c_void_p,
        ctypes.wintypes.ULONG,
        ctypes.wintypes.ULONG,
    ]
    ntdll.NtQueryInformationFile.restype = ctypes.c_long
    return ntdll


def _open_root_directory(anchor: str) -> _HeldDirectory:
    """Open a volume root without delete sharing and without following a mount point."""

    _require_preparation_platform()
    file_read_attributes = 0x00000080
    file_list_directory = 0x00000001
    file_share_read = 0x00000001
    file_share_write = 0x00000002
    open_existing = 3
    file_flag_backup_semantics = 0x02000000
    file_flag_open_reparse_point = 0x00200000
    handle = _win_kernel32().CreateFileW(
        anchor,
        file_read_attributes | file_list_directory,
        file_share_read | file_share_write,
        None,
        open_existing,
        file_flag_backup_semantics | file_flag_open_reparse_point,
        None,
    )
    if _invalid_win_handle(handle):
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    try:
        identity = _identity_from_handle(int(handle))
    except Exception:
        _close_created_file(int(handle))
        raise
    return _HeldDirectory(int(handle), identity)


def _relative_directory(parent: _HeldDirectory, name: str, disposition: int) -> _HeldDirectory:
    """Open or create one child directory through the parent handle.

    ``FILE_OPEN_REPARSE_POINT`` applies to this component. The parent handle is the
    root of the lookup, so an ancestor junction is not followed.
    """

    if parent.handle is None or not name or name in {".", ".."}:
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    name_buffer = ctypes.create_unicode_buffer(name)
    unicode_name = _UNICODE_STRING()
    unicode_name.Length = len(name) * 2
    unicode_name.MaximumLength = (len(name) + 1) * 2
    unicode_name.Buffer = ctypes.cast(name_buffer, ctypes.c_wchar_p)
    attributes = _OBJECT_ATTRIBUTES()
    attributes.Length = ctypes.sizeof(_OBJECT_ATTRIBUTES)
    attributes.RootDirectory = parent.handle
    attributes.ObjectName = ctypes.pointer(unicode_name)
    attributes.Attributes = 0x00000040
    status_block = _IO_STATUS_BLOCK()
    handle = ctypes.wintypes.HANDLE()
    file_read_attributes = 0x00000080
    file_list_directory = 0x00000001
    synchronize = 0x00100000
    file_share_read = 0x00000001
    file_share_write = 0x00000002
    file_attribute_normal = 0x00000080
    file_directory_file = 0x00000001
    file_open_reparse_point = 0x00200000
    file_synchronous_nonalert = 0x00000020
    status = _win_ntdll().NtCreateFile(
        ctypes.byref(handle),
        file_read_attributes | file_list_directory | synchronize,
        ctypes.byref(attributes),
        ctypes.byref(status_block),
        None,
        file_attribute_normal,
        file_share_read | file_share_write,
        disposition,
        file_directory_file | file_open_reparse_point | file_synchronous_nonalert,
        None,
        0,
    )
    if status != 0 or not handle.value or _invalid_win_handle(int(handle.value)):
        missing = ctypes.c_long(0xC0000034).value
        collision = ctypes.c_long(0xC0000035).value
        if status == missing:
            raise FileNotFoundError(name)
        if status == collision:
            raise FileExistsError(name)
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    raw = int(handle.value)
    try:
        identity = _identity_from_handle(raw)
    except Exception:
        _close_created_file(raw)
        raise
    return _HeldDirectory(raw, identity)


def _open_or_create_child_directory(parent: _HeldDirectory, name: str) -> _HeldDirectory:
    nt_file_open = 1
    nt_file_create = 2
    try:
        return _relative_directory(parent, name, nt_file_open)
    except FileNotFoundError:
        try:
            return _relative_directory(parent, name, nt_file_create)
        except FileExistsError:
            return _relative_directory(parent, name, nt_file_open)


def _pin_directory_chain(directory: Path) -> list[_HeldDirectory]:
    """Hold every directory from the volume root through ``directory``.

    Missing directories are created relative to the held parent. A junction or
    symlink is rejected from the directory handle before a database file is created.
    """

    _require_preparation_platform()
    absolute = _absolute_without_following(directory)
    held: list[_HeldDirectory] = []
    try:
        current = _open_root_directory(absolute.anchor)
        held.append(current)
        for part in absolute.parts[1:]:
            current = _open_or_create_child_directory(current, part)
            held.append(current)
        if not held:
            raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
        return held
    except Exception:
        for item in reversed(held):
            item.close()
        raise


def _volume_relative_name(handle: int) -> str:
    file_name_information = 9
    overflow = ctypes.c_long(0x80000005).value
    for size in (1024, 8192, 65536):
        buffer = ctypes.create_string_buffer(size)
        status_block = _IO_STATUS_BLOCK()
        status = _win_ntdll().NtQueryInformationFile(
            handle,
            ctypes.byref(status_block),
            buffer,
            size,
            file_name_information,
        )
        if status == overflow:
            continue
        if status != 0:
            raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
        length = int.from_bytes(buffer.raw[:4], "little")
        if length <= 0 or 4 + length > size:
            raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
        return buffer.raw[4:4 + length].decode("utf-16le")
    raise RuntimeError("FILE_IDENTITY_UNVERIFIED")


def _require_anchored_child(parent: _HeldDirectory, handle: int, name: str) -> None:
    parent_name = _volume_relative_name(parent.handle)
    child_name = _volume_relative_name(handle)
    expected = parent_name + name if parent_name.endswith("\\") else parent_name + "\\" + name
    if child_name.casefold() != expected.casefold():
        raise RuntimeError("DATABASE_LINK_REJECTED")


def _create_exclusive_file(parent: _HeldDirectory, name: str) -> _HeldFile:
    """Create one new file inside the already held directory object.

    The name is a single component relative to ``parent.handle``. A junction set on
    that directory cannot be followed: ``FILE_CREATE`` either creates the file in
    that object or fails closed.
    """

    _require_preparation_platform()
    name = _single_file_component(name)
    _require_same_directory(parent)
    name_buffer = ctypes.create_unicode_buffer(name)
    unicode_name = _UNICODE_STRING()
    unicode_name.Length = len(name) * 2
    unicode_name.MaximumLength = (len(name) + 1) * 2
    unicode_name.Buffer = ctypes.cast(name_buffer, ctypes.c_wchar_p)
    attributes = _OBJECT_ATTRIBUTES()
    attributes.Length = ctypes.sizeof(_OBJECT_ATTRIBUTES)
    attributes.RootDirectory = parent.handle
    attributes.ObjectName = ctypes.pointer(unicode_name)
    attributes.Attributes = 0x00000040
    status_block = _IO_STATUS_BLOCK()
    handle = ctypes.wintypes.HANDLE()
    generic_read = 0x80000000
    generic_write = 0x40000000
    synchronize = 0x00100000
    file_share_read = 0x00000001
    file_share_write = 0x00000002
    file_attribute_normal = 0x00000080
    nt_file_create = 2
    file_non_directory_file = 0x00000040
    file_open_reparse_point = 0x00200000
    file_synchronous_nonalert = 0x00000020
    status = _win_ntdll().NtCreateFile(
        ctypes.byref(handle),
        generic_read | generic_write | synchronize,
        ctypes.byref(attributes),
        ctypes.byref(status_block),
        None,
        file_attribute_normal,
        file_share_read | file_share_write,
        nt_file_create,
        file_non_directory_file | file_open_reparse_point | file_synchronous_nonalert,
        None,
        0,
    )
    if status != 0 or not handle.value or _invalid_win_handle(int(handle.value)):
        collision = ctypes.c_long(0xC0000035).value
        link_stopped = {
            ctypes.c_long(0xC0000280).value,
            ctypes.c_long(0x8000002D).value,
            ctypes.c_long(0x00000104).value,
        }
        if status == collision:
            raise RuntimeError("DATABASE_ALREADY_EXISTS")
        if status in link_stopped:
            raise RuntimeError("DATABASE_LINK_REJECTED")
        try:
            _require_same_directory(parent)
        except RuntimeError as exc:
            raise RuntimeError("DATABASE_LINK_REJECTED") from exc
        raise RuntimeError("FILE_IDENTITY_UNVERIFIED")
    raw = int(handle.value)
    try:
        _require_same_directory(parent)
        identity = _identity_from_handle(raw)
        _require_anchored_child(parent, raw, name)
    except Exception:
        _close_created_file(raw)
        raise
    return _HeldFile(raw, identity)


def _confirm_same_file(path: Path, identity: tuple[int, int]) -> None:
    handle = _open_existing_for_identity(path)
    try:
        current = _identity_from_handle(handle)
    finally:
        _close_created_file(handle)
    if current != identity:
        raise RuntimeError("DATABASE_IDENTITY_MISMATCH")


def _require_paper_preparation_manifest(manifest: dict[str, Any], manifest_hash: str) -> str:
    if manifest_hash != manifest["manifest_sha256"] or manifest.get("mode") != "PAPER_ONLY":
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if manifest.get("activated") is not False or manifest.get("orders_enabled") is not False or manifest.get("wallet_connected") is not False:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    if manifest.get("starting_virtual_usd") != "100" or manifest.get("zero_trades_is_success") is not True:
        raise RuntimeError("BUDGET_MISMATCH")
    expected_budget = {"gecko": 258, "solana_rpc": 60, "news_rss": 4, "social": 0, "combined": 322}
    if manifest.get("budgets") != expected_budget:
        raise RuntimeError("BUDGET_MISMATCH")
    endpoint = str(manifest.get("solana_rpc_endpoint") or "")
    if endpoint != HELIUS_RPC_ORIGIN or "?" in endpoint:
        raise RuntimeError("UNKNOWN_RPC_ENDPOINT")
    return endpoint


def _prepare_paper_book(
    *,
    phrase: str,
    expected_phrase: str,
    campaign_id: str,
    manifest: dict[str, Any],
    manifest_hash: str,
    database: Path,
    classify: Any,
    canonical_database: str,
    now: datetime | None = None,
    isolated_test_database: bool = False,
) -> dict[str, Any]:
    """Create one prepared paper book. This does not authorize, launch, or contact a provider."""

    if phrase != expected_phrase or manifest.get("campaign_id") != campaign_id:
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    endpoint = _require_paper_preparation_manifest(manifest, manifest_hash)
    _require_preparation_platform()
    database = _absolute_without_following(database)
    scope = classify(database, isolated_test_database=isolated_test_database)
    if database.exists():
        raise RuntimeError("DATABASE_ALREADY_EXISTS")
    held: _HeldFile | None = None
    connection: sqlite3.Connection | None = None
    parents: list[_HeldDirectory] = []
    try:
        parents = _pin_directory_chain(database.parent)
        parent_identity = parents[-1].identity
        _confirm_same_file(database.parent, parent_identity)
        held = _create_exclusive_file(parents[-1], database.name)
        _confirm_same_file(database, held.identity)
        _confirm_same_file(database.parent, parent_identity)
        connection = sqlite3.connect(os.fspath(database))
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        _confirm_same_file(database, held.identity)
        _confirm_same_file(database.parent, parent_identity)
        clock = now or datetime.now(timezone.utc)
        if clock.tzinfo is None:
            clock = clock.replace(tzinfo=timezone.utc)
        prepared_at = _now_text(clock)
        _migrate(connection)
        if connection.execute("SELECT id FROM campaign WHERE id = 1").fetchone() is not None:
            raise RuntimeError("DATABASE_ALREADY_EXISTS")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            INSERT INTO campaign (
                id, campaign_id, mode, strategy, strategy_version, state, provider_mode,
                started_at, expires_at, heartbeat, emergency_stop, orders_enabled,
                wallet_connected, spacing_seconds, activated, solana_rpc_endpoint
            ) VALUES (1, ?, 'PAPER_ONLY', ?, ?, 'PREPARED', 'prepared', ?, ?, NULL, 0, 0, 0, 12, 0, ?)
            """,
            # Equal timestamps are a not-started sentinel. They are not the 7,200-second deadline.
            (campaign_id, DEFAULT_PROFILE, STRATEGY_VERSION, prepared_at, prepared_at, endpoint),
        )
        connection.execute(
            "INSERT INTO portfolio (id, starting_cash, cash, reserved_cash, realized_pnl, day_loss, peak_equity) VALUES (1, '100', '100', '0', '0', '0', '100')"
        )
        for provider in ("gecko", "solana_rpc", "news_rss"):
            connection.execute(
                "INSERT INTO budgets (provider, maximum, consumed, reserved) VALUES (?, ?, 0, 0)",
                (provider, int(manifest["budgets"][provider])),
            )
        connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, 'prepared', ?)",
            (prepared_at, "paper portfolio prepared without launch"),
        )
        connection.commit()
    except Exception:
        if connection is not None:
            connection.close()
            connection = None
        if held is not None and parents:
            identity = held.identity
            parent_identity = parents[-1].identity
            same_file = False
            try:
                _confirm_same_file(database, identity)
                _confirm_same_file(database.parent, parent_identity)
                same_file = True
            except Exception:
                same_file = False
            held.close()
            held = None
            if same_file:
                try:
                    _confirm_same_file(database, identity)
                    _confirm_same_file(database.parent, parent_identity)
                    database.unlink()
                except Exception:
                    pass
        raise
    finally:
        if connection is not None:
            connection.close()
        if held is not None:
            held.close()
        for parent in reversed(parents):
            parent.close()
    return {
        "campaign_id": campaign_id,
        "manifest_sha256": manifest_hash,
        "state": "PREPARED",
        "mode": "PAPER_ONLY",
        "authorized": False,
        "launched": False,
        "paper_launched": False,
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "starting_virtual_usd": "100",
        "orders": 0,
        "positions": 0,
        "worker_started": False,
        "provider_requests_sent": 0,
        "database_scope": scope,
        "database": canonical_database if scope == "new" else "isolated",
    }


def prepare_stage49b6(
    *,
    phrase: str,
    manifest_hash: str,
    database: Path,
    now: datetime | None = None,
    isolated_test_database: bool = False,
) -> dict[str, Any]:
    """Create one prepared paper book. This does not authorize, launch, or contact a provider.

    The production caller must leave ``isolated_test_database`` false. The CLI does not set it.
    """

    return _prepare_paper_book(
        phrase=phrase,
        expected_phrase=STAGE49B6_PHRASE,
        campaign_id=STAGE49B6_CAMPAIGN_ID,
        manifest=final_stage49b6_manifest(),
        manifest_hash=manifest_hash,
        database=database,
        classify=classify_stage49b6_database,
        canonical_database=STAGE49B6_DATABASE,
        now=now,
        isolated_test_database=isolated_test_database,
    )


def _classify_stage49b7_ledger(path: Path, *, isolated_test_database: bool) -> str:
    _reject_reparse_ancestors(path)
    if path.exists() and _is_reparse_point(path):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    relative = _repository_relative_exact(path)
    if relative == STAGE49B6_LEDGER:
        raise RuntimeError("LEDGER_PATH_REJECTED")
    if relative == STAGE49B7_LEDGER:
        if isolated_test_database:
            raise RuntimeError("LEDGER_PATH_REJECTED")
        return "canonical"
    if relative is None and isolated_test_database and path.suffix == ".json":
        return "isolated"
    raise RuntimeError("LEDGER_PATH_REJECTED")


def _stage49b7_database_label(database: Path, scope: str) -> str:
    if scope == "new":
        return STAGE49B7_DATABASE
    return str(_absolute_without_following(database))


def _remove_prepared_database(database: Path, identity: tuple[int, int]) -> None:
    try:
        _confirm_same_file(database, identity)
        database.unlink()
    except Exception:
        pass


def prepare_stage49b7(
    *,
    phrase: str,
    manifest_hash: str,
    database: Path,
    ledger_path: Path,
    now: datetime | None = None,
    isolated_test_database: bool = False,
) -> dict[str, Any]:
    """Create one prepared Stage 49B.7 paper book and ledger. This does not authorize or launch."""

    manifest = final_stage49b7_manifest()
    if phrase != STAGE49B7_PHRASE or manifest.get("campaign_id") != STAGE49B7_CAMPAIGN_ID:
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    _require_paper_preparation_manifest(manifest, manifest_hash)
    if int(manifest.get("duration_seconds") or 0) != 7200:
        raise RuntimeError("BUDGET_MISMATCH")
    if int(manifest.get("retained_limits", {}).get("max_provider_response_bytes") or 0) != MAX_PROVIDER_RESPONSE_BYTES:
        raise RuntimeError("BUDGET_MISMATCH")
    _require_preparation_platform()
    database = _absolute_without_following(database)
    ledger_path = _absolute_without_following(ledger_path)
    scope = classify_stage49b7_database(database, isolated_test_database=isolated_test_database)
    ledger_scope = _classify_stage49b7_ledger(ledger_path, isolated_test_database=isolated_test_database)
    if (scope == "new") != (ledger_scope == "canonical"):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    if database.exists():
        raise RuntimeError("DATABASE_ALREADY_EXISTS")
    if ledger_path.exists():
        raise RuntimeError("AUTHORIZATION_LEDGER_EXISTS")
    prepared = _prepare_paper_book(
        phrase=phrase,
        expected_phrase=STAGE49B7_PHRASE,
        campaign_id=STAGE49B7_CAMPAIGN_ID,
        manifest=manifest,
        manifest_hash=manifest_hash,
        database=database,
        classify=classify_stage49b7_database,
        canonical_database=STAGE49B7_DATABASE,
        now=now,
        isolated_test_database=isolated_test_database,
    )
    pinned = _PinnedDatabase(database)
    try:
        connection = _connect_existing(database, write=False)
        try:
            book = _load_book(connection)
        finally:
            connection.close()
        campaign = book["campaign"]
        if campaign.get("campaign_id") != STAGE49B7_CAMPAIGN_ID or campaign.get("state") != "PREPARED":
            raise RuntimeError("PREPARED_INVARIANT_FAILED")
        if campaign.get("started_at") != campaign.get("expires_at") or campaign.get("mode") != "PAPER_ONLY":
            raise RuntimeError("PREPARED_INVARIANT_FAILED")
        if book["jobs"] or book["locks"] or any(book["counts"].values()):
            raise RuntimeError("PREPARED_INVARIANT_FAILED")
        pinned.confirm()
        record = {
            "activated": False,
            "authorized_at": None,
            "campaign_id": STAGE49B7_CAMPAIGN_ID,
            "database": _stage49b7_database_label(database, scope),
            "database_identity": _identity_record(pinned.identity),
            "database_scope": scope,
            "expires_at": None,
            "launched_at": None,
            "manifest_sha256": manifest_hash,
            "mode": "PAPER_ONLY",
            "orders_enabled": False,
            "provider_requests_sent": 0,
            "revision": None,
            "state": "PREPARED",
            "wallet_connected": False,
            "worker_started": False,
        }
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        _write_new_ledger(ledger_path, record)
        pinned.confirm()
    except Exception:
        identity = pinned.identity
        pinned.close()
        _remove_prepared_database(database, identity)
        raise
    pinned.close()
    return {
        **prepared,
        "ledger": STAGE49B7_LEDGER if ledger_scope == "canonical" else "isolated",
        "ledger_state": "PREPARED",
        "authorized": False,
        "launched": False,
        "worker_started": False,
        "provider_requests_sent": 0,
    }


_STAGE49B6_LEDGER_KEYS = frozenset(
    {
        "activated",
        "authorized_at",
        "campaign_id",
        "database",
        "database_identity",
        "database_scope",
        "expires_at",
        "launched_at",
        "manifest_sha256",
        "mode",
        "orders_enabled",
        "provider_requests_sent",
        "revision",
        "state",
        "wallet_connected",
        "worker_started",
    }
)
_STAGE49B6_ZERO_TABLES = (
    "orders",
    "positions",
    "fills",
    "provider_calls",
    "candidates",
    "transitions",
    "equity",
    "cash_adjustments",
    "provider_cooldown",
    "raw_responses",
    "news_articles",
)
_STAGE49B6_NEWS_PRIORITY = 90


def _clock(now: datetime | None) -> datetime:
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    return clock.astimezone(timezone.utc)


def _git_text(args: list[str]) -> str:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=_repository_root(),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise RuntimeError("REVISION_UNVERIFIED") from exc
    if completed.returncode != 0:
        raise RuntimeError("REVISION_UNVERIFIED")
    return completed.stdout


def _valid_revision(revision: str) -> bool:
    return len(revision) == 40 and all(character in "0123456789abcdef" for character in revision)


def _source_revision() -> str:
    """Return HEAD only when it is the committed Stage 49B.6 implementation on main.

    A dirty tracked change or a non-ignored untracked file fails closed. Ignored files,
    including databases and ``.env``, do not count.
    """

    branch = _git_text(["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    if branch != STAGE49B6_BRANCH:
        raise RuntimeError("REVISION_UNVERIFIED")
    revision = _git_text(["rev-parse", "HEAD"]).strip()
    if not _valid_revision(revision):
        raise RuntimeError("REVISION_UNVERIFIED")
    status = _git_text(["status", "--porcelain=v1", "--untracked-files=all"])
    if status.strip():
        raise RuntimeError("WORKTREE_DIRTY")
    return revision


def _stage49b6_manifest_or_reject(phrase: str, manifest_hash: str, campaign_id: str) -> dict[str, Any]:
    """Accept only the Stage 49B.6 phrase, campaign, and manifest. This opens nothing."""

    if phrase != STAGE49B6_PHRASE:
        raise RuntimeError("PILOT_NOT_AUTHORIZED")
    if campaign_id != STAGE49B6_CAMPAIGN_ID:
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    manifest = final_stage49b6_manifest()
    if manifest_hash != manifest["manifest_sha256"] or manifest.get("mode") != "PAPER_ONLY":
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if manifest.get("campaign_id") != STAGE49B6_CAMPAIGN_ID:
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    if manifest.get("activated") is not False or manifest.get("orders_enabled") is not False or manifest.get("wallet_connected") is not False:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    if manifest.get("zero_trades_is_success") is not True or manifest.get("starting_virtual_usd") != "100":
        raise RuntimeError("BUDGET_MISMATCH")
    if manifest.get("budgets") != {"gecko": 258, "solana_rpc": 60, "news_rss": 4, "social": 0, "combined": 322}:
        raise RuntimeError("BUDGET_MISMATCH")
    if int(manifest.get("duration_seconds") or 0) != 7200:
        raise RuntimeError("BUDGET_MISMATCH")
    if str(manifest.get("solana_rpc_endpoint") or "") != HELIUS_RPC_ORIGIN:
        raise RuntimeError("UNKNOWN_RPC_ENDPOINT")
    return manifest


def _classify_stage49b6_ledger(path: Path, *, isolated_test_database: bool) -> str:
    _reject_reparse_ancestors(path)
    if path.exists() and _is_reparse_point(path):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    relative = _repository_relative_exact(path)
    if relative == STAGE49B6_LEDGER:
        if isolated_test_database:
            raise RuntimeError("LEDGER_PATH_REJECTED")
        return "canonical"
    if relative is None and isolated_test_database and path.suffix == ".json":
        return "isolated"
    raise RuntimeError("LEDGER_PATH_REJECTED")


def _database_label(database: Path, scope: str) -> str:
    if scope == "new":
        return STAGE49B6_DATABASE
    return str(_absolute_without_following(database))


def _identity_record(identity: tuple[int, int]) -> dict[str, str]:
    return {"volume_serial": str(identity[0]), "file_index": str(identity[1])}


def _identity_pair(record: dict[str, Any]) -> tuple[int, int]:
    raw = record.get("database_identity")
    if not isinstance(raw, dict):
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    try:
        volume = int(str(raw["volume_serial"]))
        index = int(str(raw["file_index"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID") from exc
    if volume <= 0 or index <= 0:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    return volume, index


class _PinnedDatabase:
    """An existing database held open so it cannot be deleted or replaced."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle: int | None = _open_existing_no_delete(path)
        try:
            self.identity = _identity_from_handle(self.handle)
            _confirm_same_file(path, self.identity)
        except Exception:
            self.close()
            raise

    def confirm(self) -> None:
        if self.handle is None or _identity_from_handle(self.handle) != self.identity:
            raise RuntimeError("DATABASE_IDENTITY_MISMATCH")
        _confirm_same_file(self.path, self.identity)

    def close(self) -> None:
        handle = self.handle
        self.handle = None
        if handle is not None:
            _close_created_file(handle)


def _require_stage49b6_database_file(path: Path) -> None:
    if _is_reparse_point(path):
        raise RuntimeError("DATABASE_LINK_REJECTED")
    if not path.is_file():
        raise RuntimeError("DATABASE_NOT_PREPARED")


def _connect_existing(path: Path, *, write: bool) -> sqlite3.Connection:
    mode = "rw" if write else "ro"
    uri = f"{_absolute_without_following(path).as_uri()}?mode={mode}"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise RuntimeError("DATABASE_NOT_PREPARED") from exc
    connection.row_factory = sqlite3.Row
    if write:
        connection.isolation_level = None
        connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _rollback(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _count_table(connection: sqlite3.Connection, table: str) -> int:
    try:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.Error as exc:
        raise RuntimeError("PREPARED_INVARIANT_FAILED") from exc


def _budget_rows(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        fetched = connection.execute(
            """
            SELECT provider, maximum, consumed, reserved, monitoring_reserved, qualification_reserved
            FROM budgets ORDER BY provider
            """
        ).fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError("PREPARED_INVARIANT_FAILED") from exc
    return [
        {
            "provider": row["provider"],
            "maximum": int(row["maximum"]),
            "consumed": int(row["consumed"]),
            "reserved": int(row["reserved"]),
            "monitoring_reserved": int(row["monitoring_reserved"]),
            "qualification_reserved": int(row["qualification_reserved"]),
        }
        for row in fetched
    ]


def _expected_budgets() -> list[dict[str, Any]]:
    return [
        {"provider": "gecko", "maximum": 258, "consumed": 0, "reserved": 0, "monitoring_reserved": 0, "qualification_reserved": 0},
        {"provider": "news_rss", "maximum": 4, "consumed": 0, "reserved": 0, "monitoring_reserved": 0, "qualification_reserved": 0},
        {"provider": "solana_rpc", "maximum": 60, "consumed": 0, "reserved": 0, "monitoring_reserved": 0, "qualification_reserved": 0},
    ]


def _load_book(connection: sqlite3.Connection) -> dict[str, Any]:
    try:
        campaign = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
        portfolio = connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        events = connection.execute("SELECT kind, detail FROM events ORDER BY id").fetchall()
        locks = connection.execute("SELECT token, heartbeat, epoch FROM worker_lock").fetchall()
        jobs = connection.execute(
            """
            SELECT job_key, kind, provider, priority, due_at, status, dispatch_state,
                   candidate_id, mint, pool, accounting_applied, response_json
            FROM jobs ORDER BY job_key
            """
        ).fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError("PREPARED_INVARIANT_FAILED") from exc
    if campaign is None or portfolio is None:
        raise RuntimeError("DATABASE_NOT_PREPARED")
    return {
        "campaign": dict(campaign),
        "portfolio": dict(portfolio),
        "events": [{"kind": row["kind"], "detail": row["detail"]} for row in events],
        "locks": [dict(row) for row in locks],
        "jobs": [
            {
                "job_key": row["job_key"],
                "kind": row["kind"],
                "provider": row["provider"],
                "priority": int(row["priority"]),
                "due_at": row["due_at"],
                "status": row["status"],
                "dispatch_state": row["dispatch_state"],
                "candidate_id": row["candidate_id"],
                "mint": row["mint"],
                "pool": row["pool"],
                "accounting_applied": int(row["accounting_applied"]),
                "response_json": row["response_json"],
            }
            for row in jobs
        ],
        "budgets": _budget_rows(connection),
        "counts": {table: _count_table(connection, table) for table in _STAGE49B6_ZERO_TABLES + ("jobs", "worker_lock")},
    }


def _require_flat_portfolio(portfolio: dict[str, Any], error: str) -> None:
    expected = {
        "starting_cash": "100",
        "cash": "100",
        "reserved_cash": "0",
        "realized_pnl": "0",
        "day_loss": "0",
        "peak_equity": "100",
    }
    for key, value in expected.items():
        if str(portfolio.get(key)) != value:
            raise RuntimeError(error)


def _blank(value: Any) -> bool:
    return value in {None, ""}


def _require_prepared_book(book: dict[str, Any], campaign_id: str = STAGE49B6_CAMPAIGN_ID) -> None:
    campaign = book["campaign"]
    if campaign.get("state") != "PREPARED":
        raise RuntimeError("DATABASE_STATE_REJECTED")
    if campaign.get("campaign_id") != campaign_id or campaign.get("mode") != "PAPER_ONLY":
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    if campaign.get("provider_mode") != "prepared" or campaign.get("started_at") != campaign.get("expires_at"):
        # The matching timestamps record preparation only. Launch replaces both.
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    if campaign.get("strategy") != DEFAULT_PROFILE or campaign.get("strategy_version") != STRATEGY_VERSION:
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    if int(campaign.get("spacing_seconds") or 0) != 12 or campaign.get("solana_rpc_endpoint") != HELIUS_RPC_ORIGIN:
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    if any(int(campaign.get(flag) or 0) != 0 for flag in ("orders_enabled", "wallet_connected", "activated", "emergency_stop")):
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    if not _blank(campaign.get("stop_reason")) or not _blank(campaign.get("heartbeat")):
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    if not _blank(campaign.get("scheduler_phase")) or not _blank(campaign.get("scheduler_reason")):
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    _require_flat_portfolio(book["portfolio"], "PREPARED_INVARIANT_FAILED")
    if book["budgets"] != _expected_budgets() or any(book["counts"].values()):
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    if book["locks"] or book["jobs"]:
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    if book["events"] != [{"kind": "prepared", "detail": "paper portfolio prepared without launch"}]:
        raise RuntimeError("PREPARED_INVARIANT_FAILED")


def _reject_worker_lock(book: dict[str, Any], now: datetime) -> None:
    locks = book["locks"]
    if not locks:
        return
    if len(locks) != 1:
        raise RuntimeError("PREPARED_INVARIANT_FAILED")
    try:
        age = (_clock(now) - _parse_time(str(locks[0]["heartbeat"]))).total_seconds()
    except (TypeError, ValueError) as exc:
        raise RuntimeError("PREPARED_INVARIANT_FAILED") from exc
    if age < STALE_LOCK_SECONDS:
        raise RuntimeError("WORKER_LOCK_HELD")
    raise RuntimeError("PREPARED_INVARIANT_FAILED")


def _job_plan(started_text: str, news_budget: int) -> list[dict[str, Any]]:
    if DISCOVERY_JOB_PRIORITY != 32:
        raise RuntimeError("BUDGET_MISMATCH")
    started = _parse_time(started_text)
    plan = [
        {
            "job_key": "discover-0",
            "kind": "discover",
            "provider": "gecko",
            "priority": 32,
            "due_at": started_text,
            "status": "SCHEDULED",
            "dispatch_state": "NOT_SENT",
            "candidate_id": None,
            "mint": None,
            "pool": None,
            "accounting_applied": 0,
            "response_json": None,
        }
    ]
    for index in range(min(NEWS_LIMIT, int(news_budget))):
        plan.append(
            {
                "job_key": f"news-{index}",
                "kind": "news",
                "provider": "news_rss",
                "priority": _STAGE49B6_NEWS_PRIORITY,
                "due_at": _now_text(started + timedelta(seconds=index * NEWS_INTERVAL_SECONDS)),
                "status": "SCHEDULED",
                "dispatch_state": "NOT_SENT",
                "candidate_id": None,
                "mint": None,
                "pool": None,
                "accounting_applied": 0,
                "response_json": None,
            }
        )
    return plan


def _launch_event_detail(started_text: str, expires_text: str, revision: str, job_count: int) -> dict[str, Any]:
    return {
        "expires_at": expires_text,
        "jobs": job_count,
        "provider_requests_sent": 0,
        "revision": revision,
        "started_at": started_text,
        "worker_started": False,
    }


def _require_launched_book(
    book: dict[str, Any],
    duration_seconds: int,
    news_budget: int,
    campaign_id: str = STAGE49B6_CAMPAIGN_ID,
) -> dict[str, Any]:
    """Accept only the single transition this launcher writes. Anything else stays unlaunched."""

    campaign = book["campaign"]
    if campaign.get("state") != "RUNNING" or campaign.get("provider_mode") != "genuine":
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if campaign.get("campaign_id") != campaign_id or campaign.get("mode") != "PAPER_ONLY":
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if any(int(campaign.get(flag) or 0) != 0 for flag in ("orders_enabled", "wallet_connected", "activated", "emergency_stop")):
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if not _blank(campaign.get("stop_reason")) or not _blank(campaign.get("scheduler_phase")) or not _blank(campaign.get("scheduler_reason")):
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if campaign.get("strategy") != DEFAULT_PROFILE or campaign.get("strategy_version") != STRATEGY_VERSION:
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if int(campaign.get("spacing_seconds") or 0) != 12 or campaign.get("solana_rpc_endpoint") != HELIUS_RPC_ORIGIN:
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    _require_flat_portfolio(book["portfolio"], "LAUNCH_RECONCILIATION_REJECTED")
    if book["budgets"] != _expected_budgets() or book["locks"]:
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if any(book["counts"][table] != 0 for table in _STAGE49B6_ZERO_TABLES + ("worker_lock",)):
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if len(book["events"]) != 2 or book["events"][0] != {"kind": "prepared", "detail": "paper portfolio prepared without launch"}:
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if book["events"][1]["kind"] != "launched":
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    try:
        detail = json.loads(book["events"][1]["detail"])
        started = _parse_time(str(campaign.get("started_at")))
        expires = _parse_time(str(campaign.get("expires_at")))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED") from exc
    plan = _job_plan(str(campaign.get("started_at")), news_budget)
    expected = _launch_event_detail(str(campaign.get("started_at")), str(campaign.get("expires_at")), str(detail.get("revision") or ""), len(plan))
    revision = str(detail.get("revision") or "")
    if detail != expected or expires - started != timedelta(seconds=duration_seconds):
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if len(revision) != 40 or any(character not in "0123456789abcdef" for character in revision):
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    if book["jobs"] != plan or book["counts"]["jobs"] != len(plan):
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    return {
        "started_at": str(campaign["started_at"]),
        "expires_at": str(campaign["expires_at"]),
        "revision": revision,
        "jobs": len(plan),
    }


def _schedule_stage49b6_jobs(connection: sqlite3.Connection, started_text: str, news_budget: int) -> int:
    """Schedule the same initial jobs as a new paper campaign, exactly once per launch transaction."""

    for job in _job_plan(started_text, news_budget):
        connection.execute(
            """
            INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, ?, ?, ?, ?, 'SCHEDULED', NULL, NULL, NULL)
            """,
            (job["job_key"], job["kind"], job["provider"], job["priority"], job["due_at"]),
        )
    return len(_job_plan(started_text, news_budget))


def _stage49b6_transition(
    connection: sqlite3.Connection,
    now: datetime,
    revision: str | None,
    duration_seconds: int,
    news_budget: int,
    campaign_id: str = STAGE49B6_CAMPAIGN_ID,
) -> dict[str, Any]:
    book = _load_book(connection)
    if book["campaign"].get("state") == "RUNNING":
        confirmed = _require_launched_book(book, duration_seconds, news_budget, campaign_id)
        if confirmed["revision"] != revision:
            raise RuntimeError("REVISION_UNVERIFIED")
        return {"wrote": False, "reconciled": True, **confirmed}
    _reject_worker_lock(book, now)
    _require_prepared_book(book, campaign_id)
    if not isinstance(revision, str) or len(revision) != 40:
        raise RuntimeError("REVISION_UNVERIFIED")
    started = _now_text(now)
    expires = _now_text(now + timedelta(seconds=duration_seconds))
    updated = connection.execute(
        """
        UPDATE campaign
        SET state = 'RUNNING', provider_mode = 'genuine', started_at = ?, expires_at = ?
        WHERE id = 1
          AND campaign_id = ?
          AND mode = 'PAPER_ONLY'
          AND state = 'PREPARED'
          AND provider_mode = 'prepared'
          AND started_at = expires_at
          AND orders_enabled = 0
          AND wallet_connected = 0
          AND activated = 0
          AND emergency_stop = 0
        """,
        (started, expires, campaign_id),
    )
    if updated.rowcount != 1:
        raise RuntimeError("DATABASE_STATE_REJECTED")
    job_count = _schedule_stage49b6_jobs(connection, started, news_budget)
    detail = _launch_event_detail(started, expires, revision, job_count)
    connection.execute(
        "INSERT INTO events (at, kind, detail) VALUES (?, 'launched', ?)",
        (started, json.dumps(detail, sort_keys=True, separators=(",", ":"))),
    )
    confirmed = _require_launched_book(_load_book(connection), duration_seconds, news_budget, campaign_id)
    if confirmed["started_at"] != started or confirmed["expires_at"] != expires or confirmed["revision"] != revision:
        raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
    return {"wrote": True, "reconciled": False, **confirmed}


def _write_new_ledger(path: Path, record: dict[str, Any]) -> None:
    if path.exists() or _is_reparse_point(path):
        raise RuntimeError("AUTHORIZATION_LEDGER_EXISTS")
    payload = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError("AUTHORIZATION_LEDGER_EXISTS") from exc
    try:
        os.write(descriptor, payload)
        os.fsync(descriptor)
    except Exception:
        os.close(descriptor)
        try:
            path.unlink()
        except OSError:
            pass
        raise
    else:
        os.close(descriptor)


def _load_stage49b6_ledger(
    path: Path,
    *,
    manifest_hash: str,
    identity: tuple[int, int],
    scope: str,
    database_label: str,
) -> dict[str, Any]:
    if _is_reparse_point(path):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    if not path.exists():
        raise RuntimeError("AUTHORIZATION_LEDGER_MISSING")
    if not path.is_file():
        raise RuntimeError("LEDGER_PATH_REJECTED")
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID") from exc
    if not isinstance(loaded, dict) or set(loaded) != _STAGE49B6_LEDGER_KEYS:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("campaign_id") != STAGE49B6_CAMPAIGN_ID or loaded.get("mode") != "PAPER_ONLY":
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("manifest_sha256") != manifest_hash:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if loaded.get("activated") is not False or loaded.get("orders_enabled") is not False or loaded.get("wallet_connected") is not False:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("worker_started") is not False or loaded.get("provider_requests_sent") != 0:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("state") not in {"AUTHORIZED_NOT_LAUNCHED", "LAUNCHED"}:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("database") != database_label or loaded.get("database_scope") != scope:
        raise RuntimeError("DATABASE_NOT_AUTHORIZED")
    if _identity_pair(loaded) != identity:
        raise RuntimeError("DATABASE_NOT_AUTHORIZED")
    if loaded["state"] == "AUTHORIZED_NOT_LAUNCHED":
        if loaded.get("launched_at") is not None or loaded.get("expires_at") is not None or loaded.get("revision") is not None:
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    elif not all(isinstance(loaded.get(key), str) and loaded.get(key) for key in ("launched_at", "expires_at", "revision")):
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    return loaded


def _publish_stage49b6_launch(
    path: Path,
    facts: dict[str, Any],
    *,
    manifest_hash: str,
    identity: tuple[int, int],
    scope: str,
    database_label: str,
) -> dict[str, Any]:
    current = _load_stage49b6_ledger(
        path,
        manifest_hash=manifest_hash,
        identity=identity,
        scope=scope,
        database_label=database_label,
    )
    if current["state"] == "LAUNCHED":
        if (current["launched_at"], current["expires_at"], current["revision"]) != (
            facts["started_at"],
            facts["expires_at"],
            facts["revision"],
        ):
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
        return current
    if current["state"] != "AUTHORIZED_NOT_LAUNCHED":
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    updated = dict(current)
    updated["state"] = "LAUNCHED"
    updated["launched_at"] = facts["started_at"]
    updated["expires_at"] = facts["expires_at"]
    updated["revision"] = facts["revision"]
    updated["worker_started"] = False
    updated["provider_requests_sent"] = 0
    updated["activated"] = False
    updated["orders_enabled"] = False
    updated["wallet_connected"] = False
    temporary = path.with_name(path.name + ".tmp")
    if _is_reparse_point(temporary):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    if temporary.exists():
        temporary.unlink()
    payload = (json.dumps(updated, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID") from exc
    try:
        os.write(descriptor, payload)
        os.fsync(descriptor)
    except Exception:
        os.close(descriptor)
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    os.close(descriptor)
    os.replace(temporary, path)
    return updated


def _bind_stage49b6_paths(
    database: Path,
    ledger_path: Path,
    *,
    isolated_test_database: bool,
) -> tuple[Path, Path, str, str]:
    database = _absolute_without_following(database)
    ledger_path = _absolute_without_following(ledger_path)
    scope = classify_stage49b6_database(database, isolated_test_database=isolated_test_database)
    ledger_scope = _classify_stage49b6_ledger(ledger_path, isolated_test_database=isolated_test_database)
    if (scope == "new") != (ledger_scope == "canonical"):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    _require_stage49b6_database_file(database)
    return database, ledger_path, scope, _database_label(database, scope)


def authorize_stage49b6(
    *,
    phrase: str,
    manifest_hash: str,
    campaign_id: str,
    database: Path,
    ledger_path: Path,
    now: datetime | None = None,
    isolated_test_database: bool = False,
) -> dict[str, Any]:
    """Authorize one prepared Stage 49B.6 book. This does not launch, tick, or send."""

    _stage49b6_manifest_or_reject(phrase, manifest_hash, campaign_id)
    database, ledger_path, scope, label = _bind_stage49b6_paths(
        database,
        ledger_path,
        isolated_test_database=isolated_test_database,
    )
    _source_revision()
    pinned = _PinnedDatabase(database)
    try:
        connection = _connect_existing(database, write=False)
        try:
            book = _load_book(connection)
        finally:
            connection.close()
        _reject_worker_lock(book, _clock(now))
        _require_prepared_book(book)
        pinned.confirm()
        record = {
            "activated": False,
            "authorized_at": _now_text(_clock(now)),
            "campaign_id": STAGE49B6_CAMPAIGN_ID,
            "database": label,
            "database_identity": _identity_record(pinned.identity),
            "database_scope": scope,
            "expires_at": None,
            "launched_at": None,
            "manifest_sha256": manifest_hash,
            "mode": "PAPER_ONLY",
            "orders_enabled": False,
            "provider_requests_sent": 0,
            "revision": None,
            "state": "AUTHORIZED_NOT_LAUNCHED",
            "wallet_connected": False,
            "worker_started": False,
        }
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        _write_new_ledger(ledger_path, record)
        pinned.confirm()
    finally:
        pinned.close()
    return record


def _launch_status(manifest_hash: str, scope: str, facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "campaign_id": STAGE49B6_CAMPAIGN_ID,
        "manifest_sha256": manifest_hash,
        "state": "RUNNING",
        "ledger_state": "LAUNCHED",
        "mode": "PAPER_ONLY",
        "authorized": True,
        "launched": True,
        "reconciled": facts["reconciled"],
        "paper_launched": True,
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "worker_started": False,
        "provider_requests_sent": 0,
        "ticks": 0,
        "started_at": facts["started_at"],
        "expires_at": facts["expires_at"],
        "revision": facts["revision"],
        "jobs_scheduled": 0 if facts["reconciled"] else facts["jobs"],
        "database_scope": scope,
    }


def launch_stage49b6_prepared(
    *,
    phrase: str,
    manifest_hash: str,
    campaign_id: str,
    database: Path,
    ledger_path: Path,
    confirm_launch: bool,
    now: datetime | None = None,
    isolated_test_database: bool = False,
) -> dict[str, Any]:
    """Transition one authorized prepared book to RUNNING. This does not tick or send."""

    if confirm_launch is not True:
        raise RuntimeError("LAUNCH_NOT_CONFIRMED")
    manifest = _stage49b6_manifest_or_reject(phrase, manifest_hash, campaign_id)
    database, ledger_path, scope, label = _bind_stage49b6_paths(
        database,
        ledger_path,
        isolated_test_database=isolated_test_database,
    )
    clock = _clock(now)
    duration = int(manifest["duration_seconds"])
    news_budget = int(manifest["budgets"]["news_rss"])
    revision = _source_revision()
    pinned = _PinnedDatabase(database)
    try:
        record = _load_stage49b6_ledger(
            ledger_path,
            manifest_hash=manifest_hash,
            identity=pinned.identity,
            scope=scope,
            database_label=label,
        )
        preview = _connect_existing(database, write=False)
        try:
            book = _load_book(preview)
        finally:
            preview.close()
        if record["state"] == "LAUNCHED":
            campaign = book["campaign"]
            if campaign.get("campaign_id") != STAGE49B6_CAMPAIGN_ID or campaign.get("mode") != "PAPER_ONLY":
                raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
            if any(int(campaign.get(flag) or 0) != 0 for flag in ("orders_enabled", "wallet_connected", "activated")):
                raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
            if campaign.get("state") not in {"RUNNING", "EXPIRED", "STOPPED"}:
                raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
            raise RuntimeError("CAMPAIGN_ALREADY_LAUNCHED")
        if record["state"] != "AUTHORIZED_NOT_LAUNCHED":
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
        if book["campaign"].get("state") not in {"PREPARED", "RUNNING"}:
            raise RuntimeError("DATABASE_STATE_REJECTED")
        writer = _connect_existing(database, write=True)
        try:
            try:
                writer.execute("BEGIN IMMEDIATE")
                facts = _stage49b6_transition(writer, clock, revision, duration, news_budget)
                if facts["wrote"]:
                    writer.execute("COMMIT")
                else:
                    writer.execute("ROLLBACK")
            except sqlite3.OperationalError as exc:
                _rollback(writer)
                if "locked" in str(exc).casefold():
                    raise RuntimeError("WORKER_LOCK_HELD") from exc
                raise
            except Exception:
                _rollback(writer)
                raise
        finally:
            writer.close()
        pinned.confirm()
        _publish_stage49b6_launch(
            ledger_path,
            facts,
            manifest_hash=manifest_hash,
            identity=pinned.identity,
            scope=scope,
            database_label=label,
        )
        pinned.confirm()
    finally:
        pinned.close()
    return _launch_status(manifest_hash, scope, facts)


def _launched_deadline(campaign: dict[str, Any]) -> datetime:
    """Return the deadline written at launch. The preparation sentinel is not a deadline."""

    try:
        started = _parse_time(str(campaign.get("started_at")))
        expires = _parse_time(str(campaign.get("expires_at")))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED") from exc
    if started == expires:
        raise RuntimeError("CAMPAIGN_NOT_RUNNING")
    if expires - started != timedelta(seconds=7200) or expires <= started:
        raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED")
    return expires


def _require_worker_campaign(book: dict[str, Any], campaign_id: str = STAGE49B6_CAMPAIGN_ID) -> datetime:
    """Accept only the launched paper book for the requested campaign. This does not tick."""

    campaign = book["campaign"]
    state = campaign.get("state")
    if state == "PREPARED":
        raise RuntimeError("DATABASE_STATE_REJECTED")
    if state == "EXPIRED":
        raise RuntimeError("CAMPAIGN_EXPIRED")
    if state != "RUNNING":
        raise RuntimeError("CAMPAIGN_NOT_RUNNING")
    if campaign.get("campaign_id") != campaign_id or campaign.get("mode") != "PAPER_ONLY":
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    if campaign.get("provider_mode") != "genuine":
        raise RuntimeError("DATABASE_STATE_REJECTED")
    if any(int(campaign.get(flag) or 0) != 0 for flag in ("orders_enabled", "wallet_connected", "activated")):
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    if int(campaign.get("emergency_stop") or 0) != 0:
        raise RuntimeError("CAMPAIGN_NOT_RUNNING")
    return _launched_deadline(campaign)


def _worker_snapshot(runner: ProspectiveRunner) -> dict[str, Any]:
    status = runner.status()
    row = runner.connection.execute(
        "SELECT state, expires_at, started_at, orders_enabled, wallet_connected, activated, emergency_stop, stop_reason FROM campaign WHERE id = 1"
    ).fetchone()
    calls = int(runner.connection.execute("SELECT COUNT(*) FROM provider_calls").fetchone()[0])
    return {
        "mode": "PAPER_ONLY",
        "state": None if row is None else row["state"],
        "stop_reason": None if row is None else row["stop_reason"],
        "started_at": None if row is None else row["started_at"],
        "expires_at": None if row is None else row["expires_at"],
        "emergency_stop": bool(row["emergency_stop"]) if row is not None else False,
        "orders_enabled": bool(row["orders_enabled"]) if row is not None else False,
        "wallet_connected": bool(row["wallet_connected"]) if row is not None else False,
        "activated": bool(row["activated"]) if row is not None else False,
        "virtual_cash": status["virtual_cash"],
        "open_positions": status["open_positions"],
        "orders": status["orders"],
        "budgets": status["budgets"],
        "provider_calls": calls,
        "worker_running": runner.epoch is not None,
    }


def run_stage49b6_worker(
    *,
    campaign_id: str,
    manifest_hash: str,
    database: Path,
    ledger_path: Path,
    isolated_test_database: bool = False,
    transport: Any = None,
    clock: Any = None,
    sleeper: Any = None,
    shutdown_requested: Any = None,
    echo: Any = None,
) -> dict[str, Any]:
    """Run the launched paper campaign until its persisted deadline, stop, or shutdown.

    The 7,200-second clock is the ``expires_at`` launch wrote. This does not load ``.env``,
    does not accept an API key, and sends no transactions. Helius reads use ``HELIUS_API_KEY``
    from the process environment and fail closed when it is absent.
    """

    manifest = _stage49b6_manifest_or_reject(STAGE49B6_PHRASE, manifest_hash, campaign_id)
    database, ledger_path, scope, label = _bind_stage49b6_paths(
        database,
        ledger_path,
        isolated_test_database=isolated_test_database,
    )
    revision = _source_revision()
    if int(manifest["duration_seconds"]) != 7200:
        raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED")
    clock_fn = clock or (lambda: datetime.now(timezone.utc))
    sleep_fn = sleeper or time.sleep
    stop_fn = shutdown_requested or (lambda: False)
    provider_transport = default_campaign_transport if transport is None else transport
    pinned = _PinnedDatabase(database)
    runner: ProspectiveRunner | None = None
    outcome = "stopped"
    ticks = 0
    try:
        record = _load_stage49b6_ledger(
            ledger_path,
            manifest_hash=manifest_hash,
            identity=pinned.identity,
            scope=scope,
            database_label=label,
        )
        if record.get("state") != "LAUNCHED":
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
        if record.get("revision") != revision:
            raise RuntimeError("REVISION_UNVERIFIED")
        preview = _connect_existing(database, write=False)
        try:
            book = _load_book(preview)
        finally:
            preview.close()
        expires = _require_worker_campaign(book)
        started_at = str(book["campaign"]["started_at"])
        expires_at = str(book["campaign"]["expires_at"])
        runner = ProspectiveRunner(database, GenuineCampaignProvider(provider_transport))
        try:
            while True:
                if stop_fn():
                    outcome = "shutdown"
                    break
                current = _clock(clock_fn())
                row = runner.connection.execute(
                    "SELECT state, emergency_stop, started_at, expires_at FROM campaign WHERE id = 1"
                ).fetchone()
                if row["started_at"] != started_at or row["expires_at"] != expires_at:
                    raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED")
                if int(row["emergency_stop"]) != 0:
                    outcome = "emergency_stop"
                    break
                if row["state"] == "EXPIRED":
                    outcome = "expired"
                    break
                if row["state"] != "RUNNING":
                    outcome = "stopped"
                    break
                try:
                    runner.tick(current)
                except KeyboardInterrupt:
                    outcome = "shutdown"
                    break
                except RuntimeError as exc:
                    if str(exc) == "WORKER_LOCK_HELD":
                        raise
                    raise
                ticks += 1
                snapshot = _worker_snapshot(runner)
                if echo is not None:
                    echo({"paper_only": True, "ticks": ticks, **snapshot, "worker_running": True})
                if snapshot["expires_at"] != expires_at or snapshot["started_at"] != started_at:
                    raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED")
                if snapshot["emergency_stop"]:
                    outcome = "emergency_stop"
                    break
                if snapshot["state"] == "EXPIRED":
                    outcome = "expired"
                    break
                if snapshot["state"] != "RUNNING":
                    outcome = "stopped"
                    break
                if current >= expires:
                    outcome = "expired"
                    break
                pause = min(12.0, max((expires - current).total_seconds(), 0.0))
                try:
                    sleep_fn(pause)
                except KeyboardInterrupt:
                    outcome = "shutdown"
                    break
        except KeyboardInterrupt:
            outcome = "shutdown"
        snapshot = _worker_snapshot(runner)
    finally:
        if runner is not None:
            try:
                if runner.epoch is not None:
                    runner.release()
            finally:
                runner.close()
        pinned.close()
    snapshot["worker_running"] = False
    return {
        "campaign_id": STAGE49B6_CAMPAIGN_ID,
        "manifest_sha256": manifest_hash,
        "revision": revision,
        "mode": "PAPER_ONLY",
        "paper_only": True,
        "outcome": outcome,
        "ticks": ticks,
        "orders_enabled": snapshot["orders_enabled"],
        "wallet_connected": snapshot["wallet_connected"],
        "activated": snapshot["activated"],
        "worker_running": False,
        "provider_requests_sent": snapshot["provider_calls"],
        "state": snapshot["state"],
        "stop_reason": snapshot["stop_reason"],
        "started_at": snapshot["started_at"],
        "expires_at": snapshot["expires_at"],
        "virtual_cash": snapshot["virtual_cash"],
        "open_positions": snapshot["open_positions"],
        "orders": snapshot["orders"],
        "budgets": snapshot["budgets"],
        "database_scope": scope,
    }


def _stage49b7_manifest_or_reject(phrase: str, manifest_hash: str, campaign_id: str) -> dict[str, Any]:
    """Accept only the Stage 49B.7 phrase, campaign, and manifest. This opens nothing."""

    if phrase != STAGE49B7_PHRASE:
        raise RuntimeError("PILOT_NOT_AUTHORIZED")
    if campaign_id != STAGE49B7_CAMPAIGN_ID:
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    manifest = final_stage49b7_manifest()
    if manifest_hash != manifest["manifest_sha256"] or manifest.get("mode") != "PAPER_ONLY":
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if manifest.get("campaign_id") != STAGE49B7_CAMPAIGN_ID:
        raise RuntimeError("CAMPAIGN_IDENTITY_REJECTED")
    if manifest.get("activated") is not False or manifest.get("orders_enabled") is not False or manifest.get("wallet_connected") is not False:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    if manifest.get("zero_trades_is_success") is not True or manifest.get("starting_virtual_usd") != "100":
        raise RuntimeError("BUDGET_MISMATCH")
    if manifest.get("budgets") != {"gecko": 258, "solana_rpc": 60, "news_rss": 4, "social": 0, "combined": 322}:
        raise RuntimeError("BUDGET_MISMATCH")
    if int(manifest.get("duration_seconds") or 0) != 7200:
        raise RuntimeError("BUDGET_MISMATCH")
    if int(manifest.get("retained_limits", {}).get("qualification_score_minimum") or 0) != 40:
        raise RuntimeError("BUDGET_MISMATCH")
    if int(manifest.get("retained_limits", {}).get("qualification_packages") or 0) != 3:
        raise RuntimeError("BUDGET_MISMATCH")
    if int(manifest.get("retained_limits", {}).get("max_provider_response_bytes") or 0) != MAX_PROVIDER_RESPONSE_BYTES:
        raise RuntimeError("BUDGET_MISMATCH")
    if str(manifest.get("solana_rpc_endpoint") or "") != HELIUS_RPC_ORIGIN:
        raise RuntimeError("UNKNOWN_RPC_ENDPOINT")
    return manifest


def _bind_stage49b7_paths(
    database: Path,
    ledger_path: Path,
    *,
    isolated_test_database: bool,
) -> tuple[Path, Path, str, str]:
    database = _absolute_without_following(database)
    ledger_path = _absolute_without_following(ledger_path)
    scope = classify_stage49b7_database(database, isolated_test_database=isolated_test_database)
    ledger_scope = _classify_stage49b7_ledger(ledger_path, isolated_test_database=isolated_test_database)
    if (scope == "new") != (ledger_scope == "canonical"):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    _require_stage49b6_database_file(database)
    return database, ledger_path, scope, _stage49b7_database_label(database, scope)


def _load_stage49b7_ledger(
    path: Path,
    *,
    manifest_hash: str,
    identity: tuple[int, int],
    scope: str,
    database_label: str,
) -> dict[str, Any]:
    if _is_reparse_point(path):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    if not path.exists():
        raise RuntimeError("AUTHORIZATION_LEDGER_MISSING")
    if not path.is_file():
        raise RuntimeError("LEDGER_PATH_REJECTED")
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID") from exc
    if not isinstance(loaded, dict) or set(loaded) != _STAGE49B6_LEDGER_KEYS:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("campaign_id") != STAGE49B7_CAMPAIGN_ID or loaded.get("mode") != "PAPER_ONLY":
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("manifest_sha256") != manifest_hash:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if loaded.get("activated") is not False or loaded.get("orders_enabled") is not False or loaded.get("wallet_connected") is not False:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("worker_started") is not False or loaded.get("provider_requests_sent") != 0:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("state") not in {"PREPARED", "AUTHORIZED_NOT_LAUNCHED", "LAUNCHED"}:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if loaded.get("database") != database_label or loaded.get("database_scope") != scope:
        raise RuntimeError("DATABASE_NOT_AUTHORIZED")
    if _identity_pair(loaded) != identity:
        raise RuntimeError("DATABASE_NOT_AUTHORIZED")
    if loaded["state"] == "PREPARED":
        if any(loaded.get(key) is not None for key in ("authorized_at", "launched_at", "expires_at", "revision")):
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    elif loaded["state"] == "AUTHORIZED_NOT_LAUNCHED":
        if not isinstance(loaded.get("authorized_at"), str) or not loaded.get("authorized_at"):
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
        if loaded.get("launched_at") is not None or loaded.get("expires_at") is not None or loaded.get("revision") is not None:
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    elif not all(isinstance(loaded.get(key), str) and loaded.get(key) for key in ("authorized_at", "launched_at", "expires_at", "revision")):
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    return loaded


def _replace_stage49b7_ledger(path: Path, record: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    if _is_reparse_point(path) or _is_reparse_point(temporary):
        raise RuntimeError("LEDGER_PATH_REJECTED")
    if temporary.exists():
        temporary.unlink()
    payload = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID") from exc
    try:
        os.write(descriptor, payload)
        os.fsync(descriptor)
    except Exception:
        os.close(descriptor)
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    os.close(descriptor)
    os.replace(temporary, path)


def authorize_stage49b7(
    *,
    phrase: str,
    manifest_hash: str,
    campaign_id: str,
    database: Path,
    ledger_path: Path,
    now: datetime | None = None,
    isolated_test_database: bool = False,
) -> dict[str, Any]:
    """Authorize one prepared Stage 49B.7 book. This does not launch, tick, or send."""

    _stage49b7_manifest_or_reject(phrase, manifest_hash, campaign_id)
    database, ledger_path, scope, label = _bind_stage49b7_paths(
        database,
        ledger_path,
        isolated_test_database=isolated_test_database,
    )
    _source_revision()
    pinned = _PinnedDatabase(database)
    try:
        connection = _connect_existing(database, write=False)
        try:
            book = _load_book(connection)
        finally:
            connection.close()
        _reject_worker_lock(book, _clock(now))
        _require_prepared_book(book, STAGE49B7_CAMPAIGN_ID)
        pinned.confirm()
        current = _load_stage49b7_ledger(
            ledger_path,
            manifest_hash=manifest_hash,
            identity=pinned.identity,
            scope=scope,
            database_label=label,
        )
        if current["state"] == "AUTHORIZED_NOT_LAUNCHED":
            return current
        if current["state"] != "PREPARED":
            raise RuntimeError("AUTHORIZATION_LEDGER_EXISTS")
        record = {
            "activated": False,
            "authorized_at": _now_text(_clock(now)),
            "campaign_id": STAGE49B7_CAMPAIGN_ID,
            "database": label,
            "database_identity": _identity_record(pinned.identity),
            "database_scope": scope,
            "expires_at": None,
            "launched_at": None,
            "manifest_sha256": manifest_hash,
            "mode": "PAPER_ONLY",
            "orders_enabled": False,
            "provider_requests_sent": 0,
            "revision": None,
            "state": "AUTHORIZED_NOT_LAUNCHED",
            "wallet_connected": False,
            "worker_started": False,
        }
        _replace_stage49b7_ledger(ledger_path, record)
        pinned.confirm()
    finally:
        pinned.close()
    return record


def _publish_stage49b7_launch(
    path: Path,
    facts: dict[str, Any],
    *,
    manifest_hash: str,
    identity: tuple[int, int],
    scope: str,
    database_label: str,
) -> dict[str, Any]:
    current = _load_stage49b7_ledger(
        path,
        manifest_hash=manifest_hash,
        identity=identity,
        scope=scope,
        database_label=database_label,
    )
    if current["state"] == "LAUNCHED":
        if (current["launched_at"], current["expires_at"], current["revision"]) != (
            facts["started_at"],
            facts["expires_at"],
            facts["revision"],
        ):
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
        return current
    if current["state"] != "AUTHORIZED_NOT_LAUNCHED":
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    updated = dict(current)
    updated["state"] = "LAUNCHED"
    updated["launched_at"] = facts["started_at"]
    updated["expires_at"] = facts["expires_at"]
    updated["revision"] = facts["revision"]
    updated["worker_started"] = False
    updated["provider_requests_sent"] = 0
    updated["activated"] = False
    updated["orders_enabled"] = False
    updated["wallet_connected"] = False
    _replace_stage49b7_ledger(path, updated)
    return updated


def launch_stage49b7_prepared(
    *,
    phrase: str,
    manifest_hash: str,
    campaign_id: str,
    database: Path,
    ledger_path: Path,
    confirm_launch: bool,
    now: datetime | None = None,
    isolated_test_database: bool = False,
) -> dict[str, Any]:
    """Transition one authorized Stage 49B.7 book to RUNNING. This does not tick or send."""

    if confirm_launch is not True:
        raise RuntimeError("LAUNCH_NOT_CONFIRMED")
    manifest = _stage49b7_manifest_or_reject(phrase, manifest_hash, campaign_id)
    database, ledger_path, scope, label = _bind_stage49b7_paths(
        database,
        ledger_path,
        isolated_test_database=isolated_test_database,
    )
    clock = _clock(now)
    duration = int(manifest["duration_seconds"])
    news_budget = int(manifest["budgets"]["news_rss"])
    revision = _source_revision()
    pinned = _PinnedDatabase(database)
    try:
        record = _load_stage49b7_ledger(
            ledger_path,
            manifest_hash=manifest_hash,
            identity=pinned.identity,
            scope=scope,
            database_label=label,
        )
        preview = _connect_existing(database, write=False)
        try:
            book = _load_book(preview)
        finally:
            preview.close()
        if record["state"] == "LAUNCHED":
            campaign = book["campaign"]
            if campaign.get("campaign_id") != STAGE49B7_CAMPAIGN_ID or campaign.get("mode") != "PAPER_ONLY":
                raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
            if any(int(campaign.get(flag) or 0) != 0 for flag in ("orders_enabled", "wallet_connected", "activated")):
                raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
            if campaign.get("state") not in {"RUNNING", "EXPIRED", "STOPPED"}:
                raise RuntimeError("LAUNCH_RECONCILIATION_REJECTED")
            raise RuntimeError("CAMPAIGN_ALREADY_LAUNCHED")
        if record["state"] != "AUTHORIZED_NOT_LAUNCHED":
            raise RuntimeError("PILOT_NOT_AUTHORIZED")
        if book["campaign"].get("state") not in {"PREPARED", "RUNNING"}:
            raise RuntimeError("DATABASE_STATE_REJECTED")
        writer = _connect_existing(database, write=True)
        try:
            try:
                writer.execute("BEGIN IMMEDIATE")
                facts = _stage49b6_transition(
                    writer,
                    clock,
                    revision,
                    duration,
                    news_budget,
                    STAGE49B7_CAMPAIGN_ID,
                )
                if facts["wrote"]:
                    writer.execute("COMMIT")
                else:
                    writer.execute("ROLLBACK")
            except sqlite3.OperationalError as exc:
                _rollback(writer)
                if "locked" in str(exc).casefold():
                    raise RuntimeError("WORKER_LOCK_HELD") from exc
                raise
            except Exception:
                _rollback(writer)
                raise
        finally:
            writer.close()
        pinned.confirm()
        _publish_stage49b7_launch(
            ledger_path,
            facts,
            manifest_hash=manifest_hash,
            identity=pinned.identity,
            scope=scope,
            database_label=label,
        )
        pinned.confirm()
    finally:
        pinned.close()
    return {
        "campaign_id": STAGE49B7_CAMPAIGN_ID,
        "manifest_sha256": manifest_hash,
        "state": "RUNNING",
        "ledger_state": "LAUNCHED",
        "mode": "PAPER_ONLY",
        "authorized": True,
        "launched": True,
        "reconciled": facts["reconciled"],
        "paper_launched": True,
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "worker_started": False,
        "provider_requests_sent": 0,
        "ticks": 0,
        "started_at": facts["started_at"],
        "expires_at": facts["expires_at"],
        "revision": facts["revision"],
        "jobs_scheduled": 0 if facts["reconciled"] else facts["jobs"],
        "database_scope": scope,
    }


def run_stage49b7_worker(
    *,
    campaign_id: str,
    manifest_hash: str,
    database: Path,
    ledger_path: Path,
    isolated_test_database: bool = False,
    transport: Any = None,
    clock: Any = None,
    sleeper: Any = None,
    shutdown_requested: Any = None,
    echo: Any = None,
) -> dict[str, Any]:
    """Run the launched Stage 49B.7 paper campaign until deadline, stop, or shutdown."""

    manifest = _stage49b7_manifest_or_reject(STAGE49B7_PHRASE, manifest_hash, campaign_id)
    database, ledger_path, scope, label = _bind_stage49b7_paths(
        database,
        ledger_path,
        isolated_test_database=isolated_test_database,
    )
    revision = _source_revision()
    if int(manifest["duration_seconds"]) != 7200:
        raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED")
    clock_fn = clock or (lambda: datetime.now(timezone.utc))
    sleep_fn = sleeper or time.sleep
    stop_fn = shutdown_requested or (lambda: False)
    provider_transport = default_campaign_transport if transport is None else transport
    pinned = _PinnedDatabase(database)
    runner: ProspectiveRunner | None = None
    outcome = "stopped"
    ticks = 0
    try:
        record = _load_stage49b7_ledger(
            ledger_path,
            manifest_hash=manifest_hash,
            identity=pinned.identity,
            scope=scope,
            database_label=label,
        )
        if record.get("state") != "LAUNCHED":
            raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
        if record.get("revision") != revision:
            raise RuntimeError("REVISION_UNVERIFIED")
        preview = _connect_existing(database, write=False)
        try:
            book = _load_book(preview)
        finally:
            preview.close()
        expires = _require_worker_campaign(book, STAGE49B7_CAMPAIGN_ID)
        started_at = str(book["campaign"]["started_at"])
        expires_at = str(book["campaign"]["expires_at"])
        runner = ProspectiveRunner(database, GenuineCampaignProvider(provider_transport))
        try:
            while True:
                if stop_fn():
                    outcome = "shutdown"
                    break
                current = _clock(clock_fn())
                row = runner.connection.execute(
                    "SELECT state, emergency_stop, started_at, expires_at FROM campaign WHERE id = 1"
                ).fetchone()
                if row["started_at"] != started_at or row["expires_at"] != expires_at:
                    raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED")
                if int(row["emergency_stop"]) != 0:
                    outcome = "emergency_stop"
                    break
                if row["state"] == "EXPIRED":
                    outcome = "expired"
                    break
                if row["state"] != "RUNNING":
                    outcome = "stopped"
                    break
                try:
                    runner.tick(current)
                except KeyboardInterrupt:
                    outcome = "shutdown"
                    break
                except RuntimeError as exc:
                    if str(exc) == "WORKER_LOCK_HELD":
                        raise
                    raise
                ticks += 1
                snapshot = _worker_snapshot(runner)
                if echo is not None:
                    echo({"paper_only": True, "ticks": ticks, **snapshot, "worker_running": True})
                if snapshot["expires_at"] != expires_at or snapshot["started_at"] != started_at:
                    raise RuntimeError("CAMPAIGN_DEADLINE_CHANGED")
                if snapshot["emergency_stop"]:
                    outcome = "emergency_stop"
                    break
                if snapshot["state"] == "EXPIRED":
                    outcome = "expired"
                    break
                if snapshot["state"] != "RUNNING":
                    outcome = "stopped"
                    break
                if current >= expires:
                    outcome = "expired"
                    break
                pause = min(12.0, max((expires - current).total_seconds(), 0.0))
                try:
                    sleep_fn(pause)
                except KeyboardInterrupt:
                    outcome = "shutdown"
                    break
        except KeyboardInterrupt:
            outcome = "shutdown"
        snapshot = _worker_snapshot(runner)
    finally:
        if runner is not None:
            try:
                if runner.epoch is not None:
                    runner.release()
            finally:
                runner.close()
        pinned.close()
    snapshot["worker_running"] = False
    return {
        "campaign_id": STAGE49B7_CAMPAIGN_ID,
        "manifest_sha256": manifest_hash,
        "revision": revision,
        "mode": "PAPER_ONLY",
        "paper_only": True,
        "outcome": outcome,
        "ticks": ticks,
        "orders_enabled": snapshot["orders_enabled"],
        "wallet_connected": snapshot["wallet_connected"],
        "activated": snapshot["activated"],
        "worker_running": False,
        "provider_requests_sent": snapshot["provider_calls"],
        "state": snapshot["state"],
        "stop_reason": snapshot["stop_reason"],
        "started_at": snapshot["started_at"],
        "expires_at": snapshot["expires_at"],
        "virtual_cash": snapshot["virtual_cash"],
        "open_positions": snapshot["open_positions"],
        "orders": snapshot["orders"],
        "budgets": snapshot["budgets"],
        "database_scope": scope,
    }


def evidence_preservation() -> dict[str, Any]:
    """Read the consumed evidence ledger. This does not reset or reauthorize it."""

    path = evidence_ledger_path()
    if not path.is_file():
        return {"present": False, "reset": False}
    ledger = json.loads(path.read_text(encoding="utf-8"))
    campaigns = ledger.get("campaigns") if isinstance(ledger.get("campaigns"), dict) else {}
    summary = {}
    for campaign_id, row in campaigns.items():
        if not isinstance(row, dict):
            continue
        summary[campaign_id] = {
            "manifest_sha256": row.get("manifest_sha256"),
            "consumed": row.get("consumed"),
            "maximum": row.get("maximum"),
            "reserved": row.get("reserved"),
            "states": [item.get("state") for item in row.get("requests") or []],
        }
    return {"present": True, "reset": False, "reauthorized": False, "campaigns": summary}


def preflight_stage49b(manifest_hash: str | None = None, campaign: str | None = None) -> dict[str, Any]:
    stage49b7 = final_stage49b7_manifest()
    stage49b6 = final_stage49b6_manifest()
    stage49b4 = final_stage49b4_manifest()
    stage49b3 = final_stage49b3_manifest()
    stage49b2h = final_stage49b2h_manifest()
    stage49b2 = final_stage49b2_manifest()
    stage49b1 = final_stage49b1_manifest()
    stage49b = final_stage49b_manifest()
    if campaign == "stage49b7" or manifest_hash == stage49b7["manifest_sha256"]:
        manifest = stage49b7
    elif campaign == "stage49b6" or manifest_hash == stage49b6["manifest_sha256"]:
        manifest = stage49b6
    elif campaign == "stage49b4" or manifest_hash == stage49b4["manifest_sha256"]:
        manifest = stage49b4
    elif campaign == "stage49b3" or manifest_hash == stage49b3["manifest_sha256"]:
        manifest = stage49b3
    elif campaign == "stage49b2h" or manifest_hash == stage49b2h["manifest_sha256"]:
        manifest = stage49b2h
    elif campaign == "stage49b2" or manifest_hash == stage49b2["manifest_sha256"]:
        manifest = stage49b2
    elif campaign == "stage49b1" or manifest_hash == stage49b1["manifest_sha256"]:
        manifest = stage49b1
    elif campaign in {None, "", "stage49b"} or manifest_hash == stage49b["manifest_sha256"]:
        manifest = stage49b
    else:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if manifest_hash is not None and manifest_hash != manifest["manifest_sha256"]:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    return {
        "campaign_id": manifest.get("campaign_id"),
        "manifest_sha256": manifest["manifest_sha256"],
        "activated": False,
        "mode": manifest["mode"],
        "orders_enabled": False,
        "wallet_connected": False,
        "budgets": manifest["budgets"],
        "deadline_seconds": manifest["duration_seconds"],
        "database": manifest.get("database"),
        "ledger": manifest.get("ledger"),
        "gecko_pacing": manifest.get("gecko_pacing"),
        "request_allocation": manifest.get("request_allocation"),
        "permitted_gecko_endpoints": manifest.get("permitted_gecko_endpoints"),
        "provider_requests_sent": 0,
        "genuine_launch": False,
        "evidence": evidence_preservation(),
        "published_provider_limits": published_provider_limits(),
        "gecko_cache_seconds": 60,
        "minimum_provider_spacing_seconds": 12,
    }


def authorization_ledger_path() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage49_offline" / "stage49b_authorization.json"


def authorize_stage49b(
    phrase: str,
    ledger_path: Path,
    manifest_hash: str,
    *,
    deadline: str | None = None,
    database: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Record authorization only. This does not launch and does not send."""

    stage49b = final_stage49b_manifest()
    stage49b1 = final_stage49b1_manifest()
    stage49b2 = final_stage49b2_manifest()
    stage49b2h = final_stage49b2h_manifest()
    stage49b4 = final_stage49b4_manifest()
    stage49b3 = final_stage49b3_manifest()
    if phrase == STAGE49B4_PHRASE and manifest_hash == stage49b4["manifest_sha256"]:
        manifest = stage49b4
    elif phrase == STAGE49B3_PHRASE and manifest_hash == stage49b3["manifest_sha256"]:
        manifest = stage49b3
    elif phrase == STAGE49B2H_PHRASE and manifest_hash == stage49b2h["manifest_sha256"]:
        manifest = stage49b2h
    elif phrase == STAGE49B2_PHRASE and manifest_hash == stage49b2["manifest_sha256"]:
        manifest = stage49b2
    elif phrase == STAGE49B1_PHRASE and manifest_hash == stage49b1["manifest_sha256"]:
        manifest = stage49b1
    elif phrase == AUTHORIZATION_PHRASE and manifest_hash == stage49b["manifest_sha256"]:
        manifest = stage49b
    else:
        raise RuntimeError("PILOT_NOT_AUTHORIZED")
    if manifest["activated"] is not False or manifest["mode"] != "PAPER_ONLY":
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    clock = now or datetime.now(timezone.utc)
    if deadline is not None:
        try:
            deadline_at = datetime.fromisoformat(deadline)
        except ValueError as exc:
            raise RuntimeError("AUTHORIZATION_DEADLINE_INVALID") from exc
        if deadline_at.tzinfo is None:
            deadline_at = deadline_at.replace(tzinfo=timezone.utc)
        if clock >= deadline_at:
            raise RuntimeError("AUTHORIZATION_DEADLINE_INVALID")
    record = {
        "campaign_id": manifest["campaign_id"],
        "manifest_sha256": manifest_hash,
        "state": "AUTHORIZED_NOT_LAUNCHED",
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "mode": "PAPER_ONLY",
        "provider_requests_sent": 0,
        "deadline": deadline,
        "database": None if database is None else str(database),
        "authorized_at": clock.isoformat(),
    }
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def _protected(path: Path) -> None:
    if path.name in PROTECTED_DATABASES:
        raise RuntimeError("GENUINE_CAMPAIGN_NOT_ACTIVATED")


def launch_stage49b(
    *,
    phrase: str,
    manifest_hash: str,
    confirm_launch: bool,
    database: Path,
    responses: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    ticks: int = 5,
) -> dict[str, Any]:
    """Run an isolated mock campaign. The default prospective book cannot be selected."""

    if confirm_launch is not True or phrase != AUTHORIZATION_PHRASE:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    manifest = final_stage49b_manifest()
    if manifest_hash != manifest["manifest_sha256"] or manifest["mode"] != "PAPER_ONLY" or manifest["orders_enabled"] is not False:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    _protected(database)
    if not responses:
        raise RuntimeError("GENUINE_CAMPAIGN_NOT_ACTIVATED")
    clock = now or datetime(2026, 12, 1, tzinfo=timezone.utc)
    initialize_campaign(
        database,
        now=clock,
        provider_mode="mock",
        strategy="balanced",
        duration_seconds=int(manifest["duration_seconds"]),
        budgets={"gecko": 258, "solana_rpc": 29, "news_rss": 4},
        spacing_seconds=0,
    )
    runner = ProspectiveRunner(database, ScriptedProvider(responses))
    try:
        for _ in range(ticks):
            runner.tick(clock)
            clock += timedelta(seconds=300)
        status = runner.status()
    finally:
        runner.close()
    status["genuine_launch"] = False
    status["manifest_sha256"] = manifest_hash
    status["activated"] = False
    return status


def _runner(path: Path) -> ProspectiveRunner:
    _protected(path)
    if not path.is_file():
        raise RuntimeError("CAMPAIGN_NOT_STARTED")
    return ProspectiveRunner(path, ScriptedProvider([]))


def status_stage49b(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"status": "NOT_STARTED", "virtual_cash": "100", "open_positions": 0, "orders": 0, "database_created": False}
    return campaign_status(path)


def logs_stage49b(path: Path) -> list[dict[str, Any]]:
    runner = _runner(path)
    try:
        rows = runner.connection.execute("SELECT at, kind, detail FROM events ORDER BY id").fetchall()
        return [{"at": row["at"], "kind": row["kind"], "detail": row["detail"]} for row in rows]
    finally:
        runner.close()


def stop_stage49b(path: Path, now: datetime) -> dict[str, Any]:
    runner = _runner(path)
    try:
        runner.connection.execute(
            "UPDATE campaign SET state = 'STOPPED', stop_reason = 'OPERATOR_STOP', heartbeat = ? WHERE id = 1",
            (now.isoformat(),),
        )
        runner.connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, 'stop', ?)",
            (now.isoformat(), "operator stop"),
        )
        runner.connection.commit()
        return runner.status()
    finally:
        runner.close()


def emergency_stop_stage49b(path: Path, now: datetime) -> dict[str, Any]:
    runner = _runner(path)
    try:
        return runner.emergency_stop(now, "operator emergency stop")
    finally:
        runner.close()


def published_provider_limits() -> dict[str, Any]:
    """Documented public limits. This does not probe either provider."""

    from app.services.stage44_sti_foundation import provider_capability_matrix

    matrix = provider_capability_matrix()
    gecko = matrix["sources"]["geckoterminal_pool_trades"]["known_rate_limits"]
    rpc = matrix["sources"]["solana_rpc_signatures_and_transactions"]["known_rate_limits"]
    if not isinstance(gecko, dict) or not isinstance(rpc, dict):
        raise RuntimeError("PROVIDER_CONFIGURATION_INVALID")
    if gecko.get("configured_base") not in GECKO_MULTI or rpc.get("configured_endpoint") != SOLANA_RPC:
        raise RuntimeError("PROVIDER_CONFIGURATION_INVALID")
    if gecko.get("public_endpoint_cache_seconds") != 60 or gecko.get("live_probe") is not False or rpc.get("live_probe") is not False:
        raise RuntimeError("PROVIDER_CONFIGURATION_INVALID")
    return {"geckoterminal": gecko, "solana_rpc": rpc, "live_probe": False}


def default_campaign_transport(spec: dict[str, Any]) -> dict[str, Any]:
    """One read-only HTTP call for an authorized paper campaign. No retry and no transaction method."""

    if not campaign_request_permitted(spec):
        raise RuntimeError("REJECTED_ENDPOINT")
    import httpx

    timeout = httpx.Timeout(20.0, connect=5.0)
    try:
        if spec["method"] == "POST":
            payload = {"jsonrpc": "2.0", "id": 1, "method": spec["rpc_method"], "params": spec["params"]}
            response = httpx.post(campaign_rpc_post_url(spec), json=payload, timeout=timeout, follow_redirects=False)
        else:
            response = httpx.get(spec["endpoint"], timeout=timeout, follow_redirects=False, headers={"Accept": "application/json"})
    except httpx.TimeoutException as exc:
        return {"status": 0, "error_class": "TIMEOUT", "headers": {}, "body": {"error": type(exc).__name__}, "retried": False}
    except httpx.TransportError as exc:
        return {"status": 0, "error_class": "NETWORK", "headers": {}, "body": {"error": type(exc).__name__}, "retried": False}
    raw_bytes = response.content or b""
    if len(raw_bytes) > MAX_PROVIDER_RESPONSE_BYTES:
        return {
            "status": 0,
            "error_class": "RESPONSE_TOO_LARGE",
            "headers": {},
            "body": {"error": "RESPONSE_TOO_LARGE", "bytes": len(raw_bytes)},
            "retried": False,
        }
    raw = raw_bytes.decode(response.encoding or "utf-8", errors="replace")
    try:
        parsed: Any = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        if spec.get("method") == "POST" or spec.get("provider") == "gecko":
            return {
                "status": 0,
                "error_class": "MALFORMED_JSON",
                "headers": {},
                "body": {"error": "MALFORMED_JSON"},
                "retried": False,
            }
        parsed = {"text": raw}
    return {
        "status": response.status_code,
        "headers": dict(response.headers),
        "body": parsed if isinstance(parsed, dict) else {"value": parsed},
        "retried": False,
        "followed_redirect": False,
    }


def _load_authorization(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError("AUTHORIZATION_LEDGER_MISSING")
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    return loaded


def _production_database(path: Path) -> None:
    if path.name == "meme_hunter.db":
        raise RuntimeError("PRODUCTION_PORTFOLIO_PROTECTED")


def _reject_concurrent_worker(path: Path, now: datetime) -> None:
    if not path.is_file():
        return
    connection = sqlite3.connect(path)
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "worker_lock" not in tables:
            return
        row = connection.execute("SELECT token, heartbeat FROM worker_lock WHERE id = 1").fetchone()
        if row is None:
            return
        age = (now - datetime.fromisoformat(row[1])).total_seconds()
        if age < 30:
            raise RuntimeError("WORKER_LOCK_HELD")
    finally:
        connection.close()


def launch_operator_campaign(
    *,
    phrase: str,
    manifest_hash: str,
    confirm_launch: bool,
    database: Path,
    ledger_path: Path,
    now: datetime | None = None,
    ticks: int = 0,
    step_seconds: int = 300,
    transport: Any = None,
    disk_free: int | None = None,
    fault: str | None = None,
) -> dict[str, Any]:
    """Start the guarded paper campaign. Every failed gate stops before a provider call."""

    if confirm_launch is not True:
        raise RuntimeError("LAUNCH_NOT_CONFIRMED")
    if phrase not in {AUTHORIZATION_PHRASE, STAGE49B1_PHRASE, STAGE49B2_PHRASE, STAGE49B2H_PHRASE, STAGE49B3_PHRASE, STAGE49B4_PHRASE}:
        raise RuntimeError("PILOT_NOT_AUTHORIZED")
    if phrase == STAGE49B4_PHRASE:
        manifest = final_stage49b4_manifest()
    elif phrase == STAGE49B3_PHRASE:
        manifest = final_stage49b3_manifest()
    elif phrase == STAGE49B2H_PHRASE:
        manifest = final_stage49b2h_manifest()
    elif phrase == STAGE49B2_PHRASE:
        manifest = final_stage49b2_manifest()
    elif phrase == STAGE49B1_PHRASE:
        manifest = final_stage49b1_manifest()
    else:
        manifest = final_stage49b_manifest()
    if manifest_hash != manifest["manifest_sha256"] or manifest["mode"] != "PAPER_ONLY" or manifest["activated"] is not False:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if manifest["orders_enabled"] is not False or manifest["wallet_connected"] is not False:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    expected_budget = (
        {"gecko": 258, "solana_rpc": 60, "news_rss": 4, "social": 0, "combined": 322}
        if phrase in {STAGE49B2H_PHRASE, STAGE49B3_PHRASE, STAGE49B4_PHRASE}
        else {"gecko": 258, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 291}
    )
    if manifest["budgets"] != expected_budget:
        raise RuntimeError("BUDGET_MISMATCH")
    published_provider_limits()
    record = _load_authorization(ledger_path)
    if record.get("state") == "PAPER_LAUNCHED":
        raise RuntimeError("CAMPAIGN_ALREADY_LAUNCHED")
    if record.get("state") != "AUTHORIZED_NOT_LAUNCHED" or record.get("manifest_sha256") != manifest_hash or record.get("mode") != "PAPER_ONLY":
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    if record.get("orders_enabled") is True or record.get("wallet_connected") is True or record.get("activated") is True:
        raise RuntimeError("AUTHORIZATION_LEDGER_INVALID")
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    try:
        deadline = datetime.fromisoformat(str(record.get("deadline") or ""))
    except ValueError as exc:
        raise RuntimeError("AUTHORIZATION_DEADLINE_INVALID") from exc
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    if clock >= deadline:
        raise RuntimeError("AUTHORIZATION_DEADLINE_INVALID")
    if record.get("database") != str(database):
        raise RuntimeError("DATABASE_NOT_AUTHORIZED")
    _production_database(database)
    free = shutil.disk_usage(database.parent if database.parent.exists() else Path.cwd()).free if disk_free is None else disk_free
    if free < MIN_FREE_DISK_BYTES:
        raise RuntimeError("LOW_DISK")
    _reject_concurrent_worker(database, clock)
    if database.is_file():
        raise RuntimeError("CAMPAIGN_ALREADY_STARTED")
    initialize_campaign(
        database,
        now=clock,
        provider_mode="genuine",
        strategy="balanced",
        duration_seconds=int(manifest["duration_seconds"]),
        budgets={"gecko": 258, "solana_rpc": int(manifest["budgets"]["solana_rpc"]), "news_rss": 4},
        spacing_seconds=12,
        campaign_id=str(manifest["campaign_id"]) if phrase in {STAGE49B1_PHRASE, STAGE49B2_PHRASE, STAGE49B2H_PHRASE, STAGE49B3_PHRASE, STAGE49B4_PHRASE} else "stage49a4-prospective-paper",
        solana_rpc_endpoint=str(manifest.get("solana_rpc_endpoint") or SOLANA_RPC),
    )
    record["state"] = "PAPER_LAUNCHED"
    record["activated"] = False
    record["provider_requests_sent"] = 0
    ledger_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    status = run_campaign_ticks(
        database,
        transport if transport is not None else default_campaign_transport,
        clock,
        ticks,
        step_seconds=step_seconds,
        disk_free=free,
        fault=fault,
    )
    status["genuine_launch"] = True
    status["activated"] = False
    status["manifest_sha256"] = manifest_hash
    status["paper_only"] = True
    return status


def run_campaign_ticks(
    database: Path,
    transport: Any,
    now: datetime,
    ticks: int,
    *,
    step_seconds: int = 300,
    disk_free: int | None = None,
    fault: str | None = None,
) -> dict[str, Any]:
    """Continue the same genuine runner. This does not authorize a second campaign."""

    _production_database(database)
    runner = ProspectiveRunner(
        database,
        GenuineCampaignProvider(transport),
        disk_free=disk_free if disk_free is not None else MIN_FREE_DISK_BYTES,
        fault=fault,
    )
    clock = now
    try:
        for _ in range(ticks):
            runner.tick(clock)
            clock += timedelta(seconds=step_seconds)
        return runner.status()
    finally:
        runner.close()


def report_stage49b(path: Path) -> dict[str, Any]:
    manifest = final_stage49b_manifest()
    status = status_stage49b(path)
    return {
        "manifest_sha256": manifest["manifest_sha256"],
        "activated": False,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "trades_guaranteed": False,
        "status": status,
        "evidence_reset": False,
    }
