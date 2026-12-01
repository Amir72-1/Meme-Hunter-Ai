"""Guarded Stage 49B launcher. Importing this module sends nothing and launches nothing."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.services.stage49a4_evidence import evidence_ledger_path
from app.services.stage49a4_runner import (
    ProspectiveRunner,
    ScriptedProvider,
    _sha,
    campaign_status,
    gecko_request_ceiling_source,
    initialize_campaign,
    monitoring_requirement,
    preliminary_stage49b_manifest,
    revised_stage49b_manifest,
)
from app.services.stage49_paper import campaign_proposal

AUTHORIZATION_PHRASE = "AUTHORIZE STAGE49B PROSPECTIVE PAPER"
PROTECTED_DATABASES = {"meme_hunter.db", "prospective.db"}


def final_stage49b_manifest() -> dict[str, Any]:
    """Unactivated proposal. The ceilings are not applied to the runner."""

    ceiling = gecko_request_ceiling_source()
    full = monitoring_requirement(7200, 7200)
    payload: dict[str, Any] = {
        "campaign_id": "stage49b-prospective-paper",
        "revision": "stage49b-operational-proposal",
        "preserves_sha256": [
            campaign_proposal()["manifest_sha256"],
            revised_stage49b_manifest()["manifest_sha256"],
            "39e88c93b6e782b1da79c76d0bed518f3c95c152c2cb8d26ee02518b0dc49771",
            preliminary_stage49b_manifest()["manifest_sha256"],
        ],
        "replaces_prior_manifests": False,
        "mode": "PAPER_ONLY",
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "execution_ready": False,
        "duration_seconds": 7200,
        "starting_virtual_usd": "100",
        "strategy": "balanced",
        "maximum_simultaneous_positions": 1,
        "zero_trades_is_success": True,
        "trades_guaranteed": False,
        "authorization_phrase": AUTHORIZATION_PHRASE,
        "budgets": {"gecko": 258, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 291},
        "budgets_applied": False,
        "ceilings_increased_beyond_proposal": False,
        "provider_requests_sent": 0,
        "allocation": {
            "discovery": 12,
            "urgent_position_checks_30s": full["urgent_checks"],
            "exit_liquidity": 1,
            "failed_exit_observation": 1,
            "normal_60s_checks_included_in_urgent_budget": full["normal_checks"],
            "sol_usd_observation": 1,
            "sol_usd_fill_refreshes": 3,
            "news": 4,
            "social": 0,
        },
        "fully_investigated_candidates_supported": 1,
        "second_full_hold_supported": False,
        "candidate_rejection_leaves_remainder": True,
        "budget_conclusion": "One fully investigated candidate and one open position fit. Rejecting a candidate before the hold is reserved leaves the remainder available for another candidate. A second full monitoring window does not fit.",
        "rpc_composition": {
            "complete_holder_package": 20,
            "execution_cost_rpc": 6,
            "post_entry_reserve": 3,
            "total": 29,
        },
        "sol_usd_refresh": {
            "inside_gecko_ceiling": True,
            "requests_included": 4,
            "added_beyond_258": False,
        },
        "gecko_ceiling_source": ceiling,
        "historical_gecko_cap_150": "INTERNAL_STAGE47B_CAMPAIGN_RESTRICTION",
        "provider_rate_limit_documentation_needed": [
            "GeckoTerminal API rate-limit documentation from CoinGecko. The repository only records known_rate_limits as UNKNOWN.",
            "The Solana RPC provider's published rate-limit or acceptable-use terms. The public mainnet endpoint has no verified campaign SLA in this repository.",
        ],
        "live_rate_limit_probe": False,
        "provider_spacing_seconds_documented_internal_floor": 10,
        "commands": {
            "preflight": "python -m tools.stage49b_launcher --preflight",
            "authorization": "python -m tools.stage49b_launcher --authorize --phrase \"AUTHORIZE STAGE49B PROSPECTIVE PAPER\" --manifest-hash <manifest_sha256> --ledger <isolated-ledger.json>",
            "launch": "python -m tools.stage49b_launcher --launch --confirm-launch --phrase \"AUTHORIZE STAGE49B PROSPECTIVE PAPER\" --manifest-hash <manifest_sha256>",
            "status": "python -m tools.stage49b_launcher --status",
            "logs": "python -m tools.stage49b_launcher --logs --database <isolated-campaign.db>",
            "stop": "python -m tools.stage49b_launcher --stop --database <isolated-campaign.db>",
            "emergency_stop": "python -m tools.stage49b_launcher --emergency-stop --database <isolated-campaign.db>",
            "report": "python -m tools.stage49b_launcher --report",
        },
    }
    payload["manifest_sha256"] = _sha(payload)
    return payload


def evidence_preservation() -> dict[str, Any]:
    """Read the consumed evidence ledger. This does not reset or reauthorize it."""

    path = evidence_ledger_path()
    if not path.is_file():
        return {"present": False, "reset": False}
    ledger = json.loads(path.read_text(encoding="utf-8"))
    campaigns = ledger.get("campaigns") if isinstance(ledger.get("campaigns"), dict) else {}
    summary = {}
    for campaign_id, row in campaigns.items():
        if not isinstance(row, dict):
            continue
        summary[campaign_id] = {
            "manifest_sha256": row.get("manifest_sha256"),
            "consumed": row.get("consumed"),
            "maximum": row.get("maximum"),
            "reserved": row.get("reserved"),
            "states": [item.get("state") for item in row.get("requests") or []],
        }
    return {"present": True, "reset": False, "reauthorized": False, "campaigns": summary}


def preflight_stage49b(manifest_hash: str | None = None) -> dict[str, Any]:
    manifest = final_stage49b_manifest()
    if manifest_hash is not None and manifest_hash != manifest["manifest_sha256"]:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    return {
        "manifest_sha256": manifest["manifest_sha256"],
        "activated": False,
        "mode": manifest["mode"],
        "orders_enabled": False,
        "wallet_connected": False,
        "budgets": manifest["budgets"],
        "deadline_seconds": manifest["duration_seconds"],
        "provider_requests_sent": 0,
        "genuine_launch": False,
        "evidence": evidence_preservation(),
    }


def authorize_stage49b(phrase: str, ledger_path: Path, manifest_hash: str) -> dict[str, Any]:
    """Record authorization only. This does not launch and does not send."""

    manifest = final_stage49b_manifest()
    if phrase != AUTHORIZATION_PHRASE or manifest_hash != manifest["manifest_sha256"]:
        raise RuntimeError("PILOT_NOT_AUTHORIZED")
    if manifest["activated"] is not False or manifest["mode"] != "PAPER_ONLY":
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    record = {
        "campaign_id": manifest["campaign_id"],
        "manifest_sha256": manifest_hash,
        "state": "AUTHORIZED_NOT_LAUNCHED",
        "activated": False,
        "orders_enabled": False,
        "wallet_connected": False,
        "mode": "PAPER_ONLY",
        "provider_requests_sent": 0,
    }
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def _protected(path: Path) -> None:
    if path.name in PROTECTED_DATABASES:
        raise RuntimeError("GENUINE_CAMPAIGN_NOT_ACTIVATED")


def launch_stage49b(
    *,
    phrase: str,
    manifest_hash: str,
    confirm_launch: bool,
    database: Path,
    responses: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
    ticks: int = 5,
) -> dict[str, Any]:
    """Run an isolated mock campaign. The default prospective book cannot be selected."""

    if confirm_launch is not True or phrase != AUTHORIZATION_PHRASE:
        raise RuntimeError("PILOT_NOT_ACTIVATED")
    manifest = final_stage49b_manifest()
    if manifest_hash != manifest["manifest_sha256"] or manifest["mode"] != "PAPER_ONLY" or manifest["orders_enabled"] is not False:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    _protected(database)
    if not responses:
        raise RuntimeError("GENUINE_CAMPAIGN_NOT_ACTIVATED")
    clock = now or datetime(2026, 12, 1, tzinfo=timezone.utc)
    initialize_campaign(
        database,
        now=clock,
        provider_mode="mock",
        strategy="balanced",
        duration_seconds=int(manifest["duration_seconds"]),
        budgets={"gecko": 258, "solana_rpc": 29, "news_rss": 4},
        spacing_seconds=0,
    )
    runner = ProspectiveRunner(database, ScriptedProvider(responses))
    try:
        for _ in range(ticks):
            runner.tick(clock)
            clock += timedelta(seconds=300)
        status = runner.status()
    finally:
        runner.close()
    status["genuine_launch"] = False
    status["manifest_sha256"] = manifest_hash
    status["activated"] = False
    return status


def _runner(path: Path) -> ProspectiveRunner:
    _protected(path)
    if not path.is_file():
        raise RuntimeError("CAMPAIGN_NOT_STARTED")
    return ProspectiveRunner(path, ScriptedProvider([]))


def status_stage49b(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"status": "NOT_STARTED", "virtual_cash": "100", "open_positions": 0, "orders": 0, "database_created": False}
    return campaign_status(path)


def logs_stage49b(path: Path) -> list[dict[str, Any]]:
    runner = _runner(path)
    try:
        rows = runner.connection.execute("SELECT at, kind, detail FROM events ORDER BY id").fetchall()
        return [{"at": row["at"], "kind": row["kind"], "detail": row["detail"]} for row in rows]
    finally:
        runner.close()


def stop_stage49b(path: Path, now: datetime) -> dict[str, Any]:
    runner = _runner(path)
    try:
        runner.connection.execute(
            "UPDATE campaign SET state = 'STOPPED', stop_reason = 'OPERATOR_STOP', heartbeat = ? WHERE id = 1",
            (now.isoformat(),),
        )
        runner.connection.execute(
            "INSERT INTO events (at, kind, detail) VALUES (?, 'stop', ?)",
            (now.isoformat(), "operator stop"),
        )
        runner.connection.commit()
        return runner.status()
    finally:
        runner.close()


def emergency_stop_stage49b(path: Path, now: datetime) -> dict[str, Any]:
    runner = _runner(path)
    try:
        return runner.emergency_stop(now, "operator emergency stop")
    finally:
        runner.close()


def report_stage49b(path: Path) -> dict[str, Any]:
    manifest = final_stage49b_manifest()
    status = status_stage49b(path)
    return {
        "manifest_sha256": manifest["manifest_sha256"],
        "activated": False,
        "mode": "PAPER_ONLY",
        "orders_enabled": False,
        "trades_guaranteed": False,
        "status": status,
        "evidence_reset": False,
    }
