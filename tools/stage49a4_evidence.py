"""Show or authorize the pending Stage 49A.3 evidence plan. This command does not send requests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.services.stage49a4_evidence import authorize_evidence, evidence_ledger_path, execute_evidence
from app.services.stage49a4_runner import pending_evidence_plan


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage 49A.3 evidence plan. Live sending stays unconfirmed.")
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--authorize", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--phrase", default="")
    args = parser.parse_args()
    if args.campaign not in {"stage49a3-owner-account-preview", "stage49a3-execution-cost-preview"}:
        raise SystemExit("UNKNOWN_EVIDENCE_CAMPAIGN")
    if args.authorize:
        record = authorize_evidence(args.campaign, args.phrase, evidence_ledger_path())
        print(json.dumps({"authorized": True, "sent": False, "ledger": record}, indent=2))
        return
    if args.execute:
        execute_evidence(args.campaign, args.phrase, evidence_ledger_path(), None, confirm_send=False)
    plan = pending_evidence_plan()
    selected = plan["owner_followup"] if args.campaign == "stage49a3-owner-account-preview" else plan["execution_cost"]
    print(json.dumps({"dispatched": False, "plan": selected, "phrase": "AUTHORIZE STAGE49A3 EVIDENCE READS"}, indent=2))


if __name__ == "__main__":
    main()
