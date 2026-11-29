"""Stage 47 continuous research agent. PAPER_ONLY. Offline until a separate authorization.

Importing this module does not schedule work, open the production catalog, or call a provider.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.services.news_collector import DEFAULT_RSS_FEEDS
from app.services.social_adapters import NOT_CONFIGURED
from app.services.solana_rpc import RpcAccountResult
from app.services.stage46_early_discovery import research_decision
from app.services.stage46_gecko_discovery import (
    interpret_security,
    parse_new_pools,
    select_candidates,
)
from app.services.token_2022_extensions import (
    STATUS_AVAILABLE,
    STATUS_NO_EXTENSIONS,
    STATUS_UNSUPPORTED,
    inspect_token_2022_mint,
)

STAGE = 47
MODE = "PAPER_ONLY"
STRATEGY_VERSION = "stage47-agent-v1"
UNKNOWN = "UNKNOWN"
AUTHORIZATION = "CONFIRM_STAGE47_CONTINUOUS_RESEARCH_PILOT"
STAGE47B_AUTHORIZATION = "CONFIRM_STAGE47B_DISK_GUARDED_PILOT"
MIN_FREE_DISK_BYTES = 2 * 1024 * 1024 * 1024
CAMPAIGN_ID = "stage47b-operational-worker"
GECKO_MAX = 150
RPC_MAX = 40
NEWS_MAX = 240
SOCIAL_MAX = 0
ACTIVE_CAP = 5
QUEUE_CAP = 20
DISCOVERY_INTERVAL_SECONDS = 900
RPC_SPACING_SECONDS = 10.0
DAY_SECONDS = 86400
FOLLOWUP_OFFSETS = (300, 900, 3600)
OPTIONAL_OFFSETS = (21600, 86400)
BUDGETS = {"gecko": GECKO_MAX, "solana_rpc": RPC_MAX, "news_rss": NEWS_MAX, "social": SOCIAL_MAX}
PRESERVED_QUOTE_CHANGES = {
    "beer": 0.0,
    "SHI": 0.0,
    "GROK": -18.38,
    "NN": -91.16,
    "PS5": -90.66,
}
TRADING_CONTROL_EXTENSIONS = frozenset(
    {"transferFeeConfig", "transferHook", "permanentDelegate", "nonTransferable", "mintCloseAuthority", "defaultAccountState"}
)
SEIZURE_EXTENSIONS = frozenset({"permanentDelegate", "nonTransferable"})
SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    state TEXT NOT NULL,
    scheduling_enabled INTEGER NOT NULL,
    emergency_stop INTEGER NOT NULL,
    last_heartbeat TEXT,
    strategy_version TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_calls (
    call_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    method TEXT NOT NULL,
    purpose TEXT NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    reserved_at TEXT NOT NULL,
    recorded_at TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS rate_limits (
    method TEXT PRIMARY KEY,
    circuit TEXT NOT NULL,
    cooldown_until TEXT,
    last_attempt_at TEXT,
    consecutive_429 INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""


def isolated_stage47_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage47_offline"


def rpc_spacing_seconds() -> float:
    """Conservative floor. Configuration may only make the gap longer."""

    raw = os.environ.get("STAGE47_RPC_SPACING_SECONDS", "")
    if not raw:
        return RPC_SPACING_SECONDS
    try:
        configured = float(raw)
    except ValueError:
        return RPC_SPACING_SECONDS
    return max(RPC_SPACING_SECONDS, configured)


def provider_spacing_seconds() -> float:
    """Provider-wide floor for Gecko and RSS. Configuration may only make the gap longer."""

    raw = os.environ.get("STAGE47_PROVIDER_SPACING_SECONDS", "")
    if not raw:
        return RPC_SPACING_SECONDS
    try:
        configured = float(raw)
    except ValueError:
        return RPC_SPACING_SECONDS
    return max(RPC_SPACING_SECONDS, configured)


def _rate_method(provider: str, method: str) -> str:
    if provider == "solana_rpc":
        return f"solana:{method}"
    return f"{provider}:{method}"


def _provider_circuit(provider: str) -> str:
    if provider == "solana_rpc":
        return "solana:provider"
    return f"{provider}:provider"


def min_free_disk_bytes() -> int:
    """Floor of 2 GiB. Configuration may only raise the safeguard."""

    raw = os.environ.get("STAGE47_MIN_FREE_DISK_BYTES", "")
    if not raw:
        return MIN_FREE_DISK_BYTES
    try:
        configured = int(raw)
    except ValueError:
        return MIN_FREE_DISK_BYTES
    return max(MIN_FREE_DISK_BYTES, configured)


def free_disk_bytes(path: Path) -> int:
    target = path if path.exists() else path.parent
    return int(shutil.disk_usage(target).free)


def require_disk_space(path: Path) -> None:
    if free_disk_bytes(path) < min_free_disk_bytes():
        raise RuntimeError("LOW_DISK_SPACE")


def authoritative_attempt_count(root: Path) -> int:
    """Spent requests live in stage47.db. The JSON request ledger is not this count."""

    db_path = root / "stage47.db"
    if not db_path.is_file():
        return 0
    connection = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        present = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'ledger_calls'").fetchone()
        if present is None:
            return 0
        return int(connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0])
    finally:
        connection.close()


def reject_if_runtime_ledger_spent(root: Path) -> int:
    """Refuse reuse when the sqlite ledger already records attempts. This does not rewrite either ledger."""

    spent = authoritative_attempt_count(root)
    if spent > 0:
        raise RuntimeError("LEDGER_ALREADY_USED")
    return spent


def _now(clock: datetime | None = None) -> datetime:
    current = clock or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def _canonical_sha256(payload: dict[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "manifest_sha256"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


class ContinuousAgent:
    """Persistent paper-research agent. Live collection stays disarmed."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = root / "stage47.db"
        self._budget_override: dict[str, int] | None = None
        self._ensure()

    def _budget_limits(self) -> dict[str, int]:
        return self._budget_override or BUDGETS

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _ensure(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            row = connection.execute("SELECT state FROM agent_state WHERE id = 1").fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO agent_state(id, state, scheduling_enabled, emergency_stop, last_heartbeat, strategy_version, updated_at) VALUES (1, 'STOPPED', 0, 0, NULL, ?, ?)",
                    (STRATEGY_VERSION, _iso(_now())),
                )
            connection.commit()

    def status(self) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM agent_state WHERE id = 1").fetchone()
            limits = self._budget_limits()
            used = {
                provider: connection.execute("SELECT COUNT(*) FROM ledger_calls WHERE provider = ?", (provider,)).fetchone()[0]
                for provider in limits
            }
        return {
            "state": row["state"],
            "scheduling_enabled": bool(row["scheduling_enabled"]),
            "emergency_stop": bool(row["emergency_stop"]),
            "last_heartbeat": row["last_heartbeat"],
            "strategy_version": row["strategy_version"],
            "updated_at": row["updated_at"],
            "live_http": False,
            "orders_enabled": False,
            "budgets_used": used,
            "budgets_remaining": {name: max(0, limit - used.get(name, 0)) for name, limit in limits.items()},
        }

    def start(self, *, clock: datetime | None = None) -> dict[str, Any]:
        """Administrator start. Arms bookkeeping only. It does not schedule provider calls."""

        current = _now(clock)
        with self.connect() as connection:
            row = connection.execute("SELECT emergency_stop FROM agent_state WHERE id = 1").fetchone()
            if row["emergency_stop"]:
                raise RuntimeError("EMERGENCY_STOP")
            connection.execute(
                "UPDATE agent_state SET state = 'RUNNING', scheduling_enabled = 0, last_heartbeat = ?, updated_at = ? WHERE id = 1",
                (_iso(current), _iso(current)),
            )
            connection.commit()
        return self.status()

    def heartbeat(self, *, clock: datetime | None = None) -> dict[str, Any]:
        current = _now(clock)
        with self.connect() as connection:
            row = connection.execute("SELECT state FROM agent_state WHERE id = 1").fetchone()
            if row["state"] != "RUNNING":
                raise RuntimeError("HEARTBEAT_REQUIRES_RUNNING")
            connection.execute(
                "UPDATE agent_state SET last_heartbeat = ?, updated_at = ? WHERE id = 1",
                (_iso(current), _iso(current)),
            )
            connection.commit()
        return self.status()

    def stop(self, *, clock: datetime | None = None) -> dict[str, Any]:
        current = _now(clock)
        with self.connect() as connection:
            connection.execute(
                "UPDATE agent_state SET state = 'STOPPED', scheduling_enabled = 0, updated_at = ? WHERE id = 1",
                (_iso(current),),
            )
            connection.commit()
        return self.status()

    def emergency_stop(self, *, clock: datetime | None = None) -> dict[str, Any]:
        current = _now(clock)
        with self.connect() as connection:
            connection.execute(
                "UPDATE agent_state SET state = 'EMERGENCY_STOP', scheduling_enabled = 0, emergency_stop = 1, updated_at = ? WHERE id = 1",
                (_iso(current),),
            )
            connection.commit()
        return self.status()

    def clear_emergency(self, *, clock: datetime | None = None) -> dict[str, Any]:
        """Return to STOPPED after an operator clears the latch. Scheduling stays off."""

        current = _now(clock)
        with self.connect() as connection:
            connection.execute(
                "UPDATE agent_state SET state = 'STOPPED', scheduling_enabled = 0, emergency_stop = 0, updated_at = ? WHERE id = 1",
                (_iso(current),),
            )
            connection.commit()
        return self.status()

    def reserve(self, call_id: str, *, provider: str, method: str, purpose: str, clock: datetime | None = None) -> dict[str, Any]:
        limits = self._budget_limits()
        if provider not in limits:
            raise RuntimeError("UNAUTHORIZED_PROVIDER")
        current = _now(clock)
        dedupe = f"{provider}|{method}|{purpose}"
        with self.connect() as connection:
            state = connection.execute("SELECT state, emergency_stop FROM agent_state WHERE id = 1").fetchone()
            if state["emergency_stop"] or state["state"] == "EMERGENCY_STOP":
                raise RuntimeError("EMERGENCY_STOP")
            if state["state"] != "RUNNING":
                raise RuntimeError("AGENT_STOPPED")
            existing = connection.execute("SELECT call_id, status FROM ledger_calls WHERE dedupe_key = ?", (dedupe,)).fetchone()
            if existing is not None:
                raise RuntimeError(f"DUPLICATE_DISPATCH:{existing['status']}")
            used = connection.execute("SELECT COUNT(*) FROM ledger_calls WHERE provider = ?", (provider,)).fetchone()[0]
            if used >= limits[provider]:
                raise RuntimeError("BUDGET_EXHAUSTED")
            rate_method = _rate_method(provider, method)
            rate = self._rate_row(connection, rate_method)
            if rate["circuit"] == "OPEN" and rate["cooldown_until"] and rate["cooldown_until"] > _iso(current):
                raise RuntimeError("RATE_LIMIT_COOLDOWN")
            if provider in {"solana_rpc", "gecko", "news_rss"}:
                provider_rate = self._rate_row(connection, _provider_circuit(provider))
                if provider_rate["circuit"] == "OPEN" and provider_rate["cooldown_until"] and provider_rate["cooldown_until"] > _iso(current):
                    raise RuntimeError("RATE_LIMIT_COOLDOWN")
                prefix = "solana:" if provider == "solana_rpc" else f"{provider}:"
                latest = connection.execute(
                    "SELECT MAX(last_attempt_at) FROM rate_limits WHERE last_attempt_at IS NOT NULL AND method LIKE ?",
                    (prefix + "%",),
                ).fetchone()[0]
                floor = rpc_spacing_seconds() if provider == "solana_rpc" else provider_spacing_seconds()
                if latest and (current - datetime.fromisoformat(latest)).total_seconds() < floor:
                    raise RuntimeError("RPC_SPACING" if provider == "solana_rpc" else "PROVIDER_SPACING")
            connection.execute(
                "INSERT INTO ledger_calls(call_id, provider, method, purpose, dedupe_key, status, reserved_at) VALUES (?, ?, ?, ?, ?, 'RESERVED', ?)",
                (call_id, provider, method, purpose, dedupe, _iso(current)),
            )
            connection.execute(
                "INSERT INTO rate_limits(method, circuit, cooldown_until, last_attempt_at, consecutive_429) VALUES (?, 'CLOSED', NULL, ?, 0) "
                "ON CONFLICT(method) DO UPDATE SET last_attempt_at = excluded.last_attempt_at",
                (rate_method, _iso(current)),
            )
            connection.commit()
        return {"call_id": call_id, "status": "RESERVED", "live_dispatched": False}

    def fail_closed(self, call_id: str, error: str, *, clock: datetime | None = None) -> dict[str, Any]:
        """An interrupted reservation is spent. The same id cannot be dispatched again."""

        current = _now(clock)
        with self.connect() as connection:
            row = connection.execute("SELECT status FROM ledger_calls WHERE call_id = ?", (call_id,)).fetchone()
            if row is None:
                raise RuntimeError("UNKNOWN_RESERVATION")
            if row["status"] != "RESERVED":
                raise RuntimeError("NOT_RETRYABLE")
            connection.execute(
                "UPDATE ledger_calls SET status = 'INTERRUPTED', recorded_at = ?, error = ? WHERE call_id = ?",
                (_iso(current), error, call_id),
            )
            connection.commit()
        return {"call_id": call_id, "status": "INTERRUPTED", "retry": False}

    def record_result(self, call_id: str, *, http_status: int, retry_after_seconds: float | None = None, clock: datetime | None = None) -> dict[str, Any]:
        current = _now(clock)
        with self.connect() as connection:
            row = connection.execute("SELECT status, method, provider FROM ledger_calls WHERE call_id = ?", (call_id,)).fetchone()
            if row is None:
                raise RuntimeError("UNKNOWN_RESERVATION")
            if row["status"] != "RESERVED":
                raise RuntimeError("NOT_RETRYABLE")
            status = "RECORDED" if 200 <= http_status < 300 else "FAILED"
            rate_method = _rate_method(row["provider"], row["method"])
            connection.execute(
                "UPDATE ledger_calls SET status = ?, recorded_at = ?, error = ? WHERE call_id = ?",
                (status, _iso(current), None if status == "RECORDED" else f"HTTP_{http_status}", call_id),
            )
            if http_status == 429:
                rate = self._rate_row(connection, rate_method)
                failures = int(rate["consecutive_429"]) + 1
                delay = retry_after_seconds if retry_after_seconds is not None else min(300.0, 2.0 ** failures)
                until = _iso(current + timedelta(seconds=delay))
                connection.execute(
                    "UPDATE rate_limits SET circuit = 'OPEN', cooldown_until = ?, consecutive_429 = ? WHERE method = ?",
                    (until, failures, rate_method),
                )
                if row["provider"] in {"solana_rpc", "gecko", "news_rss"}:
                    circuit = _provider_circuit(row["provider"])
                    self._rate_row(connection, circuit)
                    connection.execute(
                        "UPDATE rate_limits SET circuit = 'OPEN', cooldown_until = ?, consecutive_429 = ? WHERE method = ?",
                        (until, failures, circuit),
                    )
            else:
                connection.execute(
                    "UPDATE rate_limits SET circuit = 'CLOSED', cooldown_until = NULL, consecutive_429 = 0 WHERE method = ?",
                    (rate_method,),
                )
            connection.commit()
        return {"call_id": call_id, "status": status, "automatic_retry": False}

    def plan_jobs(self, *, clock: datetime | None = None) -> list[dict[str, Any]]:
        """Return a schedule. This does not enable scheduling and does not send requests."""

        current = _now(clock)
        jobs = [
            {
                "id": "discover-new-pools",
                "provider": "gecko",
                "interval_seconds": DISCOVERY_INTERVAL_SECONDS,
                "next_due": _iso(current + timedelta(seconds=DISCOVERY_INTERVAL_SECONDS)),
                "execute": False,
            }
        ]
        for offset in FOLLOWUP_OFFSETS:
            jobs.append(
                {
                    "id": f"monitor-offset-{offset}",
                    "provider": "gecko",
                    "offset_seconds": offset,
                    "execute": False,
                }
            )
        return jobs

    @staticmethod
    def _rate_row(connection: sqlite3.Connection, method: str) -> sqlite3.Row:
        row = connection.execute("SELECT * FROM rate_limits WHERE method = ?", (method,)).fetchone()
        if row is not None:
            return row
        connection.execute(
            "INSERT INTO rate_limits(method, circuit, cooldown_until, last_attempt_at, consecutive_429) VALUES (?, 'CLOSED', NULL, NULL, 0)",
            (method,),
        )
        return connection.execute("SELECT * FROM rate_limits WHERE method = ?", (method,)).fetchone()


def classify_token2022(mint: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    """Read one stored jsonParsed mint. Does not call RPC."""

    if not isinstance(payload, dict):
        return {"status": "UNKNOWN", "safe": False, "trading_extensions": {}, "reason": "missing_mint_payload"}
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    value = result.get("value") if isinstance(result.get("value"), dict) else None
    context = result.get("context") if isinstance(result.get("context"), dict) else {}
    slot = context.get("slot") if isinstance(context.get("slot"), int) else None
    inspection = inspect_token_2022_mint(mint, RpcAccountResult(value=value, slot=slot))
    present = set(inspection.extension_types)
    known = {
        "transferFeeConfig",
        "transferHook",
        "permanentDelegate",
        "defaultAccountState",
        "nonTransferable",
        "mintCloseAuthority",
        "metadataPointer",
        "tokenMetadata",
    }
    extensions: dict[str, str] = {}
    if inspection.inspection_status == STATUS_UNSUPPORTED:
        for name in known:
            extensions[name] = "UNSUPPORTED"
    elif not inspection.parser_complete:
        for name in known:
            extensions[name] = "UNKNOWN"
    else:
        for name in known:
            extensions[name] = "VERIFIED_PRESENT" if name in present else "ABSENT"
    trading_present = sorted(present & TRADING_CONTROL_EXTENSIONS)
    frozen_default = inspection.default_account_state not in (None, "", "initialized")
    blocks_entry = bool(trading_present) or frozen_default
    seizes = bool(present & SEIZURE_EXTENSIONS) or frozen_default
    return {
        "mint": mint,
        "inspection_status": inspection.inspection_status,
        "parser_complete": inspection.parser_complete,
        "extensions": extensions,
        "trading_extensions_present": trading_present,
        "blocks_research_entry": blocks_entry,
        "security_blocked": seizes,
        "safe": False,
        "update_authority_revoked": _metadata_update_revoked(payload),
        "developer_activity": UNKNOWN,
        "reason": "token2022_extension_blocks_entry" if blocks_entry else "token2022_inspected" if inspection.parser_complete else "token2022_unknown",
    }


def _metadata_update_revoked(payload: dict[str, Any]) -> bool | str:
    try:
        extensions = payload["result"]["value"]["data"]["parsed"]["info"]["extensions"]
    except (KeyError, TypeError):
        return UNKNOWN
    if not isinstance(extensions, list):
        return UNKNOWN
    for item in extensions:
        if isinstance(item, dict) and item.get("extension") == "tokenMetadata":
            state = item.get("state") if isinstance(item.get("state"), dict) else {}
            return state.get("updateAuthority") is None
    return UNKNOWN


def assess_research_security(evidence: dict[str, Any] | None, token2022: dict[str, Any] | None = None) -> dict[str, Any]:
    """Derive research readiness from evidence. Revoked authorities alone are not safe.

    The Stage 46 interpreter sets safe only when the caller already passed safe=true.
    This assessment fills that gap from observed fields and then uses the same decision function.
    """

    interpreted = interpret_security(evidence)
    extensions = token2022 or {}
    missing: list[str] = []
    if interpreted["missing"]:
        missing.append("security")
    if extensions.get("parser_complete") is not True:
        missing.append("token2022_extensions")
    concentration = None if evidence is None else evidence.get("holder_concentration")
    ownership = str((evidence or {}).get("beneficial_ownership") or UNKNOWN)
    owner_concentration = str((evidence or {}).get("owner_concentration") or UNKNOWN)
    revoked = (
        interpreted["mint_authority"] is not None
        and str((evidence or {}).get("mint_authority_status")) == "VERIFIED_REVOKED"
        and str((evidence or {}).get("freeze_authority_status")) == "VERIFIED_REVOKED"
    )
    owners_verified = ownership == "verified_owner" and owner_concentration == "distributed"
    if not owners_verified:
        missing.append("beneficial_ownership")
    blocked = interpreted["security_blocked"] is True or extensions.get("security_blocked") is True
    blocks_entry = extensions.get("blocks_research_entry") is True
    safe = bool(revoked and owners_verified and not blocked and not blocks_entry and not missing)
    return {
        "mint_authority_status": (evidence or {}).get("mint_authority_status", UNKNOWN),
        "freeze_authority_status": (evidence or {}).get("freeze_authority_status", UNKNOWN),
        "holder_concentration": concentration if concentration is not None else UNKNOWN,
        "concentration_scope": "token_account_sample",
        "beneficial_ownership": ownership,
        "owner_concentration": owner_concentration,
        "token_account_sample_is_not_safe": True,
        "token2022": extensions.get("extensions", UNKNOWN),
        "security_blocked": blocked,
        "safe": safe,
        "research_ready": safe,
        "execution_ready": False,
        "missing": missing,
        "revoked_authorities_are_not_sufficient": True,
        "reason": "security_blocker" if blocked else "research_ready" if safe else "missing_security_is_not_safe" if missing else "known_risk_not_qualified",
        "stage46_interpreter_requires_preseeded_safe": interpreted["safe"] is not True,
    }


EXECUTION_BLOCK_LABELS = frozenset(
    {
        "LIQUIDITY_COLLAPSE",
        "POSSIBLE_POOL_MIGRATION",
        "MIGRATION_UNVERIFIED",
        "INSUFFICIENT_EXECUTION_LIQUIDITY",
        "PRICE_LIQUIDITY_DIVERGENCE",
    }
)
NEAR_ZERO_LIQUIDITY_USD = 1.0
INSUFFICIENT_RESEARCH_LIQUIDITY_USD = 100.0
HEARTBEAT_STALE_SECONDS = 180


def _optional_float(value: Any) -> float | None:
    if value in (None, "", UNKNOWN):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def classify_execution_liquidity(first: dict[str, Any] | None, last: dict[str, Any] | None) -> dict[str, Any]:
    """Research labels only. They do not change production trading thresholds or create an order."""

    def liquidity(row: dict[str, Any] | None) -> float | None:
        if not isinstance(row, dict):
            return None
        return _optional_float(row.get("reserve_in_usd", row.get("liquidity_usd")))

    def price(row: dict[str, Any] | None) -> float | None:
        if not isinstance(row, dict):
            return None
        return _optional_float(row.get("price_usd", row.get("base_token_price_usd")))

    first_liquidity = liquidity(first)
    last_liquidity = liquidity(last)
    labels: list[str] = []
    if isinstance(last, dict) and last_liquidity is None:
        labels.append("MISSING_LIQUIDITY")
    elif last_liquidity is not None and last_liquidity < NEAR_ZERO_LIQUIDITY_USD and (first_liquidity is None or first_liquidity >= NEAR_ZERO_LIQUIDITY_USD):
        labels.append("LIQUIDITY_COLLAPSE")
    elif (
        first_liquidity is not None
        and last_liquidity is not None
        and first_liquidity > 0
        and last_liquidity <= first_liquidity * 0.01
        and last_liquidity < INSUFFICIENT_RESEARCH_LIQUIDITY_USD
    ):
        labels.append("LIQUIDITY_COLLAPSE")
    if "MISSING_LIQUIDITY" not in labels and last_liquidity is not None and last_liquidity < INSUFFICIENT_RESEARCH_LIQUIDITY_USD:
        labels.append("INSUFFICIENT_EXECUTION_LIQUIDITY")
    first_price = price(first)
    last_price = price(last)
    observed_change = None
    if first_price not in (None, 0) and last_price is not None:
        observed_change = (last_price - first_price) / abs(first_price)
    rolling = None
    if isinstance(last, dict):
        window = last.get("price_change_percentage")
        if isinstance(window, dict):
            rolling = _optional_float(window.get("h1"))
        if rolling is None:
            rolling = _optional_float(last.get("provider_h1_price_change_percent"))
    liquidity_fell = first_liquidity is not None and last_liquidity is not None and last_liquidity < first_liquidity * 0.5
    if observed_change is not None and observed_change > 0 and ("LIQUIDITY_COLLAPSE" in labels or liquidity_fell):
        labels.append("PRICE_LIQUIDITY_DIVERGENCE")
    return {
        "classifications": labels,
        "observed_quote_change_ratio": observed_change,
        "provider_rolling_h1_percent": rolling,
        "rolling_h1_is_not_observed_change": True,
        "price_change_is_not_executable_profit": True,
        "missing_liquidity": "MISSING_LIQUIDITY" in labels,
        "explicit_near_zero_liquidity": "LIQUIDITY_COLLAPSE" in labels,
    }


def classify_pool_migration(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Same mint on more than one pool is unverified. Prices are not joined across pools."""

    by_mint: dict[str, set[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        mint = str(row.get("base_token_mint") or row.get("mint") or "")
        pool = str(row.get("pool_address") or "")
        if not mint or not pool or mint == UNKNOWN or pool == UNKNOWN:
            continue
        by_mint.setdefault(mint, set()).add(pool)
    findings = []
    for mint, pools in sorted(by_mint.items()):
        if len(pools) < 2:
            continue
        findings.append(
            {
                "mint": mint,
                "pool_addresses": sorted(pools),
                "classifications": ["POSSIBLE_POOL_MIGRATION", "MIGRATION_UNVERIFIED"],
                "prices_joined": False,
                "conclusion": "INSUFFICIENT_EVIDENCE",
            }
        )
    return {"migrations": findings, "prices_joined": False}


def decide_research(pool: dict[str, Any], security: dict[str, Any], *, observations: int, decided_at: str) -> dict[str, Any]:
    assessment = security if "safe" in security and "missing" in security else assess_research_security(security)
    liquidity = pool.get("reserve_in_usd", UNKNOWN)
    labels = [label for label in (pool.get("execution_classifications") or []) if isinstance(label, str)]
    blocking = [label for label in labels if label in EXECUTION_BLOCK_LABELS]
    missing = list(assessment["missing"])
    evidence = {
        "security_blocked": assessment["security_blocked"],
        "missing": missing + blocking,
        "observations": observations,
        "qualified": observations >= 2 and assessment["safe"] is True and liquidity != UNKNOWN and not blocking,
        "open_position": pool.get("open_position") is True,
    }
    decision = research_decision(evidence)
    if blocking and decision.get("decision") in {"PAPER_ENTRY_CANDIDATE", "PAPER_EXIT_CANDIDATE", "MONITOR"}:
        decision["decision"] = "REQUEST_MORE_EVIDENCE"
        decision["reason"] = blocking[0]
    decision.update(
        {
            "candidate_id": pool.get("pool_address"),
            "decided_at": decided_at,
            "strategy_version": STRATEGY_VERSION,
            "risk": "SECURITY_BLOCKER" if assessment["security_blocked"] else "INCOMPLETE" if assessment["missing"] or blocking else "QUALIFIED_RESEARCH" if assessment["safe"] else "KNOWN_RISK",
            "confidence": "LOW",
            "confidence_is_not_probability": True,
            "missing_evidence": missing + blocking,
            "execution_classifications": labels,
            "price_change_is_not_executable_profit": True,
            "order_placed": False,
            "uses_future_outcome": False,
        }
    )
    return decision


def _known(value: Any) -> bool:
    return value not in (None, "", UNKNOWN)


def priority_components(row: dict[str, Any]) -> dict[str, Any]:
    """Explain a discovery-time score. Future prices and later outcomes are ignored."""

    liquidity = row.get("reserve_in_usd")
    liquidity_score = 0.0
    execution = UNKNOWN
    if isinstance(liquidity, (int, float)) and not isinstance(liquidity, bool):
        liquidity_score = min(float(liquidity), 10000.0) / 10000.0 * 30.0
        execution = "LOW" if liquidity < 50 else "ADEQUATE_FOR_RESEARCH"
        if liquidity < 50:
            liquidity_score -= 20.0
    transactions = row.get("transactions") if isinstance(row.get("transactions"), dict) else {}
    hour = transactions.get("h1") if isinstance(transactions.get("h1"), dict) else {}
    buys = hour.get("buys") if isinstance(hour.get("buys"), int) else 0
    sells = hour.get("sells") if isinstance(hour.get("sells"), int) else 0
    buyers = hour.get("buyers") if isinstance(hour.get("buyers"), int) else 0
    sellers = hour.get("sellers") if isinstance(hour.get("sellers"), int) else 0
    activity = min(buys + sells, 50) / 50.0 * 20.0
    organic = 10.0 if buyers > 0 and sellers > 0 else 0.0
    completeness = 8.0 * sum(
        1
        for value in (row.get("pool_created_at"), row.get("dex"), row.get("base_token_mint"), row.get("fdv_usd"), row.get("price_usd"))
        if _known(value)
    )
    age_bonus = 10.0 if _known(row.get("pool_created_at")) else 0.0
    security_penalty = -40.0 if row.get("security_blocked") is True else 0.0
    score = liquidity_score + activity + organic + completeness + age_bonus + security_penalty
    return {
        "score": round(score, 4),
        "liquidity_quality": round(liquidity_score, 4),
        "market_activity": round(activity, 4),
        "organic_activity": organic,
        "evidence_completeness": completeness,
        "pool_age_bonus": age_bonus,
        "narrative_relevance": 0.0,
        "security_risk": security_penalty,
        "estimated_execution_quality": execution,
        "ignored_future_outcome": True,
    }


def prioritize_candidates(records: list[dict[str, Any]], *, limit: int = ACTIVE_CAP) -> dict[str, Any]:
    ranked = []
    for row in records:
        if row.get("quote_token_mint") not in {"So11111111111111111111111111111111111111112", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"}:
            continue
        if row.get("pool_address_valid") is not True or row.get("base_token_mint_valid") is not True:
            continue
        ranked.append({**row, "priority": priority_components(row)})
    ranked.sort(key=lambda item: (-item["priority"]["score"], str(item.get("pool_address"))))
    return {
        "selected": ranked[:limit],
        "waiting": ranked[limit:QUEUE_CAP],
        "uses_future_outcome": False,
        "limit": limit,
    }


def selection_comparison(records: list[dict[str, Any]]) -> dict[str, Any]:
    chronological = select_candidates(records)
    priority = prioritize_candidates(records)
    chrono_ids = [row["pool_address"] for row in chronological["selected"]]
    priority_ids = [row["pool_address"] for row in priority["selected"]]
    return {
        "chronological_cohort": chrono_ids,
        "priority_cohort": priority_ids,
        "overlap": [item for item in chrono_ids if item in priority_ids],
        "selection_bias_measured": chrono_ids != priority_ids,
        "future_outcomes_used": False,
    }


def budget_feasibility(*, discovery_interval_seconds: int = DISCOVERY_INTERVAL_SECONDS) -> dict[str, Any]:
    discovery_gets = DAY_SECONDS // discovery_interval_seconds
    monitoring_reserve = GECKO_MAX - discovery_gets
    core_followups = len(FOLLOWUP_OFFSETS)
    with_longer = core_followups + len(OPTIONAL_OFFSETS)
    cohorts = monitoring_reserve // core_followups if core_followups else 0
    longer_cohorts = monitoring_reserve // with_longer if with_longer else 0
    hourly_cohorts = 24
    return {
        "discovery_interval_seconds": discovery_interval_seconds,
        "discovery_gets_per_day": discovery_gets,
        "gecko_max": GECKO_MAX,
        "monitoring_reserve_gets": monitoring_reserve,
        "fits_discovery_plus_core_followups": discovery_gets + cohorts * core_followups <= GECKO_MAX and monitoring_reserve >= 0,
        "core_followup_cohorts": cohorts,
        "pools_per_cohort": ACTIVE_CAP,
        "hourly_replacement_for_24h_fits": hourly_cohorts * core_followups <= monitoring_reserve,
        "longer_horizons_cohorts": longer_cohorts,
        "longer_horizons_fit_for_full_day": longer_cohorts >= hourly_cohorts,
        "rpc_max": RPC_MAX,
        "rpc_concurrency": 1,
        "rpc_pairs_if_no_failures": RPC_MAX // 2,
        "news_rss_max": NEWS_MAX,
        "news_feeds": len(DEFAULT_RSS_FEEDS),
        "news_hourly_cycle_fits": len(DEFAULT_RSS_FEEDS) * 24 <= NEWS_MAX,
        "social_max": SOCIAL_MAX,
        "existing_candidates_reserved_before_new": True,
        "monetary_cost": UNKNOWN,
    }


def can_accept_candidate(*, monitoring_remaining: int, followups: int = len(FOLLOWUP_OFFSETS)) -> bool:
    return monitoring_remaining >= followups


def narrative_monitoring_contract() -> dict[str, Any]:
    return {
        "mode": MODE,
        "collection_enabled": False,
        "publication_time_separate_from_discovery_time": True,
        "credible_narrative_can_precede_token": True,
        "mint_required_in_every_article": False,
        "official_association_requires_independent_evidence": True,
        "kinds": ["OFFICIAL_ANNOUNCEMENT", "RUMOR", "ORGANIC_ATTENTION", "PAID_PROMOTION", "COINCIDENTAL_NAME"],
        "categories": [
            "breaking_news",
            "celebrity_events",
            "political_developments",
            "gaming_announcements",
            "entertainment_releases",
            "viral_memes",
            "technology_developments",
            "crypto_ecosystem",
            "emerging_communities",
        ],
        "rss_feeds": [{"name": item["name"], "category": item["category"], "url": item["url"]} for item in DEFAULT_RSS_FEEDS],
        "news_budget_gets": NEWS_MAX,
        "social_providers": [
            {"platform": "reddit", "status": NOT_CONFIGURED},
            {"platform": "x", "status": NOT_CONFIGURED},
            {"platform": "telegram", "status": NOT_CONFIGURED},
        ],
        "social_budget_gets": SOCIAL_MAX,
        "monetary_cost": UNKNOWN,
    }


def campaign_manifest() -> dict[str, Any]:
    feasibility = budget_feasibility()
    payload = {
        "stage": STAGE,
        "version": STRATEGY_VERSION,
        "mode": MODE,
        "executed": False,
        "scheduling_enabled": False,
        "default_state": "STOPPED",
        "startup_collection": False,
        "providers": [
            {"name": "geckoterminal", "method": "GET", "endpoint": "https://api.geckoterminal.com/api/v2/networks/solana/new_pools", "max_attempts": GECKO_MAX},
            {"name": "geckoterminal", "method": "GET", "endpoint": "https://api.geckoterminal.com/api/v2/networks/solana/pools/multi/{addresses}", "max_attempts_shared": GECKO_MAX},
            {"name": "solana_rpc", "method": "getAccountInfo", "endpoint": "https://api.mainnet-beta.solana.com", "max_attempts": RPC_MAX, "concurrency": 1},
            {"name": "solana_rpc", "method": "getTokenLargestAccounts", "endpoint": "https://api.mainnet-beta.solana.com", "max_attempts_shared": RPC_MAX, "concurrency": 1},
            {"name": "rss", "method": "GET", "feeds": len(DEFAULT_RSS_FEEDS), "max_attempts": NEWS_MAX},
        ],
        "discovery_interval_seconds": DISCOVERY_INTERVAL_SECONDS,
        "active_monitoring_cap": ACTIVE_CAP,
        "queue_cap": QUEUE_CAP,
        "observation_offsets_seconds": list(FOLLOWUP_OFFSETS),
        "optional_offsets_seconds": list(OPTIONAL_OFFSETS),
        "campaign_id": CAMPAIGN_ID,
        "campaign_duration_seconds": DAY_SECONDS,
        "expiration_persists_across_restart": True,
        "missed_jobs": "MARK_MISSED_DO_NOT_REPLAY",
        "rpc_spacing_seconds": RPC_SPACING_SECONDS,
        "rpc_spacing_floor_seconds": RPC_SPACING_SECONDS,
        "rss_feed_urls": [item["url"] for item in DEFAULT_RSS_FEEDS],
        "min_free_disk_bytes": MIN_FREE_DISK_BYTES,
        "low_disk_action": "STOP_NEW_REQUESTS_PRESERVE_LEDGER",
        "low_disk_report": "LOW_DISK_SPACE",
        "evidence_auto_delete": False,
        "retries": 0,
        "interrupted_request": "FAIL_CLOSED",
        "emergency_stop": "reject new reservations and disable scheduling",
        "expires_when": "attempt budget or 24 hours, whichever comes first",
        "dispatch": "AUTHORIZATION_GATED",
        "authorization_phrase_in_manifest": False,
        "selection": "priority score at discovery time plus a separate chronological cohort",
        "future_outcomes_used_for_selection": False,
        "feasibility": feasibility,
        "known_cost": UNKNOWN,
        "orders_enabled": False,
        "authorization_required": True,
    }
    payload["manifest_sha256"] = _canonical_sha256(payload)
    return payload


def dispatch_stage47_campaign(
    confirmation: str,
    *,
    operator_action: bool = False,
    manifest_sha: str | None = None,
    allow_network: bool = False,
) -> dict[str, Any]:
    """Gate the operational campaign. A phrase in source, docs, or tests does not collect."""

    if confirmation != STAGE47B_AUTHORIZATION:
        raise RuntimeError("CONFIRMATION_PHRASE_MISMATCH")
    if operator_action is not True:
        raise RuntimeError("OPERATOR_ACTION_REQUIRED")
    expected = campaign_manifest()["manifest_sha256"]
    if manifest_sha != expected:
        raise RuntimeError("MANIFEST_MISMATCH")
    root = isolated_stage47_dir()
    if (root / "stage47.db").is_file() and ContinuousAgent(root).status()["emergency_stop"]:
        raise RuntimeError("EMERGENCY_STOP")
    reject_if_runtime_ledger_spent(root)
    ledger = _read_json(root / "request_ledger.json")
    if ledger.get("dispatched") or int(ledger.get("attempt_count") or 0) > 0:
        raise RuntimeError("LEDGER_ALREADY_USED")
    require_disk_space(root)
    permit = {
        "authorized": False,
        "live_http": False,
        "live_http_permitted": False,
        "requests_sent": 0,
        "dispatch": "GATE_ONLY",
        "campaign_id": CAMPAIGN_ID,
        "manifest_sha256": expected,
    }
    if allow_network:
        permit["authorized"] = True
        permit["live_http_permitted"] = True
        permit["dispatch"] = "PERMIT_WITHOUT_REQUEST"
    return permit


def _stage46_fingerprint() -> dict[str, str]:
    root = Path(__file__).resolve().parents[2] / "data" / "stage46_offline"
    names = [
        "request_ledger.json",
        "request_ledger_v2.json",
        "collection_campaign_manifest.json",
        "collection_campaign_manifest_v2.json",
        "gecko_live_report.json",
        "discovery_contract.json",
    ]
    fingerprint = {}
    for name in names:
        path = root / name
        fingerprint[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    return fingerprint


def run_stage47_offline(root: Path | None = None, *, execute_live: bool = False) -> dict[str, Any]:
    if execute_live:
        raise RuntimeError("AWAITING_LIVE_AUTHORIZATION")
    root = root or isolated_stage47_dir()
    reject_if_runtime_ledger_spent(root)
    before = _stage46_fingerprint()
    ledger_path = root / "request_ledger.json"
    if ledger_path.is_file():
        existing = _read_json(ledger_path)
        if existing.get("attempt_count", 0) or existing.get("dispatched"):
            raise RuntimeError("LEDGER_ALREADY_USED")
    agent = ContinuousAgent(root)
    if agent.status()["state"] != "STOPPED":
        agent.stop()
    manifest = campaign_manifest()
    ledger = {
        "stage": STAGE,
        "version": STRATEGY_VERSION,
        "status": "UNUSED",
        "dispatched": False,
        "attempt_count": 0,
        "budgets": BUDGETS,
        "live_http": False,
        "known_cost": UNKNOWN,
        "calls": [],
    }
    stage46_root = Path(__file__).resolve().parents[2] / "data" / "stage46_offline"
    discovery_path = stage46_root / "gecko_v2" / "G1.json"
    records: list[dict[str, Any]] = []
    if discovery_path.is_file() and root == isolated_stage47_dir():
        payload = json.loads(discovery_path.read_text(encoding="utf-8"))
        records = parse_new_pools(payload, retrieved_at="2026-11-26T17:45:03.245681+00:00").get("records") or []
    comparison = selection_comparison(records) if records else {"chronological_cohort": [], "priority_cohort": [], "overlap": [], "selection_bias_measured": False, "future_outcomes_used": False}
    report = {
        "stage": STAGE,
        "version": STRATEGY_VERSION,
        "status": "AWAITING_LIVE_AUTHORIZATION",
        "mode": MODE,
        "agent_state": "STOPPED",
        "scheduling_enabled": False,
        "startup_collection": False,
        "live_http_executed": False,
        "order_placed": False,
        "trading_authorized": False,
        "production_db_writes": False,
        "preserved_quote_changes_percent": PRESERVED_QUOTE_CHANGES,
        "quote_changes_are_executable_returns": False,
        "stage46_redispatch": False,
        "selection": comparison,
        "feasibility": manifest["feasibility"],
        "manifest_sha256": manifest["manifest_sha256"],
        "default_decision": "WAIT",
        "monetary_cost": UNKNOWN,
        "social_providers_not_configured": ["reddit", "x", "telegram"],
        "security_safe_gap": "Stage 46 interpret_security does not derive safe from revoked authorities. Stage 47 assess_research_security does, and still requires distributed concentration plus a complete Token-2022 inspection.",
    }
    _write_json(root / "report.json", report)
    _write_json(root / "agent_contract.json", {"loop": ["DISCOVER", "VALIDATE", "ANALYZE", "DECIDE", "MONITOR", "EVALUATE"], "default_state": "STOPPED", "customer_selects_tokens": False, "orders_enabled": False})
    _write_json(root / "scheduler_contract.json", {"enabled_on_startup": False, "jobs": agent.plan_jobs(clock=datetime(2026, 11, 26, tzinfo=timezone.utc)), "graceful_shutdown": "stop leaves STOPPED and does not dispatch"})
    _write_json(root / "provider_budget_contract.json", {"budgets": BUDGETS, "feasibility": manifest["feasibility"], "retries": 0, "spacing_seconds": {"solana_rpc": RPC_SPACING_SECONDS}})
    _write_json(root / "security_contract.json", {"revoked_authorities_are_not_safe": True, "token_account_sample_is_not_safe": True, "missing_concentration": UNKNOWN, "required_for_research_ready": ["mint_revoked", "freeze_revoked", "verified_owner_concentration_distributed", "token2022_parser_complete", "no_trading_control_extension"]})
    _write_json(root / "narrative_monitoring_contract.json", narrative_monitoring_contract())
    _write_json(root / "campaign_manifest.json", manifest)
    _write_json(ledger_path, ledger)
    _write_json(root / "recovery_contract.json", {"restart": "reload stage47.db and skip RESERVED or RECORDED dedupe keys", "interrupted_reservation": "FAIL_CLOSED", "automatic_retry_of_same_id": False, "temporary_429": "open a method circuit; a later new id may be reserved after cooldown and consumes a new attempt"})
    _write_json(root / "evaluation_contract.json", {"preserved_quote_changes_percent": PRESERVED_QUOTE_CHANGES, "executable_returns": False, "unobserved_outcomes": UNKNOWN, "lookahead_used": False, "survivorship": "rejected and unmonitored candidates stay in the cohort"})
    after = _stage46_fingerprint()
    if after != before:
        raise RuntimeError("stage 46 evidence changed during stage 47 preflight")
    return report


def research_stage47_payload() -> dict[str, Any]:
    """Read the isolated Stage 47 preflight. Does not collect or create files."""

    root = isolated_stage47_dir()
    report = _read_json(root / "report.json")
    manifest = _read_json(root / "campaign_manifest.json")
    agent_state = "STOPPED"
    heartbeat = None
    remaining = dict(BUDGETS)
    emergency = False
    worker_state = "STOPPED"
    authorization_state = "NOT_AUTHORIZED"
    started_at = None
    expires_at = None
    remaining_seconds = None
    last_job = None
    next_job = None
    active = 0
    waiting = 0
    cooldowns: list[dict[str, Any]] = []
    worker_error = None
    recent_decisions: list[str] = []
    stop_reason = None
    lock_pid = None
    completed_jobs = 0
    missed_jobs = 0
    failed_jobs = 0
    scheduled_jobs = 0
    restart_count = 0
    if (root / "stage47.db").is_file():
        status = ContinuousAgent(root).status()
        agent_state = status["state"]
        heartbeat = status["last_heartbeat"]
        remaining = status["budgets_remaining"]
        emergency = status["emergency_stop"]
        with ContinuousAgent(root).connect() as connection:
            present = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'campaign'").fetchone()
            if present:
                campaign = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
                if campaign:
                    worker_state = campaign["worker_state"]
                    authorization_state = "AUTHORIZED"
                    started_at = campaign["started_at"]
                    expires_at = campaign["expires_at"]
                    heartbeat = campaign["last_heartbeat"] or heartbeat
                    stop_reason = campaign["stop_reason"]
                    try:
                        remaining_seconds = max(0, int((datetime.fromisoformat(expires_at) - _now()).total_seconds()))
                    except (TypeError, ValueError):
                        remaining_seconds = None
                if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'worker_lock'").fetchone():
                    lock = connection.execute("SELECT owner_pid FROM worker_lock WHERE id = 1").fetchone()
                    lock_pid = int(lock["owner_pid"]) if lock else None
                if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'scheduled_jobs'").fetchone():
                    last = connection.execute("SELECT job_id FROM scheduled_jobs WHERE status = 'COMPLETED' ORDER BY finished_at DESC LIMIT 1").fetchone()
                    nxt = connection.execute("SELECT job_id FROM scheduled_jobs WHERE status = 'SCHEDULED' ORDER BY due_at LIMIT 1").fetchone()
                    last_job = last["job_id"] if last else None
                    next_job = nxt["job_id"] if nxt else None
                    for row in connection.execute("SELECT status, COUNT(*) AS c FROM scheduled_jobs GROUP BY status"):
                        if row["status"] == "COMPLETED":
                            completed_jobs = int(row["c"])
                        elif row["status"] == "MISSED":
                            missed_jobs = int(row["c"])
                        elif row["status"] == "FAILED":
                            failed_jobs = int(row["c"])
                        elif row["status"] == "SCHEDULED":
                            scheduled_jobs = int(row["c"])
                if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'supervisor_state'").fetchone():
                    supervisor = connection.execute("SELECT restart_count FROM supervisor_state WHERE id = 1").fetchone()
                    restart_count = int(supervisor["restart_count"]) if supervisor else 0
                if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'monitored_pools'").fetchone():
                    active = connection.execute("SELECT COUNT(*) FROM monitored_pools").fetchone()[0]
                if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'waiting_queue'").fetchone():
                    waiting = connection.execute("SELECT COUNT(*) FROM waiting_queue").fetchone()[0]
                if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'worker_events'").fetchone():
                    error = connection.execute("SELECT message FROM worker_events WHERE level = 'ERROR' ORDER BY id DESC LIMIT 1").fetchone()
                    worker_error = error["message"] if error else None
            if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'rate_limits'").fetchone():
                cooldowns = [dict(item) for item in connection.execute("SELECT method, cooldown_until FROM rate_limits WHERE circuit = 'OPEN'").fetchall()]
            if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'decisions'").fetchone():
                recent_decisions = [item["decision"] for item in connection.execute("SELECT decision FROM decisions ORDER BY id DESC LIMIT 5").fetchall()]
    failure = _read_json(root / "operational_failure.json") if (root / "operational_failure.json").is_file() else {}
    heartbeat_age = None
    if heartbeat:
        try:
            heartbeat_age = max(0, int((_now() - datetime.fromisoformat(heartbeat)).total_seconds()))
        except (TypeError, ValueError):
            heartbeat_age = None
    process_alive = False
    if isinstance(lock_pid, int) and lock_pid > 0:
        try:
            from app.services.stage47_worker import pid_alive

            process_alive = pid_alive(lock_pid)
        except Exception:
            process_alive = False
    stored_state = worker_state if authorization_state == "AUTHORIZED" else "STOPPED"
    stale = heartbeat_age is None or heartbeat_age > HEARTBEAT_STALE_SECONDS
    if stop_reason == "EMERGENCY_STOP" or emergency:
        worker_health = "EMERGENCY_STOP"
    elif stored_state == "EXPIRED":
        worker_health = "EXPIRED"
    elif stored_state in {"FAILED", "STOPPED"} and stop_reason == "OPERATIONAL_FAILURE":
        worker_health = "DEAD"
    elif stored_state == "RUNNING" and not process_alive:
        worker_health = "DEAD"
    elif stored_state == "RUNNING" and stale:
        worker_health = "STALE"
    elif stored_state == "RUNNING" and process_alive and not stale:
        worker_health = "HEALTHY"
    elif stored_state == "PAUSED":
        worker_health = "PAUSED"
    elif stored_state == "LOW_DISK_SPACE" or stop_reason == "LOW_DISK_SPACE":
        worker_health = "LOW_DISK_SPACE"
    else:
        worker_health = stored_state or "STOPPED"
    crash_reason = failure.get("crash_exception") or (stop_reason if stop_reason not in {None, "graceful"} else None)
    return {
        "stage": STAGE,
        "mode": MODE,
        "read_only": True,
        "collection_triggered": False,
        "live_http": False,
        "agent_state": worker_health if authorization_state == "AUTHORIZED" else (report.get("agent_state") or agent_state),
        "worker_state": stored_state,
        "stored_worker_state": stored_state,
        "worker_health": worker_health if authorization_state == "AUTHORIZED" else "STOPPED",
        "heartbeat_age_seconds": heartbeat_age,
        "crash_reason": crash_reason,
        "restart_count": restart_count,
        "last_successful_provider_job": last_job,
        "failed_provider_jobs": failed_jobs,
        "campaign_coverage": {
            "completed": completed_jobs,
            "missed": missed_jobs,
            "failed": failed_jobs,
            "unfinished": scheduled_jobs,
        },
        "stop_reason": stop_reason,
        "authorization_state": authorization_state,
        "campaign_started_at": started_at,
        "campaign_expires_at": expires_at,
        "remaining_seconds": remaining_seconds,
        "last_completed_job": last_job,
        "next_scheduled_job": next_job,
        "persisted_state": agent_state,
        "last_heartbeat": heartbeat,
        "scheduling_enabled": False,
        "emergency_stop": emergency,
        "active_candidates": active,
        "waiting_queue": waiting,
        "discovery_interval_seconds": DISCOVERY_INTERVAL_SECONDS,
        "provider_health": "OFFLINE_PREFLIGHT",
        "rate_limit_cooldowns": cooldowns,
        "worker_error": worker_error,
        "recent_decisions": recent_decisions,
        "budgets_remaining": remaining,
        "latest_decision": recent_decisions[0] if recent_decisions else (report.get("default_decision") or "WAIT"),
        "security_blockers": "A distributed token-account sample is not safe. Beneficial ownership stays UNKNOWN until verified owner-level evidence exists.",
        "narrative": "Nine approved RSS feeds are scheduled only by an authorized worker. Reddit, X, and Telegram stay NOT_CONFIGURED. This page does not collect.",
        "data_completeness": "OFFLINE_CONTRACT_ONLY",
        "authorization_status": report.get("status") or "AWAITING_LIVE_AUTHORIZATION",
        "manifest_sha256": manifest.get("manifest_sha256"),
        "known_cost": UNKNOWN,
        "orders_enabled": False,
        "quote_changes_are_executable_returns": False,
    }
