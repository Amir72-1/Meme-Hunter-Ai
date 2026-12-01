"""Guarded read-only dispatch for the Stage 49 evidence manifests.

Importing this module sends nothing. A request leaves the machine only when execute_evidence
is called with the authorization phrase, confirm_send=True, and a transport.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.stage49a4_runner import EVIDENCE_AUTHORIZATION_PHRASE
from app.services.stage49_paper import execution_cost_manifest, ownership_followup_manifest, sol_usd_manifest

EXPECTED = {
    "stage49a3-owner-account-preview": "bfa4a01e7a52166556cefcc6124ba696993bad4c275ee4b004716c417f0d99e1",
    "stage49a3-execution-cost-preview": "dc0544d30433c0584849b51ed0bffc984643c604902f6951b0afdba23d822bfd",
    "stage49a4-sol-usd-preview": "08a515584bcb3b45e952bdc8b4cf2931d2320a34a2506d06c3e36fe912a5724f",
}
READ_RPC_METHODS = frozenset(
    {
        "getAccountInfo",
        "getTokenAccountBalance",
        "getRecentPrioritizationFees",
        "getMinimumBalanceForRentExemption",
    }
)
FORBIDDEN_RPC_METHODS = frozenset({"sendTransaction", "simulateTransaction", "requestAirdrop", "signTransaction"})
SOLANA_RPC = "https://api.mainnet-beta.solana.com"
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
    if campaign_id == "stage49a4-sol-usd-preview":
        return sol_usd_manifest()
    raise RuntimeError("UNKNOWN_EVIDENCE_CAMPAIGN")


def _paper_only(manifest: dict[str, Any]) -> None:
    if manifest.get("mode") != "PAPER_ONLY" or manifest.get("orders_enabled") is True or manifest.get("wallet_connected") is True:
        raise RuntimeError("EVIDENCE_NOT_PAPER_ONLY")


def _reject_if_expired(manifest: dict[str, Any], now: datetime) -> None:
    raw = manifest.get("expires_at")
    if not isinstance(raw, str) or not raw:
        return
    if now >= datetime.fromisoformat(raw):
        raise RuntimeError("EVIDENCE_EXPIRED")


def gecko_endpoints() -> set[str]:
    urls = set()
    for manifest in (execution_cost_manifest(), sol_usd_manifest()):
        for item in manifest["requests"]:
            if item.get("method") == "GET" and isinstance(item.get("endpoint"), str):
                urls.add(item["endpoint"])
    return urls


def evidence_request_permitted(spec: dict[str, Any]) -> bool:
    """Allow only the exact read-only methods on the public RPC or the two Gecko reads."""

    rpc_method = spec.get("rpc_method")
    if rpc_method in FORBIDDEN_RPC_METHODS or spec.get("follow_redirects") is True:
        return False
    endpoint = spec.get("endpoint")
    if spec.get("method") == "POST":
        return (
            spec.get("provider") == "solana_rpc"
            and endpoint == SOLANA_RPC
            and rpc_method in READ_RPC_METHODS
            and isinstance(spec.get("params"), list)
        )
    if spec.get("method") == "GET":
        return spec.get("provider") == "gecko" and endpoint in gecko_endpoints()
    return False


def readonly_evidence_transport(spec: dict[str, Any]) -> dict[str, Any]:
    """One read-only HTTP call. No retry, no redirect, no transaction method."""

    if not evidence_request_permitted(spec):
        raise RuntimeError("REJECTED_ENDPOINT")
    import httpx

    timeout = httpx.Timeout(TIMEOUT_SECONDS, connect=5.0)
    try:
        if spec["method"] == "POST":
            payload = {"jsonrpc": "2.0", "id": 1, "method": spec["rpc_method"], "params": spec["params"]}
            response = httpx.post(spec["endpoint"], json=payload, timeout=timeout, follow_redirects=False)
        else:
            response = httpx.get(
                spec["endpoint"],
                timeout=timeout,
                follow_redirects=False,
                headers={"Accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        return {"status": 0, "error_class": "TIMEOUT", "body": {"error": type(exc).__name__}, "retried": False}
    except httpx.TransportError as exc:
        return {"status": 0, "error_class": "NETWORK", "body": {"error": type(exc).__name__}, "retried": False}
    raw = response.text or ""
    try:
        parsed: Any = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = {"text": raw[:4000]}
    return {"status": response.status_code, "body": parsed if isinstance(parsed, dict) else {"value": parsed}, "retried": False, "followed_redirect": False}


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
    now: datetime | None = None,
) -> dict[str, Any]:
    """Send only through an injected transport after the exact phrase and an explicit confirmation."""

    _require_phrase(phrase)
    if confirm_send is not True or transport is None:
        raise RuntimeError("EVIDENCE_EXECUTION_NOT_CONFIRMED")
    manifest = validate_manifest(campaign_id)
    clock = now or datetime.now(timezone.utc)
    _paper_only(manifest)
    _reject_if_expired(manifest, clock)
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
        elapsed = (clock - datetime.fromisoformat(last)).total_seconds()
        if elapsed < SPACING_SECONDS:
            raise RuntimeError("PROVIDER_SPACING")
    if not evidence_request_permitted(spec):
        raise RuntimeError("REJECTED_ENDPOINT")
    pending["state"] = "RESERVED"
    pending["request"] = {
        "provider": spec["provider"],
        "method": spec["method"],
        "endpoint": spec["endpoint"],
        "rpc_method": spec["rpc_method"],
        "params": spec["params"],
    }
    ledger["reserved"] = int(ledger["reserved"]) + 1
    _write(ledger_path, current)
    if fault == "before_dispatch":
        raise RuntimeError("INJECTED_CRASH")
    pending["state"] = "DISPATCHED"
    ledger["reserved"] = int(ledger["reserved"]) - 1
    ledger["consumed"] = int(ledger["consumed"]) + 1
    ledger["last_dispatch_at"] = clock.isoformat()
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
