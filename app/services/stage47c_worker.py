"""Stage 47C replacement worker. It never opens the spent Stage 47B directory."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.services.stage47_continuous_agent import isolated_stage47_dir
from app.services.stage47_worker import MockTransport, ResearchWorker, pid_alive
from app.services.stage47c_reliability import (
    CAMPAIGN_ID,
    DURATION_SECONDS,
    GECKO_MAX,
    NEWS_MAX,
    RPC_MAX,
    SOCIAL_MAX,
    STAGE47C_AUTHORIZATION,
    campaign_manifest_47c,
    dispatch_stage47c_campaign,
    helius_api_key,
    helius_rpc_url,
    stage47c_blockers,
)


class Stage47CWorker(ResearchWorker):
    """Paper-only worker rooted at one Stage 47C directory."""

    def __init__(self, root: Path, transport: MockTransport, *, mock: bool = False, live_execution: bool = False) -> None:
        if Path(root).resolve() == isolated_stage47_dir().resolve():
            raise RuntimeError("EXISTING_CAMPAIGN_SUPERVISION_DISABLED")
        super().__init__(root, transport)
        self.mock = mock
        self.live_execution = live_execution
        self.agent._budget_override = {"gecko": GECKO_MAX, "solana_rpc": RPC_MAX, "news_rss": NEWS_MAX, "social": SOCIAL_MAX}

    def campaign_phrase(self) -> str:
        return STAGE47C_AUTHORIZATION

    def expected_manifest_sha(self) -> str:
        return campaign_manifest_47c()["manifest_sha256"]

    def solana_endpoint(self) -> str:
        return helius_rpc_url()

    def arm(self, confirmation: str, *, operator_action: bool, manifest_sha: str, clock: datetime) -> dict[str, Any]:
        if self.root.resolve() == isolated_stage47_dir().resolve():
            raise RuntimeError("EXISTING_CAMPAIGN_SUPERVISION_DISABLED")
        if confirmation != STAGE47C_AUTHORIZATION:
            raise RuntimeError("CONFIRMATION_PHRASE_MISMATCH")
        if operator_action is not True:
            raise RuntimeError("OPERATOR_ACTION_REQUIRED")
        expected = self.expected_manifest_sha()
        if manifest_sha != expected:
            raise RuntimeError("MANIFEST_MISMATCH")
        existing = self.campaign()
        if existing and existing.get("expires_at"):
            blockers = stage47c_blockers(
                self.root,
                confirmation=confirmation,
                operator_action=True,
                manifest_sha=manifest_sha,
                resume=True,
                require_key=True,
            )
            if blockers:
                raise RuntimeError(blockers[0])
            return existing
        if not helius_api_key():
            raise RuntimeError("HELIUS_API_KEY_MISSING")
        dispatch_stage47c_campaign(confirmation, operator_action=True, manifest_sha=manifest_sha, allow_network=False, root=self.root)
        started = clock.astimezone(timezone.utc)
        expires = started + timedelta(seconds=DURATION_SECONDS)
        ledger_path = self.root / "request_ledger.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["status"] = "ARMED"
        ledger["dispatched"] = True
        ledger["live_http"] = False
        ledger["orders_enabled"] = False
        ledger_path.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
        with self.agent.connect() as connection:
            connection.execute(
                "INSERT INTO campaign(id, campaign_id, manifest_sha, authorized_at, started_at, expires_at, worker_state, stop_reason, last_heartbeat, live_execution) VALUES (1, ?, ?, ?, ?, ?, 'STOPPED', NULL, NULL, 0)",
                (CAMPAIGN_ID, manifest_sha, started.isoformat(), started.isoformat(), expires.isoformat()),
            )
            connection.commit()
        self.log(f"armed campaign={CAMPAIGN_ID} expires={expires.isoformat()}")
        return self.campaign() or {}

    def acquire_lock(self, clock: datetime, token: str = "primary") -> None:
        pid = os.getpid()
        with self.agent.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT owner_pid FROM worker_lock WHERE id = 1").fetchone()
            if row and int(row["owner_pid"]) != pid and pid_alive(int(row["owner_pid"])):
                connection.rollback()
                raise RuntimeError("WORKER_LOCK_HELD")
            connection.execute(
                "INSERT INTO worker_lock(id, owner_pid, owner_token, acquired_at) VALUES (1, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET owner_pid = excluded.owner_pid, owner_token = excluded.owner_token, acquired_at = excluded.acquired_at",
                (pid, token, clock.astimezone(timezone.utc).isoformat()),
            )
            connection.commit()
        self.lock_token = token

    def release_lock(self) -> None:
        token = getattr(self, "lock_token", None)
        if not token:
            return
        with self.agent.connect() as connection:
            connection.execute("DELETE FROM worker_lock WHERE owner_token = ? AND owner_pid = ?", (token, os.getpid()))
            connection.commit()

    def _pause_before_collection(self, now: datetime) -> bool:
        if not self.mock:
            return False
        if os.environ.get("STAGE47C_MOCK_RESUME_ONLY") == "1":
            self._write_resume_proof()
            return True
        if os.environ.get("STAGE47C_MOCK_HOLD_LOCK") == "1":
            release = self.root / "release-lock"
            deadline = time.time() + 60
            while not release.exists():
                if time.time() > deadline:
                    raise RuntimeError("LOCK_HOLD_TIMEOUT")
                time.sleep(0.05)
            return True
        return False

    def _after_provider_result(self, url: str, payload: dict[str, Any]) -> None:
        if not self.mock:
            return
        if os.environ.get("STAGE47C_MOCK_CRASH_AFTER_RESERVE") == "1":
            os._exit(1)
        if os.environ.get("STAGE47C_MOCK_STOP_AFTER_RESERVE") == "1":
            self.request_stop(datetime.now(timezone.utc), emergency=False)

    def _write_resume_proof(self) -> None:
        proof = os.environ.get("STAGE47C_MOCK_PROOF", "")
        if not proof:
            return
        row = self.campaign() or {}
        with self.agent.connect() as connection:
            count = int(connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0])
            cooldowns = [
                f"{item['method']}={item['cooldown_until']}"
                for item in connection.execute("SELECT method, cooldown_until FROM rate_limits WHERE circuit = 'OPEN' ORDER BY method")
            ]
        Path(proof).write_text(
            json.dumps(
                {
                    "expires_at": row.get("expires_at"),
                    "ledger_calls": count,
                    "cooldowns": cooldowns,
                    "key_present": helius_api_key() is not None,
                }
            ),
            encoding="utf-8",
        )
