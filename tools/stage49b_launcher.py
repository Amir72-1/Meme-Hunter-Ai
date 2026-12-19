"""Stage 49B operator commands. Stage 49B.6 launch does not tick or send."""

from __future__ import annotations

import argparse
import json
import signal
from datetime import datetime, timezone
from pathlib import Path

from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    STAGE49B1_PHRASE,
    STAGE49B2_PHRASE,
    STAGE49B2H_PHRASE,
    STAGE49B3_PHRASE,
    STAGE49B4_PHRASE,
    STAGE49B6_CAMPAIGN_ID,
    STAGE49B6_PHRASE,
    STAGE49B7_CAMPAIGN_ID,
    STAGE49B7_PHRASE,
    authorization_ledger_path,
    authorize_stage49b,
    authorize_stage49b6,
    authorize_stage49b7,
    emergency_stop_stage49b,
    final_stage49b1_manifest,
    final_stage49b2_manifest,
    final_stage49b2h_manifest,
    final_stage49b3_manifest,
    final_stage49b4_manifest,
    final_stage49b6_manifest,
    final_stage49b7_manifest,
    final_stage49b_manifest,
    launch_operator_campaign,
    launch_stage49b6_prepared,
    launch_stage49b7_prepared,
    prepare_stage49b6,
    prepare_stage49b7,
    run_stage49b6_worker,
    run_stage49b7_worker,
    logs_stage49b,
    preflight_stage49b,
    report_stage49b,
    status_stage49b,
    stop_stage49b,
)
from app.services.stage49a4_runner import default_database


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Stage 49B launcher. Live trading stays disabled.",
        epilog=(
            "The Stage 49B.6 7200-second clock starts when launch commits, not at preparation. "
            "The paper worker reads HELIUS_API_KEY from the process environment when it builds an RPC request. "
            "It does not load .env and has no argument for the key. An unset variable fails closed."
        ),
    )
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--authorize", action="store_true")
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--run-worker", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--logs", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--emergency-stop", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--confirm-launch", action="store_true")
    parser.add_argument("--phrase", default="")
    parser.add_argument("--manifest-hash", default="")
    parser.add_argument("--campaign", default="")
    parser.add_argument("--database", default="")
    parser.add_argument("--ledger", default="")
    parser.add_argument("--deadline", default="")
    args = parser.parse_args(argv)
    try:
        if args.preflight:
            print(json.dumps(preflight_stage49b(args.manifest_hash or None, args.campaign or None), indent=2, default=str))
            return
        if args.prepare:
            if args.launch or args.authorize or not args.database or not args.manifest_hash:
                raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
            if args.phrase == STAGE49B7_PHRASE:
                if not args.ledger:
                    raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
                if args.manifest_hash != final_stage49b7_manifest()["manifest_sha256"]:
                    raise SystemExit("MANIFEST_HASH_MISMATCH")
                print(json.dumps(prepare_stage49b7(
                    phrase=args.phrase,
                    manifest_hash=args.manifest_hash,
                    database=Path(args.database),
                    ledger_path=Path(args.ledger),
                ), indent=2))
                return
            if args.phrase != STAGE49B6_PHRASE:
                raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
            if args.manifest_hash != final_stage49b6_manifest()["manifest_sha256"]:
                raise SystemExit("MANIFEST_HASH_MISMATCH")
            print(json.dumps(prepare_stage49b6(
                phrase=args.phrase,
                manifest_hash=args.manifest_hash,
                database=Path(args.database),
            ), indent=2))
            return
        if args.run_worker:
            if (
                args.launch
                or args.authorize
                or args.prepare
                or args.confirm_launch
                or args.preflight
                or args.status
                or args.logs
                or args.stop
                or args.emergency_stop
                or args.report
                or args.deadline
                or not args.manifest_hash
                or not args.database
                or not args.ledger
            ):
                raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
            if args.campaign == STAGE49B7_CAMPAIGN_ID:
                if args.phrase not in {"", STAGE49B7_PHRASE}:
                    raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
                if args.manifest_hash != final_stage49b7_manifest()["manifest_sha256"]:
                    raise SystemExit("MANIFEST_HASH_MISMATCH")
                worker = run_stage49b7_worker
                campaign_id = STAGE49B7_CAMPAIGN_ID
            elif args.campaign == STAGE49B6_CAMPAIGN_ID and args.phrase in {"", STAGE49B6_PHRASE}:
                if args.manifest_hash != final_stage49b6_manifest()["manifest_sha256"]:
                    raise SystemExit("MANIFEST_HASH_MISMATCH")
                worker = run_stage49b6_worker
                campaign_id = STAGE49B6_CAMPAIGN_ID
            else:
                raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
            stopping = {"requested": False}

            def request_shutdown(*_args: object) -> None:
                stopping["requested"] = True
                raise KeyboardInterrupt

            previous = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, request_shutdown)
            try:
                result = worker(
                    campaign_id=campaign_id,
                    manifest_hash=args.manifest_hash,
                    database=Path(args.database),
                    ledger_path=Path(args.ledger),
                    shutdown_requested=lambda: stopping["requested"],
                )
            finally:
                signal.signal(signal.SIGINT, previous)
            print(json.dumps(result, indent=2, default=str))
            return
        if args.authorize and args.phrase == STAGE49B7_PHRASE:
            if args.launch or args.prepare or args.deadline or not args.ledger or not args.manifest_hash or not args.database:
                raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
            if args.manifest_hash != final_stage49b7_manifest()["manifest_sha256"]:
                raise SystemExit("MANIFEST_HASH_MISMATCH")
            record = authorize_stage49b7(
                phrase=args.phrase,
                manifest_hash=args.manifest_hash,
                campaign_id=STAGE49B7_CAMPAIGN_ID,
                database=Path(args.database),
                ledger_path=Path(args.ledger),
            )
            print(json.dumps({"authorized": True, "launched": False, "worker_started": False, "ledger": record}, indent=2))
            return
        if args.launch and args.phrase == STAGE49B7_PHRASE:
            if not args.confirm_launch or args.authorize or args.prepare or not args.manifest_hash or not args.database or not args.ledger:
                raise SystemExit("LAUNCH_NOT_CONFIRMED")
            if args.manifest_hash != final_stage49b7_manifest()["manifest_sha256"]:
                raise SystemExit("MANIFEST_HASH_MISMATCH")
            print(json.dumps(launch_stage49b7_prepared(
                phrase=args.phrase,
                manifest_hash=args.manifest_hash,
                campaign_id=STAGE49B7_CAMPAIGN_ID,
                database=Path(args.database),
                ledger_path=Path(args.ledger),
                confirm_launch=True,
            ), indent=2))
            return
        if args.authorize and args.phrase == STAGE49B6_PHRASE:
            if args.launch or args.prepare or args.deadline or not args.ledger or not args.manifest_hash or not args.database:
                raise SystemExit("CAMPAIGN_IDENTITY_REJECTED")
            if args.manifest_hash != final_stage49b6_manifest()["manifest_sha256"]:
                raise SystemExit("MANIFEST_HASH_MISMATCH")
            record = authorize_stage49b6(
                phrase=args.phrase,
                manifest_hash=args.manifest_hash,
                campaign_id=STAGE49B6_CAMPAIGN_ID,
                database=Path(args.database),
                ledger_path=Path(args.ledger),
            )
            print(json.dumps({"authorized": True, "launched": False, "worker_started": False, "ledger": record}, indent=2))
            return
        if args.launch and args.phrase == STAGE49B6_PHRASE:
            if not args.confirm_launch or args.authorize or args.prepare or not args.manifest_hash or not args.database or not args.ledger:
                raise SystemExit("LAUNCH_NOT_CONFIRMED")
            if args.manifest_hash != final_stage49b6_manifest()["manifest_sha256"]:
                raise SystemExit("MANIFEST_HASH_MISMATCH")
            print(json.dumps(launch_stage49b6_prepared(
                phrase=args.phrase,
                manifest_hash=args.manifest_hash,
                campaign_id=STAGE49B6_CAMPAIGN_ID,
                database=Path(args.database),
                ledger_path=Path(args.ledger),
                confirm_launch=True,
            ), indent=2))
            return
        if args.authorize:
            if not args.ledger or not args.manifest_hash or not args.deadline or not args.database:
                raise SystemExit("PILOT_NOT_ACTIVATED")
            record = authorize_stage49b(
                args.phrase,
                Path(args.ledger),
                args.manifest_hash,
                deadline=args.deadline,
                database=Path(args.database),
            )
            print(json.dumps({"authorized": True, "launched": False, "ledger": record}, indent=2))
            return
        if args.launch:
            if not args.confirm_launch or args.phrase not in {AUTHORIZATION_PHRASE, STAGE49B1_PHRASE, STAGE49B2_PHRASE, STAGE49B2H_PHRASE, STAGE49B3_PHRASE, STAGE49B4_PHRASE} or not args.manifest_hash:
                raise SystemExit("LAUNCH_NOT_CONFIRMED")
            if args.phrase == STAGE49B4_PHRASE:
                expected = final_stage49b4_manifest()
            elif args.phrase == STAGE49B3_PHRASE:
                expected = final_stage49b3_manifest()
            elif args.phrase == STAGE49B2H_PHRASE:
                expected = final_stage49b2h_manifest()
            elif args.phrase == STAGE49B2_PHRASE:
                expected = final_stage49b2_manifest()
            elif args.phrase == STAGE49B1_PHRASE:
                expected = final_stage49b1_manifest()
            else:
                expected = final_stage49b_manifest()
            if args.manifest_hash != expected["manifest_sha256"]:
                raise SystemExit("MANIFEST_HASH_MISMATCH")
            database = Path(args.database) if args.database else default_database()
            ledger = Path(args.ledger) if args.ledger else authorization_ledger_path()
            print(json.dumps(launch_operator_campaign(
                phrase=args.phrase,
                manifest_hash=args.manifest_hash,
                confirm_launch=True,
                database=database,
                ledger_path=ledger,
            ), indent=2, default=str))
            return
        path = Path(args.database) if args.database else default_database()
        if path.name == "meme_hunter.db" and (args.logs or args.stop or args.emergency_stop):
            raise SystemExit("PRODUCTION_PORTFOLIO_PROTECTED")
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
