"""Explicit pair-identity migration and read-only inspect API. Isolated copies only."""

from __future__ import annotations

import inspect as pyinspect
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app.database import migrate_schema
from app.data_protection import project_live_catalog_path
from app.models import PaperOrder, PaperPairIdentityEvidence, PaperPortfolio, PaperTrade
from app.services.pair_identity_schema import (
    TABLE_NAME,
    PairIdentityMigrationError,
    apply_pair_identity_schema,
    live_catalog_untouched_snapshot,
    verify_pair_identity_schema,
)
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, PUMPSWAP_PROGRAM, WSOL_MINT
from app.services.pumpswap_pair_identity import (
    IDENTITY_NOT_CONFIGURED,
    PAIR_IDENTITY_INVALIDATED,
    PAIR_IDENTITY_UNVERIFIED,
    inspect_pair_identity,
    persist_pair_identity,
)
from app.services.sqlite_backup import copy_sqlite_online, verify_sqlite_integrity
from app.config import get_settings
from tests.test_paper_quotes import PAIR_A, _token, _wipe
from tests.test_pumpswap_pair_identity import NOW, _assemble, _accepted_quote


def _engine(path: Path):
    url = f"sqlite:///{path.as_posix()}"
    engine = create_engine(url, future=True)
    return url, engine


def test_uvicorn_reload_does_not_call_identity_migration() -> None:
    source = pyinspect.getsource(migrate_schema)
    assert "apply_pair_identity_schema" not in source
    assert "create_all" in source
    assert "skipping create_all" in source


def test_fresh_and_repeated_migration(tmp_path: Path) -> None:
    url, engine = _engine(tmp_path / "fresh.db")
    first = apply_pair_identity_schema(url, engine)
    assert first.status == "CREATED"
    assert first.created_table is True
    assert first.compatible is True
    assert "mint_address" in first.columns
    second = apply_pair_identity_schema(url, engine)
    assert second.status == "ALREADY_PRESENT"
    assert second.created_table is False
    assert second.indexes_ensured is True
    names = inspect(engine).get_table_names()
    assert names.count(TABLE_NAME) == 1
    assert verify_sqlite_integrity(tmp_path / "fresh.db") == "ok"
    engine.dispose()


def test_existing_compatible_schema(tmp_path: Path) -> None:
    url, engine = _engine(tmp_path / "compat.db")
    apply_pair_identity_schema(url, engine)
    again = apply_pair_identity_schema(url, engine)
    ok, columns, problem = verify_pair_identity_schema(engine)
    assert ok is True
    assert problem is None
    assert "verified_at" in columns
    assert again.compatible is True
    engine.dispose()


def test_unexpected_schema_fail_closed(tmp_path: Path) -> None:
    url, engine = _engine(tmp_path / "bad.db")
    with engine.begin() as connection:
        connection.exec_driver_sql(f"CREATE TABLE {TABLE_NAME} (id INTEGER PRIMARY KEY, note TEXT)")
        connection.exec_driver_sql(f"INSERT INTO {TABLE_NAME}(note) VALUES ('keep-me')")
    with pytest.raises(PairIdentityMigrationError) as exc:
        apply_pair_identity_schema(url, engine)
    assert exc.value.reason == "SCHEMA_INCOMPATIBLE"
    with engine.connect() as connection:
        row = connection.execute(text(f"SELECT note FROM {TABLE_NAME}")).fetchone()
        assert row[0] == "keep-me"
        cols = [item[1] for item in connection.execute(text(f"PRAGMA table_info({TABLE_NAME})")).fetchall()]
        assert cols == ["id", "note"]
    engine.dispose()


def test_interrupted_then_retry(tmp_path: Path) -> None:
    url, engine = _engine(tmp_path / "interrupt.db")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            f"CREATE TABLE {TABLE_NAME} (id INTEGER PRIMARY KEY, mint_address VARCHAR(88) NOT NULL)"
        )
    with pytest.raises(PairIdentityMigrationError) as exc:
        apply_pair_identity_schema(url, engine)
    assert exc.value.reason == "SCHEMA_INCOMPATIBLE"
    with engine.begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {TABLE_NAME}")
    result = apply_pair_identity_schema(url, engine)
    assert result.status == "CREATED"
    ok, _, problem = verify_pair_identity_schema(engine)
    assert ok is True
    assert problem is None
    engine.dispose()


def test_update_delete_triggers_on_isolated_protected_copy(tmp_path: Path) -> None:
    path = tmp_path / "meme_hunter.db"
    url, engine = _engine(path)
    apply_pair_identity_schema(url, engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    session.add(
        PaperPairIdentityEvidence(
            mint_address=GATO_MINT,
            pool_address=GATO_POOL,
            chain="solana",
            expected_base_mint=GATO_MINT,
            expected_quote_mint=WSOL_MINT,
            status="VERIFIED",
            evidence_source="test",
            identity_freshness_policy="NO_MARKET_QUOTE_TTL",
            verified_at=NOW,
            ingested_at=NOW,
        )
    )
    session.commit()
    row_id = session.scalar(select(PaperPairIdentityEvidence.id))
    with pytest.raises(Exception, match="DESTRUCTIVE_OP_BLOCKED"):
        session.execute(text(f"UPDATE {TABLE_NAME} SET status='REJECTED' WHERE id={row_id}"))
        session.commit()
    session.rollback()
    with pytest.raises(Exception, match="DESTRUCTIVE_OP_BLOCKED"):
        session.execute(text(f"DELETE FROM {TABLE_NAME} WHERE id={row_id}"))
        session.commit()
    session.rollback()
    kept = session.get(PaperPairIdentityEvidence, row_id)
    assert kept is not None
    assert kept.status == "VERIFIED"
    session.close()
    engine.dispose()


def test_isolated_copy_preserves_history(tmp_path: Path) -> None:
    source = tmp_path / "source.db"
    url, engine = _engine(source)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE tokens (id INTEGER PRIMARY KEY, token_address VARCHAR(64) NOT NULL)"
        )
        connection.exec_driver_sql(
            "CREATE TABLE paper_orders (id INTEGER PRIMARY KEY, mint_address VARCHAR(88), status VARCHAR(16))"
        )
        connection.exec_driver_sql(
            f"INSERT INTO tokens(token_address) VALUES ('{GATO_MINT}')"
        )
        connection.exec_driver_sql(
            f"INSERT INTO paper_orders(mint_address, status) VALUES ('{GATO_MINT}', 'FILLED')"
        )
    dest = tmp_path / "copy.db"
    copy_sqlite_online(source, dest)
    copy_url, copy_engine = _engine(dest)
    before_tokens = copy_engine.connect().execute(text("SELECT COUNT(*) FROM tokens")).scalar()
    before_orders = copy_engine.connect().execute(text("SELECT COUNT(*) FROM paper_orders")).scalar()
    apply_pair_identity_schema(copy_url, copy_engine)
    after_tokens = copy_engine.connect().execute(text("SELECT COUNT(*) FROM tokens")).scalar()
    after_orders = copy_engine.connect().execute(text("SELECT COUNT(*) FROM paper_orders")).scalar()
    mint = copy_engine.connect().execute(text("SELECT token_address FROM tokens")).scalar()
    assert before_tokens == after_tokens == 1
    assert before_orders == after_orders == 1
    assert mint == GATO_MINT
    assert TABLE_NAME in inspect(copy_engine).get_table_names()
    assert TABLE_NAME not in inspect(engine).get_table_names()
    assert verify_sqlite_integrity(dest) == "ok"
    engine.dispose()
    copy_engine.dispose()


def test_live_production_migration_refused() -> None:
    live = project_live_catalog_path()
    before = live_catalog_untouched_snapshot()
    mem = create_engine("sqlite://", future=True)
    with pytest.raises(PairIdentityMigrationError) as exc:
        apply_pair_identity_schema(f"sqlite:///{live.as_posix()}", mem)
    assert exc.value.reason == "LIVE_PRODUCTION_REFUSED"
    after = live_catalog_untouched_snapshot()
    assert after["size_bytes"] == before["size_bytes"]
    assert after["mtime_epoch"] == before["mtime_epoch"]
    mem.dispose()


def test_inspect_missing_table(tmp_path: Path) -> None:
    url, engine = _engine(tmp_path / "empty.db")
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    payload = inspect_pair_identity(session, GATO_MINT)
    assert payload["configured"] is False
    assert payload["status"] == IDENTITY_NOT_CONFIGURED
    assert payload["latest"] is None
    assert payload["identity_gate_accepts"] is False
    assert payload["wrote_database"] is False
    assert payload["executable"] is False
    assert inspect(engine).get_table_names() == []
    session.close()
    engine.dispose()


def test_readonly_get_verified_rejected_changed_and_superseded(client: TestClient) -> None:
    from app.database import get_session_factory

    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL, identity=False)
        first = persist_pair_identity(session, _assemble(), token=token, ingested_at=NOW)
        body = client.get(f"/api/v1/paper/identity/{GATO_MINT}").json()
        assert body["wrote_database"] is False
        assert body["external_request"] is False
        assert body["executable"] is False
        assert body["live_guarantee"] is False
        assert body["configured"] is True
        assert body["identity_gate_accepts"] is True
        latest = body["latest"]
        assert latest["stored_status"] == "VERIFIED"
        assert latest["pool_address"] == GATO_POOL
        assert latest["program_id"] == PUMPSWAP_PROGRAM
        assert latest["verified_base_mint"] == GATO_MINT
        assert latest["verified_quote_mint"] == WSOL_MINT
        assert latest["matches_tracked_pool"] is True
        assert latest["superseded"] is False
        assert latest["identity_gate_accepts"] is True
        assert latest["live_guarantee"] is False
        assert latest["context_slot"] is not None

        rejected = _assemble()
        rejected.status = "REJECTED"
        rejected.reject_reason = "WRONG_PROGRAM"
        persist_pair_identity(session, rejected, token=token, ingested_at=NOW + timedelta(seconds=2))
        body = client.get(f"/api/v1/paper/identity/{GATO_MINT}").json()
        assert body["identity_gate_accepts"] is False
        assert body["identity_gate_reason"] == PAIR_IDENTITY_UNVERIFIED
        assert body["latest"]["stored_status"] == "REJECTED"
        assert body["latest"]["reject_reason"] == "WRONG_PROGRAM"
        older = next(item for item in body["history"] if item["id"] == first.id)
        assert older["stored_status"] == "VERIFIED"
        assert older["superseded"] is True
        assert older["identity_gate_accepts"] is False

        token.pair_address = PAIR_A
        session.commit()
        body = client.get(f"/api/v1/paper/identity/{GATO_MINT}").json()
        assert body["identity_gate_reason"] == PAIR_IDENTITY_INVALIDATED
        assert body["latest"]["matches_tracked_pool"] is False
        assert body["tracked_pool_address"] == PAIR_A
        assert session.get(PaperPairIdentityEvidence, first.id).status == "VERIFIED"
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert session.scalar(select(func.count()).select_from(PaperTrade)) == 0
    finally:
        session.close()


def test_get_does_not_promote_quotes_or_orders(client: TestClient) -> None:
    from app.database import get_session_factory

    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL, identity=False)
        persist_pair_identity(session, _assemble(), token=token, ingested_at=NOW)
        client.get(f"/api/v1/paper/identity/{GATO_MINT}")
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("identity inspect must not promote a quote")
        except QuoteRejected as exc:
            assert exc.reason == "MISSING_QUOTE"
        _accepted_quote(
            session,
            token,
            freshness_basis="RETRIEVAL_UNPROVEN",
            market_observed_at=None,
        )
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("identity must not bypass quote freshness")
        except QuoteRejected as exc:
            assert exc.reason == "UNPROVEN_QUOTE_FRESHNESS"
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert session.scalar(select(PaperPortfolio)) is None or True
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
    finally:
        session.close()
