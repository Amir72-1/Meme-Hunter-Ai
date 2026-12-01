"""Authorize or execute a Stage 49 evidence manifest.

--plan and --authorize send nothing. --execute sends one read only when --confirm-send
and the exact authorization phrase are both present. Without --confirm-send it refuses.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app.services.stage49a4_evidence import (
    authorize_evidence,
    evidence_ledger_path,
    execute_evidence,
    readonly_evidence_transport,
)
from app.services.stage49a4_runner import pending_evidence_plan

CAMPAIGNS = {
    "stage49a3-owner-account-preview",
    "stage49a3-execution-cost-preview",
    "stage49a4-sol-usd-preview",
}


def main(argv: list[str] | None = None, transport: Any = None) -> None:
    parser = argparse.ArgumentParser(description="Stage 49 evidence dispatch. Live reads require --confirm-send.")
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--authorize", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm-send", action="store_true")
    parser.add_argument("--phrase", default="")
    parser.add_argument("--ledger", default="")
    args = parser.parse_args(argv)
    if args.campaign not in CAMPAIGNS:
        raise SystemExit("UNKNOWN_EVIDENCE_CAMPAIGN")
    ledger = Path(args.ledger) if args.ledger else evidence_ledger_path()
    try:
        if args.authorize:
            record = authorize_evidence(args.campaign, args.phrase, ledger)
            print(json.dumps({"authorized": True, "sent": False, "ledger": record}, indent=2))
            return
        if args.execute:
            if not args.confirm_send:
                execute_evidence(args.campaign, args.phrase, ledger, None, confirm_send=False)
            sender = transport if transport is not None else readonly_evidence_transport
            result = execute_evidence(args.campaign, args.phrase, ledger, sender, confirm_send=True)
            print(json.dumps({"sent": True, "result": result}, indent=2))
            return
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    plan = pending_evidence_plan()
    selected = {
        "stage49a3-owner-account-preview": plan["owner_followup"],
        "stage49a3-execution-cost-preview": plan["execution_cost"],
        "stage49a4-sol-usd-preview": plan["sol_usd"],
    }[args.campaign]
    print(json.dumps({"dispatched": False, "plan": selected, "phrase": "AUTHORIZE STAGE49A3 EVIDENCE READS"}, indent=2))


if __name__ == "__main__":
    main()
