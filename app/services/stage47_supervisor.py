"""Bounded supervisor for a Stage 47 research worker. It does not start the recorded Stage 47B campaign."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.services.stage47_continuous_agent import HEARTBEAT_STALE_SECONDS, isolated_stage47_dir

MAX_RESTARTS = 3
FORBIDDEN_REASONS = frozenset(
    {
        "EMERGENCY_STOP",
        "emergency_stop",
        "LOW_DISK_SPACE",
        "OPERATIONAL_FAILURE",
        "AUTHORIZATION",
        "MANIFEST_MISMATCH",
        "OPERATOR_ACTION_REQUIRED",
        "EXPIRED",
        "deadline",
        "deadline_reached_offline",
        "graceful",
    }
)


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def assess_worker(
    campaign: dict[str, Any] | None,
    lock_pid: int | None,
    *,
    now: datetime,
    process_alive: bool,
    restart_count: int,
    max_restarts: int = MAX_RESTARTS,
) -> dict[str, Any]:
    """Decide whether a dead worker may be restarted. This sends no provider request."""

    if campaign is None:
        return {"action": "NONE", "reason": "NO_CAMPAIGN", "restart": False}
    reason = str(campaign.get("stop_reason") or "")
    state = str(campaign.get("worker_state") or "STOPPED")
    expires = _parse(campaign.get("expires_at"))
    heartbeat = _parse(campaign.get("last_heartbeat"))
    age = None if heartbeat is None else (now - heartbeat).total_seconds()
    stale = heartbeat is None or (age is not None and age > HEARTBEAT_STALE_SECONDS)
    invalid_pid = lock_pid is None or lock_pid <= 0
    dead_running = state == "RUNNING" and not process_alive
    findings = []
    if dead_running:
        findings.append("DEAD_PROCESS_RUNNING_STATUS")
    if state == "RUNNING" and stale:
        findings.append("STALE_HEARTBEAT")
    if state == "RUNNING" and invalid_pid:
        findings.append("MISSING_PROCESS")
    if lock_pid is not None and lock_pid > 0 and not process_alive:
        findings.append("INVALID_PROCESS_IDENTITY")
    blocked = reason in FORBIDDEN_REASONS or state in {"EMERGENCY_STOP", "EXPIRED", "FAILED"}
    if expires is not None and now >= expires:
        blocked = True
        findings.append("EXPIRED")
    if blocked or reason in FORBIDDEN_REASONS:
        return {"action": "DO_NOT_RESTART", "reason": reason or state or "BLOCKED", "findings": findings, "restart": False}
    if not findings:
        return {"action": "NONE", "reason": "HEALTHY_OR_STOPPED", "findings": [], "restart": False}
    if process_alive:
        return {"action": "REPORT", "reason": "STALE_HEARTBEAT", "findings": findings, "restart": False}
    if restart_count >= max_restarts:
        return {"action": "DO_NOT_RESTART", "reason": "RESTART_LIMIT", "findings": findings, "restart": False}
    return {"action": "RESTART", "reason": findings[0], "findings": findings, "restart": True}


def _connect(root: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(root / "stage47.db")
    connection.row_factory = sqlite3.Row
    return connection


def supervise_once(
    root: Path,
    *,
    now: datetime,
    launch: Callable[[], None] | None = None,
    process_alive: Callable[[int], bool] | None = None,
    max_restarts: int = MAX_RESTARTS,
) -> dict[str, Any]:
    """Inspect one worker database and maybe call launch. The recorded Stage 47B directory is refused."""

    if root.resolve() == isolated_stage47_dir().resolve():
        return {"action": "REFUSED", "reason": "EXISTING_CAMPAIGN_SUPERVISION_DISABLED", "restarted": False, "restart_count": 0}
    if not (root / "stage47.db").is_file():
        return {"action": "NONE", "reason": "NO_CAMPAIGN", "restarted": False, "restart_count": 0}
    alive = process_alive or (lambda _pid: False)
    connection = _connect(root)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS supervisor_state (id INTEGER PRIMARY KEY CHECK (id = 1), restart_count INTEGER NOT NULL, updated_at TEXT)"
        )
        row = connection.execute("SELECT restart_count FROM supervisor_state WHERE id = 1").fetchone()
        if row is None:
            connection.execute("INSERT INTO supervisor_state(id, restart_count, updated_at) VALUES (1, 0, ?)", (now.isoformat(),))
            restart_count = 0
        else:
            restart_count = int(row["restart_count"])
        campaign_row = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'campaign'").fetchone()
        campaign = dict(connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()) if campaign_row else None
        lock_pid = None
        if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'worker_lock'").fetchone():
            lock = connection.execute("SELECT owner_pid FROM worker_lock WHERE id = 1").fetchone()
            lock_pid = int(lock["owner_pid"]) if lock else None
        expires_before = None if campaign is None else campaign.get("expires_at")
        ledger_before = 0
        if connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'ledger_calls'").fetchone():
            ledger_before = int(connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0])
        decision = assess_worker(
            campaign,
            lock_pid,
            now=now,
            process_alive=bool(lock_pid and alive(int(lock_pid))),
            restart_count=restart_count,
            max_restarts=max_restarts,
        )
        connection.commit()
    finally:
        connection.close()
    if decision["restart"] and launch is not None:
        launch()
        restart_count += 1
        follow = _connect(root)
        try:
            follow.execute("UPDATE supervisor_state SET restart_count = ?, updated_at = ? WHERE id = 1", (restart_count, now.isoformat()))
            follow.commit()
        finally:
            follow.close()
        decision = {**decision, "restarted": True}
    else:
        decision = {**decision, "restarted": False}
    expires_after = expires_before
    ledger_after = ledger_before
    check = _connect(root)
    try:
        if check.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'campaign'").fetchone():
            current = check.execute("SELECT expires_at FROM campaign WHERE id = 1").fetchone()
            expires_after = None if current is None else current["expires_at"]
        if check.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'ledger_calls'").fetchone():
            ledger_after = int(check.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0])
    finally:
        check.close()
    decision["restart_count"] = restart_count
    decision["expires_at"] = expires_after
    decision["ledger_calls"] = ledger_after
    decision["deadline_preserved"] = expires_before == expires_after
    decision["budget_rows_preserved"] = ledger_before == ledger_after
    return decision


def refusal_for_live_campaign() -> dict[str, Any]:
    """The installed worker command must not supervise the failed Stage 47B campaign."""

    now = datetime.now(timezone.utc)
    return supervise_once(isolated_stage47_dir(), now=now, launch=None)
