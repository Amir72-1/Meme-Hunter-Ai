import ctypes
import hashlib
import os
import sqlite3
import subprocess
from pathlib import Path

import httpx
import pytest

from app.services.stage49b_launcher import (
    HISTORICAL_CAMPAIGN_DATABASES,
    STAGE49B4_PHRASE,
    STAGE49B6_CAMPAIGN_ID,
    STAGE49B6_DATABASE,
    STAGE49B6_LEDGER,
    STAGE49B6_PHRASE,
    _confirm_same_file,
    _create_exclusive_file,
    _pin_directory_chain,
    _repository_root,
    authorize_stage49b,
    classify_stage49b6_database,
    final_stage49b4_manifest,
    final_stage49b6_manifest,
    launch_operator_campaign,
    prepare_stage49b6,
    preflight_stage49b,
)
from tools.stage49b_launcher import main

DEADLINE = "2026-12-31T00:00:00+00:00"


def _fingerprint(path: Path):
    if not path.exists():
        return None
    info = path.stat()
    return (info.st_size, info.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())


def _official_stage49b6_fingerprint():
    return _fingerprint(_repository_root() / STAGE49B6_DATABASE)


@pytest.fixture(autouse=True)
def official_stage49b6_files_stay_unchanged():
    database = _official_stage49b6_fingerprint()
    historical = _fingerprint(_repository_root() / "data/stage49b4_offline/prospective.db")
    ledger = _fingerprint(_repository_root() / STAGE49B6_LEDGER)
    yield
    assert _official_stage49b6_fingerprint() == database
    assert _fingerprint(_repository_root() / "data/stage49b4_offline/prospective.db") == historical
    assert _fingerprint(_repository_root() / STAGE49B6_LEDGER) == ledger


def _prepare(database: Path):
    manifest = final_stage49b6_manifest()
    return prepare_stage49b6(
        phrase=STAGE49B6_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        database=database,
        isolated_test_database=True,
    )


def _read(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def test_stage49b6_manifest_keeps_the_paper_limits() -> None:
    previous = final_stage49b4_manifest()
    manifest = final_stage49b6_manifest()
    assert manifest["campaign_id"] == STAGE49B6_CAMPAIGN_ID
    assert manifest["mode"] == "PAPER_ONLY"
    assert manifest["starting_virtual_usd"] == "100"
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
    assert manifest["pumpswap_liquidity"] == previous["pumpswap_liquidity"]
    assert manifest["bonding_curve"] == previous["bonding_curve"]
    assert manifest["retained_limits"] == {
        "qualification_packages": 3,
        "unqualified_market_limit": 2,
        "trade_observation_ceiling": 242,
        "qualification_score_minimum": 40,
        "freshness_seconds": 60,
        "rpc_qualification_reads": 11,
        "rpc_qualification_recovery": 2,
        "rpc_post_entry_reserve": 3,
        "liquidity_refresh_rpc": 2,
        "exit_liquidity_refreshes": 4,
        "exit_reserve_spent_on_new_candidates": False,
    }
    assert manifest["database"] == STAGE49B6_DATABASE
    assert manifest["ledger"] == STAGE49B6_LEDGER
    assert ":\\" not in manifest["database"]
    assert ":\\" not in manifest["ledger"]
    for command in manifest["commands"].values():
        assert ":\\" not in command
        assert "Users" not in command
    assert manifest["commands"]["launch"] == "SEPARATE_CONFIRMATION_REQUIRED"
    assert manifest["commands"]["authorization"] == "NOT_ENABLED"
    assert manifest["preparation_launches"] is False
    assert manifest["preparation_authorizes"] is False
    assert manifest["manifest_sha256"] != previous["manifest_sha256"]
    assert final_stage49b6_manifest()["manifest_sha256"] == manifest["manifest_sha256"]
    assert len(manifest["manifest_sha256"]) == 64
    assert previous["campaign_id"] == "stage49b4-prospective-paper"
    assert previous["revision"] == "stage49b4.2-verified-vault-liquidity"
    assert previous["database"] == "data/stage49b4_offline/prospective.db"
    assert previous["authorization_phrase"] == STAGE49B4_PHRASE


def test_manifest_hash_must_match_before_any_file_is_created(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    manifest = final_stage49b6_manifest()
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash="0" * 64,
            database=database,
        )
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=final_stage49b4_manifest()["manifest_sha256"],
            database=database,
        )
    assert not database.exists()
    assert preflight_stage49b(manifest["manifest_sha256"])["manifest_sha256"] == manifest["manifest_sha256"]
    with pytest.raises(RuntimeError, match="MANIFEST_HASH_MISMATCH"):
        preflight_stage49b("0" * 64, "stage49b6")


def test_new_database_path_is_recognized_without_creating_it(tmp_path: Path) -> None:
    canonical = _repository_root() / STAGE49B6_DATABASE
    before = _official_stage49b6_fingerprint()
    assert classify_stage49b6_database(canonical) == "new"
    assert _official_stage49b6_fingerprint() == before
    if before is None:
        assert not canonical.exists()
        assert not canonical.parent.exists()
    isolated = tmp_path / "prospective.db"
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        classify_stage49b6_database(isolated)
    assert classify_stage49b6_database(isolated, isolated_test_database=True) == "isolated"
    rejected = Path("data/stage49b6_rejected/prospective.db")
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
            database=rejected,
        )
    assert not rejected.exists()
    assert not rejected.parent.exists()


def test_historical_database_paths_are_rejected_without_opening_them() -> None:
    manifest_hash = final_stage49b6_manifest()["manifest_sha256"]
    assert "data/stage49a4_offline/prospective.db" in HISTORICAL_CAMPAIGN_DATABASES
    for relative in sorted(HISTORICAL_CAMPAIGN_DATABASES):
        path = Path(relative)
        before = path.stat() if path.exists() else None
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            prepare_stage49b6(phrase=STAGE49B6_PHRASE, manifest_hash=manifest_hash, database=path)
        with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
            prepare_stage49b6(phrase=STAGE49B6_PHRASE, manifest_hash=manifest_hash, database=path.resolve())
        if before is None:
            assert not path.exists()
        else:
            after = path.stat()
            assert after.st_size == before.st_size
            assert after.st_mtime_ns == before.st_mtime_ns
    with pytest.raises(RuntimeError, match="PRODUCTION_PORTFOLIO_PROTECTED"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=manifest_hash,
            database=Path("data/meme_hunter.db"),
        )


def test_existing_file_is_rejected_without_overwrite(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    database.write_bytes(b"keep")
    with pytest.raises(RuntimeError, match="DATABASE_ALREADY_EXISTS"):
        _prepare(database)
    assert database.read_bytes() == b"keep"


def test_preparation_creates_only_a_flat_paper_portfolio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("provider requested")

    monkeypatch.setattr(httpx, "get", forbidden)
    monkeypatch.setattr(httpx, "post", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher.default_campaign_transport", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher.ProspectiveRunner", forbidden)
    database = tmp_path / "nested" / "prospective.db"
    result = _prepare(database)
    assert result["state"] == "PREPARED"
    assert result["authorized"] is False
    assert result["launched"] is False
    assert result["paper_launched"] is False
    assert result["provider_requests_sent"] == 0
    assert result["worker_started"] is False
    assert result["database"] == "isolated"
    connection = _read(database)
    campaign = connection.execute("SELECT * FROM campaign WHERE id = 1").fetchone()
    portfolio = connection.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
    assert campaign["campaign_id"] == STAGE49B6_CAMPAIGN_ID
    assert campaign["mode"] == "PAPER_ONLY"
    assert campaign["state"] == "PREPARED"
    assert campaign["provider_mode"] == "prepared"
    assert campaign["orders_enabled"] == 0
    assert campaign["wallet_connected"] == 0
    assert campaign["activated"] == 0
    assert portfolio["starting_cash"] == "100"
    assert portfolio["cash"] == "100"
    assert portfolio["realized_pnl"] == "0"
    assert connection.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM positions").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM provider_calls").fetchone()["n"] == 0
    assert connection.execute("SELECT COUNT(*) AS n FROM worker_lock").fetchone()["n"] == 0
    budgets = {row["provider"]: row for row in connection.execute("SELECT * FROM budgets")}
    assert budgets["gecko"]["maximum"] == 258 and budgets["gecko"]["consumed"] == 0
    assert budgets["solana_rpc"]["maximum"] == 60 and budgets["solana_rpc"]["consumed"] == 0
    assert budgets["news_rss"]["maximum"] == 4 and budgets["news_rss"]["consumed"] == 0
    connection.close()


def test_invalid_identity_and_launch_fail_closed(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    ledger = tmp_path / "ledger.json"
    manifest = final_stage49b6_manifest()
    with pytest.raises(RuntimeError, match="CAMPAIGN_IDENTITY_REJECTED"):
        prepare_stage49b6(phrase=STAGE49B4_PHRASE, manifest_hash=manifest["manifest_sha256"], database=database)
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        authorize_stage49b(
            STAGE49B6_PHRASE,
            ledger,
            manifest["manifest_sha256"],
            deadline=DEADLINE,
            database=database,
        )
    with pytest.raises(RuntimeError, match="PILOT_NOT_AUTHORIZED"):
        launch_operator_campaign(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=manifest["manifest_sha256"],
            confirm_launch=True,
            database=database,
            ledger_path=ledger,
        )
    with pytest.raises(SystemExit, match="DATABASE_PATH_REJECTED"):
        main([
            "--launch",
            "--confirm-launch",
            "--phrase",
            STAGE49B6_PHRASE,
            "--manifest-hash",
            manifest["manifest_sha256"],
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ])
    assert not database.exists()
    assert not ledger.exists()
    assert preflight_stage49b()["campaign_id"] == "stage49b-prospective-paper"
    assert preflight_stage49b(campaign="stage49b4")["campaign_id"] == "stage49b4-prospective-paper"


def test_repeated_preparation_refuses_to_overwrite(tmp_path: Path) -> None:
    database = tmp_path / "prospective.db"
    _prepare(database)
    with pytest.raises(RuntimeError, match="DATABASE_ALREADY_EXISTS"):
        _prepare(database)
    connection = _read(database)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert connection.execute("SELECT cash FROM portfolio").fetchone()["cash"] == "100"
    assert connection.execute("SELECT COUNT(*) AS n FROM orders").fetchone()["n"] == 0
    connection.close()


def test_cli_prepare_rejects_every_noncanonical_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    manifest = final_stage49b6_manifest()
    monkeypatch.setenv("MHA_STAGE49B6_ALLOW_ISOLATED", "1")
    with pytest.raises(SystemExit, match="DATABASE_PATH_REJECTED"):
        main([
            "--prepare",
            "--phrase",
            STAGE49B6_PHRASE,
            "--manifest-hash",
            manifest["manifest_sha256"],
            "--database",
            str(database),
        ])
    assert not database.exists()
    with pytest.raises(SystemExit):
        main([
            "--prepare",
            "--isolated-test-database",
            "--phrase",
            STAGE49B6_PHRASE,
            "--manifest-hash",
            manifest["manifest_sha256"],
            "--database",
            str(database),
        ])
    assert not database.exists()
    with pytest.raises(SystemExit, match="CAMPAIGN_IDENTITY_REJECTED"):
        main(["--prepare", "--launch", "--phrase", STAGE49B6_PHRASE, "--manifest-hash", manifest["manifest_sha256"], "--database", str(tmp_path / "other.db")])
    assert not (tmp_path / "other.db").exists()


def test_canonical_path_is_accepted_and_cwd_aliases_are_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repository_root()
    canonical = root / STAGE49B6_DATABASE
    official = _official_stage49b6_fingerprint()
    assert classify_stage49b6_database(canonical) == "new"
    assert classify_stage49b6_database(Path(STAGE49B6_DATABASE)) == "new"
    assert _official_stage49b6_fingerprint() == official
    variant = root / "data" / "STAGE49B6_OFFLINE" / "prospective.db"
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        classify_stage49b6_database(variant)
    assert _official_stage49b6_fingerprint() == official
    if official is None:
        assert not variant.parent.exists()
    traversed = root / "data" / "stage49b6_offline" / ".." / "stage49b4_offline" / "prospective.db"
    historical = root / "data" / "stage49b4_offline" / "prospective.db"
    before = historical.stat()
    with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
            database=traversed,
        )
    with pytest.raises(RuntimeError, match="HISTORICAL_DATABASE_REJECTED"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
            database=Path("data\\stage49b4_offline\\prospective.db"),
        )
    after = historical.stat()
    assert after.st_size == before.st_size
    assert after.st_mtime_ns == before.st_mtime_ns
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
            database=Path("data/stage49b6_offline/prospective.db"),
        )
    assert not (tmp_path / "data").exists()
    with pytest.raises(RuntimeError, match="DATABASE_PATH_REJECTED"):
        prepare_stage49b6(
            phrase=STAGE49B6_PHRASE,
            manifest_hash=final_stage49b6_manifest()["manifest_sha256"],
            database=canonical,
            isolated_test_database=True,
        )
    assert _official_stage49b6_fingerprint() == official


def test_exclusive_identity_does_not_match_a_different_file(tmp_path: Path) -> None:
    created = tmp_path / "created.db"
    other = tmp_path / "other.db"
    other.write_bytes(b"keep")
    parents = _pin_directory_chain(tmp_path)
    held = None
    try:
        held = _create_exclusive_file(parents[-1], created.name)
        _confirm_same_file(created, held.identity)
        with pytest.raises(RuntimeError, match="DATABASE_IDENTITY_MISMATCH"):
            _confirm_same_file(other, held.identity)
        with pytest.raises(OSError):
            created.unlink()
        assert other.read_bytes() == b"keep"
    finally:
        if held is not None:
            held.close()
        for parent in reversed(parents):
            parent.close()


def test_identity_mismatch_does_not_migrate_or_touch_another_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    other = tmp_path / "other.db"
    other.write_bytes(b"keep")

    checks = {"count": 0}
    database_key = os.path.normcase(os.fspath(database))

    def mismatch(path: Path, identity: tuple[int, int]) -> None:
        if os.path.normcase(os.fspath(path)) == database_key:
            checks["count"] += 1
            if checks["count"] == 2:
                raise RuntimeError("DATABASE_IDENTITY_MISMATCH")
        _confirm_same_file(path, identity)

    def migrated(_connection: object) -> None:
        raise AssertionError("migrated")

    monkeypatch.setattr("app.services.stage49b_launcher._confirm_same_file", mismatch)
    monkeypatch.setattr("app.services.stage49b_launcher._migrate", migrated)
    with pytest.raises(RuntimeError, match="DATABASE_IDENTITY_MISMATCH"):
        _prepare(database)
    assert not database.exists()
    assert other.read_bytes() == b"keep"


def test_failed_initialization_removes_only_the_new_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    other = tmp_path / "other.db"
    other.write_bytes(b"keep")

    def fail(_connection: object) -> None:
        raise RuntimeError("INIT_FAILED")

    monkeypatch.setattr("app.services.stage49b_launcher._migrate", fail)
    with pytest.raises(RuntimeError, match="INIT_FAILED"):
        _prepare(database)
    assert not database.exists()
    assert other.read_bytes() == b"keep"


def test_symlink_redirection_is_rejected(tmp_path: Path) -> None:
    official = _official_stage49b6_fingerprint()
    target = tmp_path / "target.db"
    target.write_bytes(b"keep")
    link = tmp_path / "link.db"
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
        _prepare(link)
    assert target.read_bytes() == b"keep"
    assert _official_stage49b6_fingerprint() == official


def _make_junction(link: Path, target: Path) -> None:
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", os.fspath(link), os.fspath(target)],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0 or not link.exists():
        pytest.skip("junction creation is unavailable")


def test_non_windows_preparation_is_rejected_before_any_database_operation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "nested" / "prospective.db"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("database operation")

    monkeypatch.setattr(os, "name", "posix")
    with pytest.raises(RuntimeError, match="UNSUPPORTED_PREPARATION_PLATFORM"):
        _create_exclusive_file(None, database.name)
    assert not database.exists()
    monkeypatch.setattr("app.services.stage49b_launcher._pin_directory_chain", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher._create_exclusive_file", forbidden)
    monkeypatch.setattr("app.services.stage49b_launcher._migrate", forbidden)
    with pytest.raises(RuntimeError, match="UNSUPPORTED_PREPARATION_PLATFORM"):
        _prepare(database)
    assert not database.exists()
    assert not database.parent.exists()


def _set_directory_junction(directory: Path, target: Path) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = ctypes.wintypes.HANDLE
    kernel.DeviceIoControl.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.POINTER(ctypes.wintypes.DWORD),
        ctypes.c_void_p,
    ]
    kernel.DeviceIoControl.restype = ctypes.wintypes.BOOL
    kernel.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel.CloseHandle.restype = ctypes.wintypes.BOOL
    writer = kernel.CreateFileW(
        os.fspath(directory),
        0x40000000,
        0x00000007,
        None,
        3,
        0x02000000 | 0x00200000,
        None,
    )
    if int(writer) in {-1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF}:
        pytest.skip("junction replacement is unavailable")
    substitute = ("\\??\\" + os.fspath(target)).encode("utf-16le")
    printable = os.fspath(target).encode("utf-16le")
    path_buf = substitute + b"\x00\x00" + printable + b"\x00\x00"
    data_length = 8 + len(path_buf)
    header = ctypes.create_string_buffer(8 + data_length)
    ctypes.memmove(header, (0xA0000003).to_bytes(4, "little"), 4)
    ctypes.memmove(ctypes.addressof(header) + 4, data_length.to_bytes(2, "little"), 2)
    ctypes.memmove(ctypes.addressof(header) + 10, len(substitute).to_bytes(2, "little"), 2)
    ctypes.memmove(ctypes.addressof(header) + 12, (len(substitute) + 2).to_bytes(2, "little"), 2)
    ctypes.memmove(ctypes.addressof(header) + 14, len(printable).to_bytes(2, "little"), 2)
    ctypes.memmove(ctypes.addressof(header) + 16, path_buf, len(path_buf))
    returned = ctypes.wintypes.DWORD()
    try:
        if not kernel.DeviceIoControl(writer, 0x000900A4, header, len(header), None, 0, ctypes.byref(returned), None):
            pytest.skip("junction replacement is unavailable")
    finally:
        kernel.CloseHandle(writer)


def test_relative_creation_stays_in_the_held_directory(tmp_path: Path) -> None:
    decoy = tmp_path / "historical"
    decoy.mkdir()
    sentinel = decoy / "record.bin"
    sentinel.write_bytes(b"keep")
    database = tmp_path / "nested" / "prospective.db"
    result = _prepare(database)
    assert result["state"] == "PREPARED"
    assert result["database"] == "isolated"
    connection = _read(database)
    assert connection.execute("SELECT cash FROM portfolio").fetchone()["cash"] == "100"
    connection.close()
    assert sentinel.read_bytes() == b"keep"
    assert not (decoy / "prospective.db").exists()


def test_junction_after_validation_cannot_redirect_creation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "historical"
    target.mkdir()
    (target / "record.bin").write_bytes(b"keep")
    (target / "prospective.db").write_bytes(b"historical")
    parent = tmp_path / "stage49b6_offline"
    parent.mkdir()
    database = parent / "prospective.db"
    real_create = _create_exclusive_file

    def plant(directory, name):
        _set_directory_junction(parent, target)
        monkeypatch.setattr("app.services.stage49b_launcher._require_same_directory", lambda _parent: None)
        return real_create(directory, name)

    def migrated(_connection: object) -> None:
        raise AssertionError("migrated")

    monkeypatch.setattr("app.services.stage49b_launcher._create_exclusive_file", plant)
    monkeypatch.setattr("app.services.stage49b_launcher._migrate", migrated)
    try:
        with pytest.raises(RuntimeError, match="DATABASE_LINK_REJECTED"):
            _prepare(database)
        assert (target / "prospective.db").read_bytes() == b"historical"
        assert (target / "record.bin").read_bytes() == b"keep"
    finally:
        if parent.exists():
            os.rmdir(parent)


def test_junction_parent_is_rejected_without_following_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    official = _official_stage49b6_fingerprint()
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "linkparent"
    _make_junction(link, target)
    monkeypatch.setattr("app.services.stage49b_launcher._is_reparse_point", lambda _path: False)
    try:
        with pytest.raises(RuntimeError, match="DATABASE_LINK_REJECTED"):
            _prepare(link / "prospective.db")
        assert not (target / "prospective.db").exists()
        assert list(target.iterdir()) == []
        assert _official_stage49b6_fingerprint() == official
    finally:
        os.rmdir(link)


def test_parent_replacement_is_blocked_and_cleanup_keeps_other_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "nested" / "prospective.db"
    other = tmp_path / "other.db"
    other.write_bytes(b"keep")

    def blocked(_connection: object) -> None:
        with pytest.raises(OSError) as failure:
            os.rename(database.parent, tmp_path / "moved-parent")
        assert failure.value.winerror == 32
        with pytest.raises(OSError):
            database.unlink()
        raise RuntimeError("INIT_FAILED")

    monkeypatch.setattr("app.services.stage49b_launcher._migrate", blocked)
    with pytest.raises(RuntimeError, match="INIT_FAILED"):
        _prepare(database)
    assert not database.exists()
    assert not (tmp_path / "moved-parent").exists()
    assert other.read_bytes() == b"keep"


def test_cleanup_does_not_delete_a_replacement_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "prospective.db"
    historical = tmp_path / "historical.db"
    historical.write_bytes(b"keep")
    file_checks = {"count": 0}
    database_key = os.path.normcase(os.fspath(database))

    def confirm(path: Path, identity: tuple[int, int]) -> None:
        if os.path.normcase(os.fspath(path)) == database_key:
            file_checks["count"] += 1
            if file_checks["count"] == 4:
                os.replace(path, path.with_name("partial.db"))
                path.write_bytes(b"replacement")
        _confirm_same_file(path, identity)

    def fail(_connection: object) -> None:
        raise RuntimeError("INIT_FAILED")

    monkeypatch.setattr("app.services.stage49b_launcher._confirm_same_file", confirm)
    monkeypatch.setattr("app.services.stage49b_launcher._migrate", fail)
    with pytest.raises(RuntimeError, match="INIT_FAILED"):
        _prepare(database)
    assert database.read_bytes() == b"replacement"
    assert (tmp_path / "partial.db").exists()
    assert historical.read_bytes() == b"keep"


def test_second_preparation_after_failed_initialization_creates_a_new_portfolio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.stage49a4_runner import _migrate as migrate_schema

    database = tmp_path / "prospective.db"
    calls = {"count": 0}

    def flaky(connection: object) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("INIT_FAILED")
        migrate_schema(connection)

    monkeypatch.setattr("app.services.stage49b_launcher._migrate", flaky)
    with pytest.raises(RuntimeError, match="INIT_FAILED"):
        _prepare(database)
    assert not database.exists()
    result = _prepare(database)
    assert result["state"] == "PREPARED"
    assert calls["count"] == 2
    connection = _read(database)
    assert connection.execute("SELECT state FROM campaign").fetchone()["state"] == "PREPARED"
    assert connection.execute("SELECT cash FROM portfolio").fetchone()["cash"] == "100"
    connection.close()
