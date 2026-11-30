"""Stage 47D validation launcher. Importing this module sends nothing."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.stage47_worker import LiveTransport, MockTransport
from app.services.stage47c_reliability import isolated_stage47_dir, isolated_stage47c_dir
from app.services.stage47d_validation import CAMPAIGN_ID, campaign_manifest_47d, isolated_stage47d_dir, preflight_stage47d
from app.services.stage47d_worker import Stage47DWorker


def campaign_root() -> Path:
    if os.environ.get("STAGE47D_ALLOW_TEST_ROOT") == "1" and os.environ.get("STAGE47D_ROOT"):
        root = Path(os.environ["STAGE47D_ROOT"]).resolve()
    else:
        root = isolated_stage47d_dir().resolve()
    if root in {isolated_stage47_dir().resolve(), isolated_stage47c_dir().resolve()}:
        raise RuntimeError("EXISTING_CAMPAIGN_PROTECTED")
    return root


def worker_argv(confirm: str, *, execute_live: bool) -> list[str]:
    """The Helius key stays in the environment and is never placed on the command line."""

    command = [sys.executable, "-m", "tools.stage47d_worker", "run", "--confirm", confirm]
    if execute_live:
        command.append("--execute-live")
    return command


def _print(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 47D paper provider validation")
    parser.add_argument("command", choices=["preflight", "authorize", "run", "status"])
    parser.add_argument("--confirm", default="")
    parser.add_argument("--execute-live", action="store_true")
    args = parser.parse_args(argv)
    root = campaign_root()
    if args.command == "preflight":
        report = preflight_stage47d(root)
        _print(report)
        return 0 if report["readiness"] == "READY" else 2
    if args.command == "status":
        if not (root / "stage47.db").is_file():
            _print({"worker_state": "STOPPED", "authorization_state": "NOT_AUTHORIZED", "live_http": False, "requests_sent": 0, "orders_enabled": False})
            return 0
        worker = Stage47DWorker(root, MockTransport(lambda *_args, **_kwargs: {"status": 200, "body": {}}), mock=True)
        status = worker.status(datetime.now(timezone.utc))
        status["orders_enabled"] = False
        _print(status)
        return 0
    if args.command == "authorize":
        worker = Stage47DWorker(root, MockTransport(lambda *_args, **_kwargs: {"status": 200, "body": {}}), mock=False)
        armed = worker.arm(args.confirm, operator_action=True, manifest_sha=campaign_manifest_47d()["manifest_sha256"], clock=datetime.now(timezone.utc))
        _print({"authorized": True, "activated": False, "requests_sent": 0, "orders_enabled": False, "expires_at": armed.get("expires_at"), "campaign_id": CAMPAIGN_ID})
        return 0
    if not args.execute_live:
        raise RuntimeError("LIVE_NETWORK_DISABLED")
    permit = {"authorized": True, "live_http_permitted": True, "requests_sent": 0, "orders_enabled": False}
    worker = Stage47DWorker(root, LiveTransport(permit, execute_live=True), mock=False, live_execution=True)
    status = worker.run_validation(
        clock=lambda: datetime.now(timezone.utc),
        sleeper=lambda seconds: __import__("time").sleep(seconds),
        confirmation=args.confirm,
        operator_action=True,
        manifest_sha=campaign_manifest_47d()["manifest_sha256"],
    )
    _print({"finished": True, "requests_sent": sum(int(value) for value in status.get("budgets_used", {}).values()), "orders_enabled": False, "worker_state": status.get("worker_state"), "stop_reason": status.get("stop_reason"), "execution_mode": status.get("execution_mode"), "live_http": status.get("live_http")})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc), "requests_sent": 0, "orders_enabled": False}))
        raise SystemExit(2) from exc
