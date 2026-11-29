"""Stage 39 liquidity evidence and scalable research foundation. PAPER_ONLY. Offline only."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.dexscreener_client import PAIR_LIMIT_PER_MINUTE, PROFILE_LIMIT_PER_MINUTE
from app.services.market_data_source_plan import paper_cost_assumptions, provider_endpoint_comparison
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, LIQUIDITY_NOTE, LIQUIDITY_SOURCE
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage36_provider_contract import historical_evaluation_gate
from app.services.stage37_gecko_observation import isolated_stage37_dir, isolated_stage37_ledger_path
from app.services.stage38_gecko_observation import isolated_stage38_dir, isolated_stage38_ledger_path, parse_iso
from app.timeutil import as_utc, utc_now

CLASS_PROVIDER = "PROVIDER_TIMESTAMPED"
CLASS_ONCHAIN = "ONCHAIN_SLOT_VERIFIED"
CLASS_INGEST = "INGEST_CLOCK_ONLY"
CLASS_MISSING = "MISSING"
CLASS_INVALID = "INVALID"
CHAIN_SOLANA = "solana"
EXPECTED_S37_TS = datetime(2026, 11, 23, 13, 55, 15, tzinfo=timezone.utc)
EXPECTED_S38_TS = datetime(2026, 11, 23, 19, 35, 16, tzinfo=timezone.utc)
# Research-only join window. Not paper_max_quote_age_seconds and not a production change.
PROPOSED_ALIGNMENT_TOLERANCE_SECONDS = 60.0
LIQ_TABLE = "stage39_liquidity_evidence"
CREATE_LIQ_SQL = f"""
CREATE TABLE IF NOT EXISTS {LIQ_TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_mint TEXT NOT NULL,
    chain TEXT NOT NULL,
    pool_address TEXT NOT NULL,
    liquidity_usd FLOAT,
    base_reserve TEXT,
    quote_reserve TEXT,
    provider TEXT NOT NULL,
    source_observation_time TEXT,
    retrieved_at TEXT,
    ingested_at TEXT,
    timestamp_provenance TEXT NOT NULL,
    identity_ok INTEGER NOT NULL,
    data_quality TEXT NOT NULL,
    missing_reasons TEXT,
    evidence_kind TEXT NOT NULL,
    classification TEXT NOT NULL,
    zero_explicitly_observed INTEGER NOT NULL DEFAULT 0
)
"""

FEATURE_CONTRACTS = (
    "token_age",
    "price_momentum",
    "volume_acceleration",
    "liquidity_growth",
    "market_cap_changes",
    "narrative_relevance",
    "security_confidence",
    "holder_concentration",
    "trading_activity",
)


def isolated_stage39_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage39_offline"


def isolated_stage39_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage39_dir()) / "stage39.db"


def isolated_engine(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_live_production_catalog(f"sqlite:///{path.as_posix()}"):
        raise RuntimeError("PRODUCTION_DB_WRITE_REQUIRED")
    url = f"sqlite:///{path.as_posix()}"
    engine = create_engine(url, future=True, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        conn.exec_driver_sql(CREATE_LIQ_SQL)
    return engine


def _json_load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _ledger_meta(path: Path, max_attempts: int) -> dict[str, Any]:
    if not path.exists():
        return {"present": False, "path": str(path)}
    record = IsolatedRequestLedger(path, max_attempts=max_attempts).load()
    payload = record.get("payload")
    first: dict[str, Any] = {}
    if isinstance(payload, dict) and isinstance(payload.get("data"), list) and payload["data"]:
        item = payload["data"][0]
        if isinstance(item, dict):
            first = item
    attrs = first.get("attributes") if isinstance(first.get("attributes"), dict) else {}
    return {
        "present": True,
        "path": str(path),
        "status": record.get("status"),
        "attempt_count": int(record.get("attempt_count") or 0),
        "max_attempts": record.get("max_attempts"),
        "http_status": record.get("http_status"),
        "url": record.get("url"),
        "trade_id": first.get("id"),
        "tx_hash": attrs.get("tx_hash"),
        "block_timestamp": attrs.get("block_timestamp"),
        "kind": attrs.get("kind"),
        "from_token_address": attrs.get("from_token_address"),
        "to_token_address": attrs.get("to_token_address"),
        "price_to_in_usd": attrs.get("price_to_in_usd"),
        "payload_omitted_from_report": True,
    }


def inspect_prior_evidence() -> dict[str, Any]:
    s34_report = _json_load(Path(__file__).resolve().parents[2] / "data" / "stage34_offline" / "report.json")
    s35_report = _json_load(Path(__file__).resolve().parents[2] / "data" / "stage35_offline" / "report.json")
    s36 = _json_load(Path(__file__).resolve().parents[2] / "data" / "stage36_offline" / "provider_contract.json")
    s37_report = _json_load(isolated_stage37_dir() / "report.json")
    s38_report = _json_load(isolated_stage38_dir() / "report.json")
    s34_ledger = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load() if isolated_stage34_ledger_path().exists() else {}
    s37 = _ledger_meta(isolated_stage37_ledger_path(), 1)
    s38 = _ledger_meta(isolated_stage38_ledger_path(), 1)
    ts37 = parse_iso(s37.get("block_timestamp"))
    ts38 = parse_iso(s38.get("block_timestamp"))
    return {
        "stage34": {
            "authorization_status": s34_report.get("authorization_status"),
            "approval_supplied": s34_report.get("approval_supplied"),
            "live_http_executed": s34_report.get("live_http_executed"),
            "attempt_count": s34_ledger.get("attempt_count"),
            "max_attempts": s34_ledger.get("max_attempts") or 2,
            "remaining_unspent": int(s34_ledger.get("attempt_count") or 0) < int(s34_ledger.get("max_attempts") or 2),
            "observation_time_source": (s34_report.get("observation") or {}).get("observation_time_source"),
            "liquidity_usd": (s34_report.get("observation") or {}).get("liquidity_usd"),
            "note": "INGEST_CLOCK_ONLY DexScreener liquidity is not attached to Gecko trades.",
        },
        "stage35": {"report_present": bool(s35_report), "live_http": s35_report.get("live_http_executed")},
        "stage36": {"contract_present": bool(s36), "offline": s36.get("offline")},
        "stage37": {
            **s37,
            "current_report_authorization_status": s37_report.get("authorization_status"),
            "official_confirmation_supplied": bool(s37_report.get("approval_supplied")),
            "preserved_timestamp_ok": ts37 == EXPECTED_S37_TS,
            "classification": "PROVIDER_TIMESTAMPED",
            "pool": GATO_POOL,
            "mint": GATO_MINT,
            "not_repeated": True,
            "not_backdated_to_official_confirmation": True,
        },
        "stage38": {
            **s38,
            "current_report_authorization_status": s38_report.get("authorization_status"),
            "official_confirmation_supplied": bool(s38_report.get("approval_supplied")),
            "preserved_timestamp_ok": ts38 == EXPECTED_S38_TS,
            "classification": "PROVIDER_TIMESTAMPED",
            "strictly_newer_than_stage37": bool(ts37 and ts38 and ts38 > ts37),
            "pool": GATO_POOL,
            "mint": GATO_MINT,
            "not_repeated": True,
            "not_backdated_to_official_confirmation": True,
        },
        "two_gecko_prints_necessary_condition": bool(ts37 and ts38 and ts38 > ts37),
        "sufficient_for_strategy_backtest": False,
        "stage34_remaining_get_spent": False,
        "live_http_this_stage": False,
    }


def classify_liquidity_evidence(record: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now = as_utc(now) or utc_now()
    reasons: list[str] = []
    mint = str(record.get("token_mint") or "").strip()
    chain = str(record.get("chain") or "").strip().lower()
    pool = str(record.get("pool_address") or "").strip()
    expected_mint = str(record.get("expected_mint") or mint).strip()
    expected_pool = str(record.get("expected_pool") or pool).strip()
    identity_ok = True
    if chain and chain != CHAIN_SOLANA:
        identity_ok = False
        reasons.append("wrong_chain")
    if expected_mint and mint and mint != expected_mint:
        identity_ok = False
        reasons.append("wrong_token")
    if expected_pool and pool and pool != expected_pool:
        identity_ok = False
        reasons.append("wrong_pool")
    if not mint or not pool or not chain:
        identity_ok = False
        reasons.append("incomplete_identity")

    source = record.get("source_observation_time")
    retrieved = record.get("retrieved_at")
    ingested = record.get("ingested_at")
    backfill = str(record.get("timestamp_backfill_source") or "")
    forbidden = {"retrieved_at", "ingested_at", "HTTP Date", "pairCreatedAt", "pool_created_at", "createdAt", "recorded_at"}
    provenance = str(record.get("timestamp_provenance") or "")
    if backfill in forbidden or provenance in forbidden:
        reasons.append("retrieval_used_as_observation_time")
    source_dt = parse_iso(source) if not isinstance(source, datetime) else as_utc(source)
    retrieved_dt = parse_iso(retrieved) if not isinstance(retrieved, datetime) else as_utc(retrieved)
    ingested_dt = parse_iso(ingested) if not isinstance(ingested, datetime) else as_utc(ingested)
    if source_dt is not None and retrieved_dt is not None and source_dt == retrieved_dt and provenance != CLASS_ONCHAIN:
        if record.get("claim_provider_clock"):
            reasons.append("retrieval_used_as_observation_time")
    if source_dt is not None and source_dt > now:
        reasons.append("future_timestamp")

    raw_liq = record.get("liquidity_usd")
    zero_explicit = bool(record.get("zero_explicitly_observed"))
    liq: float | None
    if raw_liq is None:
        liq = None
        if not zero_explicit:
            reasons.append("missing_liquidity")
    else:
        try:
            liq = float(raw_liq)
        except (TypeError, ValueError):
            liq = None
            reasons.append("invalid_liquidity")
        else:
            if math.isnan(liq) or math.isinf(liq) or liq < 0:
                reasons.append("invalid_liquidity")
                liq = None
            elif liq == 0 and not zero_explicit:
                reasons.append("zero_fill_without_explicit_observation")
                liq = None

    slot_verified = bool(record.get("onchain_slot_verified"))
    if (
        "retrieval_used_as_observation_time" in reasons
        or "future_timestamp" in reasons
        or "invalid_liquidity" in reasons
        or "zero_fill_without_explicit_observation" in reasons
        or not identity_ok
    ):
        classification = CLASS_INVALID
    elif liq is None:
        classification = CLASS_MISSING
    elif slot_verified and source_dt is not None:
        classification = CLASS_ONCHAIN
    elif source_dt is not None and "retrieval_used_as_observation_time" not in reasons:
        classification = CLASS_PROVIDER
    else:
        classification = CLASS_INGEST

    quality = classification
    if liq == 0 and zero_explicit and classification != CLASS_INVALID:
        quality = "ZERO_RESERVE_EXPLICIT"
    evidence_kind = str(record.get("evidence_kind") or "MOCK")
    if evidence_kind not in {"MOCK", "GENUINE_PROVIDER", "MOCK_TRANSPORT"}:
        evidence_kind = "MOCK"
    return {
        "token_mint": mint or None,
        "chain": chain or None,
        "pool_address": pool or None,
        "liquidity_usd": None if classification == CLASS_MISSING and not zero_explicit else liq,
        "base_reserve": record.get("base_reserve"),
        "quote_reserve": record.get("quote_reserve"),
        "provider": record.get("provider") or "unknown",
        "source_observation_time": source_dt,
        "retrieved_at": retrieved_dt,
        "ingested_at": ingested_dt or now,
        "timestamp_provenance": classification if classification != CLASS_MISSING else CLASS_MISSING,
        "identity_ok": identity_ok,
        "data_quality": quality,
        "missing_reasons": reasons,
        "evidence_kind": evidence_kind,
        "classification": classification,
        "zero_explicitly_observed": zero_explicit,
        "never_zero_filled_missing": True,
    }


def persist_liquidity(engine: Engine, classified: dict[str, Any], *, table: str | None = None) -> dict[str, Any]:
    table_name = table or LIQ_TABLE
    with engine.begin() as conn:
        dup = conn.execute(
            text(
                f"""SELECT id FROM {table_name}
                WHERE token_mint = :mint AND pool_address = :pool
                  AND provider = :provider
                  AND (source_observation_time = :obs OR (source_observation_time IS NULL AND :obs IS NULL))
                  AND (liquidity_usd = :liq OR (liquidity_usd IS NULL AND :liq IS NULL))
                LIMIT 1"""
            ),
            {
                "mint": classified["token_mint"],
                "pool": classified["pool_address"],
                "provider": classified["provider"],
                "obs": classified["source_observation_time"].isoformat() if isinstance(classified.get("source_observation_time"), datetime) else classified.get("source_observation_time"),
                "liq": classified.get("liquidity_usd"),
            },
        ).fetchone()
        if dup is not None:
            return {**classified, "duplicate": True, "duplicate_of": int(dup[0]), "validation_status": "DUPLICATE"}
        conn.execute(
            text(
                f"""INSERT INTO {table_name} (
                    token_mint, chain, pool_address, liquidity_usd, base_reserve, quote_reserve,
                    provider, source_observation_time, retrieved_at, ingested_at, timestamp_provenance,
                    identity_ok, data_quality, missing_reasons, evidence_kind, classification, zero_explicitly_observed
                ) VALUES (
                    :token_mint, :chain, :pool_address, :liquidity_usd, :base_reserve, :quote_reserve,
                    :provider, :source_observation_time, :retrieved_at, :ingested_at, :timestamp_provenance,
                    :identity_ok, :data_quality, :missing_reasons, :evidence_kind, :classification, :zero_explicitly_observed
                )"""
            ),
            {
                "token_mint": classified.get("token_mint"),
                "chain": classified.get("chain"),
                "pool_address": classified.get("pool_address"),
                "liquidity_usd": classified.get("liquidity_usd"),
                "base_reserve": None if classified.get("base_reserve") is None else str(classified.get("base_reserve")),
                "quote_reserve": None if classified.get("quote_reserve") is None else str(classified.get("quote_reserve")),
                "provider": classified.get("provider"),
                "source_observation_time": classified["source_observation_time"].isoformat() if isinstance(classified.get("source_observation_time"), datetime) else classified.get("source_observation_time"),
                "retrieved_at": classified["retrieved_at"].isoformat() if isinstance(classified.get("retrieved_at"), datetime) else classified.get("retrieved_at"),
                "ingested_at": classified["ingested_at"].isoformat() if isinstance(classified.get("ingested_at"), datetime) else classified.get("ingested_at"),
                "timestamp_provenance": classified.get("timestamp_provenance"),
                "identity_ok": 1 if classified.get("identity_ok") else 0,
                "data_quality": classified.get("data_quality"),
                "missing_reasons": json.dumps(classified.get("missing_reasons") or []),
                "evidence_kind": classified.get("evidence_kind"),
                "classification": classified.get("classification"),
                "zero_explicitly_observed": 1 if classified.get("zero_explicitly_observed") else 0,
            },
        )
    return {**classified, "duplicate": False, "validation_status": "ACCEPTED" if classified["classification"] != CLASS_INVALID else "INVALID"}


def align_price_and_liquidity(
    price: dict[str, Any],
    liquidity: dict[str, Any],
    *,
    proposed_tolerance_seconds: float = PROPOSED_ALIGNMENT_TOLERANCE_SECONDS,
) -> dict[str, Any]:
    reasons: list[str] = []
    same_chain = str(price.get("chain") or CHAIN_SOLANA).lower() == str(liquidity.get("chain") or "").lower()
    same_mint = str(price.get("token_mint") or "") == str(liquidity.get("token_mint") or "")
    same_pool = str(price.get("pair_address") or price.get("pool_address") or "") == str(
        liquidity.get("pool_address") or ""
    )
    if not same_chain:
        reasons.append("chain_mismatch")
    if not same_mint:
        reasons.append("mint_mismatch")
    if not same_pool:
        reasons.append("pool_mismatch")
    price_provider = str(price.get("provider_name") or price.get("provider") or "")
    liq_provider = str(liquidity.get("provider") or "")
    if price_provider == "geckoterminal" and liq_provider == "dexscreener":
        reasons.append("cross_provider_silent_attach_forbidden")
    liq_class = liquidity.get("classification") or classify_liquidity_evidence(liquidity)["classification"]
    if liq_class == CLASS_MISSING:
        reasons.append("liquidity_missing_not_attached")
    if liq_class == CLASS_INVALID:
        reasons.append("liquidity_invalid")
    p_ts = price.get("provider_observation_time")
    l_ts = liquidity.get("source_observation_time")
    p_dt = p_ts if isinstance(p_ts, datetime) else parse_iso(p_ts)
    l_dt = l_ts if isinstance(l_ts, datetime) else parse_iso(l_ts)
    if p_dt is None or l_dt is None:
        reasons.append("timestamp_provenance_incomplete")
    else:
        delta = abs((p_dt - l_dt).total_seconds())
        if delta > float(proposed_tolerance_seconds):
            reasons.append("timestamp_mismatch")
        if l_dt > p_dt:
            reasons.append("future_data_leakage")
    aligned = not reasons
    return {
        "aligned": aligned,
        "reasons": reasons,
        "same_chain": same_chain,
        "same_mint": same_mint,
        "same_pool": same_pool,
        "proposed_tolerance_seconds": proposed_tolerance_seconds,
        "production_thresholds_unchanged": True,
        "attached_liquidity_usd": liquidity.get("liquidity_usd") if aligned else None,
        "note": (
            "Proposed research join window only. Does not modify paper_max_quote_age_seconds. "
            "Liquidity at one time is not assumed valid at another. DexScreener liquidity is not "
            "silently joined to GeckoTerminal trades."
        ),
    }


def provider_capability_matrix() -> dict[str, Any]:
    comparison = provider_endpoint_comparison()
    costs = paper_cost_assumptions()
    return {
        "offline_only": True,
        "external_requests": False,
        "unknown_provider_pricing": "UNKNOWN",
        "unknown_gecko_rate_limit": "UNKNOWN",
        "sources": {
            "dexscreener_token_pairs": {
                "price_availability": True,
                "liquidity_availability": True,
                "timestamp_quality": CLASS_INGEST,
                "pair_identity_reliability": "mint list; must lock exact pairAddress",
                "historical_coverage": "current snapshot, not a trade tape",
                "request_efficiency": "one mint list can include extra pairs that must be rejected",
                "known_limitations": comparison["dexscreener_token_pairs"]["evidence"],
                "cost_information": {
                    "provider_pricing": "UNKNOWN",
                    "local_client_profile_limit_per_minute": PROFILE_LIMIT_PER_MINUTE,
                    "local_client_pair_limit_per_minute": PAIR_LIMIT_PER_MINUTE,
                    "note": "Local RateLimiter defaults are not a published DexScreener SLA.",
                },
                "authoritative_observation_timestamp": False,
            },
            "geckoterminal_trades": {
                "price_availability": True,
                "liquidity_availability": False,
                "timestamp_quality": CLASS_PROVIDER,
                "pair_identity_reliability": "pool path + relationship/orientation checks",
                "historical_coverage": "recent trades page, not a full archive in local adapters",
                "request_efficiency": "one GET per pool trades page",
                "known_limitations": comparison["geckoterminal_trades"]["evidence"],
                "cost_information": {"provider_pricing": "UNKNOWN", "rate_limit": "UNKNOWN"},
                "authoritative_observation_timestamp": True,
                "timestamp_field": "attributes.block_timestamp",
            },
            "geckoterminal_pool": {
                "price_availability": False,
                "liquidity_availability": True,
                "timestamp_quality": CLASS_INGEST,
                "pair_identity_reliability": "pool address on path",
                "historical_coverage": "current reserve_in_usd; pool_created_at is birth",
                "request_efficiency": "additional GET beyond trades",
                "known_limitations": comparison["geckoterminal_pool"]["evidence"],
                "cost_information": {"provider_pricing": "UNKNOWN", "rate_limit": "UNKNOWN"},
                "authoritative_observation_timestamp": False,
            },
            "solana_rpc_pool_reserves": {
                "price_availability": False,
                "liquidity_availability": True,
                "timestamp_quality": CLASS_ONCHAIN,
                "pair_identity_reliability": "decoded pool + vault mints vs tracked pair",
                "historical_coverage": "slot snapshot, not a reserve time series in Stage 39",
                "request_efficiency": "getMultipleAccounts + separate getBlockTime",
                "known_limitations": LIQUIDITY_NOTE,
                "cost_information": {"rpc_provider_pricing": "UNKNOWN", "local_retry_policy_exists": True},
                "source_id": LIQUIDITY_SOURCE,
                "stage39_rpc_executed": False,
            },
            "pumpswap_sdk_evidence": {
                "price_availability": False,
                "liquidity_availability": "virtual/on-chain reserves when decoded; UNKNOWN if accounts missing",
                "timestamp_quality": CLASS_ONCHAIN,
                "pair_identity_reliability": "program pool layout",
                "historical_coverage": "not a market tape",
                "request_efficiency": "no HTTP; RPC if separately authorized",
                "known_limitations": "SDK/layout research is not an executable quote or live collection.",
                "cost_information": {"provider_pricing": "UNKNOWN"},
                "stage39_sdk_collection": False,
            },
        },
        "paper_cost_assumptions_unchanged": {
            "paper_fee_bps": costs["paper_fee_bps"],
            "paper_slippage_bps": costs["paper_slippage_bps"],
        },
    }


def liquidity_contract() -> dict[str, Any]:
    return {
        "stage": 39,
        "mode": "PAPER_ONLY",
        "offline": True,
        "classifications": {
            CLASS_PROVIDER: "Parseable genuine source observation time with liquidity present. Retrieval is stored separately.",
            CLASS_ONCHAIN: "Reserves tied to a verified RPC slot / getBlockTime(slot). HTTP time is not the clock.",
            CLASS_INGEST: "Liquidity present but only retrieval/ingest clocks. Not a provider market clock.",
            CLASS_MISSING: "liquidity_usd is NULL. Never coerce to 0.",
            CLASS_INVALID: "Identity mismatch, future timestamp, retrieval used as observation time, or unusable liquidity value.",
        },
        "fields": [
            "token_mint",
            "chain",
            "pool_address",
            "liquidity_usd",
            "base_reserve",
            "quote_reserve",
            "provider",
            "source_observation_time",
            "retrieved_at",
            "ingested_at",
            "timestamp_provenance",
            "identity_validation",
            "data_quality",
            "missing_data_reasons",
        ],
        "zero_policy": "Explicit observed zero (empty pool) is ZERO_RESERVE_EXPLICIT. Missing stays NULL.",
        "alignment": {
            "require_same_chain_mint_pool": True,
            "proposed_tolerance_seconds": PROPOSED_ALIGNMENT_TOLERANCE_SECONDS,
            "production_paper_max_quote_age_seconds_unchanged": True,
            "no_silent_dex_to_gecko_join": True,
            "no_assume_liquidity_persists": True,
            "no_future_data_leakage": True,
        },
        "mock_vs_genuine": ["MOCK", "GENUINE_PROVIDER", "MOCK_TRANSPORT"],
    }


def feature_contracts() -> dict[str, Any]:
    features = {}
    for name in FEATURE_CONTRACTS:
        features[name] = {
            "missing_policy": "UNKNOWN",
            "lookahead_bias_prevented": True,
            "requires_provider_or_onchain_clock_for_strict_use": name
            in {"price_momentum", "volume_acceleration", "liquidity_growth", "market_cap_changes", "trading_activity", "token_age"},
            "scoring_thresholds_modified": False,
            "predictive_performance_claimed": False,
        }
    return {
        "features": features,
        "note": "Contracts only. No opportunity score changes. UNKNOWN when evidence is missing.",
    }


def sti_preparation() -> dict[str, Any]:
    return {
        "activated": False,
        "wallet_histories_collected": False,
        "future_requirements": [
            "historical_entries_and_exits",
            "realized_returns_after_costs",
            "holding_duration",
            "position_sizing",
            "winning_and_losing_trades",
            "risk_adjusted_performance",
            "survivorship_bias_controls",
            "insider_and_manipulation_risk_flags",
        ],
        "learning_goal": "Generalizable patterns, not blind copy-trading of public wallets.",
        "paper_only": True,
    }


def default_budget_limits() -> dict[str, Any]:
    return {
        "requests_per_minute": 10,
        "requests_per_hour": 120,
        "requests_per_day": 500,
        "max_concurrent_requests": 1,
        "per_provider": {"geckoterminal": 200, "dexscreener": 200, "solana_rpc": 0},
        "activated": False,
        "scheduler_started": False,
        "note": "Configurable future limits. Stage 39 does not collect live.",
    }


PRIORITY_ORDER = (
    "newly_discovered",
    "breaking_news_narrative",
    "unusual_volume",
    "missing_critical_evidence",
    "stale_high_priority",
    "liquidity_change",
    "watchlist",
    "security_assessment_available",
    "data_freshness",
)


def token_priority(token: dict[str, Any]) -> int:
    score = 0
    weights = {
        "newly_discovered": 1000,
        "breaking_news_narrative": 900,
        "unusual_volume": 800,
        "missing_critical_evidence": 850,
        "stale_high_priority": 750,
        "liquidity_change": 700,
        "watchlist": 400,
        "security_assessment_available": 50,
        "data_freshness": 100,
    }
    for key, weight in weights.items():
        if token.get(key):
            score += weight
    if token.get("already_collected"):
        score -= 5000
    return score


def plan_requests(
    tokens: list[dict[str, Any]],
    *,
    budget: dict[str, Any] | None = None,
    already_fingerprints: set[str] | None = None,
) -> dict[str, Any]:
    limits = budget or default_budget_limits()
    fingerprints = already_fingerprints or set()
    ranked = sorted(tokens, key=token_priority, reverse=True)
    selected: list[dict[str, Any]] = []
    suppressed = 0
    exhausted = False
    per_provider_used: dict[str, int] = {}
    day_cap = int(limits.get("requests_per_day") or 0)
    for token in ranked:
        fp = str(token.get("fingerprint") or token.get("mint") or "")
        if not fp or fp in fingerprints or token.get("already_collected"):
            suppressed += 1
            continue
        provider = str(token.get("provider") or "geckoterminal")
        provider_cap = int((limits.get("per_provider") or {}).get(provider, day_cap) or 0)
        used = per_provider_used.get(provider, 0)
        if len(selected) >= day_cap or used >= provider_cap:
            exhausted = True
            break
        selected.append({"mint": token.get("mint"), "pool": token.get("pool"), "provider": provider, "priority": token_priority(token), "reason": token.get("reason")})
        fingerprints.add(fp)
        per_provider_used[provider] = used + 1
    return {
        "requested": selected,
        "request_count": len(selected),
        "duplicate_suppressed": suppressed,
        "budget_exhausted": exhausted,
        "per_provider_used": per_provider_used,
        "candidates": len(tokens),
        "limits": {k: v for k, v in limits.items() if k != "note"},
        "live_collection": False,
        "simulated": True,
        "not_actual_provider_performance": True,
    }


def mock_universe(n: int) -> list[dict[str, Any]]:
    tokens: list[dict[str, Any]] = []
    for i in range(n):
        mint = f"MockMint{i:04d}{'x' * 20}"[:44]
        pool = f"MockPool{i:04d}{'y' * 20}"[:44]
        flags = {
            "newly_discovered": i % 17 == 0,
            "breaking_news_narrative": i % 23 == 0,
            "unusual_volume": i % 11 == 0,
            "missing_critical_evidence": i % 5 == 0,
            "stale_high_priority": i % 13 == 0,
            "liquidity_change": i % 19 == 0,
            "watchlist": i % 7 == 0,
            "security_assessment_available": i % 9 == 0,
            "data_freshness": i % 3 == 0,
            "already_collected": i % 29 == 0,
        }
        tokens.append(
            {
                "mint": mint,
                "pool": pool,
                "provider": "geckoterminal" if i % 2 == 0 else "dexscreener",
                "fingerprint": f"{mint}:{pool}",
                "reason": next((name for name in PRIORITY_ORDER if flags.get(name)), "watchlist"),
                **flags,
            }
        )
    return tokens


def simulate_workloads() -> dict[str, Any]:
    results = {}
    for n in (10, 100, 500):
        universe = mock_universe(n)
        plan = plan_requests(universe, budget=default_budget_limits())
        missing_critical = sum(1 for tok in universe if tok.get("missing_critical_evidence"))
        coverage = plan["request_count"] / n if n else 0
        results[str(n)] = {
            "universe": n,
            "request_count": plan["request_count"],
            "duplicate_suppressed": plan["duplicate_suppressed"],
            "budget_exhausted": plan["budget_exhausted"],
            "missing_critical_in_universe": missing_critical,
            "collection_coverage": coverage,
            "not_actual_provider_performance": True,
        }
    return {
        "workloads": results,
        "mocked_fixtures_only": True,
        "not_actual_provider_performance": True,
    }


def proposed_live_authorization_scope() -> dict[str, Any]:
    return {
        "phrase": "CONFIRM_STAGE40_BOUNDED_OFFLINE_AUTHORIZED_RESEARCH_COLLECTION",
        "mode": "PAPER_ONLY",
        "requires_exact_phrase": True,
        "max_http_get": 1,
        "providers_allowed": ["geckoterminal_pool_or_trades_TBD_by_stage40_spec"],
        "isolated_ledger": True,
        "reserve_before_dispatch": True,
        "no_retries": True,
        "no_redirects": True,
        "no_stage34_leftover_spend": True,
        "no_scheduler": True,
        "no_trading": True,
        "executable_quote": False,
        "inspect_existing_before_repeat": True,
    }


def run_stage39_research_foundation(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage39_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage39_db_path(root)
    if is_live_production_catalog(f"sqlite:///{db_path.as_posix()}"):
        raise RuntimeError("PRODUCTION_DB_WRITE_REQUIRED")
    prior = inspect_prior_evidence()
    engine = isolated_engine(db_path)
    now = utc_now()
    gecko_missing = classify_liquidity_evidence(
        {
            "token_mint": GATO_MINT,
            "chain": CHAIN_SOLANA,
            "pool_address": GATO_POOL,
            "expected_mint": GATO_MINT,
            "expected_pool": GATO_POOL,
            "liquidity_usd": None,
            "provider": "geckoterminal",
            "retrieved_at": now,
            "ingested_at": now,
            "timestamp_provenance": CLASS_MISSING,
            "evidence_kind": "GENUINE_PROVIDER",
        },
        now=now,
    )
    persist_liquidity(engine, gecko_missing)
    gate = historical_evaluation_gate(
        [
            {
                "token_mint": GATO_MINT,
                "pair_address": GATO_POOL,
                "provider_observation_time": EXPECTED_S37_TS,
                "provider_retrieved_at": EXPECTED_S37_TS + timedelta(seconds=144),
                "ingested_at": EXPECTED_S37_TS + timedelta(seconds=144),
                "observation_time_source": "PROVIDER_TIMESTAMP",
                "price_usd": 0.0018409155390548997,
                "liquidity_usd": None,
                "expected_mint": GATO_MINT,
                "expected_pair": GATO_POOL,
                "validation_status": "ACCEPTED",
            },
            {
                "token_mint": GATO_MINT,
                "pair_address": GATO_POOL,
                "provider_observation_time": EXPECTED_S38_TS,
                "provider_retrieved_at": EXPECTED_S38_TS + timedelta(seconds=294),
                "ingested_at": EXPECTED_S38_TS + timedelta(seconds=294),
                "observation_time_source": "PROVIDER_TIMESTAMP",
                "price_usd": 0.0018875271891279194,
                "liquidity_usd": None,
                "expected_mint": GATO_MINT,
                "expected_pair": GATO_POOL,
                "validation_status": "ACCEPTED",
            },
        ]
    )
    sim = simulate_workloads()
    matrix = provider_capability_matrix()
    contract = liquidity_contract()
    plan_doc = {
        "stage": 39,
        "mode": "PAPER_ONLY",
        "live_collection": False,
        "scheduler_started": False,
        "budget_limits": default_budget_limits(),
        "priority_order": list(PRIORITY_ORDER),
        "simulations": sim,
        "features": feature_contracts(),
        "sti": sti_preparation(),
        "proposed_stage40_authorization": proposed_live_authorization_scope(),
    }
    after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    report = {
        "stage": 39,
        "mode": "PAPER_ONLY",
        "offline_only": True,
        "live_http": False,
        "live_solana_rpc": False,
        "scheduler_started": False,
        "trading_authorized": False,
        "executable_quote": False,
        "orders_created": False,
        "wallet_operations": False,
        "stage34_remaining_get_spent": False,
        "safety_preflight": safety,
        "prior_evidence": prior,
        "liquidity_framework": contract,
        "gato_trade_liquidity": gecko_missing,
        "alignment_rules": contract["alignment"],
        "provider_capability_matrix_summary": {key: {"timestamp_quality": val.get("timestamp_quality"), "liquidity_availability": val.get("liquidity_availability"), "price_availability": val.get("price_availability")} for key, val in matrix["sources"].items()},
        "simulations": sim,
        "request_budget": default_budget_limits(),
        "features": feature_contracts(),
        "sti": sti_preparation(),
        "research_eligibility": {
            **gate,
            "sufficient_for_strategy_backtest": False,
            "liquidity_known_on_gecko_trades": False,
        },
        "proposed_stage40_authorization": proposed_live_authorization_scope(),
        "isolated_database": str(db_path),
        "catalog_before": before,
        "catalog_after": after,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes") and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "evaluated_at": utc_now().isoformat(),
    }
    engine.dispose()
    (root / "report.json").write_text(json.dumps(report, default=str, indent=2), encoding="utf-8")
    (root / "liquidity_contract.json").write_text(json.dumps(contract, default=str, indent=2), encoding="utf-8")
    (root / "provider_capability_matrix.json").write_text(json.dumps(matrix, default=str, indent=2), encoding="utf-8")
    (root / "collection_plan.json").write_text(json.dumps(plan_doc, default=str, indent=2), encoding="utf-8")
    report["isolated_report_path"] = str(root / "report.json")
    return report
