"""Stage 46 early-discovery research. PAPER_ONLY. No live HTTP or RPC."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.data_protection import database_identity, project_live_catalog_path
from app.services.stage43_fresh_discovery import isolated_stage43_dir, stage34_unspent
from app.services.stage45_wallet_preflight import isolated_stage45_dir
from app.services.token_account_ownership import AMM_PROGRAM_IDS

STAGE = 46
MODE = "PAPER_ONLY"
STATUS = "AWAITING_LIVE_AUTHORIZATION"
UNKNOWN = "UNKNOWN"
DECODER_VERSION = "stage46-review-v1"
PRIOR_DECODER_VERSION = "stage45-balance-delta-v1"
AUTHORIZATION = "CONFIRM_STAGE46_EARLY_DISCOVERY_RESEARCH_PILOT"
DEX_BASE = "https://api.dexscreener.com"
GECKO_BASE = "https://api.geckoterminal.com/api/v2"
JUPITER_V6 = "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"
QUOTE_MINTS = frozenset(
    {
        "So11111111111111111111111111111111111111112",
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
    }
)
LIFECYCLE_STATES = (
    "NEWLY_DISCOVERED",
    "VALIDATING_IDENTITY",
    "GATHERING_EVIDENCE",
    "EARLY_ACTIVITY",
    "ACCELERATING",
    "QUALIFIED_FOR_RESEARCH",
    "ALREADY_EXTENDED",
    "SECURITY_BLOCKED",
    "INSUFFICIENT_DATA",
    "EXPIRED",
)
TRANSITIONS = {
    "NEWLY_DISCOVERED": {"VALIDATING_IDENTITY"},
    "VALIDATING_IDENTITY": {"GATHERING_EVIDENCE", "SECURITY_BLOCKED", "INSUFFICIENT_DATA", "EXPIRED"},
    "GATHERING_EVIDENCE": {"EARLY_ACTIVITY", "INSUFFICIENT_DATA", "SECURITY_BLOCKED", "EXPIRED"},
    "EARLY_ACTIVITY": {"ACCELERATING", "ALREADY_EXTENDED", "INSUFFICIENT_DATA", "SECURITY_BLOCKED", "EXPIRED"},
    "ACCELERATING": {"QUALIFIED_FOR_RESEARCH", "ALREADY_EXTENDED", "SECURITY_BLOCKED", "INSUFFICIENT_DATA", "EXPIRED"},
    "QUALIFIED_FOR_RESEARCH": {"ALREADY_EXTENDED", "SECURITY_BLOCKED", "EXPIRED"},
    "ALREADY_EXTENDED": set(),
    "SECURITY_BLOCKED": set(),
    "INSUFFICIENT_DATA": {"GATHERING_EVIDENCE", "EXPIRED"},
    "EXPIRED": set(),
}
DECISIONS = (
    "WAIT",
    "MONITOR",
    "REJECT",
    "REQUEST_MORE_EVIDENCE",
    "PAPER_ENTRY_CANDIDATE",
    "PAPER_EXIT_CANDIDATE",
)
HORIZONS = ("5m", "15m", "1h", "6h", "24h", "7d")
NARRATIVE_CATEGORIES = (
    "celebrity_events",
    "political_events",
    "gaming_announcements",
    "entertainment_releases",
    "viral_internet_memes",
    "emerging_online_communities",
    "breaking_technology_news",
    "crypto_ecosystem",
    "major_sporting_events",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS decoder_review (
    signature TEXT PRIMARY KEY,
    swap_reconstructed INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lifecycle_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def isolated_stage46_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage46_offline"


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def _canonical_sha256(payload: dict[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "manifest_sha256"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _account_keys(message: dict[str, Any]) -> list[dict[str, Any]]:
    keys: list[dict[str, Any]] = []
    for row in message.get("accountKeys") or []:
        if isinstance(row, str):
            keys.append({"pubkey": row, "signer": None})
        elif isinstance(row, dict) and isinstance(row.get("pubkey"), str):
            keys.append({"pubkey": row["pubkey"], "signer": row.get("signer")})
    return keys


def _instructions(tx: dict[str, Any]) -> list[dict[str, Any]]:
    message = ((tx.get("transaction") or {}).get("message") or {})
    found: list[dict[str, Any]] = []
    for row in message.get("instructions") or []:
        if isinstance(row, dict):
            found.append(row)
    meta = tx.get("meta") if isinstance(tx.get("meta"), dict) else {}
    for group in meta.get("innerInstructions") or []:
        if not isinstance(group, dict):
            continue
        for row in group.get("instructions") or []:
            if isinstance(row, dict):
                found.append(row)
    return found


def _ui_amount(row: dict[str, Any]) -> float | None:
    amount = row.get("uiTokenAmount")
    if isinstance(amount, dict) and isinstance(amount.get("uiAmount"), (int, float)):
        return float(amount["uiAmount"])
    return None


def review_transaction(payload: dict[str, Any], original: dict[str, Any] | None = None) -> dict[str, Any]:
    """Revised reading of one stored jsonParsed transaction. Does not emit BUY or SELL."""

    tx = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    meta = tx.get("meta") if isinstance(tx.get("meta"), dict) else {}
    message = ((tx.get("transaction") or {}).get("message") or {})
    keys = _account_keys(message)
    fee_payer = keys[0]["pubkey"] if keys else UNKNOWN
    signers = [row["pubkey"] for row in keys if row.get("signer") is True]
    instructions = _instructions(tx)
    program_ids: list[str] = []
    parsed_types: list[str] = []
    for row in instructions:
        program_id = row.get("programId")
        if isinstance(program_id, str) and program_id not in program_ids:
            program_ids.append(program_id)
        parsed = row.get("parsed")
        if isinstance(parsed, dict) and isinstance(parsed.get("type"), str):
            parsed_types.append(parsed["type"])
    owners: dict[str, dict[str, str | float]] = {}
    for phase, sign in (("preTokenBalances", -1.0), ("postTokenBalances", 1.0)):
        for row in meta.get(phase) or []:
            if not isinstance(row, dict):
                continue
            owner = row.get("owner")
            mint = row.get("mint")
            if not isinstance(owner, str) or not isinstance(mint, str):
                continue
            slot = owners.setdefault(owner, {})
            amount = _ui_amount(row)
            previous = slot.get(mint, 0.0)
            if amount is None or previous == UNKNOWN:
                slot[mint] = UNKNOWN
            else:
                slot[mint] = float(previous) + sign * amount
    fee_payer_deltas = owners.get(fee_payer, {})
    other_signer_owns_tokens = any(owner in signers and owner != fee_payer for owner in owners)
    known_amm = [AMM_PROGRAM_IDS[item] for item in program_ids if item in AMM_PROGRAM_IDS]
    reasons: list[str] = []
    if fee_payer not in owners and owners:
        reasons.append("fee_payer_is_not_token_owner")
    if other_signer_owns_tokens:
        reasons.append("another_signer_owns_token_accounts")
    if any(value == UNKNOWN for value in fee_payer_deltas.values()):
        reasons.append("token_amount_unknown")
    non_quote = [mint for mint in fee_payer_deltas if mint not in QUOTE_MINTS]
    quote = [mint for mint in fee_payer_deltas if mint in QUOTE_MINTS]
    if not (len(non_quote) == 1 and len(quote) == 1):
        reasons.append("legs_not_both_owned_by_fee_payer")
    if any(item in program_ids for item in AMM_PROGRAM_IDS) or JUPITER_V6 in program_ids:
        if not any(kind in parsed_types for kind in ("swap",)):
            reasons.append("amm_or_router_instruction_unparsed")
    signature = ((tx.get("transaction") or {}).get("signatures") or [UNKNOWN])[0]
    return {
        "signature": signature,
        "decoder_version": DECODER_VERSION,
        "prior_decoder_version": PRIOR_DECODER_VERSION,
        "original_decoder": original or {},
        "revised_direction": UNKNOWN,
        "trade": False,
        "swap_reconstructed": False,
        "reasons": reasons,
        "fee_payer": fee_payer,
        "signers": signers,
        "fee_payer_is_signer": fee_payer in signers,
        "other_signer_owns_token_accounts": other_signer_owns_tokens,
        "fee_lamports": meta.get("fee") if isinstance(meta.get("fee"), int) else UNKNOWN,
        "native_sol_delta_lamports": _native_delta(meta, keys, fee_payer),
        "account_rent": UNKNOWN,
        "create_account_count": parsed_types.count("createAccount"),
        "close_account_count": parsed_types.count("closeAccount"),
        "wsol_present": "So11111111111111111111111111111111111111112" in {
            mint for deltas in owners.values() for mint in deltas
        },
        "wsol_wrap_or_unwrap": UNKNOWN,
        "usdc_owned_by_fee_payer": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v" in fee_payer_deltas,
        "known_amm_programs": known_amm,
        "jupiter_router_present": JUPITER_V6 in program_ids,
        "jupiter_instruction_layout": "UNSUPPORTED",
        "address_lookup_tables": len(message.get("addressTableLookups") or []),
        "loaded_addresses_present": isinstance(meta.get("loadedAddresses"), dict),
        "inner_instruction_count": len(instructions),
        "quote_usd": UNKNOWN,
        "fee_usd": UNKNOWN,
    }


def _native_delta(meta: dict[str, Any], keys: list[dict[str, Any]], wallet: str) -> int | str:
    pubkeys = [row["pubkey"] for row in keys]
    if wallet not in pubkeys:
        return UNKNOWN
    index = pubkeys.index(wallet)
    pre = meta.get("preBalances")
    post = meta.get("postBalances")
    if not isinstance(pre, list) or not isinstance(post, list):
        return UNKNOWN
    if index >= len(pre) or index >= len(post):
        return UNKNOWN
    if not isinstance(pre[index], int) or not isinstance(post[index], int):
        return UNKNOWN
    return post[index] - pre[index]


def review_stored_stage45(rpc_dir: Path | None = None) -> dict[str, Any]:
    """Read the completed Stage 45 payloads. Does not write that directory."""

    rpc_dir = rpc_dir or (isolated_stage45_dir() / "rpc")
    live = _read_json(isolated_stage45_dir() / "live_report.json")
    originals = {row.get("signature"): row for row in live.get("events") or [] if isinstance(row, dict)}
    reviews: list[dict[str, Any]] = []
    for path in sorted(rpc_dir.glob("S2-*.json")):
        payload = _read_json(path)
        if not isinstance(payload, dict):
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        tx = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        signature = ((tx.get("transaction") or {}).get("signatures") or [None])[0]
        reviewed = review_transaction(payload, originals.get(signature))
        reviewed["evidence_path"] = str(path)
        reviewed["evidence_sha256"] = digest
        reviews.append(reviewed)
    return {
        "decoder_version": DECODER_VERSION,
        "prior_decoder_preserved": True,
        "transactions": len(reviews),
        "verified_reconstructed_swaps": sum(1 for row in reviews if row["swap_reconstructed"]),
        "forced_buy_or_sell": False,
        "profitability": UNKNOWN,
        "reviews": reviews,
        "conclusion": "Genuine swaps cannot be reconstructed from the stored evidence.",
    }


def classify_listing(row: dict[str, Any]) -> dict[str, Any]:
    """Separate a creation clock from a profile, boost, or listing clock."""

    created = row.get("token_created_at")
    profiled = row.get("profiled_at")
    boosted = row.get("boosted") is True
    if created:
        kind = "CREATION_TIME_PRESENT"
    elif profiled or boosted:
        kind = "PROMOTED_OR_RECENTLY_LISTED"
    else:
        kind = "CREATION_TIME_UNKNOWN"
    return {
        "kind": kind,
        "genuinely_new": False if kind != "CREATION_TIME_PRESENT" else UNKNOWN,
        "boost_is_not_creation": True,
        "profile_is_not_creation": True,
    }


def _recorded_provider_labels(providers: dict[str, Any], *, collected: bool) -> dict[str, Any]:
    """Show the stored Stage 46 result in the live label. Do not rewrite the frozen contract."""

    if not collected:
        return providers
    shown = dict(providers)
    for key in ("geckoterminal_new_pools", "geckoterminal_multi_pools"):
        current = dict(shown.get(key) or {})
        current.update(
            {
                "coverage": "LIVE_RESPONSE_RECORDED",
                "live_endpoint_verified": True,
                "historical_contract_file": "unchanged",
                "reason": "Stored Stage 46 responses recorded this endpoint. The frozen discovery contract was not rewritten.",
            }
        )
        shown[key] = current
    return shown


def provider_coverage() -> dict[str, Any]:
    return {
        "pump_fun_new_tokens": {"coverage": "UNSUPPORTED", "reason": "Program id is local. No new-token list client is in the repository."},
        "pumpswap_new_pools": {"coverage": "UNSUPPORTED", "reason": "Program id and pool layout are local. No new-pool feed is implemented."},
        "raydium_new_pools": {"coverage": "UNSUPPORTED", "reason": "Program ids only. No Raydium new-pool client."},
        "meteora_new_pools": {"coverage": "UNSUPPORTED", "reason": "Program ids only. No Meteora new-pool client."},
        "geckoterminal_new_pools": {
            "coverage": "DOCUMENTED_NOT_LIVE_VERIFIED",
            "live_endpoint_verified": False,
            "path": "https://api.geckoterminal.com/api/v2/networks/solana/new_pools",
            "reason": "Offline parser exists for the documented new-pool index. The public endpoint has not been called.",
        },
        "geckoterminal_multi_pools": {
            "coverage": "DOCUMENTED_NOT_LIVE_VERIFIED",
            "live_endpoint_verified": False,
            "path": "https://api.geckoterminal.com/api/v2/networks/solana/pools/multi/{addresses}",
            "reason": "Offline batch parser exists for exact pool addresses. The public endpoint has not been called.",
        },
        "geckoterminal_known_pool": {"coverage": "VERIFIED_CLIENT", "path": f"{GECKO_BASE}/networks/solana/pools/{{pool}}"},
        "dexscreener_recent_profiles": {
            "coverage": "VERIFIED_CLIENT",
            "path": f"{DEX_BASE}/token-profiles/latest/v1",
            "clock": "profile time, not token creation",
        },
        "dexscreener_boosts": {
            "coverage": "VERIFIED_CLIENT",
            "path": f"{DEX_BASE}/token-boosts/latest/v1",
            "means": "paid or promoted attention, not organic activity and not creation",
        },
        "dexscreener_token_batch": {
            "coverage": "VERIFIED_CLIENT",
            "path": f"{DEX_BASE}/tokens/v1/solana/{{mints}}",
            "means": "market fields for known mints",
        },
    }


def assess_narrative(row: dict[str, Any]) -> dict[str, Any]:
    matched = bool(row.get("name_matches_topic"))
    official = row.get("official_affiliation_evidence") is True
    sources = [item for item in row.get("sources") or [] if isinstance(item, dict)]
    paid = any(item.get("paid_promotion") is True for item in sources)
    organic = any(item.get("organic") is True for item in sources)
    return {
        "category": row.get("category") if row.get("category") in NARRATIVE_CATEGORIES else UNKNOWN,
        "publication_time": row.get("published_at") or UNKNOWN,
        "discovery_time": row.get("discovered_at") or UNKNOWN,
        "source_credibility": row.get("source_credibility") or UNKNOWN,
        "independent_corroboration": len({item.get("source") for item in sources if item.get("source")}) >= 2,
        "freshness": row.get("freshness") or UNKNOWN,
        "token_relevance": row.get("token_relevance") or UNKNOWN,
        "promotion": "PAID" if paid else "ORGANIC" if organic and not paid else UNKNOWN,
        "name_match": matched,
        "official_affiliation": official,
        "name_match_is_not_affiliation": True,
    }


def transition(state: dict[str, Any], target: str, reason: str, at: str) -> dict[str, Any]:
    current = str(state.get("status") or "")
    if not reason or not at:
        raise ValueError("transition requires a reason and timestamp")
    if target not in TRANSITIONS.get(current, set()):
        raise ValueError(f"illegal transition {current} -> {target}")
    if current == "SECURITY_BLOCKED":
        raise ValueError("security blocker cannot be overridden")
    history = list(state.get("history") or [])
    history.append({"from": current, "to": target, "reason": reason, "at": at})
    return {**state, "status": target, "history": history, "profitable_assumed": False}


def assess_acceleration(points: list[dict[str, Any]]) -> dict[str, Any]:
    if len(points) < 2 or len({point.get("at") for point in points}) < 2:
        return {"established": False, "value": UNKNOWN, "reason": "single_snapshot"}
    if any(point.get("value") in (None, UNKNOWN) for point in points):
        return {"established": False, "value": UNKNOWN, "reason": "missing_value"}
    ordered = sorted(points, key=lambda point: str(point.get("at")))
    first = ordered[0]["value"]
    last = ordered[-1]["value"]
    return {
        "established": True,
        "increased": last > first,
        "observations": len(ordered),
        "value": last - first,
    }


def assess_opportunity(evidence: dict[str, Any]) -> dict[str, Any]:
    blocked = evidence.get("security_blocked") is True
    return {
        "potential_upside": UNKNOWN,
        "downside_risk": "critical_security" if blocked else UNKNOWN,
        "evidence_confidence": UNKNOWN if evidence.get("missing") else evidence.get("confidence", UNKNOWN),
        "research_readiness": "SECURITY_BLOCKED" if blocked else "NOT_READY",
        "narrative_can_override_security": False,
        "trader_activity_can_override_security": False,
        "score_is_not_probability": True,
        "production_thresholds_changed": False,
    }


def momentum_features() -> dict[str, str]:
    names = (
        "token_age",
        "pool_age",
        "volume_acceleration",
        "unique_participants",
        "buy_sell_activity",
        "liquidity_growth",
        "market_cap",
        "price_acceleration",
        "holder_concentration",
        "developer_activity",
        "smart_trader_participation",
        "narrative_relevance",
    )
    return {name: "requires_at_least_two_time_aligned_observations_or_UNKNOWN" for name in names}


def research_decision(evidence: dict[str, Any]) -> dict[str, Any]:
    """Research decision only. No paper or live order is created."""

    snapshot = json.loads(json.dumps(evidence, default=str))
    base = {
        "evidence": snapshot,
        "order_placed": False,
        "trading_authorized": False,
        "score_is_not_probability": True,
    }
    if evidence.get("security_blocked") is True:
        return {**base, "decision": "REJECT", "reason": "security_blocker"}
    if evidence.get("already_extended") is True:
        return {**base, "decision": "REJECT", "reason": "already_extended"}
    if evidence.get("missing"):
        return {**base, "decision": "REQUEST_MORE_EVIDENCE", "reason": "missing_critical_evidence"}
    observations = int(evidence.get("observations") or 0)
    if evidence.get("qualified") is True and observations >= 2 and evidence.get("security_blocked") is not True:
        kind = "PAPER_EXIT_CANDIDATE" if evidence.get("open_position") is True else "PAPER_ENTRY_CANDIDATE"
        return {**base, "decision": kind, "reason": "research_candidate_only"}
    if observations >= 2:
        return {**base, "decision": "MONITOR", "reason": "enough_to_watch_not_enough_to_qualify"}
    return {**base, "decision": "WAIT", "reason": "default_wait"}


def record_forward_outcome(decision: dict[str, Any], horizon: str, outcome: dict[str, Any]) -> dict[str, Any]:
    if horizon not in HORIZONS:
        raise ValueError("unsupported horizon")
    recorded_at = str(outcome.get("recorded_at") or "")
    decided_at = str(decision.get("decided_at") or "")
    if not recorded_at or not decided_at or recorded_at <= decided_at:
        raise ValueError("lookahead")
    return {
        "horizon": horizon,
        "decided_at": decided_at,
        "recorded_at": recorded_at,
        "return": UNKNOWN,
        "fees": outcome.get("fees", UNKNOWN),
        "slippage": outcome.get("slippage", UNKNOWN),
        "liquidity_constraint": outcome.get("liquidity_constraint", UNKNOWN),
        "failed_token": outcome.get("failed_token", UNKNOWN),
        "missing_observation": outcome.get("missing_observation", True),
        "invented_history": False,
    }


def plan_collection(events: list[dict[str, Any]], *, budget: int, seen: set[tuple[str, str]], failures: dict[str, int]) -> dict[str, Any]:
    planned: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for event in events:
        provider = str(event.get("provider") or "")
        endpoint = str(event.get("endpoint") or "")
        key = (provider, endpoint)
        if failures.get(provider, 0) >= 3:
            skipped.append({"endpoint": endpoint, "reason": "circuit_open"})
            continue
        if key in seen or key in {(row["provider"], row["endpoint"]) for row in planned}:
            skipped.append({"endpoint": endpoint, "reason": "duplicate"})
            continue
        if event.get("stale") is True:
            skipped.append({"endpoint": endpoint, "reason": "stale"})
            continue
        if len(planned) >= budget:
            skipped.append({"endpoint": endpoint, "reason": "budget"})
            continue
        planned.append({"provider": provider, "endpoint": endpoint, "executed": False})
    return {
        "requests": planned,
        "skipped": skipped,
        "executed": False,
        "scheduling_enabled": False,
        "live_collection": False,
    }


def campaign_manifest() -> dict[str, Any]:
    body = {
        "stage": STAGE,
        "status": STATUS,
        "executed": False,
        "dispatched": False,
        "mode": MODE,
        "trading_authorized": False,
        "duration": "one profile pass, one paid-boost pass, and one repeated market batch 15 minutes later",
        "selection_rule": "Solana mints present in profiles, absent from boosts, sorted by address, first 5. Creation time remains UNKNOWN.",
        "known_cost": UNKNOWN,
        "do_not_spend_stage34_or_stage43_or_stage45": True,
        "requests": [
            {
                "id": "R1",
                "method": "GET",
                "url": f"{DEX_BASE}/token-profiles/latest/v1",
                "limit": 1,
                "known_cost": UNKNOWN,
                "evidence": "recent profiles, not verified new launches",
            },
            {
                "id": "R2",
                "method": "GET",
                "url": f"{DEX_BASE}/token-boosts/latest/v1",
                "limit": 1,
                "known_cost": UNKNOWN,
                "evidence": "paid or promoted attention",
            },
            {
                "id": "R3",
                "method": "GET",
                "url": f"{DEX_BASE}/tokens/v1/solana/{{up_to_5_mints}}",
                "limit": 1,
                "known_cost": UNKNOWN,
                "evidence": "first market snapshot for the selected mints",
            },
            {
                "id": "R4",
                "method": "GET",
                "url": f"{DEX_BASE}/tokens/v1/solana/{{same_5_mints}}",
                "limit": 1,
                "known_cost": UNKNOWN,
                "evidence": "second snapshot at least 15 minutes later; not a duplicate of R3",
            },
        ],
        "max_requests": 4,
        "unsupported_in_this_campaign": [
            "pump.fun new-token feed",
            "pumpswap new-pool feed",
            "raydium new-pool feed",
            "meteora new-pool feed",
            "geckoterminal new-pool index",
            "security account RPC",
        ],
        "expected_evidence": [
            "profile clock",
            "paid-boost separation",
            "two market snapshots or UNKNOWN",
            "creation time UNKNOWN",
            "security UNKNOWN",
            "narrative relevance UNKNOWN",
        ],
        "required_operator_authorization": AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
    }
    body["manifest_sha256"] = _canonical_sha256(body)
    return body


def _freeze_prior() -> dict[str, Any]:
    stage45 = _read_json(isolated_stage45_dir() / "request_ledger.json")
    stage43 = _read_json(isolated_stage43_dir() / "request_ledger.json")
    return {
        "stage45_attempt_count": stage45.get("attempt_count"),
        "stage45_status": stage45.get("status"),
        "stage43_attempt_count": stage43.get("attempt_count"),
        "stage34_remaining_unspent": stage34_unspent().get("remaining_unspent"),
    }


def dispatch_stage46_campaign(confirmation: str, *, root: Path | None = None) -> dict[str, Any]:
    """Stage 46 never dispatches. The confirmation phrase is not authorization to collect."""

    del confirmation, root
    raise RuntimeError("AWAITING_LIVE_AUTHORIZATION")


def run_stage46_offline(root: Path | None = None, *, execute_live: bool = False) -> dict[str, Any]:
    if execute_live:
        raise RuntimeError("AWAITING_LIVE_AUTHORIZATION")
    root = root or isolated_stage46_dir()
    if root.resolve() == project_live_catalog_path().resolve().parent:
        raise RuntimeError("refusing to write beside the production catalog")
    catalog_url = f"sqlite:///{project_live_catalog_path().as_posix()}"
    before = database_identity(catalog_url)
    frozen = _freeze_prior()
    stage45_rpc = isolated_stage45_dir() / "rpc"
    before_rpc = {path.name: path.stat().st_mtime_ns for path in stage45_rpc.glob("*.json")} if stage45_rpc.is_dir() else {}
    review = review_stored_stage45(stage45_rpc)
    sample = transition(
        {"candidate_id": "NONE", "status": "NEWLY_DISCOVERED", "evidence_kind": "MOCK", "history": []},
        "VALIDATING_IDENTITY",
        "identity is not yet verified",
        "2026-11-26T00:00:00+00:00",
    )
    decision = research_decision({"missing": ["liquidity", "security", "creation_time"], "security_blocked": False})
    decision["candidate_id"] = "NONE"
    decision["decided_at"] = "2026-11-26T00:00:00+00:00"
    decision["evidence_kind"] = "MOCK"
    manifest = campaign_manifest()
    ledger = {
        "stage": STAGE,
        "status": "RESERVED",
        "dispatched": False,
        "attempt_count": 0,
        "max_attempts": manifest["max_requests"],
        "manifest_sha256": manifest["manifest_sha256"],
        "live_http": False,
        "known_cost": UNKNOWN,
    }
    after_frozen = _freeze_prior()
    if after_frozen != frozen:
        raise RuntimeError("prior stage evidence changed during Stage 46 preflight")
    after_rpc = {path.name: path.stat().st_mtime_ns for path in stage45_rpc.glob("*.json")} if stage45_rpc.is_dir() else {}
    if after_rpc != before_rpc:
        raise RuntimeError("Stage 45 RPC evidence changed during Stage 46 preflight")
    after = database_identity(catalog_url)
    report = {
        "stage": STAGE,
        "status": STATUS,
        "mode": MODE,
        "offline": True,
        "live_http_executed": False,
        "live_rpc_executed": False,
        "trading_authorized": False,
        "orders_placed": False,
        "copy_trading": False,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes") and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "prior_evidence": frozen,
        "prior_evidence_unchanged": True,
        "stage45_rpc_unchanged": True,
        "verified_reconstructed_swaps": review["verified_reconstructed_swaps"],
        "profitability": UNKNOWN,
        "scheduling_enabled": False,
        "production_scoring_thresholds_changed": False,
        "authorization": STATUS,
        "spec_phrase_is_not_authorization": True,
    }
    _write_json(root / "report.json", report)
    _write_json(root / "decoder_review.json", review)
    _write_json(root / "discovery_contract.json", {"providers": provider_coverage(), "listing_classes": ["CREATION_TIME_PRESENT", "PROMOTED_OR_RECENTLY_LISTED", "CREATION_TIME_UNKNOWN"]})
    _write_json(root / "narrative_contract.json", {"categories": NARRATIVE_CATEGORIES, "name_match_is_not_affiliation": True, "production_catalog_unchanged": True})
    _write_json(
        root / "opportunity_lifecycle.json",
        {
            "states": LIFECYCLE_STATES,
            "sample_mock": sample,
            "early_is_not_profitable": True,
            "momentum": momentum_features(),
            "assessment": assess_opportunity({"security_blocked": True, "narrative_popularity": "high", "missing": ["liquidity"]}),
        },
    )
    _write_json(root / "decision_contract.json", {"decisions": DECISIONS, "default": "WAIT", "sample": decision, "orders_placed": False})
    _write_json(root / "collection_campaign_manifest.json", manifest)
    _write_json(root / "request_ledger.json", ledger)
    _write_json(root / "forward_validation_contract.json", {"horizons": HORIZONS, "returns_invented": False, "lookahead_rejected": True})
    connection = sqlite3.connect(root / "stage46.db")
    try:
        connection.executescript(SCHEMA)
        connection.execute("DELETE FROM decoder_review")
        connection.execute("DELETE FROM lifecycle_events")
        connection.execute("DELETE FROM decisions")
        connection.execute("DELETE FROM meta")
        for row in review["reviews"]:
            connection.execute(
                "INSERT INTO decoder_review(signature, swap_reconstructed, payload_json) VALUES (?,?,?)",
                (row["signature"], 0, json.dumps(row)),
            )
        connection.execute(
            "INSERT INTO lifecycle_events(candidate_id, payload_json) VALUES (?,?)",
            (sample["candidate_id"], json.dumps(sample)),
        )
        connection.execute(
            "INSERT INTO decisions(candidate_id, decision, payload_json) VALUES (?,?,?)",
            ("NONE", decision["decision"], json.dumps(decision)),
        )
        connection.execute("INSERT INTO meta(key, value) VALUES (?,?)", ("status", STATUS))
        connection.commit()
    finally:
        connection.close()
    return report


def research_stage46_payload() -> dict[str, Any]:
    """Read the isolated report. Does not collect."""

    root = isolated_stage46_dir()
    report = _read_json(root / "report.json")
    review = _read_json(root / "decoder_review.json")
    manifest = _read_json(root / "collection_campaign_manifest.json")
    upgraded = _read_json(root / "collection_campaign_manifest_v2.json")
    live = _read_json(root / "gecko_live_report.json")
    collected = live.get("status") == "COLLECTED"
    decision_names = sorted({item.get("decision") for item in live.get("decisions") or [] if isinstance(item, dict) and item.get("decision")})
    return {
        "stage": STAGE,
        "mode": MODE,
        "authorization_status": report.get("status") or STATUS,
        "collection_triggered": False,
        "live_http": False,
        "verified_reconstructed_swaps": review.get("verified_reconstructed_swaps", 0) if review else 0,
        "profitability": UNKNOWN,
        "default_decision": "WAIT",
        "genuine_new_launches": 0,
        "providers": _recorded_provider_labels(provider_coverage(), collected=collected),
        "historical_provider_contract_unchanged": True,
        "campaign_executed": manifest.get("executed", False) if manifest else False,
        "campaign_requests": manifest.get("max_requests") if manifest else 4,
        "gecko_campaign_version": upgraded.get("version"),
        "gecko_campaign_executed": collected or bool(upgraded.get("executed")) if upgraded else collected,
        "gecko_campaign_requests": upgraded.get("max_requests"),
        "gecko_authorization_status": live.get("status") or upgraded.get("status"),
        "gecko_attempts": live.get("attempt_count"),
        "genuine_new_pools": live.get("genuine_new_pools_collected", 0) if collected else 0,
        "pool_age": UNKNOWN,
        "token_age": UNKNOWN,
        "liquidity": UNKNOWN,
        "activity_change": "identity STABLE; interval volume UNKNOWN" if collected else UNKNOWN,
        "security_completeness": "INCOMPLETE" if collected else UNKNOWN,
        "narrative_relevance": "prospective; no credible news collected" if collected else UNKNOWN,
        "agent_decision": decision_names[0] if len(decision_names) == 1 else "WAIT",
        "rejection_reasons": sorted({reason for item in live.get("decisions") or [] if isinstance(item, dict) for reason in item.get("rejection_reasons") or []}),
        "provider_health": live.get("provider_health") if collected else ("DOCUMENTED_NOT_LIVE_VERIFIED" if upgraded else UNKNOWN),
        "known_cost": UNKNOWN,
        "scheduling_enabled": False,
        "mock_lifecycle_labeled": True,
        "read_only": True,
    }
