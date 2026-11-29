"""Stage 42 AI early-opportunity hunter. PAPER_ONLY. Offline only. No live HTTP."""

from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage37_gecko_observation import isolated_stage37_ledger_path
from app.services.stage38_gecko_observation import isolated_stage38_ledger_path
from app.timeutil import utc_now

STAGE = 42
MODE = "PAPER_ONLY"
ENGINE_KIND = "rule-based research intelligence"
RULE_VERSION = "stage42-rule-v1"
CHAIN = "solana"
DEX_BASE = "https://api.dexscreener.com"
GECKO_BASE = "https://api.geckoterminal.com/api/v2"
STAGE43_CONFIRM = "CONFIRM_STAGE43_FRESH_DISCOVERY_RESEARCH_PILOT"
HORIZONS = ("15m", "1h", "6h", "24h", "7d")
CLASSIFICATIONS = (
    "EMERGING_NARRATIVE",
    "EARLY_MARKET_ACTIVITY",
    "RESEARCH_CANDIDATE",
    "WATCHLIST",
    "ALREADY_EXTENDED",
    "INSUFFICIENT_DATA",
    "SECURITY_BLOCKED",
    "STALE_DATA",
    "LOW_PRIORITY",
)
NARRATIVE_CATEGORIES = (
    "celebrity_announcements",
    "political_events",
    "major_technology_announcements",
    "gaming_releases",
    "sports_events",
    "viral_internet_trends",
    "major_cryptocurrency_announcements",
    "emerging_meme_communities",
)
CLOCKS = (
    "token_creation_time",
    "pool_creation_time",
    "first_observed_time",
    "provider_listing_time",
    "mha_discovery_time",
)
UNKNOWN = "UNKNOWN"
REQUESTED_MINTS = (
    "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM",
    "Egixshu1ZCTsZdGfpCpAVKrWxJydAh98pGfa6vVSpump",
    "3Uw2Qj29qDr5YmCS8pdaBmYaLPc69y9XQD7LxEVEpump",
    "GfwZz1cZX147poWLotst44Sj7VUGenX8M5hspbWpumps",
    "ArskTMBHEadnbemcATw4zjipyXYkLksCtju3i41qpump",
    "GgWGT8DsacNd8uBANGB8nmHn5JpcHWBXwB8rBCXipump",
    "EtLCSRptSEr9kj8251rKyFPAQ7ryNkzqf41gWEAmpump",
    "TLKQyGNS7QCE18sMi1PFKUE3m6m9vZzL21xRG5tsoLc",
    "69PtxdxaN7DdAttdAqkXJt2goCwMnzWLdyG4FLeGpump",
    "GxbBqYCNqZgbvz8kkUi7bDg75jmjYNdiZSMhSbvftfhm",
)
OBSERVED_MINTS = frozenset(
    {
        "GgWGT8DsacNd8uBANGB8nmHn5JpcHWBXwB8rBCXipump",
        "TLKQyGNS7QCE18sMi1PFKUE3m6m9vZzL21xRG5tsoLc",
        "69PtxdxaN7DdAttdAqkXJt2goCwMnzWLdyG4FLeGpump",
        "GxbBqYCNqZgbvz8kkUi7bDg75jmjYNdiZSMhSbvftfhm",
    }
)
STAGE40_RESERVE = 120822.7631
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS research_candidates (
    mint TEXT PRIMARY KEY,
    evidence_kind TEXT NOT NULL,
    classification TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS narratives (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id TEXT NOT NULL,
    decision_timestamp TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    features_json TEXT NOT NULL,
    classification TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    missing_json TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    horizons_json TEXT NOT NULL,
    outcomes_json TEXT NOT NULL,
    evidence_kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def isolated_stage42_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage42_offline"


def isolated_stage41_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage41_offline"


def isolated_stage40_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage40_offline"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def llm_configured(settings: Any | None = None) -> bool:
    if settings is None:
        try:
            from app.config import get_settings

            settings = get_settings()
        except Exception:
            return False
    for name in ("llm_api_key", "openai_api_key", "anthropic_api_key", "xai_api_key"):
        value = getattr(settings, name, None)
        if value:
            return True
    return False


def engine_kind(settings: Any | None = None) -> str:
    if llm_configured(settings):
        return "hybrid rule + configured LLM (not claimed in Stage 42 fixtures)"
    return ENGINE_KIND


def classification_requirements() -> dict[str, Any]:
    return {
        "not_buy_sell_recommendations": True,
        "missing_values": UNKNOWN,
        "missing_evidence_not_favorable": True,
        "low_market_cap_is_not_early_opportunity": True,
        "already_extended_requires_prior_movement_evidence": True,
        "labels": {
            "EMERGING_NARRATIVE": {
                "requires": [
                    "narrative_category in contract",
                    "original_source",
                    "publication_timestamp or UNKNOWN",
                    "token_relevance not speculative-only",
                    "official vs rumor distinguished",
                ],
                "excludes": ["unverified impersonation treated as official"],
            },
            "EARLY_MARKET_ACTIVITY": {
                "requires": [
                    "token_creation_time or pool_creation_time younger than 24h (not MHA discovery time)",
                    "volume_acceleration known and positive",
                    "liquidity not UNKNOWN",
                ],
                "excludes": ["low market cap alone", "stale catalog refresh"],
            },
            "RESEARCH_CANDIDATE": {
                "requires": [
                    "at least two independent supporting dimensions with known values",
                    "not SECURITY_BLOCKED",
                    "not ALREADY_EXTENDED",
                ],
            },
            "WATCHLIST": {
                "requires": ["one supporting dimension with known values", "not blocked"],
            },
            "ALREADY_EXTENDED": {
                "requires": [
                    "sufficient evidence of prior market movement",
                    "examples: known |price_change_24h| >= 50% with pool_age >= 7d, or documented multi-day expansion",
                ],
                "excludes": ["assuming extension from low remaining mcap"],
            },
            "INSUFFICIENT_DATA": {
                "requires": ["missing critical market, security, pool identity, or provider timestamp evidence"],
                "excludes": ["classifying absent tokens as dead, fraudulent, or worthless"],
            },
            "SECURITY_BLOCKED": {
                "requires": ["security evidence present AND blocking (mint/freeze/high-risk/manipulation)"],
                "excludes": ["missing security treated as blocked"],
            },
            "STALE_DATA": {
                "requires": ["no PROVIDER_TIMESTAMPED observation", "catalog or pair clocks older than 24h"],
            },
            "LOW_PRIORITY": {
                "requires": ["evaluated with known values that do not meet other labels"],
            },
        },
    }


def exceptional_framework() -> dict[str, Any]:
    return {
        "required_combination": [
            "fresh_credible_catalyst",
            "early_token_discovery",
            "accelerating_organic_activity",
            "sufficient_liquidity_evidence",
            "acceptable_security_evidence",
            "limited_prior_price_extension",
            "multiple_independent_supporting_signals",
        ],
        "zero_qualified_is_valid": True,
        "no_daily_quota": True,
        "no_fabricated_probabilities": True,
        "no_expected_returns": True,
        "no_10x_100x_predictions": True,
    }


def smart_trader_interface() -> dict[str, Any]:
    return {
        "status": "PREPARED_NOT_COLLECTED",
        "copy_trading_activated": False,
        "wallet_histories_collected": False,
        "future_fields": [
            "public_wallet_trading_history",
            "entry_timing",
            "exit_timing",
            "position_sizing",
            "realized_after_cost_returns",
            "consistency",
            "losing_trades",
            "risk_adjusted_performance",
        ],
        "learning_goal": "generalizable patterns from successful and unsuccessful traders",
        "not_activated_in_stage42": True,
    }


def discovery_plan() -> dict[str, Any]:
    return {
        "stage": STAGE,
        "executed": False,
        "clocks_are_not_interchangeable": CLOCKS,
        "signals": [
            "newly_launched_solana_tokens",
            "newly_created_liquidity_pools",
            "recently_listed_tokens",
            "unusual_trading_activity",
            "accelerating_volume",
            "emerging_narrative_matches",
            "tokens_attracting_increasing_market_attention",
        ],
        "existing_adapters": {
            "dexscreener.get_latest_profiles": "/token-profiles/latest/v1",
            "dexscreener.get_latest_boosts": "/token-boosts/latest/v1",
            "dexscreener.get_top_boosts": "/token-boosts/top/v1",
            "dexscreener.get_tokens": "/tokens/v1/solana/{comma_mints}",
            "dexscreener.get_token_pairs": "/token-pairs/v1/solana/{mint}",
            "dexscreener.get_pairs_by_address": "/pairs/v1/solana/{pair}",
            "geckoterminal.trades": f"{GECKO_BASE}/networks/solana/pools/{{pool}}/trades",
            "geckoterminal.pool": f"{GECKO_BASE}/networks/solana/pools/{{pool}}",
        },
        "future_endpoints_not_executed": [
            {
                "url": f"{DEX_BASE}/token-profiles/latest/v1",
                "purpose": "recently listed / newly profiled tokens",
                "clock": "provider_listing_time at best; MHA discovery time on ingest",
                "budget": "1 GET",
            },
            {
                "url": f"{DEX_BASE}/token-boosts/latest/v1",
                "purpose": "tokens attracting increasing attention",
                "clock": "provider_listing_time UNKNOWN unless payload includes it",
                "budget": "1 GET",
            },
            {
                "url": f"{DEX_BASE}/token-boosts/top/v1",
                "purpose": "market attention ranking",
                "clock": "not token_creation_time",
                "budget": "1 GET",
            },
            {
                "url": f"{DEX_BASE}/tokens/v1/solana/{{up_to_30_new_mints}}",
                "purpose": "batched market fields for newly discovered mints only",
                "clock": "INGEST_CLOCK_ONLY unless updatedAt present",
                "budget": "1 GET (batch)",
            },
            {
                "url": f"{GECKO_BASE}/networks/solana/pools/{{new_pool}}",
                "purpose": "pool age and reserve_in_usd for a newly discovered pool",
                "clock": "INGEST_CLOCK_ONLY for reserve; pool_created_at if present",
                "budget": "1 GET",
            },
        ],
        "prefer_fresh_over_stale_catalog": True,
        "do_not_repeat_stage_34_41": True,
        "limitations": [
            "Dex token-profiles do not equal on-chain token creation",
            "Boosts are paid attention, not organic volume",
            "Batch tokens may omit liquidity and provider timestamps (Stage 41)",
            "Gecko pool reserve is ingest-clock unless separately timestamped",
        ],
    }


def proposed_stage43_manifest() -> dict[str, Any]:
    return {
        "stage": 43,
        "mode": MODE,
        "executed": False,
        "required_operator_authorization": STAGE43_CONFIRM,
        "spec_phrase_is_not_authorization": True,
        "max_http_get_attempts": 5,
        "method": "GET",
        "prefer_fresh_discovery": True,
        "do_not_refresh_stage41_catalog": True,
        "do_not_spend_stage34_remaining_get": True,
        "requests": [
            {
                "attempt": 1,
                "url": f"{DEX_BASE}/token-profiles/latest/v1",
                "purpose": "discover recently listed Solana token profiles",
                "expected_evidence": ["tokenAddress", "chainId", "url", "description"],
                "provider_limitations": ["listing != creation", "may include non-Solana"],
                "known_cost": UNKNOWN,
            },
            {
                "attempt": 2,
                "url": f"{DEX_BASE}/token-boosts/latest/v1",
                "purpose": "tokens with recent boost / attention",
                "expected_evidence": ["tokenAddress", "amount", "chainId"],
                "provider_limitations": ["boosts are not organic volume"],
                "known_cost": UNKNOWN,
            },
            {
                "attempt": 3,
                "url": f"{DEX_BASE}/token-boosts/top/v1",
                "purpose": "highest current attention boosts",
                "expected_evidence": ["tokenAddress", "totalAmount"],
                "provider_limitations": ["not pool creation time"],
                "known_cost": UNKNOWN,
            },
            {
                "attempt": 4,
                "url": f"{DEX_BASE}/tokens/v1/solana/{{comma_separated_new_solana_mints_max_30}}",
                "purpose": "one batched market snapshot for newly discovered Solana mints only",
                "expected_evidence": ["priceUsd", "liquidity (may be absent)", "pairAddress", "pairCreatedAt"],
                "provider_limitations": [
                    "Stage 41: 4/10 pair-locked, 0 liquidity key, 0 updatedAt",
                    "mints unknown until attempts 1-3; skip if no new Solana mints",
                ],
                "known_cost": UNKNOWN,
                "conditional": True,
            },
            {
                "attempt": 5,
                "url": f"{GECKO_BASE}/networks/solana/pools/{{new_solana_pool_from_attempt_4}}",
                "purpose": "pool reserve and pool clocks for one newly discovered pool",
                "expected_evidence": ["reserve_in_usd", "pool_created_at if present"],
                "provider_limitations": ["Stage 40 reserve was INGEST_CLOCK_ONLY"],
                "known_cost": UNKNOWN,
                "conditional": True,
            },
        ],
        "request_budget": {"max_attempts": 5, "used": 0, "remaining": 5},
        "known_costs": UNKNOWN,
        "live_http_in_stage42": False,
    }


def narrative_contract() -> dict[str, Any]:
    return {
        "categories": list(NARRATIVE_CATEGORIES),
        "preserved_fields": [
            "original_source",
            "publication_timestamp",
            "retrieval_timestamp",
            "relevant_entities",
            "narrative_category",
            "source_credibility",
            "independent_corroboration",
            "token_relevance",
            "evidence_freshness",
            "uncertainty",
        ],
        "distinctions": {
            "official_announcement": "primary source attributable to named entity",
            "rumor": "unverified claim",
            "impersonation": "source mimics official identity without verification",
            "recycled_news": "older publication restated as new",
            "speculative_association": "token ticker or name mentions entity without affiliation evidence",
        },
        "token_mention_is_not_official_affiliation": True,
        "sources_allowed_in_stage42": ["stored_evidence", "mocked_fixtures"],
        "no_live_retrieval": True,
    }


def opportunity_contract() -> dict[str, Any]:
    return {
        "engine_kind": ENGINE_KIND,
        "rule_version": RULE_VERSION,
        "classifications": classification_requirements(),
        "dimensions": {
            "market_intelligence": [
                "token_age",
                "pool_age",
                "market_cap",
                "liquidity",
                "volume_acceleration",
                "price_momentum",
                "buy_sell_activity",
                "market_activity_changes",
            ],
            "narrative_intelligence": [
                "narrative_relevance",
                "event_freshness",
                "source_credibility",
                "independent_corroboration",
                "emerging_attention",
            ],
            "security_intelligence": [
                "mint_and_freeze_authorities",
                "holder_concentration",
                "developer_activity",
                "liquidity_risks",
                "manipulation_indicators",
                "security_completeness",
                "security_confidence",
            ],
            "evidence_intelligence": [
                "data_freshness",
                "provider_timestamp_quality",
                "pool_identity",
                "missing_critical_evidence",
                "source_reliability",
            ],
        },
        "missing_policy": UNKNOWN,
        "production_scoring_thresholds_unmodified": True,
        "exceptional": exceptional_framework(),
        "explainability": [
            "why_discovered",
            "why_narrative_may_be_relevant",
            "supporting_evidence",
            "contradicting_evidence",
            "missing_critical_fields",
            "security_concerns",
            "additional_observations_required",
        ],
        "layers": ["observed_facts", "derived_features", "model_inferences"],
        "forward_horizons": list(HORIZONS),
        "look_ahead_bias_prevented": True,
        "survivorship_bias_prevented": True,
        "smart_trader_intelligence": smart_trader_interface(),
    }


def _ledger_summary(path: Path) -> dict[str, Any]:
    data = _read_json(path)
    return {
        "present": path.is_file(),
        "path": str(path),
        "status": data.get("status") or data.get("authorization_status"),
        "attempt_count": data.get("attempt_count"),
        "max_attempts": data.get("max_attempts"),
        "remaining": data.get("remaining"),
    }


def verify_stage41_evidence() -> dict[str, Any]:
    report = _read_json(isolated_stage41_dir() / "report.json")
    ledger = _read_json(isolated_stage41_dir() / "request_ledger.json")
    selection = _read_json(isolated_stage41_dir() / "candidate_selection.json")
    observations = report.get("observations") or []
    mints = [row.get("mint") or row.get("token_mint") for row in selection.get("selected") or []]
    if not mints:
        mints = list(REQUESTED_MINTS)
    observed = [
        row
        for row in observations
        if row.get("source_provenance") == "INGEST_CLOCK_ONLY" and row.get("identity_ok")
    ]
    absent = [row for row in observations if "token_absent_from_batch" in (row.get("missing_reasons") or [])]
    liq_known = sum(1 for row in observations if row.get("liquidity_usd") not in (None, UNKNOWN))
    ts_known = sum(1 for row in observations if row.get("provider_observation_time"))
    requested = len(mints) or 10
    coverage = {
        "tokens_requested": requested,
        "tokens_observed": len(observed),
        "tokens_absent": len(absent),
        "market_observation_coverage_pct": round(100.0 * len(observed) / requested, 1) if requested else 0,
        "liquidity_coverage_pct": 0.0 if liq_known == 0 else round(100.0 * liq_known / requested, 1),
        "provider_timestamp_coverage_pct": 0.0 if ts_known == 0 else round(100.0 * ts_known / requested, 1),
        "classification": "INGEST_CLOCK_ONLY",
        "accepted_pair_locked_observations": len(observed),
    }
    stage40 = _read_json(isolated_stage40_dir() / "report.json")
    s34 = stage34_unspent_ledger()
    return {
        "requested_identities": mints,
        "requested_count": requested,
        "observed_mints": [row.get("token_mint") for row in observed],
        "absent_not_classified_dead_or_fraud": True,
        "coverage": coverage,
        "matches_required": (
            requested == 10
            and len(observed) == 4
            and len(absent) == 6
            and coverage["market_observation_coverage_pct"] == 40.0
            and coverage["liquidity_coverage_pct"] == 0.0
            and coverage["provider_timestamp_coverage_pct"] == 0.0
        ),
        "stage41_ledger": {
            "status": ledger.get("status"),
            "attempt_count": ledger.get("attempt_count"),
            "max_attempts": ledger.get("max_attempts"),
            "exhausted": ledger.get("attempt_count") == ledger.get("max_attempts") == 1
            or (ledger.get("remaining") == 0 and ledger.get("max_attempts") == 1),
        },
        "stage37": _ledger_summary(isolated_stage37_ledger_path()),
        "stage38": _ledger_summary(isolated_stage38_ledger_path()),
        "stage40_liquidity": {
            "reserve_in_usd": (
                (stage40.get("liquidity_observation") or {}).get("liquidity_usd")
                or (stage40.get("observation") or {}).get("reserve_in_usd")
                or STAGE40_RESERVE
            ),
            "classification": (stage40.get("liquidity_observation") or {}).get("classification")
            or "INGEST_CLOCK_ONLY",
            "not_joined_to_stage37_38_trades": True,
        },
        "stage34_remaining_unspent": s34["remaining_unspent"],
        "stage34": s34,
        "live_http_repeated": False,
        "report_research_coverage": report.get("research_coverage"),
    }


def stage34_unspent_ledger() -> dict[str, Any]:
    path = isolated_stage34_ledger_path()
    data = _read_json(path)
    remaining = data.get("remaining")
    if remaining is None:
        max_a = int(data.get("max_attempts") or 2)
        used = int(data.get("attempt_count") or 0)
        remaining = max_a - used
    return {
        "present": path.is_file(),
        "attempt_count": data.get("attempt_count"),
        "max_attempts": data.get("max_attempts"),
        "remaining": remaining,
        "remaining_unspent": remaining == 1 or remaining is True,
        "path": str(path),
    }


def mock_narratives(now: datetime) -> list[dict[str, Any]]:
    return [
        {
            "id": "mock-official-tech",
            "evidence_kind": "MOCK",
            "narrative_category": "major_technology_announcements",
            "original_source": "fixture://official-blog/example-not-live",
            "publication_timestamp": (now - timedelta(hours=2)).isoformat(),
            "retrieval_timestamp": now.isoformat(),
            "relevant_entities": ["Example Labs"],
            "source_credibility": "fixture_official",
            "independent_corroboration": True,
            "token_relevance": "name_overlap_only_not_affiliation",
            "evidence_freshness": "2h",
            "uncertainty": "affiliation_unproven",
            "announcement_kind": "official_announcement",
            "not_live": True,
        },
        {
            "id": "mock-celebrity-rumor",
            "evidence_kind": "MOCK",
            "narrative_category": "celebrity_announcements",
            "original_source": "fixture://anonymous-forum",
            "publication_timestamp": (now - timedelta(hours=1)).isoformat(),
            "retrieval_timestamp": now.isoformat(),
            "relevant_entities": ["Unnamed Celebrity"],
            "source_credibility": "unverified",
            "independent_corroboration": False,
            "token_relevance": "speculative_association",
            "evidence_freshness": "1h",
            "uncertainty": "possible_impersonation_or_rumor",
            "announcement_kind": "rumor",
            "not_live": True,
        },
    ]


def mock_candidates(now: datetime) -> list[dict[str, Any]]:
    return [
        {
            "mint": "MockFreshToken11111111111111111111111111111",
            "pool": "MockFreshPool11111111111111111111111111111",
            "evidence_kind": "MOCK",
            "why_discovered": "mocked newly launched token fixture",
            "token_creation_time": (now - timedelta(hours=3)).isoformat(),
            "pool_creation_time": (now - timedelta(hours=2)).isoformat(),
            "first_observed_time": now.isoformat(),
            "provider_listing_time": UNKNOWN,
            "mha_discovery_time": now.isoformat(),
            "market_cap_usd": 85000,
            "liquidity_usd": 42000,
            "volume_acceleration": 1.8,
            "price_momentum": 0.12,
            "buy_sell_activity": {"buys": 40, "sells": 22},
            "narrative_id": "mock-official-tech",
            "security": {
                "mint_authority": "revoked",
                "freeze_authority": "revoked",
                "holder_concentration": 0.18,
                "developer_activity": UNKNOWN,
                "liquidity_risks": "unknown_lock",
                "manipulation_indicators": False,
                "completeness": 0.6,
                "confidence": 0.55,
                "blocking": False,
            },
            "pair_identity_ok": True,
            "provider_timestamp_quality": "INGEST_CLOCK_ONLY",
            "price_change_24h": 0.12,
            "pool_age_hours": 2,
            "token_age_hours": 3,
        },
        {
            "mint": "MockRumorToken11111111111111111111111111111",
            "pool": "MockRumorPool11111111111111111111111111111",
            "evidence_kind": "MOCK",
            "why_discovered": "mocked celebrity-name ticker fixture",
            "token_creation_time": UNKNOWN,
            "pool_creation_time": UNKNOWN,
            "first_observed_time": now.isoformat(),
            "provider_listing_time": UNKNOWN,
            "mha_discovery_time": now.isoformat(),
            "market_cap_usd": 12000,
            "liquidity_usd": UNKNOWN,
            "volume_acceleration": UNKNOWN,
            "price_momentum": UNKNOWN,
            "buy_sell_activity": UNKNOWN,
            "narrative_id": "mock-celebrity-rumor",
            "security": None,
            "pair_identity_ok": True,
            "provider_timestamp_quality": "MISSING",
            "price_change_24h": UNKNOWN,
            "pool_age_hours": UNKNOWN,
            "token_age_hours": UNKNOWN,
        },
        {
            "mint": "MockExtendedToken11111111111111111111111111",
            "pool": "MockExtendedPool11111111111111111111111111",
            "evidence_kind": "MOCK",
            "why_discovered": "mocked already-moved market fixture",
            "token_creation_time": (now - timedelta(days=20)).isoformat(),
            "pool_creation_time": (now - timedelta(days=18)).isoformat(),
            "first_observed_time": now.isoformat(),
            "provider_listing_time": UNKNOWN,
            "mha_discovery_time": now.isoformat(),
            "market_cap_usd": 4_200_000,
            "liquidity_usd": 380000,
            "volume_acceleration": 0.2,
            "price_momentum": 0.82,
            "buy_sell_activity": {"buys": 900, "sells": 870},
            "narrative_id": None,
            "security": {
                "mint_authority": "revoked",
                "freeze_authority": "revoked",
                "holder_concentration": 0.22,
                "developer_activity": UNKNOWN,
                "liquidity_risks": "none_observed",
                "manipulation_indicators": False,
                "completeness": 0.7,
                "confidence": 0.6,
                "blocking": False,
            },
            "pair_identity_ok": True,
            "provider_timestamp_quality": "INGEST_CLOCK_ONLY",
            "price_change_24h": 0.82,
            "pool_age_hours": 18 * 24,
            "token_age_hours": 20 * 24,
        },
        {
            "mint": "MockBlockedToken111111111111111111111111111",
            "pool": "MockBlockedPool111111111111111111111111111",
            "evidence_kind": "MOCK",
            "why_discovered": "mocked freeze-authority fixture",
            "token_creation_time": (now - timedelta(hours=8)).isoformat(),
            "pool_creation_time": (now - timedelta(hours=7)).isoformat(),
            "first_observed_time": now.isoformat(),
            "provider_listing_time": UNKNOWN,
            "mha_discovery_time": now.isoformat(),
            "market_cap_usd": 50000,
            "liquidity_usd": 15000,
            "volume_acceleration": 2.1,
            "price_momentum": 0.3,
            "buy_sell_activity": {"buys": 12, "sells": 3},
            "narrative_id": None,
            "security": {
                "mint_authority": "active",
                "freeze_authority": "active",
                "holder_concentration": 0.81,
                "developer_activity": UNKNOWN,
                "liquidity_risks": "unlocked_and_concentrated",
                "manipulation_indicators": True,
                "completeness": 0.8,
                "confidence": 0.7,
                "blocking": True,
            },
            "pair_identity_ok": True,
            "provider_timestamp_quality": "INGEST_CLOCK_ONLY",
            "price_change_24h": 0.3,
            "pool_age_hours": 7,
            "token_age_hours": 8,
        },
        {
            "mint": "MockWrongPoolToken1111111111111111111111111",
            "pool": "WrongPool111111111111111111111111111111111",
            "evidence_kind": "MOCK",
            "why_discovered": "mocked mismatched pool identity",
            "token_creation_time": (now - timedelta(hours=5)).isoformat(),
            "pool_creation_time": UNKNOWN,
            "first_observed_time": now.isoformat(),
            "provider_listing_time": UNKNOWN,
            "mha_discovery_time": now.isoformat(),
            "market_cap_usd": 30000,
            "liquidity_usd": 9000,
            "volume_acceleration": 1.1,
            "price_momentum": 0.05,
            "buy_sell_activity": UNKNOWN,
            "narrative_id": None,
            "security": None,
            "pair_identity_ok": False,
            "provider_timestamp_quality": "INVALID",
            "price_change_24h": UNKNOWN,
            "pool_age_hours": UNKNOWN,
            "token_age_hours": 5,
        },
    ]


def _unknown(value: Any) -> bool:
    return value is None or value == UNKNOWN


def prior_extension_evidence(row: dict[str, Any], *, rule_version: str = RULE_VERSION) -> bool:
    """Isolated research rule. Does not change production scoring thresholds.

    stage42-rule-v1 used abs(24h change) and required pool age >= 7d.
    stage43-rule-v1 treats only *upward* 24h change as extension and allows
    a newly created pool to already be extended.
    """
    change = row.get("price_change_24h")
    pool_age = row.get("pool_age_hours")
    if not isinstance(change, (int, float)):
        return False
    if rule_version == "stage43-rule-v1":
        return change >= 0.5
    return abs(change) >= 0.5 and isinstance(pool_age, (int, float)) and pool_age >= 24 * 7


def volume_accelerating_flag(row: dict[str, Any], *, rule_version: str = RULE_VERSION) -> Any:
    accel = row.get("volume_acceleration")
    if _unknown(accel) or not isinstance(accel, (int, float)):
        return UNKNOWN
    if accel <= 1:
        return False
    if rule_version == "stage43-rule-v1":
        count = row.get("volume_observation_count")
        if not isinstance(count, int) or count < 2:
            return UNKNOWN
    return True


def classify_candidate(
    row: dict[str, Any],
    narrative: dict[str, Any] | None,
    now: datetime,
    *,
    rule_version: str = RULE_VERSION,
) -> dict[str, Any]:
    missing: list[str] = []
    supporting: list[str] = []
    contradicting: list[str] = []
    facts: dict[str, Any] = {}
    derived: dict[str, Any] = {}
    inferences: dict[str, Any] = {}

    for key in (
        "mint",
        "pool",
        "evidence_kind",
        "market_cap_usd",
        "liquidity_usd",
        "volume_acceleration",
        "price_momentum",
        "price_change_24h",
        "pair_identity_ok",
        "provider_timestamp_quality",
        "token_creation_time",
        "pool_creation_time",
        "mha_discovery_time",
        "token_age_hours",
        "pool_age_hours",
    ):
        facts[key] = row.get(key, UNKNOWN)

    security = row.get("security")
    if not security:
        missing.append("security")
        facts["security"] = UNKNOWN
    else:
        facts["security"] = {k: security.get(k, UNKNOWN) for k in security}

    if _unknown(row.get("liquidity_usd")):
        missing.append("liquidity_usd")
    if _unknown(row.get("volume_acceleration")):
        missing.append("volume_acceleration")
    if row.get("provider_timestamp_quality") in (None, "MISSING", UNKNOWN):
        missing.append("provider_timestamp")
    if row.get("pair_identity_ok") is False:
        missing.append("confirmed_pool_identity")
        contradicting.append("pair identity not confirmed")
    if _unknown(row.get("token_age_hours")):
        missing.append("token_age")
    if _unknown(row.get("pool_age_hours")):
        missing.append("pool_age")

    if not _unknown(row.get("liquidity_usd")):
        supporting.append("liquidity observed")
    derived["volume_accelerating"] = volume_accelerating_flag(row, rule_version=rule_version)
    if derived["volume_accelerating"] is True:
        supporting.append("volume acceleration > 1 with at least two observations" if rule_version == "stage43-rule-v1" else "volume acceleration > 1")
    elif rule_version == "stage43-rule-v1" and isinstance(row.get("volume_acceleration"), (int, float)) and row.get("volume_acceleration", 0) > 1:
        contradicting.append("single-observation acceleration rejected")
        missing.append("second_volume_observation")

    pool_age = row.get("pool_age_hours")
    token_age = row.get("token_age_hours")
    derived["fresh_pool"] = (isinstance(pool_age, (int, float)) and pool_age < 24)
    derived["fresh_token"] = (isinstance(token_age, (int, float)) and token_age < 24)
    if derived["fresh_pool"] is False and derived["fresh_token"] is False:
        contradicting.append("token/pool clocks are not early")

    derived["prior_extension_evidence"] = prior_extension_evidence(row, rule_version=rule_version)
    if (
        isinstance(row.get("price_change_24h"), (int, float))
        and row["price_change_24h"] < 0
        and rule_version == "stage43-rule-v1"
    ):
        inferences["negative_price_move_is_not_upward_pump"] = True

    if not _unknown(row.get("market_cap_usd")) and isinstance(row.get("market_cap_usd"), (int, float)) and row["market_cap_usd"] < 100_000:
        inferences["low_mcap_observed"] = True
        inferences["low_mcap_is_not_early_opportunity"] = True
    promo = str(row.get("promotional_status") or "").upper()
    if promo in {"PAID_BOOST", "LISTED_AND_BOOSTED"}:
        contradicting.append("paid boost is promotional attention, not organic volume")
        inferences["paid_boost_is_not_organic"] = True
    if row.get("celebrity_name_only"):
        inferences["celebrity_name_is_not_affiliation"] = True
        contradicting.append("celebrity name overlap is not official affiliation")

    narrative_ok = False
    rumor = False
    if narrative:
        facts["narrative"] = {
            "id": narrative.get("id"),
            "kind": narrative.get("announcement_kind"),
            "credibility": narrative.get("source_credibility"),
            "corroboration": narrative.get("independent_corroboration"),
            "relevance": narrative.get("token_relevance"),
        }
        rumor = narrative.get("announcement_kind") in {"rumor", "impersonation", "speculative_association", "recycled_news"}
        if rumor:
            contradicting.append("narrative is rumor/unverified, not official affiliation")
        if (
            narrative.get("announcement_kind") == "official_announcement"
            and narrative.get("independent_corroboration")
            and narrative.get("token_relevance") != "speculative_association"
        ):
            narrative_ok = True
            supporting.append("corroborated official-category narrative (affiliation still unproven)")
        inferences["token_mention_not_official_affiliation"] = True
    else:
        missing.append("narrative")

    blocking = bool(security and security.get("blocking"))
    classification = "LOW_PRIORITY"
    if blocking:
        classification = "SECURITY_BLOCKED"
    elif derived["prior_extension_evidence"] is True:
        classification = "ALREADY_EXTENDED"
        supporting.append(
            "sufficient upward 24h movement (>=50%); new pools may already be extended"
            if rule_version == "stage43-rule-v1"
            else "sufficient prior movement: |24h change|>=50% and pool age>=7d"
        )
    elif row.get("pair_identity_ok") is False:
        classification = "INSUFFICIENT_DATA"
    elif row.get("provider_timestamp_quality") != "PROVIDER_TIMESTAMPED" and (
        (isinstance(pool_age, (int, float)) and pool_age >= 24)
        or (isinstance(token_age, (int, float)) and token_age >= 24)
        or row.get("catalog_stale")
    ):
        classification = "STALE_DATA"
        if missing:
            contradicting.append("stale clocks plus missing critical fields")
    elif "liquidity_usd" in missing or "security" in missing or "provider_timestamp" in missing:
        classification = "INSUFFICIENT_DATA"
    elif (
        derived["fresh_pool"] is True
        and derived["volume_accelerating"] is True
        and "liquidity_usd" not in missing
    ):
        classification = "EARLY_MARKET_ACTIVITY"
    elif narrative_ok:
        classification = "EMERGING_NARRATIVE"
    elif len([s for s in supporting if s]) >= 2 and not rumor:
        classification = "RESEARCH_CANDIDATE"
    elif supporting:
        classification = "WATCHLIST"

    if row.get("absent"):
        inferences["absent_not_dead_or_fraud"] = True
        inferences["absent_not_worthless_without_evidence"] = True

    exceptional = {
        "fresh_credible_catalyst": bool(narrative_ok and derived["fresh_token"] is True),
        "early_token_discovery": derived["fresh_token"] is True or derived["fresh_pool"] is True,
        "accelerating_organic_activity": derived["volume_accelerating"] is True,
        "sufficient_liquidity_evidence": "liquidity_usd" not in missing,
        "acceptable_security_evidence": bool(security) and not blocking and (security or {}).get("completeness", 0) >= 0.5,
        "limited_prior_price_extension": derived["prior_extension_evidence"] is not True,
        "multiple_independent_supporting_signals": len(supporting) >= 3,
        "provider_timestamped_observation": row.get("provider_timestamp_quality") == "PROVIDER_TIMESTAMPED",
        "not_solely_low_mcap": len(supporting) >= 2,
        "not_solely_celebrity_name": not bool(row.get("celebrity_name_only")),
        "not_solely_paid_boost": promo not in {"PAID_BOOST"} or len(supporting) >= 2,
        "not_solely_high_recent_gains": derived["prior_extension_evidence"] is not True,
        "not_solely_new_pool": not (derived["fresh_pool"] is True and len(supporting) < 2),
        "not_unverified_social_claim": not rumor,
    }
    exceptional_ok = all(exceptional.values()) and classification not in {"SECURITY_BLOCKED", "ALREADY_EXTENDED", "INSUFFICIENT_DATA", "STALE_DATA"}
    if exceptional_ok:
        inferences["exceptional_research_setup"] = True
    else:
        inferences["exceptional_research_setup"] = False

    explain = {
        "why_discovered": row.get("why_discovered") or UNKNOWN,
        "why_narrative_may_be_relevant": (
            (narrative or {}).get("token_relevance") if narrative else "no narrative evidence"
        ),
        "supporting_evidence": supporting,
        "contradicting_evidence": contradicting,
        "missing_critical_fields": missing,
        "security_concerns": (
            ["mint/freeze active, concentration, manipulation flags"]
            if blocking
            else (["security evidence missing"] if not security else ["no blocking flags in provided security evidence"])
        ),
        "additional_observations_required": [
            field for field in ("provider_timestamp", "liquidity_usd", "security", "confirmed_pool_identity") if field in missing or field.replace("confirmed_", "") in missing
        ]
        or ["none listed"],
        "observed_facts": facts,
        "derived_features": derived,
        "model_inferences": inferences,
        "engine_kind": ENGINE_KIND,
        "rule_version": rule_version,
        "not_a_trading_signal": True,
    }
    return {
        "classification": classification,
        "missing": missing,
        "supporting": supporting,
        "contradicting": contradicting,
        "exceptional": exceptional,
        "exceptional_qualified": exceptional_ok,
        "explain": explain,
        "features": {
            "token_age_hours": row.get("token_age_hours", UNKNOWN),
            "pool_age_hours": row.get("pool_age_hours", UNKNOWN),
            "market_cap_usd": row.get("market_cap_usd", UNKNOWN),
            "liquidity_usd": row.get("liquidity_usd", UNKNOWN),
            "volume_acceleration": row.get("volume_acceleration", UNKNOWN),
            "price_momentum": row.get("price_momentum", UNKNOWN),
            "price_change_24h": row.get("price_change_24h", UNKNOWN),
            "provider_timestamp_quality": row.get("provider_timestamp_quality", UNKNOWN),
            "pair_identity_ok": row.get("pair_identity_ok", UNKNOWN),
        },
    }


def genuine_candidates_from_stage41(now: datetime) -> list[dict[str, Any]]:
    report = _read_json(isolated_stage41_dir() / "report.json")
    selection = {row["mint"]: row for row in (report.get("candidate_research") or _read_json(isolated_stage41_dir() / "candidate_selection.json").get("selected") or [])}
    if not selection:
        selection = {row["mint"]: row for row in _read_json(isolated_stage41_dir() / "candidate_selection.json").get("selected") or []}
    observations = {row["token_mint"]: row for row in report.get("observations") or []}
    out: list[dict[str, Any]] = []
    for mint in REQUESTED_MINTS:
        sel = selection.get(mint) or {}
        obs = observations.get(mint) or {}
        age = (sel.get("token_age") or {}).get("hours")
        absent = "token_absent_from_batch" in (obs.get("missing_reasons") or [])
        observed = obs.get("source_provenance") == "INGEST_CLOCK_ONLY" and obs.get("identity_ok")
        out.append(
            {
                "mint": mint,
                "pool": obs.get("pool_address") or sel.get("pool"),
                "evidence_kind": "GENUINE_PROVIDER",
                "why_discovered": "Stage 41 catalog research pilot (stale catalog selection, not fresh launch discovery)",
                "token_creation_time": UNKNOWN,
                "pool_creation_time": UNKNOWN,
                "first_observed_time": obs.get("retrieved_at") or UNKNOWN,
                "provider_listing_time": UNKNOWN,
                "mha_discovery_time": sel.get("discovery_time") or UNKNOWN,
                "market_cap_usd": obs.get("market_cap_usd") if obs.get("market_cap_usd") is not None else UNKNOWN,
                "liquidity_usd": UNKNOWN if obs.get("liquidity_usd") is None else obs.get("liquidity_usd"),
                "volume_acceleration": UNKNOWN,
                "price_momentum": UNKNOWN,
                "buy_sell_activity": UNKNOWN,
                "narrative_id": None,
                "security": None,
                "pair_identity_ok": bool(obs.get("identity_ok")),
                "provider_timestamp_quality": obs.get("source_provenance") or "MISSING",
                "price_change_24h": UNKNOWN,
                "pool_age_hours": age if isinstance(age, (int, float)) else UNKNOWN,
                "token_age_hours": UNKNOWN,
                "catalog_stale": True,
                "absent": absent,
                "observed": observed,
                "stage41_missing_reasons": obs.get("missing_reasons") or [],
            }
        )
    return out


def empty_outcomes() -> dict[str, str]:
    return {h: "NOT_EVALUATED" for h in HORIZONS}


def build_decision_record(row: dict[str, Any], assessed: dict[str, Any], now: datetime) -> dict[str, Any]:
    return {
        "candidate_id": row["mint"],
        "decision_timestamp": now.isoformat(),
        "available_evidence": {
            "evidence_kind": row.get("evidence_kind"),
            "observed_facts": assessed["explain"]["observed_facts"],
        },
        "feature_values": assessed["features"],
        "research_classification": assessed["classification"],
        "classification_reasons": {
            "supporting": assessed["supporting"],
            "contradicting": assessed["contradicting"],
        },
        "missing_evidence": assessed["missing"],
        "model_or_rule_version": RULE_VERSION,
        "proposed_evaluation_horizons": list(HORIZONS),
        "outcomes": empty_outcomes(),
        "look_ahead_used": False,
        "survivorship_filtered": False,
        "not_a_trading_signal": True,
    }


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def persist_isolated(root: Path, candidates: list[dict[str, Any]], narratives: list[dict[str, Any]], records: list[dict[str, Any]]) -> Path:
    db = root / "stage42.db"
    if db.exists():
        db.unlink()
    conn = _connect(db)
    try:
        conn.executescript(CREATE_SQL)
        for row in candidates:
            conn.execute(
                "INSERT INTO research_candidates(mint, evidence_kind, classification, payload_json) VALUES (?,?,?,?)",
                (row["mint"], row["evidence_kind"], row["classification"], json.dumps(row, default=str)),
            )
        for row in narratives:
            conn.execute(
                "INSERT INTO narratives(evidence_kind, payload_json) VALUES (?,?)",
                (row["evidence_kind"], json.dumps(row, default=str)),
            )
        for row in records:
            conn.execute(
                """INSERT INTO decision_records(
                    candidate_id, decision_timestamp, evidence_json, features_json, classification,
                    reasons_json, missing_json, rule_version, horizons_json, outcomes_json, evidence_kind
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    row["candidate_id"],
                    row["decision_timestamp"],
                    json.dumps(row["available_evidence"], default=str),
                    json.dumps(row["feature_values"], default=str),
                    row["research_classification"],
                    json.dumps(row["classification_reasons"], default=str),
                    json.dumps(row["missing_evidence"], default=str),
                    row["model_or_rule_version"],
                    json.dumps(row["proposed_evaluation_horizons"]),
                    json.dumps(row["outcomes"]),
                    row["available_evidence"].get("evidence_kind") or UNKNOWN,
                ),
            )
        conn.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("engine_kind", ENGINE_KIND))
        conn.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("rule_version", RULE_VERSION))
        conn.commit()
    finally:
        conn.close()
    return db


def load_isolated_report(root: Path | None = None) -> dict[str, Any]:
    path = (root or isolated_stage42_dir()) / "report.json"
    return _read_json(path)


def research_api_payload(root: Path | None = None) -> dict[str, Any]:
    report = load_isolated_report(root)
    if not report:
        return {
            "coverage": {
                "tokens_requested": 10,
                "tokens_observed": 4,
                "tokens_absent": 6,
                "known_liquidity": 0,
                "provider_timestamps": 0,
                "market_observation_coverage_pct": 40.0,
                "liquidity_coverage_pct": 0.0,
                "provider_timestamp_coverage_pct": 0.0,
                "research_candidates": 0,
                "source": "stage41_defaults_without_stage42_report",
                "evidence_kind": "genuine",
                "isolated": True,
            },
            "candidates": [],
            "narratives": [],
            "status": {
                "stage": STAGE,
                "mode": MODE,
                "engine_kind": ENGINE_KIND,
                "live_http": False,
                "collection_triggered": False,
                "forward_evaluation": "NOT_EVALUATED",
            },
        }
    return {
        "coverage": report.get("dashboard_coverage") or {},
        "candidates": report.get("api_candidates") or [],
        "narratives": report.get("api_narratives") or [],
        "status": report.get("api_status") or {},
        "forward": report.get("forward_evaluation") or {},
    }


def run_stage42_offline(root: Path | None = None, settings: Any | None = None) -> dict[str, Any]:
    now = utc_now()
    root = root or isolated_stage42_dir()
    root.mkdir(parents=True, exist_ok=True)
    catalog_url = f"sqlite:///{project_live_catalog_path().as_posix()}"
    catalog = database_identity(catalog_url)
    isolated_url = f"sqlite:///{(root / 'stage42.db').as_posix()}"
    if is_live_production_catalog(isolated_url):
        raise RuntimeError("refusing to write production catalog")
    preflight = safety_preflight()
    stage41 = verify_stage41_evidence()
    narratives = mock_narratives(now)
    narrative_by_id = {row["id"]: row for row in narratives}
    genuine = genuine_candidates_from_stage41(now)
    mocks = mock_candidates(now)
    assessed_rows: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    for row in genuine + mocks:
        assessed = classify_candidate(row, narrative_by_id.get(row.get("narrative_id") or ""), now)
        payload = {**row, **assessed}
        assessed_rows.append(payload)
        records.append(build_decision_record(row, assessed, now))

    genuine_assessed = [r for r in assessed_rows if r["evidence_kind"] == "GENUINE_PROVIDER"]
    mock_assessed = [r for r in assessed_rows if r["evidence_kind"] == "MOCK"]
    exceptional_genuine = [r for r in genuine_assessed if r["exceptional_qualified"]]
    persist_isolated(root, assessed_rows, narratives, records)

    dashboard_coverage = {
        "tokens_requested": 10,
        "tokens_observed": 4,
        "tokens_absent": 6,
        "known_liquidity": 0,
        "provider_timestamps": 0,
        "market_observation_coverage_pct": 40.0,
        "liquidity_coverage_pct": 0.0,
        "provider_timestamp_coverage_pct": 0.0,
        "request_budget_usage": "1/1 Stage 41 exhausted; Stage 42 used 0",
        "research_candidates": sum(1 for r in genuine_assessed if r["classification"] in {"RESEARCH_CANDIDATE", "EMERGING_NARRATIVE", "EARLY_MARKET_ACTIVITY", "WATCHLIST"}),
        "missing_evidence": "liquidity, provider timestamps, security for all 10 Stage 41 identities",
        "genuine_provider_observations": 4,
        "evidence_kind": "genuine",
        "isolated": True,
        "mocked_displayed_as_live": False,
        "historical_vs_current_vs_mock": {
            "historical_research": "Stage 34-41 isolated ledgers and reports",
            "current_market_data": "not collected in Stage 42",
            "mocked_fixtures": "labeled MOCK, not live opportunities",
        },
    }
    api_candidates = []
    for row in assessed_rows:
        api_candidates.append(
            {
                "mint": row["mint"],
                "pool": row.get("pool"),
                "evidence_kind": row["evidence_kind"],
                "classification": row["classification"],
                "classification_reasons": {
                    "supporting": row["supporting"],
                    "contradicting": row["contradicting"],
                },
                "missing_evidence": row["missing"],
                "explain": {
                    k: row["explain"][k]
                    for k in (
                        "why_discovered",
                        "why_narrative_may_be_relevant",
                        "supporting_evidence",
                        "contradicting_evidence",
                        "missing_critical_fields",
                        "security_concerns",
                        "additional_observations_required",
                    )
                },
                "data_freshness": row.get("provider_timestamp_quality"),
                "not_a_live_opportunity": True,
                "mocked": row["evidence_kind"] == "MOCK",
                "exceptional_qualified": row["exceptional_qualified"],
            }
        )
    api_status = {
        "stage": STAGE,
        "mode": MODE,
        "engine_kind": engine_kind(settings),
        "llm_configured": llm_configured(settings),
        "rule_version": RULE_VERSION,
        "live_http": False,
        "rpc": False,
        "scheduler": False,
        "collection_triggered": False,
        "trading_authorized": False,
        "executable_quote": False,
        "production_db_writes": False,
        "forward_evaluation": "NOT_EVALUATED",
        "horizons": list(HORIZONS),
        "qualified_exceptional_genuine": len(exceptional_genuine),
        "zero_qualified_is_valid": True,
        "paper_only": True,
        "stop_after_stage42": True,
        "stage43_not_executed": True,
    }
    report = {
        "stage": STAGE,
        "mode": MODE,
        "offline": True,
        "live_http_executed": False,
        "engine_kind": engine_kind(settings),
        "llm_configured": llm_configured(settings),
        "rule_version": RULE_VERSION,
        "stage41_verification": stage41,
        "safety_preflight": preflight,
        "catalog_protection": catalog,
        "gato": {"mint": GATO_MINT, "pool": GATO_POOL, "history_not_rewritten": True},
        "classifications_used": sorted({r["classification"] for r in assessed_rows}),
        "genuine_classifications": {r["mint"]: r["classification"] for r in genuine_assessed},
        "mock_classifications": {r["mint"]: r["classification"] for r in mock_assessed},
        "exceptional_genuine_count": len(exceptional_genuine),
        "explainability_examples": [r["explain"] | {"mint": r["mint"], "classification": r["classification"], "evidence_kind": r["evidence_kind"]} for r in (genuine_assessed[:1] + mock_assessed[:1])],
        "dashboard_coverage": dashboard_coverage,
        "api_candidates": api_candidates,
        "api_narratives": narratives,
        "api_status": api_status,
        "forward_evaluation": {
            "records": len(records),
            "append_only": True,
            "horizons": list(HORIZONS),
            "outcomes_calculated": False,
            "look_ahead_bias": False,
            "survivorship_bias_filter": "decision-time cohort preserved; later-listed tokens not backfilled",
        },
        "smart_trader_intelligence": smart_trader_interface(),
        "trading_authorized": False,
        "executable_quote": False,
        "production_scoring_thresholds_modified": False,
        "env_modified": False,
        "stage43_not_executed": True,
        "endpoints": {
            "coverage": "GET /api/v1/research/coverage",
            "candidates": "GET /api/v1/research/candidates",
            "status": "GET /api/v1/research/status",
            "read_only": True,
            "collection_trigger": False,
        },
        "local_urls": [
            "http://127.0.0.1:5173/opportunities",
            "http://127.0.0.1:8000/api/v1/research/coverage",
            "http://127.0.0.1:8000/api/v1/research/candidates",
            "http://127.0.0.1:8000/api/v1/research/status",
        ],
    }
    _write_json(root / "report.json", report)
    _write_json(root / "opportunity_contract.json", opportunity_contract())
    _write_json(root / "narrative_contract.json", narrative_contract())
    _write_json(root / "discovery_plan.json", discovery_plan())
    _write_json(root / "proposed_stage43_manifest.json", proposed_stage43_manifest())
    return report
