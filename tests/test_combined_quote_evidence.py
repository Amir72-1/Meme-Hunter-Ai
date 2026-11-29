"""Combined Gecko trade + PumpSwap reserve evidence. Mocked only. No live HTTP or orders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import MarketSnapshot, PaperMarketQuote, PaperOrder, PaperPortfolio
from app.services.combined_quote_evidence import evaluate_combined_quote_evidence
from app.services.geckoterminal_trades import inspect_latest_pool_trade
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    WSOL_MINT,
    assemble_onchain_liquidity,
)
from app.timeutil import utc_now
from tests.test_geckoterminal_trades import _payload
from tests.test_paper_quotes import _token, _wipe
from tests.test_pumpswap_liquidity import _mint, _pool_account, _vault

NOW = datetime(2026, 11, 16, 8, 10, tzinfo=timezone.utc)
OTHER_POOL = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
OTHER_MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"


def _ts(offset_seconds: float) -> str:
    stamp = NOW - timedelta(seconds=offset_seconds)
    return stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _gato_trade(**overrides) -> dict:
    attrs = {
        "block_number": 470059100,
        "tx_hash": "g" * 64,
        "from_token_amount": "1.0",
        "to_token_amount": "10.0",
        "price_from_in_usd": "150.0",
        "price_to_in_usd": "0.0068",
        "block_timestamp": _ts(8),
        "kind": "buy",
        "volume_in_usd": "150.0",
        "from_token_address": WSOL_MINT,
        "to_token_address": GATO_MINT,
        "is_anomalous": False,
    }
    attrs.update(overrides)
    return {
        "id": f"solana_{GATO_POOL}_tx1",
        "type": "trade",
        "attributes": attrs,
        "relationships": {"pool": {"data": {"id": f"solana_{GATO_POOL}", "type": "pool"}}},
    }


def _trade_obs(**overrides):
    item = _gato_trade(**overrides)
    return inspect_latest_pool_trade(
        _payload(item),
        pool_address=GATO_POOL,
        token_mint=GATO_MINT,
        settings=get_settings(),
        now=NOW,
        retrieved_at=NOW,
    )


def _reserves(**overrides) -> object:
    kwargs = {
        "pool_address": GATO_POOL,
        "expected_base_mint": GATO_MINT,
        "expected_quote_mint": WSOL_MINT,
        "pool_account": _pool_account(),
        "base_vault_account": _vault(GATO_MINT, GATO_POOL, "19601828931815", 6),
        "quote_vault_account": _vault(WSOL_MINT, GATO_POOL, "1898481720483", 9),
        "base_mint_account": _mint(6),
        "quote_mint_account": _mint(9),
        "context_slot": 470059156,
        "block_time": int((NOW - timedelta(seconds=4)).timestamp()),
        "now": NOW,
        "settings": get_settings(),
        "retrieved_at": NOW,
    }
    kwargs.update(overrides)
    return assemble_onchain_liquidity(**kwargs)


def test_valid_matched_pool_evidence_is_not_executable() -> None:
    combined = evaluate_combined_quote_evidence(
        _trade_obs(),
        _reserves(),
        now=NOW,
        settings=get_settings(),
    )
    assert combined.status == "VERIFIED"
    assert combined.reject_reason is None
    assert combined.executable is False
    assert combined.pair_match is True
    assert combined.mint_match is True
    assert combined.tx_signature == "g" * 64
    assert combined.trade_block_number == 470059100
    assert combined.reserve_snapshot_slot == 470059156
    assert combined.base_decimals == 6
    assert combined.quote_decimals == 9
    assert combined.liquidity_usd is None
    assert combined.indicative_reserve_usd is None
    assert "INDEPENDENT_SOL_USD" in combined.missing_for_fill_model
    assert combined.details["would_connect_to_orders"] is False
    assert combined.price_source != combined.liquidity_source


def test_wrong_pool_rejected() -> None:
    bad_liq = _reserves()
    bad_liq.pool_address = OTHER_POOL
    combined = evaluate_combined_quote_evidence(_trade_obs(), bad_liq, now=NOW)
    assert combined.reject_reason == "WRONG_POOL"
    assert combined.executable is False


def test_wrong_mint_rejected() -> None:
    trade = _trade_obs()
    trade.token_mint = OTHER_MINT
    combined = evaluate_combined_quote_evidence(trade, _reserves(), now=NOW)
    assert combined.reject_reason == "WRONG_TOKEN_MINT"


def test_stale_trade_rejected() -> None:
    trade = _trade_obs()
    trade.block_timestamp = NOW - timedelta(seconds=61)
    combined = evaluate_combined_quote_evidence(trade, _reserves(), now=NOW)
    assert combined.reject_reason == "STALE_TRADE"
    assert combined.executable is False


def test_stale_reserve_observation_rejected() -> None:
    combined = evaluate_combined_quote_evidence(
        _trade_obs(),
        _reserves(block_time=int((NOW - timedelta(seconds=61)).timestamp())),
        now=NOW,
    )
    assert combined.reject_reason == "STALE_SLOT_TIME"
    assert combined.executable is False


def test_future_timestamp_rejected() -> None:
    trade = _trade_obs()
    trade.block_timestamp = NOW + timedelta(seconds=5)
    combined = evaluate_combined_quote_evidence(trade, _reserves(), now=NOW)
    assert combined.reject_reason == "FUTURE_TIMESTAMP"


def test_rpc_latency_clock_correction_on_reserves() -> None:
    start = NOW
    delayed = NOW + timedelta(seconds=8)
    future_vs_start = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "19601828931815", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1898481720483", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=470059156,
        block_time=int((start + timedelta(seconds=3)).timestamp()),
        now=start,
        settings=get_settings(),
        retrieved_at=delayed,
    )
    assert future_vs_start.reject_reason == "FUTURE_SLOT_TIME"
    after_rpc = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "19601828931815", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1898481720483", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=470059156,
        block_time=int((start + timedelta(seconds=3)).timestamp()),
        now=delayed,
        settings=get_settings(),
        retrieved_at=delayed,
    )
    assert after_rpc.status == "VERIFIED"
    combined = evaluate_combined_quote_evidence(_trade_obs(), after_rpc, now=delayed)
    assert combined.status == "VERIFIED"
    assert combined.executable is False


def test_missing_sol_usd_keeps_liquidity_usd_unavailable() -> None:
    combined = evaluate_combined_quote_evidence(_trade_obs(), _reserves(), now=NOW)
    assert combined.status == "VERIFIED"
    assert combined.liquidity_usd is None
    assert combined.indicative_reserve_usd is None
    priced = evaluate_combined_quote_evidence(
        _trade_obs(),
        _reserves(),
        now=NOW,
        quote_mint_usd=Decimal("150"),
        quote_mint_usd_observed_at=NOW - timedelta(seconds=2),
    )
    assert priced.status == "VERIFIED"
    assert priced.liquidity_usd is None
    assert priced.indicative_reserve_usd is not None
    assert priced.indicative_reserve_usd > 0
    assert priced.executable is False
    assert "EXECUTABLE_DEPTH_MODEL" in priced.missing_for_fill_model


def test_inconsistent_vault_state_rejected() -> None:
    mixed = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=100,
        block_time=int((NOW - timedelta(seconds=2)).timestamp()),
        now=NOW,
        settings=get_settings(),
        account_slots={"pool": 100, "base_vault": 101},
    )
    combined = evaluate_combined_quote_evidence(_trade_obs(), mixed, now=NOW)
    assert combined.reject_reason == "INCONSISTENT_SLOTS"
    assert combined.executable is False


def test_no_paper_order_side_effects_and_snapshot_fallback_disabled() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        session.add(
            MarketSnapshot(
                token_id=token.id,
                price_usd=0.007,
                liquidity_usd=250000,
                recorded_at=utc_now(),
                pair_address=GATO_POOL,
                discovery_source="test",
            )
        )
        session.commit()
        quotes_before = session.scalar(select(func.count()).select_from(PaperMarketQuote))
        orders_before = session.scalar(select(func.count()).select_from(PaperOrder))
        combined = evaluate_combined_quote_evidence(_trade_obs(), _reserves(), now=NOW)
        assert combined.status == "VERIFIED"
        session.expire_all()
        assert session.scalar(select(func.count()).select_from(PaperMarketQuote)) == quotes_before
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == orders_before
        assert session.scalar(select(PaperPortfolio)) is None
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("snapshot fallback must stay disabled")
        except QuoteRejected as exc:
            assert exc.reason == "MISSING_QUOTE"
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
        assert settings.paper_auto_trading is False
        assert settings.paper_max_quote_age_seconds == 60.0
    finally:
        session.close()


def test_ambiguous_price_mapping_rejected() -> None:
    trade = _trade_obs()
    trade.from_token_address = GATO_MINT
    trade.to_token_address = GATO_MINT
    combined = evaluate_combined_quote_evidence(trade, _reserves(), now=NOW)
    assert combined.reject_reason == "AMBIGUOUS_TOKEN_PRICE"
    assert combined.executable is False
