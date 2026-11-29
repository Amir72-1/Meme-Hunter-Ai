"""Durable isolated request-budget ledger. Never the production catalog.

A reporting crash after a provider GET must not free the budget. Restart loads
the same file; a missing or corrupt file fails closed instead of retrying.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.timeutil import utc_now

STATUS_EMPTY = "EMPTY"
STATUS_RESERVED = "RESERVED"
STATUS_RECORDED = "RECORDED"
STATUS_UNRECOVERABLE = "UNRECOVERABLE"


class LedgerError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _json_ready(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_ready(item) for item in value]
    return value


@dataclass
class IsolatedRequestLedger:
    """JSON file budget. Atomic replace. Isolated from meme_hunter.db."""

    path: Path
    max_attempts: int = 1

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self.max_attempts = max(0, int(self.max_attempts))

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {
                "status": STATUS_EMPTY,
                "attempt_count": 0,
                "max_attempts": self.max_attempts,
                "url": None,
                "http_status": None,
                "http_ok": None,
                "http_error": None,
                "payload": None,
                "retrieved_at": None,
                "reserved_at": None,
                "recorded_at": None,
            }
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise LedgerError(
                "BUDGET_UNRECOVERABLE",
                f"Request ledger at {self.path} cannot be recovered: {exc}",
            ) from exc
        if not isinstance(data, dict):
            raise LedgerError("BUDGET_UNRECOVERABLE", "Request ledger JSON is not an object.")
        try:
            count = int(data.get("attempt_count"))
        except (TypeError, ValueError) as exc:
            raise LedgerError("BUDGET_UNRECOVERABLE", "Request ledger attempt_count is missing.") from exc
        if count < 0:
            raise LedgerError("BUDGET_UNRECOVERABLE", "Request ledger attempt_count is invalid.")
        data["attempt_count"] = count
        data.setdefault("status", STATUS_EMPTY if count == 0 else STATUS_UNRECOVERABLE)
        data.setdefault("max_attempts", self.max_attempts)
        return data

    def remaining(self) -> int:
        record = self.load()
        return max(0, int(self.max_attempts) - int(record["attempt_count"]))

    def exhausted(self) -> bool:
        return self.remaining() <= 0

    def has_recoverable_response(self) -> bool:
        record = self.load()
        return record.get("status") == STATUS_RECORDED and int(record.get("attempt_count") or 0) > 0

    def allow_provider_request(self) -> None:
        record = self.load()
        status = str(record.get("status") or "")
        count = int(record["attempt_count"])
        if status == STATUS_RESERVED:
            raise LedgerError(
                "HTTP_BUDGET",
                "A prior attempt was reserved without a recoverable response. Fail closed; do not retry.",
            )
        if status == STATUS_UNRECOVERABLE:
            raise LedgerError("BUDGET_UNRECOVERABLE", "Prior attempt count cannot be used to authorize another request.")
        if count >= self.max_attempts:
            raise LedgerError("HTTP_BUDGET", "Request budget is already consumed.")

    def reserve_attempt(self, *, url: str, preserve_payload: bool = False) -> dict[str, Any]:
        self.allow_provider_request()
        record = self.load()
        previous_payload = record.get("payload") if preserve_payload else None
        record.update(
            {
                "status": STATUS_RESERVED,
                "attempt_count": int(record["attempt_count"]) + 1,
                "max_attempts": self.max_attempts,
                "url": url,
                "reserved_at": utc_now().isoformat(),
                "http_status": None,
                "http_ok": None,
                "http_error": None,
                "payload": previous_payload,
                "retrieved_at": None,
                "recorded_at": None,
            }
        )
        self._write(record)
        return record

    def record_response(self, raw: dict[str, Any]) -> dict[str, Any]:
        record = self.load()
        if int(record.get("attempt_count") or 0) <= 0:
            raise LedgerError("BUDGET_UNRECOVERABLE", "Cannot record a response without a reserved attempt.")
        retrieved = raw.get("retrieved_at")
        record.update(
            {
                "status": STATUS_RECORDED,
                "http_status": raw.get("http_status"),
                "http_ok": raw.get("ok"),
                "http_error": raw.get("error"),
                "payload": raw.get("payload"),
                "retrieved_at": retrieved.isoformat() if isinstance(retrieved, datetime) else retrieved,
                "recorded_at": utc_now().isoformat(),
            }
        )
        self._write(record)
        return record

    def recovered_http_result(self) -> dict[str, Any]:
        record = self.load()
        if record.get("status") != STATUS_RECORDED:
            raise LedgerError("BUDGET_UNRECOVERABLE", "No recorded provider response to recover.")
        retrieved = record.get("retrieved_at")
        observed = retrieved
        if isinstance(retrieved, str):
            try:
                observed = datetime.fromisoformat(retrieved)
            except ValueError:
                observed = retrieved
        return {
            "ok": bool(record.get("http_ok")),
            "error": record.get("http_error"),
            "http_status": record.get("http_status"),
            "payload": record.get("payload"),
            "retrieved_at": observed,
            "recovered_from_ledger": True,
        }

    def _write(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(_json_ready(record), ensure_ascii=True, separators=(",", ":"))
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.path)
