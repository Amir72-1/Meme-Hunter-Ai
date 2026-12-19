import ctypes
import hashlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import httpx
import pytest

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
    classify_stage49b6_database,
    classify_stage49b7_database,
    final_stage49b6_manifest,
    final_stage49b7_manifest,
    prepare_stage49b6,
    prepare_stage49b7,
    preflight_stage49b,
)
from tools.stage49b_launcher import main


def _fingerprint(path: Path):
    if not path.exists():
        return None
    info = path.stat()
    return (info.st_size, info.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())


@pytest.fixture(autouse=True)
def official_campaign_files_stay_unchanged():
    root = _repository_root()
    snapshots = {
        "b6_db": _fingerprint(root / STAGE49B6_DATABASE),
        "b4_db": _fingerprint(root / "data/stage49b4_offline/prospective.db"),
        "b6_ledger": _fingerprint(root / STAGE49B6_LEDGER),
        "b7_db": _fingerprint(root / STAGE49B7_DATABASE),
        "b7_ledger": _fingerprint(root / STAGE49B7_LEDGER),
    }
    yield
    assert _fingerprint(root / STAGE49B6_DATABASE) == snapshots["b6_db"]
    assert _fingerprint(root / "data/stage49b4_offline/prospective.db") == snapshots["b4_db"]
    assert _fingerprint(root / STAGE49B6_LEDGER) == snapshots["b6_ledger"]
    assert _fingerprint(root / STAGE49B7_DATABASE) == snapshots["b7_db"]
    assert _fingerprint(root / STAGE49B7_LEDGER) == snapshots["b7_ledger"]


def _prepare(database: Path, ledger: Path):
    manifest = final_stage49b7_manifest()
    return prepare_stage49b7(
        phrase=STAGE49B7_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        database=database,
        ledger_path=ledger,
        isolated_test_database=True,
    )


def _read(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def test_stage49b7_manifest_binds_the_new_paper_identity() -> None:
    previous = final_stage49b6_manifest()
    manifest = final_stage49b7_manifest()
    assert manifest["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert manifest["campaign_id"] != STAGE49B6_CAMPAIGN_ID
    assert previous["campaign_id"] == STAGE49B6_CAMPAIGN_ID
    assert previous["manifest_sha256"] == "ea133d1b83c463c26fc39a9f59a8f4a8cedc92324c659dad78b30a1afcf3e12a"
    assert manifest["mode"] == "PAPER_ONLY"
    assert manifest["starting_virtual_usd"] == "100"
    assert manifest["duration_seconds"] == 7200
    assert manifest["zero_trades_is_success"] is True
    assert manifest["activated"] is False
    assert manifest["orders_enabled"] is False
    assert manifest["wallet_connected"] is False
    assert manifest["budgets"] == previous["budgets"] == {
        "gecko": 258,
        "solana_rpc": 60,
        "news_rss": 4,
        "social": 0,
        "combined": 322,
    }
    assert manifest["retained_limits"]["qualification_score_minimum"] == 40
    assert manifest["retained_limits"]["qualification_packages"] == 3
    assert manifest["retained_limits"]["freshness_seconds"] == 60
    assert manifest["retained_limits"]["rpc_post_entry_reserve"] == 3
    assert manifest["retained_limits"]["max_provider_response_bytes"] == 1_048_576
    assert manifest["database"] == STAGE49B7_DATABASE
    assert manifest["ledger"] == STAGE49B7_LEDGER
    assert manifest["preserves_completed_campaign"] == STAGE49B6_DATABASE
    assert previous["manifest_sha256"] in manifest["preserves_sha256"]
    assert manifest["commands"]["authorization"] == "NOT_ENABLED"
    assert manifest["commands"]["launch"] == "SEPARATE_CONFIRMATION_REQUIRED"
    assert manifest["preparation_launches"] is False
    assert manifest["preparation_authorizes"] is False
    assert manifest["manifest_sha256"] != previous["manifest_sha256"]
    assert final_stage49b7_manifest()["manifest_sha256"] == manifest["manifest_sha256"]
    assert preflight_stage49b(campaign="stage49b7")["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert preflight_stage49b(campaign="stage49b6")["campaign_id"] == STAGE49B6_CAMPAIGN_ID


def test_manifest_and_phrase_must_match_before_any_file_is_created(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    manifest = final_stage49b7_manifest()
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash="0" * 64,
            database=database,
            ledger_path=ledger,
        )
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
            database=database,
            ledger_path=ledger,
        )
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        prepare_stage49b7(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=manifest["manifest_sha256"],
            database=database,
            ledger_path=ledger,
        )
    assert not database.exists()
    assert not ledger.exists()


def test_canonical_path_is_accepted_and_alternate_paths_are_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repository_root()
    canonical = root / STAGE49B7_DATABASE
    before = _fingerprint(canonical)
    assert classify_stage49b7_database(canonical) == "new"
    assert classify_stage49b7_database(Path(STAGE49B7_DATABASE)) == "new"
    assert _fingerprint(canonical) == before
    isolated = tmp_path / "prospective.db"
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        classify_stage49b7_database(isolated)
    assert classify_stage49b7_database(isolated, isolated_test_database=True) == "isolated"
    variant = root / "data" / "STAGE49B7_OFFLINE" / "prospective.db"
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        classify_stage49b7_database(variant)
    rejected = Path("data/stage49b7_rejected/prospective.db")
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=final_stage49b7_manifest()["manifest_sha256"],
            database=rejected,
            ledger_path=root / STAGE49B7_LEDGER,
        )
    assert not rejected.exists()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=final_stage49b7_manifest()["manifest_sha256"],
            database=Path("data/stage49b7_offline/prospective.db"),
            ledger_path=Path("data/stage49_offline/stage49b7_authorization.json"),
        )
    assert not (tmp_path / "data").exists()


def test_historical_and_stage49b6_databases_are_rejected() -> None:
    manifest_hash = final_stage49b7_manifest()["manifest_sha256"]
    ledger = _repository_root() / STAGE49B7_LEDGER
    paths = sorted(HISTORICAL_CAMPAIGN_DATABASES) + [STAGE49B6_DATABASE]
    assert "data/stage49b4_offline/prospective.db" in paths
    for relative in paths:
        path = Path(relative)
        before = path.stat() if path.exists() else None
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            prepare_stage49b7(
                phrase=STAGE49B7_PHRASE,
                manifest_hash=manifest_hash,
                database=path,
                ledger_path=ledger,
            )
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            prepare_stage49b7(
                phrase=STAGE49B7_PHRASE,
                manifest_hash=manifest_hash,
                database=path.resolve(),
                ledger_path=ledger,
            )
        if before is None:
            assert not path.exists()
        else:
            after = path.stat()
            assert after.st_size == before.st_size
            assert after.st_mtime_ns == before.st_mtime_ns
    traversed = _repository_root() / "data" / "stage49b7_offline" / ".." / "stage49b6_offline" / "prospective.db"
    with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=manifest_hash,
            database=traversed,
            ledger_path=ledger,
        )
    with pytest.raises(RuntimeError, match="PRODUCTION_PORTFOLIO_PROTECTED"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=manifest_hash,
            database=Path("data/meme_hunter.db"),
            ledger_path=ledger,
        )


def test_existing_database_or_ledger_is_rejected_without_overwrite(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    database.write_bytes(b"keep-db")
    with pytest.raises(RuntimeError, match="DATABASE_ALREADY_EXISTS"):
        _prepare(database, ledger)
    assert database.read_bytes() == b"keep-db"
    assert not ledger.exists()
    database.unlink()
    ledger.write_text("keep-ledger", encoding="utf-8")
    with pytest.raises(RuntimeError, match="AUTHORIZATION_LEDGER_EXISTS"):
        _prepare(database, ledger)
    assert ledger.read_text(encoding="utf-8") == "keep-ledger"
    assert not database.exists()


def test_preparation_creates_a_flat_paper_book_and_prepared_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("provider requested")

    monkeypatch.setattr(httpx, "get", forbidden)
    monkeypatch.setattr(httpx, "post", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher.default_campaign_transport", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher.ProspectiveRunner", forbidden)
    database = tmp_path / "nested" / "prospective.db"
    ledger = tmp_path / "ledger.json"
    result = _prepare(database, ledger)
    assert result["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert result["state"] == "PREPARED"
    assert result["ledger_state"] == "PREPARED"
    assert result["authorized"] is False
    assert result["launched"] is False
    assert result["paper_launched"] is False
    assert result["provider_requests_sent"] == 0
    assert result["worker_started"] is False
    assert result["database"] == "isolated"
    assert result["ledger"] == "isolated"
    connection = _read(database)
    campaign = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
    portfolio = connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
    assert campaign["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert campaign["mode"] == "PAPER_ONLY"
    assert campaign["state"] == "PREPARED"
    assert campaign["provider_mode"] == "prepared"
    assert campaign["started_at"] == campaign["expires_at"]
    assert campaign["orders_enabled"] == 0
    assert campaign["wallet_connected"] == 0
    assert campaign["activated"] == 0
    assert campaign["heartbeat"] is None
    assert portfolio["starting_cash"] == "100"
    assert portfolio["cash"] == "100"
    assert connection.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM fills").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM positions").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM provider_calls").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM worker_lock").fetchone()["n"] == 0
    budgets = {row["provider"]: row for row in connection.execute("SELECT * FROM budgets")}
    assert budgets["gecko"]["maximum"] == 258 and budgets["gecko"]["consumed"] == 0
    assert budgets["solana_rpc"]["maximum"] == 60 and budgets["solana_rpc"]["consumed"] == 0
    assert budgets["news_rss"]["maximum"] == 4 and budgets["news_rss"]["consumed"] == 0
    connection.close()
    record = json.loads(ledger.read_text(encoding="utf-8"))
    assert record["campaign_id"] == STAGE49B7_CAMPAIGN_ID
    assert record["state"] == "PREPARED"
    assert record["mode"] == "PAPER_ONLY"
    assert record["authorized_at"] is None
    assert record["launched_at"] is None
    assert record["expires_at"] is None
    assert record["revision"] is None
    assert record["worker_started"] is False
    assert record["provider_requests_sent"] == 0
    assert record["orders_enabled"] is False
    assert record["wallet_connected"] is False
    assert record["activated"] is False
    assert record["manifest_sha256"] == final_stage49b7_manifest()["manifest_sha256"]


def test_repeated_preparation_refuses_to_overwrite(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    _prepare(database, ledger)
    before_db = database.read_bytes()
    before_ledger = ledger.read_text(encoding="utf-8")
    with pytest.raises(RuntimeError, match="DATABASE_ALREADY_EXISTS"):
        _prepare(database, ledger)
    assert database.read_bytes() == before_db
    assert ledger.read_text(encoding="utf-8") == before_ledger


def test_cli_prepare_stays_isolated_and_does_not_authorize_or_launch(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    manifest = final_stage49b7_manifest()
    with pytest.raises(SystemExit, match="DATABASE_PATH_REJECTED"):
        main([
            "--prepare",
            "--phrase",
            STAGE49B7_PHRASE,
            "--manifest-hash",
            manifest["manifest_sha256"],
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ])
    assert not database.exists()
    with pytest.raises(SystemExit, match="DATABASE_PATH_REJECTED"):
        main([
            "--authorize",
            "--phrase",
            STAGE49B7_PHRASE,
            "--manifest-hash",
            manifest["manifest_sha256"],
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ])
    with pytest.raises(SystemExit, match="DATABASE_PATH_REJECTED"):
        main([
            "--launch",
            "--confirm-launch",
            "--phrase",
            STAGE49B7_PHRASE,
            "--manifest-hash",
            manifest["manifest_sha256"],
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ])
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main(["--prepare", "--launch", "--phrase", STAGE49B7_PHRASE, "--manifest-hash", manifest["manifest_sha256"], "--database", str(tmp_path / "other.db"), "--ledger", str(ledger)])
    assert not (tmp_path / "other.db").exists()


def test_stage49b6_identity_cannot_prepare_the_stage49b7_paths(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        prepare_stage49b6(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
            database=database,
            isolated_test_database=True,
        )
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        classify_stage49b6_database(_repository_root() / STAGE49B7_DATABASE)
    assert classify_stage49b6_database(_repository_root() / STAGE49B6_DATABASE) == "new"
    assert not database.exists()


def test_non_windows_preparation_is_rejected_before_any_database_operation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "nested" / "prospective.db"
    ledger = tmp_path / "ledger.json"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("database operation")

    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr("app.services.stage49b_launcher._pin_directory_chain", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher._create_exclusive_file", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher._migrate", forbidden)
    with pytest.raises(RuntimeError, match="UNSUPPORTED_PREPARATION_PLATFORM"):
        _prepare(database, ledger)
    assert not database.exists()
    assert not ledger.exists()
    assert not database.parent.exists()


def test_symlink_redirection_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "target.db"
    target.write_bytes(b"keep")
    link = tmp_path / "link.db"
    ledger = tmp_path / "ledger.json"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateSymbolicLinkW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.DWORD,
    ]
    kernel32.CreateSymbolicLinkW.restype = ctypes.wintypes.BOOLEAN
    if not kernel32.CreateSymbolicLinkW(str(link), str(target), 0x2):
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(RuntimeError, match="DATABASE_LINK_REJECTED"):
        _prepare(link, ledger)
    assert target.read_bytes() == b"keep"
    assert not ledger.exists()


def _make_junction(link: Path, target: Path) -> None:
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", os.fspath(link), os.fspath(target)],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0 or not link.exists():
        pytest.skip("junction creation is unavailable")


def test_junction_parent_is_rejected_without_following_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "linkparent"
    ledger = tmp_path / "ledger.json"
    _make_junction(link, target)
    monkeypatch.setattr("app.services.stage49b_launcher._is_reparse_point", lambda _path: False)
    try:
        with pytest.raises(RuntimeError, match="DATABASE_LINK_REJECTED"):
            _prepare(link / "prospective.db", ledger)
        assert not (target / "prospective.db").exists()
        assert list(target.iterdir()) == []
        assert not ledger.exists()
    finally:
        os.rmdir(link)


def test_canonical_ledger_path_is_required_for_the_official_database(tmp_path: Path) -> None:
    manifest_hash = final_stage49b7_manifest()["manifest_sha256"]
    with pytest.raises(RuntimeError, match="LEDGER_PATH_REJECTED"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=manifest_hash,
            database=_repository_root() / STAGE49B7_DATABASE,
            ledger_path=tmp_path / "ledger.json",
        )
    with pytest.raises(RuntimeError, match="LEDGER_PATH_REJECTED"):
        prepare_stage49b7(
            phrase=STAGE49B7_PHRASE,
            manifest_hash=manifest_hash,
            database=_repository_root() / STAGE49B7_DATABASE,
            ledger_path=_repository_root() / STAGE49B6_LEDGER,
        )
