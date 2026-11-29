"""Stage 46 GeckoTerminal new-pool research. Documentation only. No live HTTP."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from app.data_protection import database_identity, project_live_catalog_path
from app.services.holder_analysis import _amount, _classify
from app.services.solana_pda import is_valid_pubkey
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage43_fresh_discovery import isolated_stage43_dir
from app.services.stage45_wallet_preflight import PUBLIC_RPC, isolated_stage45_dir
from app.services.stage46_early_discovery import (
    UNKNOWN,
    _read_json,
    isolated_stage46_dir,
    research_decision,
)
from app.services.token_security import TOKEN_2022_PROGRAM, TOKEN_PROGRAM, _authority, _parsed_info

GECKO_BASE = "https://api.geckoterminal.com/api/v2"
NETWORK = "solana"
DOCS_INDEX = "https://api.geckoterminal.com/docs/index.html"
COVERAGE = "DOCUMENTED_NOT_LIVE_VERIFIED"
CAMPAIGN_VERSION = "stage46-gecko-v2"
AUTHORIZATION = "CONFIRM_STAGE46_GECKO_NEW_POOL_RESEARCH_PILOT"
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
GATO_POOL = "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m"
QUOTE_ALLOWLIST = frozenset({WSOL, USDC})
PAGE_CAP = 20
CANDIDATE_CAP = 5
WINDOWS = ("m5", "m15", "m30", "h1", "h6", "h24")
NEW_POOLS_URL = f"{GECKO_BASE}/networks/{NETWORK}/new_pools?include=base_token,quote_token,dex&page=1"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def _canonical_sha256(payload: dict[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "manifest_sha256"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _number(value: Any) -> float | str:
    if value is None or value == "":
        return UNKNOWN
    if isinstance(value, bool):
        return UNKNOWN
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return UNKNOWN
    return UNKNOWN


def _text(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return UNKNOWN


def _included(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for row in payload.get("included") or []:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            found[row["id"]] = row
    return found


def _relation_id(row: dict[str, Any], name: str) -> str | None:
    relationship = (row.get("relationships") or {}).get(name)
    if not isinstance(relationship, dict):
        return None
    data = relationship.get("data")
    if isinstance(data, dict) and isinstance(data.get("id"), str):
        return data["id"]
    return None


def _window_counts(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {window: UNKNOWN for window in WINDOWS}
    counts: dict[str, Any] = {}
    for window in WINDOWS:
        row = value.get(window)
        if not isinstance(row, dict):
            counts[window] = UNKNOWN
            continue
        counts[window] = {
            "buys": row["buys"] if isinstance(row.get("buys"), int) else UNKNOWN,
            "sells": row["sells"] if isinstance(row.get("sells"), int) else UNKNOWN,
            "buyers": row["buyers"] if isinstance(row.get("buyers"), int) else UNKNOWN,
            "sellers": row["sellers"] if isinstance(row.get("sellers"), int) else UNKNOWN,
        }
    return counts


def _window_numbers(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {window: UNKNOWN for window in WINDOWS}
    return {window: _number(value.get(window)) for window in WINDOWS}


def parse_pool_record(row: dict[str, Any], included: dict[str, dict[str, Any]], *, retrieved_at: str) -> dict[str, Any]:
    """Normalize one JSON:API pool. Missing fields stay UNKNOWN. FDV is not market cap."""

    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    base_id = _relation_id(row, "base_token")
    quote_id = _relation_id(row, "quote_token")
    dex_id = _relation_id(row, "dex")
    base = included.get(base_id or "", {})
    quote = included.get(quote_id or "", {})
    dex = included.get(dex_id or "", {})
    base_attributes = base.get("attributes") if isinstance(base.get("attributes"), dict) else {}
    quote_attributes = quote.get("attributes") if isinstance(quote.get("attributes"), dict) else {}
    dex_attributes = dex.get("attributes") if isinstance(dex.get("attributes"), dict) else {}
    market_cap = _number(attributes.get("market_cap_usd"))
    fdv = _number(attributes.get("fdv_usd"))
    pool_address = _text(attributes.get("address"))
    base_mint = _text(base_attributes.get("address"))
    quote_mint = _text(quote_attributes.get("address"))
    return {
        "pool_address": pool_address,
        "pool_address_valid": is_valid_pubkey(pool_address) if pool_address != UNKNOWN else False,
        "pool_created_at": _text(attributes.get("pool_created_at")),
        "token_created_at": UNKNOWN,
        "pool_creation_is_not_mint_creation": True,
        "base_token_mint": base_mint,
        "base_token_mint_valid": is_valid_pubkey(base_mint) if base_mint != UNKNOWN else False,
        "quote_token_mint": quote_mint,
        "quote_token_mint_valid": is_valid_pubkey(quote_mint) if quote_mint != UNKNOWN else False,
        "token_name": _text(base_attributes.get("name")),
        "token_symbol": _text(base_attributes.get("symbol")),
        "dex": _text(dex_attributes.get("name")),
        "price_usd": _number(attributes.get("base_token_price_usd")),
        "reserve_in_usd": _number(attributes.get("reserve_in_usd")),
        "market_cap_usd": market_cap,
        "fdv_usd": fdv,
        "market_cap_copied_from_fdv": False,
        "volume_usd": _window_numbers(attributes.get("volume_usd")),
        "volume_window": "PROVIDER_ROLLING_WINDOW",
        "transactions": _window_counts(attributes.get("transactions")),
        "price_change_percentage": _window_numbers(attributes.get("price_change_percentage")),
        "provider_observed_at": UNKNOWN,
        "retrieved_at": retrieved_at,
        "timestamp_provenance": "pool_created_at_is_pool_birth; retrieved_at_is_not_provider_time",
        "documentation_status": COVERAGE,
    }


def parse_new_pools(payload: dict[str, Any], *, retrieved_at: str) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return {"records": [], "valid": False, "reason": "data_not_a_list", "documentation_status": COVERAGE}
    included = _included(payload)
    records = [parse_pool_record(row, included, retrieved_at=retrieved_at) for row in data if isinstance(row, dict)]
    return {
        "records": records,
        "count": len(records),
        "valid": True,
        "page_cap": PAGE_CAP,
        "exceeds_documented_page_cap": len(records) > PAGE_CAP,
        "live_endpoint_verified": False,
        "documentation_status": COVERAGE,
    }


def parse_multi_pools(payload: dict[str, Any], *, retrieved_at: str) -> dict[str, Any]:
    parsed = parse_new_pools(payload, retrieved_at=retrieved_at)
    by_address = {row["pool_address"]: row for row in parsed["records"] if row["pool_address"] != UNKNOWN}
    parsed["by_address"] = by_address
    return parsed


def select_candidates(records: list[dict[str, Any]], *, limit: int = CANDIDATE_CAP) -> dict[str, Any]:
    """Identity selection only. Price performance is not a sort key."""

    eligible: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for row in records:
        reasons: list[str] = []
        if row.get("pool_address_valid") is not True:
            reasons.append("invalid_pool_address")
        if row.get("base_token_mint_valid") is not True:
            reasons.append("invalid_base_mint")
        if row.get("pool_created_at") in (None, UNKNOWN):
            reasons.append("missing_pool_creation")
        if row.get("quote_token_mint") not in QUOTE_ALLOWLIST:
            reasons.append("quote_not_wsol_or_usdc")
        if row.get("pool_address") == GATO_POOL:
            reasons.append("already_studied_gato_pool")
        if reasons:
            rejected.append({**row, "selected": False, "rejection_reasons": reasons})
        else:
            eligible.append(row)
    eligible.sort(key=lambda row: (str(row.get("pool_created_at")), str(row.get("pool_address"))))
    selected = eligible[:limit]
    for row in eligible[limit:]:
        rejected.append({**row, "selected": False, "rejection_reasons": ["beyond_candidate_cap"]})
    return {
        "selected": [{**row, "selected": True, "rejection_reasons": []} for row in selected],
        "rejected": rejected,
        "selection_uses_future_price": False,
        "rejected_retained_for_evaluation": True,
    }


def compare_pool_observations(previous: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    if previous.get("pool_address") != current.get("pool_address"):
        return {"identity": "MISMATCH", "interval_volume_usd": UNKNOWN}
    identity = "STABLE" if previous.get("base_token_mint") == current.get("base_token_mint") else "BASE_MINT_CHANGED"
    return {
        "pool_address": previous.get("pool_address"),
        "identity": identity,
        "price_delta": _delta(previous.get("price_usd"), current.get("price_usd")),
        "liquidity_delta": _delta(previous.get("reserve_in_usd"), current.get("reserve_in_usd")),
        "rolling_h1_volume_difference": _delta(_nested(previous, "volume_usd", "h1"), _nested(current, "volume_usd", "h1")),
        "interval_volume_usd": UNKNOWN,
        "rolling_window_is_not_interval_volume": True,
        "buyers_h1_delta": _delta(_trade(previous, "h1", "buyers"), _trade(current, "h1", "buyers")),
        "sellers_h1_delta": _delta(_trade(previous, "h1", "sellers"), _trade(current, "h1", "sellers")),
        "buys_h1_delta": _delta(_trade(previous, "h1", "buys"), _trade(current, "h1", "buys")),
        "sells_h1_delta": _delta(_trade(previous, "h1", "sells"), _trade(current, "h1", "sells")),
        "provider_observed_at": current.get("provider_observed_at", UNKNOWN),
        "retrieved_at": current.get("retrieved_at"),
    }


def _nested(row: dict[str, Any], key: str, window: str) -> Any:
    value = row.get(key)
    if isinstance(value, dict):
        return value.get(window, UNKNOWN)
    return UNKNOWN


def _trade(row: dict[str, Any], window: str, field: str) -> Any:
    transactions = row.get("transactions")
    if not isinstance(transactions, dict):
        return UNKNOWN
    bucket = transactions.get(window)
    if not isinstance(bucket, dict):
        return UNKNOWN
    return bucket.get(field, UNKNOWN)


def _delta(previous: Any, current: Any) -> float | str:
    if not isinstance(previous, (int, float)) or not isinstance(current, (int, float)):
        return UNKNOWN
    return float(current) - float(previous)


def interpret_security(evidence: dict[str, Any] | None) -> dict[str, Any]:
    """Offline reading of a parsed mint. Does not call RPC. Missing is not safe."""

    if not evidence:
        return {
            "mint_authority": UNKNOWN,
            "freeze_authority": UNKNOWN,
            "token_program": UNKNOWN,
            "holder_concentration": UNKNOWN,
            "liquidity_evidence": UNKNOWN,
            "developer_activity": UNKNOWN,
            "security_blocked": False,
            "safe": False,
            "missing": True,
            "reason": "missing_security_is_not_safe",
        }
    freeze_status = str(evidence.get("freeze_authority_status") or UNKNOWN)
    mint_status = str(evidence.get("mint_authority_status") or UNKNOWN)
    blocked = freeze_status == "VERIFIED_PRESENT" or mint_status == "VERIFIED_PRESENT"
    missing = freeze_status == UNKNOWN or mint_status == UNKNOWN or evidence.get("holder_concentration", UNKNOWN) == UNKNOWN
    return {
        "mint_authority": evidence.get("mint_authority", UNKNOWN),
        "freeze_authority": evidence.get("freeze_authority", UNKNOWN),
        "token_program": evidence.get("token_program", UNKNOWN),
        "holder_concentration": evidence.get("holder_concentration", UNKNOWN),
        "liquidity_evidence": evidence.get("reserve_in_usd", UNKNOWN),
        "developer_activity": evidence.get("developer_activity", UNKNOWN),
        "security_blocked": blocked,
        "safe": False if missing or blocked else evidence.get("safe") is True,
        "missing": missing and not blocked,
        "reason": "security_blocker" if blocked else "missing_security_is_not_safe" if missing else "security_present",
    }


def relate_narrative(pool: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    name = str(pool.get("token_name") or "").strip().lower()
    relations: list[dict[str, Any]] = []
    for item in items:
        text = str(item.get("text") or "").lower()
        if item.get("paid_promotion") is True:
            kind = "PAID_PROMOTION"
        elif item.get("rumor") is True:
            kind = "RUMOR"
        elif item.get("credible") is True and item.get("mentions_mint") is True:
            kind = "CREDIBLE_NEWS"
        elif item.get("organic") is True:
            kind = "ORGANIC_ATTENTION"
        elif name and name != "unknown" and name in text and item.get("mentions_mint") is not True:
            kind = "COINCIDENTAL_NAME"
        else:
            kind = UNKNOWN
        relations.append({"kind": kind, "source": item.get("source", UNKNOWN), "published_at": item.get("published_at", UNKNOWN)})
    return {
        "pool_address": pool.get("pool_address"),
        "relations": relations,
        "historical_name_match_is_not_sufficient": True,
        "prospective_monitoring": True,
        "official_affiliation": False,
    }


def evaluate_candidate(pool: dict[str, Any], security: dict[str, Any], *, observations: int) -> dict[str, Any]:
    interpreted = interpret_security(security)
    evidence = {
        "security_blocked": interpreted["security_blocked"],
        "missing": ["security"] if interpreted["missing"] else [],
        "observations": observations,
        "qualified": observations >= 2 and interpreted["safe"] is True and pool.get("reserve_in_usd") != UNKNOWN,
        "price_change_percentage": pool.get("price_change_percentage"),
    }
    decision = research_decision(evidence)
    decision["pool_address"] = pool.get("pool_address")
    decision["rejection_reasons"] = pool.get("rejection_reasons") or ([interpreted["reason"]] if decision["decision"] == "REJECT" else [])
    decision["uses_future_price"] = False
    return decision


def provider_status() -> dict[str, Any]:
    return {
        "new_pools": {
            "method": "GET",
            "url": NEW_POOLS_URL,
            "coverage": COVERAGE,
            "live_endpoint_verified": False,
            "documented_page_size": PAGE_CAP,
            "documented_scope": "pools created within the past 48 hours, per CoinGecko reference for the same path",
        },
        "multi_pools": {
            "method": "GET",
            "url": f"{GECKO_BASE}/networks/{NETWORK}/pools/multi/{{addresses}}?include=base_token,quote_token,dex",
            "coverage": COVERAGE,
            "live_endpoint_verified": False,
            "campaign_batch_size": CANDIDATE_CAP,
        },
        "cache_seconds": 60,
        "cache_note": "Public docs index says listed endpoints are cached for 1 minute. A repeated call inside that minute is not a new observation.",
        "monetary_cost": UNKNOWN,
        "documentation_sources": [
            DOCS_INDEX,
            "https://docs.coingecko.com/reference/latest-pools-network",
            "https://docs.coingecko.com/reference/pools-addresses",
        ],
    }


def campaign_manifest_v2() -> dict[str, Any]:
    addresses = "{selected_pool_addresses}"
    multi = f"{GECKO_BASE}/networks/{NETWORK}/pools/multi/{addresses}?include=base_token,quote_token,dex"
    body = {
        "stage": 46,
        "version": CAMPAIGN_VERSION,
        "replaces_manifest": "collection_campaign_manifest.json",
        "original_manifest_dispatched": False,
        "original_manifest_reused": False,
        "status": "AWAITING_LIVE_AUTHORIZATION",
        "executed": False,
        "dispatched": False,
        "mode": "PAPER_ONLY",
        "trading_authorized": False,
        "duration": "60 minutes from the discovery retrieval",
        "selection_rule": "Valid pool and base mint, pool_created_at present, quote is WSOL or USDC, not the studied GATO pool. Sort by pool_created_at then pool address. Take 5. Do not sort by price.",
        "rejected_candidates_retained": True,
        "known_cost": UNKNOWN,
        "live_endpoint_verified": False,
        "documentation_status": COVERAGE,
        "do_not_spend_stage34_or_stage43_or_stage45_or_stage46_v1": True,
        "requests": [
            {"id": "G1", "offset_seconds": 0, "method": "GET", "url": NEW_POOLS_URL, "limit": 1, "known_cost": UNKNOWN, "evidence": "up to 20 new pool records"},
            {"id": "S1", "offset_seconds": 0, "method": "RPC", "name": "getAccountInfo", "encoding": "jsonParsed", "targets": "selected base mints", "limit": 5, "known_cost": UNKNOWN, "evidence": "mint authority, freeze authority, token program"},
            {"id": "S2", "offset_seconds": 0, "method": "RPC", "name": "getTokenLargestAccounts", "targets": "selected base mints", "limit": 5, "known_cost": UNKNOWN, "evidence": "holder concentration; missing stays not safe"},
            {"id": "G2", "offset_seconds": 300, "method": "GET", "url": multi, "limit": 1, "known_cost": UNKNOWN, "evidence": "same pools at 5 minutes"},
            {"id": "G3", "offset_seconds": 900, "method": "GET", "url": multi, "limit": 1, "known_cost": UNKNOWN, "evidence": "same pools at 15 minutes"},
            {"id": "G4", "offset_seconds": 3600, "method": "GET", "url": multi, "limit": 1, "known_cost": UNKNOWN, "evidence": "same pools at 60 minutes"},
        ],
        "max_requests": 14,
        "gecko_requests": 4,
        "rpc_requests": 10,
        "decisions": ["WAIT", "MONITOR", "REJECT", "REQUEST_MORE_EVIDENCE", "PAPER_ENTRY_CANDIDATE"],
        "default_decision": "WAIT",
        "required_operator_authorization": AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
        "provider": provider_status(),
    }
    body["manifest_sha256"] = _canonical_sha256(body)
    return body


def agent_loop_contract() -> dict[str, Any]:
    return {
        "product": "autonomous trading agent",
        "not_a_chatbot": True,
        "not_a_signal_platform": True,
        "loop": ["DISCOVER", "VALIDATE", "ANALYZE", "DECIDE", "MANAGE_RISK", "EVALUATE"],
        "default_decision": "WAIT",
        "orders_enabled": False,
        "mode": "PAPER_ONLY",
    }


def dispatch_stage46_gecko_campaign(confirmation: str) -> dict[str, Any]:
    """Preflight stop. The operator phrase authorizes run_stage46_gecko_authorized_pilot only."""

    del confirmation
    raise RuntimeError("AWAITING_LIVE_AUTHORIZATION")


def _ledger_used(ledger: dict[str, Any]) -> bool:
    return int(ledger.get("attempt_count") or 0) > 0 or ledger.get("dispatched") is True


def _prior_bytes(root: Path) -> dict[str, bytes]:
    paths = {
        "v1_manifest": root / "collection_campaign_manifest.json",
        "v1_ledger": root / "request_ledger.json",
        "v2_manifest": root / "collection_campaign_manifest_v2.json",
        "stage45": isolated_stage45_dir() / "request_ledger.json",
        "stage43": isolated_stage43_dir() / "request_ledger.json",
        "stage34": isolated_stage34_ledger_path(),
    }
    return {key: path.read_bytes() if path.is_file() else b"" for key, path in paths.items()}


def _mint_security(payload: Any) -> dict[str, Any]:
    """Read one getAccountInfo result. Does not call RPC."""

    base = {
        "mint_authority": UNKNOWN,
        "mint_authority_status": UNKNOWN,
        "freeze_authority": UNKNOWN,
        "freeze_authority_status": UNKNOWN,
        "token_program": UNKNOWN,
        "supply_ui": UNKNOWN,
        "developer_activity": UNKNOWN,
        "holder_concentration": UNKNOWN,
    }
    result = payload.get("result") if isinstance(payload, dict) else None
    value = result.get("value") if isinstance(result, dict) else None
    if not isinstance(value, dict):
        return base
    info = _parsed_info(value)
    mint_authority, mint_status = _authority(info.get("mintAuthority"))
    freeze_authority, freeze_status = _authority(info.get("freezeAuthority"))
    owner = value.get("owner")
    if owner == TOKEN_PROGRAM:
        program = "spl-token"
    elif owner == TOKEN_2022_PROGRAM:
        program = "token-2022"
    elif isinstance(owner, str) and owner:
        program = owner
    else:
        program = UNKNOWN
    decimals = info.get("decimals")
    raw_supply = info.get("supply")
    supply_ui: float | str = UNKNOWN
    if isinstance(decimals, int) and not isinstance(decimals, bool) and isinstance(raw_supply, (str, int)) and not isinstance(raw_supply, bool):
        try:
            supply_ui = float(raw_supply) / float(10**decimals)
        except (TypeError, ValueError, OverflowError):
            supply_ui = UNKNOWN
    base.update(
        {
            "mint_authority": mint_authority if mint_authority else UNKNOWN,
            "mint_authority_status": mint_status,
            "freeze_authority": freeze_authority if freeze_authority else UNKNOWN,
            "freeze_authority_status": freeze_status,
            "token_program": program,
            "supply_ui": supply_ui,
        }
    )
    return base


def _concentration(payload: Any, *, supply_ui: Any, pool_address: str) -> str:
    """Top-account reading only. This is not a complete holder census."""

    result = payload.get("result") if isinstance(payload, dict) else None
    rows = result.get("value") if isinstance(result, dict) else None
    if not isinstance(rows, list) or not rows:
        return UNKNOWN
    if not isinstance(supply_ui, (int, float)) or isinstance(supply_ui, bool) or supply_ui <= 0:
        return UNKNOWN
    ordinary: list[float] = []
    for account in rows[:10]:
        if not isinstance(account, dict):
            return UNKNOWN
        amount = _amount(account)
        if amount is None:
            return UNKNOWN
        address = str(account.get("address") or "")
        if _classify(address, pool_address) != "unknown_holder":
            continue
        ordinary.append((amount / float(supply_ui)) * 100)
    if not ordinary:
        return UNKNOWN
    top = max(ordinary)
    top5 = sum(sorted(ordinary, reverse=True)[:5])
    if top >= 30 or top5 >= 70:
        return "suspicious"
    if top >= 15 or top5 >= 50:
        return "elevated"
    return "distributed"


def _wait_until(target: datetime, *, clock: Callable[[], datetime], sleeper: Callable[[float], None]) -> None:
    while True:
        remaining = (target - clock()).total_seconds()
        if remaining <= 0:
            return
        sleeper(min(remaining, 30.0))


def run_stage46_gecko_authorized_pilot(
    confirmation: str,
    *,
    root: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], datetime] | None = None,
    sleeper: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Run the frozen 14-call Gecko campaign. No orders and no production database writes."""

    if confirmation != AUTHORIZATION:
        raise RuntimeError("CONFIRMATION_PHRASE_MISMATCH")
    root = root or isolated_stage46_dir()
    if root.resolve() == project_live_catalog_path().resolve().parent:
        raise RuntimeError("refusing to write beside the production catalog")
    manifest_path = root / "collection_campaign_manifest_v2.json"
    manifest = _read_json(manifest_path)
    if manifest.get("version") != CAMPAIGN_VERSION or manifest.get("max_requests") != 14:
        raise RuntimeError("MANIFEST_MISMATCH")
    if _canonical_sha256(manifest) != manifest.get("manifest_sha256"):
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    if manifest.get("manifest_sha256") != "be4fd63208e44f17a9df7612158034596f922f358eebaa3c995889e4cba060ab":
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    ledger_path = root / "request_ledger_v2.json"
    ledger = _read_json(ledger_path)
    if _ledger_used(ledger):
        raise RuntimeError("LEDGER_ALREADY_USED")
    if ledger.get("manifest_sha256") != manifest.get("manifest_sha256") or int(ledger.get("max_attempts") or 0) != 14:
        raise RuntimeError("LEDGER_MANIFEST_MISMATCH")
    prior = _prior_bytes(root)
    catalog_url = f"sqlite:///{project_live_catalog_path().as_posix()}"
    before_catalog = database_identity(catalog_url)
    clock = clock or (lambda: datetime.now(timezone.utc))
    sleeper = sleeper or time.sleep
    calls: list[dict[str, Any]] = []
    ledger["calls"] = calls
    ledger["dispatched"] = True
    ledger["live_http"] = transport is None
    ledger["live_rpc"] = transport is None
    evidence_dir = root / "gecko_v2"
    stopped: str | None = None

    def reserve(call: dict[str, Any]) -> None:
        if int(ledger.get("attempt_count") or 0) >= 14:
            raise RuntimeError("REQUEST_BUDGET_EXHAUSTED")
        call["status"] = "RESERVED"
        call["reserved_at"] = clock().isoformat()
        calls.append(call)
        ledger["attempt_count"] = int(ledger.get("attempt_count") or 0) + 1
        ledger["status"] = "RESERVED"
        _write_json(ledger_path, ledger)

    def record(call: dict[str, Any], raw: dict[str, Any]) -> Any:
        call["status"] = "RECORDED"
        call["http_status"] = raw.get("http_status")
        call["ok"] = raw.get("ok")
        call["error"] = raw.get("error")
        call["recorded_at"] = clock().isoformat()
        _write_json(ledger_path, ledger)
        _write_json(evidence_dir / f"{call['id']}.json", raw.get("payload"))
        return raw.get("payload")

    def request_json(method: str, url: str, call_id: str, *, json_body: dict[str, Any] | None = None) -> Any:
        call = {"id": call_id, "method": method, "url": url}
        reserve(call)
        headers = {
            "Accept": "application/json",
            "User-Agent": "MEME-HUNTER-AI/0.1 (paper-trading research)",
        }
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(20.0, connect=5.0),
            "follow_redirects": False,
            "headers": headers,
        }
        if transport is not None:
            kwargs["transport"] = transport
        try:
            with httpx.Client(**kwargs) as client:
                response = client.request(method, url, json=json_body)
            status = int(response.status_code)
            try:
                payload = response.json()
            except ValueError:
                payload = None
            ok = 200 <= status < 300 and isinstance(payload, dict)
            error = None if ok else f"HTTP_{status}"
            raw = {"http_status": status, "ok": ok, "error": error, "payload": payload}
        except Exception as exc:
            raw = {"http_status": None, "ok": False, "error": f"NETWORK:{type(exc).__name__}", "payload": None}
        return record(call, raw)

    discovery_payload = request_json("GET", NEW_POOLS_URL, "G1")
    retrieved_at = clock().isoformat()
    parsed = parse_new_pools(discovery_payload if isinstance(discovery_payload, dict) else {}, retrieved_at=retrieved_at)
    selection = select_candidates(parsed.get("records") or [])
    if calls[-1].get("ok") is not True or parsed.get("valid") is not True:
        stopped = "G1_FAILED"
        selection = {"selected": [], "rejected": selection.get("rejected") or [], "selection_uses_future_price": False, "rejected_retained_for_evaluation": True}
    selected = selection["selected"]
    security_by_pool: dict[str, dict[str, Any]] = {}
    if stopped is None:
        for index, pool in enumerate(selected, start=1):
            mint = pool["base_token_mint"]
            body = {"jsonrpc": "2.0", "id": f"S1-{index}", "method": "getAccountInfo", "params": [mint, {"encoding": "jsonParsed"}]}
            payload = request_json("POST", PUBLIC_RPC, f"S1-{index}", json_body=body)
            evidence = _mint_security(payload if calls[-1].get("ok") else None)
            evidence["reserve_in_usd"] = pool.get("reserve_in_usd", UNKNOWN)
            evidence["developer_activity"] = UNKNOWN
            security_by_pool[pool["pool_address"]] = evidence
        for index, pool in enumerate(selected, start=1):
            mint = pool["base_token_mint"]
            body = {"jsonrpc": "2.0", "id": f"S2-{index}", "method": "getTokenLargestAccounts", "params": [mint]}
            payload = request_json("POST", PUBLIC_RPC, f"S2-{index}", json_body=body)
            evidence = security_by_pool[pool["pool_address"]]
            evidence["holder_concentration"] = _concentration(
                payload if calls[-1].get("ok") else None,
                supply_ui=evidence.get("supply_ui"),
                pool_address=pool["pool_address"],
            )
            evidence["holder_census_complete"] = False
    observations: dict[str, list[dict[str, Any]]] = {pool["pool_address"]: [pool] for pool in selected}
    comparisons: list[dict[str, Any]] = []
    discovery_at = datetime.fromisoformat(retrieved_at)
    if stopped is None and selected:
        addresses = ",".join(pool["pool_address"] for pool in selected)
        multi_url = f"{GECKO_BASE}/networks/{NETWORK}/pools/multi/{addresses}?include=base_token,quote_token,dex"
        for call_id, offset in (("G2", 300), ("G3", 900), ("G4", 3600)):
            _wait_until(discovery_at + timedelta(seconds=offset), clock=clock, sleeper=sleeper)
            payload = request_json("GET", multi_url, call_id)
            follow = parse_multi_pools(payload if isinstance(payload, dict) else {}, retrieved_at=clock().isoformat())
            if calls[-1].get("ok") is not True or follow.get("valid") is not True:
                stopped = f"{call_id}_FAILED"
                break
            for pool in selected:
                current = (follow.get("by_address") or {}).get(pool["pool_address"])
                if not isinstance(current, dict):
                    comparisons.append({"pool_address": pool["pool_address"], "identity": "MISSING", "interval_volume_usd": UNKNOWN, "call_id": call_id})
                    continue
                change = compare_pool_observations(observations[pool["pool_address"]][0], current)
                change["call_id"] = call_id
                comparisons.append(change)
                observations[pool["pool_address"]].append(current)
    decisions = []
    for pool in selected:
        seen = observations.get(pool["pool_address"]) or [pool]
        security = security_by_pool.get(pool["pool_address"]) or {}
        decision = evaluate_candidate(seen[-1], security, observations=len(seen))
        if any(item.get("pool_address") == pool["pool_address"] and item.get("identity") == "BASE_MINT_CHANGED" for item in comparisons):
            if decision["decision"] != "REJECT":
                decision["decision"] = "REQUEST_MORE_EVIDENCE"
                decision["reason"] = "base_mint_changed"
        decision["rejection_reasons"] = pool.get("rejection_reasons") or decision.get("rejection_reasons") or []
        decision["narrative"] = relate_narrative(pool, [])
        decisions.append(decision)
    for pool in selection.get("rejected") or []:
        decision = evaluate_candidate(pool, {}, observations=1)
        decision["narrative"] = relate_narrative(pool, [])
        decisions.append(decision)
    if _prior_bytes(root) != prior:
        raise RuntimeError("prior stage evidence changed during Stage 46 gecko dispatch")
    after_catalog = database_identity(catalog_url)
    if after_catalog != before_catalog:
        raise RuntimeError("production catalog changed during Stage 46 gecko dispatch")
    ledger["status"] = "RECORDED" if stopped is None else "STOPPED"
    ledger["stopped"] = stopped
    _write_json(ledger_path, ledger)
    report = {
        "stage": 46,
        "version": CAMPAIGN_VERSION,
        "status": "COLLECTED" if stopped is None else "STOPPED",
        "mode": "PAPER_ONLY",
        "live_http_executed": transport is None,
        "live_rpc_executed": transport is None,
        "trading_authorized": False,
        "automatic_orders": False,
        "order_placed": False,
        "production_db_writes": False,
        "manifest_sha256": manifest["manifest_sha256"],
        "attempt_count": ledger["attempt_count"],
        "max_attempts": 14,
        "stopped": stopped,
        "genuine_new_pools_collected": len(parsed.get("records") or []) if stopped != "G1_FAILED" else 0,
        "selected_count": len(selected),
        "rejected_count": len(selection.get("rejected") or []),
        "selection_uses_future_price": False,
        "rejected_retained_for_evaluation": True,
        "selected": [
            {
                "pool_address": pool["pool_address"],
                "base_token_mint": pool["base_token_mint"],
                "quote_token_mint": pool["quote_token_mint"],
                "token_name": pool.get("token_name"),
                "token_symbol": pool.get("token_symbol"),
                "pool_created_at": pool.get("pool_created_at"),
                "token_created_at": UNKNOWN,
            }
            for pool in selected
        ],
        "decisions": decisions,
        "comparisons": comparisons,
        "default_decision": "WAIT",
        "provider_health": "LIVE_RESPONSE_RECORDED" if stopped != "G1_FAILED" else "G1_FAILED",
        "monetary_cost": UNKNOWN,
        "developer_activity": UNKNOWN,
        "interval_volume_usd": UNKNOWN,
        "known_cost": UNKNOWN,
        "original_manifest_unchanged": True,
        "catalog_unchanged": True,
    }
    _write_json(root / "gecko_live_report.json", report)
    return report


def run_stage46_provider_upgrade(root: Path | None = None, *, execute_live: bool = False) -> dict[str, Any]:
    if execute_live:
        raise RuntimeError("AWAITING_LIVE_AUTHORIZATION")
    root = root or isolated_stage46_dir()
    original_manifest = root / "collection_campaign_manifest.json"
    original_ledger = root / "request_ledger.json"
    before = (
        original_manifest.read_bytes() if original_manifest.is_file() else b"",
        original_ledger.read_bytes() if original_ledger.is_file() else b"",
    )
    manifest = campaign_manifest_v2()
    ledger = {
        "stage": 46,
        "version": CAMPAIGN_VERSION,
        "status": "RESERVED",
        "dispatched": False,
        "attempt_count": 0,
        "max_attempts": manifest["max_requests"],
        "manifest_sha256": manifest["manifest_sha256"],
        "live_http": False,
        "live_rpc": False,
        "known_cost": UNKNOWN,
        "original_stage46_ledger_untouched": True,
    }
    report = {
        "stage": 46,
        "version": CAMPAIGN_VERSION,
        "status": "AWAITING_LIVE_AUTHORIZATION",
        "live_http_executed": False,
        "live_rpc_executed": False,
        "genuine_new_pools_collected": 0,
        "verified_reconstructed_swaps": 0,
        "default_decision": "WAIT",
        "provider_health": COVERAGE,
        "monetary_cost": UNKNOWN,
        "original_manifest_unchanged": True,
    }
    _write_json(root / "collection_campaign_manifest_v2.json", manifest)
    _write_json(root / "request_ledger_v2.json", ledger)
    _write_json(root / "agent_loop_contract.json", agent_loop_contract())
    _write_json(root / "provider_upgrade_report.json", report)
    after = (
        original_manifest.read_bytes() if original_manifest.is_file() else b"",
        original_ledger.read_bytes() if original_ledger.is_file() else b"",
    )
    if after != before:
        raise RuntimeError("original Stage 46 manifest or ledger changed")
    return report
