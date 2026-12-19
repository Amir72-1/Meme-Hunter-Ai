import hashlib
import json
import sqlite3
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services.stage49a4_runner import _FORBIDDEN_RPC, _now_text
from app.services.stage49b_launcher import (
    STAGE49B4_PHRASE,
    STAGE49B6_CAMPAIGN_ID,
    STAGE49B6_DATABASE,
    STAGE49B6_LEDGER,
    STAGE49B6_PHRASE,
    _repository_root,
    _source_revision,
    authorize_stage49b6,
    final_stage49b4_manifest,
    final_stage49b6_manifest,
    launch_stage49b6_prepared,
    prepare_stage49b6,
    run_stage49b6_worker,
)
from tools.stage49b_launcher import main

PREPARE_AT = datetime(2026, 12, 15, 20, 58, 50, tzinfo=timezone.utc)
LAUNCH_AT = datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)
EXPIRES_AT = LAUNCH_AT + timedelta(seconds=7200)
LATE = PREPARE_AT + timedelta(days=1)
MANIFEST_HASH = "ea133d1b83c463c26fc39a9f59a8f4a8cedc92324c659dad78b30a1afcf3e12a"
CLEAN_REVISION = "a" * 40


def _fingerprint(path: Path):
    if not path.exists():
        return None
    info = path.stat()
    return (info.st_size, info.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())


def _install_git(
    monkeypatch: pytest.MonkeyPatch,
    *,
    branch: str = "main",
    revision: str = CLEAN_REVISION,
    status: str = "",
    failed: bool = False,
    error: BaseException | None = None,
) -> None:
    def run(args, **_kwargs):
        if error is not None:
            raise error
        if failed:
            return subprocess.CompletedProcess(args, 1, "", "git failed")
        if args[:2] == ["git", "rev-parse"] and "--abbrev-ref" in args:
            return subprocess.CompletedProcess(args, 0, f"{branch}\n", "")
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, f"{revision}\n", "")
        if args[:2] == ["git", "status"]:
            return subprocess.CompletedProcess(args, 0, status, "")
        raise AssertionError(args)

    monkeypatch.setattr("app.services.stage49b_launcher.subprocess.run", run)


@pytest.fixture(autouse=True)
def clean_committed_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_git(monkeypatch)


@pytest.fixture(autouse=True)
def official_files_stay_unchanged():
    root = _repository_root()
    prepared = _fingerprint(root / STAGE49B6_DATABASE)
    historical = _fingerprint(root / "data/stage49b4_offline/prospective.db")
    ledger = _fingerprint(root / STAGE49B6_LEDGER)
    yield
    assert _fingerprint(root / STAGE49B6_DATABASE) == prepared
    assert _fingerprint(root / "data/stage49b4_offline/prospective.db") == historical
    assert _fingerprint(root / STAGE49B6_LEDGER) == ledger


def _prepare(database: Path) -> None:
    prepare_stage49b6(
        phrase=STAGE49B6_PHRASE,
        manifest_hash=MANIFEST_HASH,
        database=database,
        now=PREPARE_AT,
        isolated_test_database=True,
    )


def _authorize(database: Path, ledger: Path) -> None:
    authorize_stage49b6(
        phrase=STAGE49B6_PHRASE,
        manifest_hash=MANIFEST_HASH,
        campaign_id=STAGE49B6_CAMPAIGN_ID,
        database=database,
        ledger_path=ledger,
        now=PREPARE_AT,
        isolated_test_database=True,
    )


def _launch(database: Path, ledger: Path) -> dict:
    return launch_stage49b6_prepared(
        phrase=STAGE49B6_PHRASE,
        manifest_hash=MANIFEST_HASH,
        campaign_id=STAGE49B6_CAMPAIGN_ID,
        database=database,
        ledger_path=ledger,
        confirm_launch=True,
        now=LAUNCH_AT,
        isolated_test_database=True,
    )


def _launched(tmp_path: Path) -> tuple[Path, Path]:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _authorize(database, ledger)
    _launch(database, ledger)
    return database, ledger


def _connect(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    return connection


def _campaign(database: Path) -> sqlite3.Row:
    connection = _connect(database)
    row = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
    connection.close()
    return row


def _count(database: Path, table: str) -> int:
    connection = _connect(database)
    count = int(connection.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
    connection.close()
    return count


def _jobs(database: Path) -> list[tuple[str, str]]:
    connection = _connect(database)
    rows = connection.execute("SELECT job_key, status FROM jobs ORDER BY job_key").fetchall()
    connection.close()
    return [(row["job_key"], row["status"]) for row in rows]


def _cash(database: Path) -> str:
    connection = _connect(database)
    cash = connection.execute("SELECT cash FROM portfolio WHERE id = 1").fetchone()["cash"]
    connection.close()
    return cash


def _empty(spec: dict) -> dict:
    return {"status": 200, "body": {}, "headers": {}}


def _once(database: Path, ledger: Path, **overrides) -> dict:
    stop = {"value": False}

    def sleeper(_seconds: float) -> None:
        stop["value"] = True

    overrides.setdefault("shutdown_requested", lambda: stop["value"])
    overrides.setdefault("sleeper", sleeper)
    return _run(database, ledger, **overrides)


def _run(database: Path, ledger: Path, **overrides) -> dict:
    arguments = {
        "campaign_id": STAGE49B6_CAMPAIGN_ID,
        "manifest_hash": MANIFEST_HASH,
        "database": database,
        "ledger_path": ledger,
        "isolated_test_database": True,
        "transport": _empty,
        "clock": lambda: LAUNCH_AT,
        "sleeper": lambda _seconds: None,
        "shutdown_requested": lambda: True,
    }
    arguments.update(overrides)
    return run_stage49b6_worker(**arguments)


def _worker_args(database: Path, ledger: Path) -> list[str]:
    return [
        "--run-worker",
        "--campaign",
        STAGE49B6_CAMPAIGN_ID,
        "--manifest-hash",
        MANIFEST_HASH,
        "--database",
        str(database),
        "--ledger",
        str(ledger),
        "--phrase",
        STAGE49B6_PHRASE,
    ]


def test_dirty_tracked_worktree_refuses_authorization_and_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    before = database.read_bytes()
    _install_git(monkeypatch, status=" M app/services/stage49b_launcher.py\n")
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _authorize(database, ledger)
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _source_revision()
    assert not ledger.exists()
    assert database.read_bytes() == before


def test_untracked_source_refuses_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _authorize(database, ledger)
    _install_git(monkeypatch, status="?? tests/test_stage49b6_worker.py\n")
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _launch(database, ledger)
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert _campaign(database)["state"] == "PREPARED"
    assert _count(database, "jobs") == 0


def test_clean_committed_revision_is_recorded(tmp_path: Path) -> None:
    assert _source_revision() == CLEAN_REVISION
    database, ledger = _launched(tmp_path)
    stored = json.loads(ledger.read_text(encoding="utf-8"))
    assert stored["revision"] == CLEAN_REVISION
    assert stored["state"] == "LAUNCHED"
    assert _campaign(database)["state"] == "RUNNING"


def test_git_inspection_failure_refuses_the_revision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _install_git(monkeypatch, failed=True)
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _authorize(database, ledger)
    _install_git(monkeypatch, error=OSError("git missing"))
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _source_revision()
    _install_git(monkeypatch, branch="feature")
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _authorize(database, ledger)
    assert not ledger.exists()


def test_worker_rejects_a_missing_or_invalid_ledger(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_MISSING"):
        _run(database, ledger)
    _authorize(database, ledger)
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_INVALID"):
        _run(database, ledger)
    ledger.write_text("{", encoding="utf-8")
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_INVALID"):
        _run(database, ledger)
    assert _campaign(database)["state"] == "PREPARED"
    assert _count(database, "jobs") == 0


def test_worker_rejects_the_wrong_database_campaign_and_manifest(tmp_path: Path) -> None:
    original, ledger = _launched(tmp_path)
    other = tmp_path / "other.db"
    other_ledger = tmp_path / "other.json"
    _prepare(other)
    _authorize(other, other_ledger)
    _launch(other, other_ledger)
    with pytest.raises(RuntimeError, match="DATABASE_NOT_AUTHORIZED"):
        _run(other, ledger)
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        _run(original, ledger, campaign_id="stage49b4-prospective-paper")
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _run(original, ledger, manifest_hash=final_stage49b4_manifest()["manifest_sha256"])
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _run(original, ledger, manifest_hash="0" * 64)
    assert _jobs(original) == [
        ("discover-0", "SCHEDULED"),
        ("news-0", "SCHEDULED"),
        ("news-1", "SCHEDULED"),
        ("news-2", "SCHEDULED"),
        ("news-3", "SCHEDULED"),
    ]
    assert _count(other, "provider_calls") == 0


def test_worker_rejects_prepared_stopped_and_expired_books(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    connection = _connect(database)
    connection.execute("UPDATE campaign SET state = 'PREPARED'")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="DATABASE_STATE_REJECTED"):
        _run(database, ledger)
    connection = _connect(database)
    connection.execute("UPDATE campaign SET state = 'STOPPED'")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="CAMPAIGN_NOT_RUNNING"):
        _run(database, ledger)
    connection = _connect(database)
    connection.execute("UPDATE campaign SET state = 'EXPIRED'")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="CAMPAIGN_EXPIRED"):
        _run(database, ledger)
    assert _count(database, "provider_calls") == 0
    assert _count(database, "orders") == 0


def test_running_worker_starts_paper_only_and_releases_its_lock(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    seen = []
    calls = []

    def transport(spec: dict) -> dict:
        calls.append(spec)
        return _empty(spec)

    result = _once(database, ledger, transport=transport, echo=seen.append)
    assert result["paper_only"] is True
    assert result["mode"] == "PAPER_ONLY"
    assert result["outcome"] == "shutdown"
    assert result["ticks"] == 1
    assert result["worker_running"] is False
    assert result["orders_enabled"] is False
    assert result["wallet_connected"] is False
    assert result["activated"] is False
    assert result["virtual_cash"] == "100"
    assert result["open_positions"] == 0
    assert result["orders"] == 0
    assert result["started_at"] == _now_text(LAUNCH_AT)
    assert result["expires_at"] == _now_text(EXPIRES_AT)
    assert seen and seen[0]["paper_only"] is True and seen[0]["worker_running"] is True
    assert calls
    assert _count(database, "worker_lock") == 0
    assert json.loads(ledger.read_text(encoding="utf-8"))["worker_started"] is False


def test_duplicate_worker_does_not_take_the_lock(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    held = threading.Event()
    release = threading.Event()
    first_error: list[BaseException] = []

    def first() -> None:
        try:
            run_stage49b6_worker(
                campaign_id=STAGE49B6_CAMPAIGN_ID,
                manifest_hash=MANIFEST_HASH,
                database=database,
                ledger_path=ledger,
                isolated_test_database=True,
                transport=_empty,
                clock=lambda: LAUNCH_AT,
                sleeper=lambda _seconds: held.set() or release.wait(10),
                shutdown_requested=release.is_set,
            )
        except BaseException as exc:
            first_error.append(exc)
            held.set()

    thread = threading.Thread(target=first)
    thread.start()
    assert held.wait(10)
    try:
        with pytest.raises(RuntimeError, match="WORKER_LOCK_HELD"):
            _once(database, ledger)
    finally:
        release.set()
        thread.join(10)
    assert not thread.is_alive()
    assert first_error == []
    connection = _connect(database)
    assert connection.execute("SELECT COUNT(*) AS n FROM worker_lock").fetchone()["n"] == 0
    connection.close()


def test_stale_lock_is_recovered_by_the_existing_fence(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    connection = _connect(database)
    connection.execute(
        "INSERT INTO worker_lock (id, token, heartbeat, epoch) VALUES (1, 'stale-token', ?, 4)",
        (_now_text(LAUNCH_AT - timedelta(seconds=31)),),
    )
    connection.commit()
    connection.close()
    result = _once(database, ledger)
    assert result["ticks"] == 1
    assert result["worker_running"] is False
    assert _count(database, "worker_lock") == 0
    assert _count(database, "provider_calls") == 2


def test_graceful_shutdown_and_keyboard_interrupt_release_the_lock(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    stopped = _run(database, ledger)
    assert stopped["outcome"] == "shutdown"
    assert stopped["ticks"] == 0
    assert _jobs(database) == [
        ("discover-0", "SCHEDULED"),
        ("news-0", "SCHEDULED"),
        ("news-1", "SCHEDULED"),
        ("news-2", "SCHEDULED"),
        ("news-3", "SCHEDULED"),
    ]
    assert _count(database, "worker_lock") == 0

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    interrupted = _run(database, ledger, shutdown_requested=lambda: False, sleeper=interrupt)
    assert interrupted["outcome"] == "shutdown"
    assert interrupted["ticks"] == 1
    assert interrupted["worker_running"] is False
    assert _count(database, "worker_lock") == 0


def test_restart_does_not_duplicate_jobs_or_extend_the_deadline(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    started = _campaign(database)["started_at"]
    expires = _campaign(database)["expires_at"]
    first = _once(database, ledger)
    after_first = _jobs(database)
    second = _once(database, ledger)
    assert first["ticks"] == 1
    assert second["ticks"] == 1
    assert after_first == _jobs(database)
    assert _jobs(database).count(("discover-0", "COMPLETED")) == 1
    assert _campaign(database)["started_at"] == started
    assert _campaign(database)["expires_at"] == expires
    assert expires == _now_text(EXPIRES_AT)
    connection = _connect(database)
    gecko = connection.execute("SELECT consumed FROM budgets WHERE provider = 'gecko'").fetchone()["consumed"]
    connection.close()
    assert gecko == 1
    assert _cash(database) == "100"
    assert _count(database, "orders") == 0
    assert _count(database, "fills") == 0


def test_expiry_stops_without_moving_the_deadline_or_inventing_fills(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    calls = []
    result = _run(
        database,
        ledger,
        clock=lambda: EXPIRES_AT,
        shutdown_requested=lambda: False,
        transport=lambda spec: calls.append(spec) or _empty(spec),
    )
    assert result["outcome"] == "expired"
    assert result["state"] == "EXPIRED"
    assert result["stop_reason"] == "deadline"
    assert result["ticks"] == 1
    assert result["expires_at"] == _now_text(EXPIRES_AT)
    assert result["started_at"] == _now_text(LAUNCH_AT)
    assert calls == []
    assert result["orders"] == 0
    assert result["open_positions"] == 0
    assert result["virtual_cash"] == "100"
    assert _count(database, "fills") == 0
    assert _count(database, "worker_lock") == 0


def test_emergency_stop_blocks_the_worker(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    connection = _connect(database)
    connection.execute("UPDATE campaign SET emergency_stop = 1 WHERE id = 1")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="CAMPAIGN_NOT_RUNNING"):
        _run(database, ledger, shutdown_requested=lambda: False)
    connection = _connect(database)
    connection.execute("UPDATE campaign SET emergency_stop = 0 WHERE id = 1")
    connection.commit()
    connection.close()

    def stop_during_pause(_seconds: float) -> None:
        paused = _connect(database)
        paused.execute(
            "UPDATE campaign SET emergency_stop = 1, state = 'STOPPED', stop_reason = 'operator' WHERE id = 1"
        )
        paused.commit()
        paused.close()

    result = _run(database, ledger, shutdown_requested=lambda: False, sleeper=stop_during_pause)
    assert result["outcome"] == "emergency_stop"
    assert result["ticks"] == 1
    assert result["state"] == "STOPPED"
    assert result["orders_enabled"] is False
    assert _count(database, "worker_lock") == 0
    assert _count(database, "orders") == 0


def test_provider_failure_schedules_one_retry_and_does_not_fabricate_a_fill(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    calls = []

    def transport(spec: dict) -> dict:
        calls.append(dict(spec))
        if spec.get("provider") == "gecko":
            return {"status": 503, "body": {}, "headers": {}}
        return _empty(spec)

    failed = _once(database, ledger, transport=transport)
    assert failed["orders"] == 0
    assert failed["open_positions"] == 0
    assert failed["virtual_cash"] == "100"
    assert ("discover-0", "FAILED") in _jobs(database)
    assert ("discover-1", "SCHEDULED") in _jobs(database)
    assert _jobs(database).count(("discover-0", "FAILED")) == 1
    retried = _once(database, ledger, clock=lambda: LAUNCH_AT + timedelta(seconds=600))
    assert ("discover-0", "FAILED") in _jobs(database)
    assert ("discover-1", "COMPLETED") in _jobs(database)
    assert retried["orders"] == 0
    assert _count(database, "fills") == 0
    assert _count(database, "positions") == 0
    assert _cash(database) == "100"
    assert all(spec.get("rpc_method") not in _FORBIDDEN_RPC for spec in calls)
    assert all(spec.get("method") == "GET" for spec in calls)
    assert _campaign(database)["expires_at"] == _now_text(EXPIRES_AT)


def test_budget_exhaustion_sends_nothing(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    connection = _connect(database)
    connection.execute("UPDATE budgets SET consumed = maximum WHERE provider IN ('gecko', 'news_rss')")
    connection.commit()
    before = {
        row["provider"]: row["consumed"]
        for row in connection.execute("SELECT provider, consumed FROM budgets")
    }
    connection.close()
    calls = []
    result = _once(database, ledger, transport=lambda spec: calls.append(spec) or _empty(spec))
    connection = _connect(database)
    after = {row["provider"]: row["consumed"] for row in connection.execute("SELECT provider, consumed FROM budgets")}
    connection.close()
    assert calls == []
    assert after == before
    assert result["orders"] == 0
    assert result["virtual_cash"] == "100"
    assert result["expires_at"] == _now_text(EXPIRES_AT)
    assert _count(database, "fills") == 0


def test_worker_command_rejects_the_wrong_invocation_and_reports_paper_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    captured = {}

    def fake(**kwargs):
        captured.update(kwargs)
        return {
            "mode": "PAPER_ONLY",
            "paper_only": True,
            "outcome": "shutdown",
            "ticks": 0,
            "virtual_cash": "100",
            "open_positions": 0,
            "orders": 0,
            "state": "RUNNING",
        }

    def legacy(**_kwargs):
        raise AssertionError("legacy campaign runner")

    monkeypatch.setattr("tools.stage49b_launcher.run_stage49b6_worker", fake)
    monkeypatch.setattr("tools.stage49b_launcher.launch_operator_campaign", legacy)
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main(["--run-worker", "--launch", *_worker_args(database, ledger)[1:]])
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main(["--run-worker", "--campaign", "stage49b4-prospective-paper", "--manifest-hash", MANIFEST_HASH, "--database", str(database), "--ledger", str(ledger)])
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main(["--run-worker", "--phrase", STAGE49B4_PHRASE, "--campaign", STAGE49B6_CAMPAIGN_ID, "--manifest-hash", MANIFEST_HASH, "--database", str(database), "--ledger", str(ledger)])
    with pytest.raises(SystemExit, match="MANIFEST_HASH_MISMATCH"):
        main(["--run-worker", "--campaign", STAGE49B6_CAMPAIGN_ID, "--manifest-hash", "0" * 64, "--database", str(database), "--ledger", str(ledger)])
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main(["--run-worker", "--campaign", STAGE49B6_CAMPAIGN_ID, "--manifest-hash", MANIFEST_HASH, "--database", str(database)])
    assert captured == {}
    main(_worker_args(database, ledger))
    output = capsys.readouterr().out
    assert "PAPER_ONLY" in output
    assert captured["campaign_id"] == STAGE49B6_CAMPAIGN_ID
    assert captured["manifest_hash"] == MANIFEST_HASH
    assert captured["database"] == database
    assert captured["ledger_path"] == ledger
    assert "isolated_test_database" not in captured
    assert "transport" not in captured


def test_a_different_revision_cannot_run_the_launched_campaign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database, ledger = _launched(tmp_path)
    _install_git(monkeypatch, revision="b" * 40)
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _run(database, ledger)
    assert _count(database, "provider_calls") == 0
    assert _campaign(database)["expires_at"] == _now_text(EXPIRES_AT)


def test_preparation_does_not_create_an_already_expired_campaign(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    before = database.read_bytes()
    campaign = _campaign(database)
    assert campaign["state"] == "PREPARED"
    assert campaign["started_at"] == campaign["expires_at"] == _now_text(PREPARE_AT)
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_MISSING"):
        _run(database, ledger, clock=lambda: LATE)
    assert database.read_bytes() == before
    assert _campaign(database)["state"] == "PREPARED"


def test_authorization_does_not_consume_campaign_runtime(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    before = database.read_bytes()
    authorize_stage49b6(
        phrase=STAGE49B6_PHRASE,
        manifest_hash=MANIFEST_HASH,
        campaign_id=STAGE49B6_CAMPAIGN_ID,
        database=database,
        ledger_path=ledger,
        now=LATE,
        isolated_test_database=True,
    )
    assert database.read_bytes() == before
    record = json.loads(ledger.read_text(encoding="utf-8"))
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert record["expires_at"] is None
    assert record["launched_at"] is None
    with pytest.raises(RuntimeError, match="LAUNCH_NOT_CONFIRMED"):
        launch_stage49b6_prepared(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=MANIFEST_HASH,
            campaign_id=STAGE49B6_CAMPAIGN_ID,
            database=database,
            ledger_path=ledger,
            confirm_launch=False,
            now=LATE,
            isolated_test_database=True,
        )
    assert database.read_bytes() == before
    assert _campaign(database)["state"] == "PREPARED"


def test_a_later_launch_receives_the_full_duration(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _authorize(database, ledger)
    result = launch_stage49b6_prepared(
        phrase=STAGE49B6_PHRASE,
        manifest_hash=MANIFEST_HASH,
        campaign_id=STAGE49B6_CAMPAIGN_ID,
        database=database,
        ledger_path=ledger,
        confirm_launch=True,
        now=LATE,
        isolated_test_database=True,
    )
    deadline = _now_text(LATE + timedelta(seconds=7200))
    assert result["started_at"] == _now_text(LATE)
    assert result["expires_at"] == deadline
    assert result["started_at"] != _now_text(PREPARE_AT)
    campaign = _campaign(database)
    assert campaign["state"] == "RUNNING"
    assert campaign["started_at"] == _now_text(LATE)
    assert campaign["expires_at"] == deadline
    first = _once(database, ledger, clock=lambda: LATE)
    second = _once(database, ledger, clock=lambda: LATE)
    assert first["state"] == "RUNNING"
    assert first["outcome"] == "shutdown"
    assert second["expires_at"] == first["expires_at"] == deadline
    assert second["started_at"] == first["started_at"] == _now_text(LATE)
    assert _campaign(database)["expires_at"] == deadline


def test_expiry_boundary_and_restart_cannot_revive_the_campaign(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _authorize(database, ledger)
    launch_stage49b6_prepared(
        phrase=STAGE49B6_PHRASE,
        manifest_hash=MANIFEST_HASH,
        campaign_id=STAGE49B6_CAMPAIGN_ID,
        database=database,
        ledger_path=ledger,
        confirm_launch=True,
        now=LATE,
        isolated_test_database=True,
    )
    deadline = _now_text(LATE + timedelta(seconds=7200))
    running = _once(database, ledger, clock=lambda: LATE + timedelta(seconds=7199))
    assert running["state"] == "RUNNING"
    assert running["expires_at"] == deadline
    expiry_calls: list[dict] = []
    expired = _once(
        database,
        ledger,
        clock=lambda: LATE + timedelta(seconds=7200),
        transport=lambda spec: expiry_calls.append(spec) or _empty(spec),
    )
    assert expired["outcome"] == "expired"
    assert expired["state"] == "EXPIRED"
    assert expired["stop_reason"] == "deadline"
    assert expired["expires_at"] == deadline
    assert expired["started_at"] == _now_text(LATE)
    assert expiry_calls == []
    with pytest.raises(RuntimeError, match="CAMPAIGN_EXPIRED"):
        _run(database, ledger, clock=lambda: LATE + timedelta(seconds=7201))
    campaign = _campaign(database)
    assert campaign["state"] == "EXPIRED"
    assert campaign["started_at"] == _now_text(LATE)
    assert campaign["expires_at"] == deadline
    assert _count(database, "orders") == 0
    assert _cash(database) == "100"


def test_preparation_sentinel_cannot_be_expired_by_the_worker(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    sentinel = _now_text(PREPARE_AT)
    connection = _connect(database)
    connection.execute(
        "UPDATE campaign SET state = 'RUNNING', started_at = ?, expires_at = ? WHERE id = 1",
        (sentinel, sentinel),
    )
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="CAMPAIGN_NOT_RUNNING"):
        _run(database, ledger, clock=lambda: LATE)
    campaign = _campaign(database)
    assert campaign["state"] == "RUNNING"
    assert campaign["started_at"] == campaign["expires_at"] == sentinel
    assert _count(database, "provider_calls") == 0
    assert _count(database, "orders") == 0


def test_help_documents_the_key_without_loading_dotenv(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        main(["--help"])
    assert raised.value.code == 0
    output = capsys.readouterr().out
    assert "HELIUS_API_KEY" in output
    assert "does not load .env" in output
    assert "api-key=" not in output
