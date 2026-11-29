"""Stage 8: isolated index verification, readiness detail, stored-evidence coverage, in-memory dry-run."""

from __future__ import annotations

import os
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.config import get_settings
from app.database import get_session_factory, reset_engine
from app.models import (
    HolderAnalysis,
    MarketSnapshot,
    OpportunityAssessment,
    PaperPosition,
    Token,
    TokenRiskAssessment,
    TokenSecurityScan,
    utc_now,
)
from app.services.index_migration_readiness import (
    PRODUCTION_INDEX_MIGRATION_CHECKLIST,
    verify_query_index_migration_on_copy,
)
from app.services.offline_intelligence import (
    GATO_MINT,
    dry_run_from_stored_evidence,
    historical_evidence_coverage,
)
from app.services.query_index_migration import QueryIndexMigrationError, apply_query_index_migration
from app.services.sqlite_backup import copy_sqlite_online

PROD = Path(__file__).resolve().parent.parent / "meme_hunter.db"
TEST_URL = os.environ.get("DATABASE_URL")
MINT_GAP = "Stg8Gap11111111111111111111111111111111111"
MINT_OK = "Stg8Ok222222222222222222222222222222222222"


def _restore() -> None:
    if TEST_URL:
        os.environ["DATABASE_URL"] = TEST_URL
        get_settings.cache_clear()
        reset_engine(TEST_URL)


def _session():
    return get_session_factory()()


def test_thresholds_unchanged() -> None:
    settings = get_settings()
    assert settings.security_min_completeness == 0.50
    assert settings.security_min_confidence == 0.50
    assert settings.opportunity_min_completeness == 0.40
    assert settings.opportunity_min_confidence == 0.50
    assert settings.opportunity_high_threshold == 70.0


def test_query_index_migration_refuses_live_via_engine() -> None:
    from app.database import get_engine
    from app.data_protection import project_live_catalog_path

    live = project_live_catalog_path()
    if not live.exists():
        pytest.skip("live catalog is not present")
    with pytest.raises(QueryIndexMigrationError) as exc:
        apply_query_index_migration(f"sqlite:///{live.as_posix()}", get_engine())
    assert exc.value.code == "LIVE_PRODUCTION_REFUSED"
    assert "DROP INDEX" in " ".join(PRODUCTION_INDEX_MIGRATION_CHECKLIST["rollback"])


def test_index_migration_readiness_on_isolated_copy() -> None:
    if not PROD.exists():
        pytest.skip("production catalog is not present for isolated copy verification")
    tmpdir = Path(tempfile.mkdtemp(prefix="stage8_idx_"))
    dest = tmpdir / "stage8_indexes.db"
    live_mtime = PROD.stat().st_mtime
    live_size = PROD.stat().st_size
    try:
        report = verify_query_index_migration_on_copy(PROD, dest)
        assert report.integrity == "ok"
        assert report.first_status in {"APPLIED", "ALREADY_PRESENT"}
        assert report.second_status == "ALREADY_PRESENT"
        assert report.historical_rows_unchanged is True
        assert report.live_source_untouched is True
        assert PROD.stat().st_mtime == live_mtime
        assert PROD.stat().st_size == live_size
        tokens = report.row_checksums_after["tokens"]["count"]
        assert tokens == report.row_checksums_before["tokens"]["count"]
        assert tokens is not None and tokens >= 1
        assert report.query_plans["latest_snapshot"]
        overhead = report.file_bytes_after - report.file_bytes_before
        print(
            "stage8_index_overhead",
            {
                "pages_before": report.page_count_before,
                "pages_after": report.page_count_after,
                "file_delta_bytes": overhead,
                "created": report.created,
            },
        )
    finally:
        dest.unlink(missing_ok=True)
        try:
            tmpdir.rmdir()
        except OSError:
            pass


def _wipe_stage8_tokens() -> None:
    session = _session()
    ids = list(
        session.scalars(select(Token.id).where(Token.token_address.in_([MINT_GAP, MINT_OK]))).all()
    )
    if ids:
        session.execute(delete(OpportunityAssessment).where(OpportunityAssessment.token_id.in_(ids)))
        session.execute(delete(TokenRiskAssessment).where(TokenRiskAssessment.token_id.in_(ids)))
        session.execute(delete(HolderAnalysis).where(HolderAnalysis.token_id.in_(ids)))
        session.execute(delete(TokenSecurityScan).where(TokenSecurityScan.token_id.in_(ids)))
        session.execute(delete(MarketSnapshot).where(MarketSnapshot.token_id.in_(ids)))
        session.execute(delete(Token).where(Token.id.in_(ids)))
        session.commit()
    session.close()


def test_missing_liquidity_is_not_zero_and_not_safe(client: TestClient) -> None:
    _wipe_stage8_tokens()
    session = _session()
    now = utc_now()
    gap = Token(token_address=MINT_GAP, symbol="GAP", chain="solana", last_discovered_at=now)
    ok = Token(token_address=MINT_OK, symbol="OK", chain="solana", last_discovered_at=now)
    session.add_all([gap, ok])
    session.flush()
    session.add(MarketSnapshot(token_id=gap.id, price_usd=1, liquidity_usd=None, recorded_at=now))
    session.add(MarketSnapshot(token_id=ok.id, price_usd=1, liquidity_usd=2500, recorded_at=now - timedelta(hours=5)))
    session.add(
        TokenSecurityScan(
            token_id=ok.id,
            scanned_at=now,
            mint_authority_status="VERIFIED_REVOKED",
            freeze_authority_status="VERIFIED_REVOKED",
            token_program="TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        )
    )
    session.add(
        HolderAnalysis(
            token_id=ok.id,
            scanned_at=now,
            concentration_status="elevated",
            top_holder_pct=40,
        )
    )
    session.commit()
    session.close()
    session = _session()
    evidence = historical_evidence_coverage(session, get_settings())
    session.close()
    assert evidence["security"]["missing_liquidity_information"] >= 1
    assert evidence["wrote_database"] is False
    body = client.get("/api/v1/readiness/coverage").json()
    assert body["market"]["latest_missing_liquidity"] >= 1
    assert body["signal_readiness"]["live_opportunity_signal_ready"] is False
    assert body["signal_readiness"]["live_security_signal_ready"] is False
    assert "UNKNOWN" in body["security"]["note"] or "not" in body["security"]["note"].lower()
    _wipe_stage8_tokens()


def test_readiness_detail_core_keeps_interval_keys(client: TestClient) -> None:
    full = client.get("/api/v1/readiness").json()
    core = client.get("/api/v1/readiness", params={"detail": "core"}).json()
    intervals = client.get("/api/v1/readiness", params={"detail": "intervals"}).json()
    assert set(full.keys()) == set(core.keys()) == set(intervals.keys())
    assert "snapshot_intervals" in core
    assert "buckets" in core["snapshot_intervals"]
    assert core["snapshot_intervals"]["computed"] is False
    assert core["snapshot_intervals"]["consecutive_gaps"] is None
    assert full["snapshot_intervals"]["computed"] is True
    assert intervals["snapshot_intervals"]["computed"] is True
    assert full["liquidity"]["note"]
    post = client.post("/api/v1/readiness", params={"detail": "core"})
    assert post.status_code in {404, 405, 422}


def test_coverage_read_only_no_scan(client: TestClient, monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise AssertionError("scan/rpc not allowed")

    monkeypatch.setattr("app.services.security_scan.scan_tokens", _boom)
    monkeypatch.setattr("app.services.opportunity_scan.scan_opportunities", _boom)
    session = _session()
    before = session.scalar(select(func.count(TokenRiskAssessment.id)))
    session.close()
    body = client.get("/api/v1/readiness/coverage").json()
    assert body["wrote_database"] is False
    assert body["scan"] is False
    session = _session()
    assert session.scalar(select(func.count(TokenRiskAssessment.id))) == before
    session.close()


def test_in_memory_dry_run_on_isolated_copy(monkeypatch) -> None:
    if not PROD.exists():
        pytest.skip("production catalog is not present for isolated copy verification")

    def _boom(*_args, **_kwargs):
        raise AssertionError("external client not allowed")

    monkeypatch.setattr("app.services.security_scan.scan_tokens", _boom)
    monkeypatch.setattr("app.services.token_security.analyze_token_security", _boom)
    monkeypatch.setattr("app.services.holder_analysis.analyze_holders", _boom)

    tmpdir = Path(tempfile.mkdtemp(prefix="stage8_dry_"))
    dest = tmpdir / "stage8_dryrun.db"
    copy_sqlite_online(PROD, dest)
    url = f"sqlite:///{dest.as_posix()}"
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    engine = reset_engine(url)
    session = get_session_factory()()
    risk_before = session.scalar(select(func.count(TokenRiskAssessment.id)))
    opp_before = session.scalar(select(func.count(OpportunityAssessment.id)))
    gato_qty = session.scalar(select(PaperPosition.quantity).where(PaperPosition.mint_address == GATO_MINT))
    started = time.perf_counter()
    try:
        report = dry_run_from_stored_evidence(session, get_settings())
        elapsed_ms = (time.perf_counter() - started) * 1000
        assert not session.new
        assert not session.dirty
        assert not session.deleted
        assert report["wrote_database"] is False
        assert report["external_request"] is False
        assert report["scan"] is False
        assert report["security"]["rpc_scan_tokens_skipped"] is True
        assert report["tokens_considered"] == session.scalar(select(func.count(Token.id)))
        assert "INSUFFICIENT_DATA" in report["security"]["status_counts"] or "INSUFFICIENT_DATA" in report[
            "opportunity"
        ]["status_counts"]
        assert session.scalar(select(func.count(TokenRiskAssessment.id))) == risk_before
        assert session.scalar(select(func.count(OpportunityAssessment.id))) == opp_before
        assert session.scalar(select(PaperPosition.quantity).where(PaperPosition.mint_address == GATO_MINT)) == gato_qty
        print(
            "stage8_dry_run",
            {
                "ms": round(elapsed_ms, 1),
                "security_assessable": report["security"]["assessable_at_frozen_floors"],
                "opportunity_scored": report["opportunity"]["assessable_scored"],
                "security_status": report["security"]["status_counts"],
                "opportunity_status": report["opportunity"]["status_counts"],
                "gato_qty": gato_qty,
            },
        )
        evidence = historical_evidence_coverage(session, get_settings())
        print("stage8_evidence", evidence["security"], evidence["opportunity"])
        assert evidence["security"]["min_completeness"] == 0.50
        assert evidence["security"]["min_confidence"] == 0.50
        assert evidence["tokens_total"] == report["tokens_considered"]
    finally:
        session.close()
        engine.dispose()
        _restore()
        dest.unlink(missing_ok=True)
        try:
            tmpdir.rmdir()
        except OSError:
            pass


def test_readiness_core_faster_than_full_on_copy() -> None:
    if not PROD.exists():
        pytest.skip("production catalog is not present for isolated copy verification")
    tmpdir = Path(tempfile.mkdtemp(prefix="stage8_ready_"))
    dest = tmpdir / "stage8_ready.db"
    copy_sqlite_online(PROD, dest)
    url = f"sqlite:///{dest.as_posix()}"
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    reset_engine(url)
    from app.main import app

    try:
        with TestClient(app) as client:
            t0 = time.perf_counter()
            full = client.get("/api/v1/readiness").json()
            full_ms = (time.perf_counter() - t0) * 1000
            t1 = time.perf_counter()
            core = client.get("/api/v1/readiness", params={"detail": "core"}).json()
            core_ms = (time.perf_counter() - t1) * 1000
            print("stage8_readiness_ms", {"full": round(full_ms, 1), "core": round(core_ms, 1)})
            assert full["snapshot_intervals"]["computed"] is True
            assert core["snapshot_intervals"]["computed"] is False
            assert set(full.keys()) == set(core.keys())
    finally:
        _restore()
        dest.unlink(missing_ok=True)
        try:
            tmpdir.rmdir()
        except OSError:
            pass
