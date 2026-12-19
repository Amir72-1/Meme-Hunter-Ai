"""Persistent PAPER_ONLY prospective runner. Importing this module sends nothing."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES, UNKNOWN
from app.services.stage48_engine import DEFAULT_PROFILE, PROFILES, STRATEGY_VERSION, evaluate_checkpoint
from app.services.stage49_holder_intel import security_gate
from app.services.stage46_gecko_discovery import NEW_POOLS_URL, UNKNOWN as GECKO_UNKNOWN, parse_new_pools
from app.services.stage47_worker import GECKO_MULTI, SOLANA_RPC
from app.services.stage47c_reliability import HELIUS_RPC_ORIGIN
from app.services.stage49b1_qualification import (
    EXCEPTIONAL_RESERVE_USD,
    EXIT_LIQUIDITY_REFRESHES,
    GECKO_SOL_USD_FILL_REFRESHES,
    GECKO_SOL_USD_READS,
    LIQUIDITY_REFRESH_RPC,
    QUALIFY_KINDS,
    QUALIFY_RPC_KINDS,
    DISCOVERY_JOB_PRIORITY,
    FRESHNESS_SECONDS,
    HELIUS_QUALIFICATION_PACKAGES,
    QUALIFICATION_RECOVERY_LIMIT,
    RPC_POST_ENTRY_RESERVE,
    RPC_QUALIFICATION_READS,
    RPC_QUALIFICATION_RECOVERY,
    TRADE_OBSERVATION_CEILING,
    SOL_USD_URL,
    block_time_from_rpc,
    campaign_trade_from_body,
    trades_endpoint,
    trades_endpoint_permitted,
    dangerous_extension_names,
    discovered_pools_from_body,
    extension_block,
    fee_bps_from_accounts,
    freshness_decision,
    liquidity_snapshot,
    liquidity_timestamps_compatible,
    classify_holder_owners,
    parse_multiple_accounts,
    pool_liquidity,
    priority_samples,
    rank_market_observation,
    retrieval_is_current,
    rpc_context_slot,
    rent_exemption,
    complete_provider_body,
    classify_fee_response,
    provider_body_bytes,
    sanitized_raw_response,
    FEE_ACCOUNT_ABSENT,
    MAX_PROVIDER_RESPONSE_BYTES,
    sol_usd_from_gecko,
    token_account_fields,
)
from app.services.stage49b1_reliability import (
    DISCOVERY_INTERVAL_SECONDS,
    DISCOVERY_LIMIT,
    NEWS_INTERVAL_SECONDS,
    NEWS_LIMIT,
    NEWS_SOURCE,
    UNQUALIFIED_MARKET_LIMIT,
    apply_mint_evidence,
    classify_retrieved_observation,
    holders_from_rpc,
    observation_record,
    parse_news_feed,
    rpc_allows_holder_sample,
)
from app.services.stage49_paper import (
    FREG_POOL,
    MEDIUM_COST,
    SYNTHETIC,
    campaign_proposal,
    classify_liquidity,
    current_ownership_observation,
    evidence_paper_cost,
    execution_cost_manifest,
    fresh_pool_paper_cost,
    ownership_followup_manifest,
    quote_trade,
    sol_usd_manifest,
)

RUNNER_VERSION = "stage49a4-runner-v1"
CAMPAIGN_ID = "stage49a4-prospective-paper"
TARGET_USD = Decimal("1100")
MONITOR_RESERVE = 2
URGENT_MONITOR_SECONDS = 30
NORMAL_MONITOR_SECONDS = 60
STALE_LOCK_SECONDS = 30
EVIDENCE_AUTHORIZATION_PHRASE = "AUTHORIZE STAGE49A3 EVIDENCE READS"
STATES = (
    "DISCOVERED",
    "GATHERING_EVIDENCE",
    "MONITORING",
    "SECURITY_BLOCKED",
    "INSUFFICIENT_DATA",
    "ENTRY_ELIGIBLE",
    "POSITION_OPEN",
    "EXIT_PENDING",
    "POSITION_CLOSED",
    "REJECTED",
    "EXPIRED",
)


def isolated_stage49a4_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage49a4_offline"


def default_database() -> Path:
    return isolated_stage49a4_dir() / "prospective.db"


def _now_text(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc).isoformat()


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _money(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.00000001")), "f")


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value in (None, "", UNKNOWN):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _sha(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _connect(path: Path) -> sqlite3.Connection:
    if path.name == "meme_hunter.db":
        raise RuntimeError("PRODUCTION_PORTFOLIO_PROTECTED")
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _column_names(connection: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}


def _migrate(connection: sqlite3.Connection) -> None:
    _schema(connection)
    additions = {
        "worker_lock": ("epoch", "ALTER TABLE worker_lock ADD COLUMN epoch INTEGER NOT NULL DEFAULT 1"),
        "budgets": ("monitoring_reserved", "ALTER TABLE budgets ADD COLUMN monitoring_reserved INTEGER NOT NULL DEFAULT 0"),
        "jobs": ("dispatch_state", "ALTER TABLE jobs ADD COLUMN dispatch_state TEXT NOT NULL DEFAULT 'NOT_SENT'"),
        "positions": ("gecko_reserve", "ALTER TABLE positions ADD COLUMN gecko_reserve INTEGER NOT NULL DEFAULT 0"),
    }
    for table, (column, statement) in additions.items():
        if column not in _column_names(connection, table):
            connection.execute(statement)
    job_columns = _column_names(connection, "jobs")
    if "response_json" not in job_columns:
        connection.execute("ALTER TABLE jobs ADD COLUMN response_json TEXT")
    if "accounting_applied" not in job_columns:
        connection.execute("ALTER TABLE jobs ADD COLUMN accounting_applied INTEGER NOT NULL DEFAULT 0")
    if "rpc_reserve" not in _column_names(connection, "positions"):
        connection.execute("ALTER TABLE positions ADD COLUMN rpc_reserve INTEGER NOT NULL DEFAULT 0")
    if "provider_observed_at" not in _column_names(connection, "provider_calls"):
        connection.execute("ALTER TABLE provider_calls ADD COLUMN provider_observed_at TEXT")
    campaign_columns = _column_names(connection, "campaign")
    if "scheduler_phase" not in campaign_columns:
        connection.execute("ALTER TABLE campaign ADD COLUMN scheduler_phase TEXT")
    if "scheduler_reason" not in campaign_columns:
        connection.execute("ALTER TABLE campaign ADD COLUMN scheduler_reason TEXT")
    if "solana_rpc_endpoint" not in campaign_columns:
        connection.execute(
            "ALTER TABLE campaign ADD COLUMN solana_rpc_endpoint TEXT NOT NULL DEFAULT 'https://api.mainnet-beta.solana.com'"
        )
    if "qualification_reserved" not in _column_names(connection, "budgets"):
        connection.execute("ALTER TABLE budgets ADD COLUMN qualification_reserved INTEGER NOT NULL DEFAULT 0")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS raw_responses (
            id INTEGER PRIMARY KEY,
            job_key TEXT NOT NULL UNIQUE,
            provider TEXT NOT NULL,
            rpc_method TEXT,
            http_status INTEGER,
            jsonrpc_error INTEGER NOT NULL,
            jsonrpc_error_code TEXT,
            retrieved_at TEXT NOT NULL,
            body_json TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS news_articles (
            id INTEGER PRIMARY KEY,
            fingerprint TEXT NOT NULL UNIQUE,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            published_at TEXT,
            retrieved_at TEXT NOT NULL,
            credibility TEXT NOT NULL
        )
        """
    )
    connection.commit()


def _schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS campaign (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            campaign_id TEXT NOT NULL,
            mode TEXT NOT NULL,
            strategy TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            state TEXT NOT NULL,
            provider_mode TEXT NOT NULL,
            started_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            heartbeat TEXT,
            emergency_stop INTEGER NOT NULL DEFAULT 0,
            stop_reason TEXT,
            orders_enabled INTEGER NOT NULL DEFAULT 0,
            wallet_connected INTEGER NOT NULL DEFAULT 0,
            spacing_seconds INTEGER NOT NULL,
            activated INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS worker_lock (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            token TEXT NOT NULL,
            heartbeat TEXT NOT NULL,
            epoch INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS budgets (
            provider TEXT PRIMARY KEY,
            maximum INTEGER NOT NULL,
            consumed INTEGER NOT NULL,
            reserved INTEGER NOT NULL,
            monitoring_reserved INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS candidates (
            id INTEGER PRIMARY KEY,
            mint TEXT NOT NULL,
            pool TEXT NOT NULL,
            symbol TEXT NOT NULL,
            state TEXT NOT NULL,
            priority INTEGER NOT NULL,
            discovered_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            next_deadline TEXT,
            history_json TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            rationale TEXT NOT NULL,
            security_decision TEXT NOT NULL,
            cost_assessment TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            UNIQUE (mint, pool)
        );
        CREATE TABLE IF NOT EXISTS transitions (
            id INTEGER PRIMARY KEY,
            candidate_id INTEGER NOT NULL,
            at TEXT NOT NULL,
            from_state TEXT NOT NULL,
            to_state TEXT NOT NULL,
            rationale TEXT NOT NULL,
            evidence_ref TEXT NOT NULL,
            security_decision TEXT NOT NULL,
            cost_assessment TEXT NOT NULL,
            strategy_version TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY,
            job_key TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            provider TEXT NOT NULL,
            priority INTEGER NOT NULL,
            due_at TEXT NOT NULL,
            status TEXT NOT NULL,
            candidate_id INTEGER,
            mint TEXT,
            pool TEXT,
            dispatch_state TEXT NOT NULL DEFAULT 'NOT_SENT',
            response_json TEXT,
            accounting_applied INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS provider_calls (
            id INTEGER PRIMARY KEY,
            job_key TEXT NOT NULL UNIQUE,
            provider TEXT NOT NULL,
            status TEXT NOT NULL,
            at TEXT NOT NULL,
            provider_observed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS provider_cooldown (
            provider TEXT PRIMARY KEY,
            until_at TEXT NOT NULL,
            reason TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS portfolio (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            starting_cash TEXT NOT NULL,
            cash TEXT NOT NULL,
            reserved_cash TEXT NOT NULL,
            realized_pnl TEXT NOT NULL,
            day_loss TEXT NOT NULL,
            peak_equity TEXT
        );
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY,
            client_order_id TEXT NOT NULL UNIQUE,
            mint TEXT NOT NULL,
            pool TEXT NOT NULL,
            side TEXT NOT NULL,
            status TEXT NOT NULL,
            notional TEXT NOT NULL,
            result_class TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fills (
            id INTEGER PRIMARY KEY,
            fill_key TEXT NOT NULL UNIQUE,
            order_id INTEGER NOT NULL UNIQUE,
            cash_delta TEXT NOT NULL,
            quantity TEXT NOT NULL,
            price TEXT,
            cost TEXT NOT NULL,
            invented INTEGER NOT NULL DEFAULT 0,
            result_class TEXT NOT NULL,
            at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS positions (
            id INTEGER PRIMARY KEY,
            mint TEXT NOT NULL,
            pool TEXT NOT NULL,
            quantity TEXT NOT NULL,
            entry_price TEXT NOT NULL,
            cost_basis TEXT NOT NULL,
            peak_price TEXT NOT NULL,
            opened_at TEXT NOT NULL,
            status TEXT NOT NULL,
            partial_taken INTEGER NOT NULL DEFAULT 0,
            gecko_reserve INTEGER NOT NULL DEFAULT 0,
            rpc_reserve INTEGER NOT NULL DEFAULT 0,
            UNIQUE (mint, pool)
        );
        CREATE TABLE IF NOT EXISTS cash_adjustments (
            id INTEGER PRIMARY KEY,
            adjustment_key TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            amount TEXT NOT NULL,
            recoverable INTEGER NOT NULL DEFAULT 0,
            result_class TEXT NOT NULL,
            at TEXT NOT NULL,
            detail TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS equity (
            id INTEGER PRIMARY KEY,
            at TEXT NOT NULL,
            cash TEXT NOT NULL,
            equity TEXT NOT NULL,
            drawdown TEXT
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY,
            at TEXT NOT NULL,
            kind TEXT NOT NULL,
            detail TEXT NOT NULL
        );
        """
    )


def initialize_campaign(
    path: Path,
    *,
    now: datetime,
    provider_mode: str = "mock",
    strategy: str = DEFAULT_PROFILE,
    duration_seconds: int = 7200,
    budgets: dict[str, int] | None = None,
    spacing_seconds: int = 0,
    campaign_id: str = CAMPAIGN_ID,
    solana_rpc_endpoint: str = SOLANA_RPC,
) -> dict[str, Any]:
    """Create the isolated book once. A second call does not reset budgets or cash."""

    if provider_mode not in {"mock", "genuine"}:
        raise RuntimeError("UNKNOWN_PROVIDER_MODE")
    if strategy not in PROFILES:
        raise RuntimeError("UNKNOWN_STRATEGY")
    if solana_rpc_endpoint not in {SOLANA_RPC, HELIUS_RPC_ORIGIN}:
        raise RuntimeError("UNKNOWN_RPC_ENDPOINT")
    limits = budgets or {"gecko": 26, "solana_rpc": 20, "news_rss": 4}
    connection = _connect(path)
    try:
        _migrate(connection)
        existing = connection.execute("SELECT campaign_id, state FROM campaign WHERE id = 1").fetchone()
        if existing is not None:
            return campaign_status(path)
        started = _now_text(now)
        expires = _now_text(now + timedelta(seconds=duration_seconds))
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            INSERT INTO campaign (
                id, campaign_id, mode, strategy, strategy_version, state, provider_mode,
                started_at, expires_at, heartbeat, emergency_stop, orders_enabled,
                wallet_connected, spacing_seconds, activated, solana_rpc_endpoint
            ) VALUES (1, ?, 'PAPER_ONLY', ?, ?, 'RUNNING', ?, ?, ?, NULL, 0, 0, 0, ?, 0, ?)
            """,
            (campaign_id, strategy, STRATEGY_VERSION, provider_mode, started, expires, spacing_seconds, solana_rpc_endpoint),
        )
        connection.execute(
            "INSERT INTO portfolio (id, starting_cash, cash, reserved_cash, realized_pnl, day_loss, peak_equity) VALUES (1, '100', '100', '0', '0', '0', '100')"
        )
        for provider, maximum in limits.items():
            connection.execute(
                "INSERT INTO budgets (provider, maximum, consumed, reserved) VALUES (?, ?, 0, 0)",
                (provider, int(maximum)),
            )
        connection.execute(
            """
            INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES ('discover-0', 'discover', 'gecko', 32, ?, 'SCHEDULED', NULL, NULL, NULL)
            """,
            (started,),
        )
        news_maximum = int(limits.get("news_rss") or 0)
        for index in range(min(NEWS_LIMIT, news_maximum)):
            due = _now_text(now + timedelta(seconds=index * NEWS_INTERVAL_SECONDS))
            connection.execute(
                """
                INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
                VALUES (?, 'news', 'news_rss', 90, ?, 'SCHEDULED', NULL, NULL, NULL)
                """,
                (f"news-{index}", due),
            )
        connection.commit()
    finally:
        connection.close()
    return campaign_status(path)


class ScriptedProvider:
    """Deterministic stand-in. It does not open a socket."""

    def __init__(self, responses: list[dict[str, Any]], *, fail_indexes: set[int] | None = None) -> None:
        self.responses = responses
        self.fail_indexes = fail_indexes or set()
        self.index = 0

    def fetch(self, job: dict[str, Any]) -> dict[str, Any]:
        kind = str(job.get("kind") or "")
        if kind == "news":
            return {"articles": [], "source": "scripted-news"}
        if kind == "holders":
            return {"accounts": [], "holder_sample": "scripted"}
        current = self.index
        self.index += 1
        if current in self.fail_indexes:
            raise RuntimeError("PROVIDER_FAILURE")
        if not self.responses:
            raise RuntimeError("PROVIDER_EMPTY")
        return self.responses[min(current, len(self.responses) - 1)]


class GenuineProvider:
    """Genuine market-data adapter. It stays closed unless a campaign manifest and transport are both supplied."""

    def __init__(self, manifest: dict[str, Any] | None = None, transport: Any = None) -> None:
        self.manifest = manifest
        self.transport = transport

    def fetch(self, job: dict[str, Any]) -> dict[str, Any]:
        if not _genuine_manifest_authorized(self.manifest) or self.transport is None:
            raise RuntimeError("GENUINE_PROVIDER_NOT_AUTHORIZED")
        spec = _genuine_job_spec(self.manifest, job)
        if spec is None:
            raise RuntimeError("REJECTED_ENDPOINT")
        response = self.transport(spec)
        body = response.get("body") if isinstance(response, dict) else {}
        observation = body if isinstance(body, dict) else {}
        return {
            "result_class": "GENUINE_DATA_PAPER",
            "verified_execution": False,
            "costs_known": False,
            "cost_model": "NOT_VERIFIED",
            "synthetic_cost_model_used": False,
            "orders_enabled": False,
            "wallet_connected": False,
            "mint": observation.get("mint") or job.get("mint"),
            "pool": observation.get("pool") or job.get("pool"),
            "symbol": observation.get("symbol") or "",
            "price_usd": observation.get("price_usd", UNKNOWN),
            "reserve_usd": observation.get("reserve_usd", UNKNOWN),
            "security_available": observation.get("security_available") is True,
            "identity_verified": observation.get("identity_verified") is True,
            "owners_verified": observation.get("owners_verified") is True,
            "http_status": response.get("status") if isinstance(response, dict) else None,
        }


class ProviderRateLimit(RuntimeError):
    """A provider refused the call. The consumed request is not sent again."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("RATE_LIMITED")
        self.retry_after_seconds = max(int(retry_after_seconds), 0)


_READ_RPC = frozenset(
    {
        "getAccountInfo",
        "getTokenAccountBalance",
        "getTokenLargestAccounts",
        "getRecentPrioritizationFees",
        "getMinimumBalanceForRentExemption",
        "getMultipleAccounts",
        "getBlockTime",
    }
)
_FORBIDDEN_RPC = frozenset({"sendTransaction", "simulateTransaction", "requestAirdrop", "signTransaction"})


def _campaign_rpc_endpoint(job: dict[str, Any]) -> str:
    """Use the campaign origin. An API key is never part of the request spec."""

    requested = job.get("rpc_endpoint")
    if requested in {SOLANA_RPC, HELIUS_RPC_ORIGIN}:
        return str(requested)
    return SOLANA_RPC


def campaign_rpc_post_url(spec: dict[str, Any]) -> str:
    """Build the POST URL. The Helius key is attached here and must not be logged."""

    endpoint = str(spec.get("endpoint") or "")
    if endpoint == HELIUS_RPC_ORIGIN:
        from app.services.stage47c_reliability import helius_rpc_url

        return helius_rpc_url()
    return endpoint


def campaign_request_spec(job: dict[str, Any]) -> dict[str, Any] | None:
    """One read-only request for a fresh candidate. It does not name a historical pool."""

    kind = str(job.get("kind") or "")
    rpc_endpoint = _campaign_rpc_endpoint(job)
    pool = str(job.get("pool") or "")
    mint = str(job.get("mint") or "")
    if kind == "discover":
        return {"provider": "gecko", "method": "GET", "endpoint": NEW_POOLS_URL, "rpc_method": None, "params": None, "follow_redirects": False}
    if kind in {"monitor", "exit_check"} and pool:
        return {
            "provider": "gecko",
            "method": "GET",
            "endpoint": trades_endpoint(pool),
            "rpc_method": None,
            "params": None,
            "follow_redirects": False,
        }
    if kind in {"security", "mint_screen"} and mint:
        return {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": rpc_endpoint,
            "rpc_method": "getAccountInfo",
            "params": [mint, {"encoding": "base64"}],
            "follow_redirects": False,
        }
    if kind == "holders" and mint:
        return {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": rpc_endpoint,
            "rpc_method": "getTokenLargestAccounts",
            "params": [mint],
            "follow_redirects": False,
        }
    if kind == "news":
        return {"provider": "news_rss", "method": "GET", "endpoint": "https://www.coindesk.com/arc/outboundfeeds/rss/", "rpc_method": None, "params": None, "follow_redirects": False}
    if kind in {"pool", "pool_route"} and pool:
        return {"provider": "solana_rpc", "method": "POST", "endpoint": rpc_endpoint, "rpc_method": "getAccountInfo", "params": [pool, {"encoding": "base64"}], "follow_redirects": False}
    if kind in {"token_accounts", "owners", "fees", "vaults"}:
        addresses = job.get("addresses") if isinstance(job.get("addresses"), list) else []
        if not addresses:
            return None
        encoding = "jsonParsed" if kind == "token_accounts" else "base64"
        options = {"encoding": encoding, "commitment": "confirmed"}
        return {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": rpc_endpoint,
            "rpc_method": "getMultipleAccounts",
            "params": [addresses, options],
            "follow_redirects": False,
        }
    if kind == "liquidity_refresh":
        addresses = job.get("addresses") if isinstance(job.get("addresses"), list) else []
        if not addresses:
            return None
        return {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": rpc_endpoint,
            "rpc_method": "getMultipleAccounts",
            "params": [addresses, {"encoding": "base64", "commitment": "confirmed"}],
            "follow_redirects": False,
        }
    if kind == "liquidity_time":
        slot = job.get("slot")
        if isinstance(slot, bool) or not isinstance(slot, int):
            return None
        return {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": rpc_endpoint,
            "rpc_method": "getBlockTime",
            "params": [slot],
            "follow_redirects": False,
        }
    if kind == "priority":
        return {"provider": "solana_rpc", "method": "POST", "endpoint": rpc_endpoint, "rpc_method": "getRecentPrioritizationFees", "params": [], "follow_redirects": False}
    if kind == "rent":
        return {
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": rpc_endpoint,
            "rpc_method": "getMinimumBalanceForRentExemption",
            "params": [165],
            "follow_redirects": False,
        }
    if kind in {"sol_usd", "sol_usd_refresh"}:
        return {"provider": "gecko", "method": "GET", "endpoint": SOL_USD_URL, "rpc_method": None, "params": None, "follow_redirects": False}
    return None


def campaign_request_permitted(spec: dict[str, Any]) -> bool:
    if spec.get("follow_redirects") is True or spec.get("rpc_method") in _FORBIDDEN_RPC:
        return False
    endpoint = str(spec.get("endpoint") or "")
    if spec.get("method") == "GET" and spec.get("provider") == "gecko":
        return endpoint == NEW_POOLS_URL or endpoint.startswith(GECKO_MULTI) or endpoint == SOL_USD_URL or trades_endpoint_permitted(endpoint)
    if spec.get("method") == "POST" and spec.get("provider") == "solana_rpc":
        return endpoint in {SOLANA_RPC, HELIUS_RPC_ORIGIN} and spec.get("rpc_method") in _READ_RPC and isinstance(spec.get("params"), list)
    if spec.get("method") == "GET" and spec.get("provider") == "news_rss":
        return endpoint.startswith("https://")
    return False


def _retry_after_seconds(response: dict[str, Any]) -> int:
    headers = response.get("headers") if isinstance(response.get("headers"), dict) else {}
    raw = headers.get("Retry-After", headers.get("retry-after", "10"))
    try:
        return max(int(raw), 0)
    except (TypeError, ValueError):
        return 10


def _provider_timestamp(value: Any) -> str | None:
    if isinstance(value, str) and value and value not in {UNKNOWN, GECKO_UNKNOWN}:
        return value
    return None


def observation_from_campaign_response(job: dict[str, Any], response: dict[str, Any], retrieved_at: str) -> dict[str, Any]:
    """Normalize one HTTP body. Retrieval time is never stored as a provider timestamp."""

    body = response.get("body") if isinstance(response.get("body"), dict) else {}
    if provider_body_bytes(body) > MAX_PROVIDER_RESPONSE_BYTES:
        body = {}
    evidence = body.get("campaign_evidence") if isinstance(body.get("campaign_evidence"), dict) else {}
    parsed: dict[str, Any] = {}
    if isinstance(body.get("data"), list):
        parsed_pools = parse_new_pools(body, retrieved_at=retrieved_at)
        records = [row for row in parsed_pools.get("records") or [] if isinstance(row, dict)]
        wanted = str(job.get("pool") or "")
        chosen = next((row for row in records if wanted and row.get("pool_address") == wanted), records[0] if records else None)
        if isinstance(chosen, dict):
            parsed = {
                "pool": None if chosen.get("pool_address") in (None, GECKO_UNKNOWN) else chosen.get("pool_address"),
                "mint": None if chosen.get("base_token_mint") in (None, GECKO_UNKNOWN) else chosen.get("base_token_mint"),
                "symbol": "" if chosen.get("token_symbol") in (None, GECKO_UNKNOWN) else chosen.get("token_symbol"),
                "price_usd": None if chosen.get("price_usd") in (None, GECKO_UNKNOWN) else chosen.get("price_usd"),
                "reserve_usd": None if chosen.get("reserve_in_usd") in (None, GECKO_UNKNOWN) else chosen.get("reserve_in_usd"),
                "transactions": chosen.get("transactions"),
            }
    parsed_transactions = parsed.get("transactions") if isinstance(parsed.get("transactions"), dict) else {}
    parsed_m5 = parsed_transactions.get("m5") if isinstance(parsed_transactions.get("m5"), dict) else {}

    def _activity(name: str) -> Any:
        if name in evidence:
            return evidence.get(name)
        value = parsed_m5.get(name)
        return value if isinstance(value, int) else 0

    provider_observed_at = _provider_timestamp(evidence.get("provider_observed_at"))
    attribute_time = None
    if isinstance(body.get("data"), list) and body["data"] and isinstance(body["data"][0], dict):
        attributes = body["data"][0].get("attributes") if isinstance(body["data"][0].get("attributes"), dict) else {}
        attribute_time = _provider_timestamp(attributes.get("pool_updated_at"))
    articles = parse_news_feed(body, retrieved_at, source=NEWS_SOURCE) if str(job.get("kind") or "") == "news" else []
    observation = {
        "result_class": "GENUINE_DATA_PAPER",
        "verified_execution": False,
        "synthetic_cost_model_used": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "retrieved_at": retrieved_at,
        "provider_observed_at": provider_observed_at or attribute_time,
        "http_status": response.get("status"),
        "mint": parsed.get("mint") or evidence.get("mint") or job.get("mint"),
        "pool": parsed.get("pool") or evidence.get("pool") or job.get("pool"),
        "symbol": parsed.get("symbol") or evidence.get("symbol") or "",
        "price_usd": parsed.get("price_usd") if parsed.get("price_usd") is not None else evidence.get("price_usd", UNKNOWN),
        "reserve_usd": parsed.get("reserve_usd") if parsed.get("reserve_usd") is not None else evidence.get("reserve_usd", UNKNOWN),
        "buys": _activity("buys"),
        "sells": _activity("sells"),
        "buyers": _activity("buyers"),
        "transactions": parsed_transactions or None,
        "observed_at": evidence.get("observed_at"),
        "security_available": evidence.get("security_available") is True,
        "identity_verified": evidence.get("identity_verified") is True,
        "owners_verified": evidence.get("owners_verified") is True,
        "mint_authority": evidence.get("mint_authority", UNKNOWN),
        "freeze_authority": evidence.get("freeze_authority", UNKNOWN),
        "liquidity_withdraw_authority": evidence.get("liquidity_withdraw_authority", UNKNOWN),
        "supply": evidence.get("supply", UNKNOWN),
        "accounts": evidence.get("accounts") or [],
        "liquidity": evidence.get("liquidity") if isinstance(evidence.get("liquidity"), dict) else None,
        "evidence_records": evidence.get("evidence_records") if isinstance(evidence.get("evidence_records"), dict) else None,
        "news_match": evidence.get("news_match") is True,
        "extensions_present": evidence.get("extensions_present") or [],
        "articles": articles,
        "discovered_pools": discovered_pools_from_body(body, retrieved_at) if str(job.get("kind") or "") == "discover" else [],
        "provider_body": body if isinstance(body, dict) else {},
        "raw_provider": {**sanitized_raw_response({"status": response.get("status"), "body": body}), "rpc_method": job.get("rpc_method")},
        "synthetic_campaign_evidence": bool(evidence) and evidence.get("security_available") is True,
    }
    if str(job.get("kind") or "") in {"monitor", "exit_check"} and not evidence:
        trade = campaign_trade_from_body(
            body,
            pool=str(job.get("pool") or ""),
            mint=str(job.get("mint") or ""),
            retrieved_at=retrieved_at,
        )
        observation["trade_decision"] = trade
        observation["reserve_usd"] = UNKNOWN
        observation["liquidity"] = None
        observation["provider_observed_at"] = None
        observation["price_usd"] = UNKNOWN
        observation["executable_fill"] = False
        if trade.get("accepted") is True:
            observation["price_usd"] = trade["price_usd"]
            observation["provider_observed_at"] = trade["provider_observed_at"]
            observation["observed_at"] = trade["trade_id"]
            observation["trade_id"] = trade["trade_id"]
        else:
            observation["trade_reject_reason"] = trade.get("reason")
    if str(job.get("kind") or "") in {"security", "mint_screen"}:
        observation = apply_mint_evidence(observation, body)
    if str(job.get("kind") or "") == "holders":
        sample = holders_from_rpc(body)
        if sample is not None:
            observation["accounts"] = sample.get("accounts") or []
            observation["holder_decode_reason"] = sample.get("reason")
    return observation


class GenuineCampaignProvider:
    """Read-only transport for a fresh paper campaign. It builds no transactions."""

    def __init__(self, transport: Any) -> None:
        self.transport = transport

    def fetch(self, job: dict[str, Any]) -> dict[str, Any]:
        spec = campaign_request_spec(job)
        if spec is None or not campaign_request_permitted(spec) or self.transport is None:
            raise RuntimeError("REJECTED_ENDPOINT")
        response = self.transport(spec)
        if not isinstance(response, dict):
            raise RuntimeError("PROVIDER_FAILURE")
        if response.get("status") == 429:
            raise ProviderRateLimit(_retry_after_seconds(response))
        if response.get("status") != 200:
            raise RuntimeError("PROVIDER_FAILURE")
        body = response.get("body") if isinstance(response.get("body"), dict) else {}
        if provider_body_bytes(body) > MAX_PROVIDER_RESPONSE_BYTES:
            raise RuntimeError("RESPONSE_TOO_LARGE")
        return observation_from_campaign_response(job, response, retrieved_at="")


# A fetched account or mint proved this outcome. Missing and unavailable evidence is not in this set.
TERMINAL_QUALIFICATION_SLOT_RELEASE_REASONS = frozenset(
    {
        "OWNER_IS_NOT_A_SYSTEM_WALLET",
        "WRONG_PROGRAM",
        "TOKEN2022_EXTENSION_SEMANTICS_NOT_VERIFIED",
        "POOL_LAYOUT_UNSUPPORTED",
        "TRUNCATED_ACCOUNT",
        "UNSUPPORTED_POOL_VERSION",
        "MISSING_DOCUMENTED_TAIL",
        "UNSUPPORTED_BONDING_CURVE_LAYOUT",
        "BONDING_CURVE_COMPLETE",
        "BONDING_CURVE_MIGRATED",
        "UNSUPPORTED_QUOTE_MINT",
        "UNSUPPORTED_QUOTE_VALUATION",
        "BONDING_CURVE_IDENTITY_MISMATCH",
        "BONDING_CURVE_RESERVES_UNUSABLE",
        "UNSUPPORTED_POOL_PROGRAM",
        "BONDING_CURVE_VAULT_MISMATCH",
        "UNSUPPORTED_CONFIG_LAYOUT",
        "FEE_ACCOUNT_ABSENT",
    }
)


def qualification_occupies_slot(qualification: dict[str, Any] | None) -> bool:
    """Keep the qualification record. Release the slot only for a deterministic terminal stop."""

    if not isinstance(qualification, dict):
        return False
    status = qualification.get("status")
    reason = qualification.get("reason")
    if status in {"ACTIVE", "COMPLETE"}:
        return True
    if status == "REJECTED":
        return reason not in {"MINT_AUTHORITY_PRESENT", "DANGEROUS_EXTENSION"}
    if status != "INCOMPLETE":
        return False
    return reason not in TERMINAL_QUALIFICATION_SLOT_RELEASE_REASONS


class ProspectiveRunner:
    def __init__(
        self,
        path: Path,
        provider: Any,
        *,
        token: str | None = None,
        stale_seconds: int = STALE_LOCK_SECONDS,
        disk_free: int | None = None,
        min_free_disk: int = MIN_FREE_DISK_BYTES,
        fault: str | None = None,
    ) -> None:
        self.path = path
        self.provider = provider
        self.token = token or uuid4().hex
        self.stale_seconds = stale_seconds
        self.disk_free = disk_free if disk_free is not None else shutil.disk_usage(path.parent if path.parent.exists() else Path.cwd()).free
        self.min_free_disk = min_free_disk
        self.fault = fault
        self.epoch: int | None = None
        self._defer_discovery = False
        self.connection = _connect(path)
        _migrate(self.connection)

    def close(self) -> None:
        self.connection.close()

    def release(self) -> None:
        self.connection.execute("DELETE FROM worker_lock WHERE token = ?", (self.token,))
        self.connection.commit()

    def emergency_stop(self, now: datetime, reason: str) -> dict[str, Any]:
        self.connection.execute(
            "UPDATE campaign SET emergency_stop = 1, stop_reason = ?, state = 'STOPPED', heartbeat = ? WHERE id = 1",
            (reason, _now_text(now)),
        )
        self.connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, 'emergency_stop', ?)",
            (_now_text(now), reason),
        )
        self.connection.commit()
        return self.status()

    def status(self) -> dict[str, Any]:
        campaign = self.connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
        portfolio = self.connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        positions = self.connection.execute("SELECT * FROM positions WHERE status != 'CLOSED'").fetchall()
        orders = self.connection.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"]
        budgets = {row["provider"]: dict(row) for row in self.connection.execute("SELECT * FROM budgets")}
        latest_equity = self.connection.execute("SELECT * FROM equity ORDER BY id DESC LIMIT 1").fetchone()
        unresolved = [row["mint"] for row in positions]
        cost_rows = self.connection.execute("SELECT cost FROM fills").fetchall()
        execution_costs = _money(sum((Decimal(row["cost"]) for row in cost_rows), Decimal("0")))
        equity_text = None if latest_equity is None else latest_equity["equity"]
        if not positions:
            unrealized = "0"
        elif equity_text in (None, UNKNOWN) or portfolio is None:
            unrealized = UNKNOWN
        else:
            basis = sum((Decimal(row["cost_basis"]) for row in positions), Decimal("0"))
            unrealized = _money(Decimal(equity_text) - Decimal(portfolio["cash"]) - basis)
        return {
            "mode": "PAPER_ONLY",
            "agent_state": None if campaign is None else campaign["state"],
            "strategy": None if campaign is None else campaign["strategy"],
            "strategy_version": STRATEGY_VERSION,
            "provider_mode": None if campaign is None else campaign["provider_mode"],
            "expires_at": None if campaign is None else campaign["expires_at"],
            "heartbeat": None if campaign is None else campaign["heartbeat"],
            "emergency_stop": bool(campaign["emergency_stop"]) if campaign else False,
            "stop_liquidates_positions": False,
            "unresolved_positions": unresolved,
        "unresolved_open_positions": unresolved,
            "orders_enabled": False,
            "wallet_connected": False,
            "activated": False,
            "virtual_cash": None if portfolio is None else portfolio["cash"],
            "reserved_cash": None if portfolio is None else portfolio["reserved_cash"],
            "realized_pnl": None if portfolio is None else portfolio["realized_pnl"],
            "open_positions": len(positions),
            "orders": orders,
            "budgets": {
                name: {
                    "maximum": item["maximum"],
                    "consumed": item["consumed"],
                    "reserved": item["reserved"],
                    "monitoring_reserved": item["monitoring_reserved"] if "monitoring_reserved" in item.keys() else 0,
                    "qualification_reserved": item["qualification_reserved"] if "qualification_reserved" in item.keys() else 0,
                }
                for name, item in budgets.items()
            },
            "equity": equity_text,
            "unrealized_pnl": unrealized,
            "execution_costs": execution_costs,
            "drawdown": None if latest_equity is None else latest_equity["drawdown"],
            "result_class": _result_class(None if campaign is None else campaign["provider_mode"]),
            "execution_ready": False,
            "target_is_not_a_limit_input": True,
            "aspirational_target_usd": format(TARGET_USD, "f"),
            "scheduler_phase": None if campaign is None else campaign["scheduler_phase"] if "scheduler_phase" in campaign.keys() else None,
            "scheduler_reason": None if campaign is None else campaign["scheduler_reason"] if "scheduler_reason" in campaign.keys() else None,
        }

    def tick(self, now: datetime) -> list[dict[str, Any]]:
        self._guard_disk(now)
        self._acquire(now)
        self._recover_requests(now)
        self._expire(now)
        if self.connection.execute("SELECT state FROM campaign WHERE id = 1").fetchone()["state"] != "RUNNING":
            self.connection.execute(
                "UPDATE campaign SET scheduler_phase = 'EXPIRED', scheduler_reason = COALESCE(stop_reason, 'deadline'), heartbeat = ? WHERE id = 1",
                (_now_text(now),),
            )
            self.connection.execute("UPDATE worker_lock SET heartbeat = ? WHERE token = ?", (_now_text(now), self.token))
            self.connection.commit()
            return []
        self._defer_discovery = (
            self.connection.execute("SELECT 1 FROM positions WHERE status != 'CLOSED'").fetchone() is not None
        )
        processed = []
        for _ in range(12):
            job = self._next_job(now)
            if job is None:
                break
            processed.append(self._process(job, now))
        self._recover_schedule(now)
        self._mark_equity(now)
        self.connection.execute("UPDATE campaign SET heartbeat = ? WHERE id = 1", (_now_text(now),))
        self.connection.execute(
            "UPDATE worker_lock SET heartbeat = ? WHERE token = ?",
            (_now_text(now), self.token),
        )
        self.connection.commit()
        return processed

    def _guard_disk(self, now: datetime) -> None:
        if self.disk_free >= self.min_free_disk:
            return
        self.connection.execute(
            "UPDATE campaign SET emergency_stop = 1, stop_reason = 'LOW_DISK' WHERE id = 1 AND emergency_stop = 0"
        )
        self.connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, 'low_disk', 'new entries blocked')",
            (_now_text(now),),
        )
        self.connection.commit()

    def _acquire(self, now: datetime) -> None:
        current = _now_text(now)
        row = self.connection.execute("SELECT token, heartbeat, epoch FROM worker_lock WHERE id = 1").fetchone()
        if row is not None and self.epoch is not None and int(row["epoch"]) != self.epoch:
            raise RuntimeError("STALE_WORKER")
        if row is None:
            epoch = 1
        elif row["token"] == self.token:
            epoch = int(row["epoch"])
        else:
            age = (_parse_time(current) - _parse_time(row["heartbeat"])).total_seconds()
            if age < self.stale_seconds:
                raise RuntimeError("WORKER_LOCK_HELD")
            epoch = int(row["epoch"]) + 1
        self.connection.execute(
            """
            INSERT INTO worker_lock (id, token, heartbeat, epoch) VALUES (1, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET token = excluded.token, heartbeat = excluded.heartbeat, epoch = excluded.epoch
            """,
            (self.token, current, epoch),
        )
        self.connection.commit()
        self.epoch = epoch

    def _fence(self) -> None:
        row = self.connection.execute("SELECT token, epoch FROM worker_lock WHERE id = 1").fetchone()
        if row is None or row["token"] != self.token or self.epoch is None or int(row["epoch"]) != self.epoch:
            raise RuntimeError("STALE_WORKER")

    def _expire(self, now: datetime) -> None:
        campaign = self.connection.execute("SELECT expires_at, state FROM campaign WHERE id = 1").fetchone()
        if campaign and campaign["state"] == "RUNNING" and _parse_time(_now_text(now)) >= _parse_time(campaign["expires_at"]):
            self._close_abandoned_qualifications(now, "campaign deadline")
            self.connection.execute("UPDATE campaign SET state = 'EXPIRED', stop_reason = 'deadline' WHERE id = 1")
            self.connection.commit()

    def _next_job(self, now: datetime) -> sqlite3.Row | None:
        campaign = self.connection.execute("SELECT spacing_seconds FROM campaign WHERE id = 1").fetchone()
        spacing = int(campaign["spacing_seconds"]) if campaign else 0
        rows = self.connection.execute(
            """
            SELECT * FROM jobs
            WHERE status = 'SCHEDULED' AND due_at <= ?
            ORDER BY priority ASC, due_at ASC, id ASC
            """,
            (_now_text(now),),
        ).fetchall()
        for row in rows:
            cooldown = self.connection.execute(
                "SELECT until_at FROM provider_cooldown WHERE provider = ?",
                (row["provider"],),
            ).fetchone()
            if cooldown is not None and _parse_time(cooldown["until_at"]) > _parse_time(_now_text(now)):
                continue
            last = self.connection.execute(
                "SELECT at FROM provider_calls WHERE provider = ? ORDER BY id DESC LIMIT 1",
                (row["provider"],),
            ).fetchone()
            if last is not None and spacing and (_parse_time(_now_text(now)) - _parse_time(last["at"])).total_seconds() < spacing:
                continue
            if row["provider"] == "gecko" and spacing >= 12 and not self._gecko_rolling_window_allows(now):
                continue
            if row["kind"] == "discover" and self._defer_discovery:
                continue
            budget = self.connection.execute("SELECT * FROM budgets WHERE provider = ?", (row["provider"],)).fetchone()
            if budget is None or not self._budget_allows(budget, row):
                continue
            return row
        return None

    def _gecko_rolling_window_allows(self, now: datetime) -> bool:
        """At most five GeckoTerminal calls in any rolling minute."""

        recent = self.connection.execute(
            "SELECT at FROM provider_calls WHERE provider = 'gecko' ORDER BY id DESC LIMIT 5"
        ).fetchall()
        if len(recent) < 5:
            return True
        oldest = _parse_time(recent[-1]["at"])
        return (_parse_time(_now_text(now)) - oldest).total_seconds() >= 60

    def _budget_allows(self, budget: sqlite3.Row, job: sqlite3.Row) -> bool:
        held = int(budget["qualification_reserved"]) if "qualification_reserved" in budget.keys() else 0
        inflight = int(budget["consumed"]) + int(budget["reserved"])
        if (job["kind"] in QUALIFY_KINDS or job["kind"] == "sol_usd_refresh") and held > 0:
            return inflight < int(budget["maximum"])
        if inflight + held >= int(budget["maximum"]):
            return False
        if job["kind"] in {"monitor", "exit_check", "liquidity_refresh", "liquidity_time"}:
            return True
        return inflight + held + int(budget["monitoring_reserved"]) < int(budget["maximum"])

    def _recover_requests(self, now: datetime) -> None:
        """Release reservations that never reached dispatch. Never refetch a dispatched job."""

        self._fence()
        pending = self.connection.execute(
            "SELECT * FROM jobs WHERE status = 'RESERVED' AND dispatch_state = 'NOT_SENT'"
        ).fetchall()
        for job in pending:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.execute(
                "UPDATE budgets SET reserved = MAX(reserved - 1, 0) WHERE provider = ?",
                (job["provider"],),
            )
            self.connection.execute(
                "UPDATE jobs SET status = 'SCHEDULED' WHERE job_key = ? AND dispatch_state = 'NOT_SENT'",
                (job["job_key"],),
            )
            self.connection.commit()
        self.connection.execute(
            """
            UPDATE jobs
            SET status = 'UNRESOLVED'
            WHERE dispatch_state = 'DISPATCHED' AND response_json IS NULL AND status NOT IN ('FAILED', 'UNRESOLVED', 'COMPLETED')
            """
        )
        self.connection.commit()
        ready = self.connection.execute(
            "SELECT * FROM jobs WHERE accounting_applied = 0 AND response_json IS NOT NULL AND status = 'RESPONDED'"
        ).fetchall()
        for job in ready:
            self._apply_persisted(job, now)

    def _reserve_request(self, job: sqlite3.Row, now: datetime) -> None:
        self._fence()
        self.connection.execute("BEGIN IMMEDIATE")
        self._fence()
        cursor = self.connection.execute(
            "UPDATE jobs SET status = 'RESERVED', dispatch_state = 'NOT_SENT' WHERE job_key = ? AND status = 'SCHEDULED'",
            (job["job_key"],),
        )
        if cursor.rowcount != 1:
            self.connection.rollback()
            raise RuntimeError("REQUEST_NOT_SCHEDULABLE")
        self.connection.execute("UPDATE budgets SET reserved = reserved + 1 WHERE provider = ?", (job["provider"],))
        self.connection.commit()
        if self.fault == "before_dispatch":
            self.fault = None
            raise RuntimeError("INJECTED_CRASH")

    def _mark_dispatched(self, job: sqlite3.Row, now: datetime) -> None:
        """Commit consumption before the provider call. A later crash cannot give this call back."""

        self._fence()
        self.connection.execute("BEGIN IMMEDIATE")
        self._fence()
        self.connection.execute(
            "UPDATE jobs SET dispatch_state = 'DISPATCHED' WHERE job_key = ? AND dispatch_state = 'NOT_SENT'",
            (job["job_key"],),
        )
        self.connection.execute(
            """
            UPDATE budgets
            SET reserved = MAX(reserved - 1, 0), consumed = consumed + 1
            WHERE provider = ?
            """,
            (job["provider"],),
        )
        if job["kind"] in {"monitor", "exit_check", "liquidity_refresh", "liquidity_time"}:
            self.connection.execute(
                "UPDATE budgets SET monitoring_reserved = MAX(monitoring_reserved - 1, 0) WHERE provider = ? AND monitoring_reserved > 0",
                (job["provider"],),
            )
        if job["kind"] == "sol_usd_refresh":
            self.connection.execute(
                "UPDATE budgets SET qualification_reserved = MAX(qualification_reserved - 1, 0) WHERE provider = 'gecko' AND qualification_reserved > 0"
            )
        if job["kind"] in QUALIFY_KINDS:
            self.connection.execute(
                "UPDATE budgets SET qualification_reserved = MAX(qualification_reserved - 1, 0) WHERE provider = ? AND qualification_reserved > 0",
                (job["provider"],),
            )
        self.connection.execute(
            "INSERT OR IGNORE INTO provider_calls (job_key, provider, status, at) VALUES (?, ?, 'DISPATCHED', ?)",
            (job["job_key"], job["provider"], _now_text(now)),
        )
        self.connection.commit()
        if self.fault == "after_dispatch":
            self.fault = None
            raise RuntimeError("INJECTED_CRASH")

    def _persist_failure(self, job: sqlite3.Row, now: datetime, exc: Exception) -> None:
        self._fence()
        self.connection.execute("BEGIN IMMEDIATE")
        self.connection.execute("UPDATE jobs SET status = 'FAILED' WHERE job_key = ?", (job["job_key"],))
        self.connection.execute(
            "UPDATE provider_calls SET status = 'FAILED', at = ? WHERE job_key = ?",
            (_now_text(now), job["job_key"]),
        )
        self.connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, 'provider_failure', ?)",
            (_now_text(now), str(exc)),
        )
        self.connection.commit()

    def _persist_response(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> None:
        self._fence()
        self.connection.execute("BEGIN IMMEDIATE")
        self.connection.execute(
            "UPDATE jobs SET response_json = ?, status = 'RESPONDED' WHERE job_key = ?",
            (json.dumps(payload, default=str), job["job_key"]),
        )
        observed = payload.get("provider_observed_at") if isinstance(payload, dict) else None
        self.connection.execute(
            "UPDATE provider_calls SET status = 'CONSUMED', at = ?, provider_observed_at = ? WHERE job_key = ?",
            (_now_text(now), _provider_timestamp(observed), job["job_key"]),
        )
        raw = payload.get("raw_provider") if isinstance(payload, dict) else None
        if isinstance(raw, dict):
            self.connection.execute(
                """
                INSERT OR REPLACE INTO raw_responses (
                    job_key, provider, rpc_method, http_status, jsonrpc_error, jsonrpc_error_code, retrieved_at, body_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job["job_key"],
                    job["provider"],
                    raw.get("rpc_method"),
                    raw.get("http_status"),
                    1 if raw.get("jsonrpc_error") else 0,
                    None if raw.get("jsonrpc_error_code") is None else str(raw.get("jsonrpc_error_code")),
                    _now_text(now),
                    json.dumps(raw.get("body"), default=str),
                ),
            )
        self.connection.commit()

    def _apply_persisted(self, job: sqlite3.Row, now: datetime) -> dict[str, Any]:
        self._fence()
        self.connection.execute("BEGIN IMMEDIATE")
        fresh = self.connection.execute("SELECT * FROM jobs WHERE job_key = ?", (job["job_key"],)).fetchone()
        if fresh is None or int(fresh["accounting_applied"]) == 1:
            self.connection.rollback()
            return {"job_key": job["job_key"], "status": "ALREADY_APPLIED"}
        if not fresh["response_json"]:
            self.connection.rollback()
            return {"job_key": job["job_key"], "status": "UNRESOLVED"}
        payload = json.loads(fresh["response_json"])
        result = self._apply(fresh, payload, now)
        self.connection.execute(
            "UPDATE jobs SET accounting_applied = 1, status = 'COMPLETED' WHERE job_key = ?",
            (job["job_key"],),
        )
        self._commit()
        return result

    def _process(self, job: sqlite3.Row, now: datetime) -> dict[str, Any]:
        self._reserve_request(job, now)
        self._mark_dispatched(job, now)
        try:
            payload = self.provider.fetch(self._job_request(job))
        except ProviderRateLimit as exc:
            self._persist_failure(job, now, exc)
            self._set_cooldown(job["provider"], now, exc.retry_after_seconds)
            self._after_provider_failure(job, now, "RATE_LIMITED")
            return {"job_key": job["job_key"], "status": "FAILED", "error": "RATE_LIMITED", "retried": False}
        except Exception as exc:
            self._persist_failure(job, now, exc)
            self._after_provider_failure(job, now, type(exc).__name__)
            return {"job_key": job["job_key"], "status": "FAILED", "error": str(exc)}
        if isinstance(payload, dict):
            payload["retrieved_at"] = _now_text(now)
            raw_body = complete_provider_body(payload)
            if str(job["kind"]) in {"monitor", "exit_check"} and payload.get("synthetic_campaign_evidence") is not True and raw_body:
                trade = campaign_trade_from_body(
                    raw_body,
                    pool=str(job["pool"] or ""),
                    mint=str(job["mint"] or ""),
                    retrieved_at=payload["retrieved_at"],
                )
                payload["trade_decision"] = trade
                payload["reserve_usd"] = UNKNOWN
                payload["provider_observed_at"] = None
                payload["price_usd"] = UNKNOWN
                payload["executable_fill"] = False
                if trade.get("accepted") is True:
                    payload["price_usd"] = trade["price_usd"]
                    payload["provider_observed_at"] = trade["provider_observed_at"]
                    payload["observed_at"] = trade["trade_id"]
                    payload["trade_id"] = trade["trade_id"]
                else:
                    payload["trade_reject_reason"] = trade.get("reason")
                    payload.pop("trade_id", None)
            if not _provider_timestamp(payload.get("provider_observed_at")):
                payload["provider_observed_at"] = None
        if self.fault == "before_response":
            self.fault = None
            raise RuntimeError("INJECTED_CRASH")
        self._persist_response(job, payload, now)
        return self._apply_persisted(job, now)

    def _commit(self) -> None:
        if self.fault == "before_commit":
            self.fault = None
            self.connection.rollback()
            raise RuntimeError("INJECTED_CRASH")
        self.connection.commit()

    def _apply(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        if job["kind"] == "discover":
            self._record_discovery_timing(job, now)
            result = self._discover(payload, now)
            self._ensure_discovery(now)
            return result
        if job["kind"] == "news":
            return self._apply_news(payload, now)
        if job["kind"] == "security":
            return self._apply_security(job, payload, now)
        if job["kind"] == "mint_screen":
            return self._apply_mint_screen(job, payload, now)
        if job["kind"] == "holders":
            return self._apply_holders(job, payload, now)
        if job["kind"] == "pool_route":
            return self._apply_pool_route(job, payload, now)
        if job["kind"] in {"pool", "token_accounts", "owners", "fees", "vaults", "priority", "rent", "sol_usd"}:
            return self._apply_qualification_step(job, payload, now)
        if job["kind"] == "liquidity_refresh":
            return self._apply_liquidity_refresh(job, payload, now)
        if job["kind"] == "liquidity_time":
            return self._apply_liquidity_time(job, payload, now)
        if job["kind"] == "sol_usd_refresh":
            return self._apply_sol_refresh(job, payload, now)
        candidate = self._candidate_for(job, payload)
        if candidate is not None:
            payload = self._with_qualification(candidate, payload)
        if candidate is None:
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": "IGNORED"}
        if candidate["state"] in {"REJECTED", "SECURITY_BLOCKED", "POSITION_CLOSED"}:
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": candidate["state"], "mint": candidate["mint"]}
        terminal = self._evidence(candidate).get("qualification")
        if isinstance(terminal, dict) and terminal.get("status") in {"INCOMPLETE", "REJECTED", "UNSUPPORTED"} and self._open_position(candidate["mint"], candidate["pool"]) is None:
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": terminal["status"], "mint": candidate["mint"]}
        classification = self._record_market_observation(candidate, payload, now)
        self._remember_pool_snapshot(candidate, payload)
        if classification == "cached_identical":
            self._schedule_followup(
                candidate,
                {"priority": candidate["priority"], "entry_allowed": False, "liquidity_blocks": False},
                now,
                repeated=True,
            )
            return {"job_key": job["job_key"], "status": "CACHED_DUPLICATE", "counted_as_momentum": False, "mint": candidate["mint"]}
        if classification == "invalid":
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": "INVALID_OBSERVATION", "mint": candidate["mint"]}
        decision = assess_observation(self._history(candidate), payload, self._strategy(), self._provider_mode())
        if (
            self._provider_mode() != "mock"
            and payload.get("synthetic_campaign_evidence") is not True
            and payload.get("trade_id")
            and not self._liquidity_ready(candidate, now)
            and isinstance(self._evidence(candidate).get("qualification"), dict)
            and self._evidence(candidate)["qualification"].get("status") == "COMPLETE"
        ):
            self._schedule_liquidity_cycle(candidate, now, "pre-entry")
        self._update_candidate(candidate, decision, now)
        if candidate["state"] == "POSITION_OPEN" or self._open_position(candidate["mint"], candidate["pool"]) is not None:
            self._manage_position(candidate, payload, decision, now)
        elif decision["entry_allowed"]:
            if self._provider_mode() != "mock" and payload.get("synthetic_campaign_evidence") is not True:
                if not self._liquidity_ready(candidate, now):
                    self._schedule_liquidity_cycle(candidate, now, "pre-entry")
                    decision = {**decision, "entry_allowed": False, "state": "MONITORING", "rationale": "liquidity evidence is not fresh"}
                    self._update_candidate(candidate, decision, now)
                else:
                    fresh = freshness_decision(payload.get("provider_observed_at"), payload.get("retrieved_at"))
                    if fresh["executable"] is not True:
                        decision = {**decision, "entry_allowed": False, "state": "INSUFFICIENT_DATA", "rationale": fresh["reason"]}
                        self._update_candidate(candidate, decision, now)
            if decision["entry_allowed"]:
                self._enter(candidate, payload, decision, now)
        self._schedule_followup(candidate, decision, now)
        return {
            "job_key": job["job_key"],
            "status": decision["state"],
            "mint": candidate["mint"],
            "decision": decision["rationale"],
            "observation_class": classification,
        }

    def _discover(self, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        pools = payload.get("discovered_pools") if isinstance(payload.get("discovered_pools"), list) else []
        synthetic = payload.get("security_available") is True and payload.get("identity_verified") is True
        if pools and not synthetic:
            ingested = [self._ingest_discovered(item, now) for item in pools if item.get("mint") and item.get("pool")]
            self._rank_and_qualify(now)
            return {"status": "DISCOVERED", "candidates": len(ingested)}
        mint = str(payload.get("mint") or "")
        pool = str(payload.get("pool") or "")
        if not mint or not pool:
            return {"status": "INSUFFICIENT_DATA", "rationale": "discovery missing mint or pool"}
        symbol = str(payload.get("symbol") or mint[:6])
        row = self.connection.execute("SELECT * FROM candidates WHERE mint = ? AND pool = ?", (mint, pool)).fetchone()
        if row is None:
            self.connection.execute(
                """
                INSERT INTO candidates (
                    mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
                    history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
                ) VALUES (?, ?, ?, 'DISCOVERED', 40, ?, ?, ?, '[]', '{}', 'discovered', ?, 'UNKNOWN', ?)
                """,
                (mint, pool, symbol, _now_text(now), _now_text(now), _now_text(now), UNKNOWN, STRATEGY_VERSION),
            )
            row = self.connection.execute("SELECT * FROM candidates WHERE mint = ? AND pool = ?", (mint, pool)).fetchone()
            self._transition(row, "", "DISCOVERED", "first observation", payload, UNKNOWN, "UNKNOWN", now)
        self._record_market_observation(row, payload, now)
        self._remember_pool_snapshot(row, payload)
        self._store_rank(row, payload, now)
        if payload.get("security_available") is True and payload.get("identity_verified") is True:
            self.connection.execute(
                """
                INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
                VALUES (?, 'security', 'solana_rpc', 30, ?, 'SCHEDULED', ?, ?, ?)
                """,
                (f"security-{mint}-{pool}", _now_text(now), row["id"], mint, pool),
            )
        else:
            self._schedule_market_followup(row, now)
            self._rank_and_qualify(now)
        return {"status": "DISCOVERED", "mint": mint, "pool": pool, "symbol": symbol}

    def _ingest_discovered(self, payload: dict[str, Any], now: datetime) -> sqlite3.Row:
        mint = str(payload.get("mint") or "")
        pool = str(payload.get("pool") or "")
        symbol = str(payload.get("symbol") or mint[:6])
        row = self.connection.execute("SELECT * FROM candidates WHERE mint = ? AND pool = ?", (mint, pool)).fetchone()
        if row is None:
            self.connection.execute(
                """
                INSERT INTO candidates (
                    mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
                    history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
                ) VALUES (?, ?, ?, 'DISCOVERED', 40, ?, ?, ?, '[]', '{}', 'discovered', ?, 'UNKNOWN', ?)
                """,
                (mint, pool, symbol, _now_text(now), _now_text(now), _now_text(now), UNKNOWN, STRATEGY_VERSION),
            )
            row = self.connection.execute("SELECT * FROM candidates WHERE mint = ? AND pool = ?", (mint, pool)).fetchone()
            self._transition(row, "", "DISCOVERED", "first observation", payload, UNKNOWN, "UNKNOWN", now)
        self._record_market_observation(row, payload, now)
        self._remember_pool_snapshot(row, payload)
        self._store_rank(row, payload, now)
        if payload.get("discovery_dex"):
            evidence = self._evidence(row)
            evidence["discovery_dex"] = payload.get("discovery_dex")
            self._save_evidence(row, evidence)
        self._schedule_market_followup(row, now)
        return row

    def _candidate_for(self, job: sqlite3.Row, payload: dict[str, Any]) -> sqlite3.Row | None:
        mint = job["mint"] or payload.get("mint")
        pool = job["pool"] or payload.get("pool")
        if not mint or not pool:
            return None
        return self.connection.execute("SELECT * FROM candidates WHERE mint = ? AND pool = ?", (mint, pool)).fetchone()

    def _cached_duplicate(self, candidate: sqlite3.Row, payload: dict[str, Any]) -> bool:
        history = self._history(candidate)
        if not history:
            return False
        return _observation_fingerprint(history[-1]) == _observation_fingerprint(payload)

    def _set_cooldown(self, provider: str, now: datetime, seconds: int) -> None:
        until = _now_text(_parse_time(_now_text(now)) + timedelta(seconds=max(int(seconds), 10)))
        self.connection.execute(
            """
            INSERT INTO provider_cooldown (provider, until_at, reason) VALUES (?, ?, 'RETRY_AFTER')
            ON CONFLICT(provider) DO UPDATE SET until_at = excluded.until_at, reason = excluded.reason
            """,
            (provider, until),
        )
        self.connection.commit()

    def _duplicate(self, candidate: sqlite3.Row, payload: dict[str, Any]) -> bool:
        observed = payload.get("observed_at")
        history = json.loads(candidate["history_json"])
        return any(item.get("observed_at") == observed for item in history)

    def _history(self, candidate: sqlite3.Row) -> list[dict[str, Any]]:
        fresh = self.connection.execute("SELECT history_json FROM candidates WHERE id = ?", (candidate["id"],)).fetchone()
        return json.loads(fresh["history_json"]) if fresh else []

    def _append_history(self, candidate: sqlite3.Row, payload: dict[str, Any], now: datetime) -> None:
        history = self._history(candidate)
        history.append(
            {
                "mint": candidate["mint"],
                "pool": candidate["pool"],
                "symbol": candidate["symbol"],
                "price_usd": payload.get("price_usd"),
                "reserve_usd": payload.get("reserve_usd"),
                "transactions": {"m5": {"buys": payload.get("buys", 0), "sells": payload.get("sells", 0), "buyers": payload.get("buyers", 0)}},
                "observed_at": payload.get("observed_at"),
                "provider_observed_at": _provider_timestamp(payload.get("provider_observed_at")),
                "retrieved_at": payload.get("retrieved_at") or _now_text(now),
                "file": f"runner-{payload.get('observed_at')}",
                "recorded_at": _now_text(now),
            }
        )
        self.connection.execute(
            "UPDATE candidates SET history_json = ?, evidence_json = ? WHERE id = ?",
            (json.dumps(history), json.dumps({"observed_at": payload.get("observed_at"), "source": "mock" if self._provider_mode() == "mock" else "genuine"}), candidate["id"]),
        )

    def _strategy(self) -> str:
        return self.connection.execute("SELECT strategy FROM campaign WHERE id = 1").fetchone()["strategy"]

    def _provider_mode(self) -> str:
        return self.connection.execute("SELECT provider_mode FROM campaign WHERE id = 1").fetchone()["provider_mode"]

    def _update_candidate(self, candidate: sqlite3.Row, decision: dict[str, Any], now: datetime) -> None:
        position = self._open_position(candidate["mint"], candidate["pool"])
        state = candidate["state"]
        if position is not None and position["status"] == "EXIT_PENDING":
            state = "EXIT_PENDING"
        elif position is not None:
            state = "POSITION_OPEN"
        elif decision["state"] in STATES:
            state = decision["state"]
        if state != candidate["state"]:
            self._transition(candidate, candidate["state"], state, decision["rationale"], decision, decision["security_decision"], decision["cost_assessment"], now)
        self.connection.execute(
            """
            UPDATE candidates
            SET state = ?, updated_at = ?, rationale = ?, security_decision = ?, cost_assessment = ?, priority = ?
            WHERE id = ?
            """,
            (state, _now_text(now), decision["rationale"], decision["security_decision"], decision["cost_assessment"], decision["priority"], candidate["id"]),
        )

    def _transition(self, candidate: sqlite3.Row, previous: str, new_state: str, rationale: str, evidence: Any, security: str, cost: str, now: datetime) -> None:
        self.connection.execute(
            """
            INSERT INTO transitions (
                candidate_id, at, from_state, to_state, rationale, evidence_ref, security_decision, cost_assessment, strategy_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate["id"],
                _now_text(now),
                previous or "NONE",
                new_state,
                rationale,
                json.dumps({"observed_at": evidence.get("observed_at") if isinstance(evidence, dict) else None}),
                security,
                cost,
                STRATEGY_VERSION,
            ),
        )

    def _enter(self, candidate: sqlite3.Row, payload: dict[str, Any], decision: dict[str, Any], now: datetime) -> None:
        campaign = self.connection.execute("SELECT emergency_stop, state, expires_at FROM campaign WHERE id = 1").fetchone()
        if campaign["emergency_stop"] or campaign["state"] != "RUNNING" or _parse_time(_now_text(now)) >= _parse_time(campaign["expires_at"]):
            self._set_state(candidate, "MONITORING", "campaign is not accepting entries", decision, now)
            return
        need = self._position_need(now)
        if not self._monitoring_capacity(need):
            self._set_state(candidate, "INSUFFICIENT_DATA", "remaining budget cannot monitor an entry for its holding window", decision, now)
            return
        portfolio = self.connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        settings = PROFILES[self._strategy()]
        if Decimal(portfolio["day_loss"]) >= settings["daily_loss_fraction"] * Decimal("100"):
            self.connection.execute("UPDATE campaign SET emergency_stop = 1, stop_reason = 'DAILY_LOSS' WHERE id = 1")
            return
        size = _decimal(decision["position_usd"])
        price = _decimal(payload.get("price_usd"))
        if size is None or price is None or price <= 0 or size > Decimal(portfolio["cash"]):
            return
        genuine = self._provider_mode() != "mock"
        open_rows = self.connection.execute("SELECT cost_basis FROM positions WHERE status != 'CLOSED'").fetchall()
        position_cap = 1 if genuine else int(settings["max_positions"])
        if len(open_rows) >= position_cap:
            self._set_state(candidate, "MONITORING", "open-position limit reached", decision, now)
            return
        same_mint = self.connection.execute(
            "SELECT 1 FROM positions WHERE mint = ? AND status != 'CLOSED'",
            (candidate["mint"],),
        ).fetchone()
        if same_mint is not None:
            self._set_state(candidate, "MONITORING", "duplicate mint already has a paper position", decision, now)
            return
        entry_liquidity = verified_entry_liquidity(payload, self._strategy())
        if entry_liquidity["passes"] is not True:
            self._set_state(candidate, "MONITORING", str(entry_liquidity["reason"]), decision, now)
            return
        exposure = sum((Decimal(row["cost_basis"]) for row in open_rows), Decimal("0"))
        if exposure + size > settings["max_total_exposure"] * Decimal("100"):
            self._set_state(candidate, "MONITORING", "portfolio exposure limit reached", decision, now)
            return
        latest_equity = self.connection.execute("SELECT drawdown FROM equity ORDER BY id DESC LIMIT 1").fetchone()
        drawdown = _decimal(latest_equity["drawdown"]) if latest_equity is not None else None
        if drawdown is not None and drawdown >= settings["daily_loss_fraction"]:
            self.connection.execute("UPDATE campaign SET emergency_stop = 1, stop_reason = 'DRAWDOWN' WHERE id = 1")
            return
        if decision.get("liquidity_blocks") is True:
            self._set_state(candidate, "INSUFFICIENT_DATA", "unresolved liquidity evidence blocks entry", decision, now)
            return
        quote = decision["quote"]
        if genuine:
            if quote.get("entry_supported") is not True or quote.get("synthetic_cost_model_used") is True or quote.get("permanent_cost_usd") in (None, UNKNOWN):
                self._set_state(candidate, "INSUFFICIENT_DATA", "verified execution cost is unavailable", decision, now)
                return
            result_class = "GENUINE_DATA_PAPER"
            rationale = "paper entry from genuine evidence"
        elif quote.get("permanent_cost_usd") in (None, UNKNOWN):
            self._set_state(candidate, "INSUFFICIENT_DATA", "verified execution cost is unavailable", decision, now)
            return
        else:
            result_class = SYNTHETIC
            rationale = "synthetic simulated entry"
        cost = Decimal(quote["permanent_cost_usd"])
        if Decimal(portfolio["cash"]) < size + cost:
            return
        client_order_id = f"{candidate['mint']}:{candidate['pool']}:buy:{payload.get('observed_at')}"
        if self.connection.execute("SELECT 1 FROM orders WHERE client_order_id = ?", (client_order_id,)).fetchone():
            return
        quantity = size / price
        self.connection.execute(
            "INSERT INTO orders (client_order_id, mint, pool, side, status, notional, result_class, created_at) VALUES (?, ?, ?, 'BUY', 'FILLED', ?, ?, ?)",
            (client_order_id, candidate["mint"], candidate["pool"], _money(size), result_class, _now_text(now)),
        )
        order_id = self.connection.execute("SELECT id FROM orders WHERE client_order_id = ?", (client_order_id,)).fetchone()["id"]
        cash_delta = -(size + cost)
        self.connection.execute(
            "INSERT INTO fills (fill_key, order_id, cash_delta, quantity, price, cost, invented, result_class, at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (client_order_id, order_id, _money(cash_delta), _money(quantity), _money(price), _money(cost), result_class, _now_text(now)),
        )
        self.connection.execute(
            "UPDATE portfolio SET cash = ? WHERE id = 1",
            (_money(Decimal(portfolio["cash"]) + cash_delta),),
        )
        self.connection.execute(
            """
            INSERT INTO positions (
                mint, pool, quantity, entry_price, cost_basis, peak_price, opened_at, status, partial_taken, gecko_reserve, rpc_reserve
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN', 0, ?, ?)
            """,
            (
                candidate["mint"],
                candidate["pool"],
                _money(quantity),
                _money(price),
                _money(size),
                _money(price),
                _now_text(now),
                int(need["gecko"]),
                int(need["rpc"]),
            ),
        )
        self._defer_discovery = True
        self.connection.execute(
            "UPDATE budgets SET monitoring_reserved = monitoring_reserved + ? WHERE provider = 'gecko'",
            (int(need["gecko"]),),
        )
        self._release_qualification_hold(keep_gecko=GECKO_SOL_USD_FILL_REFRESHES)
        self.connection.execute(
            "UPDATE budgets SET monitoring_reserved = monitoring_reserved + ? WHERE provider = 'solana_rpc'",
            (int(need["rpc"]),),
        )
        self._set_state(candidate, "POSITION_OPEN", rationale, decision, now)

    def _hold_unresolved_migration(self, candidate: sqlite3.Row, now: datetime, reason: str) -> None:
        """Keep the paper position when the curve completes and the destination pool is unverified."""

        position = self._open_position(candidate["mint"], candidate["pool"])
        if position is None or position["status"] == "CLOSED":
            return
        self.connection.execute("UPDATE positions SET status = 'EXIT_PENDING' WHERE id = ?", (position["id"],))
        evidence = self._evidence(candidate)
        evidence["migration_unresolved"] = True
        evidence["migration_reason"] = reason
        self._save_evidence(candidate, evidence)
        self._set_state(
            candidate,
            "EXIT_PENDING",
            "migration destination liquidity is unresolved",
            {"security_decision": "INSUFFICIENT_DATA", "cost_assessment": UNKNOWN},
            now,
        )

    def _manage_position(self, candidate: sqlite3.Row, payload: dict[str, Any], decision: dict[str, Any], now: datetime) -> None:
        position = self._open_position(candidate["mint"], candidate["pool"])
        if position is None:
            return
        evidence = self._evidence(candidate)
        curve = evidence.get("bonding_curve") if isinstance(evidence.get("bonding_curve"), dict) else {}
        if evidence.get("migration_unresolved") is True or curve.get("complete") is True:
            self._hold_unresolved_migration(candidate, now, str(evidence.get("migration_reason") or "BONDING_CURVE_COMPLETE"))
            return
        price = _decimal(payload.get("price_usd"))
        reserve = _decimal(payload.get("reserve_usd"))
        entry = Decimal(position["entry_price"])
        peak = max(Decimal(position["peak_price"]), price or Decimal(position["peak_price"]))
        self.connection.execute("UPDATE positions SET peak_price = ? WHERE id = ?", (_money(peak), position["id"]))
        settings = PROFILES[self._strategy()]
        opened = _parse_time(position["opened_at"])
        held = (_parse_time(_now_text(now)) - opened).total_seconds()
        reason = None
        fraction = Decimal("1")
        if decision["security_decision"] in {"EMERGENCY_EXIT_REQUIRED", "REJECT_TOKEN"}:
            reason = "security deterioration"
        elif reserve is None or reserve <= 0:
            reason = "exit liquidity unavailable"
        elif reserve < Decimal("100") or reserve < Decimal(position["cost_basis"]):
            reason = "liquidity deterioration"
        elif price is not None and price >= entry * Decimal("1.5") and position["partial_taken"] == 0:
            reason = "partial profit"
            fraction = Decimal("0.5")
        elif price is not None and peak >= entry * Decimal("1.5") and price < peak * Decimal("0.9"):
            reason = "trailing profit protection"
        elif price is not None and price < entry * Decimal("0.8"):
            reason = "stop condition"
        elif held >= settings["max_hold_seconds"]:
            reason = "maximum hold"
        if reason is None:
            return
        if self._provider_mode() != "mock" and payload.get("synthetic_campaign_evidence") is not True and not self._liquidity_ready(candidate, now):
            scheduled = self._schedule_liquidity_cycle(candidate, now, "exit")
            self.connection.execute("UPDATE positions SET status = 'EXIT_PENDING' WHERE id = ?", (position["id"],))
            detail = "exit liquidity refresh scheduled" if scheduled else "insufficient liquidity refresh budget"
            self._set_state(candidate, "EXIT_PENDING", detail, decision, now)
            return
        self._attempt_exit(candidate, position, payload, reason, fraction, decision, now)

    def _attempt_exit(self, candidate: sqlite3.Row, position: sqlite3.Row, payload: dict[str, Any], reason: str, fraction: Decimal, decision: dict[str, Any], now: datetime) -> None:
        price = _decimal(payload.get("price_usd"))
        reserve = _decimal(payload.get("reserve_usd"))
        quantity = Decimal(position["quantity"]) * fraction
        genuine = self._provider_mode() != "mock"
        notional = None if price is None else quantity * price
        if genuine:
            if str(candidate["pool"]) == FREG_POOL:
                quote = evidence_paper_cost(
                    payload.get("evidence_records") if isinstance(payload.get("evidence_records"), list) else [],
                    pool=str(candidate["pool"]),
                    size=notional if notional is not None and notional > 0 else Decimal("1"),
                    reserve_usd=payload.get("reserve_usd"),
                )
            else:
                quote = fresh_pool_paper_cost(
                    payload.get("evidence_records") if isinstance(payload.get("evidence_records"), dict) else None,
                    pool=str(candidate["pool"]),
                    size=notional if notional is not None and notional > 0 else Decimal("1"),
                    reserve_usd=payload.get("reserve_usd"),
                    liquidity=payload.get("liquidity") if isinstance(payload.get("liquidity"), dict) else None,
                )
            result_class = "GENUINE_DATA_PAPER"
            known_failure = quote.get("failed_attempt_usd")
        else:
            quote = None
            result_class = SYNTHETIC
            known_failure = None
        exit_liquidity = verified_exit_liquidity(payload, self._evidence(candidate), notional)
        funded_exit = False
        if exit_liquidity["applies"] is True:
            reserve = exit_liquidity["amount"]
            if exit_liquidity["executable"] is not True:
                self.connection.execute("UPDATE positions SET status = 'EXIT_PENDING' WHERE id = ?", (position["id"],))
                self._set_state(candidate, "EXIT_PENDING", reason + "; " + str(exit_liquidity["reason"]), decision, now)
                self.connection.execute(
                    "INSERT INTO events (at, kind, detail) VALUES (?, 'exit_unfunded', ?)",
                    (_now_text(now), reason),
                )
                return
            funded_exit = self._evidence(candidate).get("protocol") == "pumpswap" and genuine and reserve is not None
            if funded_exit:
                snapshot = dict(payload.get("liquidity") or {})
                snapshot["provider_reserve_usd"] = format(reserve, "f")
                snapshot["vault_reserve_usd"] = format(reserve, "f")
                quote = fresh_pool_paper_cost(
                    payload.get("evidence_records") if isinstance(payload.get("evidence_records"), dict) else None,
                    pool=str(candidate["pool"]),
                    size=notional if notional is not None and notional > 0 else Decimal("1"),
                    reserve_usd=format(reserve, "f"),
                    liquidity=snapshot,
                )
                known_failure = quote.get("failed_attempt_usd")
        if price is None or reserve is None or reserve <= 0 or quantity <= 0:
            self.connection.execute("UPDATE positions SET status = 'EXIT_PENDING' WHERE id = ?", (position["id"],))
            self._set_state(candidate, "EXIT_PENDING", reason + "; fill not invented", decision, now)
            self._record_failed_attempt(candidate, position, reason, now, known_amount=known_failure)
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'exit_failed', ?)",
                (_now_text(now), reason),
            )
            return
        if not genuine:
            quote = quote_trade(notional, reserve, MEDIUM_COST, opening_account=False)
        cost_known = _decimal(quote.get("permanent_cost_usd")) is not None
        if (quote.get("impact_within_tolerance") is not True or not cost_known) and not (funded_exit and cost_known):
            self.connection.execute("UPDATE positions SET status = 'EXIT_PENDING' WHERE id = ?", (position["id"],))
            self._set_state(candidate, "EXIT_PENDING", reason + "; modeled exit is not executable", decision, now)
            self._record_failed_attempt(candidate, position, reason, now, known_amount=quote.get("failed_attempt_usd") if genuine else None)
            return
        cost = Decimal(quote["permanent_cost_usd"])
        proceeds = notional - cost
        if proceeds <= 0:
            self.connection.execute("UPDATE positions SET status = 'EXIT_PENDING' WHERE id = ?", (position["id"],))
            self._set_state(candidate, "EXIT_PENDING", reason + "; proceeds were not positive", decision, now)
            return
        client_order_id = f"{candidate['mint']}:{candidate['pool']}:sell:{payload.get('observed_at')}:{reason}"
        if self.connection.execute("SELECT 1 FROM orders WHERE client_order_id = ?", (client_order_id,)).fetchone():
            return
        basis = Decimal(position["cost_basis"]) * fraction
        realized = proceeds - basis
        self.connection.execute(
            "INSERT INTO orders (client_order_id, mint, pool, side, status, notional, result_class, created_at) VALUES (?, ?, ?, 'SELL', 'FILLED', ?, ?, ?)",
            (client_order_id, candidate["mint"], candidate["pool"], _money(notional), result_class, _now_text(now)),
        )
        order_id = self.connection.execute("SELECT id FROM orders WHERE client_order_id = ?", (client_order_id,)).fetchone()["id"]
        self.connection.execute(
            "INSERT INTO fills (fill_key, order_id, cash_delta, quantity, price, cost, invented, result_class, at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (client_order_id, order_id, _money(proceeds), _money(quantity), _money(price), _money(cost), result_class, _now_text(now)),
        )
        portfolio = self.connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        day_loss = Decimal(portfolio["day_loss"])
        if realized < 0:
            day_loss += -realized
        self.connection.execute(
            "UPDATE portfolio SET cash = ?, realized_pnl = ?, day_loss = ? WHERE id = 1",
            (
                _money(Decimal(portfolio["cash"]) + proceeds),
                _money(Decimal(portfolio["realized_pnl"]) + realized),
                _money(day_loss),
            ),
        )
        remaining_qty = Decimal(position["quantity"]) - quantity
        remaining_basis = Decimal(position["cost_basis"]) - basis
        if fraction < 1 and remaining_qty > 0:
            self.connection.execute(
                "UPDATE positions SET quantity = ?, cost_basis = ?, status = 'OPEN', partial_taken = 1 WHERE id = ?",
                (_money(remaining_qty), _money(remaining_basis), position["id"]),
            )
            self._set_state(candidate, "POSITION_OPEN", reason, decision, now)
        else:
            self.connection.execute("UPDATE positions SET quantity = '0', cost_basis = '0', status = 'CLOSED' WHERE id = ?", (position["id"],))
            self.connection.execute(
                "UPDATE jobs SET status = 'CANCELLED' WHERE candidate_id = ? AND kind IN ('monitor', 'exit_check') AND status = 'SCHEDULED'",
                (candidate["id"],),
            )
            self._release_monitoring_reserve(position)
            self._set_state(candidate, "POSITION_CLOSED", reason, decision, now)

    def _set_state(self, candidate: sqlite3.Row, state: str, rationale: str, decision: dict[str, Any], now: datetime) -> None:
        current = self.connection.execute("SELECT state FROM candidates WHERE id = ?", (candidate["id"],)).fetchone()["state"]
        if current != state:
            self._transition(candidate, current, state, rationale, decision if isinstance(decision, dict) else {}, decision.get("security_decision", UNKNOWN) if isinstance(decision, dict) else UNKNOWN, decision.get("cost_assessment", UNKNOWN) if isinstance(decision, dict) else UNKNOWN, now)
        self.connection.execute(
            "UPDATE candidates SET state = ?, rationale = ?, updated_at = ? WHERE id = ?",
            (state, rationale, _now_text(now), candidate["id"]),
        )

    def _open_position(self, mint: str, pool: str) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM positions WHERE mint = ? AND pool = ? AND status != 'CLOSED'",
            (mint, pool),
        ).fetchone()

    def _position_need(self, now: datetime) -> dict[str, Any]:
        need = self._monitoring_need(now)
        if self._provider_mode() == "mock":
            return need
        return {**need, "rpc": int(need["rpc"]) + EXIT_LIQUIDITY_REFRESHES * LIQUIDITY_REFRESH_RPC}

    def _liquidity_ready(self, candidate: sqlite3.Row, now: datetime) -> bool:
        return liquidity_timestamps_compatible(self._evidence(candidate), _now_text(now)) is True

    def _store_vault_observation(self, evidence: dict[str, Any], body: dict[str, Any], retrieved_at: Any) -> None:
        evidence["vault_slot"] = rpc_context_slot(body)
        evidence["vault_retrieved_at"] = retrieved_at
        evidence["liquidity_block_time"] = None
        evidence["liquidity_time_slot"] = None
        evidence["timestamps_compatible"] = None

    def _schedule_liquidity_cycle(self, candidate: sqlite3.Row, now: datetime, purpose: str) -> bool:
        evidence = self._evidence(candidate)
        rpc = self.connection.execute("SELECT * FROM budgets WHERE provider = 'solana_rpc'").fetchone()
        gecko = self.connection.execute("SELECT * FROM budgets WHERE provider = 'gecko'").fetchone()
        if rpc is None or gecko is None:
            return False
        pending = self.connection.execute(
            """
            SELECT 1 FROM jobs
            WHERE candidate_id = ? AND kind IN ('liquidity_refresh', 'liquidity_time') AND status = 'SCHEDULED'
            """,
            (candidate["id"],),
        ).fetchone()
        if pending is not None:
            return True
        rpc_free = int(rpc["maximum"]) - int(rpc["consumed"]) - int(rpc["reserved"]) - int(rpc["qualification_reserved"]) - int(rpc["monitoring_reserved"])
        if rpc_free < LIQUIDITY_REFRESH_RPC and int(rpc["monitoring_reserved"]) < LIQUIDITY_REFRESH_RPC:
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'liquidity_refresh_unfunded', ?)",
                (_now_text(now), purpose),
            )
            return False
        due = _now_text(now)
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'liquidity_refresh', 'solana_rpc', 15, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (f"liquidity-refresh-{candidate['mint']}-{purpose}-{due}", due, candidate["id"], candidate["mint"], candidate["pool"]),
        )
        if retrieval_is_current(evidence.get("sol_usd_retrieved_at"), due) is not True:
            self.connection.execute(
                """
                INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
                VALUES (?, 'sol_usd_refresh', 'gecko', 16, ?, 'SCHEDULED', ?, ?, ?)
                """,
                (f"sol-usd-refresh-{candidate['mint']}-{purpose}-{due}", due, candidate["id"], candidate["mint"], candidate["pool"]),
            )
        return True

    def _record_bonding_curve_vaults(
        self,
        candidate: sqlite3.Row,
        evidence: dict[str, Any],
        qualification: dict[str, Any],
        body: dict[str, Any],
        payload: dict[str, Any],
    ) -> str | None:
        accounts = parse_multiple_accounts(body)
        if len(accounts) != 2 or rpc_context_slot(body) is None:
            return "VAULT_BALANCE_UNAVAILABLE"
        base = token_account_fields(accounts[0])
        if base.get("decoded") is not True:
            return str(base.get("reason") or "VAULT_BALANCE_UNAVAILABLE")
        if base.get("mint") != candidate["mint"] or base.get("owner") != candidate["pool"]:
            return "BONDING_CURVE_VAULT_MISMATCH"
        parsed = pool_liquidity(
            accounts[1] if isinstance(accounts[1], dict) else None,
            pool=str(candidate["pool"]),
            mint=str(candidate["mint"]),
            provider_reserve=self._latest_reserve(candidate),
            sol_usd=evidence.get("sol_usd"),
            retrieved_at=payload.get("retrieved_at"),
            provider_time=None,
        )
        curve = parsed.get("bonding_curve") if isinstance(parsed.get("bonding_curve"), dict) else {}
        if str(base.get("amount")) != str(curve.get("real_token_reserves")):
            return "BONDING_CURVE_VAULT_MISMATCH"
        lamports = curve.get("lamports")
        real_quote = curve.get("real_quote_reserves")
        if not isinstance(lamports, int) or not isinstance(real_quote, int) or lamports < real_quote:
            return "INSUFFICIENT_REAL_LIQUIDITY"
        evidence["bonding_curve"] = curve
        evidence["vaults"] = [{**base, "role": "base"}]
        self._store_vault_observation(evidence, body, payload.get("retrieved_at"))
        if parsed.get("reason") in {"BONDING_CURVE_COMPLETE", "BONDING_CURVE_MIGRATED"}:
            return str(parsed["reason"])
        if parsed.get("supported") is not True:
            return str(parsed.get("reason") or "BONDING_CURVE_RESERVES_UNUSABLE")
        qualification["step"] = "vaults"
        return None

    def _apply_liquidity_refresh(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is None:
            return {"job_key": job["job_key"], "status": "IGNORED"}
        evidence = self._evidence(candidate)
        body = complete_provider_body(payload)
        if evidence.get("protocol") == "pump_fun_bonding_curve":
            qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
            failure = self._record_bonding_curve_vaults(candidate, evidence, qualification, body, payload)
            self._save_evidence(candidate, evidence)
            if failure in {"BONDING_CURVE_COMPLETE", "BONDING_CURVE_MIGRATED"} and self._open_position(candidate["mint"], candidate["pool"]) is not None:
                self._hold_unresolved_migration(candidate, now, failure)
                return {"job_key": job["job_key"], "status": failure}
            if failure is not None:
                if self._open_position(candidate["mint"], candidate["pool"]) is not None:
                    self._set_state(candidate, "EXIT_PENDING", "vault refresh did not decode", {"security_decision": UNKNOWN}, now)
                return {"job_key": job["job_key"], "status": failure}
            self.connection.execute(
                """
                INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
                VALUES (?, 'liquidity_time', 'solana_rpc', 14, ?, 'SCHEDULED', ?, ?, ?)
                """,
                (f"liquidity-time-{candidate['mint']}-{evidence['vault_slot']}-{_now_text(now)}", _now_text(now), candidate["id"], candidate["mint"], candidate["pool"]),
            )
            return {"job_key": job["job_key"], "status": "LIQUIDITY_SLOT_STORED", "slot": evidence.get("vault_slot")}
        rows = []
        for index, account in enumerate(parse_multiple_accounts(body)):
            fields = token_account_fields(account)
            if fields.get("decoded") is not True:
                self._set_state(candidate, "EXIT_PENDING" if self._open_position(candidate["mint"], candidate["pool"]) else candidate["state"], "vault refresh did not decode", {"security_decision": UNKNOWN}, now)
                return {"job_key": job["job_key"], "status": "VAULT_BALANCE_UNAVAILABLE"}
            fields["role"] = "base" if index == 0 else "quote"
            rows.append(fields)
        if len(rows) != 2 or rpc_context_slot(body) is None:
            return {"job_key": job["job_key"], "status": "VAULT_CONTEXT_MISSING"}
        evidence["vaults"] = rows
        self._store_vault_observation(evidence, body, payload.get("retrieved_at"))
        self._save_evidence(candidate, evidence)
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'liquidity_time', 'solana_rpc', 14, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (f"liquidity-time-{candidate['mint']}-{evidence['vault_slot']}-{_now_text(now)}", _now_text(now), candidate["id"], candidate["mint"], candidate["pool"]),
        )
        return {"job_key": job["job_key"], "status": "LIQUIDITY_SLOT_STORED", "slot": evidence["vault_slot"]}

    def _apply_liquidity_time(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is None:
            return {"job_key": job["job_key"], "status": "IGNORED"}
        evidence = self._evidence(candidate)
        body = complete_provider_body(payload)
        observed = block_time_from_rpc(body)
        evidence["liquidity_block_time"] = observed
        evidence["liquidity_time_slot"] = evidence.get("vault_slot") if observed else None
        self._save_evidence(candidate, evidence)
        self._reconsider_fill(candidate, now)
        return {"job_key": job["job_key"], "status": "LIQUIDITY_TIME_STORED", "fresh": self._liquidity_ready(candidate, now)}

    def _apply_sol_refresh(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is None:
            return {"job_key": job["job_key"], "status": "IGNORED"}
        evidence = self._evidence(candidate)
        body = complete_provider_body(payload)
        price = sol_usd_from_gecko(body)
        if price["supported"] is not True:
            return {"job_key": job["job_key"], "status": price["reason"]}
        evidence["sol_usd"] = price["sol_usd"]
        evidence["sol_usd_provider_observed_at"] = None
        evidence["sol_usd_retrieved_at"] = payload.get("retrieved_at")
        self._save_evidence(candidate, evidence)
        self._reconsider_fill(candidate, now)
        return {"job_key": job["job_key"], "status": "SOL_USD_REFRESHED", "provider_time_supported": False}

    def _latest_trade(self, candidate: sqlite3.Row, now: datetime) -> dict[str, Any] | None:
        for row in reversed(self._history(candidate)):
            if not row.get("trade_id"):
                continue
            fresh = freshness_decision(row.get("provider_observed_at"), _now_text(now))
            if fresh["executable"] is True:
                return row
        return None

    def _reconsider_fill(self, candidate: sqlite3.Row, now: datetime) -> None:
        if not self._liquidity_ready(candidate, now):
            return
        trade = self._latest_trade(candidate, now)
        if trade is None:
            return
        payload = {
            **trade,
            "retrieved_at": _now_text(now),
            "mint": candidate["mint"],
            "pool": candidate["pool"],
            "executable_fill": False,
        }
        payload = self._with_qualification(candidate, payload)
        decision = assess_observation(self._history(candidate), payload, self._strategy(), self._provider_mode())
        position = self._open_position(candidate["mint"], candidate["pool"])
        if position is not None:
            self._manage_position(candidate, payload, decision, now)
            return
        if decision.get("entry_allowed") is True:
            fresh = freshness_decision(payload.get("provider_observed_at"), payload.get("retrieved_at"))
            if fresh["executable"] is True:
                self._enter(candidate, payload, decision, now)
            return
        self._update_candidate(candidate, decision, now)

    def _monitoring_need(self, now: datetime) -> dict[str, Any]:
        campaign = self.connection.execute("SELECT expires_at FROM campaign WHERE id = 1").fetchone()
        remaining = int((_parse_time(campaign["expires_at"]) - _parse_time(_now_text(now))).total_seconds())
        return monitoring_requirement(remaining, int(PROFILES[self._strategy()]["max_hold_seconds"]))

    def _monitoring_capacity(self, need: dict[str, Any]) -> bool:
        if need.get("entry_supported") is not True:
            return False
        for provider, required in (("gecko", int(need["gecko"])), ("solana_rpc", int(need["rpc"]))):
            budget = self.connection.execute("SELECT * FROM budgets WHERE provider = ?", (provider,)).fetchone()
            if budget is None:
                return False
            free = int(budget["maximum"]) - int(budget["consumed"]) - int(budget["reserved"]) - int(budget["monitoring_reserved"])
            if free < required:
                return False
        return True

    def _release_monitoring_reserve(self, position: sqlite3.Row) -> None:
        self.connection.execute(
            "UPDATE budgets SET monitoring_reserved = MAX(monitoring_reserved - ?, 0) WHERE provider = 'gecko'",
            (int(position["gecko_reserve"] or 0),),
        )
        self.connection.execute(
            "UPDATE budgets SET monitoring_reserved = MAX(monitoring_reserved - ?, 0) WHERE provider = 'solana_rpc'",
            (int(position["rpc_reserve"] or 0),),
        )

    def _record_failed_attempt(self, candidate: sqlite3.Row, position: sqlite3.Row, reason: str, now: datetime, known_amount: str | None = None) -> None:
        key = f"failed:{candidate['mint']}:{candidate['pool']}"
        if self.connection.execute("SELECT 1 FROM cash_adjustments WHERE adjustment_key = ?", (key,)).fetchone():
            return
        if self._provider_mode() != "mock":
            parsed = _decimal(known_amount)
            result_class = "GENUINE_DATA_PAPER"
            if parsed is None:
                amount = UNKNOWN
            else:
                amount = _money(parsed)
                portfolio = self.connection.execute("SELECT cash FROM portfolio WHERE id = 1").fetchone()
                self.connection.execute(
                    "UPDATE portfolio SET cash = ? WHERE id = 1",
                    (_money(Decimal(portfolio["cash"]) - parsed),),
                )
        else:
            quote = quote_trade(Decimal("1"), Decimal("1"), MEDIUM_COST, opening_account=False)
            amount = _money(Decimal(quote["failed_attempt_usd"]))
            result_class = SYNTHETIC
            portfolio = self.connection.execute("SELECT cash FROM portfolio WHERE id = 1").fetchone()
            self.connection.execute(
                "UPDATE portfolio SET cash = ? WHERE id = 1",
                (_money(Decimal(portfolio["cash"]) - Decimal(amount)),),
            )
        self.connection.execute(
            """
            INSERT INTO cash_adjustments (adjustment_key, kind, amount, recoverable, result_class, at, detail)
            VALUES (?, 'FAILED_ATTEMPT', ?, 0, ?, ?, ?)
            """,
            (key, amount, result_class, _now_text(now), reason),
        )

    def _record_market_observation(self, candidate: sqlite3.Row, payload: dict[str, Any], now: datetime) -> str:
        history = self._history(candidate)
        previous = next((row for row in reversed(history) if row.get("source") == "market"), None)
        trade_id = payload.get("trade_id")
        if trade_id and any(row.get("trade_id") == trade_id for row in history):
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'cached_observation', ?)",
                (_now_text(now), "repeated trade identity is not an independent observation"),
            )
            return "cached_identical"
        classification = classify_retrieved_observation(previous, payload)
        if classification == "cached_identical":
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'cached_observation', ?)",
                (_now_text(now), "repeated cached payload is not an independent observation"),
            )
            return classification
        if classification == "invalid":
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'invalid_observation', ?)",
                (_now_text(now), "observation is missing identity and market fields"),
            )
            return classification
        history.append(observation_record(payload, classification, str(payload.get("retrieved_at") or _now_text(now))))
        self.connection.execute(
            "UPDATE candidates SET history_json = ? WHERE id = ?",
            (json.dumps(history), candidate["id"]),
        )
        return classification

    def _market_count(self, candidate: sqlite3.Row) -> int:
        return sum(1 for row in self._history(candidate) if row.get("source") == "market")

    def _apply_mint_screen(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is None:
            return {"job_key": job["job_key"], "status": "IGNORED"}
        evidence = self._evidence(candidate)
        decoded = payload.get("mint_decode") if isinstance(payload.get("mint_decode"), dict) else {}
        reason = None
        if decoded.get("decoded") is not True:
            reason = str(decoded.get("reason") or "MINT_ACCOUNT_NOT_DECODED")
        elif dangerous_extension_names(decoded):
            reason = "DANGEROUS_EXTENSION"
        elif extension_block(decoded):
            reason = extension_block(decoded)
        elif decoded.get("mint_authority") == "VERIFIED_PRESENT":
            reason = "MINT_AUTHORITY_PRESENT"
        if reason in {"MINT_AUTHORITY_PRESENT", "DANGEROUS_EXTENSION"} or (reason and reason.startswith("TOKEN2022")):
            evidence["mint_screen"] = reason
            self._save_evidence(candidate, evidence)
            self._set_state(candidate, "REJECTED", reason, {"security_decision": "REJECT_TOKEN", "cost_assessment": UNKNOWN}, now)
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": reason, "mint": candidate["mint"]}
        evidence["mint_screen"] = reason or "CLEAR"
        self._save_evidence(candidate, evidence)
        return {"job_key": job["job_key"], "status": evidence["mint_screen"], "mint": candidate["mint"]}

    def _apply_security(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is not None and self._qualification_active(candidate):
            return self._apply_qualification_step(job, payload, now)
        if candidate is None:
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": "IGNORED"}
        self._schedule_holder_sample(candidate, payload, now)
        history = self._history(candidate) or [{"price_usd": payload.get("price_usd"), "reserve_usd": payload.get("reserve_usd")}]
        decision = assess_observation(history, payload, self._strategy(), self._provider_mode())
        self._update_candidate(candidate, decision, now)
        self._schedule_followup(candidate, decision, now)
        return {"job_key": job["job_key"], "status": decision["state"], "mint": candidate["mint"], "security_decode_reason": payload.get("security_decode_reason")}

    def _apply_holders(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is not None and self._qualification_active(candidate):
            return self._apply_qualification_step(job, payload, now)
        if candidate is None:
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": "IGNORED"}
        accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
        supply = _decimal(payload.get("supply"))
        normalized = []
        for account in accounts:
            if not isinstance(account, dict):
                continue
            amount = _decimal(account.get("amount"))
            share = None if supply is None or supply <= 0 or amount is None else format(amount / supply, "f")
            normalized.append({**account, "share": share, "owner_verified": False})
        payload = {**payload, "accounts": normalized}
        evidence = json.loads(candidate["evidence_json"] or "{}")
        evidence["holder_accounts"] = normalized
        self.connection.execute("UPDATE candidates SET evidence_json = ? WHERE id = ?", (json.dumps(evidence), candidate["id"]))
        history = self._history(candidate) or [{"price_usd": payload.get("price_usd"), "reserve_usd": payload.get("reserve_usd")}]
        decision = assess_observation(history, payload, self._strategy(), self._provider_mode())
        self._update_candidate(candidate, decision, now)
        self._schedule_followup(candidate, decision, now)
        return {"job_key": job["job_key"], "status": decision["state"], "holder_accounts": len(normalized)}

    def _schedule_holder_sample(self, candidate: sqlite3.Row, payload: dict[str, Any], now: datetime) -> None:
        decoded = payload.get("mint_decode") if isinstance(payload.get("mint_decode"), dict) else {}
        if decoded.get("decoded") is not True or payload.get("accounts"):
            return
        existing = self.connection.execute(
            "SELECT 1 FROM jobs WHERE kind = 'holders' AND mint = ?",
            (candidate["mint"],),
        ).fetchone()
        if existing is not None:
            return
        budget = self.connection.execute("SELECT * FROM budgets WHERE provider = 'solana_rpc'").fetchone()
        if budget is None or not rpc_allows_holder_sample(int(budget["maximum"]), int(budget["consumed"]), int(budget["reserved"])):
            return
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'holders', 'solana_rpc', 30, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (f"holders-{candidate['mint']}", _now_text(now), candidate["id"], candidate["mint"], candidate["pool"]),
        )

    def _apply_news(self, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        articles = payload.get("articles") if isinstance(payload.get("articles"), list) else []
        if not articles:
            body = complete_provider_body(payload)
            raw_body = payload.get("body")
            if not body and isinstance(raw_body, dict) and raw_body.get("truncated") is not True:
                body = raw_body
            if body:
                articles = parse_news_feed(body, _now_text(now), source=NEWS_SOURCE)
        inserted = 0
        for article in articles:
            if not isinstance(article, dict) or not article.get("fingerprint"):
                continue
            cursor = self.connection.execute(
                """
                INSERT OR IGNORE INTO news_articles (fingerprint, source, title, url, published_at, retrieved_at, credibility)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    article.get("fingerprint"),
                    article.get("source") or NEWS_SOURCE,
                    article.get("title") or "",
                    article.get("url") or "",
                    article.get("published_at"),
                    article.get("retrieved_at") or _now_text(now),
                    article.get("credibility") or "NAMED_SOURCE",
                ),
            )
            inserted += cursor.rowcount
        return {"status": "NEWS_RECORDED", "inserted": inserted, "duplicates": len(articles) - inserted}

    def _ensure_discovery(self, now: datetime) -> None:
        if self.connection.execute("SELECT 1 FROM positions WHERE status != 'CLOSED'").fetchone() is not None:
            return
        scheduled = self.connection.execute("SELECT 1 FROM jobs WHERE kind = 'discover' AND status = 'SCHEDULED'").fetchone()
        if scheduled is not None:
            return
        count = int(self.connection.execute("SELECT COUNT(*) AS n FROM jobs WHERE kind = 'discover'").fetchone()["n"])
        if count >= DISCOVERY_LIMIT:
            return
        budget = self.connection.execute("SELECT * FROM budgets WHERE provider = 'gecko'").fetchone()
        if budget is None:
            return
        inflight = int(budget["consumed"]) + int(budget["reserved"])
        if inflight >= int(budget["maximum"]) or inflight + int(budget["monitoring_reserved"]) >= int(budget["maximum"]):
            return
        last = self.connection.execute(
            "SELECT at FROM provider_calls WHERE provider = 'gecko' AND job_key LIKE 'discover-%' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        due = _parse_time(_now_text(now))
        if last is not None:
            due = max(due, _parse_time(last["at"]) + timedelta(seconds=DISCOVERY_INTERVAL_SECONDS))
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'discover', 'gecko', 32, ?, 'SCHEDULED', NULL, NULL, NULL)
            """,
            (f"discover-{count}", _now_text(due)),
        )

    def _recover_schedule(self, now: datetime) -> None:
        campaign = self.connection.execute("SELECT state, expires_at FROM campaign WHERE id = 1").fetchone()
        phase, reason = self._scheduler_phase(now)
        if phase == "SCHEDULER_STALLED" and campaign and campaign["state"] == "RUNNING":
            self._ensure_discovery(now)
            phase, reason = self._scheduler_phase(now)
            if phase == "SCHEDULER_STALLED":
                reason = reason or "no permitted job fits the remaining budget and reserves"
        self.connection.execute(
            "UPDATE campaign SET scheduler_phase = ?, scheduler_reason = ? WHERE id = 1",
            (phase, reason),
        )

    def _scheduler_phase(self, now: datetime) -> tuple[str, str]:
        campaign = self.connection.execute("SELECT state, expires_at, stop_reason FROM campaign WHERE id = 1").fetchone()
        if campaign is None or campaign["state"] != "RUNNING" or _parse_time(_now_text(now)) >= _parse_time(campaign["expires_at"]):
            return "EXPIRED", str(campaign["stop_reason"] if campaign else "missing campaign")
        scheduled = self.connection.execute("SELECT kind, provider, due_at FROM jobs WHERE status = 'SCHEDULED'").fetchall()
        if not scheduled:
            gecko = self.connection.execute("SELECT * FROM budgets WHERE provider = 'gecko'").fetchone()
            news = self.connection.execute("SELECT * FROM budgets WHERE provider = 'news_rss'").fetchone()
            discover_count = int(self.connection.execute("SELECT COUNT(*) AS n FROM jobs WHERE kind = 'discover'").fetchone()["n"])
            news_count = int(self.connection.execute("SELECT COUNT(*) AS n FROM jobs WHERE kind = 'news'").fetchone()["n"])
            gecko_left = 0 if gecko is None else int(gecko["maximum"]) - int(gecko["consumed"]) - int(gecko["reserved"]) - int(gecko["monitoring_reserved"])
            news_left = 0 if news is None else int(news["maximum"]) - int(news["consumed"]) - int(news["reserved"])
            if gecko_left <= 0 and news_left <= 0:
                return "BUDGET_EXHAUSTED", "provider budgets are consumed or reserved"
            if discover_count >= DISCOVERY_LIMIT and news_count >= min(NEWS_LIMIT, int(news["maximum"]) if news else 0):
                return "ALLOWANCE_EXHAUSTED", "discovery allowance and news allowance are already used"
            return "SCHEDULER_STALLED", "campaign time and provider budget remain, but no job is scheduled"
        clock = _parse_time(_now_text(now))
        due = [row for row in scheduled if _parse_time(row["due_at"]) <= clock]
        if due and all(self._provider_is_cooling(row["provider"], now) for row in due):
            return "PROVIDER_COOLDOWN", "Retry-After is still active"
        open_positions = self.connection.execute("SELECT COUNT(*) AS n FROM positions WHERE status != 'CLOSED'").fetchone()["n"]
        kinds = {row["kind"] for row in scheduled}
        if open_positions and kinds & {"monitor", "exit_check"}:
            return "MONITORING_POSITION", "an open position has a scheduled check"
        if "monitor" in kinds or "exit_check" in kinds:
            return "MONITORING_CANDIDATES", "a candidate has a scheduled check"
        if "discover" in kinds:
            return "ACTIVE_DISCOVERY", "discovery remains scheduled inside the allowance"
        return "WAITING_FOR_NEXT_JOB", "the next permitted job is not due yet"

    def _provider_is_cooling(self, provider: str, now: datetime) -> bool:
        cooldown = self.connection.execute("SELECT until_at FROM provider_cooldown WHERE provider = ?", (provider,)).fetchone()
        return cooldown is not None and _parse_time(cooldown["until_at"]) > _parse_time(_now_text(now))

    def _evidence(self, candidate: sqlite3.Row) -> dict[str, Any]:
        fresh = self.connection.execute("SELECT evidence_json FROM candidates WHERE id = ?", (candidate["id"],)).fetchone()
        loaded = json.loads(fresh["evidence_json"] or "{}") if fresh else {}
        return loaded if isinstance(loaded, dict) else {}

    def _save_evidence(self, candidate: sqlite3.Row, evidence: dict[str, Any]) -> None:
        self.connection.execute("UPDATE candidates SET evidence_json = ? WHERE id = ?", (json.dumps(evidence), candidate["id"]))

    def _qualification_active(self, candidate: sqlite3.Row) -> bool:
        state = self._evidence(candidate).get("qualification")
        return isinstance(state, dict) and state.get("status") == "ACTIVE"

    def _remember_pool_snapshot(self, candidate: sqlite3.Row, payload: dict[str, Any]) -> None:
        if payload.get("trade_id"):
            return
        reserve = payload.get("reserve_usd")
        if payload.get("buys") not in (None, "", UNKNOWN, 0):
            evidence = self._evidence(candidate)
            evidence["snapshot_buys"] = payload.get("buys")
            evidence["snapshot_sells"] = payload.get("sells")
            evidence["snapshot_buyers"] = payload.get("buyers")
            self._save_evidence(candidate, evidence)
        if reserve in (None, "", UNKNOWN):
            return
        evidence = self._evidence(candidate)
        evidence["pool_snapshot_reserve"] = reserve
        evidence["pool_snapshot_provider_time"] = payload.get("provider_observed_at")
        self._save_evidence(candidate, evidence)

    def _store_rank(self, candidate: sqlite3.Row, payload: dict[str, Any], now: datetime) -> None:
        evidence = self._evidence(candidate)
        evidence["rank"] = rank_market_observation(payload, retrieved_at=payload.get("retrieved_at") or _now_text(now))
        self._save_evidence(candidate, evidence)
        self.connection.execute(
            "UPDATE candidates SET priority = ? WHERE id = ?",
            (max(1, 100 - int(evidence["rank"]["score"])), candidate["id"]),
        )

    def _selection_key(self, item: tuple[int, sqlite3.Row]) -> tuple[Any, ...]:
        score, row = item
        rank = self._evidence(row).get("rank") if isinstance(self._evidence(row).get("rank"), dict) else {}
        tie = rank.get("tie_break") if isinstance(rank.get("tie_break"), dict) else {}
        try:
            reserve = Decimal(str(tie.get("reserve_usd") or "0"))
        except Exception:
            reserve = Decimal("0")
        route = self._evidence(row).get("pool_route") if isinstance(self._evidence(row).get("pool_route"), dict) else {}
        return (
            1 if route.get("supported") is True else 0,
            int(rank.get("score") or score),
            int(tie.get("net_buys") or 0),
            int(tie.get("buyers") or 0),
            str(tie.get("pool_created_at") or ""),
            reserve,
        )

    def _trade_observations_used(self) -> int:
        row = self.connection.execute(
            """
            SELECT COUNT(*) AS n FROM jobs
            WHERE kind IN ('monitor', 'exit_check')
              AND (dispatch_state = 'DISPATCHED' OR status = 'SCHEDULED')
            """
        ).fetchone()
        return int(row["n"] if row else 0)

    def _entry_needs_the_current_liquidity(self, now: datetime) -> bool:
        """Another full liquidity cycle would leave no RPC for the protected exit reserve."""

        rpc = self.connection.execute("SELECT * FROM budgets WHERE provider = 'solana_rpc'").fetchone()
        if rpc is None:
            return False
        need = self._position_need(now)
        projected = (
            int(rpc["consumed"])
            + int(rpc["reserved"])
            + int(rpc["monitoring_reserved"])
            + (2 * LIQUIDITY_REFRESH_RPC)
            + int(need["rpc"])
        )
        return projected > int(rpc["maximum"])

    def _release_unused_recovery(self) -> None:
        row = self.connection.execute(
            "SELECT qualification_reserved FROM budgets WHERE provider = 'solana_rpc'"
        ).fetchone()
        if row is None:
            return
        keep = min(int(row["qualification_reserved"]), RPC_POST_ENTRY_RESERVE)
        self.connection.execute(
            "UPDATE budgets SET qualification_reserved = ? WHERE provider = 'solana_rpc'",
            (keep,),
        )

    def _monitor_delay(self, candidate: sqlite3.Row, evidence: dict[str, Any], now: datetime, *, repeated: bool) -> int:
        if self._open_position(candidate["mint"], candidate["pool"]) is not None:
            return 60
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        if qualification.get("status") == "COMPLETE" and not repeated and self._entry_needs_the_current_liquidity(now):
            evidence["repeat_backoff"] = 0
            self._save_evidence(candidate, evidence)
            return FRESHNESS_SECONDS
        level = int(evidence.get("repeat_backoff") or 0)
        cap = 1 if self._exceptional_market(evidence) else 3
        level = min(level + 1, cap) if repeated else 0
        evidence["repeat_backoff"] = level
        self._save_evidence(candidate, evidence)
        return (300, 600, 1200, 1800)[level]

    def _exceptional_market(self, evidence: dict[str, Any]) -> bool:
        """A high-reserve eligible candidate stays on a short cached-trade cadence."""

        rank = evidence.get("rank") if isinstance(evidence.get("rank"), dict) else {}
        if rank.get("qualifies_for_rpc") is not True:
            return False
        tie = rank.get("tie_break") if isinstance(rank.get("tie_break"), dict) else {}
        try:
            reserve = Decimal(str(tie.get("reserve_usd")))
        except (ArithmeticError, TypeError, ValueError):
            return False
        return reserve >= EXCEPTIONAL_RESERVE_USD

    def _record_discovery_timing(self, job: sqlite3.Row, now: datetime) -> None:
        age = (_parse_time(_now_text(now)) - _parse_time(job["due_at"])).total_seconds()
        if age <= 60:
            return
        kind = "discovery_starved" if age >= DISCOVERY_INTERVAL_SECONDS else "discovery_delayed"
        self.connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, ?, ?)",
            (_now_text(now), kind, f"queue_age_seconds={int(age)}"),
        )

    def _after_provider_failure(self, job: sqlite3.Row, now: datetime, reason: str) -> None:
        if job["kind"] == "discover":
            self._ensure_discovery(now)
        elif job["kind"] == "pool_route":
            self._fail_pool_route(job, now, reason)
        elif job["kind"] in QUALIFY_KINDS:
            self._recover_or_abandon(job, now, reason)
        self.connection.commit()

    def _recover_or_abandon(self, job: sqlite3.Row, now: datetime, reason: str) -> None:
        if job["candidate_id"] is None:
            return
        candidate = self.connection.execute("SELECT * FROM candidates WHERE id = ?", (job["candidate_id"],)).fetchone()
        if candidate is None or not self._qualification_active(candidate):
            return
        evidence = self._evidence(candidate)
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        attempts = int(qualification.get("recovery_attempts") or 0)
        if attempts < QUALIFICATION_RECOVERY_LIMIT:
            qualification["recovery_attempts"] = attempts + 1
            qualification["last_failure"] = reason
            evidence["qualification"] = qualification
            self._save_evidence(candidate, evidence)
            cooldown = self.connection.execute(
                "SELECT until_at FROM provider_cooldown WHERE provider = ?",
                (job["provider"],),
            ).fetchone()
            delay = 10
            if cooldown is not None:
                delay = max(delay, int((_parse_time(cooldown["until_at"]) - _parse_time(_now_text(now))).total_seconds()))
            self._schedule_qualification_job(candidate, str(job["kind"]), now, delay=delay)
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'qualification_recovery', ?)",
                (_now_text(now), f"{job['kind']} {reason} attempt {qualification['recovery_attempts']}"),
            )
            return
        self._stop_qualification(candidate, f"qualification recovery exhausted: {reason}", now, reject=False)

    def _close_abandoned_qualifications(self, now: datetime, reason: str) -> None:
        rows = self.connection.execute("SELECT * FROM candidates").fetchall()
        for candidate in rows:
            if not self._qualification_active(candidate):
                continue
            evidence = self._evidence(candidate)
            qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
            qualification["status"] = "INCOMPLETE"
            qualification["reason"] = reason
            evidence["qualification"] = qualification
            self._save_evidence(candidate, evidence)
            self.connection.execute(
                "UPDATE candidates SET state = 'INSUFFICIENT_DATA', rationale = ? WHERE id = ? AND state NOT IN ('REJECTED', 'SECURITY_BLOCKED', 'POSITION_CLOSED')",
                (reason, candidate["id"]),
            )
        self._release_qualification_hold()

    def _monitor_candidate(self, candidate: sqlite3.Row) -> bool:
        """Trade polls stay with funded routes, live qualifications, and open positions."""

        if self._open_position(candidate["mint"], candidate["pool"]) is not None:
            return True
        if candidate["state"] in {"POSITION_CLOSED", "REJECTED", "EXPIRED", "SECURITY_BLOCKED"}:
            return False
        evidence = self._evidence(candidate)
        route = evidence.get("pool_route") if isinstance(evidence.get("pool_route"), dict) else {}
        if route.get("supported") is not True and route.get("reason"):
            return False
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        if qualification.get("status") in {"REJECTED", "INCOMPLETE", "UNSUPPORTED"}:
            return False
        if qualification.get("status") in {"ACTIVE", "COMPLETE"}:
            return True
        pending = self.connection.execute(
            """
            SELECT 1 FROM jobs
            WHERE candidate_id = ? AND kind = 'pool_route' AND status IN ('SCHEDULED', 'RESERVED', 'RESPONDED')
            """,
            (candidate["id"],),
        ).fetchone()
        return pending is not None

    def _market_evidence_current(self, candidate: sqlite3.Row, now: datetime) -> bool:
        """A market snapshot can age out. It is never security evidence."""

        history = self._history(candidate)
        stamps = [
            str(row.get("retrieved_at") or "")
            for row in history
            if isinstance(row, dict) and row.get("source") == "market" and row.get("retrieved_at")
        ]
        if not stamps:
            return True
        latest = max(stamps)
        try:
            age = (_parse_time(_now_text(now)) - _parse_time(latest)).total_seconds()
        except (TypeError, ValueError):
            return False
        return 0 <= age <= FRESHNESS_SECONDS

    def _schedule_eligible_refresh(self, candidate: sqlite3.Row, now: datetime) -> None:
        """Refresh the selected RPC-eligible candidate before qualification. This does not reserve a package."""

        pending = self.connection.execute(
            """
            SELECT 1 FROM jobs
            WHERE candidate_id = ? AND kind = 'monitor' AND status IN ('SCHEDULED', 'RESERVED', 'RESPONDED', 'DISPATCHED')
            """,
            (candidate["id"],),
        ).fetchone()
        if pending is not None:
            return
        gecko = self.connection.execute("SELECT * FROM budgets WHERE provider = 'gecko'").fetchone()
        if gecko is None:
            return
        free = int(gecko["maximum"]) - int(gecko["consumed"]) - int(gecko["reserved"]) - int(gecko["monitoring_reserved"]) - int(gecko["qualification_reserved"])
        if free < 1:
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'qualification_deferred', ?)",
                (_now_text(now), "the selected candidate waits because its market observation is stale and no Gecko read remains"),
            )
            return
        due = _now_text(now)
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'monitor', 'gecko', 35, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (f"monitor-refresh-{candidate['mint']}-{candidate['pool']}-{due}", due, candidate["id"], candidate["mint"], candidate["pool"]),
        )
        self.connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, 'qualification_refresh', ?)",
            (_now_text(now), f"selected candidate {candidate['mint']} waits for a current market observation"),
        )

    def _schedule_market_followup(self, candidate: sqlite3.Row, now: datetime, *, repeated: bool = False) -> None:
        if self._open_position(candidate["mint"], candidate["pool"]) is None and self._trade_observations_used() >= TRADE_OBSERVATION_CEILING:
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'monitor_ceiling', ?)",
                (_now_text(now), "trade observation allocation is exhausted"),
            )
            return
        if self._open_position(candidate["mint"], candidate["pool"]) is None and not self._monitor_candidate(candidate):
            evidence = self._evidence(candidate)
            route = evidence.get("pool_route") if isinstance(evidence.get("pool_route"), dict) else {}
            qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
            rank = evidence.get("rank") if isinstance(evidence.get("rank"), dict) else {}
            if (route.get("supported") is not True and route.get("reason")) or qualification.get("status") in {"REJECTED", "INCOMPLETE", "UNSUPPORTED"}:
                return
            if rank.get("qualifies_for_rpc") is True:
                return
            if self._market_count(candidate) >= UNQUALIFIED_MARKET_LIMIT:
                return
        evidence = self._evidence(candidate)
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        if (
            self._market_count(candidate) >= UNQUALIFIED_MARKET_LIMIT
            and not self._qualification_active(candidate)
            and qualification.get("status") != "COMPLETE"
        ):
            return
        delay = self._monitor_delay(candidate, evidence, now, repeated=repeated)
        due = _now_text(_parse_time(_now_text(now)) + timedelta(seconds=delay))
        job_key = f"monitor-{candidate['mint']}-{candidate['pool']}-{_now_text(now)}"
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'monitor', 'gecko', 35, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (job_key, due, candidate["id"], candidate["mint"], candidate["pool"]),
        )
        self.connection.execute("UPDATE candidates SET next_deadline = ? WHERE id = ?", (due, candidate["id"]))

    def _route_closed(self, evidence: dict[str, Any]) -> bool:
        route = evidence.get("pool_route") if isinstance(evidence.get("pool_route"), dict) else {}
        return route.get("supported") is not True and bool(route.get("reason"))

    def _rank_and_qualify(self, now: datetime) -> None:
        if self.connection.execute("SELECT 1 FROM candidates WHERE evidence_json LIKE '%\"status\": \"ACTIVE\"%'").fetchone():
            return
        rows = self.connection.execute(
            "SELECT * FROM candidates WHERE state IN ('DISCOVERED', 'GATHERING_EVIDENCE', 'MONITORING', 'INSUFFICIENT_DATA')"
        ).fetchall()
        ranked = []
        for row in rows:
            evidence = self._evidence(row)
            rank = evidence.get("rank") if isinstance(evidence.get("rank"), dict) else {}
            qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
            if rank.get("qualifies_for_rpc") is not True or qualification or self._route_closed(evidence):
                continue
            ranked.append((int(rank.get("score") or 0), row))
        if not ranked:
            return
        ranked.sort(key=lambda item: str(item[1]["mint"]))
        ranked.sort(key=self._selection_key, reverse=True)
        winner = ranked[0][1]
        if len(ranked) > 1:
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'candidate_ranked', ?)",
                (_now_text(now), f"selected score {ranked[0][0]}; {len(ranked) - 1} lower-ranked candidates wait"),
            )
        if not self._market_evidence_current(winner, now):
            self._schedule_eligible_refresh(winner, now)
            return
        evidence = self._evidence(winner)
        route = evidence.get("pool_route") if isinstance(evidence.get("pool_route"), dict) else {}
        if route.get("supported") is True and evidence.get("pool_supported") is True:
            self._begin_qualification(winner, now)
            return
        self._schedule_pool_route(winner, now)

    def _schedule_pool_route(self, candidate: sqlite3.Row, now: datetime) -> None:
        """One owner read. It does not reserve a qualification package."""

        if self.connection.execute(
            "SELECT 1 FROM jobs WHERE candidate_id = ? AND kind = 'pool_route' AND status IN ('SCHEDULED', 'RESERVED', 'RESPONDED')",
            (candidate["id"],),
        ).fetchone():
            return
        rpc_free = self._rpc_free_for_new_candidate()
        package_limit_reached = (
            self._configured_rpc_endpoint() == HELIUS_RPC_ORIGIN
            and self._full_packages_begun() >= HELIUS_QUALIFICATION_PACKAGES
        )
        if package_limit_reached or rpc_free < 1:
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'qualification_deferred', ?)",
                (
                    _now_text(now),
                    "three qualification packages are already reserved"
                    if package_limit_reached
                    else "the strongest candidate waits because one complete assessment and the post-entry reserve do not both fit",
                ),
            )
            evidence = self._evidence(candidate)
            if not package_limit_reached and rpc_free >= 1 and not evidence.get("mint_screen"):
                evidence["mint_screen"] = "SCHEDULED"
                self._save_evidence(candidate, evidence)
                self.connection.execute(
                    """
                    INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
                    VALUES (?, 'mint_screen', 'solana_rpc', 20, ?, 'SCHEDULED', ?, ?, ?)
                    """,
                    (f"mint-screen-{candidate['mint']}", _now_text(now), candidate["id"], candidate["mint"], candidate["pool"]),
                )
            return
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'pool_route', 'solana_rpc', 33, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (f"pool-route-{candidate['mint']}", _now_text(now), candidate["id"], candidate["mint"], candidate["pool"]),
        )

    def _apply_pool_route(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is None:
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": "IGNORED"}
        body = complete_provider_body(payload)
        account = body.get("result", {}).get("value") if isinstance(body.get("result"), dict) else None
        parsed = pool_liquidity(
            account if isinstance(account, dict) else None,
            pool=str(candidate["pool"]),
            mint=str(candidate["mint"]),
            provider_reserve=self._latest_reserve(candidate),
            sol_usd=None,
            retrieved_at=payload.get("retrieved_at"),
            provider_time=None,
        )
        parsed["timestamps_compatible"] = None
        evidence = self._evidence(candidate)
        evidence["pool_route"] = {
            "supported": parsed["supported"] is True and parsed["base_mint_matches"] is True and parsed["quote_mint_is_wsol"] is True,
            "reason": parsed.get("reason"),
            "protocol": parsed.get("protocol"),
            "owner": parsed.get("owner"),
            "data_len": parsed.get("data_len"),
            "decoder": None if parsed.get("supported") is not True else parsed.get("decoder"),
            "discovery_dex": evidence.get("discovery_dex"),
            "discovery_dex_is_proof": False,
        }
        if evidence["pool_route"]["supported"] is not True:
            if parsed.get("reason") == "UNSUPPORTED_POOL_PROGRAM":
                evidence["pool_route"]["decoder"] = None
            reason = str(parsed.get("reason") or "POOL_LAYOUT_UNSUPPORTED")
            if reason != "UNSUPPORTED_POOL_PROGRAM" and parsed["supported"] is True:
                reason = "POOL_LAYOUT_UNSUPPORTED"
            unfunded = {
                "UNSUPPORTED_POOL_PROGRAM",
                "UNSUPPORTED_BONDING_CURVE_LAYOUT",
                "BONDING_CURVE_COMPLETE",
                "BONDING_CURVE_MIGRATED",
                "UNSUPPORTED_QUOTE_MINT",
                "UNSUPPORTED_QUOTE_VALUATION",
                "BONDING_CURVE_IDENTITY_MISMATCH",
                "BONDING_CURVE_RESERVES_UNUSABLE",
                "WRONG_PROGRAM",
            }
            if self._open_position(candidate["mint"], candidate["pool"]) is not None and reason in {"BONDING_CURVE_COMPLETE", "BONDING_CURVE_MIGRATED"}:
                evidence["bonding_curve"] = parsed.get("bonding_curve")
                self._save_evidence(candidate, evidence)
                self._hold_unresolved_migration(candidate, now, reason)
                return {"job_key": job["job_key"], "status": reason, "mint": candidate["mint"], "decoder": None}
            status = "UNSUPPORTED" if reason in unfunded else "INCOMPLETE"
            self._finish_unfunded_route(candidate, evidence, reason, status, now)
            return {"job_key": job["job_key"], "status": reason, "mint": candidate["mint"], "decoder": None}
        evidence.update(parsed)
        evidence["pool_supported"] = True
        evidence["pool_route"]["decoder"] = parsed.get("decoder")
        self._save_evidence(candidate, evidence)
        self._begin_qualification(candidate, now)
        return {"job_key": job["job_key"], "status": "SUPPORTED_POOL", "mint": candidate["mint"], "decoder": parsed.get("decoder")}

    def _finish_unfunded_route(self, candidate: sqlite3.Row, evidence: dict[str, Any], reason: str, status: str, now: datetime) -> None:
        """Record the owner result without releasing another candidate's reserve."""

        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        qualification["status"] = status
        qualification["reason"] = reason
        evidence["qualification"] = qualification
        self._save_evidence(candidate, evidence)
        self._set_state(candidate, "INSUFFICIENT_DATA", reason, {"security_decision": "INSUFFICIENT_DATA", "cost_assessment": UNKNOWN}, now)
        self.connection.execute(
            "UPDATE jobs SET status = 'CANCELLED' WHERE candidate_id = ? AND kind IN ('monitor', 'exit_check') AND status = 'SCHEDULED'",
            (candidate["id"],),
        )
        self._ensure_discovery(now)
        self._rank_and_qualify(now)

    def _fail_pool_route(self, job: sqlite3.Row, now: datetime, reason: str) -> None:
        if job["candidate_id"] is None:
            return
        candidate = self.connection.execute("SELECT * FROM candidates WHERE id = ?", (job["candidate_id"],)).fetchone()
        if candidate is None:
            return
        evidence = self._evidence(candidate)
        attempts = int(evidence.get("pool_route_attempts") or 0) + 1
        evidence["pool_route_attempts"] = attempts
        if attempts <= QUALIFICATION_RECOVERY_LIMIT:
            self._save_evidence(candidate, evidence)
            due = _now_text(_parse_time(_now_text(now)) + timedelta(seconds=max(10, 0)))
            self.connection.execute(
                """
                INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
                VALUES (?, 'pool_route', 'solana_rpc', 33, ?, 'SCHEDULED', ?, ?, ?)
                """,
                (f"pool-route-{candidate['mint']}-r{attempts}", due, candidate["id"], candidate["mint"], candidate["pool"]),
            )
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'qualification_recovery', ?)",
                (_now_text(now), f"pool route {reason}"),
            )
            return
        evidence["pool_route"] = {
            "supported": False,
            "reason": "POOL_ROUTE_UNAVAILABLE",
            "decoder": None,
            "discovery_dex": evidence.get("discovery_dex"),
            "discovery_dex_is_proof": False,
        }
        self._save_evidence(candidate, evidence)
        self._set_state(candidate, "INSUFFICIENT_DATA", "POOL_ROUTE_UNAVAILABLE", {"security_decision": "INSUFFICIENT_DATA", "cost_assessment": UNKNOWN}, now)
        self.connection.execute(
            "UPDATE jobs SET status = 'CANCELLED' WHERE candidate_id = ? AND kind IN ('monitor', 'exit_check') AND status = 'SCHEDULED'",
            (candidate["id"],),
        )
        self._ensure_discovery(now)
        self._rank_and_qualify(now)

    def _begin_qualification(self, candidate: sqlite3.Row, now: datetime) -> None:
        rpc = self.connection.execute("SELECT * FROM budgets WHERE provider = 'solana_rpc'").fetchone()
        gecko = self.connection.execute("SELECT * FROM budgets WHERE provider = 'gecko'").fetchone()
        if rpc is None or gecko is None:
            return
        need = RPC_QUALIFICATION_READS + RPC_POST_ENTRY_RESERVE + RPC_QUALIFICATION_RECOVERY
        rpc_free = self._rpc_free_for_new_candidate()
        gecko_free = int(gecko["maximum"]) - int(gecko["consumed"]) - int(gecko["reserved"]) - int(gecko["monitoring_reserved"]) - int(gecko["qualification_reserved"])
        evidence = self._evidence(candidate)
        package_limit_reached = (
            self._configured_rpc_endpoint() == HELIUS_RPC_ORIGIN
            and self._full_packages_begun() >= HELIUS_QUALIFICATION_PACKAGES
        )
        if package_limit_reached or rpc_free < need or gecko_free < GECKO_SOL_USD_READS + GECKO_SOL_USD_FILL_REFRESHES:
            self.connection.execute(
                "INSERT INTO events (at, kind, detail) VALUES (?, 'qualification_deferred', ?)",
                (
                    _now_text(now),
                    "three qualification packages are already reserved"
                    if package_limit_reached
                    else "the strongest candidate waits because one complete assessment and the post-entry reserve do not both fit",
                ),
            )
            if not package_limit_reached and rpc_free >= 1 and not evidence.get("mint_screen"):
                evidence["mint_screen"] = "SCHEDULED"
                self._save_evidence(candidate, evidence)
                self.connection.execute(
                    """
                    INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
                    VALUES (?, 'mint_screen', 'solana_rpc', 20, ?, 'SCHEDULED', ?, ?, ?)
                    """,
                    (f"mint-screen-{candidate['mint']}", _now_text(now), candidate["id"], candidate["mint"], candidate["pool"]),
                )
            return
        self.connection.execute(
            "UPDATE budgets SET qualification_reserved = qualification_reserved + ? WHERE provider = 'solana_rpc'",
            (need,),
        )
        self.connection.execute(
            "UPDATE budgets SET qualification_reserved = qualification_reserved + ? WHERE provider = 'gecko'",
            (GECKO_SOL_USD_READS + GECKO_SOL_USD_FILL_REFRESHES,),
        )
        if evidence.get("pool_supported") is True:
            evidence["qualification"] = {"status": "ACTIVE", "step": "pool", "snapshots": 0}
            self._save_evidence(candidate, evidence)
            self._schedule_qualification_job(candidate, "security", now)
        else:
            evidence["qualification"] = {"status": "ACTIVE", "step": "security", "snapshots": 0}
            self._save_evidence(candidate, evidence)
            self._schedule_qualification_job(candidate, "security", now)
        self._schedule_market_followup(candidate, now)

    def _rpc_free_for_new_candidate(self) -> int:
        """Leave the pre-entry and exit liquidity reads unavailable to another candidate."""

        rpc = self.connection.execute("SELECT * FROM budgets WHERE provider = 'solana_rpc'").fetchone()
        if rpc is None:
            return 0
        free = (
            int(rpc["maximum"])
            - int(rpc["consumed"])
            - int(rpc["reserved"])
            - int(rpc["monitoring_reserved"])
            - int(rpc["qualification_reserved"])
        )
        if self._configured_rpc_endpoint() != HELIUS_RPC_ORIGIN:
            return free
        if self.connection.execute("SELECT 1 FROM positions WHERE status != 'CLOSED'").fetchone() is not None:
            return free
        return free - (LIQUIDITY_REFRESH_RPC + EXIT_LIQUIDITY_REFRESHES * LIQUIDITY_REFRESH_RPC)

    def _full_packages_begun(self) -> int:
        begun = 0
        for row in self.connection.execute("SELECT evidence_json FROM candidates"):
            evidence = json.loads(row["evidence_json"] or "{}")
            qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
            if qualification_occupies_slot(qualification):
                begun += 1
        return begun

    def _schedule_qualification_job(self, candidate: sqlite3.Row, step: str, now: datetime, *, delay: int = 0) -> None:
        provider = "gecko" if step == "sol_usd" else "solana_rpc"
        due = _now_text(_parse_time(_now_text(now)) + timedelta(seconds=delay))
        qualification = self._evidence(candidate).get("qualification") if isinstance(self._evidence(candidate).get("qualification"), dict) else {}
        snapshot = int(qualification.get("snapshots") or 0)
        attempt = int(qualification.get("recovery_attempts") or 0)
        suffix = f"-{snapshot + 1}" if step == "holders" else ""
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, ?, ?, 25, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (f"{step}-{candidate['mint']}{suffix}-r{attempt}", step, provider, due, candidate["id"], candidate["mint"], candidate["pool"]),
        )

    def _release_qualification_hold(self, *, keep_gecko: int = 0) -> None:
        self.connection.execute("UPDATE budgets SET qualification_reserved = 0 WHERE provider != 'gecko'")
        self.connection.execute(
            "UPDATE budgets SET qualification_reserved = ? WHERE provider = 'gecko'",
            (max(int(keep_gecko), 0),),
        )

    def _stop_qualification(self, candidate: sqlite3.Row, reason: str, now: datetime, *, reject: bool = False, status: str | None = None) -> None:
        evidence = self._evidence(candidate)
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        qualification["status"] = status or ("REJECTED" if reject else "INCOMPLETE")
        qualification["reason"] = reason
        evidence["qualification"] = qualification
        self._save_evidence(candidate, evidence)
        self._release_qualification_hold()
        state = "REJECTED" if reject else "INSUFFICIENT_DATA"
        self._set_state(candidate, state, reason, {"security_decision": state, "cost_assessment": UNKNOWN}, now)
        self.connection.execute(
            """
            UPDATE jobs
            SET status = 'CANCELLED'
            WHERE candidate_id = ? AND kind IN ('monitor', 'exit_check') AND status = 'SCHEDULED'
            """,
            (candidate["id"],),
        )
        self._ensure_discovery(now)
        self._rank_and_qualify(now)

    def _apply_qualification_step(self, job: sqlite3.Row, payload: dict[str, Any], now: datetime) -> dict[str, Any]:
        candidate = self._candidate_for(job, payload)
        if candidate is None:
            self._release_qualification_hold()
            self._ensure_discovery(now)
            return {"job_key": job["job_key"], "status": "IGNORED"}
        if candidate["state"] in {"REJECTED", "SECURITY_BLOCKED"}:
            return {"job_key": job["job_key"], "status": candidate["state"], "mint": candidate["mint"]}
        evidence = self._evidence(candidate)
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        body = complete_provider_body(payload)
        step = str(job["kind"])
        if step == "fees":
            classified = classify_fee_response(
                body,
                bonding_curve=evidence.get("protocol") == "pump_fun_bonding_curve",
            )
            if classified["outcome"] == "recoverable":
                self._recover_or_abandon(job, now, str(classified["reason"]))
                return {"job_key": job["job_key"], "status": classified["reason"], "mint": candidate["mint"]}
            if classified["outcome"] in {"absent", "invalid"}:
                failure = str(classified["reason"])
                self._stop_qualification(candidate, failure, now)
                return {"job_key": job["job_key"], "status": failure, "mint": candidate["mint"]}
        failure = self._record_qualification_step(candidate, evidence, qualification, step, body, payload)
        if failure is not None:
            self._stop_qualification(
                candidate,
                failure,
                now,
                reject=failure in {"MINT_AUTHORITY_PRESENT", "DANGEROUS_EXTENSION"},
                status="UNSUPPORTED" if failure == "UNSUPPORTED_POOL_PROGRAM" else None,
            )
            return {"job_key": job["job_key"], "status": failure, "mint": candidate["mint"]}
        nxt = self._next_qualification_step(qualification)
        evidence["qualification"] = qualification
        self._save_evidence(candidate, evidence)
        if nxt is None:
            qualification["status"] = "COMPLETE"
            evidence["qualification"] = qualification
            self._save_evidence(candidate, evidence)
            self._release_unused_recovery()
            self.connection.execute(
                "UPDATE candidates SET rationale = ? WHERE id = ?",
                ("qualification evidence is complete", candidate["id"]),
            )
            return {"job_key": job["job_key"], "status": "QUALIFICATION_COMPLETE", "mint": candidate["mint"]}
        delay = 60 if nxt == "holders" and int(qualification.get("snapshots") or 0) >= 1 else 0
        self._schedule_qualification_job(candidate, nxt, now, delay=delay)
        return {"job_key": job["job_key"], "status": "QUALIFICATION_CONTINUED", "next": nxt, "mint": candidate["mint"]}

    def _record_qualification_step(
        self,
        candidate: sqlite3.Row,
        evidence: dict[str, Any],
        qualification: dict[str, Any],
        step: str,
        body: dict[str, Any],
        payload: dict[str, Any],
    ) -> str | None:
        if step == "security":
            decoded = payload.get("mint_decode") if isinstance(payload.get("mint_decode"), dict) else {}
            if decoded.get("decoded") is not True:
                return str(decoded.get("reason") or payload.get("security_decode_reason") or "MINT_ACCOUNT_NOT_DECODED")
            names = dangerous_extension_names(decoded)
            if names:
                evidence["extensions_present"] = names
                return "DANGEROUS_EXTENSION"
            blocked = extension_block(decoded)
            if blocked:
                evidence["extensions_present"] = decoded.get("extension_names") or []
                return blocked
            if decoded.get("mint_authority") == "VERIFIED_PRESENT":
                return "MINT_AUTHORITY_PRESENT"
            evidence.update(
                {
                    "mint_authority": decoded.get("mint_authority", UNKNOWN),
                    "freeze_authority": decoded.get("freeze_authority", UNKNOWN),
                    "supply": decoded.get("supply", UNKNOWN),
                    "decimals": decoded.get("decimals"),
                    "token_program": decoded.get("token_program", UNKNOWN),
                    "extensions_present": [],
                    "security_available": True,
                }
            )
            if evidence.get("protocol") == "pump_fun_bonding_curve" and decoded.get("token_program") in {
                "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
            }:
                from app.services.pump_bonding_curve import associated_token_address

                evidence["base_vault"] = associated_token_address(str(candidate["pool"]), str(candidate["mint"]), str(decoded["token_program"]))
            qualification["step"] = step
            return None
        if step == "holders":
            sample = holders_from_rpc(body) or {}
            accounts = sample.get("accounts") if isinstance(sample.get("accounts"), list) else []
            if not accounts:
                return "HOLDER_SAMPLE_MISSING"
            qualification["snapshots"] = int(qualification.get("snapshots") or 0) + 1
            qualification["largest_accounts"] = accounts
            qualification["step"] = step
            return None
        if step == "pool":
            account = body.get("result", {}).get("value") if isinstance(body.get("result"), dict) else None
            parsed = pool_liquidity(
                account if isinstance(account, dict) else None,
                pool=str(candidate["pool"]),
                mint=str(candidate["mint"]),
                provider_reserve=self._latest_reserve(candidate),
                sol_usd=evidence.get("sol_usd"),
                retrieved_at=payload.get("retrieved_at"),
                provider_time=None,
            )
            parsed["timestamps_compatible"] = None
            if parsed["supported"] is not True or parsed["base_mint_matches"] is not True or parsed["quote_mint_is_wsol"] is not True:
                return str(parsed.get("reason") or "POOL_LAYOUT_UNSUPPORTED")
            evidence.update(parsed)
            evidence["pool_supported"] = True
            qualification["step"] = step
            return None
        if step == "token_accounts":
            largest = qualification.get("largest_accounts") if isinstance(qualification.get("largest_accounts"), list) else []
            parsed_accounts = []
            for index, account in enumerate(parse_multiple_accounts(body)):
                fields = token_account_fields(account)
                if fields.get("decoded") is not True:
                    return str(fields.get("reason") or "TOKEN_ACCOUNT_NOT_DECODED")
                if index < len(largest) and isinstance(largest[index], dict):
                    fields["token_account"] = largest[index].get("token_account")
                parsed_accounts.append(fields)
            if len(parsed_accounts) < min(10, len(largest)):
                return "TOKEN_ACCOUNT_SAMPLE_INCOMPLETE"
            evidence["token_accounts"] = parsed_accounts
            qualification["step"] = step
            return None
        if step == "owners":
            requested: list[str] = []
            for row in evidence.get("token_accounts") or []:
                if isinstance(row, dict) and row.get("owner") and row.get("owner") not in requested:
                    requested.append(str(row["owner"]))
            mint = pool = None
            if evidence.get("protocol") == "pump_fun_bonding_curve":
                mint = str(candidate["mint"])
                pool = str(candidate["pool"])
            classified = classify_holder_owners(
                parse_multiple_accounts(body),
                requested[:5],
                curve_address=pool,
                mint=mint,
                pool=pool,
            )
            if classified["verified"] is not True:
                return str(classified["reason"])
            evidence["owner_wallets"] = classified["wallets"]
            evidence["owners_verified"] = True
            qualification["step"] = step
            return None
        if step == "fees":
            if evidence.get("protocol") == "pump_fun_bonding_curve":
                from app.services.pump_bonding_curve import curve_fee_bps_from_accounts

                curve = evidence.get("bonding_curve") if isinstance(evidence.get("bonding_curve"), dict) else {}
                supply = evidence.get("supply")
                mint_supply = int(supply) if isinstance(supply, int) or (isinstance(supply, str) and supply.isdigit()) else None
                fees = curve_fee_bps_from_accounts(
                    parse_multiple_accounts(body),
                    curve,
                    mint_supply=mint_supply,
                )
            else:
                fees = fee_bps_from_accounts(parse_multiple_accounts(body))
            if fees["supported"] is not True:
                return str(fees["reason"])
            evidence["fee_bps"] = fees["fee_bps"]
            qualification["step"] = step
            return None
        if step == "vaults":
            if evidence.get("protocol") == "pump_fun_bonding_curve":
                return self._record_bonding_curve_vaults(candidate, evidence, qualification, body, payload)
            rows = []
            for index, account in enumerate(parse_multiple_accounts(body)):
                fields = token_account_fields(account)
                if fields.get("decoded") is not True:
                    return str(fields.get("reason") or "VAULT_BALANCE_UNAVAILABLE")
                fields["role"] = "base" if index == 0 else "quote"
                rows.append(fields)
            if len(rows) != 2:
                return "VAULT_BALANCE_UNAVAILABLE"
            evidence["vaults"] = rows
            self._store_vault_observation(evidence, body, payload.get("retrieved_at"))
            qualification["step"] = step
            return None
        if step == "priority":
            priority = priority_samples(body)
            if priority["supported"] is not True:
                return str(priority["reason"])
            evidence["priority_samples"] = priority["samples"]
            qualification["step"] = step
            return None
        if step == "rent":
            rent = rent_exemption(body)
            if rent["supported"] is not True:
                return str(rent["reason"])
            evidence["rent"] = rent
            qualification["step"] = step
            return None
        if step == "sol_usd":
            price = sol_usd_from_gecko(body)
            if price["supported"] is not True:
                return str(price["reason"])
            evidence["sol_usd"] = price["sol_usd"]
            evidence["sol_usd_provider_observed_at"] = None
            evidence["sol_usd_retrieved_at"] = payload.get("retrieved_at")
            qualification["step"] = step
            return None
        return "UNSUPPORTED_QUALIFICATION_STEP"

    def _next_qualification_step(self, qualification: dict[str, Any]) -> str | None:
        snapshots = int(qualification.get("snapshots") or 0)
        done = str(qualification.get("step") or "")
        order = ["pool", "security", "holders", "token_accounts", "owners", "fees", "vaults", "priority", "rent", "sol_usd"]
        if done == "sol_usd":
            return "holders" if snapshots < 3 else None
        if done == "holders" and snapshots > 1:
            return "holders" if snapshots < 3 else None
        if done in order:
            index = order.index(done)
            if index + 1 < len(order):
                return order[index + 1]
        return None

    def _configured_rpc_endpoint(self) -> str:
        row = self.connection.execute("SELECT solana_rpc_endpoint FROM campaign WHERE id = 1").fetchone()
        endpoint = None if row is None else row["solana_rpc_endpoint"]
        if endpoint in {SOLANA_RPC, HELIUS_RPC_ORIGIN}:
            return str(endpoint)
        return SOLANA_RPC

    def _job_request(self, job: sqlite3.Row) -> dict[str, Any]:
        payload = dict(job)
        payload["rpc_endpoint"] = self._configured_rpc_endpoint()
        if job["candidate_id"] is None:
            return payload
        candidate = self.connection.execute("SELECT * FROM candidates WHERE id = ?", (job["candidate_id"],)).fetchone()
        if candidate is None:
            return payload
        evidence = self._evidence(candidate)
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        largest = qualification.get("largest_accounts") if isinstance(qualification.get("largest_accounts"), list) else []
        if job["kind"] == "token_accounts":
            payload["addresses"] = [row.get("token_account") for row in largest[:10] if isinstance(row, dict) and row.get("token_account")]
        elif job["kind"] == "owners":
            owners = []
            for row in evidence.get("token_accounts") or []:
                if isinstance(row, dict) and row.get("owner") and row.get("owner") not in owners:
                    owners.append(row["owner"])
            payload["addresses"] = owners[:5]
        elif job["kind"] == "fees":
            from app.services.stage49b1_qualification import qualification_plan

            payload["addresses"] = qualification_plan()["fee_accounts"]
        elif job["kind"] in {"vaults", "liquidity_refresh"} and evidence.get("protocol") == "pump_fun_bonding_curve":
            payload["addresses"] = [evidence.get("base_vault"), candidate["pool"]]
        elif job["kind"] in {"vaults", "liquidity_refresh"}:
            payload["addresses"] = [evidence.get("base_vault"), evidence.get("quote_vault")]
        elif job["kind"] == "liquidity_time":
            payload["slot"] = evidence.get("vault_slot")
        spec = campaign_request_spec(payload)
        if isinstance(spec, dict):
            payload["rpc_method"] = spec.get("rpc_method")
        return payload

    def _with_qualification(self, candidate: sqlite3.Row, payload: dict[str, Any]) -> dict[str, Any]:
        evidence = self._evidence(candidate)
        qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
        if qualification.get("status") != "COMPLETE":
            return payload
        supply = _decimal(evidence.get("supply"))
        accounts = []
        wallets = evidence.get("token_accounts") if isinstance(evidence.get("token_accounts"), list) else []
        for row in wallets:
            amount = _decimal(row.get("amount"))
            share = None if supply is None or supply <= 0 or amount is None else format(amount / supply, "f")
            accounts.append(
                {
                    "token_account": row.get("token_account"),
                    "owner": row.get("owner"),
                    "owner_verified": evidence.get("owners_verified") is True,
                    "share": share,
                    "amount": row.get("amount"),
                }
            )
        vaults = evidence.get("vaults") if isinstance(evidence.get("vaults"), list) else []
        reserve = payload.get("reserve_usd")
        if reserve in (None, "", UNKNOWN):
            reserve = evidence.get("pool_snapshot_reserve", UNKNOWN)
        if payload.get("trade_id") and not payload.get("buys"):
            buys = evidence.get("snapshot_buys", 0)
            sells = evidence.get("snapshot_sells", 0)
            buyers = evidence.get("snapshot_buyers", 0)
            payload = {
                **payload,
                "buys": buys,
                "sells": sells,
                "buyers": buyers,
                "transactions": {"m5": {"buys": buys, "sells": sells, "buyers": buyers}},
            }
        liquidity = liquidity_snapshot(
            {
                **evidence,
                "provider_reserve_usd": reserve,
                "timestamps_compatible": liquidity_timestamps_compatible(evidence, payload.get("retrieved_at")),
            },
            vaults,
        )
        merged = {
            **payload,
            "reserve_usd": reserve,
            "security_available": True,
            "identity_verified": evidence.get("base_mint_matches") is True and evidence.get("quote_mint_is_wsol") is True,
            "owners_verified": evidence.get("owners_verified") is True,
            "mint_authority": evidence.get("mint_authority", UNKNOWN),
            "freeze_authority": evidence.get("freeze_authority", UNKNOWN),
            "liquidity_withdraw_authority": UNKNOWN,
            "supply": evidence.get("supply", UNKNOWN),
            "accounts": accounts,
            "extensions_present": evidence.get("extensions_present") or [],
            "liquidity": liquidity,
            "evidence_records": {
                "pool": candidate["pool"],
                "protocol": evidence.get("protocol"),
                "bonding_curve": evidence.get("bonding_curve"),
                "sol_usd": evidence.get("sol_usd"),
                "fee_bps": evidence.get("fee_bps"),
                "priority_samples": evidence.get("priority_samples"),
                "reserve_usd": reserve,
                "liquidity": liquidity,
            },
            "costs_known": False,
        }
        return merged

    def _latest_reserve(self, candidate: sqlite3.Row) -> Any:
        history = self._history(candidate)
        for row in reversed(history):
            if row.get("reserve_usd") not in (None, "", UNKNOWN):
                return row.get("reserve_usd")
        return None

    def _latest_provider_time(self, candidate: sqlite3.Row) -> Any:
        history = self._history(candidate)
        for row in reversed(history):
            if row.get("provider_observed_at"):
                return row.get("provider_observed_at")
        return None

    def _schedule_followup(self, candidate: sqlite3.Row, decision: dict[str, Any], now: datetime, *, repeated: bool = False) -> None:
        fresh = self.connection.execute("SELECT * FROM candidates WHERE id = ?", (candidate["id"],)).fetchone()
        if self._qualification_active(fresh):
            self._schedule_market_followup(fresh, now, repeated=repeated)
            return
        qualification = self._evidence(fresh).get("qualification") if isinstance(self._evidence(fresh).get("qualification"), dict) else {}
        if qualification.get("status") == "COMPLETE" and self._open_position(fresh["mint"], fresh["pool"]) is None and fresh["state"] not in {"REJECTED", "SECURITY_BLOCKED", "POSITION_CLOSED", "EXPIRED"}:
            self._schedule_market_followup(fresh, now, repeated=repeated)
            return
        open_position = self._open_position(fresh["mint"], fresh["pool"])
        blocked_without_position = open_position is None and (
            fresh["state"] in {"REJECTED", "SECURITY_BLOCKED"} or decision.get("liquidity_blocks") is True
        )
        if fresh["state"] in {"REJECTED", "POSITION_CLOSED", "EXPIRED", "SECURITY_BLOCKED", "INSUFFICIENT_DATA"} or blocked_without_position:
            if fresh["state"] != "EXPIRED":
                self._ensure_discovery(now)
            return
        if self._open_position(fresh["mint"], fresh["pool"]) is None and self._monitor_candidate(fresh):
            self._schedule_market_followup(fresh, now, repeated=repeated)
            return
        if open_position is None and not decision.get("entry_allowed") and self._market_count(fresh) >= UNQUALIFIED_MARKET_LIMIT:
            if fresh["state"] != "INSUFFICIENT_DATA":
                self._set_state(fresh, "INSUFFICIENT_DATA", "unqualified candidate has no further scheduled checks", decision, now)
            self._ensure_discovery(now)
            return
        interval = _interval(fresh["state"], decision)
        due = _now_text(_parse_time(_now_text(now)) + timedelta(seconds=interval))
        priority = 10 if fresh["state"] in {"POSITION_OPEN", "EXIT_PENDING"} else int(decision.get("priority") or 40)
        kind = "exit_check" if fresh["state"] in {"POSITION_OPEN", "EXIT_PENDING"} else "monitor"
        job_key = f"{kind}-{candidate['mint']}-{candidate['pool']}-{payload_stamp(decision)}-{due}"
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, ?, 'gecko', ?, ?, 'SCHEDULED', ?, ?, ?)
            """,
            (job_key, kind, priority, due, candidate["id"], candidate["mint"], candidate["pool"]),
        )
        self.connection.execute("UPDATE candidates SET next_deadline = ? WHERE id = ?", (due, candidate["id"]))

    def _schedule_next_discovery(self, now: datetime) -> None:
        """A blocked or closed candidate leaves the remaining budget for another token."""

        scheduled = self.connection.execute(
            "SELECT 1 FROM jobs WHERE kind = 'discover' AND status = 'SCHEDULED'"
        ).fetchone()
        if scheduled is not None:
            return
        count = int(self.connection.execute("SELECT COUNT(*) AS n FROM jobs WHERE kind = 'discover'").fetchone()["n"])
        if count >= 12:
            return
        due = _now_text(_parse_time(_now_text(now)) + timedelta(seconds=300))
        self.connection.execute(
            """
            INSERT OR IGNORE INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES (?, 'discover', 'gecko', 32, ?, 'SCHEDULED', NULL, NULL, NULL)
            """,
            (f"discover-{count}", due),
        )

    def _mark_equity(self, now: datetime) -> None:
        portfolio = self.connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        positions = self.connection.execute("SELECT * FROM positions WHERE status != 'CLOSED'").fetchall()
        marked = Decimal("0")
        known = True
        for position in positions:
            candidate = self.connection.execute(
                "SELECT history_json FROM candidates WHERE mint = ? AND pool = ?",
                (position["mint"], position["pool"]),
            ).fetchone()
            history = json.loads(candidate["history_json"]) if candidate else []
            price = _decimal(history[-1].get("price_usd")) if history else None
            if price is None:
                known = False
                break
            marked += Decimal(position["quantity"]) * price
        equity = "UNKNOWN" if not known else _money(Decimal(portfolio["cash"]) + marked)
        drawdown = None
        peak = _decimal(portfolio["peak_equity"])
        if known and peak is not None:
            current = Decimal(equity)
            peak = max(peak, current)
            drawdown = _money((peak - current) / peak if peak else Decimal("0"))
            self.connection.execute("UPDATE portfolio SET peak_equity = ? WHERE id = 1", (_money(peak),))
        self.connection.execute(
            "INSERT INTO equity (at, cash, equity, drawdown) VALUES (?, ?, ?, ?)",
            (_now_text(now), portfolio["cash"], equity, drawdown),
        )


def _observation_fingerprint(payload: dict[str, Any]) -> str:
    price = _decimal(payload.get("price_usd"))
    reserve = _decimal(payload.get("reserve_usd"))
    if reserve is None:
        reserve = _decimal(payload.get("reserve_in_usd"))
    return json.dumps(
        {
            "price_usd": None if price is None else format(price, "f"),
            "reserve_usd": None if reserve is None else format(reserve, "f"),
            "provider_observed_at": _provider_timestamp(payload.get("provider_observed_at")),
            "observed_at": None if payload.get("observed_at") in (None, "", UNKNOWN) else payload.get("observed_at"),
        },
        sort_keys=True,
    )


def payload_stamp(decision: dict[str, Any]) -> str:
    return str(decision.get("observed_at") or decision.get("priority") or "next")


def _interval(state: str, decision: dict[str, Any]) -> int:
    if state in {"POSITION_OPEN", "EXIT_PENDING"}:
        return 30 if decision.get("exit_urgency", 0) >= 70 else 60
    if decision.get("priority", 40) <= 30:
        return 60
    if state == "DISCOVERED":
        return 120
    return 300


def _liquidity_snapshot(payload: dict[str, Any]) -> dict[str, Any] | None:
    snapshot = payload.get("liquidity")
    return snapshot if isinstance(snapshot, dict) else None


def _published_reserve(payload: dict[str, Any], snapshot: dict[str, Any] | None) -> Decimal | None:
    published = _decimal(payload.get("reserve_usd"))
    if published is None and snapshot is not None:
        published = _decimal(snapshot.get("provider_reserve_usd"))
    return published


def _curve_observation(payload: dict[str, Any], snapshot: dict[str, Any] | None) -> bool:
    records = payload.get("evidence_records") if isinstance(payload.get("evidence_records"), dict) else {}
    return records.get("protocol") == "pump_fun_bonding_curve" or (
        isinstance(snapshot, dict) and snapshot.get("provider_reserve_is_not_real_liquidity") is True
    )


def _comparable_observation(payload: dict[str, Any], snapshot: dict[str, Any] | None) -> bool:
    records = payload.get("evidence_records") if isinstance(payload.get("evidence_records"), dict) else {}
    if records.get("protocol") == "pumpswap":
        return True
    if not isinstance(snapshot, dict) or snapshot.get("provider_reserve_is_not_real_liquidity") is True:
        return False
    return any(
        key in snapshot
        for key in ("vault_reserve_usd", "provider_reserve_usd", "vault_addresses_verified", "reserve_valuation_supported")
    )


def verified_exit_liquidity(payload: dict[str, Any], evidence: dict[str, Any], notional: Decimal | None) -> dict[str, Any]:
    """Executable exit liquidity. The entry minimum does not veto a funded protective sell."""

    protocol = evidence.get("protocol")
    if protocol not in {"pump_fun_bonding_curve", "pumpswap"}:
        return {"applies": False, "executable": False, "amount": None, "reason": None}
    snapshot = _liquidity_snapshot(payload)
    amount = _decimal(None if snapshot is None else snapshot.get("vault_reserve_usd"))
    if snapshot is None or snapshot.get("timestamps_compatible") is not True or snapshot.get("reserve_valuation_supported") is not True or amount is None:
        reason = "stale verified exit liquidity" if isinstance(snapshot, dict) and snapshot.get("timestamps_compatible") is False else "verified exit liquidity is missing"
        return {"applies": True, "executable": False, "amount": amount, "reason": reason}
    if amount <= 0:
        return {"applies": True, "executable": False, "amount": amount, "reason": "verified exit liquidity is zero"}
    if notional is not None and notional > amount:
        return {"applies": True, "executable": False, "amount": amount, "reason": "verified exit liquidity is below the sell"}
    return {"applies": True, "executable": True, "amount": amount, "reason": None}


def verified_entry_liquidity(payload: dict[str, Any], profile: str) -> dict[str, Any]:
    """Strategy threshold for one observation. Verified liquidity cannot be replaced by a published reserve."""

    settings = PROFILES[profile if profile in PROFILES else DEFAULT_PROFILE]
    minimum = settings["min_reserve_usd"]
    snapshot = _liquidity_snapshot(payload)
    published = _published_reserve(payload, snapshot)
    if _curve_observation(payload, snapshot):
        classified = classify_liquidity(snapshot)
        amount = _decimal(None if snapshot is None else snapshot.get("vault_reserve_usd"))
        fresh = classified.get("classification") == "VERIFIED_LIQUIDITY"
        passes = fresh and amount is not None and amount > 0 and amount >= minimum
        if passes:
            reason = None
        elif classified.get("classification") == "STALE_LIQUIDITY":
            reason = "stale verified real liquidity"
        elif amount is not None and amount <= 0 and fresh:
            reason = "verified real liquidity is zero"
        elif amount is not None and amount < minimum and fresh:
            reason = "verified real liquidity is below the strategy threshold"
        else:
            reason = "verified real liquidity is missing"
        return {
            "curve": True,
            "enforced": True,
            "amount": amount,
            "published": published,
            "minimum": minimum,
            "passes": passes,
            "reason": reason,
            "classification": classified.get("classification"),
            "source": "real_quote_reserves",
        }
    if not _comparable_observation(payload, snapshot):
        passes = published is not None and published >= minimum
        return {
            "curve": False,
            "enforced": False,
            "amount": published,
            "published": published,
            "minimum": minimum,
            "passes": passes,
            "reason": None if passes else "published reserve is below the strategy threshold",
            "classification": None,
            "source": "published_reserve",
        }
    classified = classify_liquidity(snapshot)
    amount = _decimal(None if snapshot is None else snapshot.get("vault_reserve_usd"))
    classification = classified.get("classification")
    valued = isinstance(snapshot, dict) and snapshot.get("reserve_valuation_supported") is True and snapshot.get("vault_addresses_verified") is True
    if not isinstance(snapshot, dict):
        reason = "verified liquidity is missing"
        passes = False
    elif snapshot.get("timestamps_compatible") is False or classification == "STALE_LIQUIDITY":
        reason = "stale verified liquidity"
        passes = False
    elif amount is not None and amount <= 0 and valued and snapshot.get("timestamps_compatible") is True:
        reason = "verified liquidity is zero"
        passes = False
    elif classified.get("disagreement") is True or classification == "LIQUIDITY_DISCREPANCY":
        reason = "LIQUIDITY_DISCREPANCY"
        passes = False
    elif classification != "VERIFIED_LIQUIDITY" or amount is None:
        reason = "verified liquidity is missing"
        passes = False
    elif amount < minimum:
        reason = "verified liquidity is below the strategy threshold"
        passes = False
    elif published is None or published < minimum:
        reason = "published reserve is below the strategy threshold"
        passes = False
    else:
        reason = None
        passes = True
    return {
        "curve": False,
        "enforced": True,
        "amount": amount,
        "published": published,
        "minimum": minimum,
        "passes": passes,
        "reason": reason,
        "classification": classification,
        "source": "verified_vault",
    }


def assess_observation(history: list[dict[str, Any]], payload: dict[str, Any], profile: str, provider_mode: str) -> dict[str, Any]:
    """Reuse the Stage 48 decision and the Stage 49A.2 gate. No network."""

    settings = PROFILES[profile if profile in PROFILES else DEFAULT_PROFILE]
    cap = Decimal("100") * settings["max_position_fraction"]
    genuine_cost = None
    if provider_mode != "mock":
        pool = str(payload.get("pool") or "")
        if pool == FREG_POOL:
            records = payload.get("evidence_records") if isinstance(payload.get("evidence_records"), list) else []
            genuine_cost = evidence_paper_cost(records, pool=pool, size=cap, reserve_usd=payload.get("reserve_usd"))
        else:
            genuine_cost = fresh_pool_paper_cost(
                payload.get("evidence_records") if isinstance(payload.get("evidence_records"), dict) else None,
                pool=pool,
                size=cap,
                reserve_usd=payload.get("reserve_usd"),
                liquidity=payload.get("liquidity") if isinstance(payload.get("liquidity"), dict) else None,
            )
    synthetic_costs = provider_mode == "mock" and payload.get("costs_known") is True
    genuine_ready = isinstance(genuine_cost, dict) and genuine_cost.get("entry_supported") is True
    costs_for_gate = synthetic_costs or genuine_ready
    gate = security_gate(_gate_snapshot(payload, provider_mode, costs_known=costs_for_gate), profile=profile, position_open=False)
    share = None
    accounts = payload.get("accounts") if isinstance(payload.get("accounts"), list) else []
    for account in accounts:
        value = _decimal(account.get("share"))
        if value is not None:
            share = value if share is None else max(share, value)
    authorities = {"mint": payload.get("mint_authority", UNKNOWN), "freeze": payload.get("freeze_authority", UNKNOWN)}
    security = {
        "available": payload.get("security_available") is True,
        "json_rpc_success": payload.get("security_available") is True,
        "authorities": authorities,
        "largest_account_share": None if share is None else format(share, "f"),
        "security_blocked": gate["decision"] in {"BLOCK_ENTRY", "REJECT_TOKEN", "EMERGENCY_EXIT_REQUIRED"},
    }
    independent_history = [
        row
        for row in history
        if row.get("cached_duplicate") is not True and row.get("independent_momentum") is not False
    ]
    research_history = independent_history or (history[-1:] if history else [{"price_usd": None, "reserve_usd": None, "transactions": {}}])
    research = evaluate_checkpoint(
        research_history,
        security,
        profile,
        news_match=payload.get("news_match") is True,
        costs_known=costs_for_gate,
        owners_verified=payload.get("owners_verified") is True,
    )
    reserve = _decimal(payload.get("reserve_usd"))
    entry_liquidity = verified_entry_liquidity(payload, profile)
    if synthetic_costs:
        quote = quote_trade(cap, reserve, MEDIUM_COST, opening_account=False)
        cost_assessment = "SYNTHETIC_SENSITIVITY"
    elif genuine_ready and genuine_cost is not None:
        quote = genuine_cost
        cost_assessment = "GENUINE_EVIDENCE"
    else:
        quote = quote_trade(cap, reserve, None, opening_account=False)
        cost_assessment = UNKNOWN
    viable = quote.get("impact_within_tolerance") is True and _decimal(quote.get("permanent_cost_usd")) is not None
    if viable and _decimal(quote["permanent_cost_usd"]) is not None:
        round_trip = _decimal(quote["permanent_cost_usd"]) * 2 / cap
        viable = round_trip is not None and round_trip <= Decimal("0.08")
    entry_allowed = (
        research["decision"] == "PAPER_ENTRY_CANDIDATE"
        and gate["decision"] == "PASS_SECURITY_GATE"
        and viable
        and payload.get("identity_verified") is True
        and entry_liquidity["passes"] is True
    )
    if gate["decision"] in {"REJECT_TOKEN"}:
        state = "REJECTED"
    elif gate["decision"] == "BLOCK_ENTRY":
        state = "SECURITY_BLOCKED"
    elif research["decision"] == "REQUEST_MORE_EVIDENCE" or payload.get("security_available") is not True:
        state = "GATHERING_EVIDENCE" if payload.get("security_available") is not True else "INSUFFICIENT_DATA"
    elif entry_allowed:
        state = "ENTRY_ELIGIBLE"
    else:
        state = "MONITORING"
    liquidity = classify_liquidity(payload.get("liquidity") if isinstance(payload.get("liquidity"), dict) else None)
    if liquidity.get("applies") and liquidity.get("blocks_entry") is True:
        entry_allowed = False
        if state == "ENTRY_ELIGIBLE":
            state = "INSUFFICIENT_DATA"
    priority = 20 if gate["decision"] in {"EMERGENCY_EXIT_REQUIRED", "REJECT_TOKEN"} else 30 if research["opportunity"]["entry_attractiveness"] >= 80 else 40
    rationale = research["rationale"] if gate["decision"] == "PASS_SECURITY_GATE" else gate["reason"]
    if liquidity.get("applies") and liquidity.get("blocks_entry") is True and gate["decision"] == "PASS_SECURITY_GATE":
        rationale = "unresolved liquidity evidence blocks entry"
    if entry_liquidity["passes"] is not True and entry_liquidity.get("enforced") is True and gate["decision"] not in {"REJECT_TOKEN", "EMERGENCY_EXIT_REQUIRED"}:
        entry_allowed = False
        if state == "ENTRY_ELIGIBLE":
            state = "MONITORING"
        rationale = entry_liquidity["reason"]
    return {
        "state": state,
        "entry_allowed": entry_allowed,
        "position_usd": _money(cap) if entry_allowed else "0",
        "quote": quote,
        "rationale": rationale,
        "security_decision": gate["decision"],
        "cost_assessment": cost_assessment,
        "priority": priority,
        "exit_urgency": research["opportunity"]["exit_urgency"],
        "observed_at": payload.get("observed_at"),
        "research_decision": research["decision"],
        "opportunity_overrode_security": False,
        "result_class": SYNTHETIC if provider_mode == "mock" else "GENUINE_DATA_PAPER",
        "liquidity_blocks": liquidity.get("applies") is True and liquidity.get("blocks_entry") is True,
        "liquidity_classification": liquidity.get("classification"),
        "entry_liquidity_usd": None if entry_liquidity["amount"] is None else format(entry_liquidity["amount"], "f"),
        "entry_liquidity_minimum_usd": format(entry_liquidity["minimum"], "f"),
        "entry_liquidity_source": entry_liquidity.get("source"),
    }


def _gate_snapshot(payload: dict[str, Any], provider_mode: str, *, costs_known: bool | None = None) -> dict[str, Any]:
    known = payload.get("costs_known") is True if costs_known is None else costs_known
    return {
        "supply": payload.get("supply", UNKNOWN),
        "accounts": payload.get("accounts") or [],
        "mint_authority": payload.get("mint_authority", UNKNOWN),
        "freeze_authority": payload.get("freeze_authority", UNKNOWN),
        "costs_known": known,
        "liquidity_withdraw_authority": payload.get("liquidity_withdraw_authority", UNKNOWN),
        "extensions_present": payload.get("extensions_present") or [],
        "observed_at": payload.get("observed_at_unix"),
        "as_of": payload.get("as_of_unix"),
        "opportunity_score": payload.get("opportunity_score") or 0,
        "synthetic": provider_mode == "mock",
    }


def accounting_invariant(path: Path) -> dict[str, Any]:
    connection = _connect(path)
    try:
        portfolio = connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        deltas = connection.execute("SELECT cash_delta FROM fills").fetchall()
        cash = Decimal(portfolio["cash"])
        reconstructed = Decimal(portfolio["starting_cash"]) + sum((Decimal(row["cash_delta"]) for row in deltas), Decimal("0"))
        budgets = connection.execute("SELECT * FROM budgets").fetchall()
        duplicate_orders = connection.execute(
            "SELECT client_order_id, COUNT(*) AS n FROM orders GROUP BY client_order_id HAVING n > 1"
        ).fetchall()
        for row in connection.execute("SELECT kind, amount FROM cash_adjustments"):
            value = _decimal(row["amount"])
            if value is None:
                continue
            if row["kind"] == "FAILED_ATTEMPT":
                reconstructed -= value
        return {
            "cash_matches_fills": cash == reconstructed,
            "cash": _money(cash),
            "reconstructed": _money(reconstructed),
            "budgets_within_cap": all(
                row["consumed"] + row["reserved"] + row["monitoring_reserved"] + int(row["qualification_reserved"] if "qualification_reserved" in row.keys() else 0) <= row["maximum"]
                and row["reserved"] >= 0
                and row["monitoring_reserved"] >= 0
                for row in budgets
            ),
            "duplicate_orders": len(duplicate_orders),
            "negative_positions": connection.execute("SELECT COUNT(*) AS n FROM positions WHERE CAST(quantity AS REAL) < 0").fetchone()["n"],
        }
    finally:
        connection.close()


def campaign_status(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "available": False,
            "mode": "PAPER_ONLY",
            "agent_state": "STOPPED",
            "strategy": DEFAULT_PROFILE,
            "virtual_cash": "100",
            "open_positions": 0,
            "orders": 0,
            "realized_pnl": "0",
            "unrealized_pnl": UNKNOWN,
            "equity": UNKNOWN,
            "activated": False,
            "controls_enabled": False,
            "emergency_stop": False,
            "execution_ready": False,
            "orders_enabled": False,
            "result_class": "prospective",
            "prospective_status": "NOT_STARTED",
            "freg_decision": "BLOCK_ENTRY",
            "candidates": [],
            "unresolved_positions": [],
        }
    runner = ProspectiveRunner(path, GenuineProvider(), token="status-reader", min_free_disk=0, disk_free=MIN_FREE_DISK_BYTES)
    try:
        status = runner.status()
        rows = runner.connection.execute(
            "SELECT mint, pool, symbol, state, rationale, security_decision, next_deadline FROM candidates ORDER BY id"
        ).fetchall()
        status["available"] = True
        status["candidates"] = [dict(row) for row in rows]
        status["controls_enabled"] = False
        return status
    finally:
        runner.close()


def research_stage49a4_payload(root: Path | None = None) -> dict[str, Any]:
    path = root if root is not None else default_database()
    status = campaign_status(path)
    plan = pending_evidence_plan()
    revision = revised_stage49b_manifest()
    return {
        "available": True,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "execution_ready": False,
        "controls_enabled": False,
        "prospective_status": status.get("prospective_status") or ("NOT_STARTED" if not path.is_file() else "RUNNING"),
        "freg_decision": current_ownership_observation().get("current_security_decision"),
        "agent_state": status.get("agent_state") or "STOPPED",
        "strategy": status.get("strategy") or DEFAULT_PROFILE,
        "expires_at": status.get("expires_at"),
        "heartbeat": status.get("heartbeat"),
        "emergency_stop": status.get("emergency_stop", False),
        "stop_liquidates_positions": False,
        "virtual_cash": status.get("virtual_cash") or "100",
        "open_positions": status.get("open_positions", 0),
        "orders": status.get("orders", 0),
        "realized_pnl": status.get("realized_pnl") or "0",
        "unrealized_pnl": status.get("unrealized_pnl", UNKNOWN),
        "reserved_cash": status.get("reserved_cash") or "0",
        "execution_costs": status.get("execution_costs") or "0",
        "equity": status.get("equity", UNKNOWN),
        "drawdown": status.get("drawdown"),
        "budgets": status.get("budgets") or {},
        "candidates": status.get("candidates") or [],
        "unresolved_positions": status.get("unresolved_positions") or status.get("unresolved_open_positions") or [],
        "result_class": status.get("result_class") or "prospective",
        "stage49b_manifest_sha256": "6593298dd89e10c69244d75669df2f76149156baa70f675e0316ee4f38ba8d59",
        "stage49b_activated": False,
        "trading_controls_enabled": False,
        "synthetic_separated": True,
        "pending_evidence_requests": plan["combined_maximum"],
        "pending_evidence_consumed": plan["combined_consumed"],
        "revised_stage49b_sha256": revision["manifest_sha256"],
        "revised_stage49b_activated": False,
        "collection_triggered": False,
        "aspirational_target_usd": "1100",
        "target_does_not_change_risk_limits": True,
    }


def _stored_manifest(name: str) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[2] / "data" / "stage49_offline"
    path = root / name
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _result_class(provider_mode: str | None) -> str:
    if provider_mode == "mock":
        return SYNTHETIC
    if provider_mode == "genuine":
        return "GENUINE_DATA_PAPER"
    return "prospective"


def monitoring_requirement(remaining_seconds: int, max_hold_seconds: int) -> dict[str, Any]:
    """Reserve urgent-cadence coverage for the shorter of the hold cap and the time left."""

    remaining = max(int(remaining_seconds), 0)
    hold = min(remaining, max(int(max_hold_seconds), 0))
    if hold <= 0:
        return {
            "entry_supported": False,
            "hold_seconds": 0,
            "gecko": 0,
            "rpc": 0,
            "urgent_interval_seconds": URGENT_MONITOR_SECONDS,
            "normal_interval_seconds": NORMAL_MONITOR_SECONDS,
            "reason": "no monitoring time remains",
        }
    urgent_checks = (hold + URGENT_MONITOR_SECONDS - 1) // URGENT_MONITOR_SECONDS
    normal_checks = (hold + NORMAL_MONITOR_SECONDS - 1) // NORMAL_MONITOR_SECONDS
    return {
        "entry_supported": True,
        "hold_seconds": hold,
        "urgent_checks": urgent_checks,
        "normal_checks": normal_checks,
        "exit_liquidity_reads": 1,
        "failed_exit_reads": 1,
        "security_reassessments": 1,
        "exit_assessments": 1,
        "failed_exit_security_reads": 1,
        "gecko": urgent_checks + 2,
        "rpc": 3,
        "normal_interval_gecko": normal_checks + 2,
        "urgent_interval_seconds": URGENT_MONITOR_SECONDS,
        "normal_interval_seconds": NORMAL_MONITOR_SECONDS,
        "reason": "Urgent monitoring for the holding window, plus one exit-liquidity read, one failed-exit read, and three RPC checks.",
    }


def reconcile_portfolio(path: Path) -> dict[str, Any]:
    """Explain cash versus realized PnL without rewriting either figure."""

    connection = _connect(path)
    try:
        _migrate(connection)
        portfolio = connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        orders = {row["id"]: row for row in connection.execute("SELECT id, side, notional FROM orders")}
        entry_costs = Decimal("0")
        exit_costs = Decimal("0")
        for fill in connection.execute("SELECT order_id, cost FROM fills"):
            cost = Decimal(fill["cost"])
            if orders[fill["order_id"]]["side"] == "BUY":
                entry_costs += cost
            elif orders[fill["order_id"]]["side"] == "SELL":
                exit_costs += cost
        failed = Decimal("0")
        rent = Decimal("0")
        for row in connection.execute("SELECT kind, amount FROM cash_adjustments"):
            value = _decimal(row["amount"])
            if value is None:
                continue
            if row["kind"] == "FAILED_ATTEMPT":
                failed += value
            elif row["kind"] == "RENT_RECOVERED":
                rent += value
        starting = Decimal(portfolio["starting_cash"])
        cash = Decimal(portfolio["cash"])
        realized = Decimal(portfolio["realized_pnl"])
        cash_change = cash - starting
        gross = realized + exit_costs
        explained = realized - entry_costs - failed + rent
        open_positions = connection.execute("SELECT COUNT(*) AS n FROM positions WHERE status != 'CLOSED'").fetchone()["n"]
        return {
            "starting_cash": _money(starting),
            "ending_cash": _money(cash),
            "cash_change": _money(cash_change),
            "gross_trading_pnl": _money(gross),
            "net_realized_pnl": _money(realized),
            "entry_costs": _money(entry_costs),
            "exit_costs": _money(exit_costs),
            "execution_costs": _money(entry_costs + exit_costs),
            "failed_attempt_costs": _money(failed),
            "recoverable_rent": _money(rent),
            "reserved_cash": portfolio["reserved_cash"],
            "other_adjustments": "0.00000000",
            "open_positions": open_positions,
            "closed_book_reconciles": open_positions == 0 and cash_change == explained,
            "unexplained_difference": _money(realized - cash_change),
            "difference_explained_by_entry_cost": open_positions == 0 and (realized - cash_change) == entry_costs + failed - rent,
        }
    finally:
        connection.close()


def _genuine_manifest_authorized(manifest: dict[str, Any] | None) -> bool:
    if not isinstance(manifest, dict):
        return False
    return (
        manifest.get("mode") == "PAPER_ONLY"
        and manifest.get("authorized") is True
        and manifest.get("orders_enabled") is False
        and manifest.get("wallet_connected") is False
        and isinstance(manifest.get("requests"), list)
        and len(manifest["requests"]) > 0
    )


def _genuine_job_spec(manifest: dict[str, Any], job: dict[str, Any]) -> dict[str, Any] | None:
    for item in manifest.get("requests") or []:
        if not isinstance(item, dict):
            continue
        if item.get("kind") == job.get("kind") and item.get("endpoint") and item.get("method"):
            return {"method": item["method"], "endpoint": item["endpoint"], "kind": item["kind"], "timeout_seconds": 20, "follow_redirects": False}
    return None


def sol_usd_evidence_requirements() -> dict[str, Any]:
    """The seven cost reads do not establish SOL/USD. This proposes one separate read and does not add it."""

    cost = execution_cost_manifest()
    return {
        "existing_manifest_sha256": cost["manifest_sha256"],
        "existing_request_count": len(cost["requests"]),
        "manifest_modified": False,
        "sol_usd_from_existing_requests": "NOT_ESTABLISHED",
        "reason": "Fee-config accounts, vault balances, prioritization fees, and rent exemption are lamport or token amounts. The Gecko pool read is parsed for base-token price and reserve USD, not for a SOL/USD rate. No stored response is available, so none of the seven calls is treated as a conversion source.",
        "documented_base_fee": "5000 lamports per signature. USD value stays UNKNOWN until a SOL/USD source is authorized.",
        "priority_fee": "The pending getRecentPrioritizationFees read would be an estimate, not an incurred fee.",
        "modeled_execution_cost": "Synthetic sensitivity only. It is not an actual transaction fee.",
        "actual_incurred_transaction_fee": "NOT_MEASURED",
        "real_transaction_required": False,
        "proposed_separate_request": {
            "activated": False,
            "provider_requests_sent": 0,
            "method": "GET",
            "endpoint": sol_usd_manifest()["requests"][0]["endpoint"],
            "purpose": "One wrapped-SOL USD print for paper conversion. Not part of the seven-request manifest.",
            "authorization": "Requires the separate manifest and the evidence authorization phrase. Not authorized here.",
            "campaign_id": sol_usd_manifest()["campaign_id"],
            "manifest_sha256": sol_usd_manifest()["manifest_sha256"],
            "max_requests": 1,
        },
    }


def stage49b_capacity_review() -> dict[str, Any]:
    """Review the unactivated revision. Budgets are not increased and the proposal hash is unchanged."""

    proposal = revised_stage49b_manifest()
    full = monitoring_requirement(7200, 7200)
    gecko_after_discovery = 26 - 12
    short_hold = 0
    for seconds in range(0, 7201, 30):
        need = monitoring_requirement(seconds, 7200)
        if need["gecko"] <= gecko_after_discovery and need["rpc"] <= 20:
            short_hold = seconds
    return {
        "reviewed_sha256": proposal["manifest_sha256"],
        "proposal_preserved": True,
        "activated": False,
        "budgets_increased": False,
        "duration_seconds": 7200,
        "full_hold_requirement": full,
        "current_budget_supports_one_full_hold": full["gecko"] <= 26 and full["rpc"] <= 20,
        "gecko_left_after_12_discoveries": gecko_after_discovery,
        "maximum_hold_seconds_inside_current_gecko_remainder": short_hold,
        "alternatives_for_review": [
            {
                "name": "keep-current-cap",
                "gecko": 26,
                "solana_rpc": 20,
                "news_rss": 4,
                "social": 0,
                "combined": 50,
                "duration_seconds": 7200,
                "activated": False,
                "outcome": "A 7,200-second urgent monitoring window needs 242 Gecko calls and 3 RPC calls. Entry stays refused. Zero trades is the supported outcome.",
            },
            {
                "name": "same-cap-short-final-window",
                "gecko": 26,
                "solana_rpc": 20,
                "news_rss": 4,
                "social": 0,
                "combined": 50,
                "duration_seconds": 7200,
                "activated": False,
                "maximum_hold_seconds": short_hold,
                "outcome": "Discovery stays capped at 12. The remaining 14 Gecko calls can monitor one position only while the campaign time left fits that reserve.",
            },
            {
                "name": "review-only-urgent-hold-increase",
                "gecko": 12 + full["gecko"],
                "solana_rpc": 20,
                "news_rss": 4,
                "social": 0,
                "combined": 12 + full["gecko"] + 20 + 4,
                "duration_seconds": 7200,
                "activated": False,
                "applied": False,
                "outcome": "This would cover 12 discoveries and one urgent-cadence position for 7,200 seconds. It is not applied.",
            },
        ],
    }


def pending_evidence_plan() -> dict[str, Any]:
    """Verify the two unactivated manifests. This does not send them."""

    owner = ownership_followup_manifest()
    cost = execution_cost_manifest()
    sol = sol_usd_manifest()
    owner_file = _stored_manifest("ownership_followup_manifest.json")
    cost_file = _stored_manifest("execution_cost_manifest.json")
    owner_match = owner["manifest_sha256"] == "bfa4a01e7a52166556cefcc6124ba696993bad4c275ee4b004716c417f0d99e1"
    cost_match = cost["manifest_sha256"] == "dc0544d30433c0584849b51ed0bffc984643c604902f6951b0afdba23d822bfd"
    file_owner_match = owner_file.get("manifest_sha256") == owner["manifest_sha256"]
    file_cost_match = cost_file.get("manifest_sha256") == cost["manifest_sha256"]
    return {
        "owner_followup": {
            "campaign_id": owner["campaign_id"],
            "manifest_sha256": owner["manifest_sha256"],
            "hash_matches_expected": owner_match and file_owner_match,
            "activated": False,
            "provider_requests_sent": 0,
            "max_requests": owner["max_requests"],
            "endpoint": owner["endpoint"],
            "method": owner["requests"][0]["method"],
            "target": owner["requests"][0]["params"][0],
            "encoding": owner["requests"][0]["params"][1]["encoding"],
            "ledger": "data/stage49_offline/evidence_dispatch_ledger.json",
            "command": "python -m tools.stage49a4_evidence --campaign stage49a3-owner-account-preview --plan",
            "authorize_command": "python -m tools.stage49a4_evidence --campaign stage49a3-owner-account-preview --authorize --phrase \"AUTHORIZE STAGE49A3 EVIDENCE READS\"",
            "execute_command": "python -m tools.stage49a4_evidence --campaign stage49a3-owner-account-preview --execute --confirm-send --phrase \"AUTHORIZE STAGE49A3 EVIDENCE READS\"",
            "authorization": "The phrase records the ledger. --execute sends one read only when --confirm-send is also present.",
        },
        "execution_cost": {
            "campaign_id": cost["campaign_id"],
            "manifest_sha256": cost["manifest_sha256"],
            "hash_matches_expected": cost_match and file_cost_match,
            "activated": False,
            "provider_requests_sent": 0,
            "max_requests": cost["max_requests"],
            "request_count": len(cost["requests"]),
            "endpoints": [item.get("endpoint") for item in cost["requests"]],
            "ledger": "data/stage49_offline/evidence_dispatch_ledger.json",
            "command": "python -m tools.stage49a4_evidence --campaign stage49a3-execution-cost-preview --plan",
            "authorize_command": "python -m tools.stage49a4_evidence --campaign stage49a3-execution-cost-preview --authorize --phrase \"AUTHORIZE STAGE49A3 EVIDENCE READS\"",
            "execute_command": "python -m tools.stage49a4_evidence --campaign stage49a3-execution-cost-preview --execute --confirm-send --phrase \"AUTHORIZE STAGE49A3 EVIDENCE READS\"",
            "authorization": "The phrase records the ledger. Each --execute --confirm-send sends one of the seven reads.",
        },
        "sol_usd": {
            "campaign_id": sol["campaign_id"],
            "manifest_sha256": sol["manifest_sha256"],
            "activated": False,
            "provider_requests_sent": 0,
            "max_requests": sol["max_requests"],
            "endpoint": sol["requests"][0]["endpoint"],
            "separate_from_execution_cost_manifest": sol["separate_from_execution_cost_manifest"],
            "command": "python -m tools.stage49a4_evidence --campaign stage49a4-sol-usd-preview --plan",
            "authorize_command": "python -m tools.stage49a4_evidence --campaign stage49a4-sol-usd-preview --authorize --phrase \"AUTHORIZE STAGE49A3 EVIDENCE READS\"",
            "execute_command": "python -m tools.stage49a4_evidence --campaign stage49a4-sol-usd-preview --execute --confirm-send --phrase \"AUTHORIZE STAGE49A3 EVIDENCE READS\"",
        },
        "combined_maximum": owner["max_requests"] + cost["max_requests"],
        "combined_consumed": 0,
        "dispatched": False,
    }


def dispatch_pending_evidence(*_args: Any, **kwargs: Any) -> dict[str, Any]:
    """Dispatch one authorized read. Missing phrase, confirmation, or transport still refuses."""

    if kwargs.get("phrase") != EVIDENCE_AUTHORIZATION_PHRASE:
        raise RuntimeError("EVIDENCE_NOT_AUTHORIZED")
    if kwargs.get("confirm_send") is not True or kwargs.get("transport") is None or kwargs.get("ledger_path") is None:
        raise RuntimeError("EVIDENCE_EXECUTION_NOT_CONFIRMED")
    campaign_id = kwargs.get("campaign_id")
    if not isinstance(campaign_id, str):
        raise RuntimeError("UNKNOWN_EVIDENCE_CAMPAIGN")
    from app.services.stage49a4_evidence import execute_evidence

    return execute_evidence(
        campaign_id,
        str(kwargs["phrase"]),
        kwargs["ledger_path"],
        kwargs["transport"],
        confirm_send=True,
        fault=kwargs.get("fault"),
        now=kwargs.get("now"),
    )


def revised_stage49b_manifest() -> dict[str, Any]:
    """Unactivated revision. The Stage 49A.2 manifest hash is not replaced."""

    previous = campaign_proposal()
    payload: dict[str, Any] = {
        "campaign_id": "stage49b-prospective-paper",
        "revision": "stage49a4",
        "supersedes_sha256": previous["manifest_sha256"],
        "mode": "PAPER_ONLY",
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "duration_seconds": 7200,
        "duration_increased": False,
        "discovery_interval_seconds": 300,
        "budgets": {"gecko": 26, "solana_rpc": 20, "news_rss": 4, "social": 0, "combined": 50},
        "budgets_increased": False,
        "allocation": {
            "discovery": 12,
            "candidate_monitoring": 8,
            "exit_liquidity_observations": 4,
            "news_monitoring": 4,
            "mint_security": 1,
            "largest_accounts": 1,
            "pool_account": 1,
            "holder_account_reads": 4,
            "ownership_followups": 2,
            "vault_balances": 2,
            "fee_configs": 2,
            "priority_fee_estimate": 1,
            "rent_exemption": 1,
            "post_entry_security": 2,
            "exit_assessment": 2,
            "social": 0,
        },
        "unallocated_within_cap": {
            "gecko": 2,
            "solana_rpc": 1,
            "purpose": "Left unassigned inside the existing cap. Not a retry pool and not an automatic budget increase.",
        },
        "safe_support": {
            "fully_verified_candidates": 1,
            "open_positions": 1,
            "reason": "The existing cap assigns 12 Gecko discoveries, 8 candidate monitors, and 4 exit-liquidity reads, with 2 Gecko calls left unassigned. The 20 RPC calls assign 19 to one token's security, holder reads, owner follow-ups, vaults, fee configs, a priority estimate, rent, and exit checks, with 1 RPC call left unassigned. A second fully verified candidate or a second open position does not fit. Anything past those caps stays unresolved and blocks entry.",
        },
        "sol_usd": "NOT_ESTABLISHED",
        "zero_trades_is_success": True,
        "provider_requests_sent": 0,
        "stage49b_previous_revision_activated": False,
    }
    payload["manifest_sha256"] = _sha(payload)
    return payload


def gecko_request_ceiling_source() -> dict[str, Any]:
    """The historical 150 Gecko cap is the Stage 47 campaign budget, not a published provider limit."""

    from app.services.stage47_continuous_agent import CAMPAIGN_ID as STAGE47_CAMPAIGN
    from app.services.stage47_continuous_agent import GECKO_MAX
    from app.services.stage47c_reliability import GECKO_MAX as STAGE47C_GECKO_MAX

    return {
        "constant": "GECKO_MAX",
        "value": GECKO_MAX,
        "source_file": "app/services/stage47_continuous_agent.py",
        "source_line": 41,
        "campaign_id": STAGE47_CAMPAIGN,
        "classification": "INTERNAL_CAMPAIGN_RESTRICTION",
        "provider_documented_limit": "UNKNOWN",
        "provider_capability_matrix": "data/stage44_offline/provider_capability_matrix.json records geckoterminal known_rate_limits as UNKNOWN",
        "stage47c_separate_internal_cap": STAGE47C_GECKO_MAX,
        "constant_changed": False,
    }


def preliminary_stage49b_manifest() -> dict[str, Any]:
    """Unactivated ceilings. This does not change the runner budgets or send a request."""

    ceiling = gecko_request_ceiling_source()
    full = monitoring_requirement(7200, 7200)
    payload: dict[str, Any] = {
        "campaign_id": "stage49b-prospective-paper",
        "revision": "stage49b-preliminary",
        "preserves_sha256": [
            "22968f1b83536309453cb9a16a51c9f99c6ba00903a2e570bb29a093694135bf",
            revised_stage49b_manifest()["manifest_sha256"],
            "39e88c93b6e782b1da79c76d0bed518f3c95c152c2cb8d26ee02518b0dc49771",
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
        "authorization_phrase": "AUTHORIZE STAGE49B PROSPECTIVE PAPER",
        "budgets": {"gecko": 254, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 287},
        "budgets_applied": False,
        "runner_budgets_changed": False,
        "provider_requests_sent": 0,
        "allocation": {
            "discovery": 12,
            "urgent_position_checks_30s": full["urgent_checks"],
            "exit_liquidity": 1,
            "failed_exit_observation": 1,
            "normal_60s_checks_included_in_urgent_budget": full["normal_checks"],
            "news": 4,
            "social": 0,
        },
        "rpc_ceiling": 29,
        "rpc_composition": {
            "complete_holder_package": 20,
            "execution_cost_rpc": 6,
            "post_entry_reserve": 3,
            "total": 29,
            "holder_package_source": "mint, three largest-account snapshots, pool, 10 token-account reads, and 5 owner reads",
        },
        "sol_usd_refresh": {
            "inside_gecko_ceiling": False,
            "pre_campaign_manifest_requests": 1,
            "in_campaign_fill_quotes": 3,
            "unfunded_gecko_requests": 4,
            "added_to_ceiling": False,
            "reason": "The one-request SOL/USD manifest is outside this ceiling. Entry, a partial exit, and a full exit each need a current print. Thirty-second monitoring does not refresh it.",
        },
        "gecko_ceiling_source": ceiling,
        "gecko_254_exceeds_internal_stage47_cap": True,
        "provider_spacing_seconds_documented": 10,
        "provider_published_gecko_limit": "UNKNOWN",
    }
    payload["manifest_sha256"] = _sha(payload)
    return payload


def dispatch_stage49b(*_args: Any, **kwargs: Any) -> dict[str, Any]:
    """The genuine campaign stays disabled. A confirmed isolated run is the only launch path."""

    if kwargs.get("confirm_launch") is not True:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    from app.services.stage49b_launcher import launch_stage49b

    return launch_stage49b(**kwargs)
