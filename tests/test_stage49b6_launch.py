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
    AUTHORIZATION_PHRASE,
    HISTORICAL_CAMPAIGN_DATABASES,
    STAGE49B4_PHRASE,
    STAGE49B6_CAMPAIGN_ID,
    STAGE49B6_DATABASE,
    STAGE49B6_LEDGER,
    STAGE49B6_PHRASE,
    _repository_root,
    authorize_stage49b,
    authorize_stage49b6,
    final_stage49b4_manifest,
    final_stage49b6_manifest,
    final_stage49b_manifest,
    launch_operator_campaign,
    launch_stage49b6_prepared,
    prepare_stage49b6,
    run_stage49b6_worker,
)
from tools.stage49b_launcher import main

PREPARE_AT = datetime(2026, 12, 15, 20, 58, 50, tzinfo=timezone.utc)
LAUNCH_AT = datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)
MANIFEST_HASH = "ea133d1b83c463c26fc39a9f59a8f4a8cedc92324c659dad78b30a1afcf3e12a"
DEADLINE = "2026-12-31T00:00:00+00:00"


def _fingerprint(path: Path):
    if not path.exists():
        return None
    info = path.stat()
    return (info.st_size, info.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())


@pytest.fixture(autouse=True)
def clean_committed_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    """The implementation tree is dirty until this change is committed. Tests record a clean revision."""

    def run(args, **_kwargs):
        if args[:2] == ["git", "rev-parse"] and "--abbrev-ref" in args:
            return subprocess.CompletedProcess(args, 0, "main\n", "")
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, f"{'a' * 40}\n", "")
        if args[:2] == ["git", "status"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    monkeypatch.setattr("app.services.stage49b_launcher.subprocess.run", run)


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
        manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
        database=database,
        now=PREPARE_AT,
        isolated_test_database=True,
    )


def _authorize(database: Path, ledger: Path, **overrides):
    arguments = {
        "phrase": STAGE49B6_PHRASE,
        "manifest_hash": final_stage49b6_manifest()["manifest_sha256"],
        "campaign_id": STAGE49B6_CAMPAIGN_ID,
        "database": database,
        "ledger_path": ledger,
        "now": PREPARE_AT,
        "isolated_test_database": True,
    }
    arguments.update(overrides)
    return authorize_stage49b6(**arguments)


def _launch(database: Path, ledger: Path, **overrides):
    arguments = {
        "phrase": STAGE49B6_PHRASE,
        "manifest_hash": final_stage49b6_manifest()["manifest_sha256"],
        "campaign_id": STAGE49B6_CAMPAIGN_ID,
        "database": database,
        "ledger_path": ledger,
        "confirm_launch": True,
        "now": LAUNCH_AT,
        "isolated_test_database": True,
    }
    arguments.update(overrides)
    return launch_stage49b6_prepared(**arguments)


def _read(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _digest(database: Path) -> str:
    return hashlib.sha256(database.read_bytes()).hexdigest()


def test_manifest_hash_stays_bound_to_the_prepared_campaign() -> None:
    manifest = final_stage49b6_manifest()
    assert manifest["manifest_sha256"] == MANIFEST_HASH
    assert manifest["commands"]["authorization"] == "NOT_ENABLED"
    assert manifest["commands"]["launch"] == "SEPARATE_CONFIRMATION_REQUIRED"
    assert manifest["zero_trades_is_success"] is True
    assert manifest["duration_seconds"] == 7200


def test_wrong_phrase_and_hash_do_not_open_a_database(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    digest = _digest(database)
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        _authorize(database, ledger, phrase=STAGE49B4_PHRASE)
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        _authorize(database, ledger, phrase=AUTHORIZATION_PHRASE)
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _authorize(database, ledger, manifest_hash="0" * 64)
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _authorize(database, ledger, manifest_hash=final_stage49b4_manifest()["manifest_sha256"])
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        _launch(database, ledger, phrase=STAGE49B4_PHRASE)
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        _launch(database, ledger, manifest_hash="0" * 64)
    assert not ledger.exists()
    assert _digest(database) == digest
    connection = _read(database)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    connection.close()


def test_wrong_campaign_and_path_are_rejected(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    official_ledger = _fingerprint(_repository_root() / STAGE49B6_LEDGER)
    _prepare(database)
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        _authorize(database, ledger, campaign_id="stage49b4-prospective-paper")
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        _authorize(database, ledger, isolated_test_database=False)
    with pytest.raises(RuntimeError, match="LEDGER_PATH_REJECTED"):
        _authorize(database, _repository_root() / STAGE49B6_LEDGER)
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        _launch(database, ledger, campaign_id="stage49b-prospective-paper")
    assert not ledger.exists()
    official = _repository_root() / STAGE49B6_LEDGER
    assert _fingerprint(official) == official_ledger
    connection = _read(database)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    connection.close()


def test_launch_without_authorization_does_not_change_the_book(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    digest = _digest(database)
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_MISSING"):
        _launch(database, ledger)
    with pytest.raises(RuntimeError, match="LAUNCH_NOT_CONFIRMED"):
        _launch(database, ledger, confirm_launch=False)
    assert not ledger.exists()
    assert _digest(database) == digest


def test_authorization_cannot_launch_a_different_database(tmp_path: Path) -> None:
    original = tmp_path / "original.db"
    other = tmp_path / "other.db"
    ledger = tmp_path / "ledger.json"
    _prepare(original)
    _prepare(other)
    _authorize(original, ledger)
    with pytest.raises(RuntimeError, match="DATABASE_NOT_AUTHORIZED"):
        _launch(other, ledger)
    connection = _read(original)
    other_connection = _read(other)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert other_connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert other_connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    connection.close()
    other_connection.close()
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"


def test_historical_databases_are_rejected_without_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = sqlite3.connect

    def guard(path, *args, **kwargs):
        if "stage49" in str(path).casefold() and "offline" in str(path).casefold():
            raise AssertionError(path)
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr("app.services.stage49b_launcher.sqlite3.connect", guard)
    ledger = _repository_root() / STAGE49B6_LEDGER
    official_ledger = _fingerprint(ledger)
    for relative in sorted(HISTORICAL_CAMPAIGN_DATABASES):
        path = _repository_root() / relative
        before = path.stat() if path.exists() else None
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            authorize_stage49b6(
                phrase=STAGE49B6_PHRASE,
                manifest_hash=MANIFEST_HASH,
                campaign_id=STAGE49B6_CAMPAIGN_ID,
                database=path,
                ledger_path=ledger,
                isolated_test_database=True,
            )
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            launch_stage49b6_prepared(
                phrase=STAGE49B6_PHRASE,
                manifest_hash=MANIFEST_HASH,
                campaign_id=STAGE49B6_CAMPAIGN_ID,
                database=path,
                ledger_path=ledger,
                confirm_launch=True,
                isolated_test_database=True,
            )
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            run_stage49b6_worker(
                campaign_id=STAGE49B6_CAMPAIGN_ID,
                manifest_hash=MANIFEST_HASH,
                database=path,
                ledger_path=ledger,
                isolated_test_database=True,
                transport=lambda _spec: (_ for _ in ()).throw(AssertionError("provider")),
            )
        if before is None:
            assert not path.exists()
        else:
            after = path.stat()
            assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert _fingerprint(ledger) == official_ledger


def test_non_prepared_state_is_rejected(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    connection = sqlite3.connect(database)
    connection.execute("UPDATE campaign SET state = 'STOPPED' WHERE id = 1")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="DATABASE_STATE_REJECTED"):
        _authorize(database, ledger)
    assert not ledger.exists()
    _prepare_replacement = tmp_path / "running.db"
    _prepare(_prepare_replacement)
    running_ledger = tmp_path / "running.json"
    _authorize(_prepare_replacement, running_ledger)
    writer = sqlite3.connect(_prepare_replacement)
    writer.execute("UPDATE campaign SET state = 'EXPIRED' WHERE id = 1")
    writer.commit()
    writer.close()
    with pytest.raises(RuntimeError, match="DATABASE_STATE_REJECTED"):
        _launch(_prepare_replacement, running_ledger)
    assert json.loads(running_ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"
    check = _read(_prepare_replacement)
    assert check.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    check.close()


def test_unexpected_activity_blocks_authorization_and_launch(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    connection = sqlite3.connect(database)
    connection.execute(
        """
        INSERT INTO orders (client_order_id, mint, pool, side, status, notional, result_class, created_at)
        VALUES ('order-1', 'mint', 'pool', 'BUY', 'NEW', '5', 'GENUINE_DATA_PAPER', 't')
        """
    )
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="PREPARED_INVARIANT_FAILED"):
        _authorize(database, ledger)
    assert not ledger.exists()
    clean = tmp_path / "clean.db"
    clean_ledger = tmp_path / "clean.json"
    _prepare(clean)
    _authorize(clean, clean_ledger)
    writer = sqlite3.connect(clean)
    writer.execute("UPDATE portfolio SET cash = '90' WHERE id = 1")
    writer.commit()
    writer.close()
    with pytest.raises(RuntimeError, match="PREPARED_INVARIANT_FAILED"):
        _launch(clean, clean_ledger)
    assert json.loads(clean_ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"
    check = _read(clean)
    assert check.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert check.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    check.close()


def test_authorization_records_the_book_without_launching(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    digest = _digest(database)
    record = _authorize(database, ledger)
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert record["launched_at"] is None
    assert record["worker_started"] is False
    assert record["orders_enabled"] is False
    assert record["wallet_connected"] is False
    assert record["provider_requests_sent"] == 0
    assert record["campaign_id"] == STAGE49B6_CAMPAIGN_ID
    assert record["manifest_sha256"] == MANIFEST_HASH
    assert _digest(database) == digest
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_EXISTS"):
        _authorize(database, ledger)
    connection = _read(database)
    assert connection.execute("SELECT state, started_at, expires_at FROM campaign").fetchone()["state"] == "PREPARED"
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    connection.close()


def test_transition_schedules_jobs_once_and_preserves_cash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _authorize(database, ledger)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("live or tick path")

    monkeypatch.setattr("app.services.stage49b_launcher.initialize_campaign", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher.run_campaign_ticks", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher.default_campaign_transport", forbidden)
    monkeypatch.setattr("app.services.stage49a4_runner.ProspectiveRunner.tick", forbidden)
    monkeypatch.setattr(httpx, "get", forbidden)
    monkeypatch.setattr(httpx, "post", forbidden)
    result = _launch(database, ledger)
    assert result["state"] == "RUNNING"
    assert result["ticks"] == 0
    assert result["worker_started"] is False
    assert result["orders_enabled"] is False
    assert result["wallet_connected"] is False
    assert result["activated"] is False
    assert result["provider_requests_sent"] == 0
    assert result["reconciled"] is False
    assert result["jobs_scheduled"] == 5
    assert result["started_at"] == _now_text(LAUNCH_AT)
    assert result["expires_at"] == _now_text(LAUNCH_AT + timedelta(seconds=7200))
    assert result["started_at"] != _now_text(PREPARE_AT)
    assert len(result["revision"]) == 40
    connection = _read(database)
    campaign = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
    portfolio = connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
    assert campaign["state"] == "RUNNING"
    assert campaign["provider_mode"] == "genuine"
    assert campaign["mode"] == "PAPER_ONLY"
    assert campaign["orders_enabled"] == 0
    assert campaign["wallet_connected"] == 0
    assert campaign["started_at"] == result["started_at"]
    assert campaign["expires_at"] == result["expires_at"]
    assert portfolio["starting_cash"] == portfolio["cash"] == portfolio["peak_equity"] == "100"
    assert portfolio["reserved_cash"] == "0"
    jobs = connection.execute("SELECT job_key, status FROM jobs ORDER BY job_key").fetchall()
    assert [row["job_key"] for row in jobs] == ["discover-0", "news-0", "news-1", "news-2", "news-3"]
    assert {row["status"] for row in jobs} == {"SCHEDULED"}
    assert connection.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM positions").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM fills").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM provider_calls").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM worker_lock").fetchone()["n"] == 0
    budgets = {row["provider"]: row for row in connection.execute("SELECT * FROM budgets")}
    assert (budgets["gecko"]["maximum"], budgets["gecko"]["consumed"], budgets["gecko"]["reserved"]) == (258, 0, 0)
    assert (budgets["solana_rpc"]["maximum"], budgets["solana_rpc"]["consumed"], budgets["solana_rpc"]["reserved"]) == (60, 0, 0)
    assert (budgets["news_rss"]["maximum"], budgets["news_rss"]["consumed"], budgets["news_rss"]["reserved"]) == (4, 0, 0)
    connection.close()
    stored = json.loads(ledger.read_text(encoding="utf-8"))
    assert stored["state"] == "LAUNCHED"
    assert stored["launched_at"] == result["started_at"]
    assert stored["expires_at"] == result["expires_at"]
    assert stored["revision"] == result["revision"]
    assert stored["worker_started"] is False
    with pytest.raises(RuntimeError, match="CAMPAIGN_ALREADY_LAUNCHED"):
        _launch(database, ledger, now=LAUNCH_AT + timedelta(hours=1))
    connection = _read(database)
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 5
    assert connection.execute("SELECT started_at FROM campaign").fetchone()["started_at"] == result["started_at"]
    connection.close()
    assert "sendTransaction" in _FORBIDDEN_RPC
    assert "signTransaction" in _FORBIDDEN_RPC


def test_scheduling_failure_rolls_the_transition_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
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
    campaign = connection.execute("SELECT state, provider_mode, started_at, expires_at FROM campaign").fetchone()
    assert campaign["state"] == "PREPARED"
    assert campaign["provider_mode"] == "prepared"
    assert campaign["started_at"] == campaign["expires_at"] == _now_text(PREPARE_AT)
    assert connection.execute("SELECT cash FROM portfolio").fetchone()["cash"] == "100"
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM events WHERE kind = 'launched'").fetchone()["n"] == 0
    connection.close()
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"


def test_crash_between_commit_and_ledger_reconciles_without_duplicate_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _authorize(database, ledger)
    real_publish = launch_stage49b6_prepared.__globals__["_publish_stage49b6_launch"]

    def fail_publish(*_args, **_kwargs):
        raise RuntimeError("LEDGER_PUBLISH_FAILED")

    monkeypatch.setattr("app.services.stage49b_launcher._publish_stage49b6_launch", fail_publish)
    with pytest.raises(RuntimeError, match="LEDGER_PUBLISH_FAILED"):
        _launch(database, ledger)
    connection = _read(database)
    started = connection.execute("SELECT started_at FROM campaign").fetchone()["started_at"]
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "RUNNING"
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 5
    connection.close()
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"
    monkeypatch.setattr("app.services.stage49b_launcher._publish_stage49b6_launch", real_publish)
    reconciled = _launch(database, ledger, now=LAUNCH_AT + timedelta(hours=1))
    assert reconciled["reconciled"] is True
    assert reconciled["jobs_scheduled"] == 0
    assert reconciled["worker_started"] is False
    assert reconciled["started_at"] == started == _now_text(LAUNCH_AT)
    connection = _read(database)
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 5
    assert connection.execute("SELECT COUNT(*) AS n FROM worker_lock").fetchone()["n"] == 0
    connection.close()
    with pytest.raises(RuntimeError, match="CAMPAIGN_ALREADY_LAUNCHED"):
        _launch(database, ledger)
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "LAUNCHED"


def test_worker_lock_blocks_a_second_actor(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database)
    _authorize(database, ledger)
    connection = sqlite3.connect(database)
    connection.execute(
        "INSERT INTO worker_lock (id, token, heartbeat, epoch) VALUES (1, 'other-worker', ?, 1)",
        (_now_text(LAUNCH_AT),),
    )
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="WORKER_LOCK_HELD"):
        _launch(database, ledger)
    check = _read(database)
    assert check.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert check.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    check.close()
    assert json.loads(ledger.read_text(encoding="utf-8"))["state"] == "AUTHORIZED_NOT_LAUNCHED"


def test_legacy_authorization_and_launch_remain_unchanged(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    legacy_ledger = tmp_path / "legacy.json"
    manifest = final_stage49b6_manifest()
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        authorize_stage49b(
            STAGE49B6_PHRASE,
            legacy_ledger,
            manifest["manifest_sha256"],
            deadline=DEADLINE,
            database=database,
        )
    legacy = final_stage49b_manifest()
    record = authorize_stage49b(
        AUTHORIZATION_PHRASE,
        legacy_ledger,
        legacy["manifest_sha256"],
        deadline=DEADLINE,
        database=database,
        now=PREPARE_AT,
    )
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert record["campaign_id"] == "stage49b-prospective-paper"
    _prepare(database)
    stage49b4 = final_stage49b4_manifest()
    stage_ledger = tmp_path / "stage49b4.json"
    authorize_stage49b(
        STAGE49B4_PHRASE,
        stage_ledger,
        stage49b4["manifest_sha256"],
        deadline=DEADLINE,
        database=database,
        now=PREPARE_AT,
    )
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        launch_operator_campaign(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=manifest["manifest_sha256"],
            confirm_launch=True,
            database=database,
            ledger_path=stage_ledger,
        )
    with pytest.raises(RuntimeError, match="CAMPAIGN_ALREADY_STARTED"):
        launch_operator_campaign(
            phrase=STAGE49B4_PHRASE,
            manifest_hash=stage49b4["manifest_sha256"],
            confirm_launch=True,
            database=database,
            ledger_path=stage_ledger,
            now=PREPARE_AT,
        )
    connection = _read(database)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    connection.close()


def test_cli_stage49b6_commands_do_not_call_the_legacy_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def authorize(**kwargs):
        seen["authorize"] = kwargs
        return {"state": "AUTHORIZED_NOT_LAUNCHED", "worker_started": False}

    def launch(**kwargs):
        seen["launch"] = kwargs
        return {"state": "RUNNING", "ticks": 0, "worker_started": False}

    def forbidden(*_args, **_kwargs):
        raise AssertionError("legacy campaign command")

    monkeypatch.setattr("tools.stage49b_launcher.authorize_stage49b6", authorize)
    monkeypatch.setattr("tools.stage49b_launcher.launch_stage49b6_prepared", launch)
    monkeypatch.setattr("tools.stage49b_launcher.authorize_stage49b", forbidden)
    monkeypatch.setattr("tools.stage49b_launcher.launch_operator_campaign", forbidden)
    manifest_hash = final_stage49b6_manifest()["manifest_sha256"]
    main([
        "--authorize",
        "--phrase",
        STAGE49B6_PHRASE,
        "--manifest-hash",
        manifest_hash,
        "--database",
        STAGE49B6_DATABASE,
        "--ledger",
        STAGE49B6_LEDGER,
    ])
    main([
        "--launch",
        "--confirm-launch",
        "--phrase",
        STAGE49B6_PHRASE,
        "--manifest-hash",
        manifest_hash,
        "--database",
        STAGE49B6_DATABASE,
        "--ledger",
        STAGE49B6_LEDGER,
    ])
    assert seen["authorize"]["campaign_id"] == STAGE49B6_CAMPAIGN_ID
    assert seen["authorize"].get("isolated_test_database", False) is False
    assert seen["launch"]["confirm_launch"] is True
    assert seen["launch"].get("isolated_test_database", False) is False
    assert "ticks" not in seen["launch"]
    with pytest.raises(SystemExit, match="MANIFEST_HASH_MISMATCH"):
        main(["--authorize", "--phrase", STAGE49B6_PHRASE, "--manifest-hash", "00", "--database", STAGE49B6_DATABASE, "--ledger", STAGE49B6_LEDGER])
    with pytest.raises(SystemExit, match="LAUNCH_NOT_CONFIRMED"):
        main(["--launch", "--phrase", STAGE49B6_PHRASE, "--manifest-hash", manifest_hash, "--database", STAGE49B6_DATABASE, "--ledger", STAGE49B6_LEDGER])
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main(["--authorize", "--deadline", DEADLINE, "--phrase", STAGE49B6_PHRASE, "--manifest-hash", manifest_hash, "--database", STAGE49B6_DATABASE, "--ledger", STAGE49B6_LEDGER])
