"""GeckoTerminal pool-trade inspection. Mocked HTTP only. No paper orders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import PaperOrder, PaperPortfolio
from app.services.geckoterminal_trades import (
    GeckoTerminalClient,
    TradeInspectError,
    inspect_latest_pool_trade,
    probe_pool_trades,
    trades_path,
)
from app.timeutil import utc_now
from tests.dexscreener_fakes import run
from tests.test_paper_quotes import MINT, PAIR_A, _token, _wipe

WSOL = "So11111111111111111111111111111111111111112"
POOL = PAIR_A
OTHER_POOL = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"


def _ts(offset_seconds: float = 1) -> str:
    stamp = datetime.now(timezone.utc) - timedelta(seconds=offset_seconds)
    return stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _trade(**overrides) -> dict:
    attrs = {
        "block_number": 100,
        "tx_hash": "5" * 64,
        "from_token_amount": "1.0",
        "to_token_amount": "10.0",
        "price_from_in_usd": "150.0",
        "price_to_in_usd": "0.0068",
        "block_timestamp": _ts(2),
        "kind": "buy",
        "volume_in_usd": "150.0",
        "from_token_address": WSOL,
        "to_token_address": MINT,
        "is_anomalous": False,
    }
    attrs.update(overrides)
    return {
        "id": f"solana_{POOL}_tx1",
        "type": "trade",
        "attributes": attrs,
        "relationships": {"pool": {"data": {"id": f"solana_{POOL}", "type": "pool"}}},
    }


def _payload(*trades: dict) -> dict:
    return {"data": list(trades)}


def test_fresh_buy_trade_maps_gato_price() -> None:
    obs = inspect_latest_pool_trade(
        _payload(_trade()),
        pool_address=POOL,
        token_mint=MINT,
        settings=get_settings(),
    )
    assert obs.executable_quote is False
    assert obs.price_usd is not None
    assert str(obs.price_usd) == "0.0068"
    assert obs.tx_hash is not None
    assert obs.trade_id is not None
    assert obs.kind == "buy"


def test_wrong_pool_rejected() -> None:
    try:
        inspect_latest_pool_trade(
            _payload(_trade()),
            pool_address=OTHER_POOL,
            token_mint=MINT,
            settings=get_settings(),
        )
        raise AssertionError("wrong pool must reject")
    except TradeInspectError as exc:
        assert exc.reason == "WRONG_POOL"


def test_wrong_token_rejected() -> None:
    try:
        inspect_latest_pool_trade(
            _payload(_trade(to_token_address=WSOL, from_token_address=WSOL, kind="buy")),
            pool_address=POOL,
            token_mint=MINT,
            settings=get_settings(),
        )
        raise AssertionError("wrong token must reject")
    except TradeInspectError as exc:
        assert exc.reason == "WRONG_TOKEN"


def test_ambiguous_both_sides_rejected() -> None:
    try:
        inspect_latest_pool_trade(
            _payload(_trade(from_token_address=MINT, to_token_address=MINT)),
            pool_address=POOL,
            token_mint=MINT,
            settings=get_settings(),
        )
        raise AssertionError("ambiguous mint must reject")
    except TradeInspectError as exc:
        assert exc.reason == "AMBIGUOUS_TOKEN_PRICE"


def test_kind_conflicts_with_token_side() -> None:
    try:
        inspect_latest_pool_trade(
            _payload(_trade(kind="sell", from_token_address=WSOL, to_token_address=MINT)),
            pool_address=POOL,
            token_mint=MINT,
            settings=get_settings(),
        )
        raise AssertionError("direction mismatch must reject")
    except TradeInspectError as exc:
        assert exc.reason == "AMBIGUOUS_DIRECTION"


def test_stale_trade_rejected() -> None:
    try:
        inspect_latest_pool_trade(
            _payload(_trade(block_timestamp=_ts(120))),
            pool_address=POOL,
            token_mint=MINT,
            settings=get_settings(),
        )
        raise AssertionError("stale trade must reject")
    except TradeInspectError as exc:
        assert exc.reason == "STALE_TRADE"


def test_future_timestamp_rejected() -> None:
    future = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
    try:
        inspect_latest_pool_trade(
            _payload(_trade(block_timestamp=future)),
            pool_address=POOL,
            token_mint=MINT,
            settings=get_settings(),
        )
        raise AssertionError("future timestamp must reject")
    except TradeInspectError as exc:
        assert exc.reason == "FUTURE_TIMESTAMP"


def test_missing_timestamp_does_not_use_retrieval_time() -> None:
    try:
        inspect_latest_pool_trade(
            _payload(_trade(block_timestamp=None)),
            pool_address=POOL,
            token_mint=MINT,
            settings=get_settings(),
            retrieved_at=utc_now(),
        )
        raise AssertionError("missing timestamp must reject")
    except TradeInspectError as exc:
        assert exc.reason == "MISSING_TIMESTAMP"


def test_mocked_http_probe_does_not_place_orders() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        _token(session)
        orders_before = session.scalar(select(func.count()).select_from(PaperOrder)) or 0

        def handler(request: httpx.Request) -> httpx.Response:
            assert trades_path("solana", POOL) in request.url.path
            return httpx.Response(200, json=_payload(_trade()))

        async def body():
            async with GeckoTerminalClient(transport=httpx.MockTransport(handler)) as client:
                return await probe_pool_trades(
                    pool_address=POOL,
                    token_mint=MINT,
                    client=client,
                )

        probe = run(body())
        assert probe.indexed is True
        assert probe.observation is not None
        assert probe.observation.executable_quote is False
        assert probe.suitable_for_quote_development is True
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == orders_before
    finally:
        session.close()
