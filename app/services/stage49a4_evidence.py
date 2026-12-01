"""Guarded dispatch for the two existing Stage 49A.3 manifests. Importing this module sends nothing."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.stage49a4_runner import EVIDENCE_AUTHORIZATION_PHRASE
from app.services.stage49_paper import execution_cost_manifest, ownership_followup_manifest

EXPECTED = {
    "stage49a3-owner-account-preview": "bfa4a01e7a52166556cefcc6124ba696993bad4c275ee4b004716c417f0d99e1",
    "stage49a3-execution-cost-preview": "dc0544d30433c0584849b51ed0bffc984643c604902f6951b0afdba23d822bfd",
}
SPACING_SECONDS = 1
TIMEOUT_SECONDS = 20
_SECRET = re.compile(r"(api-key=)[^&\s]+", re.IGNORECASE)


def evidence_ledger_path(root: Path | None = None) -> Path:
    base = root if root is not None else Path(__file__).resolve().parents[2] / "data" / "stage49_offline"
    return base / "evidence_dispatch_ledger.json"


def _manifest(campaign_id: str) -> dict[str, Any]:
    if campaign_id == "stage49a3-owner-account-preview":
        return ownership_followup_manifest()
    if campaign_id == "stage49a3-execution-cost-preview":
        return execution_cost_manifest()
    raise RuntimeError("UNKNOWN_EVIDENCE_CAMPAIGN")


def _require_phrase(phrase: str) -> None:
    if phrase != EVIDENCE_AUTHORIZATION_PHRASE:
        raise RuntimeError("EVIDENCE_NOT_AUTHORIZED")


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            if str(key).lower() in {"api-key", "api_key", "authorization", "private_key", "secret", "token"}:
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = _redact(item)
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _SECRET.sub(r"\1[REDACTED]", value)
    return value


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(_redact(payload), indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def validate_manifest(campaign_id: str) -> dict[str, Any]:
    manifest = _manifest(campaign_id)
    expected = EXPECTED[campaign_id]
    if manifest.get("manifest_sha256") != expected or manifest.get("activated") is not False:
        raise RuntimeError("MANIFEST_HASH_MISMATCH")
    requests = manifest.get("requests") if isinstance(manifest.get("requests"), list) else []
    if len(requests) != int(manifest.get("max_requests") or 0) or len(requests) == 0:
        raise RuntimeError("MANIFEST_REQUEST_MISMATCH")
    return manifest


def _request_spec(manifest: dict[str, Any], index: int) -> dict[str, Any]:
    item = manifest["requests"][index]
    if manifest["campaign_id"] == "stage49a3-owner-account-preview":
        return {
            "index": index,
            "provider": "solana_rpc",
            "method": "POST",
            "endpoint": manifest["endpoint"],
            "rpc_method": item["method"],
            "params": item["params"],
            "timeout_seconds": TIMEOUT_SECONDS,
            "follow_redirects": False,
            "retries": 0,
        }
    return {
        "index": index,
        "provider": item["provider"],
        "method": item["method"],
        "endpoint": item["endpoint"],
        "rpc_method": item.get("rpc_method"),
        "params": item.get("params"),
        "timeout_seconds": TIMEOUT_SECONDS,
        "follow_redirects": False,
        "retries": 0,
    }


def _allowed(manifest: dict[str, Any], spec: dict[str, Any]) -> bool:
    for index, _item in enumerate(manifest["requests"]):
        expected = _request_spec(manifest, index)
        if expected["endpoint"] == spec["endpoint"] and expected["method"] == spec["method"] and expected["rpc_method"] == spec["rpc_method"] and expected["params"] == spec["params"]:
            return True
    return False


def authorize_evidence(campaign_id: str, phrase: str, ledger_path: Path) -> dict[str, Any]:
    """Record authorization. This does not send a request."""

    _require_phrase(phrase)
    manifest = validate_manifest(campaign_id)
    current = _load(ledger_path)
    campaigns = current.get("campaigns") if isinstance(current.get("campaigns"), dict) else {}
    existing = campaigns.get(campaign_id) if isinstance(campaigns.get(campaign_id), dict) else None
    if existing and int(existing.get("consumed") or 0) > 0:
        raise RuntimeError("LEDGER_ALREADY_CONSUMED")
    campaigns[campaign_id] = {
        "campaign_id": campaign_id,
        "manifest_sha256": manifest["manifest_sha256"],
        "state": "AUTHORIZED",
        "activated_for_live_send": False,
        "maximum": len(manifest["requests"]),
        "consumed": 0,
        "reserved": 0,
        "requests": [{"index": index, "state": "NOT_SENT"} for index in range(len(manifest["requests"]))],
    }
    payload = {"dispatched": False, "provider_requests_sent": 0, "campaigns": campaigns}
    _write(ledger_path, payload)
    return campaigns[campaign_id]


def execute_evidence(
    campaign_id: str,
    phrase: str,
    ledger_path: Path,
    transport: Any = None,
    *,
    confirm_send: bool = False,
    fault: str | None = None,
) -> dict[str, Any]:
    """Send only through an injected transport after the exact phrase and an explicit confirmation."""

    _require_phrase(phrase)
    if confirm_send is not True or transport is None:
        raise RuntimeError("EVIDENCE_EXECUTION_NOT_CONFIRMED")
    manifest = validate_manifest(campaign_id)
    current = _load(ledger_path)
    campaigns = current.get("campaigns") if isinstance(current.get("campaigns"), dict) else {}
    ledger = campaigns.get(campaign_id)
    if not isinstance(ledger, dict) or ledger.get("state") != "AUTHORIZED" or ledger.get("manifest_sha256") != manifest["manifest_sha256"]:
        raise RuntimeError("EVIDENCE_NOT_AUTHORIZED")
    pending = next((item for item in ledger["requests"] if item.get("state") == "NOT_SENT"), None)
    if pending is None:
        raise RuntimeError("EVIDENCE_BUDGET_EXHAUSTED")
    if int(ledger["consumed"]) + int(ledger["reserved"]) >= int(ledger["maximum"]):
        raise RuntimeError("EVIDENCE_BUDGET_EXHAUSTED")
    spec = _request_spec(manifest, int(pending["index"]))
    if not _allowed(manifest, spec):
        raise RuntimeError("REJECTED_ENDPOINT")
    last = ledger.get("last_dispatch_at")
    if isinstance(last, str):
        elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
        if elapsed < SPACING_SECONDS:
            raise RuntimeError("PROVIDER_SPACING")
    pending["state"] = "RESERVED"
    ledger["reserved"] = int(ledger["reserved"]) + 1
    _write(ledger_path, current)
    if fault == "before_dispatch":
        raise RuntimeError("INJECTED_CRASH")
    pending["state"] = "DISPATCHED"
    ledger["reserved"] = int(ledger["reserved"]) - 1
    ledger["consumed"] = int(ledger["consumed"]) + 1
    ledger["last_dispatch_at"] = datetime.now(timezone.utc).isoformat()
    _write(ledger_path, current)
    if fault == "after_dispatch":
        raise RuntimeError("INJECTED_CRASH")
    try:
        response = transport(spec)
    except Exception as exc:
        pending["state"] = "FAILED"
        pending["error"] = type(exc).__name__
        _write(ledger_path, current)
        return {"campaign_id": campaign_id, "status": "FAILED", "consumed": ledger["consumed"], "retried": False}
    if fault == "before_response":
        raise RuntimeError("INJECTED_CRASH")
    pending["state"] = "CONSUMED"
    pending["response"] = _redact(response)
    _write(ledger_path, current)
    return {
        "campaign_id": campaign_id,
        "status": "CONSUMED",
        "consumed": ledger["consumed"],
        "maximum": ledger["maximum"],
        "retried": False,
        "follow_redirects": False,
        "timeout_seconds": TIMEOUT_SECONDS,
    }


def release_unsent_reservation(campaign_id: str, ledger_path: Path) -> dict[str, Any]:
    """Give back a reservation that never reached dispatch. Dispatched rows stay consumed."""

    current = _load(ledger_path)
    ledger = current["campaigns"][campaign_id]
    for item in ledger["requests"]:
        if item.get("state") == "RESERVED":
            item["state"] = "NOT_SENT"
            ledger["reserved"] = max(int(ledger["reserved"]) - 1, 0)
    _write(ledger_path, current)
    return ledger
