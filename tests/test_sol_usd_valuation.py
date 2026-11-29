"""Mocked independent SOL/USD and indicative GATO/WSOL valuation. No live HTTP or orders."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory, schema_creates_new_tables
from app.models import PaperMarketQuote, PaperOrder, PaperPortfolio
from app.services.indicative_pool_valuation import DISCREPANCY_RELATIVE_FLAG, value_indicative_pool
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, WSOL_MINT
from app.services.sol_usd_evidence import (
    MOCK_SOL_USD_PROVIDER,
    SOL_USD_MARKET_ID,
    inspect_sol_usd,
)
from tests.test_combined_quote_evidence import NOW, _reserves, _trade_obs
from tests.test_paper_quotes import _token, _wipe

GATO_UI = Decimal("19601828.931815")
WSOL_UI = Decimal("1898.481720483")
MOCK_SOL = Decimal("150")
TRADE_GATO_USD = Decimal("0.0068")


def _sol_payload(**overrides) -> dict:
    payload = {
        "provider": MOCK_SOL_USD_PROVIDER,
        "quote_mint": WSOL_MINT,
        "market_id": SOL_USD_MARKET_ID,
        "price_usd": str(MOCK_SOL),
        "observed_at": (NOW - timedelta(seconds=3)).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "retrieved_at": NOW.isoformat(),
        "provider_ref": "mock-sol-usd-1",
    }
    payload.update(overrides)
    return payload


def _sol(**overrides):
    return inspect_sol_usd(_sol_payload(**overrides), now=NOW, settings=get_settings())


def test_decimal_valuation_and_discrepancy_flag() -> None:
    reserves = _reserves()
    trade = _trade_obs()
    sol = _sol()
    assert sol.status == "VERIFIED"
    assert sol.freshness_basis == "PROVIDER_TIMESTAMP"
    assert sol.observed_at != sol.retrieved_at
    valued = value_indicative_pool(
        reserves=reserves, trade=trade, sol_usd=sol, now=NOW, settings=get_settings()
    )
    assert valued.executable is False
    assert valued.liquidity_usd is None
    assert valued.status == "VERIFIED"
    assert valued.base_ui_amount == GATO_UI
    assert valued.quote_ui_amount == WSOL_UI
    assert valued.quote_side_usd == WSOL_UI * MOCK_SOL
    assert valued.base_side_usd == GATO_UI * TRADE_GATO_USD
    assert valued.combined_indicative_usd == valued.quote_side_usd + valued.base_side_usd
    assert valued.reserve_implied_gato_sol == WSOL_UI / GATO_UI
    assert valued.reserve_implied_gato_usd == (WSOL_UI / GATO_UI) * MOCK_SOL
    assert valued.trade_observed_gato_usd == TRADE_GATO_USD
    assert valued.abs_gato_usd_diff == abs(valued.reserve_implied_gato_usd - TRADE_GATO_USD)
    assert valued.rel_gato_usd_diff == valued.abs_gato_usd_diff / TRADE_GATO_USD
    assert valued.rel_gato_usd_diff >= DISCREPANCY_RELATIVE_FLAG
    assert valued.discrepancy_flag is True
    assert valued.details["prices_are_averaged"] is False
    assert valued.details["sol_usd_is_mock"] is True


def test_zero_or_negative_sol_usd_rejected() -> None:
    assert inspect_sol_usd(_sol_payload(price_usd="0"), now=NOW).reject_reason == "INVALID_SOL_USD"
    assert inspect_sol_usd(_sol_payload(price_usd="-1"), now=NOW).reject_reason == "INVALID_SOL_USD"


def test_missing_future_and_stale_sol_usd() -> None:
    missing = inspect_sol_usd(_sol_payload(observed_at=None), now=NOW)
    assert missing.reject_reason == "MISSING_TIMESTAMP"
    assert missing.freshness_basis == "RETRIEVAL_UNPROVEN"
    future = (NOW + timedelta(seconds=20)).isoformat().replace("+00:00", "Z")
    assert inspect_sol_usd(_sol_payload(observed_at=future), now=NOW).reject_reason == "FUTURE_TIMESTAMP"
    stale = (NOW - timedelta(seconds=61)).isoformat().replace("+00:00", "Z")
    assert inspect_sol_usd(_sol_payload(observed_at=stale), now=NOW).reject_reason == "STALE_SOL_USD"


def test_wrong_market_identity() -> None:
    wrong_mint = inspect_sol_usd(_sol_payload(quote_mint=GATO_MINT), now=NOW)
    assert wrong_mint.reject_reason == "WRONG_MARKET"
    wrong_market = inspect_sol_usd(_sol_payload(market_id="coingecko:bitcoin/usd"), now=NOW)
    assert wrong_market.reject_reason == "WRONG_MARKET"


def test_stale_reserve_rejects_valuation() -> None:
    stale = _reserves(block_time=int((NOW - timedelta(seconds=61)).timestamp()))
    valued = value_indicative_pool(
        reserves=stale, trade=_trade_obs(), sol_usd=_sol(), now=NOW, settings=get_settings()
    )
    assert valued.status == "REJECTED"
    assert valued.reject_reason == "STALE_SLOT_TIME"
    assert valued.combined_indicative_usd is None
    assert valued.executable is False


def test_no_production_writes_or_quote_promotion() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        quotes = session.scalar(select(func.count()).select_from(PaperMarketQuote))
        valued = value_indicative_pool(
            reserves=_reserves(), trade=_trade_obs(), sol_usd=_sol(), now=NOW, settings=get_settings()
        )
        assert valued.status == "VERIFIED"
        session.expire_all()
        assert session.scalar(select(func.count()).select_from(PaperMarketQuote)) == quotes
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert session.scalar(select(PaperPortfolio)) is None
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("valuation must not become an executable quote")
        except QuoteRejected as exc:
            assert exc.reason == "MISSING_QUOTE"
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
        assert settings.paper_auto_trading is False
        assert settings.paper_max_quote_age_seconds == 60.0
        assert schema_creates_new_tables("sqlite:///./meme_hunter.db") is False
        assert schema_creates_new_tables(settings.database_url) is True
    finally:
        session.close()
