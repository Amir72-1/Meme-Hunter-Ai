"""Stage 47C authorization and supervised launcher. Importing this module starts nothing."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.stage47_supervisor import MAX_RESTARTS, supervise_once
from app.services.stage47_worker import MockTransport, pid_alive
from app.services.stage47c_reliability import (
    STAGE47C_AUTHORIZATION,
    _campaign_row,
    _lock_pid,
    campaign_manifest_47c,
    dispatch_stage47c_campaign,
    isolated_stage47_dir,
    isolated_stage47c_dir,
    preflight_stage47c,
    redact_endpoint,
    stage47c_blockers,
)
from app.services.stage47c_worker import Stage47CWorker


def campaign_root() -> Path:
    """The replacement directory, unless a test explicitly opts into a temporary root."""

    if os.environ.get("STAGE47C_ALLOW_TEST_ROOT") == "1" and os.environ.get("STAGE47C_ROOT"):
        root = Path(os.environ["STAGE47C_ROOT"]).resolve()
    else:
        root = isolated_stage47c_dir().resolve()
    if root == isolated_stage47_dir().resolve():
        raise RuntimeError("EXISTING_CAMPAIGN_SUPERVISION_DISABLED")
    return root


def worker_argv(confirm: str, *, execute_live: bool, mock: bool) -> list[str]:
    """Build the child command. The Helius key stays in the environment, never in argv."""

    command = [sys.executable, "-m", "tools.stage47c_worker", "run", "--confirm", confirm]
    if execute_live:
        command.append("--execute-live")
    if mock:
        command.append("--mock")
    return command


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    env.pop("MHA_AUDIT_READONLY", None)
    env.pop("DATABASE_URL", None)
    return env


def _mock_handler(provider: str, url: str, rpc_method: str | None) -> dict[str, Any]:
    if os.environ.get("STAGE47C_MOCK_STATUS") == "429":
        return {"status": 429, "retry_after": 30, "body": {"data": []}}
    return {"status": 200, "body": {"data": [], "included": []}}


def _transport(mock: bool, execute_live: bool, confirm: str, root: Path) -> MockTransport:
    if mock:
        return MockTransport(_mock_handler)
    if not execute_live:
        raise RuntimeError("LIVE_NETWORK_DISABLED")
    row = _campaign_row(root)
    resume = bool(row and row.get("expires_at"))
    if resume:
        blockers = stage47c_blockers(root, confirmation=confirm, operator_action=True, resume=True, allow_network=True)
        if blockers:
            raise RuntimeError(blockers[0])
        permit = {"authorized": True, "live_http_permitted": True, "requests_sent": 0, "orders_enabled": False}
    else:
        permit = dispatch_stage47c_campaign(confirm, operator_action=True, allow_network=True, root=root, manifest_sha=campaign_manifest_47c()["manifest_sha256"])
    from app.services.stage47_worker import LiveTransport

    return LiveTransport(permit, execute_live=True)


def _spawn_worker(confirm: str, *, execute_live: bool, mock: bool, wait: bool = False) -> int:
    root = campaign_root()
    log = root / "worker.log"
    flags = 0
    if wait is False and sys.platform == "win32" and os.environ.get("STAGE47C_MOCK_RESUME_ONLY") != "1":
        flags = 0x00000008 | 0x00000200
    with log.open("a", encoding="utf-8") as handle:
        process = subprocess.Popen(
            worker_argv(confirm, execute_live=execute_live, mock=mock),
            cwd=str(Path(__file__).resolve().parents[1]),
            env=_child_env(),
            stdout=handle,
            stderr=handle,
            creationflags=flags,
        )
    if wait or os.environ.get("STAGE47C_MOCK_RESUME_ONLY") == "1":
        process.wait(timeout=60)
    return int(process.pid)


def _worker_alive(root: Path) -> bool:
    pid = _lock_pid(root)
    return bool(pid and pid_alive(pid))


def _terminal(root: Path) -> bool:
    row = _campaign_row(root)
    if row is None:
        return False
    reason = str(row.get("stop_reason") or "")
    state = str(row.get("worker_state") or "")
    return state in {"EMERGENCY_STOP", "EXPIRED", "FAILED"} or reason in {"graceful", "emergency_stop", "LOW_DISK_SPACE", "OPERATIONAL_FAILURE", "EXPIRED"}


def _supervise(confirm: str, *, execute_live: bool, mock: bool, once: bool) -> int:
    root = campaign_root()
    row = _campaign_row(root)
    blockers = stage47c_blockers(
        root,
        confirmation=confirm,
        operator_action=True,
        resume=bool(row and row.get("expires_at")),
        require_key=True,
        manifest_sha=campaign_manifest_47c()["manifest_sha256"],
    )
    if blockers:
        raise RuntimeError(blockers[0])

    def launch() -> None:
        _spawn_worker(confirm, execute_live=execute_live, mock=mock)

    decision = supervise_once(root, now=datetime.now(timezone.utc), launch=launch, process_alive=pid_alive, max_restarts=MAX_RESTARTS)
    if decision.get("action") in {"NONE", "NO_CAMPAIGN"} and not _worker_alive(root) and not _terminal(root):
        launch()
        decision = {**decision, "initial_start": True, "restarted": False}
    while not once and not _terminal(root) and int(decision.get("restart_count") or 0) < MAX_RESTARTS:
        time.sleep(2)
        decision = supervise_once(root, now=datetime.now(timezone.utc), launch=launch, process_alive=pid_alive, max_restarts=MAX_RESTARTS)
        if decision.get("action") in {"DO_NOT_RESTART", "REFUSED"}:
            break
    print(json.dumps(decision, default=str))
    return 0


def _require_mode(mock: bool, execute_live: bool) -> None:
    if mock and execute_live:
        raise RuntimeError("LIVE_NETWORK_DISABLED")
    if not mock and not execute_live:
        raise RuntimeError("LIVE_NETWORK_DISABLED")


def _print_status(root: Path) -> dict[str, Any]:
    if not (root / "stage47.db").is_file():
        return {
            "worker_state": "STOPPED",
            "authorization_state": "NOT_AUTHORIZED",
            "campaign_id": None,
            "orders_enabled": False,
            "live_http": False,
            "requests_sent": 0,
            "mode": "PAPER_ONLY",
        }
    worker = Stage47CWorker(root, MockTransport(lambda *_args, **_kwargs: {"status": 200, "body": {}}), mock=False)
    status = worker.status(datetime.now(timezone.utc))
    status["mode"] = "PAPER_ONLY"
    status["provider_attempts"] = sum(int(value) for value in status.get("budgets_used", {}).values())
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 47C paper research launcher")
    parser.add_argument("command", choices=["preflight", "authorize", "run", "status", "logs", "stop", "emergency-stop", "supervise"])
    parser.add_argument("--confirm", default="")
    parser.add_argument("--execute-live", action="store_true")
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--detach", action="store_true")
    parser.add_argument("--supervise", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    root = campaign_root()
    if args.command == "preflight":
        report = preflight_stage47c(root)
        print(json.dumps(report, default=str))
        return 0 if report["readiness"] == "READY" else 2
    if args.command == "logs":
        text = ""
        for name in ("worker.log", "supervisor.log"):
            path = root / name
            if path.is_file():
                text += path.read_text(encoding="utf-8")
        print(redact_endpoint(text) if text else json.dumps({"log": None, "requests_sent": 0}))
        return 0
    if args.command == "status":
        print(json.dumps(_print_status(root), default=str))
        return 0
    if args.command in {"stop", "emergency-stop"}:
        if not (root / "stage47.db").is_file():
            print(json.dumps({"error": "NOT_AUTHORIZED", "orders_enabled": False, "requests_sent": 0}))
            return 2
        worker = Stage47CWorker(root, MockTransport(lambda *_args, **_kwargs: {"status": 200, "body": {}}), mock=False)
        worker.request_stop(datetime.now(timezone.utc), emergency=args.command == "emergency-stop")
        print(json.dumps(worker.status(datetime.now(timezone.utc)), default=str))
        return 0
    if args.confirm != STAGE47C_AUTHORIZATION:
        raise RuntimeError("CONFIRMATION_PHRASE_MISMATCH")
    if args.command == "authorize":
        row = _campaign_row(root)
        if row and row.get("expires_at"):
            blockers = stage47c_blockers(root, confirmation=args.confirm, operator_action=True, resume=True, require_key=True, manifest_sha=campaign_manifest_47c()["manifest_sha256"])
            if blockers:
                raise RuntimeError(blockers[0])
            print(json.dumps({"authorized": True, "resumed": True, "expires_at": row["expires_at"], "live_http": False, "requests_sent": 0, "orders_enabled": False}))
            return 0
        dispatch_stage47c_campaign(args.confirm, operator_action=True, allow_network=False, root=root, manifest_sha=campaign_manifest_47c()["manifest_sha256"])
        blockers = stage47c_blockers(root, confirmation=args.confirm, operator_action=True, require_key=True, manifest_sha=campaign_manifest_47c()["manifest_sha256"])
        if blockers:
            raise RuntimeError(blockers[0])
        worker = Stage47CWorker(root, MockTransport(_mock_handler), mock=True)
        armed = worker.arm(args.confirm, operator_action=True, manifest_sha=campaign_manifest_47c()["manifest_sha256"], clock=datetime.now(timezone.utc))
        print(json.dumps({"authorized": True, "expires_at": armed.get("expires_at"), "campaign_id": armed.get("campaign_id"), "live_http": False, "requests_sent": 0, "orders_enabled": False}))
        return 0
    _require_mode(args.mock, args.execute_live)
    if args.command == "supervise":
        return _supervise(args.confirm, execute_live=args.execute_live, mock=args.mock, once=args.once)
    row = _campaign_row(root)
    blockers = stage47c_blockers(
        root,
        confirmation=args.confirm,
        operator_action=True,
        resume=bool(row and row.get("expires_at")),
        require_key=True,
        allow_network=args.execute_live,
        manifest_sha=campaign_manifest_47c()["manifest_sha256"],
    )
    if blockers:
        raise RuntimeError(blockers[0])
    if row and (row.get("worker_state") == "EMERGENCY_STOP" or row.get("stop_reason") == "emergency_stop"):
        raise RuntimeError("EMERGENCY_STOP")
    if row and row.get("stop_reason") in {"LOW_DISK_SPACE", "OPERATIONAL_FAILURE"}:
        raise RuntimeError(str(row["stop_reason"]))
    if _worker_alive(root):
        raise RuntimeError("WORKER_LOCK_HELD")
    if args.detach:
        flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0
        command = [sys.executable, "-m", "tools.stage47c_worker", "supervise", "--confirm", args.confirm]
        if args.execute_live:
            command.append("--execute-live")
        if args.mock:
            command.append("--mock")
        log = root / "supervisor.log"
        with log.open("a", encoding="utf-8") as handle:
            subprocess.Popen(command, cwd=str(Path(__file__).resolve().parents[1]), env=_child_env(), stdout=handle, stderr=handle, creationflags=flags)
        print(json.dumps({"detached": True, "supervised": True, "log": str(root / "worker.log"), "requests_sent": 0, "orders_enabled": False}))
        return 0
    transport = _transport(args.mock, args.execute_live, args.confirm, root)
    worker = Stage47CWorker(root, transport, mock=args.mock, live_execution=args.execute_live)
    worker.serve(
        clock=lambda: datetime.now(timezone.utc),
        sleeper=lambda seconds: time.sleep(min(seconds, 1 if args.mock else 30)),
        confirmation=args.confirm,
        operator_action=True,
        manifest_sha=campaign_manifest_47c()["manifest_sha256"],
    )
    print(json.dumps({"finished": True, "requests_sent": 0, "orders_enabled": False, "live_http": False}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc), "requests_sent": 0, "orders_enabled": False}))
        raise SystemExit(2) from None
