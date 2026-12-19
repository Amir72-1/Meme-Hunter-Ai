import hashlib
import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.services.stage49a4_runner import _FORBIDDEN_RPC, _now_text
from app.services.stage49b_launcher import (
    HISTORICAL_CAMPAIGN_DATABASES,
    STAGE49B6_CAMPAIGN_ID,
    STAGE49B6_DATABASE,
    STAGE49B6_LEDGER,
    STAGE49B6_PHRASE,
    STAGE49B7_CAMPAIGN_ID,
    STAGE49B7_DATABASE,
    STAGE49B7_LEDGER,
    STAGE49B7_PHRASE,
    _repository_root,
    _source_revision,
    authorize_stage49b7,
    final_stage49b6_manifest,
    final_stage49b7_manifest,
    launch_stage49b7_prepared,
    prepare_stage49b7,
    run_stage49b7_worker,
)
from tools.stage49b_launcher import main

PREPARE_AT = datetime(2026, 12, 19, 5, 39, 59, tzinfo=timezone.utc)
LAUNCH_AT = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)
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


def _authorize(database: Path, ledger: Path, **overrides):
    arguments = {
        "phrase": STAGE49B7_PHRASE,
        "manifest_hash": MANIFEST_HASH,
        "campaign_id": STAGE49B7_CAMPAIGN_ID,
        "database": database,
        "ledger_path": ledger,
        "now": PREPARE_AT,
        "isolated_test_database": True,
    }
    arguments.update(overrides)
    return authorize_stage49b7(**arguments)


def _launch(database: Path, ledger: Path, **overrides):
    arguments = {
        "phrase": STAGE49B7_PHRASE,
        "manifest_hash": MANIFEST_HASH,
        "campaign_id": STAGE49B7_CAMPAIGN_ID,
        "database": database,
        "ledger_path": ledger,
        "confirm_launch": True,
        "now": LAUNCH_AT,
        "isolated_test_database": True,
    }
    arguments.update(overrides)
    return launch_stage49b7_prepared(**arguments)


def _read(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def test_manifest_hash_stays_bound_to_the_prepared_campaign() -> None:
    manifest = final_stage49b7_manifest()
    assert manifest["manifest_sha256"] == MANIFEST_HASH
    assert manifest["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert manifest["duration_seconds"] == 7200
    assert manifest["starting_virtual_usd"] == "100"
    assert manifest["retained_limits"]["qualification_score_minimum"] == 40
    assert manifest["retained_limits"]["qualification_packages"] == 3
    assert manifest["commands"]["authorization"] == "NOT_ENABLED"
    assert manifest["commands"]["launch"] == "SEPARATE_CONFIRMATION_REQUIRED"


def test_wrong_phrase_hash_and_identity_do_not_authorize(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    before = ledger.read_text(encoding="utf-8")
    digest = hashlib.sha256(database.read_bytes()).hexdigest()
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        _authorize(database, ledger, phrase=STAGE49B6_PHRASE)
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _authorize(database, ledger, manifest_hash="0" * 64)
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _authorize(database, ledger, manifest_hash=final_stage49b6_manifest()["manifest_sha256"])
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        _authorize(database, ledger, campaign_id=STAGE49B6_CAMPAIGN_ID)
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        _authorize(database, ledger, isolated_test_database=False)
    with pytest.raises(RuntimeError, match="LEDGER_PATH_REJECTED"):
        _authorize(database, _repository_root() / STAGE49B7_LEDGER)
    assert ledger.read_text(encoding="utf-8") == before
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    assert json.loads(before)["state"] == "PREPARED"


def test_historical_databases_are_rejected_without_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = sqlite3.connect

    def guard(path, *args, **kwargs):
        if "stage49" in str(path).casefold() and "offline" in str(path).casefold():
            raise AssertionError(path)
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr("app.services.stage49b_launcher.sqlite3.connect", guard)
    ledger = _repository_root() / STAGE49B7_LEDGER
    for relative in sorted(HISTORICAL_CAMPAIGN_DATABASES) + [STAGE49B6_DATABASE]:
        path = _repository_root() / relative
        before = path.stat() if path.exists() else None
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            authorize_stage49b7(
                phrase=STAGE49B7_PHRASE,
                manifest_hash=MANIFEST_HASH,
                campaign_id=STAGE49B7_CAMPAIGN_ID,
                database=path,
                ledger_path=ledger,
                isolated_test_database=True,
            )
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            launch_stage49b7_prepared(
                phrase=STAGE49B7_PHRASE,
                manifest_hash=MANIFEST_HASH,
                campaign_id=STAGE49B7_CAMPAIGN_ID,
                database=path,
                ledger_path=ledger,
                confirm_launch=True,
                isolated_test_database=True,
            )
        if before is not None:
            after = path.stat()
            assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)


def test_authorization_is_idempotent_and_does_not_launch(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    digest = hashlib.sha256(database.read_bytes()).hexdigest()
    first = _authorize(database, ledger)
    second = _authorize(database, ledger, now=PREPARE_AT + timedelta(minutes=5))
    assert first == second
    assert first["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert first["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert first["manifest_sha256"] == MANIFEST_HASH
    assert first["launched_at"] is None
    assert first["expires_at"] is None
    assert first["revision"] is None
    assert first["worker_started"] is False
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    connection = _read(database)
    campaign = connection.execute("SELECT state, started_at, expires_at FROM campaign").fetchone()
    assert campaign["state"] == "PREPARED"
    assert campaign["started_at"] == campaign["expires_at"]
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    connection.close()


def test_conflicting_authorization_record_is_rejected(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    _authorize(database, ledger)
    record = json.loads(ledger.read_text(encoding="utf-8"))
    record["campaign_id"] = STAGE49B6_CAMPAIGN_ID
    ledger.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_INVALID"):
        _authorize(database, ledger)
    connection = _read(database)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    connection.close()


def test_authorization_after_launch_is_rejected(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    _authorize(database, ledger)
    _launch(database, ledger)
    with pytest.raises(RuntimeError, match="DATABASE_STATE_REJECTED"):
        _authorize(database, ledger)
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "LAUNCHED"
    connection = _read(database)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "RUNNING"
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 5
    connection.close()


def test_launch_without_authorization_does_not_change_the_book(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    digest = hashlib.sha256(database.read_bytes()).hexdigest()
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        _launch(database, ledger)
    with pytest.raises(RuntimeError, match="LAUNCH_NOT_CONFIRMED"):
        _launch(database, ledger, confirm_launch=False)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "PREPARED"


def test_launch_identity_mismatch_is_rejected(tmp_path: Path) -> None:
    original = tmp_path / "original.db"
    other = tmp_path / "other.db"
    ledger = tmp_path / "ledger.json"
    other_ledger = tmp_path / "other.json"
    _prepare(original, ledger)
    _prepare(other, other_ledger)
    _authorize(original, ledger)
    with pytest.raises(RuntimeError, match="DATABASE_NOT_AUTHORIZED"):
        _launch(other, ledger)
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        _launch(original, ledger, campaign_id=STAGE49B6_CAMPAIGN_ID)
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _launch(original, ledger, manifest_hash=final_stage49b6_manifest()["manifest_sha256"])
    connection = _read(original)
    other_connection = _read(other)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert other_connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    connection.close()
    other_connection.close()


def test_launch_schedules_jobs_once_and_preserves_paper_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    _authorize(database, ledger)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("live or tick path")

    monkeypatch.setattr("app.services.stage49b_launcher.default_campaign_transport", forbidden)
    monkeypatch.setattr("app.services.stage49a4_runner.ProspectiveRunner.tick", forbidden)
    monkeypatch.setattr(httpx, "get", forbidden)
    monkeypatch.setattr(httpx, "post", forbidden)
    result = _launch(database, ledger)
    assert result["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert result["state"] == "RUNNING"
    assert result["ticks"] == 0
    assert result["worker_started"] is False
    assert result["orders_enabled"] is False
    assert result["wallet_connected"] is False
    assert result["jobs_scheduled"] == 5
    assert result["started_at"] == _now_text(LAUNCH_AT)
    assert result["expires_at"] == _now_text(LAUNCH_AT + timedelta(seconds=7200))
    connection = _read(database)
    campaign = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
    assert campaign["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert campaign["state"] == "RUNNING"
    assert campaign["mode"] == "PAPER_ONLY"
    assert campaign["orders_enabled"] == 0
    jobs = [row["job_key"] for row in connection.execute("SELECT job_key FROM jobs ORDER BY job_key")]
    assert jobs == ["discover-0", "news-0", "news-1", "news-2", "news-3"]
    assert connection.execute("SELECT cash FROM portfolio").fetchone()["cash"] == "100"
    assert connection.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0
    connection.close()
    stored = json.loads(ledger.read_text(encoding="utf-8"))
    assert stored["state"] == "LAUNCHED"
    assert stored["expires_at"] == result["expires_at"]
    with pytest.raises(RuntimeError, match="CAMPAIGN_ALREADY_LAUNCHED"):
        _launch(database, ledger, now=LAUNCH_AT + timedelta(hours=1))
    connection = _read(database)
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 5
    connection.close()
    assert "sendTransaction" in _FORBIDDEN_RPC
    assert "signTransaction" in _FORBIDDEN_RPC


def test_scheduling_failure_rolls_the_transition_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    _authorize(database, ledger)

    def fail(connection: sqlite3.Connection, started_text: str, _news_budget: int) -> int:
        connection.execute(
            """
            INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES ('partial', 'discover', 'gecko', 32, ?, 'SCHEDULED', NULL, NULL, NULL)
            """,
            (started_text,),
        )
        raise RuntimeError("SCHEDULING_FAILED")

    monkeypatch.setattr("app.services.stage49b_launcher._schedule_stage49b6_jobs", fail)
    with pytest.raises(RuntimeError, match="SCHEDULING_FAILED"):
        _launch(database, ledger)
    connection = _read(database)
    campaign = connection.execute("SELECT state, started_at, expires_at FROM campaign").fetchone()
    assert campaign["state"] == "PREPARED"
    assert campaign["started_at"] == campaign["expires_at"]
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    connection.close()
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"


def test_crash_between_commit_and_ledger_reconciles_without_duplicate_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    _authorize(database, ledger)
    real_publish = launch_stage49b7_prepared.__globals__["_publish_stage49b7_launch"]

    def fail_publish(*_args, **_kwargs):
        raise RuntimeError("LEDGER_PUBLISH_FAILED")

    monkeypatch.setattr("app.services.stage49b_launcher._publish_stage49b7_launch", fail_publish)
    with pytest.raises(RuntimeError, match="LEDGER_PUBLISH_FAILED"):
        _launch(database, ledger)
    connection = _read(database)
    started = connection.execute("SELECT started_at FROM campaign").fetchone()["started_at"]
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "RUNNING"
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 5
    connection.close()
    monkeypatch.setattr("app.services.stage49b_launcher._publish_stage49b7_launch", real_publish)
    reconciled = _launch(database, ledger, now=LAUNCH_AT + timedelta(hours=1))
    assert reconciled["reconciled"] is True
    assert reconciled["jobs_scheduled"] == 0
    assert reconciled["started_at"] == started
    connection = _read(database)
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 5
    connection.close()


def test_dirty_worktree_and_non_main_branch_refuse_authorization_and_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    before_db = database.read_bytes()
    before_ledger = ledger.read_text(encoding="utf-8")
    _install_git(monkeypatch, status=" M app/services/stage49b_launcher.py\n")
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _authorize(database, ledger)
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _source_revision()
    assert ledger.read_text(encoding="utf-8") == before_ledger
    assert database.read_bytes() == before_db
    _install_git(monkeypatch)
    _authorize(database, ledger)
    authorized = ledger.read_text(encoding="utf-8")
    _install_git(monkeypatch, status="?? tests/test_stage49b7_launch.py\n")
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _launch(database, ledger)
    with pytest.raises(RuntimeError, match="WORKTREE_DIRTY"):
        _source_revision()
    _install_git(monkeypatch, branch="feature")
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _launch(database, ledger)
    with pytest.raises(RuntimeError, match="REVISION_UNVERIFIED"):
        _source_revision()
    assert ledger.read_text(encoding="utf-8") == authorized
    connection = _read(database)
    campaign = connection.execute("SELECT state, started_at, expires_at FROM campaign").fetchone()
    assert campaign["state"] == "PREPARED"
    assert campaign["started_at"] == campaign["expires_at"]
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    connection.close()
    assert json.loads(authorized)["state"] == "AUTHORIZED_NOT_LAUNCHED"


def test_cli_launch_without_confirm_does_not_change_the_campaign(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    _authorize(database, ledger)
    before_db = database.read_bytes()
    before_ledger = ledger.read_text(encoding="utf-8")
    connection = _read(database)
    before_campaign = dict(connection.execute("SELECT state, started_at, expires_at FROM campaign").fetchone())
    before_jobs = connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]
    connection.close()
    with pytest.raises(SystemExit, match="LAUNCH_NOT_CONFIRMED"):
        main([
            "--launch",
            "--phrase",
            STAGE49B7_PHRASE,
            "--manifest-hash",
            MANIFEST_HASH,
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ])
    with pytest.raises(SystemExit, match="LAUNCH_NOT_CONFIRMED"):
        main([
            "--launch",
            "--phrase",
            STAGE49B7_PHRASE,
            "--manifest-hash",
            MANIFEST_HASH,
            "--database",
            STAGE49B7_DATABASE,
            "--ledger",
            STAGE49B7_LEDGER,
        ])
    assert database.read_bytes() == before_db
    assert ledger.read_text(encoding="utf-8") == before_ledger
    connection = _read(database)
    campaign = dict(connection.execute("SELECT state, started_at, expires_at FROM campaign").fetchone())
    assert campaign == before_campaign
    assert campaign["state"] == "PREPARED"
    assert campaign["started_at"] == campaign["expires_at"]
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == before_jobs == 0
    connection.close()
    assert json.loads(before_ledger)["state"] == "AUTHORIZED_NOT_LAUNCHED"


def test_cli_stage49b7_commands_stay_on_the_dedicated_entry_points(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def authorize(**kwargs):
        seen["authorize"] = kwargs
        return {"state": "AUTHORIZED_NOT_LAUNCHED", "worker_started": False}

    def launch(**kwargs):
        seen["launch"] = kwargs
        return {"state": "RUNNING", "ticks": 0, "worker_started": False}

    def forbidden(*_args, **_kwargs):
        raise AssertionError("legacy or official campaign command")

    monkeypatch.setattr("tools.stage49b_launcher.authorize_stage49b7", authorize)
    monkeypatch.setattr("tools.stage49b_launcher.launch_stage49b7_prepared", launch)
    monkeypatch.setattr("tools.stage49b_launcher.authorize_stage49b6", forbidden)
    monkeypatch.setattr("tools.stage49b_launcher.launch_stage49b6_prepared", forbidden)
    monkeypatch.setattr("tools.stage49b_launcher.authorize_stage49b", forbidden)
    main([
        "--authorize",
        "--phrase",
        STAGE49B7_PHRASE,
        "--manifest-hash",
        MANIFEST_HASH,
        "--database",
        "isolated.db",
        "--ledger",
        "isolated.json",
    ])
    main([
        "--launch",
        "--confirm-launch",
        "--phrase",
        STAGE49B7_PHRASE,
        "--manifest-hash",
        MANIFEST_HASH,
        "--database",
        "isolated.db",
        "--ledger",
        "isolated.json",
    ])
    assert seen["authorize"]["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert seen["launch"]["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    with pytest.raises(SystemExit, match="MANIFEST_HASH_MISMATCH"):
        main(["--authorize", "--phrase", STAGE49B7_PHRASE, "--manifest-hash", "00", "--database", STAGE49B7_DATABASE, "--ledger", STAGE49B7_LEDGER])
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        run_stage49b7_worker(
            campaign_id=STAGE49B6_CAMPAIGN_ID,
            manifest_hash=MANIFEST_HASH,
            database=Path("missing.db"),
            ledger_path=Path("missing.json"),
            isolated_test_database=True,
        )
