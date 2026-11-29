"""GeckoTerminal paper quote construction. Mocked HTTP. No live orders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import MarketSnapshot, PaperMarketQuote, PaperOrder, PaperPortfolio
from app.services.geckoterminal_quote import (
    LIQUIDITY_SOURCE,
    PRICE_SOURCE,
    PoolLiquidityObservation,
    collect_gecko_quote,
    construct_gecko_quote,
    inspect_pool_liquidity,
    persist_gecko_quote,
)
from app.services.geckoterminal_trades import GeckoTerminalClient, inspect_latest_pool_trade
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN, paper_quote_is_executable
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.timeutil import utc_now
from tests.dexscreener_fakes import run
from tests.test_geckoterminal_trades import MINT, OTHER_POOL, POOL, _payload, _trade, _ts
from tests.test_paper_quotes import _token, _wipe


def _pool_detail(address: str = POOL, reserve: str | None = "250000.12", **attrs) -> dict:
    payload_attrs = {
        "address": address,
        "name": "GATO / SOL",
        "pool_created_at": "2024-01-01T00:00:00Z",
        "reserve_in_usd": reserve,
    }
    payload_attrs.update(attrs)
    return {"data": {"id": f"solana_{address}", "type": "pool", "attributes": payload_attrs}}


def _trade_obs(**overrides):
    return inspect_latest_pool_trade(
        _payload(_trade(**overrides)),
        pool_address=POOL,
        token_mint=MINT,
        settings=get_settings(),
    )


def test_construct_maps_price_and_rejects_unproven_liquidity() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session)
        trade = _trade_obs()
        liquidity = inspect_pool_liquidity(_pool_detail(), pool_address=POOL)
        assert liquidity.observed_at is None
        assert liquidity.freshness_basis == FRESHNESS_UNPROVEN
        built = construct_gecko_quote(trade, liquidity, token=token, settings=get_settings())
        assert built.reject_reason == "UNPROVEN_LIQUIDITY_FRESHNESS"
        assert built.status == "REJECTED"
        assert built.executable is False
        assert str(built.price_usd) == "0.0068"
        assert built.market_observed_at == trade.block_timestamp
        assert built.pair_address == POOL
        row = persist_gecko_quote(session, token, built)
        assert row.id is not None
        assert row.price_source == PRICE_SOURCE
        assert row.liquidity_source == LIQUIDITY_SOURCE
        assert row.tx_signature == trade.tx_hash
        assert paper_quote_is_executable(row, get_settings()) is False
        try:
            load_executable_quote(session, token, get_settings())
            raise AssertionError("unproven liquidity must not execute")
        except QuoteRejected as exc:
            assert exc.reason == "UNPROVEN_LIQUIDITY_FRESHNESS"
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
    finally:
        session.close()


def test_missing_liquidity_blocks() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session)
        trade = _trade_obs()
        liquidity = inspect_pool_liquidity(_pool_detail(reserve=None), pool_address=POOL)
        built = construct_gecko_quote(trade, liquidity, token=token)
        assert built.reject_reason == "MISSING_LIQUIDITY"
        persist_gecko_quote(session, token, built)
        try:
            load_executable_quote(session, token, get_settings())
            raise AssertionError("missing liquidity must not execute")
        except QuoteRejected as exc:
            assert exc.reason == "MISSING_LIQUIDITY"
    finally:
        session.close()


def test_wrong_pool_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session)
        trade = _trade_obs()
        try:
            inspect_pool_liquidity(_pool_detail(address=OTHER_POOL), pool_address=POOL)
            raise AssertionError("wrong pool must reject")
        except Exception as exc:
            assert getattr(exc, "reason", None) == "WRONG_POOL"
        liquidity = PoolLiquidityObservation(
            pool_address=OTHER_POOL,
            reserve_in_usd=None,
            observed_at=None,
            freshness_basis=FRESHNESS_UNPROVEN,
            retrieved_at=utc_now(),
            pool_created_at=None,
            reject_reason="WRONG_POOL",
            detail="wrong",
        )
        built = construct_gecko_quote(trade, liquidity, token=token)
        assert built.reject_reason == "PAIR_MISMATCH"
    finally:
        session.close()


def test_future_and_stale_trades_rejected() -> None:
    future = (datetime.now(timezone.utc) + timedelta(seconds=20)).isoformat()
    try:
        _trade_obs(block_timestamp=future)
        raise AssertionError("future must reject")
    except Exception as exc:
        assert getattr(exc, "reason", None) == "FUTURE_TIMESTAMP"
    try:
        _trade_obs(block_timestamp=_ts(120))
        raise AssertionError("stale must reject")
    except Exception as exc:
        assert getattr(exc, "reason", None) == "STALE_TRADE"


def test_ambiguous_mapping_rejected() -> None:
    try:
        _trade_obs(from_token_address=MINT, to_token_address=MINT)
        raise AssertionError("ambiguous must reject")
    except Exception as exc:
        assert getattr(exc, "reason", None) == "AMBIGUOUS_TOKEN_PRICE"


def test_snapshot_still_not_executable() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session)
        session.add(
            MarketSnapshot(
                token_id=token.id,
                price_usd=0.007,
                liquidity_usd=250000,
                recorded_at=utc_now(),
                pair_address=POOL,
                discovery_source="test",
            )
        )
        session.commit()
        try:
            load_executable_quote(session, token, get_settings())
            raise AssertionError("snapshot must not execute")
        except QuoteRejected as exc:
            assert exc.reason == "MISSING_QUOTE"
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert session.scalar(select(PaperPortfolio)) is None
    finally:
        session.close()


def test_proven_liquidity_would_be_accepted_without_orders() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session)
        trade = _trade_obs()
        liquidity = PoolLiquidityObservation(
            pool_address=POOL,
            reserve_in_usd=trade.price_usd and __import__("decimal").Decimal("250000"),
            observed_at=trade.block_timestamp,
            freshness_basis=FRESHNESS_PROVIDER,
            retrieved_at=utc_now(),
            pool_created_at=None,
            reject_reason=None,
            detail="test-only independently timestamped liquidity",
        )
        built = construct_gecko_quote(trade, liquidity, token=token)
        assert built.status == "ACCEPTED"
        assert built.executable is True
        row = persist_gecko_quote(session, token, built)
        assert paper_quote_is_executable(row, get_settings()) is True
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
    finally:
        session.close()


def test_collect_mocked_http_persists_non_executable() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session)

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith("/trades"):
                return httpx.Response(200, json=_payload(_trade()))
            if POOL in path:
                return httpx.Response(200, json=_pool_detail())
            return httpx.Response(404, json={})

        async def body():
            async with GeckoTerminalClient(transport=httpx.MockTransport(handler)) as client:
                return await collect_gecko_quote(session, token, pool_address=POOL, client=client)

        row, built = run(body())
        assert built.reject_reason == "UNPROVEN_LIQUIDITY_FRESHNESS"
        assert row.status == "REJECTED"
        assert paper_quote_is_executable(row, get_settings()) is False
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert get_settings().paper_auto_entry_enabled is False
        assert get_settings().paper_auto_exit_enabled is False
    finally:
        session.close()
