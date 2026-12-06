"""Guarded Stage 49B launcher. Importing this module sends nothing and launches nothing."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage47_worker import GECKO_MULTI, SOLANA_RPC
from app.services.stage47c_reliability import HELIUS_RPC_ORIGIN, helius_provider_contract
from app.services.stage49a4_evidence import evidence_ledger_path
from app.services.stage49a4_runner import (
    GenuineCampaignProvider,
    ProspectiveRunner,
    ScriptedProvider,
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
from app.services.stage49b1_qualification import rpc_configuration_capacity

AUTHORIZATION_PHRASE = "AUTHORIZE STAGE49B PROSPECTIVE PAPER"
STAGE49B1_PHRASE = "AUTHORIZE STAGE49B1 PROSPECTIVE PAPER"
STAGE49B2_PHRASE = "AUTHORIZE STAGE49B2 PROSPECTIVE PAPER"
STAGE49B2H_PHRASE = "AUTHORIZE STAGE49B2H PROSPECTIVE PAPER"
STAGE49B3_PHRASE = "AUTHORIZE STAGE49B3 PROSPECTIVE PAPER"
STAGE49B4_PHRASE = "AUTHORIZE STAGE49B4 PROSPECTIVE PAPER"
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
    stage49b4 = final_stage49b4_manifest()
    stage49b3 = final_stage49b3_manifest()
    stage49b2h = final_stage49b2h_manifest()
    stage49b2 = final_stage49b2_manifest()
    stage49b1 = final_stage49b1_manifest()
    stage49b = final_stage49b_manifest()
    if campaign == "stage49b4" or manifest_hash == stage49b4["manifest_sha256"]:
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
    raw = response.text or ""
    try:
        parsed: Any = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = {"text": raw[:4000]}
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
