"""Stage 49B operator commands. The genuine campaign stays unlaunched."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    PROTECTED_DATABASES,
    authorize_stage49b,
    emergency_stop_stage49b,
    final_stage49b_manifest,
    logs_stage49b,
    preflight_stage49b,
    report_stage49b,
    status_stage49b,
    stop_stage49b,
)
from app.services.stage49a4_runner import default_database


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Stage 49B launcher. Genuine launch stays disabled.")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--authorize", action="store_true")
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--logs", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--emergency-stop", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--confirm-launch", action="store_true")
    parser.add_argument("--phrase", default="")
    parser.add_argument("--manifest-hash", default="")
    parser.add_argument("--database", default="")
    parser.add_argument("--ledger", default="")
    args = parser.parse_args(argv)
    try:
        if args.preflight:
            print(json.dumps(preflight_stage49b(), indent=2, default=str))
            return
        if args.authorize:
            if not args.ledger or not args.manifest_hash:
                raise SystemExit("PILOT_NOT_ACTIVATED")
            record = authorize_stage49b(args.phrase, Path(args.ledger), args.manifest_hash)
            print(json.dumps({"authorized": True, "launched": False, "ledger": record}, indent=2))
            return
        if args.launch:
            if not args.confirm_launch or args.phrase != AUTHORIZATION_PHRASE or not args.manifest_hash:
                raise SystemExit("PILOT_NOT_ACTIVATED")
            if args.manifest_hash != final_stage49b_manifest()["manifest_sha256"]:
                raise SystemExit("MANIFEST_HASH_MISMATCH")
            raise SystemExit("GENUINE_CAMPAIGN_NOT_ACTIVATED")
        path = Path(args.database) if args.database else default_database()
        if path.name in PROTECTED_DATABASES and (args.logs or args.stop or args.emergency_stop):
            raise SystemExit("GENUINE_CAMPAIGN_NOT_ACTIVATED")
        if args.logs:
            print(json.dumps(logs_stage49b(path), indent=2))
            return
        clock = datetime.now(timezone.utc)
        if args.stop:
            print(json.dumps(stop_stage49b(path, clock), indent=2, default=str))
            return
        if args.emergency_stop:
            print(json.dumps(emergency_stop_stage49b(path, clock), indent=2, default=str))
            return
        if args.report:
            print(json.dumps(report_stage49b(path), indent=2, default=str))
            return
        print(json.dumps(status_stage49b(path), indent=2, default=str))
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
