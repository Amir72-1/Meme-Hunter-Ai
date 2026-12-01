"""Stage 47B operational research worker. PAPER_ONLY. Importing this module starts nothing."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.services.news_collector import DEFAULT_RSS_FEEDS, parse_rss_xml
from app.services.solana_pda import is_valid_pubkey
from app.services.stage46_gecko_discovery import NEW_POOLS_URL, parse_multi_pools, parse_new_pools
from app.services.stage47_continuous_agent import (
    ACTIVE_CAP,
    CAMPAIGN_ID,
    DAY_SECONDS,
    FOLLOWUP_OFFSETS,
    STAGE47B_AUTHORIZATION,
    ContinuousAgent,
    assess_research_security,
    campaign_manifest,
    classify_token2022,
    budget_feasibility,
    can_accept_candidate,
    classify_execution_liquidity,
    classify_pool_migration,
    decide_research,
    dispatch_stage47_campaign,
    isolated_stage47_dir,
    prioritize_candidates,
    rpc_spacing_seconds,
)

# The gecko base is imported via the URL constant only.
GECKO_MULTI = "https://api.geckoterminal.com/api/v2/networks/solana/pools/multi/"
SOLANA_RPC = "https://api.mainnet-beta.solana.com"
RPC_METHODS = frozenset({"getAccountInfo", "getTokenLargestAccounts"})
RPC_REQUEST_ID = 1
SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
MAINNET_RPC_HOSTS = frozenset({"api.mainnet-beta.solana.com", "mainnet.helius-rpc.com"})
MAX_NEWS_ARTICLES_PER_FEED = 80
BURN_ADDRESSES = frozenset({"1nc1nerator11111111111111111111111111111111", "11111111111111111111111111111111"})
GRACE_SECONDS = 60
NEWS_INTERVAL = 3600
MAX_EVIDENCE_CHARS = 200_000
CREDIBLE_SOURCES = frozenset(item["name"] for item in DEFAULT_RSS_FEEDS)
FATAL_RUNTIME = frozenset(
    {
        "LOW_DISK_SPACE",
        "EMERGENCY_STOP",
        "MANIFEST_MISMATCH",
        "OPERATOR_ACTION_REQUIRED",
        "REJECTED_ENDPOINT",
        "DATABASE_INTEGRITY",
    }
)
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

CAMPAIGN_SCHEMA = """
CREATE TABLE IF NOT EXISTS campaign (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    campaign_id TEXT NOT NULL,
    manifest_sha TEXT NOT NULL,
    authorized_at TEXT NOT NULL,
    started_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    worker_state TEXT NOT NULL,
    stop_reason TEXT,
    last_heartbeat TEXT,
    live_execution INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_lock (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    owner_pid INTEGER NOT NULL,
    owner_token TEXT NOT NULL,
    acquired_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scheduled_jobs (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    due_at TEXT NOT NULL,
    status TEXT NOT NULL,
    provider TEXT,
    purpose TEXT,
    finished_at TEXT,
    error_class TEXT
);
CREATE TABLE IF NOT EXISTS monitored_pools (
    pool_address TEXT PRIMARY KEY,
    admitted_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS waiting_queue (
    pool_address TEXT PRIMARY KEY,
    queued_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
"""


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return ctypes.windll.kernel32.GetLastError() == 5
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class MockTransport:
    """In-memory provider. It cannot open a socket."""

    def __init__(self, handler: Callable[[str, str, str | None], dict[str, Any]]) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def send(
        self,
        provider: str,
        method: str,
        url: str,
        *,
        rpc_method: str | None = None,
        body: dict[str, Any] | None = None,
        rpc_request: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {"provider": provider, "method": method, "url": url, "rpc_method": rpc_method, "rpc_request": rpc_request}
        )
        return self.handler(provider, url, rpc_method)


class LiveTransport:
    """Real adapter. It stays closed unless an operator permit and execute_live are both set."""

    def __init__(self, permit: dict[str, Any] | None, *, execute_live: bool = False) -> None:
        if execute_live is not True or not isinstance(permit, dict) or permit.get("live_http_permitted") is not True:
            raise RuntimeError("LIVE_NETWORK_DISABLED")
        self.permit = permit

    def send(
        self,
        provider: str,
        method: str,
        url: str,
        *,
        rpc_method: str | None = None,
        body: dict[str, Any] | None = None,
        rpc_request: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not allowed_request(provider, method, url, rpc_method):
            raise RuntimeError("REJECTED_ENDPOINT")
        import httpx

        timeout = httpx.Timeout(20.0, connect=5.0)
        try:
            if provider == "solana_rpc":
                if not _rpc_request_is_dispatchable(rpc_request):
                    raise RuntimeError("INVALID_RPC_PARAMS")
                response = httpx.post(url, json=rpc_request, timeout=timeout)
            else:
                response = httpx.get(
                    url,
                    timeout=timeout,
                    follow_redirects=False,
                    headers={"Accept": "application/json, application/rss+xml, application/xml, text/xml"},
                )
        except httpx.TimeoutException as exc:
            return {"status": 0, "error_class": "TIMEOUT", "body": {"error": type(exc).__name__}}
        except httpx.TransportError as exc:
            return {"status": 0, "error_class": "NETWORK", "body": {"error": type(exc).__name__}}
        retry_after = response.headers.get("Retry-After")
        location = response.headers.get("Location")
        if response.status_code in REDIRECT_STATUSES:
            return {
                "status": response.status_code,
                "error_class": "HTTP_REDIRECT",
                "retry_after": float(retry_after) if retry_after and retry_after.isdigit() else None,
                "body": {"redirect": location, "followed": False},
            }
        raw = response.text or ""
        truncated = len(raw) > MAX_EVIDENCE_CHARS
        if truncated:
            raw = raw[:MAX_EVIDENCE_CHARS]
        try:
            parsed: Any = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = {"text": raw, "truncated": truncated}
        if truncated and isinstance(parsed, dict):
            parsed["truncated"] = True
        return {
            "status": response.status_code,
            "error_class": "OVERSIZED" if truncated else ("HTTP_429" if response.status_code == 429 else None),
            "retry_after": float(retry_after) if retry_after and retry_after.isdigit() else None,
            "body": parsed,
        }


def _helius_endpoint(url: str) -> bool:
    """Accept only the documented Helius origin. The query key is never returned."""

    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "mainnet.helius-rpc.com" or parts.path not in {"", "/"}:
        return False
    keys = [item.split("=", 1)[1] for item in parts.query.split("&") if item.startswith("api-key=") and "=" in item]
    return len(keys) == 1 and bool(keys[0])


def allowed_request(provider: str, method: str, url: str, rpc_method: str | None = None) -> bool:
    if provider == "gecko" and method == "GET" and (url == NEW_POOLS_URL or url.startswith(GECKO_MULTI)):
        return True
    if provider == "solana_rpc" and method == "POST" and rpc_method in RPC_METHODS and (url == SOLANA_RPC or _helius_endpoint(url)):
        return True
    if provider == "news_rss" and method == "GET" and url in {item["url"] for item in DEFAULT_RSS_FEEDS}:
        return True
    return False


def classify_token_accounts(accounts: list[dict[str, Any]], *, verified_vaults: set[str] | None = None) -> dict[str, Any]:
    """Top token accounts are not beneficial owners. Only recorded burn or vault addresses are excluded."""

    vaults = verified_vaults or set()
    ordinary = []
    excluded = []
    for account in accounts:
        if not isinstance(account, dict):
            continue
        address = str(account.get("address") or "")
        if address in BURN_ADDRESSES:
            excluded.append({"address": address, "reason": "verified_burn"})
            continue
        if address and address in vaults:
            excluded.append({"address": address, "reason": "verified_pool_vault"})
            continue
        ordinary.append(address)
    return {
        "token_account_concentration": "INCOMPLETE" if not ordinary else "OBSERVED_SAMPLE",
        "owner_concentration": "UNKNOWN",
        "beneficial_ownership": "UNKNOWN",
        "holder_evidence": "INCOMPLETE",
        "observed_token_accounts": len(ordinary),
        "excluded": excluded,
        "safe": False,
        "census_complete": False,
    }


VERIFIED_LIQUIDITY_VAULT = "VERIFIED_LIQUIDITY_VAULT"
VERIFIED_BURN = "VERIFIED_BURN"
ORDINARY_HOLDER = "ORDINARY_HOLDER"
PROGRAM_CONTROLLED = "PROGRAM_CONTROLLED"
UNKNOWN_OWNERSHIP = "UNKNOWN_OWNERSHIP"


def classify_account_ownership(
    address: str,
    *,
    verified_vaults: set[str] | None = None,
    verified_holders: set[str] | None = None,
    verified_programs: set[str] | None = None,
) -> str:
    """Classify one token account. An unverified address stays unknown and is not called a developer or pool."""

    if address in BURN_ADDRESSES:
        return VERIFIED_BURN
    if address and address in (verified_vaults or set()):
        return VERIFIED_LIQUIDITY_VAULT
    if address and address in (verified_programs or set()):
        return PROGRAM_CONTROLLED
    if address and address in (verified_holders or set()):
        return ORDINARY_HOLDER
    return UNKNOWN_OWNERSHIP


def _token_amount(account: dict[str, Any]) -> int | None:
    raw = account.get("amount")
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def classify_largest_account_ownership(
    accounts: list[dict[str, Any]],
    *,
    supply: int | None = None,
    verified_vaults: set[str] | None = None,
    verified_holders: set[str] | None = None,
    verified_programs: set[str] | None = None,
) -> dict[str, Any]:
    """Keep every account in the concentration sample unless it is a verified burn or verified vault."""

    rows = []
    included = 0
    excluded = 0
    largest_included = 0
    largest_address = ""
    for account in accounts:
        if not isinstance(account, dict):
            continue
        address = str(account.get("address") or "")
        kind = classify_account_ownership(
            address,
            verified_vaults=verified_vaults,
            verified_holders=verified_holders,
            verified_programs=verified_programs,
        )
        amount = _token_amount(account)
        exclude = kind in {VERIFIED_BURN, VERIFIED_LIQUIDITY_VAULT}
        if amount is not None:
            if exclude:
                excluded += amount
            else:
                included += amount
                if amount >= largest_included:
                    largest_included = amount
                    largest_address = address
        rows.append({"address": address, "ownership": kind, "amount": amount, "excluded_from_concentration": exclude, "assumed_developer": False, "assumed_liquidity_pool": False})
    share = None if supply in (None, 0) or largest_included <= 0 else largest_included / supply
    return {
        "accounts": rows,
        "token_account_concentration": "OBSERVED_SAMPLE" if rows else "UNKNOWN",
        "beneficial_owner_concentration": "UNKNOWN",
        "largest_included_address": largest_address or None,
        "largest_included_share": None if share is None else format(share, "f"),
        "included_raw_amount": included,
        "excluded_raw_amount": excluded,
        "exclusion_requires_verified_evidence": True,
        "sample_limit": 20,
        "census_complete": False,
    }


def _authority_status(info: dict[str, Any], field: str) -> str:
    if field not in info:
        return "UNKNOWN"
    return "VERIFIED_REVOKED" if info.get(field) is None else "VERIFIED_PRESENT"


def _stored_mint_body(evidence: Path, pool_address: str) -> dict[str, Any] | None:
    path = evidence / f"security-{pool_address}-getAccountInfo.json"
    if not path.is_file():
        return None
    stored = json.loads(path.read_text(encoding="utf-8"))
    body = stored.get("body") if isinstance(stored, dict) else None
    return body if isinstance(body, dict) else None


def _parsed_mint_info(body: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(body, dict):
        return {}
    try:
        info = body["result"]["value"]["data"]["parsed"]["info"]
    except (KeyError, TypeError):
        return {}
    return info if isinstance(info, dict) else {}


def security_inputs_from_rpc(
    method: str,
    mint: str,
    body: dict[str, Any] | None,
    accounts: list[dict[str, Any]],
    *,
    error_class: str | None,
    prior_mint: dict[str, Any] | None = None,
    verified_vaults: set[str] | None = None,
    verified_holders: set[str] | None = None,
    verified_programs: set[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Copy verified parsed fields into an assessment. Missing fields stay UNKNOWN."""

    concentration = "UNKNOWN"
    ownership = classify_largest_account_ownership(accounts) if accounts else None
    if accounts:
        concentration = classify_token_accounts(accounts, verified_vaults=verified_vaults)["token_account_concentration"]
    evidence: dict[str, Any] = {
        "holder_concentration": concentration,
        "beneficial_ownership": "UNKNOWN",
        "owner_concentration": "UNKNOWN",
        "mint_authority_status": "UNKNOWN",
        "freeze_authority_status": "UNKNOWN",
        "token_program": "UNKNOWN",
        "developer_activity": "UNKNOWN",
    }
    extensions: dict[str, Any] = {"parser_complete": False, "token_2022_method_support": "UNKNOWN", "rpc_error_class": error_class}
    if error_class or not isinstance(body, dict):
        if ownership:
            evidence["ownership"] = {key: value for key, value in ownership.items() if key != "accounts"}
            evidence["ownership_classes"] = ownership["accounts"]
        return evidence, extensions
    mint_body = body if method == "getAccountInfo" else prior_mint
    info = _parsed_mint_info(mint_body)
    if info:
        evidence["mint_authority_status"] = _authority_status(info, "mintAuthority")
        evidence["freeze_authority_status"] = _authority_status(info, "freezeAuthority")
        evidence["mint_authority"] = info.get("mintAuthority", "UNKNOWN")
        evidence["freeze_authority"] = info.get("freezeAuthority", "UNKNOWN")
        owner = ""
        try:
            owner = str(mint_body["result"]["value"].get("owner") or "")
        except (KeyError, TypeError):
            owner = ""
        evidence["token_program"] = owner or "UNKNOWN"
        classified = classify_token2022(mint, mint_body)
        extensions = {**classified, "rpc_error_class": error_class}
        if owner == TOKEN_2022_PROGRAM and method == "getAccountInfo":
            extensions["token_2022_method_support"] = {
                "mint": mint,
                "method": "getAccountInfo",
                "observed": "SUCCESS_FOR_THIS_MINT",
                "universal_compatibility": False,
            }
        else:
            extensions["token_2022_method_support"] = "UNKNOWN"
    if method == "getTokenLargestAccounts" and accounts:
        program_known = evidence.get("token_program") not in (None, "", "UNKNOWN")
        extensions["token_2022_method_support"] = {
            "mint": mint,
            "method": "getTokenLargestAccounts",
            "observed": "SUCCESS_FOR_THIS_MINT",
            "universal_compatibility": False,
            "token_program_known_from_this_response": program_known,
        }
        supply_text = info.get("supply") if info else None
        supply = int(supply_text) if isinstance(supply_text, str) and supply_text.isdigit() else None
        ownership = classify_largest_account_ownership(
            accounts,
            supply=supply,
            verified_vaults=verified_vaults,
            verified_holders=verified_holders,
            verified_programs=verified_programs,
        )
        evidence["ownership"] = {key: value for key, value in ownership.items() if key != "accounts"}
        evidence["ownership_classes"] = ownership["accounts"]
        evidence["largest_account_share"] = ownership["largest_included_share"] if ownership["largest_included_share"] is not None else "UNKNOWN"
    return evidence, extensions


def canonical_article_url(url: str) -> str:
    """Drop tracking parameters. This does not fetch the article."""

    raw = str(url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return raw
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if not key.lower().startswith("utm_")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def content_fingerprint(title: str, url: str) -> str:
    identity = canonical_article_url(url) or " ".join(str(title or "").lower().split())
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def classify_article(article: dict[str, Any], *, now: datetime, seen_titles: dict[str, set[str]]) -> dict[str, Any]:
    title = str(article.get("title") or "")
    source = str(article.get("source") or "")
    url = str(article.get("url") or "")
    canonical = str(article.get("canonical_url") or "") or canonical_article_url(url)
    key = " ".join(title.lower().split())
    published = article.get("published_at")
    freshness = "UNKNOWN"
    if isinstance(published, datetime):
        age = (now - published.astimezone(timezone.utc)).total_seconds()
        freshness = "FRESH" if age <= 6 * 3600 else "RECENT" if age <= 36 * 3600 else "STALE"
        published_text = published.astimezone(timezone.utc).isoformat()
    else:
        published_text = None if published in (None, "") else str(published)
    lowered = title.lower()
    paid = "sponsored" in lowered or "paid" in lowered or article.get("paid_promotion") is True
    if paid:
        kind = "PAID_PROMOTION"
    elif "rumor" in lowered or "unconfirmed" in lowered:
        kind = "UNVERIFIED_RUMOR"
    elif "coincidental" in lowered or article.get("name_overlap") == "coincidental":
        kind = "COINCIDENTAL_NAME"
    elif "announces" in lowered or "official" in lowered:
        kind = "OFFICIAL_ANNOUNCEMENT"
    elif source in CREDIBLE_SOURCES:
        kind = "CREDIBLE_REPORTING"
    else:
        kind = "UNVERIFIED_RUMOR"
    sources = seen_titles.setdefault(key, set())
    independent = source not in sources and bool(source)
    sources.add(source)
    credibility = "LOW" if paid else "CREDIBLE_REPORTING" if source in CREDIBLE_SOURCES and kind != "PAID_PROMOTION" else "LOW"
    return {
        "title": title,
        "url": url,
        "canonical_url": canonical,
        "published_at": published_text,
        "retrieved_at": None if article.get("retrieved_at") in (None, "") else str(article.get("retrieved_at")),
        "source": source,
        "feed_id": str(article.get("feed_id") or source),
        "fingerprint": content_fingerprint(title, canonical or url),
        "classification": kind,
        "credibility": credibility,
        "relevance": "NOT_ORGANIC_DEMAND" if paid else str(article.get("relevance") or "UNSCORED"),
        "paid_promotion_is_not_organic_demand": paid,
        "kind": kind,
        "freshness": freshness,
        "independent_corroboration": independent and len(sources) > 1,
        "syndicated_copy": not independent,
        "viral": False,
    }


def response_error_class(status: Any) -> str | None:
    if status in REDIRECT_STATUSES:
        return "HTTP_REDIRECT"
    if status == 429:
        return "HTTP_429"
    if status == 0:
        return "NETWORK"
    if isinstance(status, int) and status >= 400:
        return f"HTTP_{status}"
    return None


def build_solana_rpc_request(method: str, mint: str, *, request_id: int = RPC_REQUEST_ID) -> dict[str, Any]:
    """Build one JSON-RPC body. The mint is the only account parameter."""

    if method == "getAccountInfo":
        params: list[Any] = [mint, {"encoding": "jsonParsed"}]
    elif method == "getTokenLargestAccounts":
        params = [mint]
    else:
        raise RuntimeError("INVALID_RPC_PARAMS")
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


def assert_solana_rpc_request(
    request: dict[str, Any],
    *,
    mint: str,
    pool_address: str,
    method: str,
    endpoint: str,
    request_id: int = RPC_REQUEST_ID,
) -> None:
    """Refuse a request whose chain, mint, method, parameters, or id are not the verified values."""

    from urllib.parse import urlsplit

    if urlsplit(endpoint).netloc not in MAINNET_RPC_HOSTS:
        raise RuntimeError("REJECTED_ENDPOINT")
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or request.get("id") != request_id:
        raise RuntimeError("INVALID_RPC_PARAMS")
    if request.get("method") != method or method not in RPC_METHODS:
        raise RuntimeError("INVALID_RPC_PARAMS")
    params = request.get("params")
    if not isinstance(mint, str) or not is_valid_pubkey(mint) or mint == pool_address:
        raise RuntimeError("INVALID_RPC_PARAMS")
    if not isinstance(params, list) or not params or params[0] != mint or params[0] == pool_address:
        raise RuntimeError("INVALID_RPC_PARAMS")
    if method == "getAccountInfo":
        if params != [mint, {"encoding": "jsonParsed"}]:
            raise RuntimeError("INVALID_RPC_PARAMS")
        return
    if params != [mint]:
        raise RuntimeError("INVALID_RPC_PARAMS")


def _rpc_request_is_dispatchable(request: dict[str, Any] | None) -> bool:
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or request.get("method") not in RPC_METHODS:
        return False
    params = request.get("params")
    return isinstance(params, list) and bool(params) and isinstance(params[0], str) and bool(params[0])


def _unknown_rpc(error_class: str) -> dict[str, Any]:
    return {
        "error_class": error_class,
        "security": "UNKNOWN",
        "token_program": "UNKNOWN",
        "token_2022_method_support": "UNKNOWN",
        "retry": False,
    }


def classify_solana_rpc_response(body: Any, *, request_id: int, method: str) -> dict[str, Any]:
    """HTTP 200 is not success. Missing or rejected evidence stays UNKNOWN and is not retried."""

    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        return _unknown_rpc("UNEXPECTED_STRUCTURE")
    if body.get("id") != request_id:
        return _unknown_rpc("RPC_ID_MISMATCH")
    error = body.get("error")
    if isinstance(error, dict):
        if error.get("code") == -32602:
            return _unknown_rpc("INVALID_RPC_PARAMS")
        return _unknown_rpc("JSON_RPC_ERROR")
    if "result" not in body or body.get("result") is None:
        return _unknown_rpc("NULL_RPC_RESULT")
    result = body.get("result")
    if not isinstance(result, dict):
        return _unknown_rpc("UNEXPECTED_STRUCTURE")
    if method == "getAccountInfo":
        value = result.get("value") if "value" in result else None
        if value is None:
            return _unknown_rpc("NULL_RPC_RESULT")
        if not isinstance(value, dict) or "owner" not in value:
            return _unknown_rpc("MISSING_RPC_FIELDS")
        owner = value.get("owner")
        if owner == SPL_TOKEN_PROGRAM:
            program = "SPL"
        elif owner == TOKEN_2022_PROGRAM:
            program = "TOKEN_2022"
        else:
            rejected = _unknown_rpc("UNEXPECTED_ACCOUNT_OWNER")
            rejected["token_program"] = "UNEXPECTED"
            return rejected
        return {
            "error_class": None,
            "security": "UNKNOWN",
            "token_program": program,
            "token_2022_method_support": "UNKNOWN",
            "retry": False,
        }
    value = result.get("value") if "value" in result else None
    if value is None:
        return _unknown_rpc("NULL_RPC_RESULT")
    if not isinstance(value, list) or not value:
        return _unknown_rpc("MALFORMED_TOKEN_ACCOUNTS")
    for item in value:
        if not isinstance(item, dict) or not is_valid_pubkey(str(item.get("address") or "")) or item.get("amount") in {None, ""}:
            return _unknown_rpc("MALFORMED_TOKEN_ACCOUNTS")
    return {
        "error_class": None,
        "security": "UNKNOWN",
        "token_program": "UNKNOWN",
        "token_2022_method_support": "UNKNOWN",
        "accounts": len(value),
        "retry": False,
    }


def extract_articles(body: Any, *, source: str) -> tuple[list[dict[str, Any]], str]:
    """Turn a stored response into articles. Non-dicts are never passed to dict()."""

    if body is None:
        return [], "EMPTY"
    if isinstance(body, list):
        articles = [item for item in body if isinstance(item, dict)]
        if articles:
            return articles, "ARTICLE_LIST"
        if body == []:
            return [], "EMPTY"
        return [], "UNEXPECTED_STRUCTURE"
    if isinstance(body, dict):
        if body.get("truncated") is True:
            return [], "OVERSIZED"
        if isinstance(body.get("title"), str):
            return [body], "ARTICLE_OBJECT"
        text = body.get("text") if isinstance(body.get("text"), str) else None
        if text is None:
            if body.get("redirect") is not None:
                return [], "HTTP_REDIRECT_BODY"
            return [], "UNEXPECTED_STRUCTURE"
        articles, kind = _articles_from_text(text, source)
        return articles, kind
    if isinstance(body, str):
        return _articles_from_text(body, source)
    return [], "UNEXPECTED_STRUCTURE"


def _articles_from_text(text: str, source: str) -> tuple[list[dict[str, Any]], str]:
    stripped = text.strip()
    if not stripped:
        return [], "EMPTY"
    if len(stripped) > MAX_EVIDENCE_CHARS:
        return [], "OVERSIZED"
    lowered = stripped[:300].lower()
    if lowered.startswith("<!doctype html") or lowered.startswith("<html") or "<html" in lowered:
        return [], "HTML"
    if not stripped.startswith("<"):
        return [], "PLAIN_TEXT"
    try:
        parsed = parse_rss_xml(stripped, source, "general", "")
    except (ValueError, SyntaxError):
        return [], "MALFORMED_XML"
    articles = [
        {
            "title": article.title,
            "url": article.url,
            "source": article.source or source,
            "published_at": article.published_at,
            "summary": article.summary,
        }
        for article in parsed
        if getattr(article, "title", None)
    ]
    return articles, "RSS_OR_ATOM"


def _article_key(article: dict[str, Any]) -> tuple[str, str, str]:
    """Prefer a canonical URL. A title is only the fallback when no URL was parsed."""

    feed = str(article.get("feed_id") or article.get("source") or "")
    canonical = canonical_article_url(str(article.get("canonical_url") or article.get("url") or ""))
    if canonical:
        return feed, canonical, str(article.get("fingerprint") or content_fingerprint(str(article.get("title") or ""), canonical))
    title = " ".join(str(article.get("title") or "").lower().split())
    return feed, "", title


def _article_key_usable(key: tuple[str, str, str]) -> bool:
    return bool(key[1] or key[2])


def _slim_article(article: dict[str, Any], source: str, observation: str) -> dict[str, Any]:
    published = article.get("published_at")
    url = str(article.get("url") or "")
    return {
        "title": str(article.get("title") or "")[:300],
        "url": url[:500],
        "canonical_url": str(article.get("canonical_url") or canonical_article_url(url))[:500],
        "source": str(article.get("source") or source)[:120],
        "feed_id": str(article.get("feed_id") or source)[:300],
        "published_at": None if published is None else str(published)[:40],
        "retrieved_at": None if article.get("retrieved_at") in (None, "") else str(article.get("retrieved_at"))[:40],
        "classification": article.get("classification") or article.get("kind"),
        "credibility": article.get("credibility"),
        "relevance": article.get("relevance") or "UNSCORED",
        "fingerprint": str(article.get("fingerprint") or content_fingerprint(str(article.get("title") or ""), url)),
        "observation": observation,
    }


def recover_stored_news(evidence: Path) -> dict[str, Any]:
    """Replay stored feed files. This does not fetch and does not write."""

    recovered: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    feeds: list[dict[str, Any]] = []
    for path in sorted(evidence.glob("news-*-*.json")):
        parts = path.stem.split("-")
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            continue
        stored = json.loads(path.read_text(encoding="utf-8"))
        body = stored.get("body") if isinstance(stored, dict) else None
        feed_index = int(parts[2])
        source = DEFAULT_RSS_FEEDS[feed_index]["name"] if feed_index < len(DEFAULT_RSS_FEEDS) else path.stem
        articles, kind = extract_articles(body, source=source)
        kept = 0
        for article in articles:
            if not isinstance(article, dict):
                continue
            slim = _slim_article(article, str(article.get("source") or source), "recovered_historical")
            key = _article_key(slim)
            if key in seen or not _article_key_usable(key):
                continue
            seen.add(key)
            recovered.append(slim)
            kept += 1
        feeds.append(
            {
                "file": path.name,
                "http_status": stored.get("status") if isinstance(stored, dict) else None,
                "classification": kind,
                "unique_articles_added": kept,
                "truncated": isinstance(body, dict) and body.get("truncated") is True,
            }
        )
    saved: list[dict[str, Any]] = []
    saved_keys: set[tuple[str, str, str]] = set()
    for path in sorted(evidence.glob("news-*.json")):
        if path.stem.count("-") != 1:
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        for article in payload.get("articles") or []:
            if not isinstance(article, dict):
                continue
            key = _article_key(article)
            if key in saved_keys or not _article_key_usable(key):
                continue
            saved_keys.add(key)
            saved.append(article)
    return {
        "recovered_historical_unique_articles": len(recovered),
        "campaign_saved_unique_articles": len(saved),
        "new_observations": 0,
        "feeds": feeds,
        "oversized_or_truncated_feeds": [item["file"] for item in feeds if item["classification"] == "OVERSIZED" or item["truncated"]],
        "redirect_feeds": [item["file"] for item in feeds if item["classification"] == "HTTP_REDIRECT_BODY"],
    }


class ResearchWorker:
    def __init__(self, root: Path, transport: MockTransport) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.transport = transport
        self.agent = ContinuousAgent(root)
        self.evidence = root / "evidence"
        self.evidence.mkdir(exist_ok=True)
        self.log_path = root / "worker.log"
        with self.agent.connect() as connection:
            connection.executescript(CAMPAIGN_SCHEMA)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(scheduled_jobs)")}
            if columns and "error_class" not in columns:
                connection.execute("ALTER TABLE scheduled_jobs ADD COLUMN error_class TEXT")
            connection.commit()

    def log(self, message: str, *, level: str = "INFO") -> None:
        if "api-key=" in message:
            from app.services.stage47c_reliability import redact_endpoint

            message = redact_endpoint(message)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")
        if level == "ERROR":
            with self.agent.connect() as connection:
                connection.execute(
                    "INSERT INTO worker_events(level, message, recorded_at) VALUES (?, ?, ?)",
                    (level, message, _iso(datetime.now(timezone.utc))),
                )
                connection.commit()

    def campaign(self) -> dict[str, Any] | None:
        with self.agent.connect() as connection:
            row = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
        return dict(row) if row else None

    def campaign_phrase(self) -> str:
        return STAGE47B_AUTHORIZATION

    def expected_manifest_sha(self) -> str:
        return campaign_manifest()["manifest_sha256"]

    def solana_endpoint(self) -> str:
        return SOLANA_RPC

    def _pause_before_collection(self, now: datetime) -> bool:
        return False

    def _after_provider_result(self, url: str, payload: dict[str, Any]) -> None:
        return None

    def arm(self, confirmation: str, *, operator_action: bool, manifest_sha: str, clock: datetime) -> dict[str, Any]:
        gate = dispatch_stage47_campaign(confirmation, operator_action=operator_action, manifest_sha=manifest_sha, allow_network=False)
        if gate["manifest_sha256"] != manifest_sha:
            raise RuntimeError("MANIFEST_MISMATCH")
        existing = self.campaign()
        if existing and existing.get("expires_at"):
            return existing
        started = clock.astimezone(timezone.utc)
        expires = started + timedelta(seconds=DAY_SECONDS)
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT INTO campaign(id, campaign_id, manifest_sha, authorized_at, started_at, expires_at, worker_state, stop_reason, last_heartbeat, live_execution) VALUES (1, ?, ?, ?, ?, ?, 'STOPPED', NULL, NULL, 0)",
                (CAMPAIGN_ID, manifest_sha, _iso(started), _iso(started), _iso(expires)),
            )
            connection.commit()
        self.log(f"armed expires={_iso(expires)}")
        return self.campaign() or {}

    def acquire_lock(self, clock: datetime, token: str = "primary") -> None:
        pid = os.getpid()
        with self.agent.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT owner_pid, owner_token FROM worker_lock WHERE id = 1").fetchone()
            if row and row["owner_token"] != token and (int(row["owner_pid"]) == pid or pid_alive(int(row["owner_pid"]))):
                connection.rollback()
                raise RuntimeError("WORKER_LOCK_HELD")
            connection.execute(
                "INSERT INTO worker_lock(id, owner_pid, owner_token, acquired_at) VALUES (1, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET owner_pid = excluded.owner_pid, owner_token = excluded.owner_token, acquired_at = excluded.acquired_at",
                (pid, token, _iso(clock)),
            )
            connection.commit()
        self.lock_token = token

    def release_lock(self) -> None:
        with self.agent.connect() as connection:
            connection.execute("DELETE FROM worker_lock WHERE owner_token = ?", (getattr(self, "lock_token", "primary"),))
            connection.commit()

    def _set_state(self, state: str, reason: str | None, clock: datetime) -> None:
        with self.agent.connect() as connection:
            connection.execute(
                "UPDATE campaign SET worker_state = ?, stop_reason = ?, last_heartbeat = ? WHERE id = 1",
                (state, reason, _iso(clock)),
            )
            connection.commit()

    def serve(self, *, clock: Callable[[], datetime], sleeper: Callable[[float], None], confirmation: str, operator_action: bool, manifest_sha: str) -> dict[str, Any]:
        if confirmation != self.campaign_phrase():
            raise RuntimeError("CONFIRMATION_PHRASE_MISMATCH")
        if operator_action is not True:
            raise RuntimeError("OPERATOR_ACTION_REQUIRED")
        if manifest_sha != self.expected_manifest_sha():
            raise RuntimeError("MANIFEST_MISMATCH")
        now = clock()
        row = self.campaign()
        if row is None:
            self.arm(confirmation, operator_action=True, manifest_sha=manifest_sha, clock=now)
            row = self.campaign()
        assert row is not None
        self._persist_execution_mode()
        if row.get("stop_reason") == "OPERATIONAL_FAILURE":
            self.log("refusing to resume an operationally failed campaign")
            return self.status(now)
        if _parse(row["expires_at"]) <= now:
            self._set_state("EXPIRED", "deadline_reached_offline", now)
            self.log("expired without requests")
            return self.status(now)
        self.acquire_lock(now)
        try:
            if not self._disk_ok():
                self._stop_for_disk(now)
                return self.status(now)
            if self._pause_before_collection(now):
                return self.status(now)
            if self.agent.status()["state"] == "STOPPED":
                self.agent.start(clock=now)
            self._set_state("RUNNING", None, now)
            self._mark_missed(now, offline=True)
            for _step in range(8000):
                now = clock()
                current = self.campaign() or row
                if current["worker_state"] == "PAUSED":
                    sleeper(1)
                    continue
                if self.agent.status()["emergency_stop"]:
                    self._set_state("EMERGENCY_STOP", "emergency_stop", now)
                    break
                if current["worker_state"] in {"STOPPED", "EMERGENCY_STOP"} and current.get("stop_reason") == "graceful":
                    break
                if now >= _parse(current["expires_at"]):
                    self._expire(now)
                    break
                if not self._disk_ok():
                    self._stop_for_disk(now)
                    break
                self.agent.heartbeat(clock=now)
                self._set_state("RUNNING", None, now)
                self._mark_missed(now)
                progressed = self._run_due(now)
                if not progressed:
                    with self.agent.connect() as connection:
                        due_now = connection.execute(
                            "SELECT 1 FROM scheduled_jobs WHERE status = 'SCHEDULED' AND due_at <= ? LIMIT 1",
                            (_iso(now),),
                        ).fetchone()
                    if due_now or self._in_progress_news() is not None:
                        sleeper(rpc_spacing_seconds())
                        continue
                    upcoming = self._next_due(now)
                    if upcoming is None or upcoming >= _parse(current["expires_at"]):
                        self._expire(now)
                        break
                    wait = max(0.0, (upcoming - now).total_seconds())
                    sleeper(wait if wait > 0 else rpc_spacing_seconds())
            else:
                self._set_state("FAILED", "step_limit", clock())
                self.log("step limit", level="ERROR")
        except sqlite3.DatabaseError as exc:
            self.log(f"DATABASE_INTEGRITY {exc}", level="ERROR")
            try:
                self._set_state("FAILED", "DATABASE_INTEGRITY", clock())
            except sqlite3.Error:
                pass
            raise
        finally:
            self.release_lock()
        return self.status(clock())

    def request_stop(self, clock: datetime, *, emergency: bool = False) -> None:
        if emergency:
            self.agent.emergency_stop(clock=clock)
            self._set_state("EMERGENCY_STOP", "emergency_stop", clock)
            return
        self._set_state("STOPPED", "graceful", clock)
        if self.agent.status()["state"] == "RUNNING":
            self.agent.stop(clock=clock)

    def pause(self, clock: datetime) -> None:
        self._set_state("PAUSED", "paused", clock)

    def _expire(self, now: datetime) -> None:
        self._close_outside_window(now)
        self._mark_missed(now, force=True)
        self._set_state("EXPIRED", "deadline", now)
        if self.agent.status()["state"] == "RUNNING":
            self.agent.stop(clock=now)
        self.log("campaign expired")

    def _job(self, job_id: str) -> dict[str, Any] | None:
        with self.agent.connect() as connection:
            row = connection.execute("SELECT * FROM scheduled_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def _in_progress_news(self) -> tuple[int, datetime] | None:
        """Oldest news hour that already started. A later slot must not abandon it."""

        with self.agent.connect() as connection:
            row = connection.execute(
                "SELECT job_id, due_at FROM scheduled_jobs WHERE kind = 'news' AND status = 'IN_PROGRESS' ORDER BY due_at LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        hour_text = str(row["job_id"]).split("-", 1)[-1]
        if not hour_text.isdigit():
            return None
        return int(hour_text), _parse(row["due_at"])

    def _save_job(self, job_id: str, kind: str, due: datetime, status: str, provider: str | None = None, purpose: str | None = None, finished: datetime | None = None, error_class: str | None = None) -> None:
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT INTO scheduled_jobs(job_id, kind, due_at, status, provider, purpose, finished_at, error_class) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(job_id) DO UPDATE SET status = excluded.status, finished_at = excluded.finished_at, error_class = excluded.error_class",
                (job_id, kind, _iso(due), status, provider, purpose, _iso(finished) if finished else None, error_class),
            )
            connection.commit()

    def _persist_execution_mode(self) -> None:
        """Record how this process is executing. A later status reader must not invent the mode."""

        if getattr(self, "live_execution", False) is True:
            mode = "GENUINE_HTTP"
        elif getattr(self, "mock", False) is True:
            mode = "MOCK"
        else:
            return
        with self.agent.connect() as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(campaign)")}
            if "execution_mode" not in columns:
                connection.execute("ALTER TABLE campaign ADD COLUMN execution_mode TEXT")
            connection.execute(
                "UPDATE campaign SET execution_mode = ? WHERE id = 1 AND execution_mode IS NULL",
                (mode,),
            )
            connection.commit()

    def _stored_execution_mode(self) -> str:
        with self.agent.connect() as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(campaign)")}
            if "execution_mode" not in columns:
                return "NOT_RECORDED"
            row = connection.execute("SELECT execution_mode FROM campaign WHERE id = 1").fetchone()
        if row is None or not row["execution_mode"]:
            return "NOT_RECORDED"
        return str(row["execution_mode"])

    def _process_health(self, row: dict[str, Any] | None) -> str:
        if not row:
            return "ABSENT"
        state = str(row["worker_state"])
        with self.agent.connect() as connection:
            lock = connection.execute("SELECT owner_pid FROM worker_lock WHERE id = 1").fetchone()
        alive = bool(lock) and pid_alive(int(lock["owner_pid"]))
        if state == "RUNNING":
            return "HEALTHY" if alive else "DEAD"
        return state

    def _close_outside_window(self, now: datetime) -> None:
        """Follow-ups due at or after expiration are outside the window. They are not missed in-window jobs."""

        current = self.campaign()
        if not current:
            return
        expires = _parse(current["expires_at"])
        with self.agent.connect() as connection:
            rows = connection.execute(
                "SELECT job_id, kind, due_at, provider, purpose FROM scheduled_jobs WHERE status = 'SCHEDULED'"
            ).fetchall()
        for item in rows:
            due = _parse(item["due_at"])
            if due >= expires:
                self._save_job(
                    item["job_id"],
                    item["kind"],
                    due,
                    "OUTSIDE_CAMPAIGN_WINDOW",
                    item["provider"],
                    item["purpose"],
                    now,
                    "OUTSIDE_CAMPAIGN_WINDOW",
                )

    def _mark_missed(self, now: datetime, *, force: bool = False, offline: bool = False) -> None:
        """Mark skipped discovery and news slots. Do not drop jobs while this process is waiting on a cooldown."""

        started = _parse((self.campaign() or {})["started_at"])
        elapsed = (now - started).total_seconds()
        slots = int(elapsed // 900)
        for slot in range(0, slots + 1):
            due = started + timedelta(seconds=slot * 900)
            if force or (now - due).total_seconds() > GRACE_SECONDS:
                job_id = f"discover-{slot}"
                if self._job(job_id) is None:
                    self._save_job(job_id, "discovery", due, "MISSED", "gecko", job_id, now)
        hours = int(elapsed // NEWS_INTERVAL)
        for hour in range(0, hours + 1):
            due = started + timedelta(seconds=hour * NEWS_INTERVAL)
            if force or (now - due).total_seconds() > GRACE_SECONDS:
                job_id = f"news-{hour}"
                if self._job(job_id) is None:
                    self._save_job(job_id, "news", due, "MISSED", "news_rss", job_id, now)
        if not (force or offline):
            return
        with self.agent.connect() as connection:
            rows = connection.execute("SELECT job_id, due_at FROM scheduled_jobs WHERE status = 'SCHEDULED'").fetchall()
        for item in rows:
            due = _parse(item["due_at"])
            if (now - due).total_seconds() > GRACE_SECONDS:
                self._save_job(item["job_id"], "scheduled", due, "MISSED", finished=now)

    def _next_due(self, now: datetime) -> datetime | None:
        started = _parse((self.campaign() or {})["started_at"])
        expires = _parse((self.campaign() or {})["expires_at"])
        candidates = []
        elapsed = (now - started).total_seconds()
        slot = int(elapsed // 900)
        for candidate_slot in (slot, slot + 1):
            discovery_due = started + timedelta(seconds=candidate_slot * 900)
            if discovery_due >= now and discovery_due < expires and self._job(f"discover-{candidate_slot}") is None:
                candidates.append(discovery_due)
        hour = int(elapsed // NEWS_INTERVAL)
        for candidate_hour in (hour, hour + 1):
            news_due = started + timedelta(seconds=candidate_hour * NEWS_INTERVAL)
            if news_due >= now and news_due < expires and self._job(f"news-{candidate_hour}") is None:
                candidates.append(news_due)
        with self.agent.connect() as connection:
            row = connection.execute("SELECT due_at FROM scheduled_jobs WHERE status = 'SCHEDULED' AND due_at > ? ORDER BY due_at LIMIT 1", (_iso(now),)).fetchone()
        if row:
            candidates.append(_parse(row["due_at"]))
        return min(candidates) if candidates else None

    def _run_due(self, now: datetime) -> bool:
        try:
            started = _parse((self.campaign() or {})["started_at"])
            elapsed = (now - started).total_seconds()
            slot = int(max(0, elapsed) // 900)
            due = started + timedelta(seconds=slot * 900)
            if self._job(f"discover-{slot}") is None and 0 <= (now - due).total_seconds() <= GRACE_SECONDS:
                return bool(self._discover(slot, due, now))
            pending_news = self._in_progress_news()
            if pending_news is not None:
                pending_hour, pending_due = pending_news
                return bool(self._news(pending_hour, pending_due, now))
            hour = int(max(0, elapsed) // NEWS_INTERVAL)
            news_due = started + timedelta(seconds=hour * NEWS_INTERVAL)
            within_grace = 0 <= (now - news_due).total_seconds() <= GRACE_SECONDS
            if self._job(f"news-{hour}") is None and within_grace:
                return bool(self._news(hour, news_due, now))
            with self.agent.connect() as connection:
                row = connection.execute(
                    "SELECT * FROM scheduled_jobs WHERE status = 'SCHEDULED' AND due_at <= ? ORDER BY due_at LIMIT 1",
                    (_iso(now),),
                ).fetchone()
            if row:
                return bool(self._execute_scheduled(dict(row), now))
            return False
        except sqlite3.DatabaseError:
            raise
        except RuntimeError as exc:
            if str(exc) in FATAL_RUNTIME:
                raise
            self._note_recoverable(f"recoverable runtime {exc}")
            return True
        except Exception as exc:
            self._note_recoverable(f"recoverable job {type(exc).__name__}: {exc}")
            return True

    def _note_recoverable(self, message: str) -> None:
        self.log(message, level="ERROR")

    def _disk_ok(self) -> bool:
        from app.services import stage47_continuous_agent as contract

        return contract.free_disk_bytes(self.root) >= contract.min_free_disk_bytes()

    def _stop_for_disk(self, now: datetime) -> None:
        self._set_state("STOPPED", "LOW_DISK_SPACE", now)
        if self.agent.status()["state"] == "RUNNING":
            self.agent.stop(clock=now)
        self.log("LOW_DISK_SPACE", level="ERROR")

    def _dispatch(
        self,
        call_id: str,
        *,
        provider: str,
        method: str,
        purpose: str,
        url: str,
        rpc_method: str | None,
        clock: datetime,
        rpc_request: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not allowed_request(provider, method, url, rpc_method):
            raise RuntimeError("REJECTED_ENDPOINT")
        if provider == "solana_rpc" and not _rpc_request_is_dispatchable(rpc_request):
            raise RuntimeError("INVALID_RPC_PARAMS")
        if not self._disk_ok():
            self._stop_for_disk(clock)
            return {"status": "LOW_DISK_SPACE"}
        try:
            self.agent.reserve(call_id, provider=provider, method=rpc_method or method, purpose=purpose, clock=clock)
        except RuntimeError as exc:
            text = str(exc)
            if text == "BUDGET_EXHAUSTED":
                return {"status": "SKIPPED_BUDGET"}
            if text.startswith("DUPLICATE_DISPATCH"):
                return {"status": "DUPLICATE"}
            if text in {"RPC_SPACING", "RATE_LIMIT_COOLDOWN", "PROVIDER_SPACING"}:
                return None
            raise
        try:
            payload = self.transport.send(provider, method, url, rpc_method=rpc_method, rpc_request=rpc_request)
        except sqlite3.DatabaseError:
            raise
        except (TimeoutError, ConnectionError, OSError) as exc:
            if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
                self._stop_for_disk(clock)
                self.agent.fail_closed(call_id, "LOW_DISK_SPACE", clock=clock)
                return {"status": "LOW_DISK_SPACE", "error_class": "LOW_DISK_SPACE"}
            self.agent.fail_closed(call_id, "interrupted", clock=clock)
            error_class = "TIMEOUT" if isinstance(exc, TimeoutError) else "NETWORK"
            self.log(f"{error_class} {call_id}", level="ERROR")
            return {"status": "FAILED", "error_class": error_class, "recoverable": True}
        except Exception as exc:
            self.agent.fail_closed(call_id, "interrupted", clock=clock)
            self.log(f"NETWORK {call_id} {type(exc).__name__}", level="ERROR")
            return {"status": "FAILED", "error_class": "NETWORK", "recoverable": True}
        if not isinstance(payload, dict):
            self.agent.fail_closed(call_id, "unexpected_payload", clock=clock)
            return {"status": "FAILED", "error_class": "UNEXPECTED_STRUCTURE", "recoverable": True}
        status = payload.get("status")
        if not isinstance(status, int):
            self.agent.fail_closed(call_id, "unexpected_status", clock=clock)
            return {"status": "FAILED", "error_class": str(payload.get("error_class") or "UNEXPECTED_STRUCTURE"), "recoverable": True}
        retry_after = payload.get("retry_after")
        self.agent.record_result(call_id, http_status=status, retry_after_seconds=retry_after, clock=clock)
        if provider == "solana_rpc" and isinstance(payload.get("body"), dict) and payload["body"].get("jsonrpc") == "2.0":
            request_id = rpc_request.get("id") if isinstance(rpc_request, dict) and "id" in rpc_request else RPC_REQUEST_ID
            classified = classify_solana_rpc_response(payload.get("body"), request_id=request_id, method=str(rpc_method or ""))
            payload = {**payload, "rpc_classification": classified}
            if classified.get("error_class"):
                payload["error_class"] = classified["error_class"]
                with self.agent.connect() as connection:
                    connection.execute(
                        "UPDATE ledger_calls SET status = 'FAILED', error = ? WHERE call_id = ?",
                        (classified["error_class"], call_id),
                    )
                    connection.commit()
        self._after_provider_result(url, payload)
        body = payload.get("body")
        if isinstance(body, str) and len(body) > MAX_EVIDENCE_CHARS:
            body = body[:MAX_EVIDENCE_CHARS]
            payload = {**payload, "body": body, "error_class": payload.get("error_class") or "OVERSIZED"}
        from app.services.stage47c_reliability import redact_endpoint

        record = {"call_id": call_id, "url": redact_endpoint(url), "status": status, "body": body}
        if isinstance(rpc_request, dict):
            record["request"] = rpc_request
            record["request_id"] = rpc_request.get("id")
            record["response_id"] = body.get("id") if isinstance(body, dict) else None
            record["id_matches"] = record["response_id"] == record["request_id"]
        stored = json.dumps(record, default=str)
        secret = os.environ.get("HELIUS_API_KEY", "").strip()
        if secret and secret in stored:
            stored = stored.replace(secret, "[REDACTED]")
        (self.evidence / f"{call_id}.json").write_text(stored, encoding="utf-8")
        return payload

    def _discover(self, slot: int, due: datetime, now: datetime) -> None:
        call_id = f"discover-{slot}"
        payload = self._dispatch(call_id, provider="gecko", method="GET", purpose=call_id, url=NEW_POOLS_URL, rpc_method=None, clock=now)
        if payload is None:
            return False
        if payload.get("status") in {"SKIPPED_BUDGET", "DUPLICATE", "LOW_DISK_SPACE", "FAILED"}:
            self._save_job(call_id, "discovery", due, "FAILED" if payload["status"] == "FAILED" else payload["status"], "gecko", call_id, now, error_class=payload.get("error_class"))
            return True
        http_status = int(payload.get("status") or 200)
        self._save_job(call_id, "discovery", due, "COMPLETED" if http_status == 200 else "FAILED", "gecko", call_id, now, error_class=response_error_class(http_status))
        if http_status != 200:
            return True
        records = parse_new_pools(payload.get("body") if isinstance(payload.get("body"), dict) else {}, retrieved_at=_iso(now)).get("records") or []
        migration = classify_pool_migration(records)
        migrated = {pool for finding in migration["migrations"] for pool in finding["pool_addresses"]}
        for record in records:
            if record.get("pool_address") in migrated:
                record["execution_classifications"] = ["POSSIBLE_POOL_MIGRATION", "MIGRATION_UNVERIFIED"]
        ranked = prioritize_candidates(records)
        with self.agent.connect() as connection:
            planned = connection.execute("SELECT COUNT(*) FROM scheduled_jobs WHERE job_id LIKE 'monitor-%'").fetchone()[0]
        remaining = int(budget_feasibility()["monitoring_reserve_gets"]) - int(planned)
        admitted = self._active_count()
        for pool in ranked["selected"]:
            if admitted >= ACTIVE_CAP:
                self._queue(pool, now)
                continue
            if not can_accept_candidate(monitoring_remaining=remaining, followups=len(FOLLOWUP_OFFSETS)):
                self._queue(pool, now)
                continue
            self._admit(pool, now)
            remaining -= len(FOLLOWUP_OFFSETS)
            admitted += 1
        self._decide(records, now)
        return True

    def _active_count(self) -> int:
        with self.agent.connect() as connection:
            row = connection.execute("SELECT COUNT(*) FROM monitored_pools").fetchone()
        return int(row[0] if row else 0)

    def _queue(self, pool: dict[str, Any], now: datetime) -> None:
        address = str(pool.get("pool_address") or "")
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT INTO waiting_queue(pool_address, queued_at, payload_json) VALUES (?, ?, ?) "
                "ON CONFLICT(pool_address) DO UPDATE SET queued_at = excluded.queued_at, payload_json = excluded.payload_json",
                (address, _iso(now), json.dumps(pool, default=str)),
            )
            connection.commit()
        self.log(f"queued {address}")

    def _admit(self, pool: dict[str, Any], now: datetime) -> None:
        address = str(pool.get("pool_address"))
        with self.agent.connect() as connection:
            existing = connection.execute("SELECT pool_address FROM monitored_pools WHERE pool_address = ?", (address,)).fetchone()
        if existing:
            return
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO monitored_pools(pool_address, admitted_at, payload_json) VALUES (?, ?, ?)",
                (address, _iso(now), json.dumps(pool, default=str)),
            )
            connection.commit()
        for offset in FOLLOWUP_OFFSETS:
            due = now + timedelta(seconds=offset)
            self._save_job(f"monitor-{address}-{offset}", "monitor", due, "SCHEDULED", "gecko", f"{address}|{offset}")
        for rpc_method in ("getAccountInfo", "getTokenLargestAccounts"):
            due = now
            self._save_job(f"security-{address}-{rpc_method}", "security", due, "SCHEDULED", "solana_rpc", f"{address}|{rpc_method}")

    def _execute_scheduled(self, job: dict[str, Any], now: datetime) -> bool:
        if job["kind"] == "monitor":
            return self._monitor_batch(job, now)
        if job["kind"] == "security":
            return self._security_job(job, now)
        self._save_job(job["job_id"], str(job.get("kind") or "scheduled"), _parse(job["due_at"]), "FAILED", finished=now, error_class="UNEXPECTED_JOB")
        return True

    def _monitor_batch(self, job: dict[str, Any], now: datetime) -> bool:
        with self.agent.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM scheduled_jobs WHERE kind = 'monitor' AND status = 'SCHEDULED' AND due_at = ?",
                (job["due_at"],),
            ).fetchall()
        grouped = [dict(row) for row in rows] or [job]
        addresses: list[str] = []
        offset = "0"
        for item in grouped:
            purpose = str(item.get("purpose") or "")
            address, _, offset = purpose.partition("|")
            if address:
                addresses.append(address)
        addresses = sorted(set(addresses))[:30]
        if not addresses:
            self._save_job(job["job_id"], "monitor", _parse(job["due_at"]), "FAILED", "gecko", job.get("purpose"), now, error_class="UNEXPECTED_STRUCTURE")
            return True
        digest = hashlib.sha256(",".join(addresses).encode("utf-8")).hexdigest()[:12]
        call_id = f"monitor-batch-{offset}-{digest}"
        url = GECKO_MULTI + ",".join(addresses)
        payload = self._dispatch(call_id, provider="gecko", method="GET", purpose=f"batch|{','.join(addresses)}|{offset}", url=url, rpc_method=None, clock=now)
        if payload is None:
            return False
        status_name = payload.get("status")
        if status_name in {"SKIPPED_BUDGET", "DUPLICATE", "LOW_DISK_SPACE", "FAILED"} or not isinstance(status_name, int):
            label = "FAILED" if status_name in {"FAILED", None} or not isinstance(status_name, int) else str(status_name)
            for item in grouped:
                self._save_job(item["job_id"], "monitor", _parse(item["due_at"]), label, "gecko", item.get("purpose"), now, error_class=payload.get("error_class"))
            return True
        error_class = response_error_class(status_name)
        job_status = "COMPLETED" if status_name == 200 and error_class is None else "FAILED"
        parsed = parse_multi_pools(payload.get("body") if isinstance(payload.get("body"), dict) else {}, retrieved_at=_iso(now))
        by_address = parsed.get("by_address") or {}
        for item in grouped:
            address = str(item.get("purpose") or "").split("|", 1)[0]
            self._save_job(item["job_id"], "monitor", _parse(item["due_at"]), job_status, "gecko", item.get("purpose"), now, error_class=error_class)
            current = by_address.get(address)
            if isinstance(current, dict):
                self._observe_liquidity(address, current, now)
            if str(item["job_id"]).endswith("-3600"):
                with self.agent.connect() as connection:
                    connection.execute("DELETE FROM monitored_pools WHERE pool_address = ?", (address,))
                    connection.commit()
        return True

    def _observe_liquidity(self, address: str, current: dict[str, Any], now: datetime) -> None:
        with self.agent.connect() as connection:
            row = connection.execute("SELECT payload_json FROM monitored_pools WHERE pool_address = ?", (address,)).fetchone()
        previous = json.loads(row["payload_json"]) if row else None
        if not isinstance(previous, dict):
            previous = None
        classification = classify_execution_liquidity(previous, current)
        current["execution_classifications"] = classification["classifications"]
        assessment = assess_research_security({"holder_concentration": "distributed", "beneficial_ownership": "UNKNOWN"})
        decision = decide_research(current, assessment, observations=2, decided_at=_iso(now))
        decision["observed_quote_change_ratio"] = classification["observed_quote_change_ratio"]
        decision["provider_rolling_h1_percent"] = classification["provider_rolling_h1_percent"]
        self._store_decision(address, decision, now)

    def _verified_mint(self, pool_address: str) -> str:
        with self.agent.connect() as connection:
            row = connection.execute("SELECT payload_json FROM monitored_pools WHERE pool_address = ?", (pool_address,)).fetchone()
        if row is None:
            raise RuntimeError("INVALID_RPC_PARAMS")
        pool = json.loads(row["payload_json"])
        mint = pool.get("base_token_mint") if isinstance(pool, dict) else None
        if not isinstance(pool, dict) or pool.get("base_token_mint_valid") is not True or not isinstance(mint, str):
            raise RuntimeError("INVALID_RPC_PARAMS")
        if not is_valid_pubkey(mint) or mint == pool_address:
            raise RuntimeError("INVALID_RPC_PARAMS")
        return mint

    def _security_job(self, job: dict[str, Any], now: datetime) -> bool:
        pool_address, rpc_method = str(job["purpose"]).split("|", 1)
        endpoint = self.solana_endpoint()
        try:
            mint = self._verified_mint(pool_address)
            request = build_solana_rpc_request(rpc_method, mint)
            assert_solana_rpc_request(request, mint=mint, pool_address=pool_address, method=rpc_method, endpoint=endpoint)
        except RuntimeError as exc:
            if str(exc) == "REJECTED_ENDPOINT":
                raise
            self._save_job(job["job_id"], "security", _parse(job["due_at"]), "FAILED", "solana_rpc", job["purpose"], now, error_class="INVALID_RPC_PARAMS")
            return True
        payload = self._dispatch(
            job["job_id"],
            provider="solana_rpc",
            method="POST",
            purpose=job["purpose"],
            url=endpoint,
            rpc_method=rpc_method,
            clock=now,
            rpc_request=request,
        )
        if payload is None:
            return False
        if payload.get("status") == "DUPLICATE":
            current = self._job(job["job_id"])
            if current and current.get("error_class") == "INVALID_RPC_PARAMS":
                return True
        if payload.get("status") in {"SKIPPED_BUDGET", "DUPLICATE", "LOW_DISK_SPACE", "FAILED"} or not isinstance(payload.get("status"), int):
            label = payload.get("status") if payload.get("status") in {"SKIPPED_BUDGET", "DUPLICATE", "LOW_DISK_SPACE"} else "FAILED"
            self._save_job(job["job_id"], "security", _parse(job["due_at"]), label, "solana_rpc", job["purpose"], now, error_class=payload.get("error_class"))
            return True
        http_status = int(payload["status"])
        classified = payload.get("rpc_classification") if isinstance(payload.get("rpc_classification"), dict) else {}
        error_class = classified.get("error_class") or payload.get("error_class") or response_error_class(http_status)
        job_status = "COMPLETED" if http_status == 200 and not error_class else "FAILED"
        self._save_job(job["job_id"], "security", _parse(job["due_at"]), job_status, "solana_rpc", job["purpose"], now, error_class=error_class)
        accounts: list[dict[str, Any]] = []
        if not error_class and rpc_method == "getTokenLargestAccounts":
            result = payload.get("body", {}).get("result", {}) if isinstance(payload.get("body"), dict) else {}
            value = result.get("value") if isinstance(result, dict) else None
            accounts = [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
        elif not error_class and isinstance(payload.get("body"), list):
            accounts = [item for item in payload["body"] if isinstance(item, dict)]
        evidence, extensions = security_inputs_from_rpc(
            rpc_method,
            mint,
            payload.get("body") if isinstance(payload.get("body"), dict) else None,
            accounts,
            error_class=error_class,
            prior_mint=_stored_mint_body(self.evidence, pool_address) if rpc_method == "getTokenLargestAccounts" else None,
        )
        assessment = assess_research_security(evidence, extensions)
        self._store_decision(job["job_id"], assessment, now)
        return True

    def _ensure_news_table(self) -> None:
        with self.agent.connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS news_feed_results (
                    hour INTEGER NOT NULL,
                    feed_index INTEGER NOT NULL,
                    feed_name TEXT NOT NULL,
                    state TEXT NOT NULL,
                    classification TEXT,
                    error_class TEXT,
                    articles_json TEXT NOT NULL,
                    observation TEXT NOT NULL,
                    PRIMARY KEY (hour, feed_index)
                )"""
            )
            connection.commit()

    def _news_row(self, hour: int, index: int) -> dict[str, Any] | None:
        self._ensure_news_table()
        with self.agent.connect() as connection:
            row = connection.execute(
                "SELECT * FROM news_feed_results WHERE hour = ? AND feed_index = ?",
                (hour, index),
            ).fetchone()
        return dict(row) if row else None

    def _save_news_feed(
        self,
        hour: int,
        index: int,
        name: str,
        *,
        classification: str | None,
        error_class: str | None,
        articles: list[dict[str, Any]],
        observation: str,
    ) -> None:
        self._ensure_news_table()
        bounded = articles[:MAX_NEWS_ARTICLES_PER_FEED]
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT INTO news_feed_results(hour, feed_index, feed_name, state, classification, error_class, articles_json, observation) "
                "VALUES (?, ?, ?, 'COMPLETE', ?, ?, ?, ?) "
                "ON CONFLICT(hour, feed_index) DO UPDATE SET state = 'COMPLETE', classification = excluded.classification, "
                "error_class = excluded.error_class, articles_json = excluded.articles_json, observation = excluded.observation",
                (hour, index, name, classification, error_class, json.dumps(bounded, default=str), observation),
            )
            connection.commit()

    def _recover_feed_evidence(self, hour: int, index: int, source: str) -> tuple[list[dict[str, Any]], str, str | None] | None:
        path = self.evidence / f"news-{hour}-{index}.json"
        if not path.is_file():
            return None
        stored = json.loads(path.read_text(encoding="utf-8"))
        body = stored.get("body") if isinstance(stored, dict) else None
        articles, kind = extract_articles(body, source=source)
        error = None if kind in {"RSS_OR_ATOM", "ARTICLE_LIST", "ARTICLE_OBJECT"} else kind
        slim = [_slim_article(item, source, "recovered_historical") for item in articles if isinstance(item, dict)]
        return slim, kind, error

    def _aggregate_news(self, hour: int) -> dict[str, Any]:
        self._ensure_news_table()
        with self.agent.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM news_feed_results WHERE hour = ? ORDER BY feed_index",
                (hour,),
            ).fetchall()
        seen: set[tuple[str, str, str]] = set()
        articles: list[dict[str, Any]] = []
        feeds: list[dict[str, Any]] = []
        for row in rows:
            stored = json.loads(row["articles_json"]) if row["articles_json"] else []
            kept = 0
            for article in stored if isinstance(stored, list) else []:
                if not isinstance(article, dict):
                    continue
                key = _article_key(article)
                if key in seen or not _article_key_usable(key):
                    continue
                seen.add(key)
                articles.append(article)
                kept += 1
            feeds.append(
                {
                    "feed": row["feed_name"],
                    "classification": row["classification"],
                    "error_class": row["error_class"],
                    "articles": kept,
                    "observation": row["observation"],
                }
            )
        payload = {
            "articles": articles,
            "feeds": feeds,
            "unique_articles": len(articles),
            "new_observations": sum(1 for item in articles if item.get("observation") == "new"),
            "recovered_historical": sum(1 for item in articles if item.get("observation") == "recovered_historical"),
        }
        (self.evidence / f"news-{hour}.json").write_text(json.dumps(payload, default=str), encoding="utf-8")
        return payload

    def _news(self, hour: int, due: datetime, now: datetime) -> bool:
        job_id = f"news-{hour}"
        self._save_job(job_id, "news", due, "IN_PROGRESS", "news_rss", job_id)
        any_failed = False
        feeds = getattr(self, "validation_feeds", None) or DEFAULT_RSS_FEEDS
        for index, feed in enumerate(feeds):
            existing = self._news_row(hour, index)
            if existing and existing["state"] == "COMPLETE":
                if existing.get("error_class"):
                    any_failed = True
                continue
            call_id = f"news-{hour}-{index}"
            payload = self._dispatch(call_id, provider="news_rss", method="GET", purpose=call_id, url=feed["url"], rpc_method=None, clock=now)
            if payload is None:
                self._aggregate_news(hour)
                return False
            status = payload.get("status")
            if status == "LOW_DISK_SPACE":
                self._save_job(job_id, "news", due, "FAILED", "news_rss", job_id, now, error_class="LOW_DISK_SPACE")
                return True
            if status == "SKIPPED_BUDGET":
                self._save_news_feed(hour, index, feed["name"], classification=None, error_class="SKIPPED_BUDGET", articles=[], observation="new")
                any_failed = True
                break
            if status == "DUPLICATE":
                recovered = self._recover_feed_evidence(hour, index, feed["name"])
                if recovered is None:
                    any_failed = True
                    self._save_news_feed(hour, index, feed["name"], classification=None, error_class="DUPLICATE", articles=[], observation="recovered_historical")
                else:
                    articles, kind, error = recovered
                    if error:
                        any_failed = True
                    self._save_news_feed(
                        hour,
                        index,
                        feed["name"],
                        classification=kind,
                        error_class=error,
                        articles=articles,
                        observation="recovered_historical",
                    )
                continue
            if status == "FAILED" or not isinstance(status, int):
                any_failed = True
                self._save_news_feed(
                    hour,
                    index,
                    feed["name"],
                    classification=None,
                    error_class=str(payload.get("error_class") or "JOB_FAILED"),
                    articles=[],
                    observation="new",
                )
                continue
            error_class = response_error_class(status) or payload.get("error_class")
            if error_class:
                any_failed = True
                self._save_news_feed(hour, index, feed["name"], classification=None, error_class=str(error_class), articles=[], observation="new")
                continue
            try:
                parsed, kind = extract_articles(payload.get("body"), source=feed["name"])
            except Exception as exc:
                any_failed = True
                self.log(f"news parse {call_id} {type(exc).__name__}", level="ERROR")
                self._save_news_feed(hour, index, feed["name"], classification=None, error_class="PARSE_ERROR", articles=[], observation="new")
                continue
            if kind not in {"RSS_OR_ATOM", "ARTICLE_LIST", "ARTICLE_OBJECT"}:
                any_failed = True
                self._save_news_feed(hour, index, feed["name"], classification=kind, error_class=kind, articles=[], observation="new")
                continue
            seen: dict[str, set[str]] = {}
            slim = []
            for article in parsed:
                if not isinstance(article, dict):
                    continue
                article["source"] = feed["name"]
                article["feed_id"] = feed["url"]
                article["retrieved_at"] = _iso(now)
                article["canonical_url"] = canonical_article_url(str(article.get("url") or ""))
                classified = classify_article(article, now=now, seen_titles=seen)
                slim.append(_slim_article(classified, feed["name"], "new"))
            self._save_news_feed(hour, index, feed["name"], classification=kind, error_class=None, articles=slim, observation="new")
        final = "FAILED" if any_failed else "COMPLETED"
        self._save_job(job_id, "news", due, final, "news_rss", job_id, now, error_class="NEWS_FEED_FAILED" if any_failed else None)
        self._aggregate_news(hour)
        return True

    def _decide(self, records: list[dict[str, Any]], now: datetime) -> None:
        for pool in records[:ACTIVE_CAP]:
            assessment = assess_research_security({"holder_concentration": "distributed", "beneficial_ownership": "UNKNOWN"})
            decision = decide_research(pool, assessment, observations=1, decided_at=_iso(now))
            self._store_decision(str(pool.get("pool_address")), decision, now)

    def _store_decision(self, candidate_id: str, decision: dict[str, Any], now: datetime) -> None:
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT INTO decisions(candidate_id, decision, decided_at, payload_json) VALUES (?, ?, ?, ?)",
                (candidate_id, str(decision.get("decision") or decision.get("reason")), _iso(now), json.dumps(decision, default=str)),
            )
            connection.commit()

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        current = now or datetime.now(timezone.utc)
        row = self.campaign()
        agent = self.agent.status()
        with self.agent.connect() as connection:
            last = connection.execute("SELECT job_id, status, finished_at FROM scheduled_jobs WHERE status = 'COMPLETED' ORDER BY finished_at DESC LIMIT 1").fetchone()
            upcoming = connection.execute("SELECT job_id, due_at FROM scheduled_jobs WHERE status = 'SCHEDULED' ORDER BY due_at LIMIT 1").fetchone()
            missed = connection.execute("SELECT COUNT(*) FROM scheduled_jobs WHERE status = 'MISSED'").fetchone()[0]
            active = connection.execute("SELECT COUNT(*) FROM monitored_pools").fetchone()[0]
            waiting = connection.execute("SELECT COUNT(*) FROM waiting_queue").fetchone()[0]
            cooldowns = connection.execute("SELECT method, cooldown_until FROM rate_limits WHERE circuit = 'OPEN'").fetchall()
            decision = connection.execute("SELECT decision, decided_at FROM decisions ORDER BY id DESC LIMIT 1").fetchone()
            recent = connection.execute("SELECT decision FROM decisions ORDER BY id DESC LIMIT 5").fetchall()
            error = connection.execute("SELECT message FROM worker_events WHERE level = 'ERROR' ORDER BY id DESC LIMIT 1").fetchone()
        expires = _parse(row["expires_at"]) if row else None
        return {
            "worker_state": row["worker_state"] if row else "STOPPED",
            "authorization_state": "AUTHORIZED" if row else "NOT_AUTHORIZED",
            "campaign_id": row["campaign_id"] if row else None,
            "started_at": row["started_at"] if row else None,
            "expires_at": row["expires_at"] if row else None,
            "remaining_seconds": max(0, int((expires - current).total_seconds())) if expires else None,
            "last_heartbeat": row["last_heartbeat"] if row else agent["last_heartbeat"],
            "budgets_remaining": agent["budgets_remaining"],
            "budgets_used": agent["budgets_used"],
            "active_candidates": active,
            "waiting_queue": waiting,
            "missed_observations": missed,
            "worker_error": error["message"] if error else None,
            "recent_decisions": [item["decision"] for item in recent],
            "last_completed_job": last["job_id"] if last else None,
            "next_scheduled_job": upcoming["job_id"] if upcoming else None,
            "cooldowns": [dict(item) for item in cooldowns],
            "latest_decision": decision["decision"] if decision else "WAIT",
            "emergency_stop": agent["emergency_stop"],
            "stop_reason": row["stop_reason"] if row else None,
            "execution_mode": self._stored_execution_mode(),
            "stored_worker_state": row["worker_state"] if row else "STOPPED",
            "process_health": self._process_health(dict(row) if row else None),
            "live_http": self._stored_execution_mode() == "GENUINE_HTTP",
            "orders_enabled": False,
        }

