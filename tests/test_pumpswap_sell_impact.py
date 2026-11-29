"""Hypothetical PumpSwap SELL impact and GATO entry audit. Mocked only. No orders on production."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, ROUND_DOWN

from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import PaperMarketQuote, PaperOrder, PaperPortfolio, PaperPosition, PaperTrade
from app.services.paper_money import money, quantity
from app.services.paper_position_audit import audit_paper_entry
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.services.paper_simulator import plan_fill
from app.services.paper_trading import ensure_default_portfolio, simulate_manual_order
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, WSOL_MINT, assemble_onchain_liquidity
from app.services.pumpswap_sell_impact import (
    DOCUMENTED_LP_FEE_BPS,
    DOCUMENTED_PROTOCOL_FEE_BPS,
    estimate_pumpswap_sell,
)
from tests.test_combined_quote_evidence import NOW, OTHER_MINT, OTHER_POOL, _reserves, _trade_obs
from tests.test_paper_quotes import _token, _wipe
from tests.test_pumpswap_liquidity import _mint, _pool_account, _vault
from tests.test_sol_usd_valuation import _sol

POSITION_UI = Decimal("4.911132323928662266")
COST_BASIS = Decimal("4.98504487")


def _estimate(**overrides):
    kwargs = {
        "reserves": _reserves(),
        "sol_usd": _sol(),
        "sell_ui_amount": POSITION_UI,
        "cost_basis_usd": COST_BASIS,
        "position_ui_amount": POSITION_UI,
        "lp_fee_bps": DOCUMENTED_LP_FEE_BPS,
        "protocol_fee_bps": DOCUMENTED_PROTOCOL_FEE_BPS,
        "creator_fee_bps": 0,
        "virtual_quote_reserves": 0,
        "settings": get_settings(),
        "now": NOW,
        "trade_observed_at": NOW - timedelta(seconds=8),
    }
    kwargs.update(overrides)
    return estimate_pumpswap_sell(**kwargs)


def test_entry_quote_provenance_and_units() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        row = PaperMarketQuote(
            token_id=token.id,
            mint_address=token.token_address,
            pair_address=OTHER_POOL,
            price_usd=1.01,
            liquidity_usd=25000,
            source="dexscreener_on_demand",
            retrieved_at=NOW,
            market_observed_at=NOW - timedelta(seconds=5),
            freshness_basis="PROVIDER_TIMESTAMP",
            status="ACCEPTED",
            pair_match_status="TRACKED_PAIR",
            cache_hit=0,
        )
        session.add(row)
        session.commit()
        portfolio = ensure_default_portfolio(session, get_settings())
        order = PaperOrder(
            portfolio_id=portfolio.id,
            client_order_id="historical-gato-buy",
            token_id=token.id,
            mint_address=GATO_MINT,
            side="BUY",
            status="FILLED",
            requested_notional_usd="5.00000000",
            paper_quote_id=row.id,
            observed_price_usd="1.01000000",
            simulated_price_usd="1.01505000",
            fill_quantity="4.911132323928662266",
            fill_notional_usd="4.98504487",
            fee_usd="0.01495513",
            slippage_usd="0.02475513",
            fee_bps="30.00000000",
            slippage_bps="50.00000000",
            created_at=NOW,
            filled_at=NOW,
        )
        session.add(order)
        session.flush()
        position = PaperPosition(
            portfolio_id=portfolio.id,
            token_id=token.id,
            mint_address=GATO_MINT,
            quantity="4.911132323928662266",
            average_cost_usd="1.01505000",
            cost_basis_usd="4.98504487",
            realized_pnl_usd="0.00000000",
            opened_at=NOW,
            updated_at=NOW,
        )
        session.add(position)
        session.flush()
        session.add(
            PaperTrade(
                portfolio_id=portfolio.id,
                order_id=order.id,
                position_id=position.id,
                token_id=token.id,
                mint_address=GATO_MINT,
                side="BUY",
                quantity="4.911132323928662266",
                observed_price_usd="1.01000000",
                simulated_price_usd="1.01505000",
                notional_usd="4.98504487",
                fee_usd="0.01495513",
                slippage_usd="0.02475513",
                realized_pnl_usd="0.00000000",
                created_at=NOW,
            )
        )
        session.commit()
        session.refresh(order)
        audit = audit_paper_entry(session, GATO_MINT, expected_pool=GATO_POOL)
        assert audit.quote_source == "dexscreener_on_demand"
        assert audit.quote_pair_address == OTHER_POOL
        assert audit.tracked_pool == GATO_POOL
        assert audit.quote_matched_tracked_pumpswap_pool is False
        assert audit.entry_price_supported_by_tracked_pool is False
        assert audit.quantity_is_raw_atoms is False
        assert audit.redenomination_detected is False
        assert audit.fill_quantity == quantity(order.fill_quantity)
        assert audit.average_cost_usd == money("1.01505000")
        assert audit.cash_spent_usd == money("5.00000000")
        assert audit.cost_basis_usd == money(order.fill_notional_usd)
        assert money(Decimal(order.fill_notional_usd) + Decimal(order.fee_usd)) == money("5")
    finally:
        session.close()


def test_fee_slippage_not_double_counted_on_amm_sell() -> None:
    from app.services.paper_quotes import PaperQuote
    from app.timeutil import utc_now

    plan = plan_fill(
        side="BUY",
        quote=PaperQuote(
            snapshot_id=1,
            token_id=1,
            mint_address=GATO_MINT,
            price_usd=money("1.01"),
            observed_at=utc_now(),
            age_seconds=1,
            liquidity_usd=money("25000"),
        ),
        fee_bps=money("30"),
        slippage_bps=money("50"),
        requested_notional_usd=money("5"),
    )
    assert plan.simulated_price_usd == money("1.01505")
    impact = _estimate()
    assert impact.status == "VERIFIED"
    assert impact.assumptions["paper_fee_applied"] is False
    assert impact.assumptions["paper_slippage_applied"] is False
    assert impact.lp_fee_raw == (impact.gross_wsol_raw * 20 + 9999) // 10000
    assert impact.protocol_fee_raw == (impact.gross_wsol_raw * 5 + 9999) // 10000
    assert impact.creator_fee_raw == 0
    assert impact.net_wsol_raw == impact.gross_wsol_raw - impact.lp_fee_raw - impact.protocol_fee_raw


def test_small_versus_large_sell_impact() -> None:
    small = _estimate()
    large = _estimate(sell_ui_amount=Decimal("10000000"), position_ui_amount=Decimal("10000000"))
    assert small.status == "VERIFIED"
    assert large.status == "VERIFIED"
    assert small.estimated_price_impact is not None
    assert large.estimated_price_impact is not None
    assert large.estimated_price_impact > small.estimated_price_impact
    reserves = _reserves()
    sell_raw = int((POSITION_UI * Decimal(10 ** 6)).to_integral_value(rounding=ROUND_DOWN))
    base = int(reserves.base_amount_raw)
    quote = int(reserves.quote_amount_raw)
    gross = (quote * sell_raw) // (base + sell_raw)
    assert small.sell_raw_amount == sell_raw
    assert small.gross_wsol_raw == gross
    assert small.executable is False
    assert small.details["guaranteed_fill"] is False


def test_unsupported_mechanics_and_wrong_mint() -> None:
    bad_fee = _estimate(lp_fee_bps=99)
    assert bad_fee.reject_reason == "UNSUPPORTED_POOL_MECHANICS"
    wrong = _estimate(expected_base_mint=OTHER_MINT)
    assert wrong.reject_reason == "WRONG_TOKEN_MINT"
    zero = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "0", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=1,
        block_time=int((NOW - timedelta(seconds=2)).timestamp()),
        now=NOW,
        settings=get_settings(),
    )
    empty = _estimate(reserves=zero)
    assert empty.reject_reason in {"MISSING_LIQUIDITY", "RESERVES_REJECTED"}
    virtual = _estimate(virtual_quote_reserves=10**24)
    assert virtual.reject_reason == "INSUFFICIENT_RESERVES"


def test_stale_and_mismatched_timestamps() -> None:
    stale = _estimate(reserves=_reserves(block_time=int((NOW - timedelta(seconds=61)).timestamp())))
    assert stale.reject_reason == "STALE_SLOT_TIME"
    mismatch = _estimate(trade_observed_at=NOW - timedelta(seconds=90))
    assert mismatch.reject_reason == "MISMATCHED_OBSERVATION_TIMES"
    stale_sol = _sol(observed_at=(NOW - timedelta(seconds=61)).isoformat().replace("+00:00", "Z"))
    assert _estimate(sol_usd=stale_sol).reject_reason == "STALE_SOL_USD"


def test_no_portfolio_or_order_side_effects() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        before_orders = session.scalar(select(func.count()).select_from(PaperOrder))
        before_quotes = session.scalar(select(func.count()).select_from(PaperMarketQuote))
        impact = _estimate()
        assert impact.status == "VERIFIED"
        session.expire_all()
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == before_orders
        assert session.scalar(select(func.count()).select_from(PaperMarketQuote)) == before_quotes
        assert session.scalar(select(PaperPortfolio)) is None
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("impact model must not promote an executable quote")
        except QuoteRejected as exc:
            assert exc.reason == "MISSING_QUOTE"
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
        assert settings.paper_auto_trading is False
    finally:
        session.close()
