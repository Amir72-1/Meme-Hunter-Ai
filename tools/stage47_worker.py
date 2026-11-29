"""Operator commands for the Stage 47B research worker. Importing this module starts nothing."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.services.stage47_continuous_agent import campaign_manifest, isolated_stage47_dir
from app.services.stage47_worker import LiveTransport, ResearchWorker


def _root() -> Path:
    return isolated_stage47_dir()


def _status() -> dict:
    root = _root()
    if not (root / "stage47.db").is_file():
        return {"worker_state": "STOPPED", "authorization_state": "NOT_AUTHORIZED", "live_http": False}
    worker = ResearchWorker(root, _refusing_transport())
    return worker.status(datetime.now(timezone.utc))


def _refusing_transport():
    from app.services.stage47_worker import MockTransport

    def refuse(*_args, **_kwargs):
        raise RuntimeError("LIVE_NETWORK_DISABLED")

    return MockTransport(lambda *_args, **_kwargs: refuse())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage 47B paper research worker")
    parser.add_argument("command", choices=["start", "run", "status", "stop", "emergency-stop", "pause", "supervise"])
    parser.add_argument("--confirm", default="")
    parser.add_argument("--execute-live", action="store_true")
    parser.add_argument("--detach", action="store_true")
    args = parser.parse_args(argv)
    root = _root()
    now = datetime.now(timezone.utc)
    if args.command == "supervise":
        from app.services.stage47_supervisor import refusal_for_live_campaign

        print(json.dumps(refusal_for_live_campaign(), default=str))
        return 2
    if args.command == "status":
        print(json.dumps(_status(), default=str))
        return 0
    if args.command in {"stop", "emergency-stop", "pause"}:
        worker = ResearchWorker(root, _refusing_transport())
        if args.command == "pause":
            worker.pause(now)
        else:
            worker.request_stop(now, emergency=args.command == "emergency-stop")
        print(json.dumps(worker.status(now), default=str))
        return 0
    if args.command == "start":
        if not args.confirm:
            raise SystemExit("OPERATOR_ACTION_REQUIRED")
        worker = ResearchWorker(root, _refusing_transport())
        armed = worker.arm(args.confirm, operator_action=True, manifest_sha=campaign_manifest()["manifest_sha256"], clock=now)
        print(json.dumps({"armed": True, "expires_at": armed.get("expires_at"), "live_http": False}, default=str))
        return 0
    if args.detach:
        log = root / "worker.log"
        flags = 0
        if sys.platform == "win32":
            flags = 0x00000008 | 0x00000200
        project = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(project)
        env.pop("MHA_AUDIT_READONLY", None)
        env.pop("DATABASE_URL", None)
        with log.open("a", encoding="utf-8") as handle:
            subprocess.Popen(
                [sys.executable, "-m", "tools.stage47_worker", "run", "--confirm", args.confirm, *(["--execute-live"] if args.execute_live else [])],
                cwd=str(project),
                env=env,
                stdout=handle,
                stderr=handle,
                creationflags=flags,
            )
        print(json.dumps({"detached": True, "log": str(log)}))
        return 0
    if not args.execute_live:
        raise SystemExit("LIVE_NETWORK_DISABLED")
    from app.services.stage47_continuous_agent import dispatch_stage47_campaign

    permit = dispatch_stage47_campaign(
        args.confirm,
        operator_action=True,
        manifest_sha=campaign_manifest()["manifest_sha256"],
        allow_network=True,
    )
    transport = LiveTransport(permit, execute_live=True)
    worker = ResearchWorker(root, transport)
    worker.serve(
        clock=lambda: datetime.now(timezone.utc),
        sleeper=lambda seconds: __import__("time").sleep(min(seconds, 30)),
        confirmation=args.confirm,
        operator_action=True,
        manifest_sha=campaign_manifest()["manifest_sha256"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
