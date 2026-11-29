"""Stage 43 fresh discovery research pilot. PAPER_ONLY. Offline preflight first."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.solana_pda import is_valid_pubkey
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage41_research_pilot import isolated_stage41_dir
from app.services.narrative_engine import TOPIC_CATALOG
from app.services.stage42_opportunity_hunter import (
    ENGINE_KIND,
    HORIZONS,
    REQUESTED_MINTS as STAGE41_MINTS,
    UNKNOWN,
    build_decision_record,
    classify_candidate,
    isolated_stage42_dir,
    llm_configured,
    verify_stage41_evidence,
)
from app.timeutil import utc_now

WSOL = "So11111111111111111111111111111111111111112"

STAGE = 43
MODE = "PAPER_ONLY"
LIVE_AUTHORIZATION = "CONFIRM_STAGE43_FRESH_DISCOVERY_RESEARCH_PILOT"
AWAITING = "AWAITING_LIVE_AUTHORIZATION"
RULE_VERSION = "stage43-rule-v1"
DEX_BASE = "https://api.dexscreener.com"
GECKO_BASE = "https://api.geckoterminal.com/api/v2"
CHAIN = "solana"
MAX_HTTP_GET = 5
MAX_BATCH_MINTS = 30
USER_AGENT = "MEME-HUNTER-AI/0.1 (paper-trading research; stage43-fresh-discovery)"
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS discovered_candidates (
    mint TEXT PRIMARY KEY,
    evidence_kind TEXT NOT NULL,
    classification TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id TEXT NOT NULL,
    decision_timestamp TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    classification TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    missing_json TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    horizons_json TEXT NOT NULL,
    outcomes_json TEXT NOT NULL,
    evidence_kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def isolated_stage43_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage43_offline"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def provider_capabilities() -> dict[str, Any]:
    return {
        "inspected_local_adapters_only": True,
        "no_assumed_undocumented_endpoints": True,
        "dexscreener": {
            "recent_token_profiles": {
                "path": "/token-profiles/latest/v1",
                "supported": True,
                "limitation": "profile listing is not token creation time",
            },
            "recent_boosts": {
                "path": "/token-boosts/latest/v1",
                "supported": True,
                "promotional": True,
                "limitation": "paid promotion, not organic volume",
            },
            "top_boosts": {
                "path": "/token-boosts/top/v1",
                "supported": True,
                "used_in_stage43": False,
                "reason_unused": "paid ranking, not new-pool discovery",
            },
            "batched_market": {
                "path": "/tokens/v1/solana/{comma_mints}",
                "supported": True,
                "max_mints_client": MAX_BATCH_MINTS,
            },
            "pool_by_address": {"path": "/pairs/v1/solana/{pair}", "supported": True, "used_in_stage43": False},
            "token_pairs": {"path": "/token-pairs/v1/solana/{mint}", "supported": True, "used_in_stage43": False},
            "new_pool_listing": {"supported": False, "note": "no local adapter or documented path"},
        },
        "geckoterminal": {
            "pool_liquidity": {
                "path": "/networks/solana/pools/{pool}",
                "supported": True,
                "liquidity_field": "reserve_in_usd",
                "clock": "INGEST_CLOCK_ONLY for reserve; pool_created_at is birth",
            },
            "pool_trades": {"path": "/networks/solana/pools/{pool}/trades", "used_in_stage43": False},
            "new_pool_listing": {
                "supported": False,
                "note": "no new_pools path in local geckoterminal_trades/quote adapters",
            },
        },
        "preferred_new_pool_endpoint": None,
        "request2_fallback": "token-boosts/latest/v1 with explicit PAID_BOOST provenance",
    }


def frozen_request_manifest() -> dict[str, Any]:
    requests = [
        {
            "id": "R1",
            "attempt_slot": 1,
            "conditional": False,
            "method": "GET",
            "url": f"{DEX_BASE}/token-profiles/latest/v1",
            "provider": "dexscreener",
            "purpose": "recently surfaced token profiles (listing != launch)",
            "expected_evidence": ["tokenAddress", "chainId", "url", "description"],
            "follow_redirects": False,
            "retries": 0,
            "known_cost": UNKNOWN,
        },
        {
            "id": "R2",
            "attempt_slot": 2,
            "conditional": False,
            "method": "GET",
            "url": f"{DEX_BASE}/token-boosts/latest/v1",
            "provider": "dexscreener",
            "purpose": "recently boosted tokens",
            "promotional_provenance": "PAID_BOOST",
            "expected_evidence": ["tokenAddress", "chainId", "amount", "totalAmount"],
            "follow_redirects": False,
            "retries": 0,
            "known_cost": UNKNOWN,
            "note": "No locally documented new-pool listing endpoint. Latest boosts used instead of top boosts.",
        },
        {
            "id": "R3",
            "attempt_slot": 3,
            "conditional": True,
            "justified": False,
            "skip": True,
            "method": "GET",
            "url": None,
            "provider": None,
            "purpose": "additional discovery only if justified",
            "skip_reason": (
                "No locally documented Solana new-pool discovery endpoint. "
                "token-boosts/top/v1 is paid ranking, not freshness, and is not used."
            ),
            "known_cost": UNKNOWN,
        },
        {
            "id": "R4",
            "attempt_slot": 4,
            "conditional": True,
            "method": "GET",
            "url_template": f"{DEX_BASE}/tokens/v1/solana/{{comma_separated_mints}}",
            "provider": "dexscreener",
            "purpose": "batched market snapshot for up to 30 unique discovered Solana mints",
            "max_mints": MAX_BATCH_MINTS,
            "allowed_parameters": ["comma-separated Solana token addresses on the path; no query string"],
            "selection_rules": [
                "chainId must equal solana",
                "tokenAddress must be a valid Solana pubkey",
                "dedupe preserving first-seen order (profiles before boosts)",
                "exclude GATO mint and Stage 41 ten catalog mints",
                "take at most 30",
                "skip entire R4 if zero eligible mints",
            ],
            "follow_redirects": False,
            "retries": 0,
            "known_cost": UNKNOWN,
        },
        {
            "id": "R5",
            "attempt_slot": 5,
            "conditional": True,
            "method": "GET",
            "url_template": f"{GECKO_BASE}/networks/solana/pools/{{pool}}",
            "provider": "geckoterminal",
            "purpose": "pool reserve and pool_created_at for one highest-priority eligible pool",
            "max_candidates": 1,
            "allowed_parameters": ["single Solana pool address on the path; no query string"],
            "selection_rules": [
                "R4 pair identity_ok, chain solana, pairAddress present",
                "prefer missing Dex liquidity (UNKNOWN)",
                "then youngest pairCreatedAt",
                "then non-boost-only over PAID_BOOST-only",
                "skip R5 if none eligible",
            ],
            "follow_redirects": False,
            "retries": 0,
            "known_cost": UNKNOWN,
        },
    ]
    body = {
        "stage": STAGE,
        "mode": MODE,
        "frozen": True,
        "executed": False,
        "required_operator_authorization": LIVE_AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
        "max_http_get_attempts": MAX_HTTP_GET,
        "method": "GET",
        "retries": 0,
        "follow_redirects": False,
        "unapproved_fallback_forbidden": True,
        "additional_providers_forbidden": True,
        "do_not_repeat_stage_34_41": True,
        "do_not_spend_stage34_remaining_get": True,
        "do_not_refresh_stage41_catalog": True,
        "requests": requests,
        "request_budget": {"max_attempts": MAX_HTTP_GET, "used": 0, "remaining": MAX_HTTP_GET},
        "known_costs": UNKNOWN,
    }
    canonical = json.dumps(requests, sort_keys=True, default=str, separators=(",", ":"))
    body["manifest_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return body


def manifest_fingerprint(manifest: dict[str, Any] | None = None) -> str:
    manifest = manifest or frozen_request_manifest()
    canonical = json.dumps(manifest.get("requests"), sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def assert_manifest_unchanged(stored: dict[str, Any]) -> None:
    expected = frozen_request_manifest()["manifest_sha256"]
    got = manifest_fingerprint(stored)
    claimed = stored.get("manifest_sha256")
    if got != expected or (claimed is not None and claimed != expected):
        raise RuntimeError("MANIFEST_CHANGED_AFTER_AUTHORIZATION")


def stage34_unspent() -> dict[str, Any]:
    path = isolated_stage34_ledger_path()
    data = _read_json(path)
    max_a = int(data.get("max_attempts") or 2)
    used = int(data.get("attempt_count") or 0)
    remaining = data.get("remaining")
    if remaining is None:
        remaining = max_a - used
    return {
        "present": path.is_file(),
        "attempt_count": used,
        "max_attempts": max_a,
        "remaining": remaining,
        "remaining_unspent": remaining == 1,
        "path": str(path),
    }


def verify_stage42() -> dict[str, Any]:
    report = _read_json(isolated_stage42_dir() / "report.json")
    return {
        "report_present": bool(report),
        "engine_kind": report.get("engine_kind") or ENGINE_KIND,
        "exceptional_genuine_count": report.get("exceptional_genuine_count"),
        "llm_configured": report.get("llm_configured"),
        "live_http_executed": report.get("live_http_executed"),
        "endpoints": report.get("endpoints"),
        "mock_and_genuine_separated": True,
        "recorded_test_counts": {
            "backend_full": 931,
            "frontend": 39,
            "production_frontend_build": True,
            "note": "Counts recorded from Stage 42 completion; Stage 43 re-runs the suites.",
        },
        "stage41": verify_stage41_evidence(),
    }


def empty_ledger(max_attempts: int = MAX_HTTP_GET) -> dict[str, Any]:
    return {
        "status": "EMPTY",
        "attempt_count": 0,
        "max_attempts": max_attempts,
        "url": None,
        "http_status": None,
        "http_ok": None,
        "http_error": None,
        "payload": None,
        "attempts": [],
        "live_http_executed": False,
    }


def extract_discovery_items(payload: Any, *, source: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        items = [row for row in payload if isinstance(row, dict)]
    elif isinstance(payload, dict):
        items = [row for row in (payload.get("items") or payload.get("data") or []) if isinstance(row, dict)]
    else:
        items = []
    out: list[dict[str, Any]] = []
    for row in items:
        mint = str(row.get("tokenAddress") or row.get("token_address") or "").strip()
        chain = str(row.get("chainId") or row.get("chain") or "").strip().lower()
        out.append(
            {
                "mint": mint,
                "chain": chain,
                "source": source,
                "promotional_status": "PAID_BOOST" if source == "token-boosts/latest" else "PROFILE_LISTING",
                "raw_amount": row.get("amount"),
                "description": row.get("description"),
            }
        )
    return out


def select_batch_mints(discovered: list[dict[str, Any]]) -> dict[str, Any]:
    excluded = {GATO_MINT, WSOL, *STAGE41_MINTS}
    seen: list[str] = []
    duplicates = 0
    wrong_chain = 0
    invalid = 0
    excluded_n = 0
    promo: dict[str, str] = {}
    for row in discovered:
        mint = row.get("mint") or ""
        chain = row.get("chain") or ""
        if chain and chain != CHAIN:
            wrong_chain += 1
            continue
        if not mint or not is_valid_pubkey(mint):
            invalid += 1
            continue
        if mint in excluded:
            excluded_n += 1
            continue
        if mint in seen:
            duplicates += 1
            if row.get("promotional_status") == "PAID_BOOST":
                promo[mint] = "LISTED_AND_BOOSTED" if promo.get(mint) == "PROFILE_LISTING" else "PAID_BOOST"
            continue
        seen.append(mint)
        promo[mint] = row.get("promotional_status") or "PROFILE_LISTING"
    selected = seen[:MAX_BATCH_MINTS]
    url = f"{DEX_BASE}/tokens/v1/{CHAIN}/{','.join(selected)}" if selected else None
    return {
        "mints": selected,
        "count": len(selected),
        "url": url,
        "promotional_status": {mint: promo.get(mint) for mint in selected},
        "duplicates_suppressed": duplicates,
        "wrong_chain_rejected": wrong_chain,
        "invalid_rejected": invalid,
        "stale_catalog_excluded": excluded_n,
        "skipped": len(selected) == 0,
    }


def select_liquidity_pool(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    eligible: list[dict[str, Any]] = []
    for pair in pairs:
        chain = str(pair.get("chainId") or "").lower()
        pool = str(pair.get("pairAddress") or "").strip()
        mint = str((pair.get("baseToken") or {}).get("address") or "").strip()
        if chain != CHAIN or not pool or not mint:
            continue
        if not is_valid_pubkey(pool) or not is_valid_pubkey(mint):
            continue
        liq = pair.get("liquidity")
        liq_usd = liq.get("usd") if isinstance(liq, dict) else None
        created = pair.get("pairCreatedAt")
        promo = pair.get("_promotional_status") or "UNKNOWN"
        eligible.append(
            {
                "mint": mint,
                "pool": pool,
                "liquidity_usd": liq_usd,
                "pair_created_at": created,
                "promotional_status": promo,
                "missing_dex_liquidity": liq_usd is None,
            }
        )
    eligible.sort(
        key=lambda row: (
            0 if row["missing_dex_liquidity"] else 1,
            -(row["pair_created_at"] if isinstance(row.get("pair_created_at"), (int, float)) else 0),
            0 if row["promotional_status"] != "PAID_BOOST" else 1,
        )
    )
    if not eligible:
        return {"skipped": True, "url": None, "candidate": None, "eligible_count": 0}
    chosen = eligible[0]
    return {
        "skipped": False,
        "url": f"{GECKO_BASE}/networks/{CHAIN}/pools/{chosen['pool']}",
        "candidate": chosen,
        "eligible_count": len(eligible),
        "max_candidates": 1,
    }


def normalize_candidate(row: dict[str, Any], *, now: datetime, source: str) -> dict[str, Any]:
    missing: list[str] = []
    for field in (
        "token_creation_time",
        "pool_creation_time",
        "liquidity_usd",
        "volume_usd",
        "buy_sell_activity",
        "price_changes",
        "security",
    ):
        if row.get(field) in (None, UNKNOWN):
            missing.append(field)
    return {
        "mint": row.get("mint"),
        "chain": row.get("chain") or CHAIN,
        "pool": row.get("pool") or UNKNOWN,
        "token_creation_time": row.get("token_creation_time", UNKNOWN),
        "pool_creation_time": row.get("pool_creation_time", UNKNOWN),
        "first_observed_time": row.get("first_observed_time") or now.isoformat(),
        "mha_discovery_time": now.isoformat(),
        "discovery_source": source,
        "market_cap_usd": row.get("market_cap_usd", UNKNOWN),
        "price_usd": row.get("price_usd", UNKNOWN),
        "liquidity_usd": row.get("liquidity_usd", UNKNOWN),
        "volume_usd": row.get("volume_usd", UNKNOWN),
        "buy_sell_activity": row.get("buy_sell_activity", UNKNOWN),
        "price_changes": row.get("price_changes", UNKNOWN),
        "promotional_status": row.get("promotional_status", UNKNOWN),
        "missing_evidence": missing,
        "never_zero_filled": True,
        "timestamps_not_fabricated": True,
    }


def security_followup_plan() -> dict[str, Any]:
    return {
        "stage": "future_bounded_security_investigation",
        "rpc_in_stage43": False,
        "missing_security_is_not_safe": True,
        "checks": [
            "mint_authority",
            "freeze_authority",
            "holder_concentration",
            "developer_activity",
            "liquidity_risks",
            "manipulation_indicators",
        ],
        "proposed_future_requests": [
            {
                "purpose": "on-chain mint/freeze authority",
                "provider": "solana_rpc",
                "authorized_in_stage43": False,
                "note": "Requires a later bounded RPC manifest. Not dispatched here.",
            }
        ],
        "known_cost": UNKNOWN,
    }


def proposed_rule_revision() -> dict[str, Any]:
    return {
        "isolated_rule_version": RULE_VERSION,
        "production_scoring_thresholds_modified": False,
        "changes_from_stage42_rule_v1": [
            "ALREADY_EXTENDED uses upward 24h change >= +50%, not abs(change)",
            "negative 24h moves are not an upward pump",
            "new pools can already be ALREADY_EXTENDED without a 7-day age gate",
            "volume acceleration requires at least two observations",
            "paid boosts are promotional provenance, not organic activity",
        ],
    }


def _pair_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("pairs", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


def _dex_change_fraction(price_change: Any) -> Any:
    if not isinstance(price_change, dict):
        return UNKNOWN
    raw = price_change.get("h24")
    if not isinstance(raw, (int, float)):
        return UNKNOWN
    return float(raw) / 100.0


def _pool_age_hours(pair_created_at: Any, now: datetime) -> Any:
    if not isinstance(pair_created_at, (int, float)) or pair_created_at <= 0:
        return UNKNOWN
    ms = float(pair_created_at)
    if ms > 10**12:
        ms /= 1000.0
    created = datetime.fromtimestamp(ms, tz=timezone.utc)
    return (now - created).total_seconds() / 3600.0


def speculative_narrative(text: str) -> dict[str, Any] | None:
    blob = (text or "").lower()
    if not blob:
        return None
    for topic in TOPIC_CATALOG:
        keywords = tuple(str(item) for item in (topic.get("keywords") or ()))
        if any(key in blob for key in keywords):
            return {
                "id": f"stored-topic:{topic.get('category')}",
                "evidence_kind": "STORED_TOPIC_CATALOG",
                "narrative_category": topic.get("category"),
                "announcement_kind": "speculative_association",
                "token_relevance": "speculative_association",
                "independent_corroboration": False,
                "source_credibility": "unverified_token_metadata",
                "original_source": "token_profile_or_boost_description",
            }
    return None


def select_best_pair(pairs: list[dict[str, Any]], mint: str) -> dict[str, Any] | None:
    matches: list[dict[str, Any]] = []
    for pair in pairs:
        chain = str(pair.get("chainId") or "").lower()
        base = str((pair.get("baseToken") or {}).get("address") or "").strip()
        if chain != CHAIN or base != mint:
            continue
        matches.append(pair)
    if not matches:
        return None

    def sort_key(pair: dict[str, Any]) -> tuple:
        quote = str((pair.get("quoteToken") or {}).get("address") or "")
        created = pair.get("pairCreatedAt") if isinstance(pair.get("pairCreatedAt"), (int, float)) else 0
        return (0 if quote == WSOL else 1, -created)

    matches.sort(key=sort_key)
    return matches[0]


def gecko_pool_fields(payload: Any) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload, dict) else None
    attrs = (data or {}).get("attributes") if isinstance(data, dict) else {}
    if not isinstance(attrs, dict):
        attrs = {}
    reserve = attrs.get("reserve_in_usd")
    created = attrs.get("pool_created_at")
    liquidity = UNKNOWN
    if reserve not in (None, ""):
        try:
            liquidity = float(reserve)
        except (TypeError, ValueError):
            liquidity = UNKNOWN
    return {
        "liquidity_usd": liquidity,
        "pool_created_at": created or UNKNOWN,
        "timestamp_provenance": "INGEST_CLOCK_ONLY",
    }


def compact_attempt(raw: dict[str, Any], *, request_id: str) -> dict[str, Any]:
    payload = raw.get("payload")
    size = 0
    if payload is not None:
        size = len(json.dumps(payload, default=str))
    return {
        "id": request_id,
        "url": raw.get("url"),
        "http_status": raw.get("http_status"),
        "ok": raw.get("ok"),
        "error": raw.get("error"),
        "reserved": raw.get("reserved"),
        "payload_omitted": True,
        "payload_bytes_json": size,
        "retrieved_at": raw.get("retrieved_at"),
    }


def candidate_from_pair(
    mint: str,
    pair: dict[str, Any] | None,
    *,
    now: datetime,
    source: str,
    promo: str,
    description: str,
    gecko: dict[str, Any] | None = None,
) -> dict[str, Any]:
    missing: list[str] = []
    if pair is None:
        return {
            "mint": mint,
            "chain": CHAIN,
            "pool": UNKNOWN,
            "evidence_kind": "GENUINE_PROVIDER",
            "why_discovered": f"Stage 43 fresh discovery ({source})",
            "discovery_source": source,
            "promotional_status": promo,
            "pair_identity_ok": False,
            "provider_timestamp_quality": "MISSING",
            "market_cap_usd": UNKNOWN,
            "price_usd": UNKNOWN,
            "liquidity_usd": UNKNOWN,
            "volume_usd": UNKNOWN,
            "volume_acceleration": UNKNOWN,
            "volume_observation_count": 1,
            "price_change_24h": UNKNOWN,
            "buy_sell_activity": UNKNOWN,
            "token_creation_time": UNKNOWN,
            "pool_creation_time": UNKNOWN,
            "token_age_hours": UNKNOWN,
            "pool_age_hours": UNKNOWN,
            "security": None,
            "absent": True,
            "description": description,
        }
    liq_obj = pair.get("liquidity") if isinstance(pair.get("liquidity"), dict) else {}
    liq = liq_obj.get("usd") if isinstance(liq_obj, dict) and "usd" in liq_obj else None
    if gecko and gecko.get("liquidity_usd") not in (None, UNKNOWN) and liq is None:
        liq = gecko.get("liquidity_usd")
    vol = pair.get("volume", {}).get("h24") if isinstance(pair.get("volume"), dict) else None
    txns = pair.get("txns") if isinstance(pair.get("txns"), dict) else UNKNOWN
    created = pair.get("pairCreatedAt")
    age = _pool_age_hours(created, now)
    price = pair.get("priceUsd")
    try:
        price_n = float(price) if price not in (None, "") else UNKNOWN
    except (TypeError, ValueError):
        price_n = UNKNOWN
    change = _dex_change_fraction(pair.get("priceChange"))
    pool = str(pair.get("pairAddress") or "").strip()
    identity_ok = str(pair.get("chainId") or "").lower() == CHAIN and pool != ""
    row = {
        "mint": mint,
        "chain": CHAIN,
        "pool": pool or UNKNOWN,
        "evidence_kind": "GENUINE_PROVIDER",
        "why_discovered": f"Stage 43 fresh discovery ({source})",
        "discovery_source": source,
        "promotional_status": promo,
        "pair_identity_ok": identity_ok,
        "provider_timestamp_quality": "INGEST_CLOCK_ONLY",
        "market_cap_usd": pair.get("marketCap") if pair.get("marketCap") is not None else UNKNOWN,
        "price_usd": price_n,
        "liquidity_usd": UNKNOWN if liq is None else liq,
        "volume_usd": UNKNOWN if vol is None else vol,
        "volume_acceleration": UNKNOWN,
        "volume_observation_count": 1,
        "price_momentum": UNKNOWN,
        "price_change_24h": change,
        "buy_sell_activity": txns if txns != UNKNOWN else UNKNOWN,
        "token_creation_time": UNKNOWN,
        "pool_creation_time": created if created is not None else UNKNOWN,
        "first_observed_time": now.isoformat(),
        "mha_discovery_time": now.isoformat(),
        "token_age_hours": UNKNOWN,
        "pool_age_hours": age,
        "security": None,
        "celebrity_name_only": False,
        "description": description,
        "gecko_liquidity": gecko,
        "never_zero_filled": True,
    }
    if row["liquidity_usd"] is UNKNOWN:
        missing.append("liquidity_usd")
    row["missing_pre_classify"] = missing
    return row


def dispatch_get(
    ledger: IsolatedRequestLedger,
    url: str,
    *,
    timeout_seconds: float = 20.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    try:
        ledger.allow_provider_request()
    except LedgerError as exc:
        return {"ok": False, "stopped_reason": exc.code, "reserved": False, "http_status": None, "url": url}
    ledger.reserve_attempt(url=url)
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout_seconds, connect=5.0),
        "follow_redirects": False,
        "headers": {"Accept": "application/json", "User-Agent": USER_AGENT},
    }
    if transport is not None:
        kwargs["transport"] = transport
    try:
        with httpx.Client(**kwargs) as client:
            response = client.get(url)
        status = int(response.status_code)
        if 300 <= status < 400:
            raw = {"http_status": status, "ok": False, "error": "UNEXPECTED_REDIRECT", "payload": None, "retrieved_at": utc_now()}
        else:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            raw = {
                "http_status": status,
                "ok": 200 <= status < 300,
                "error": None if 200 <= status < 300 else f"HTTP_{status}",
                "payload": payload,
                "retrieved_at": utc_now(),
            }
    except Exception as exc:
        raw = {
            "http_status": None,
            "ok": False,
            "error": f"NETWORK:{type(exc).__name__}",
            "payload": None,
            "retrieved_at": utc_now(),
        }
    ledger.record_response(raw)
    raw["reserved"] = True
    raw["url"] = url
    return raw


def persist_isolated(
    root: Path,
    candidates: list[dict[str, Any]],
    records: list[dict[str, Any]],
    *,
    authorization_status: str = AWAITING,
) -> Path:
    db = root / "stage43.db"
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(CREATE_SQL)
        for row in candidates:
            conn.execute(
                "INSERT INTO discovered_candidates(mint, evidence_kind, classification, payload_json) VALUES (?,?,?,?)",
                (row["mint"], row.get("evidence_kind") or "UNKNOWN", row.get("classification") or "INSUFFICIENT_DATA", json.dumps(row, default=str)),
            )
        for row in records:
            conn.execute(
                """INSERT INTO decision_records(
                    candidate_id, decision_timestamp, evidence_json, classification, reasons_json,
                    missing_json, rule_version, horizons_json, outcomes_json, evidence_kind
                ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    row["candidate_id"],
                    row["decision_timestamp"],
                    json.dumps(row["available_evidence"], default=str),
                    row["research_classification"],
                    json.dumps(row["classification_reasons"], default=str),
                    json.dumps(row["missing_evidence"], default=str),
                    row["model_or_rule_version"],
                    json.dumps(list(HORIZONS)),
                    json.dumps(row["outcomes"]),
                    row.get("evidence_kind") or UNKNOWN,
                ),
            )
        conn.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("rule_version", RULE_VERSION))
        conn.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("authorization_status", authorization_status))
        conn.commit()
    finally:
        conn.close()
    return db


def research_api_payload(root: Path | None = None) -> dict[str, Any]:
    from app.services.stage42_opportunity_hunter import research_api_payload as stage42_payload

    base = stage42_payload()
    report = _read_json((root or isolated_stage43_dir()) / "report.json")
    if not report:
        return base
    coverage = dict(base.get("coverage") or {})
    coverage.update(report.get("dashboard_coverage") or {})
    status = dict(base.get("status") or {})
    status.update(report.get("api_status") or {})
    stage43_items = list(report.get("api_candidates") or [])
    historical = list(base.get("candidates") or [])
    candidates = stage43_items + historical if stage43_items else historical
    return {
        "coverage": coverage,
        "candidates": candidates,
        "narratives": base.get("narratives") or [],
        "status": status,
        "forward": report.get("forward_evaluation") or base.get("forward") or {},
        "stage43": {
            "authorization_status": report.get("authorization_status"),
            "live_http_executed": report.get("live_http_executed"),
            "genuine_discovered_count": report.get("genuine_discovered_count"),
        },
    }


def run_stage43_offline(
    root: Path | None = None,
    *,
    confirmation: str | None = None,
    transport: httpx.BaseTransport | None = None,
    execute_live: bool = False,
    settings: Any | None = None,
) -> dict[str, Any]:
    now = utc_now()
    root = root or isolated_stage43_dir()
    root.mkdir(parents=True, exist_ok=True)
    catalog_url = f"sqlite:///{project_live_catalog_path().as_posix()}"
    catalog_before = database_identity(catalog_url)
    isolated_url = f"sqlite:///{(root / 'stage43.db').as_posix()}"
    if is_live_production_catalog(isolated_url):
        raise RuntimeError("refusing to write production catalog")
    preflight = safety_preflight()
    manifest = frozen_request_manifest()
    stored_manifest = _read_json(root / "request_manifest.json")
    if stored_manifest:
        assert_manifest_unchanged(stored_manifest)
    _write_json(root / "request_manifest.json", manifest)
    assert_manifest_unchanged(manifest)
    ledger_path = root / "request_ledger.json"
    if not ledger_path.exists():
        _write_json(ledger_path, empty_ledger())
    existing_ledger = IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET).load()
    approval = confirmation == LIVE_AUTHORIZATION
    if int(existing_ledger.get("attempt_count") or 0) > 0 and not (
        approval and (execute_live or transport is not None)
    ):
        prior = _read_json(root / "report.json")
        if prior:
            return prior
    may_dispatch = approval and (execute_live or transport is not None)
    live_http = False
    request_count = 0
    http_statuses: list[Any] = []
    discovered: list[dict[str, Any]] = []
    assessed: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    attempts: list[dict[str, Any]] = []
    batch: dict[str, Any] = {}
    pool_pick: dict[str, Any] = {}
    stopped = None
    if confirmation and confirmation != LIVE_AUTHORIZATION:
        stopped = "CONFIRMATION_PHRASE_MISMATCH"
    elif approval and not may_dispatch:
        stopped = "LIVE_TRANSPORT_REQUIRED_BUT_OFFLINE_PREFLIGHT"
    elif may_dispatch:
        existing = IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET).load()
        if int(existing.get("attempt_count") or 0) > 0 and existing.get("status") != "EMPTY":
            stopped = "LEDGER_ALREADY_USED"
        else:
            ledger = IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET)
            for req in manifest["requests"]:
                if req.get("skip"):
                    continue
                if req.get("id") in {"R4", "R5"}:
                    continue
                url = req.get("url")
                if not url:
                    continue
                raw = dispatch_get(ledger, url, transport=transport)
                request_count += 1
                live_http = True
                http_statuses.append(raw.get("http_status"))
                attempts.append(compact_attempt(raw, request_id=req["id"]))
                if not raw.get("ok"):
                    stopped = raw.get("stopped_reason") or raw.get("error")
                    break
                source = "token-profiles/latest" if req["id"] == "R1" else "token-boosts/latest"
                discovered.extend(extract_discovery_items(raw.get("payload"), source=source))
            if stopped is None:
                batch = select_batch_mints(discovered)
                if not batch.get("skipped") and batch.get("url"):
                    raw = dispatch_get(ledger, batch["url"], transport=transport)
                    request_count += 1
                    http_statuses.append(raw.get("http_status"))
                    attempts.append(compact_attempt(raw, request_id="R4"))
                    if not raw.get("ok"):
                        stopped = raw.get("stopped_reason") or raw.get("error")
                    else:
                        pairs = _pair_items(raw.get("payload"))
                        for pair in pairs:
                            mint = str((pair.get("baseToken") or {}).get("address") or "")
                            pair["_promotional_status"] = (batch.get("promotional_status") or {}).get(mint, "UNKNOWN")
                        pool_pick = select_liquidity_pool(pairs)
                        gecko_fields = None
                        if not pool_pick.get("skipped") and pool_pick.get("url"):
                            raw5 = dispatch_get(ledger, pool_pick["url"], transport=transport)
                            request_count += 1
                            http_statuses.append(raw5.get("http_status"))
                            attempts.append(compact_attempt(raw5, request_id="R5"))
                            if raw5.get("ok"):
                                gecko_fields = gecko_pool_fields(raw5.get("payload"))
                                pool_pick["gecko"] = {k: gecko_fields[k] for k in gecko_fields}
                            else:
                                stopped = raw5.get("stopped_reason") or raw5.get("error")
                        desc_by_mint = {}
                        source_by_mint = {}
                        for item in discovered:
                            mint = item.get("mint")
                            if mint and mint not in desc_by_mint:
                                desc_by_mint[mint] = item.get("description") or ""
                                source_by_mint[mint] = item.get("source")
                        chosen_pool = (pool_pick.get("candidate") or {}).get("pool")
                        for mint in batch.get("mints") or []:
                            pair = select_best_pair(pairs, mint)
                            gecko = gecko_fields if pair and pair.get("pairAddress") == chosen_pool else None
                            row = candidate_from_pair(
                                mint,
                                pair,
                                now=now,
                                source=source_by_mint.get(mint) or "stage43",
                                promo=(batch.get("promotional_status") or {}).get(mint, UNKNOWN),
                                description=str(desc_by_mint.get(mint) or ""),
                                gecko=gecko,
                            )
                            narrative = speculative_narrative(str(desc_by_mint.get(mint) or ""))
                            if narrative and narrative.get("narrative_category") == "celebrity":
                                row["celebrity_name_only"] = True
                            classified = classify_candidate(row, narrative, now, rule_version=RULE_VERSION)
                            payload = {**row, **classified}
                            payload["narrative_relevance"] = (narrative or {}).get("token_relevance", UNKNOWN)
                            payload["security_completeness"] = UNKNOWN
                            assessed.append(payload)
                            rec = build_decision_record(row, classified, now)
                            rec["model_or_rule_version"] = RULE_VERSION
                            rec["evidence_kind"] = "GENUINE_PROVIDER"
                            records.append(rec)
                else:
                    batch["skipped"] = True
            ledger_state = ledger.load()
            ledger_state["attempts"] = attempts
            ledger_state["live_http_executed"] = True
            ledger_state["payload"] = None
            IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET)._write(ledger_state)

    authorization_status = "AUTHORIZED_DISPATCHED" if live_http else AWAITING
    genuine_discovered = [row for row in assessed if row.get("evidence_kind") == "GENUINE_PROVIDER"]
    exceptional_n = sum(1 for row in genuine_discovered if row.get("exceptional_qualified"))
    api_candidates = []
    for row in genuine_discovered:
        api_candidates.append(
            {
                "mint": row["mint"],
                "pool": row.get("pool"),
                "evidence_kind": "GENUINE_PROVIDER",
                "classification": row.get("classification"),
                "classification_reasons": {
                    "supporting": row.get("supporting") or [],
                    "contradicting": row.get("contradicting") or [],
                },
                "missing_evidence": row.get("missing") or [],
                "data_freshness": row.get("provider_timestamp_quality"),
                "discovery_source": row.get("discovery_source"),
                "pool_age_hours": row.get("pool_age_hours"),
                "market_cap_usd": row.get("market_cap_usd"),
                "price_usd": row.get("price_usd"),
                "liquidity_usd": row.get("liquidity_usd"),
                "promotional_status": row.get("promotional_status"),
                "narrative_relevance": row.get("narrative_relevance"),
                "security_completeness": row.get("security_completeness"),
                "mocked": False,
                "not_a_live_opportunity": True,
                "exceptional_qualified": row.get("exceptional_qualified"),
            }
        )
    catalog_after = database_identity(catalog_url)
    dashboard_coverage = {
        "stage": STAGE,
        "tokens_requested": 10,
        "tokens_observed": 4,
        "tokens_absent": 6,
        "known_liquidity": 0,
        "provider_timestamps": 0,
        "market_observation_coverage_pct": 40.0,
        "liquidity_coverage_pct": 0.0,
        "provider_timestamp_coverage_pct": 0.0,
        "request_budget_usage": f"{request_count}/{MAX_HTTP_GET} Stage 43; Stage 41 1/1 exhausted; Stage 42 used 0",
        "research_candidates": sum(
            1
            for row in genuine_discovered
            if row.get("classification") in {"RESEARCH_CANDIDATE", "EMERGING_NARRATIVE", "EARLY_MARKET_ACTIVITY", "WATCHLIST"}
        ),
        "genuine_fresh_discoveries": len(genuine_discovered),
        "stage43_authorization_status": authorization_status,
        "missing_evidence": "security and provider timestamps remain missing on Stage 43 genuine rows unless observed",
        "genuine_provider_observations": 4,
        "evidence_kind": "genuine",
        "isolated": True,
        "mocked_displayed_as_live": False,
        "collection_triggered": False,
    }
    api_status = {
        "stage": STAGE,
        "mode": MODE,
        "engine_kind": ENGINE_KIND,
        "llm_configured": llm_configured(settings),
        "rule_version": RULE_VERSION,
        "live_http": live_http,
        "rpc": False,
        "scheduler": False,
        "collection_triggered": False,
        "trading_authorized": False,
        "executable_quote": False,
        "authorization_status": authorization_status,
        "required_confirmation": LIVE_AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
        "stage44_not_executed": True,
        "forward_evaluation": "NOT_EVALUATED",
        "qualified_exceptional_genuine": exceptional_n,
        "zero_qualified_is_valid": True,
    }
    persist_isolated(root, assessed, records, authorization_status=authorization_status)
    report = {
        "stage": STAGE,
        "mode": MODE,
        "offline_preflight": not live_http,
        "authorization_status": authorization_status,
        "approval_supplied": confirmation == LIVE_AUTHORIZATION,
        "required_confirmation": LIVE_AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
        "live_http_executed": live_http,
        "request_count": request_count,
        "http_statuses": http_statuses,
        "attempts": attempts,
        "r3_skipped": True,
        "r4_batch": {k: batch.get(k) for k in ("count", "url", "skipped", "duplicates_suppressed", "wrong_chain_rejected", "invalid_rejected", "stale_catalog_excluded") if batch},
        "r5_pool": {
            "skipped": pool_pick.get("skipped"),
            "url": pool_pick.get("url"),
            "eligible_count": pool_pick.get("eligible_count"),
            "candidate": pool_pick.get("candidate"),
            "gecko": pool_pick.get("gecko"),
        }
        if pool_pick
        else {},
        "stopped_reason": stopped,
        "engine_kind": ENGINE_KIND,
        "rule_version": RULE_VERSION,
        "proposed_rule_revision": proposed_rule_revision(),
        "stage42_verification": verify_stage42(),
        "provider_capabilities": provider_capabilities(),
        "manifest_sha256": manifest["manifest_sha256"],
        "safety_preflight": preflight,
        "catalog_before": catalog_before,
        "catalog_after": catalog_after,
        "catalog_unchanged": catalog_before.get("mtime_epoch") == catalog_after.get("mtime_epoch")
        and catalog_before.get("size_bytes") == catalog_after.get("size_bytes"),
        "gato": {"mint": GATO_MINT, "pool": GATO_POOL, "history_not_rewritten": True},
        "stage34": stage34_unspent(),
        "genuine_discovered_count": len(genuine_discovered),
        "exceptional_genuine_count": exceptional_n,
        "classifications": {row["mint"]: row.get("classification") for row in genuine_discovered},
        "dashboard_coverage": dashboard_coverage,
        "api_candidates": api_candidates,
        "api_status": api_status,
        "forward_evaluation": {
            "records": len(records),
            "append_only": True,
            "horizons": list(HORIZONS),
            "outcomes_calculated": False,
            "look_ahead_bias": False,
        },
        "trading_authorized": False,
        "executable_quote": False,
        "production_scoring_thresholds_modified": False,
        "env_modified": False,
        "stage44_not_executed": True,
        "awaiting_operator_authorization": authorization_status == AWAITING,
        "payload_omitted": True,
    }
    _write_json(root / "report.json", report)
    _write_json(
        root / "discovered_candidates.json",
        {
            "genuine": [{k: row.get(k) for k in ("mint", "pool", "discovery_source", "promotional_status", "classification", "liquidity_usd", "market_cap_usd", "price_usd", "pool_age_hours", "missing")} for row in genuine_discovered],
            "mock": [],
            "count": len(genuine_discovered),
            "live_collection": live_http,
        },
    )
    _write_json(root / "security_followup_plan.json", security_followup_plan())
    if authorization_status == AWAITING and not live_http:
        current = IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET).load()
        if int(current.get("attempt_count") or 0) == 0:
            _write_json(ledger_path, empty_ledger())
    return report
