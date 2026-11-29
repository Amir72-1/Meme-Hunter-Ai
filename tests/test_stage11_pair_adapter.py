"""Stage 11 DexScreener pair-by-address adapter. Mocked HTTP only. No live network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.database import get_session_factory
from app.models import PaperMarketQuote, PaperOrder
from app.services.dexscreener_client import DexScreenerError
from app.services.dexscreener_pair_adapter import (
    PROVIDER_CLOCK_SKEW_SECONDS,
    SOURCE,
    fetch_pair_by_address_mocked,
    inspect_pair_by_address,
    pair_by_address_path,
)
from app.services.freshness_pilot import (
    FRESH,
    INSUFFICIENT_DATA,
    POOL_MISMATCH,
    STALE,
    TIMESTAMP_UNPROVEN,
)
from app.services.market_data_source_plan import (
    inventory_fee_like_fields,
    paper_cost_assumptions,
    provider_endpoint_comparison,
)
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN
from tests.dexscreener_fakes import ScriptedDex, pair_payload, run
from tests.test_paper_quotes import MINT, PAIR_A, PAIR_B, _wipe

WSOL = "So11111111111111111111111111111111111111112"
NOW = datetime(2026, 11, 22, 10, 55, tzinfo=timezone.utc)


def _ms(age_seconds: float) -> int:
    return int((NOW - timedelta(seconds=age_seconds)).timestamp() * 1000)


def _pair(**overrides) -> dict:
    payload = pair_payload(
        MINT,
        pairAddress=PAIR_A,
        dexId="pumpswap",
        priceUsd="1.25",
        liquidity={"usd": 25000},
        updatedAt=_ms(2),
    )
    payload.update(overrides)
    return payload


def test_exact_pair_match_fresh_when_updated_at_present() -> None:
    obs = inspect_pair_by_address(
        [_pair()],
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
        settings=get_settings(),
    )
    assert obs.pair_match is True
    assert obs.mint_ok is True
    assert obs.chain_ok is True
    assert obs.price_usd == 1.25
    assert obs.liquidity_usd == 25000
    assert obs.timestamp_field_used == "updatedAt"
    assert obs.timestamp_provenance == FRESHNESS_PROVIDER
    assert obs.freshness_class == FRESH
    assert obs.executable_quote is False
    assert obs.source == SOURCE


def test_wrong_pair_is_pool_mismatch() -> None:
    obs = inspect_pair_by_address(
        [_pair(pairAddress=PAIR_B)],
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
    )
    assert obs.pair_match is False
    assert obs.freshness_class == POOL_MISMATCH
    assert obs.reject_reason == "POOL_MISMATCH"
    assert obs.executable_quote is False


def test_wrong_mint_rejected() -> None:
    other = "Egixshu1ZCTsZdGfpCpAVKrWxJydAh98pGfa6vVSpump"
    obs = inspect_pair_by_address(
        [_pair(baseToken={"address": other, "symbol": "X"}, quoteToken={"address": WSOL})],
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
    )
    assert obs.mint_ok is False
    assert obs.freshness_class == INSUFFICIENT_DATA
    assert obs.reject_reason == "WRONG_MINT"


def test_missing_timestamp_is_unproven() -> None:
    payload = _pair()
    del payload["updatedAt"]
    obs = inspect_pair_by_address(payload, mint=MINT, tracked_pool=PAIR_A, retrieved_at=NOW)
    assert obs.freshness_class == TIMESTAMP_UNPROVEN
    assert obs.reject_reason == "MISSING_TIMESTAMP"
    assert obs.timestamp_provenance == FRESHNESS_UNPROVEN
    assert obs.provider_observed_at is None
    assert "pairCreatedAt" not in (obs.timestamp_fields_present or [])
    assert obs.details["pairCreatedAt_not_used_as_observation_time"] is True
    assert obs.executable_quote is False


def test_pair_created_at_is_not_observation_time() -> None:
    payload = _pair(pairCreatedAt=_ms(2))
    del payload["updatedAt"]
    obs = inspect_pair_by_address(payload, mint=MINT, tracked_pool=PAIR_A, retrieved_at=NOW)
    assert obs.freshness_class == TIMESTAMP_UNPROVEN
    assert obs.reject_reason == "MISSING_TIMESTAMP"
    assert obs.details.get("pair_created_provenance") == "PAIR_CREATED_AT_NOT_USED"


def test_invalid_timestamp_is_unproven() -> None:
    obs = inspect_pair_by_address(
        _pair(updatedAt="not-a-unix-time"),
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
    )
    assert obs.freshness_class == TIMESTAMP_UNPROVEN
    assert obs.reject_reason == "INVALID_TIMESTAMP"
    assert obs.executable_quote is False


def test_stale_timestamp() -> None:
    obs = inspect_pair_by_address(
        _pair(updatedAt=_ms(61)),
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
        settings=get_settings(),
    )
    assert obs.freshness_class == STALE
    assert obs.reject_reason == "STALE_PROVIDER_TIMESTAMP"
    assert obs.timestamp_provenance == FRESHNESS_PROVIDER
    assert obs.observation_age_seconds is not None and obs.observation_age_seconds > 60


def test_future_beyond_skew_is_unproven() -> None:
    future = int((NOW + timedelta(seconds=PROVIDER_CLOCK_SKEW_SECONDS + 5)).timestamp() * 1000)
    obs = inspect_pair_by_address(
        _pair(updatedAt=future),
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
    )
    assert obs.freshness_class == TIMESTAMP_UNPROVEN
    assert obs.reject_reason == "FUTURE_PROVIDER_TIMESTAMP"


def test_future_within_skew_is_fresh() -> None:
    within = int((NOW + timedelta(seconds=0.4)).timestamp() * 1000)
    obs = inspect_pair_by_address(
        _pair(updatedAt=within),
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
    )
    assert obs.freshness_class == FRESH
    assert obs.observation_age_seconds == 0.0
    assert obs.executable_quote is False


def test_missing_liquidity_stays_null() -> None:
    payload = _pair()
    del payload["liquidity"]
    obs = inspect_pair_by_address(payload, mint=MINT, tracked_pool=PAIR_A, retrieved_at=NOW)
    assert obs.liquidity_usd is None
    assert "liquidity.usd" in obs.missing_fields
    assert obs.freshness_class == FRESH
    assert obs.executable_quote is False


def test_provider_error() -> None:
    obs = inspect_pair_by_address(
        None,
        mint=MINT,
        tracked_pool=PAIR_A,
        retrieved_at=NOW,
        http_status=500,
        provider_error="DexScreener returned HTTP 500",
    )
    assert obs.freshness_class == INSUFFICIENT_DATA
    assert obs.reject_reason == "PROVIDER_UNAVAILABLE"
    assert obs.executable_quote is False


def test_price_denomination_mismatch() -> None:
    payload = _pair(priceUsd=None, priceNative="0.001")
    payload.pop("priceUsd", None)
    obs = inspect_pair_by_address(payload, mint=MINT, tracked_pool=PAIR_A, retrieved_at=NOW)
    assert obs.freshness_class == INSUFFICIENT_DATA
    assert obs.reject_reason == "UNSUPPORTED_PRICE_DENOMINATION"


def test_mocked_http_pair_by_address_path() -> None:
    script = ScriptedDex()
    script.pairs_by_address[PAIR_A] = [_pair()]

    async def body() -> None:
        async with script.client() as client:
            items = await fetch_pair_by_address_mocked(client, PAIR_A)
        assert items[0]["pairAddress"] == PAIR_A
        assert pair_by_address_path(PAIR_A) in script.calls

    run(body())
    assert all("api.geckoterminal" not in call for call in script.calls)


def test_mocked_http_404_is_error() -> None:
    script = ScriptedDex()

    async def body() -> None:
        async with script.client() as client:
            try:
                await client.get_pairs_by_address(PAIR_A)
            except DexScreenerError as exc:
                assert exc.status_code == 404
                return
            raise AssertionError("missing pair must not succeed")

    run(body())


def test_non_solana_chain_refused_by_client() -> None:
    script = ScriptedDex()

    async def body() -> None:
        async with script.client() as client:
            try:
                await client.get_pairs_by_address(PAIR_A, chain_id="ethereum")
            except DexScreenerError:
                return
            raise AssertionError("non-solana must refuse")

    run(body())
    assert script.calls == []


def test_no_production_database_writes() -> None:
    live = project_live_catalog_path()
    before = live.stat().st_mtime if live.exists() else None
    session = get_session_factory()()
    try:
        quotes_before = session.scalar(select(func.count()).select_from(PaperMarketQuote))
        orders_before = session.scalar(select(func.count()).select_from(PaperOrder))
        inspect_pair_by_address(_pair(), mint=MINT, tracked_pool=PAIR_A, retrieved_at=NOW)
        quotes_after = session.scalar(select(func.count()).select_from(PaperMarketQuote))
        orders_after = session.scalar(select(func.count()).select_from(PaperOrder))
        assert quotes_after == quotes_before
        assert orders_after == orders_before
    finally:
        session.close()
    if live.exists():
        assert live.stat().st_mtime == before


def test_stage10_shape_without_updated_at_is_unproven() -> None:
    """Stage 10 live Dex matches had price+liquidity and no parser timestamp keys."""

    payload = {
        "chainId": "solana",
        "pairAddress": PAIR_A,
        "baseToken": {"address": MINT},
        "quoteToken": {"address": WSOL},
        "priceUsd": "0.002546",
        "liquidity": {"usd": 172410.04},
    }
    obs = inspect_pair_by_address(payload, mint=MINT, tracked_pool=PAIR_A, retrieved_at=NOW)
    assert obs.pair_match is True
    assert obs.freshness_class == TIMESTAMP_UNPROVEN
    assert obs.timestamp_fields_present == []


def test_fee_inventory_does_not_invent_fields() -> None:
    payload = _pair()
    assert inventory_fee_like_fields(payload) == []
    with_fee = _pair(info={"lpFeeBps": 20})
    assert "info.lpFeeBps" in inventory_fee_like_fields(with_fee)
    comparison = provider_endpoint_comparison()
    assert comparison["dexscreener_token_pairs"]["authoritative_observation_timestamp"] is False
    assert comparison["dexscreener_pair_by_address"]["authoritative_observation_timestamp"] is False
    assert comparison["geckoterminal_pool"]["authoritative_observation_timestamp"] is False
    assert comparison["geckoterminal_trades"]["authoritative_observation_timestamp"] is True
    costs = paper_cost_assumptions(get_settings())
    assert costs["paper_fee_bps"] == 30.0
    assert costs["paper_slippage_bps"] == 50.0
    assert costs["execution_implemented"] is False


def test_adapter_does_not_place_orders() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        inspect_pair_by_address(_pair(), mint=MINT, tracked_pool=PAIR_A, retrieved_at=NOW)
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
    finally:
        session.close()
