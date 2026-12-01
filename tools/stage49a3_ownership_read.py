"""One-shot read of the authorized Stage 49A ownership preview. No retries."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.services.pumpswap_official_pool_layout import decode_official_pool
from app.services.pumpswap_pool_layout import pool_account_bytes
from app.services.stage47_worker import BURN_ADDRESSES, classify_account_ownership
from app.services.stage49_paper import FREG_ACCOUNT, ownership_manifest

EXPECTED_SHA = "f6bfd29bf5b9a26c82067e924190e105001cc0e61e77dd793cb802381a96cd7d"
ENDPOINT = "https://api.mainnet-beta.solana.com"


def main() -> None:
    manifest = ownership_manifest()
    if manifest["manifest_sha256"] != EXPECTED_SHA or manifest["max_requests"] != 2:
        raise SystemExit("MANIFEST_HASH_MISMATCH")
    out = Path(__file__).resolve().parents[1] / "data" / "stage49_offline" / "ownership_evidence"
    summary_path = out / "summary.json"
    if summary_path.is_file():
        existing = json.loads(summary_path.read_text(encoding="utf-8"))
        if int(existing.get("requests_sent") or 0) >= 2:
            raise SystemExit("OWNERSHIP_REQUESTS_ALREADY_SENT")
    out.mkdir(parents=True, exist_ok=True)
    records = []
    with httpx.Client(timeout=20.0, follow_redirects=False) as client:
        for index, request in enumerate(manifest["requests"], start=1):
            body = {"jsonrpc": "2.0", "id": 1, "method": request["method"], "params": request["params"]}
            retrieved = datetime.now(timezone.utc).isoformat()
            response = client.post(ENDPOINT, json=body)
            payload = response.json()
            result = payload.get("result") if isinstance(payload, dict) else None
            context = result.get("context") if isinstance(result, dict) else None
            slot = context.get("slot") if isinstance(context, dict) else None
            record = {
                "request_index": index,
                "method": request["method"],
                "params": request["params"],
                "purpose": request["purpose"],
                "endpoint": ENDPOINT,
                "retrieved_at": retrieved,
                "http_status": response.status_code,
                "provider_slot": slot,
                "jsonrpc_error": payload.get("error") if isinstance(payload, dict) else "NON_JSON",
                "follow_redirects": False,
                "retry_count": 0,
            }
            (out / f"request-{index}.json").write_text(json.dumps({"record": record, "body": payload}, default=str), encoding="utf-8")
            records.append(record)
    pool_body = json.loads((out / "request-1.json").read_text(encoding="utf-8"))["body"]
    token_body = json.loads((out / "request-2.json").read_text(encoding="utf-8"))["body"]
    pool_value = (pool_body.get("result") or {}).get("value") if isinstance(pool_body, dict) else None
    decoded = decode_official_pool(pool_account_bytes(pool_value if isinstance(pool_value, dict) else None))
    fields = decoded.get("fields") or {}
    base_vault = fields.get("pool_base_token_account")
    quote_vault = fields.get("pool_quote_token_account")
    token_value = (token_body.get("result") or {}).get("value") if isinstance(token_body, dict) else None
    parsed: dict = {}
    if isinstance(token_value, dict):
        try:
            parsed = token_value["data"]["parsed"]["info"]
        except (TypeError, KeyError):
            parsed = {}
    owner = parsed.get("owner") if isinstance(parsed, dict) else None
    vaults = {item for item in (base_vault, quote_vault) if isinstance(item, str)}
    summary = {
        "manifest_sha256": manifest["manifest_sha256"],
        "hash_matched": True,
        "requests_sent": len(records),
        "retries": 0,
        "fallback_provider": False,
        "endpoint": ENDPOINT,
        "records": records,
        "pool_decode_status": decoded.get("status"),
        "pool_reject_reason": decoded.get("reject_reason"),
        "pool_owner_program": pool_value.get("owner") if isinstance(pool_value, dict) else None,
        "canonical_pump_pool": decoded.get("canonical_pump_pool"),
        "pool_base_token_account": base_vault,
        "pool_quote_token_account": quote_vault,
        "creator_fee_bps_on_pool": fields.get("creator_fee_bps"),
        "freg_token_account": FREG_ACCOUNT,
        "token_account_is_base_vault": base_vault == FREG_ACCOUNT,
        "token_account_is_quote_vault": quote_vault == FREG_ACCOUNT,
        "token_account_wallet_owner": owner,
        "token_account_program_owner": token_value.get("owner") if isinstance(token_value, dict) else None,
        "token_account_mint": parsed.get("mint") if isinstance(parsed, dict) else None,
        "owner_is_burn": isinstance(owner, str) and owner in BURN_ADDRESSES,
        "classification": classify_account_ownership(FREG_ACCOUNT, verified_vaults=vaults),
        "owner_account_was_not_read": True,
        "current_owner_proves_historical_owner": False,
    }
    summary_path.write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({key: summary[key] for key in (
        "requests_sent", "pool_decode_status", "pool_reject_reason", "canonical_pump_pool",
        "pool_base_token_account", "pool_quote_token_account", "creator_fee_bps_on_pool",
        "token_account_is_base_vault", "token_account_is_quote_vault", "token_account_wallet_owner",
        "token_account_program_owner", "token_account_mint", "owner_is_burn", "classification",
    )}))
    print("HTTP", [item["http_status"] for item in records], "SLOTS", [item["provider_slot"] for item in records])


if __name__ == "__main__":
    main()
