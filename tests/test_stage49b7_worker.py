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
    HISTORICAL_CAMPAIGN_DATABASES,
    STAGE49B6_CAMPAIGN_ID,
    STAGE49B6_DATABASE,
    STAGE49B6_LEDGER,
    STAGE49B7_CAMPAIGN_ID,
    STAGE49B7_DATABASE,
    STAGE49B7_LEDGER,
    STAGE49B7_PHRASE,
    _repository_root,
    _source_revision,
    authorize_stage49b7,
    final_stage49b6_manifest,
    launch_stage49b7_prepared,
    prepare_stage49b7,
    run_stage49b7_worker,
)
from tools.stage49b_launcher import main

PREPARE_AT = datetime(2026, 12, 19, 5, 39, 59, tzinfo=timezone.utc)
LAUNCH_AT = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)
EXPIRES_AT = LAUNCH_AT + timedelta(seconds=7200)
MANIFEST_HASH = "cae1d9ae6cc8ebfeb512baa12552b0a004ec3861b1a5b37695f9e3697979bfcc"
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
) -> None:
    def run(args, **_kwargs):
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
    snapshots = {
        path: _fingerprint(root / path)
        for path in (
            STAGE49B7_DATABASE,
            STAGE49B7_LEDGER,
            STAGE49B6_DATABASE,
            STAGE49B6_LEDGER,
            "data/stage49b4_offline/prospective.db",
        )
    }
    yield
    for path, before in snapshots.items():
        assert _fingerprint(root / path) == before


def _prepare(database: Path, ledger: Path) -> None:
    prepare_stage49b7(
        phrase=STAGE49B7_PHRASE,
        manifest_hash=MANIFEST_HASH,
        database=database,
        ledger_path=ledger,
        now=PREPARE_AT,
        isolated_test_database=True,
    )


def _authorize(database: Path, ledger: Path) -> None:
    authorize_stage49b7(
        phrase=STAGE49B7_PHRASE,
        manifest_hash=MANIFEST_HASH,
        campaign_id=STAGE49B7_CAMPAIGN_ID,
        database=database,
        ledger_path=ledger,
        now=PREPARE_AT,
        isolated_test_database=True,
    )


def _launch(database: Path, ledger: Path) -> None:
    launch_stage49b7_prepared(
        phrase=STAGE49B7_PHRASE,
        manifest_hash=MANIFEST_HASH,
        campaign_id=STAGE49B7_CAMPAIGN_ID,
        database=database,
        ledger_path=ledger,
        confirm_launch=True,
        now=LAUNCH_AT,
        isolated_test_database=True,
    )


def _launched(tmp_path: Path) -> tuple[Path, Path]:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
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


def _empty(spec: dict) -> dict:
    return {"status": 200, "body": {}, "headers": {}}


def _run(database: Path, ledger: Path, **overrides) -> dict:
    arguments = {
        "campaign_id": STAGE49B7_CAMPAIGN_ID,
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
    return run_stage49b7_worker(**arguments)


def _once(database: Path, ledger: Path, **overrides) -> dict:
    stop = {"value": False}

    def sleeper(_seconds: float) -> None:
        stop["value"] = True

    overrides.setdefault("shutdown_requested", lambda: stop["value"])
    overrides.setdefault("sleeper", sleeper)
    return _run(database, ledger, **overrides)


def test_worker_without_launch_is_rejected(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_INVALID"):
        _run(database, ledger)
    _authorize(database, ledger)
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_INVALID"):
        _run(database, ledger)
    assert _campaign(database)["state"] == "PREPARED"
    assert _count(database, "jobs") == 0
    assert _count(database, "provider_calls") == 0


def test_worker_rejects_database_and_manifest_mismatch(tmp_path: Path) -> None:
    original, ledger = _launched(tmp_path)
    other = tmp_path / "other.db"
    other_ledger = tmp_path / "other.json"
    _prepare(other, other_ledger)
    _authorize(other, other_ledger)
    _launch(other, other_ledger)
    with pytest.raises(RuntimeError, match="DATABASE_NOT_AUTHORIZED"):
        _run(other, ledger)
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        _run(original, ledger, campaign_id=STAGE49B6_CAMPAIGN_ID)
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _run(original, ledger, manifest_hash=final_stage49b6_manifest()["manifest_sha256"])
    assert _count(original, "provider_calls") == 0
    assert _count(other, "provider_calls") == 0


def test_running_worker_starts_paper_only_and_releases_its_lock(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    calls = []
    result = _once(database, ledger, transport=lambda spec: calls.append(spec) or _empty(spec))
    assert result["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert result["paper_only"] is True
    assert result["outcome"] == "shutdown"
    assert result["ticks"] == 1
    assert result["worker_running"] is False
    assert result["orders_enabled"] is False
    assert result["wallet_connected"] is False
    assert result["virtual_cash"] == "100"
    assert result["orders"] == 0
    assert calls
    assert all(spec.get("rpc_method") not in _FORBIDDEN_RPC for spec in calls)
    assert _count(database, "worker_lock") == 0
    assert json.loads(ledger.read_text(encoding="utf-8"))["worker_started"] is False
    assert _campaign(database)["heartbeat"] is not None


def test_stale_lock_is_recovered_after_interruption(tmp_path: Path) -> None:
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
    assert _count(database, "fills") == 0


def test_duplicate_worker_does_not_take_the_lock(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    held = threading.Event()
    release = threading.Event()
    first_error: list[BaseException] = []

    def first() -> None:
        try:
            run_stage49b7_worker(
                campaign_id=STAGE49B7_CAMPAIGN_ID,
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
    assert first_error == []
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
    assert _campaign(database)["expires_at"] == expires == _now_text(EXPIRES_AT)
    assert _count(database, "orders") == 0
    assert _count(database, "fills") == 0


def test_expiry_stops_without_inventing_fills(tmp_path: Path) -> None:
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
    assert calls == []
    assert result["orders"] == 0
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
    assert _count(database, "provider_calls") == 0


def test_provider_failure_does_not_fabricate_a_fill(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)

    def transport(spec: dict) -> dict:
        if spec.get("provider") == "gecko":
            return {"status": 503, "body": {}, "headers": {}}
        return _empty(spec)

    failed = _once(database, ledger, transport=transport)
    assert failed["orders"] == 0
    assert failed["virtual_cash"] == "100"
    assert ("discover-0", "FAILED") in _jobs(database)
    assert _count(database, "fills") == 0
    assert _campaign(database)["expires_at"] == _now_text(EXPIRES_AT)


def test_dirty_worktree_and_non_main_branch_refuse_the_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database, ledger = _launched(tmp_path)
    before_jobs = _jobs(database)
    before_calls = _count(database, "provider_calls")
    _install_git(monkeypatch, status=" M app/services/stage49b_launcher.py\n")
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _run(database, ledger, transport=lambda _spec: (_ for _ in ()).throw(AssertionError("provider")))
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _source_revision()
    _install_git(monkeypatch, branch="feature")
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _run(database, ledger, transport=lambda _spec: (_ for _ in ()).throw(AssertionError("provider")))
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _source_revision()
    assert _jobs(database) == before_jobs
    assert _count(database, "provider_calls") == before_calls == 0
    assert _campaign(database)["state"] == "RUNNING"
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "LAUNCHED"


def test_budget_exhaustion_sends_nothing(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    connection = _connect(database)
    connection.execute("UPDATE budgets SET consumed = maximum WHERE provider IN ('gecko', 'news_rss')")
    connection.commit()
    before = {
        row["provider"]: (row["consumed"], row["maximum"])
        for row in connection.execute("SELECT provider, consumed, maximum FROM budgets")
    }
    connection.close()
    calls = []
    result = _once(database, ledger, transport=lambda spec: calls.append(spec) or _empty(spec))
    connection = _connect(database)
    after = {
        row["provider"]: (row["consumed"], row["maximum"])
        for row in connection.execute("SELECT provider, consumed, maximum FROM budgets")
    }
    connection.close()
    assert calls == []
    assert after == before
    assert all(consumed <= maximum for consumed, maximum in after.values())
    assert result["orders"] == 0
    assert result["open_positions"] == 0
    assert result["virtual_cash"] == "100"
    assert result["expires_at"] == _now_text(EXPIRES_AT)
    assert _count(database, "fills") == 0
    assert _count(database, "positions") == 0
    assert _count(database, "provider_calls") == 0


def test_emergency_stop_during_pause_halts_further_work(tmp_path: Path) -> None:
    database, ledger = _launched(tmp_path)
    calls = []

    def stop_during_pause(_seconds: float) -> None:
        paused = _connect(database)
        paused.execute(
            "UPDATE campaign SET emergency_stop = 1, state = 'STOPPED', stop_reason = 'operator' WHERE id = 1"
        )
        paused.commit()
        paused.close()

    result = _run(
        database,
        ledger,
        shutdown_requested=lambda: False,
        sleeper=stop_during_pause,
        transport=lambda spec: calls.append(spec) or _empty(spec),
    )
    calls_after_stop = len(calls)
    assert result["outcome"] == "emergency_stop"
    assert result["ticks"] == 1
    assert result["state"] == "STOPPED"
    assert result["orders_enabled"] is False
    assert calls_after_stop == len(calls)
    assert _count(database, "worker_lock") == 0
    assert _count(database, "orders") == 0
    assert _count(database, "fills") == 0
    assert _count(database, "positions") == 0
    with pytest.raises(RuntimeError, match="CAMPAIGN_NOT_RUNNING"):
        _run(
            database,
            ledger,
            shutdown_requested=lambda: False,
            transport=lambda spec: calls.append(spec) or _empty(spec),
        )
    assert len(calls) == calls_after_stop
    assert _count(database, "provider_calls") == calls_after_stop


def test_worker_rejects_historical_databases_before_any_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = sqlite3.connect

    def guard(path, *args, **kwargs):
        if "stage49" in str(path).casefold() and "offline" in str(path).casefold():
            raise AssertionError(path)
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr("app.services.stage49b_launcher.sqlite3.connect", guard)
    ledger = _repository_root() / STAGE49B7_LEDGER
    official_ledger = _fingerprint(ledger)
    provider_calls = []

    def forbidden(spec: dict) -> dict:
        provider_calls.append(spec)
        raise AssertionError("provider")

    for relative in sorted(HISTORICAL_CAMPAIGN_DATABASES) + [STAGE49B6_DATABASE]:
        path = _repository_root() / relative
        before = path.stat() if path.exists() else None
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            run_stage49b7_worker(
                campaign_id=STAGE49B7_CAMPAIGN_ID,
                manifest_hash=MANIFEST_HASH,
                database=path,
                ledger_path=ledger,
                isolated_test_database=True,
                transport=forbidden,
            )
        if before is None:
            assert not path.exists()
        else:
            after = path.stat()
            assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        run_stage49b7_worker(
            campaign_id="stage49b4-prospective-paper",
            manifest_hash=MANIFEST_HASH,
            database=_repository_root() / "data/stage49b4_offline/prospective.db",
            ledger_path=ledger,
            isolated_test_database=True,
            transport=forbidden,
        )
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        run_stage49b7_worker(
            campaign_id=STAGE49B6_CAMPAIGN_ID,
            manifest_hash=MANIFEST_HASH,
            database=_repository_root() / STAGE49B6_DATABASE,
            ledger_path=_repository_root() / STAGE49B6_LEDGER,
            isolated_test_database=True,
            transport=forbidden,
        )
    assert provider_calls == []
    assert _fingerprint(ledger) == official_ledger


def test_cli_worker_rejects_the_wrong_campaign(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main([
            "--run-worker",
            "--campaign",
            "stage49b4-prospective-paper",
            "--manifest-hash",
            MANIFEST_HASH,
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ])
    with pytest.raises(SystemExit, match="MANIFEST_HASH_MISMATCH"):
        main([
            "--run-worker",
            "--campaign",
            STAGE49B7_CAMPAIGN_ID,
            "--manifest-hash",
            "0" * 64,
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ])
