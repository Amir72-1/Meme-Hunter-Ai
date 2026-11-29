"""Append-only combined evidence store and read-only inspection API. Mocked only."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import PaperCombinedEvidence, PaperMarketQuote, PaperOrder, PaperPortfolio
from app.services.combined_evidence_store import (
    CombinedEvidenceStoreError,
    inspect_combined_evidence,
    persist_combined_evidence,
)
from app.services.combined_quote_evidence import evaluate_combined_quote_evidence
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from tests.test_combined_quote_evidence import NOW, _reserves, _trade_obs
from tests.test_paper_quotes import _token, _wipe


def _verified(**kwargs):
    return evaluate_combined_quote_evidence(_trade_obs(), _reserves(), now=NOW, **kwargs)


def test_append_only_inserts_and_provenance() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        first = persist_combined_evidence(session, _verified(), ingested_at=NOW)
        later = persist_combined_evidence(
            session, _verified(), ingested_at=NOW + timedelta(seconds=10)
        )
        assert first.id != later.id
        assert later.previous_evidence_id == first.id
        assert first.mint_address == GATO_MINT
        assert first.pool_address == GATO_POOL
        assert first.price_source == "geckoterminal_pool_trades"
        assert first.reserve_source == "solana_rpc_pumpswap_vaults"
        assert first.price_observed_at != first.reserve_observed_at
        assert first.price_observed_at is not None
        assert first.reserve_observed_at is not None
        assert first.price_observed_at != first.ingested_at
        assert first.tx_signature == "g" * 64
        assert first.trade_block_number == 470059100
        assert first.reserve_snapshot_slot == 470059156
        assert first.base_decimals == 6
        assert first.quote_decimals == 9
        assert first.liquidity_usd is None
        assert first.executable == 0
        assert first.token_id == token.id
        session.expire_all()
        unchanged = session.get(PaperCombinedEvidence, first.id)
        assert unchanged.tx_signature == first.tx_signature
        assert unchanged.ingested_at == NOW
        assert session.scalar(select(func.count()).select_from(PaperCombinedEvidence)) == 2
        assert session.scalar(select(func.count()).select_from(PaperMarketQuote)) == 0
    finally:
        session.close()


def test_stale_historical_verified_is_not_currently_fresh() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        persist_combined_evidence(session, _verified(), ingested_at=NOW)
        aged = inspect_combined_evidence(
            session, GATO_MINT, now=NOW + timedelta(seconds=120), settings=get_settings()
        )
        latest = aged["latest"]
        assert latest["stored_status"] == "VERIFIED"
        assert latest["currently_fresh"] is False
        assert latest["price_current_status"] == "STALE"
        assert latest["reserve_current_status"] == "STALE"
        assert latest["executable"] is False
        fresh = inspect_combined_evidence(session, GATO_MINT, now=NOW, settings=get_settings())
        assert fresh["latest"]["currently_fresh"] is True
        assert fresh["latest"]["price_current_status"] == "FRESH"
        assert fresh["latest"]["reserve_current_status"] == "FRESH"
        assert fresh["executable"] is False
    finally:
        session.close()


def test_missing_timestamps_and_rejected_evidence() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        missing = evaluate_combined_quote_evidence(None, _reserves(), now=NOW)
        row = persist_combined_evidence(session, missing, ingested_at=NOW)
        assert row.status == "REJECTED"
        assert row.reject_reason == "MISSING_TRADE"
        presented = inspect_combined_evidence(session, GATO_MINT, now=NOW, settings=get_settings())
        assert presented["latest"]["price_current_status"] == "MISSING_TIMESTAMP"
        assert presented["latest"]["currently_fresh"] is False
        wrong = _trade_obs()
        wrong.pool_address = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        rejected = evaluate_combined_quote_evidence(wrong, _reserves(), now=NOW)
        persist_combined_evidence(session, rejected, ingested_at=NOW + timedelta(seconds=1))
        latest = inspect_combined_evidence(session, GATO_MINT, now=NOW, settings=get_settings())["latest"]
        assert latest["reject_reason"] == "WRONG_POOL"
        assert latest["stored_status"] == "REJECTED"
        mint_wrong = _trade_obs()
        mint_wrong.token_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
        persist_combined_evidence(
            session,
            evaluate_combined_quote_evidence(mint_wrong, _reserves(), now=NOW),
            ingested_at=NOW + timedelta(seconds=2),
        )
        assert inspect_combined_evidence(session, GATO_MINT, now=NOW)["latest"]["reject_reason"] == "WRONG_TOKEN_MINT"
    finally:
        session.close()


def test_invalid_identity_not_stored() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        evidence = _verified()
        evidence.expected_base_mint = "not-a-key"
        try:
            persist_combined_evidence(session, evidence, ingested_at=NOW)
            raise AssertionError("invalid mint must not persist")
        except CombinedEvidenceStoreError as exc:
            assert exc.reason == "INVALID_IDENTITY"
        assert session.scalar(select(func.count()).select_from(PaperCombinedEvidence)) == 0
    finally:
        session.close()


def test_no_historical_rewrite() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        first = persist_combined_evidence(session, _verified(), ingested_at=NOW)
        persist_combined_evidence(session, _verified(), ingested_at=NOW + timedelta(seconds=3))
        session.expire_all()
        loaded = session.get(PaperCombinedEvidence, first.id)
        assert loaded.tx_signature == first.tx_signature
        assert loaded.status == "VERIFIED"
        assert loaded.executable == 0
        assert loaded.ingested_at == NOW
        assert loaded.liquidity_usd is None
        assert session.scalar(select(func.count()).select_from(PaperCombinedEvidence)) == 2
    finally:
        session.close()


def test_not_selected_as_executable_quote_and_no_orders() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        persist_combined_evidence(session, _verified(), ingested_at=NOW)
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("combined evidence must not become an executable quote")
        except QuoteRejected as exc:
            assert exc.reason == "MISSING_QUOTE"
        assert session.scalar(select(func.count()).select_from(PaperMarketQuote)) == 0
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert session.scalar(select(PaperPortfolio)) is None
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
        assert settings.paper_auto_trading is False
        assert settings.paper_max_quote_age_seconds == 60.0
    finally:
        session.close()


def test_readonly_api_no_external_calls(client: TestClient, monkeypatch) -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        persist_combined_evidence(session, _verified(), ingested_at=NOW)
        before = session.scalar(select(func.count()).select_from(PaperCombinedEvidence))

        async def boom(*_args, **_kwargs):
            raise AssertionError("GET evidence must not call external providers")

        monkeypatch.setattr(
            "app.services.geckoterminal_trades.GeckoTerminalClient.get_pool_trades", boom
        )
        monkeypatch.setattr(
            "app.services.geckoterminal_trades.GeckoTerminalClient.get_pool", boom
        )
        monkeypatch.setattr("app.services.solana_rpc.SolanaRpcClient.rpc", boom)
        empty = client.get("/api/v1/paper/evidence/not-a-mint")
        assert empty.status_code == 400
        response = client.get(f"/api/v1/paper/evidence/{GATO_MINT}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["executable"] is False
        assert payload["external_request"] is False
        assert payload["wrote_database"] is False
        assert payload["quote_loader_source"] is False
        assert payload["latest"]["stored_status"] == "VERIFIED"
        assert payload["latest"]["executable"] is False
        assert payload["latest"]["liquidity_usd"] is None
        assert payload["count"] >= 1
        session.expire_all()
        after = session.scalar(select(func.count()).select_from(PaperCombinedEvidence))
        assert after == before
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
    finally:
        session.close()
