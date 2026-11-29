"""Stage 47C reliability pilot contract. Preparing this module does not start a campaign or send a request."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.services.news_collector import DEFAULT_RSS_FEEDS
from app.services import stage47_continuous_agent as stage47_contract
from app.services.stage47_continuous_agent import (
    MIN_FREE_DISK_BYTES,
    UNKNOWN,
    _canonical_sha256,
    isolated_stage47_dir,
)
from app.services.stage47_supervisor import MAX_RESTARTS
from app.services.stage47_worker import pid_alive

STAGE47C_AUTHORIZATION = "CONFIRM_STAGE47C_HELIUS_SUPERVISED_PILOT"
RETIRED_STAGE47C_AUTHORIZATION = "CONFIRM_STAGE47C_TWO_HOUR_RELIABILITY_PILOT"
CAMPAIGN_ID = "stage47c-two-hour-reliability-pilot"
HELIUS_RPC_ORIGIN = "https://mainnet.helius-rpc.com"
HELIUS_KEY_ENV = "HELIUS_API_KEY"
COINDESK_APPROVED_URL = "https://www.coindesk.com/arc/outboundfeeds/rss/"
DURATION_SECONDS = 7200
GECKO_MAX = 24
RPC_MAX = 16
NEWS_MAX = 24
SOCIAL_MAX = 0
CRASH_EXCEPTION = "ValueError: dictionary update sequence element #0 has length 1; 2 is required"
FAILED_PID = 53384
EXPECTED_START = "2026-11-27T21:40:37.570368+00:00"
EXPECTED_EXPIRES = "2026-11-28T21:40:37.570368+00:00"
EXPECTED_HEARTBEAT = "2026-11-27T22:40:39.940764+00:00"
PROPOSED_FEED_CORRECTIONS = (
    {
        "source": "CoinDesk",
        "approved_url": COINDESK_APPROVED_URL,
        "documentation_url": "https://www.coindesk.com/coindesk-news/2021/09/17/coindesk-rss",
        "documented_url": COINDESK_APPROVED_URL,
        "observed_status": 308,
        "observed_redirect": "/arc/outboundfeeds/rss",
        "approved_endpoint_changed": False,
        "reason": "CoinDesk's own RSS notice publishes the trailing-slash URL. The stored HTTP 308 is a redirect from that documented URL, not a replacement.",
    },
)


def helius_api_key() -> str | None:
    """Read the free-plan key from the environment. Callers must not log the result."""

    value = os.environ.get(HELIUS_KEY_ENV, "").strip()
    return value or None


def helius_rpc_url() -> str:
    """Build the request URL. The manifest stores only the origin."""

    key = helius_api_key()
    if not key:
        raise RuntimeError("HELIUS_API_KEY_MISSING")
    return f"{HELIUS_RPC_ORIGIN}/?api-key={key}"


def redact_endpoint(url: str) -> str:
    """Remove an API key from a URL before it can reach a log, manifest, or response."""

    parts = urlsplit(url)
    query = "&".join(item for item in parts.query.split("&") if item and not item.startswith("api-key="))
    redacted = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
    key = helius_api_key()
    if key and key in redacted:
        redacted = redacted.replace(key, "[REDACTED]")
    return redacted or HELIUS_RPC_ORIGIN


def helius_provider_contract() -> dict[str, Any]:
    """Facts checked against Helius billing and RPC docs. No key and no live request."""

    return {
        "provider": "helius",
        "plan": "free",
        "endpoint": HELIUS_RPC_ORIGIN,
        "api_key_env": HELIUS_KEY_ENV,
        "api_key_in_manifest": False,
        "methods": ["getAccountInfo", "getTokenLargestAccounts"],
        "credits_per_call": {"getAccountInfo": 1, "getTokenLargestAccounts": 1},
        "free_plan_monthly_credits": 1_000_000,
        "free_plan_requests_per_second": 10,
        "free_plan_price_usd_per_month": 0,
        "method_specific_limits": "Published extra per-method caps cover getProgramAccounts and sendTransaction. These two methods use the free-plan rate of 10 requests per second and cost 1 credit each.",
        "get_token_largest_accounts_limit": 20,
        "token_2022": "Token-2022 is documented for getTokenAccountsByOwner and getTokenAccountsByOwnerV2 through program TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb. The getTokenLargestAccounts guide describes an SPL mint and does not state Token-2022 coverage.",
        "pilot_calls": RPC_MAX,
        "pilot_credits": RPC_MAX,
        "beneficial_ownership": "UNKNOWN",
    }


def schedule_feasibility() -> dict[str, Any]:
    """A +3600 follow-up fits only when its due time is inside the two-hour window."""

    duration = DURATION_SECONDS
    followup = 3600
    cooldown_seconds = 300
    slots = list(range(0, duration, 900))
    eligible = [slot for slot in slots if slot + followup < duration]
    eligible_after_cooldown = [slot for slot in eligible if slot + followup + cooldown_seconds < duration]
    return {
        "duration_seconds": duration,
        "discovery_interval_seconds": 900,
        "observation_offsets_seconds": [300, 900, 3600],
        "discovery_slots_seconds": slots,
        "followup_3600_eligible_admission_seconds": eligible,
        "still_eligible_after_300_second_cooldown": eligible_after_cooldown,
        "requests_are_batched": True,
        "provider_spacing_seconds": 10,
        "sufficient_for_eligible_hour_followups": bool(eligible) and 0 in eligible and all(
            slot + followup + cooldown_seconds < duration for slot in eligible
        ),
    }


def isolated_stage47c_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage47c_offline"


def campaign_manifest_47c() -> dict[str, Any]:
    payload = {
        "stage": "47C",
        "campaign_id": CAMPAIGN_ID,
        "mode": "PAPER_ONLY",
        "executed": False,
        "activated": False,
        "duration_seconds": DURATION_SECONDS,
        "discovery_interval_seconds": 900,
        "observation_offsets_seconds": [300, 900, 3600],
        "gecko_requests_are_batched": True,
        "provider_spacing_seconds": 10,
        "rpc_spacing_seconds": 10,
        "endpoints": {
            "gecko_new_pools": "https://api.geckoterminal.com/api/v2/networks/solana/new_pools?include=base_token,quote_token,dex&page=1",
            "gecko_multi": "https://api.geckoterminal.com/api/v2/networks/solana/pools/multi/{addresses}",
            "solana_rpc": HELIUS_RPC_ORIGIN,
            "solana_methods": ["getAccountInfo", "getTokenLargestAccounts"],
            "rss": [item["url"] for item in DEFAULT_RSS_FEEDS],
        },
        "helius": helius_provider_contract(),
        "schedule_feasibility": schedule_feasibility(),
        "proposed_feed_corrections": list(PROPOSED_FEED_CORRECTIONS),
        "budgets": {"gecko": GECKO_MAX, "solana_rpc": RPC_MAX, "news_rss": NEWS_MAX, "social": SOCIAL_MAX, "combined": GECKO_MAX + RPC_MAX + NEWS_MAX},
        "min_free_disk_bytes": MIN_FREE_DISK_BYTES,
        "low_disk_action": "STOP_NEW_REQUESTS_PRESERVE_LEDGER",
        "evidence_auto_delete": False,
        "supervision_enabled": True,
        "max_restarts": MAX_RESTARTS,
        "orders_enabled": False,
        "known_cost": UNKNOWN,
        "authorization_phrase_in_manifest": False,
    }
    payload["manifest_sha256"] = _canonical_sha256(payload)
    return payload


def _campaign_row(root: Path) -> dict[str, Any] | None:
    """Read an existing campaign without creating the database."""

    db_path = root / "stage47.db"
    if not db_path.is_file():
        return None
    connection = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        present = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'campaign'").fetchone()
        if present is None:
            return None
        row = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
    finally:
        connection.close()
    return dict(row) if row else None


def _lock_pid(root: Path) -> int | None:
    db_path = root / "stage47.db"
    if not db_path.is_file():
        return None
    connection = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        present = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'worker_lock'").fetchone()
        if present is None:
            return None
        row = connection.execute("SELECT owner_pid FROM worker_lock WHERE id = 1").fetchone()
    finally:
        connection.close()
    if row is None or row[0] is None:
        return None
    return int(row[0])


def stage47c_blockers(
    root: Path,
    *,
    confirmation: str | None = None,
    operator_action: bool | None = None,
    manifest_sha: str | None = None,
    allow_network: bool = False,
    resume: bool = False,
    require_key: bool = False,
) -> list[str]:
    """Return gate failures. This reads the campaign directory and does not write it."""

    target = root.resolve()
    if target == isolated_stage47_dir().resolve():
        return ["EXISTING_CAMPAIGN_SUPERVISION_DISABLED"]
    if confirmation is not None and (confirmation == RETIRED_STAGE47C_AUTHORIZATION or confirmation != STAGE47C_AUTHORIZATION):
        return ["CONFIRMATION_PHRASE_MISMATCH"]
    if operator_action is not None and operator_action is not True:
        return ["OPERATOR_ACTION_REQUIRED"]
    manifest = campaign_manifest_47c()
    expected = manifest["manifest_sha256"]
    if manifest_sha is not None and manifest_sha != expected:
        return ["MANIFEST_MISMATCH"]
    if manifest["campaign_id"] != CAMPAIGN_ID or manifest["mode"] != "PAPER_ONLY" or manifest["orders_enabled"] is not False:
        return ["CAMPAIGN_IDENTITY_MISMATCH"]
    if manifest["duration_seconds"] != DURATION_SECONDS or manifest["supervision_enabled"] is not True or manifest["max_restarts"] != MAX_RESTARTS:
        return ["SUPERVISION_NOT_CONFIGURED"]
    expected_budgets = {"gecko": GECKO_MAX, "solana_rpc": RPC_MAX, "news_rss": NEWS_MAX, "social": SOCIAL_MAX, "combined": GECKO_MAX + RPC_MAX + NEWS_MAX}
    if manifest["budgets"] != expected_budgets:
        return ["CAMPAIGN_IDENTITY_MISMATCH"]
    encoded = json.dumps(manifest)
    key = helius_api_key()
    if key and key in encoded:
        return ["SECRET_IN_MANIFEST"]
    stored_path = target / "campaign_manifest.json"
    if not stored_path.is_file():
        return ["MANIFEST_MISMATCH"]
    stored = json.loads(stored_path.read_text(encoding="utf-8"))
    if stored.get("campaign_id") != CAMPAIGN_ID:
        return ["CAMPAIGN_IDENTITY_MISMATCH"]
    if stored.get("manifest_sha256") != expected or _canonical_sha256(stored) != expected:
        return ["MANIFEST_MISMATCH"]
    if stored.get("mode") != "PAPER_ONLY" or stored.get("orders_enabled") is not False:
        return ["PAPER_ONLY_REQUIRED"]
    ledger_path = target / "request_ledger.json"
    if not ledger_path.is_file():
        return ["LEDGER_NOT_PREPARED"]
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    if ledger.get("campaign_id") not in {None, CAMPAIGN_ID}:
        return ["CAMPAIGN_IDENTITY_MISMATCH"]
    if not resume:
        unused = (
            ledger.get("status") == "UNUSED"
            and ledger.get("dispatched") is False
            and int(ledger.get("attempt_count") or 0) == 0
            and ledger.get("live_http") is False
            and ledger.get("orders_enabled") is False
        )
        if not unused or stage47_contract.authoritative_attempt_count(target) > 0:
            return ["LEDGER_ALREADY_USED"]
    if stage47_contract.free_disk_bytes(target) < stage47_contract.min_free_disk_bytes():
        return ["LOW_DISK_SPACE"]
    if (allow_network or require_key) and not key:
        return ["HELIUS_API_KEY_MISSING"]
    row = _campaign_row(target)
    if resume and row is not None:
        started = datetime.fromisoformat(str(row["started_at"]))
        expires = datetime.fromisoformat(str(row["expires_at"]))
        if row.get("campaign_id") != CAMPAIGN_ID or row.get("manifest_sha") != expected:
            return ["CAMPAIGN_IDENTITY_MISMATCH"]
        if int((expires - started).total_seconds()) != DURATION_SECONDS:
            return ["DEADLINE_CHANGED"]
    return []


def dispatch_stage47c_campaign(
    confirmation: str,
    *,
    operator_action: bool = False,
    manifest_sha: str | None = None,
    allow_network: bool = False,
    root: Path | None = None,
) -> dict[str, Any]:
    """Authorize the replacement pilot. A passing gate sends no provider request."""

    target = root or isolated_stage47c_dir()
    blockers = stage47c_blockers(
        target,
        confirmation=confirmation,
        operator_action=operator_action,
        manifest_sha=manifest_sha,
        allow_network=allow_network,
    )
    if blockers:
        raise RuntimeError(blockers[0])
    manifest = campaign_manifest_47c()
    return {
        "authorized": bool(allow_network),
        "live_http": False,
        "live_http_permitted": bool(allow_network),
        "dispatch": "PERMIT_WITHOUT_REQUEST" if allow_network else "GATE_ONLY",
        "requests_sent": 0,
        "campaign_id": CAMPAIGN_ID,
        "manifest_sha256": manifest["manifest_sha256"],
        "orders_enabled": False,
        "supervision_enabled": True,
        "max_restarts": MAX_RESTARTS,
        "duration_seconds": DURATION_SECONDS,
        "key_present": helius_api_key() is not None,
    }


def preflight_stage47c(root: Path | None = None) -> dict[str, Any]:
    """Report readiness. This does not authorize, arm, or send a request."""

    target = root or isolated_stage47c_dir()
    manifest = campaign_manifest_47c()
    free = stage47_contract.free_disk_bytes(target if target.exists() else target.parent)
    floor = stage47_contract.min_free_disk_bytes()
    lock = _lock_pid(target)
    running = bool(lock and pid_alive(lock))
    blockers = stage47c_blockers(target, require_key=True)
    if running:
        blockers.append("WORKER_ALREADY_RUNNING")
    return {
        "readiness": "BLOCKED" if blockers else "READY",
        "blockers": blockers,
        "campaign_id": CAMPAIGN_ID,
        "manifest_sha256": manifest["manifest_sha256"],
        "duration_seconds": DURATION_SECONDS,
        "budgets": manifest["budgets"],
        "supervision_enabled": manifest["supervision_enabled"],
        "max_restarts": manifest["max_restarts"],
        "mode": manifest["mode"],
        "orders_enabled": False,
        "free_bytes": free,
        "floor_bytes": floor,
        "headroom_bytes": free - floor,
        "key_present": helius_api_key() is not None,
        "worker_running": running,
        "requests_sent": 0,
        "activated": False,
    }


def prepare_stage47c_pilot(root: Path | None = None) -> dict[str, Any]:
    """Write an unused manifest and ledger. This does not arm a worker."""

    target = root or isolated_stage47c_dir()
    target.mkdir(parents=True, exist_ok=True)
    manifest = campaign_manifest_47c()
    ledger = {
        "campaign_id": CAMPAIGN_ID,
        "status": "UNUSED",
        "dispatched": False,
        "attempt_count": 0,
        "live_http": False,
        "orders_enabled": False,
    }
    (target / "campaign_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (target / "request_ledger.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    return {"prepared": True, "activated": False, "manifest_sha256": manifest["manifest_sha256"], "live_http": False}


def gecko_attempt_findings(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Explain stored Gecko attempts. A shared multi-pool request is one row, not one row per pool."""

    monitors = [row for row in rows if str(row.get("call_id") or "").startswith("monitor-") and "batch-" not in str(row.get("call_id"))]
    gaps = []
    stamps = []
    for row in rows:
        raw = row.get("reserved_at")
        if not raw:
            continue
        stamps.append(datetime.fromisoformat(str(raw)))
    stamps.sort()
    for earlier, later in zip(stamps, stamps[1:]):
        gaps.append((later - earlier).total_seconds())
    close = [gap for gap in gaps if gap < 10]
    return {
        "attempts": len(rows),
        "individual_monitor_requests": len(monitors),
        "batched_requests": sum(1 for row in rows if "batch-" in str(row.get("call_id"))),
        "gaps_under_10_seconds": len(close),
        "minimum_gap_seconds": min(gaps) if gaps else None,
        "batched": len(monitors) == 0 and any("batch-" in str(row.get("call_id")) for row in rows),
        "finding": "INDIVIDUAL_POOL_REQUESTS" if len(monitors) > 1 else "BATCHED_OR_SINGLE",
    }


def record_operational_failure(root: Path | None = None) -> dict[str, Any]:
    """Mark the dead Stage 47B worker failed without changing its deadline, heartbeat, or ledger rows."""

    target = root or isolated_stage47_dir()
    if pid_alive(FAILED_PID):
        raise RuntimeError("WORKER_STILL_ALIVE")
    db_path = target / "stage47.db"
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        campaign = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
        if campaign is None:
            raise RuntimeError("NO_CAMPAIGN")
        if campaign["stop_reason"] == "OPERATIONAL_FAILURE" and campaign["worker_state"] == "FAILED":
            return {"recorded": True, "already_recorded": True, "expires_at": campaign["expires_at"], "ledger_reset": False}
        if campaign["started_at"] != EXPECTED_START or campaign["expires_at"] != EXPECTED_EXPIRES or campaign["last_heartbeat"] != EXPECTED_HEARTBEAT:
            raise RuntimeError("CAMPAIGN_IDENTITY_MISMATCH")
        ledger_rows = connection.execute("SELECT call_id, provider, status FROM ledger_calls ORDER BY call_id").fetchall()
        if len(ledger_rows) != 25:
            raise RuntimeError("LEDGER_COUNT_MISMATCH")
        jobs = {row["status"]: row["c"] for row in connection.execute("SELECT status, COUNT(*) AS c FROM scheduled_jobs GROUP BY status")}
        if jobs.get("COMPLETED") != 17 or jobs.get("MISSED") != 3 or jobs.get("FAILED") != 6 or jobs.get("SCHEDULED") != 5:
            raise RuntimeError("JOB_COUNT_MISMATCH")
        connection.execute(
            "UPDATE campaign SET worker_state = 'FAILED', stop_reason = 'OPERATIONAL_FAILURE' WHERE id = 1 AND worker_state = 'RUNNING'"
        )
        connection.execute("UPDATE agent_state SET state = 'FAILED' WHERE id = 1 AND state = 'RUNNING'")
        connection.execute(
            "INSERT INTO worker_events(level, message, recorded_at) VALUES ('ERROR', ?, ?)",
            (
                "operational failure recorded after process 53384 exited during RSS parsing; shutdown was not graceful",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        after = connection.execute("SELECT started_at, expires_at, last_heartbeat, worker_state, stop_reason FROM campaign WHERE id = 1").fetchone()
        if after["started_at"] != EXPECTED_START or after["expires_at"] != EXPECTED_EXPIRES or after["last_heartbeat"] != EXPECTED_HEARTBEAT:
            connection.rollback()
            raise RuntimeError("PRESERVATION_FAILED")
        if connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0] != 25:
            connection.rollback()
            raise RuntimeError("LEDGER_CHANGED")
        connection.commit()
    finally:
        connection.close()
    record = {
        "campaign_id": "stage47b-operational-worker",
        "operational_result": "FAILED",
        "graceful_shutdown": False,
        "worker_pid": FAILED_PID,
        "process_alive": False,
        "started_at": EXPECTED_START,
        "expires_at": EXPECTED_EXPIRES,
        "last_heartbeat": EXPECTED_HEARTBEAT,
        "completed_jobs": 17,
        "missed_jobs": 3,
        "failed_jobs": 6,
        "unfinished_followups": 5,
        "distinct_discovered_pools": 60,
        "provider_attempts": 25,
        "gecko_attempts": 13,
        "rpc_attempts": 10,
        "rss_attempts": 2,
        "news_articles": 0,
        "orders": 0,
        "ledger_reset": False,
        "crash_exception": CRASH_EXCEPTION,
        "crash_path": "ResearchWorker._news treated a non-list RSS body as article dictionaries",
    }
    (target / "operational_failure.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return {"recorded": True, "already_recorded": False, "expires_at": EXPECTED_EXPIRES, "ledger_reset": False}
