"""Stage 47D provider-validation worker. Importing this module sends nothing."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from app.services.stage47_continuous_agent import isolated_stage47_dir, provider_spacing_seconds
from app.services.stage47_worker import MockTransport, ResearchWorker
from app.services.stage47c_reliability import helius_api_key, helius_rpc_url, isolated_stage47c_dir
from app.services.stage47d_validation import (
    CAMPAIGN_ID,
    DURATION_SECONDS,
    GECKO_MAX,
    KNOWN_MINT,
    KNOWN_POOL,
    NEWS_MAX,
    RPC_MAX,
    SOCIAL_MAX,
    STAGE47D_AUTHORIZATION,
    VALIDATION_FEEDS,
    campaign_manifest_47d,
    stage47d_blockers,
)


class Stage47DWorker(ResearchWorker):
    """Five-request paper validation. It never opens the Stage 47B or 47C directories."""

    def __init__(self, root: Path, transport: MockTransport, *, mock: bool = False, live_execution: bool = False) -> None:
        resolved = Path(root).resolve()
        if resolved in {isolated_stage47_dir().resolve(), isolated_stage47c_dir().resolve()}:
            raise RuntimeError("EXISTING_CAMPAIGN_PROTECTED")
        super().__init__(root, transport)
        self.mock = mock
        self.live_execution = live_execution
        self.validation_feeds = VALIDATION_FEEDS
        self.agent._budget_override = {"gecko": GECKO_MAX, "solana_rpc": RPC_MAX, "news_rss": NEWS_MAX, "social": SOCIAL_MAX}

    def campaign_phrase(self) -> str:
        return STAGE47D_AUTHORIZATION

    def expected_manifest_sha(self) -> str:
        return campaign_manifest_47d()["manifest_sha256"]

    def solana_endpoint(self) -> str:
        if self.mock:
            from app.services.stage47_worker import SOLANA_RPC

            return SOLANA_RPC
        return helius_rpc_url()

    def arm(self, confirmation: str, *, operator_action: bool, manifest_sha: str, clock: datetime) -> dict[str, Any]:
        if confirmation != STAGE47D_AUTHORIZATION:
            raise RuntimeError("CONFIRMATION_PHRASE_MISMATCH")
        if operator_action is not True:
            raise RuntimeError("OPERATOR_ACTION_REQUIRED")
        if manifest_sha != self.expected_manifest_sha():
            raise RuntimeError("MANIFEST_MISMATCH")
        existing = self.campaign()
        if existing and existing.get("expires_at"):
            blockers = stage47d_blockers(self.root, confirmation=confirmation, operator_action=True, require_key=not self.mock, resume=True)
            if blockers:
                raise RuntimeError(blockers[0])
            return existing
        blockers = stage47d_blockers(self.root, confirmation=confirmation, operator_action=True, require_key=not self.mock)
        if blockers:
            raise RuntimeError(blockers[0])
        started = clock.astimezone(timezone.utc)
        expires = started + timedelta(seconds=DURATION_SECONDS)
        ledger_path = self.root / "request_ledger.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["status"] = "ARMED"
        ledger["dispatched"] = False
        ledger["attempt_count"] = 0
        ledger["live_http"] = False
        ledger["orders_enabled"] = False
        ledger_path.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT INTO campaign(id, campaign_id, manifest_sha, authorized_at, started_at, expires_at, worker_state, stop_reason, last_heartbeat, live_execution) "
                "VALUES (1, ?, ?, ?, ?, ?, 'STOPPED', NULL, NULL, 0)",
                (CAMPAIGN_ID, manifest_sha, started.isoformat(), started.isoformat(), expires.isoformat()),
            )
            connection.commit()
        self.log(f"armed campaign={CAMPAIGN_ID} expires={expires.isoformat()}")
        return self.campaign() or {}

    def run_validation(
        self,
        *,
        clock: Callable[[], datetime],
        sleeper: Callable[[float], None],
        confirmation: str,
        operator_action: bool,
        manifest_sha: str,
    ) -> dict[str, Any]:
        """Send only the approved validation requests. A failed call is not retried."""

        if confirmation != self.campaign_phrase() or operator_action is not True or manifest_sha != self.expected_manifest_sha():
            raise RuntimeError("OPERATOR_ACTION_REQUIRED" if operator_action is not True else "CONFIRMATION_PHRASE_MISMATCH" if confirmation != self.campaign_phrase() else "MANIFEST_MISMATCH")
        if self.campaign() is None:
            raise RuntimeError("NOT_AUTHORIZED")
        blockers = stage47d_blockers(self.root, confirmation=confirmation, operator_action=True, require_key=not self.mock, resume=True)
        if blockers:
            raise RuntimeError(blockers[0])
        now = clock()
        self._persist_execution_mode()
        self.acquire_lock(now)
        try:
            if not self._disk_ok():
                self._stop_for_disk(now)
                return self.status(now)
            if self.agent.status()["state"] == "STOPPED":
                self.agent.start(clock=now)
            self._set_state("RUNNING", None, now)
            self._ensure_target(now)
            expires = _parse_expires(self)
            while True:
                now = clock()
                if now >= expires:
                    self._expire(now)
                    break
                pending = self._next_security()
                if pending is not None:
                    if not self._security_job(pending, now):
                        sleeper(provider_spacing_seconds())
                    else:
                        sleeper(provider_spacing_seconds())
                    continue
                news = self._job("news-0")
                if news is None or news["status"] == "IN_PROGRESS":
                    started = _parse_started(self)
                    if not self._news(0, started, now):
                        sleeper(provider_spacing_seconds())
                    continue
                self._set_state("STOPPED", "validation_complete", now)
                if self.agent.status()["state"] == "RUNNING":
                    self.agent.stop(clock=now)
                self.log("validation complete")
                break
        finally:
            self.release_lock()
        return self.status(clock())

    def _ensure_target(self, now: datetime) -> None:
        payload = {"pool_address": KNOWN_POOL, "base_token_mint": KNOWN_MINT, "base_token_mint_valid": True}
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO monitored_pools(pool_address, admitted_at, payload_json) VALUES (?, ?, ?)",
                (KNOWN_POOL, now.astimezone(timezone.utc).isoformat(), json.dumps(payload)),
            )
            connection.commit()
        for method in ("getAccountInfo", "getTokenLargestAccounts"):
            job_id = f"security-{KNOWN_POOL}-{method}"
            if self._job(job_id) is None:
                self._save_job(job_id, "security", now, "SCHEDULED", "solana_rpc", f"{KNOWN_POOL}|{method}")

    def _next_security(self) -> dict[str, Any] | None:
        with self.agent.connect() as connection:
            row = connection.execute(
                "SELECT * FROM scheduled_jobs WHERE kind = 'security' AND status = 'SCHEDULED' ORDER BY job_id LIMIT 1"
            ).fetchone()
        return dict(row) if row else None


def _parse_expires(worker: Stage47DWorker) -> datetime:
    from app.services.stage47_worker import _parse

    return _parse(worker.campaign()["expires_at"])


def _parse_started(worker: Stage47DWorker) -> datetime:
    from app.services.stage47_worker import _parse

    return _parse(worker.campaign()["started_at"])
