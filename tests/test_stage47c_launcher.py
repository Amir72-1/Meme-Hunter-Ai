"""Stage 47C launcher. Mock providers and subprocesses only. The genuine campaign is not started."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.stage47_continuous_agent import authoritative_attempt_count as runtime_attempt_count
from app.services.stage47_continuous_agent import isolated_stage47_dir
from app.services.stage47_worker import MockTransport, allowed_request
from app.services.stage47c_reliability import (
    STAGE47C_AUTHORIZATION,
    campaign_manifest_47c,
    dispatch_stage47c_campaign,
    helius_rpc_url,
    isolated_stage47c_dir,
    prepare_stage47c_pilot,
)
from app.services.stage47c_worker import Stage47CWorker
from tools.stage47c_worker import worker_argv

PROJECT = Path(__file__).resolve().parents[1]
EXPECTED_SHA = "27f45bb7f6f8dc28e78b006c041d209d3327d64894ce5e4c0de372e437f29c6f"
KEY = "stage47c-test-key-not-real"
PHRASE = STAGE47C_AUTHORIZATION


@pytest.fixture(autouse=True)
def _offline_disk_above_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.stage47_continuous_agent.free_disk_bytes", lambda _path: 3 * 1024 * 1024 * 1024)


@pytest.fixture(autouse=True)
def _preserve_recorded_campaigns() -> None:
    recorded = {
        isolated_stage47c_dir() / "request_ledger.json": None,
        isolated_stage47c_dir() / "campaign_manifest.json": None,
        isolated_stage47_dir() / "request_ledger.json": None,
    }
    for path in recorded:
        recorded[path] = path.read_bytes()
    database = isolated_stage47_dir() / "stage47.db"
    stamp = database.stat().st_mtime_ns
    campaign = isolated_stage47c_dir() / "stage47.db"
    campaign_stamp = (campaign.stat().st_mtime_ns, campaign.stat().st_size)
    yield
    for path, payload in recorded.items():
        assert path.read_bytes() == payload
    assert database.stat().st_mtime_ns == stamp
    assert (campaign.stat().st_mtime_ns, campaign.stat().st_size) == campaign_stamp


def _env(root: Path, **extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in {"MHA_AUDIT_READONLY", "DATABASE_URL", "HELIUS_API_KEY"}}
    env["PYTHONPATH"] = str(PROJECT)
    env["STAGE47C_ALLOW_TEST_ROOT"] = "1"
    env["STAGE47C_ROOT"] = str(root)
    env["HELIUS_API_KEY"] = KEY
    env.update(extra)
    return env


def _run(root: Path, *args: str, env: dict[str, str] | None = None, timeout: int = 40) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tools.stage47c_worker", *args],
        cwd=str(PROJECT),
        env=env or _env(root),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _prepare(root: Path) -> None:
    prepare_stage47c_pilot(root)


def _deadline(status: dict) -> int:
    started = datetime.fromisoformat(status["started_at"])
    expires = datetime.fromisoformat(status["expires_at"])
    return int((expires - started).total_seconds())


def test_contract_hash_and_launch_arguments_do_not_carry_the_key() -> None:
    assert campaign_manifest_47c()["manifest_sha256"] == EXPECTED_SHA
    argv = worker_argv(PHRASE, execute_live=True, mock=False)
    rendered = " ".join(argv)
    assert KEY not in rendered
    assert "api-key=" not in rendered
    assert "--execute-live" in argv
    assert allowed_request("solana_rpc", "POST", "https://mainnet.helius-rpc.com/?api-key=example", "getAccountInfo") is True
    assert allowed_request("solana_rpc", "POST", "https://example.test/?api-key=example", "getAccountInfo") is False


def test_gates_reject_bad_phrase_hash_ledger_disk_and_missing_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "pilot"
    _prepare(root)
    monkeypatch.setenv("HELIUS_API_KEY", KEY)
    with pytest.raises(RuntimeError, match="CONFIRMATION_PHRASE_MISMATCH"):
        dispatch_stage47c_campaign("CONFIRM_STAGE47C_TWO_HOUR_RELIABILITY_PILOT", operator_action=True, allow_network=False, root=root)
    with pytest.raises(RuntimeError, match="OPERATOR_ACTION_REQUIRED"):
        dispatch_stage47c_campaign(PHRASE, operator_action=False, allow_network=False, root=root)
    with pytest.raises(RuntimeError, match="MANIFEST_MISMATCH"):
        dispatch_stage47c_campaign(PHRASE, operator_action=True, manifest_sha="0" * 64, allow_network=False, root=root)
    monkeypatch.setattr("app.services.stage47_continuous_agent.free_disk_bytes", lambda _path: 1)
    with pytest.raises(RuntimeError, match="LOW_DISK_SPACE"):
        dispatch_stage47c_campaign(PHRASE, operator_action=True, allow_network=False, root=root)
    monkeypatch.setattr("app.services.stage47_continuous_agent.free_disk_bytes", lambda _path: 3 * 1024 * 1024 * 1024)
    monkeypatch.setattr("app.services.stage47_continuous_agent.authoritative_attempt_count", runtime_attempt_count)
    connection = sqlite3.connect(root / "stage47.db")
    connection.execute("CREATE TABLE ledger_calls (call_id TEXT PRIMARY KEY)")
    connection.execute("INSERT INTO ledger_calls VALUES ('spent')")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="LEDGER_ALREADY_USED"):
        dispatch_stage47c_campaign(PHRASE, operator_action=True, allow_network=False, root=root)
    monkeypatch.delenv("HELIUS_API_KEY")
    fresh = tmp_path / "fresh"
    _prepare(fresh)
    with pytest.raises(RuntimeError, match="HELIUS_API_KEY_MISSING"):
        dispatch_stage47c_campaign(PHRASE, operator_action=True, allow_network=True, root=fresh)


def test_duplicate_reservation_keeps_deadline_and_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HELIUS_API_KEY", KEY)
    root = tmp_path / "pilot"
    _prepare(root)
    worker = Stage47CWorker(root, MockTransport(lambda *_args: {"status": 200, "body": {"data": [], "included": []}}), mock=True)
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    worker.arm(PHRASE, operator_action=True, manifest_sha=EXPECTED_SHA, clock=now)
    expires = worker.campaign()["expires_at"]
    assert _deadline(worker.campaign()) == 7200
    assert worker.agent.status()["budgets_remaining"]["gecko"] == 24
    assert worker.agent.status()["budgets_remaining"]["solana_rpc"] == 16
    assert worker.agent.status()["budgets_remaining"]["news_rss"] == 24
    assert worker.agent.status()["budgets_remaining"]["social"] == 0
    worker.agent.start(clock=now)
    from app.services.stage46_gecko_discovery import NEW_POOLS_URL

    first = worker._dispatch("discover-0", provider="gecko", method="GET", purpose="discover-0", url=NEW_POOLS_URL, rpc_method=None, clock=now)
    second = worker._dispatch("discover-0-again", provider="gecko", method="GET", purpose="discover-0", url=NEW_POOLS_URL, rpc_method=None, clock=now)
    assert int(first["status"]) == 200
    assert second["status"] == "DUPLICATE"
    assert worker.campaign()["expires_at"] == expires
    with worker.agent.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0] == 1
    assert KEY not in (root / "worker.log").read_text(encoding="utf-8")
    assert "api-key=" not in (root / "evidence" / "discover-0.json").read_text(encoding="utf-8")


def test_launcher_commands_and_supervised_restart(tmp_path: Path) -> None:
    root = tmp_path / "pilot"
    _prepare(root)
    blocked = _run(root, "preflight", env=_env(root, HELIUS_API_KEY=""))
    assert blocked.returncode == 2
    assert "HELIUS_API_KEY_MISSING" in blocked.stdout
    assert KEY not in blocked.stdout
    assert not (root / "stage47.db").exists()

    ready = _run(root, "preflight")
    assert ready.returncode == 0, ready.stderr
    assert json.loads(ready.stdout)["readiness"] == "READY"
    assert KEY not in ready.stdout

    wrong = _run(root, "authorize", "--confirm", "NOPE")
    assert wrong.returncode == 2
    assert "CONFIRMATION_PHRASE_MISMATCH" in wrong.stdout
    assert not (root / "stage47.db").exists()

    low_disk = _run(root, "preflight", env=_env(root, STAGE47_MIN_FREE_DISK_BYTES="999999999999999"))
    assert low_disk.returncode == 2
    assert "LOW_DISK_SPACE" in low_disk.stdout

    authorized = _run(root, "authorize", "--confirm", PHRASE)
    assert authorized.returncode == 0, authorized.stderr
    armed = json.loads(authorized.stdout)
    assert armed["authorized"] is True
    assert armed["orders_enabled"] is False
    assert armed["requests_sent"] == 0
    assert KEY not in authorized.stdout
    ledger = json.loads((root / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["dispatched"] is True
    assert ledger["attempt_count"] == 0
    assert ledger["live_http"] is False

    status = json.loads(_run(root, "status").stdout)
    assert status["campaign_id"] == "stage47c-two-hour-reliability-pilot"
    assert status["orders_enabled"] is False
    assert status["mode"] == "PAPER_ONLY"
    assert _deadline(status) == 7200
    assert status["budgets_remaining"]["gecko"] == 24
    expires = status["expires_at"]

    refused = _run(isolated_stage47_dir(), "preflight", env=_env(isolated_stage47_dir()))
    assert refused.returncode == 2
    assert "EXISTING_CAMPAIGN_SUPERVISION_DISABLED" in refused.stdout

    finished = _run(root, "run", "--mock", "--confirm", PHRASE, env=_env(root, STAGE47C_MOCK_STOP_AFTER_RESERVE="1"))
    assert finished.returncode == 0, finished.stderr + finished.stdout
    after = json.loads(_run(root, "status").stdout)
    assert after["expires_at"] == expires
    assert after["budgets_used"]["gecko"] == 1
    assert after["budgets_remaining"]["gecko"] == 23
    assert after["stop_reason"] == "graceful"
    assert after["orders_enabled"] is False
    logs = _run(root, "logs")
    assert logs.returncode == 0
    assert KEY not in logs.stdout
    assert "api-key=" not in logs.stdout
    for path in (root / "evidence").glob("*.json"):
        assert KEY not in path.read_text(encoding="utf-8")

    stopped = _run(root, "emergency-stop")
    assert stopped.returncode == 0, stopped.stderr
    assert json.loads(stopped.stdout)["worker_state"] == "EMERGENCY_STOP"
    blocked_run = _run(root, "run", "--mock", "--confirm", PHRASE)
    assert blocked_run.returncode == 2
    assert "EMERGENCY_STOP" in blocked_run.stdout
    assert json.loads(_run(root, "status").stdout)["budgets_used"]["gecko"] == 1


def test_crash_restart_preserves_deadline_budget_and_cooldown(tmp_path: Path) -> None:
    root = tmp_path / "pilot"
    _prepare(root)
    crashed = _run(root, "run", "--mock", "--confirm", PHRASE, env=_env(root, STAGE47C_MOCK_CRASH_AFTER_RESERVE="1", STAGE47C_MOCK_STATUS="429"))
    assert crashed.returncode != 0, crashed.stdout
    connection = sqlite3.connect(root / "stage47.db")
    expires = connection.execute("SELECT expires_at FROM campaign WHERE id = 1").fetchone()[0]
    started = connection.execute("SELECT started_at FROM campaign WHERE id = 1").fetchone()[0]
    count = connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0]
    cooldowns = [f"{method}={until}" for method, until in connection.execute("SELECT method, cooldown_until FROM rate_limits WHERE circuit = 'OPEN' ORDER BY method")]
    connection.close()
    assert int((datetime.fromisoformat(expires) - datetime.fromisoformat(started)).total_seconds()) == 7200
    assert count == 1
    assert cooldowns
    proof = tmp_path / "proof.json"
    supervised = _run(
        root,
        "supervise",
        "--once",
        "--mock",
        "--confirm",
        PHRASE,
        env=_env(root, STAGE47C_MOCK_RESUME_ONLY="1", STAGE47C_MOCK_PROOF=str(proof)),
    )
    assert supervised.returncode == 0, supervised.stderr + (root / "worker.log").read_text(encoding="utf-8")
    decision = json.loads(supervised.stdout)
    assert decision["restarted"] is True
    assert decision["restart_count"] == 1
    assert decision["deadline_preserved"] is True
    assert decision["budget_rows_preserved"] is True
    saved = json.loads(proof.read_text(encoding="utf-8"))
    assert saved["expires_at"] == expires
    assert saved["ledger_calls"] == count
    assert saved["cooldowns"] == cooldowns
    assert saved["key_present"] is True
    assert KEY not in proof.read_text(encoding="utf-8")
    assert KEY not in supervised.stdout
    connection = sqlite3.connect(root / "stage47.db")
    assert connection.execute("SELECT expires_at FROM campaign WHERE id = 1").fetchone()[0] == expires
    assert connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0] == count
    connection.close()


def test_restart_limit_and_concurrent_launch_are_rejected(tmp_path: Path) -> None:
    limited = tmp_path / "limited"
    _prepare(limited)
    assert _run(limited, "authorize", "--confirm", PHRASE).returncode == 0
    connection = sqlite3.connect(limited / "stage47.db")
    connection.execute("UPDATE campaign SET worker_state = 'RUNNING', stop_reason = NULL WHERE id = 1")
    connection.execute(
        "INSERT INTO worker_lock(id, owner_pid, owner_token, acquired_at) VALUES (1, 999999, 'primary', '2026-11-29T00:00:00+00:00')"
    )
    connection.execute("CREATE TABLE IF NOT EXISTS supervisor_state (id INTEGER PRIMARY KEY CHECK (id = 1), restart_count INTEGER NOT NULL, updated_at TEXT)")
    connection.execute("INSERT INTO supervisor_state(id, restart_count, updated_at) VALUES (1, 3, '2026-11-29T00:00:00+00:00')")
    connection.commit()
    expires = connection.execute("SELECT expires_at FROM campaign WHERE id = 1").fetchone()[0]
    connection.close()
    proof = tmp_path / "unused-proof.json"
    decision = _run(
        limited,
        "supervise",
        "--once",
        "--mock",
        "--confirm",
        PHRASE,
        env=_env(limited, STAGE47C_MOCK_RESUME_ONLY="1", STAGE47C_MOCK_PROOF=str(proof)),
    )
    assert decision.returncode == 0, decision.stderr
    body = json.loads(decision.stdout)
    assert body["restarted"] is False
    assert body["reason"] == "RESTART_LIMIT"
    assert not proof.exists()
    connection = sqlite3.connect(limited / "stage47.db")
    assert connection.execute("SELECT expires_at FROM campaign WHERE id = 1").fetchone()[0] == expires
    assert connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0] == 0
    connection.close()

    root = tmp_path / "shared"
    _prepare(root)
    holder = subprocess.Popen(
        [sys.executable, "-m", "tools.stage47c_worker", "run", "--mock", "--confirm", PHRASE],
        cwd=str(PROJECT),
        env=_env(root, STAGE47C_MOCK_HOLD_LOCK="1"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.time() + 25
        locked = False
        while time.time() < deadline:
            if holder.poll() is not None:
                break
            if (root / "stage47.db").is_file():
                connection = sqlite3.connect(root / "stage47.db")
                try:
                    row = connection.execute("SELECT owner_pid FROM worker_lock WHERE id = 1").fetchone()
                except sqlite3.OperationalError:
                    row = None
                connection.close()
                if row:
                    locked = True
                    break
            time.sleep(0.05)
        stdout, stderr = holder.communicate() if holder.poll() is not None else ("", "")
        assert locked, f"holder did not acquire the lock\n{stdout}\n{stderr}"
        rival = _run(root, "run", "--mock", "--confirm", PHRASE)
        assert rival.returncode == 2
        assert "WORKER_LOCK_HELD" in rival.stdout
    finally:
        (root / "release-lock").write_text("1", encoding="utf-8")
        holder.wait(timeout=20)
