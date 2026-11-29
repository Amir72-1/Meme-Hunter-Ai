"""Stage 2B.1.23 strict pair-lock enforcement. Isolated test DB only. No live quotes or fills."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import MarketSnapshot, PaperMarketQuote, PaperOrder, PaperPosition, PaperTrade, Token
from app.services.paper_auto_entry import run_auto_entry_cycle
from app.services.paper_auto_exit import EXIT_PENDING_DATA, run_auto_exit_cycle
from app.services.paper_money import money, quantity
from app.services.paper_quote_service import select_identified_pair
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.services.paper_trading import ENTRY_PAIR_WARNING, build_portfolio_view, ensure_default_portfolio, simulate_manual_order
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.timeutil import utc_now
from tests.test_combined_quote_evidence import OTHER_POOL
from tests.test_paper_decisions import MINT_BUY, PAIR, _buy_ready, _forbid_providers, _quote as _decision_quote
from tests.test_paper_quotes import MINT, PAIR_A, PAIR_B, _token, _wipe
from tests.test_paper_trading import MINT_B, _token as _trade_token

ALT_POOL = PAIR_B
HIGH_LIQ = 9_999_999.0


def _loose(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "paper_max_allocation_pct", 1.0)
    monkeypatch.setattr(settings, "paper_max_exposure_pct", 1.0)


def _accepted_quote(session, token: Token, **overrides) -> PaperMarketQuote:
    now = utc_now()
    payload = {
        "token_id": token.id,
        "mint_address": token.token_address,
        "pair_address": token.pair_address,
        "price_usd": 1.0,
        "liquidity_usd": 25000.0,
        "source": "dexscreener_on_demand",
        "retrieved_at": now,
        "market_observed_at": now - timedelta(seconds=2),
        "freshness_basis": "PROVIDER_TIMESTAMP",
        "status": "ACCEPTED",
        "pair_match_status": "TRACKED_PAIR",
        "cache_hit": 0,
    }
    payload.update(overrides)
    row = PaperMarketQuote(**payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _expect_reject(session, token: Token, reason: str, now=None) -> None:
    try:
        load_executable_quote(session, token, get_settings(), now=now)
        raise AssertionError(f"expected {reason}")
    except QuoteRejected as exc:
        assert exc.reason == reason


def test_correct_tracked_pair_executes(monkeypatch) -> None:
    _loose(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        quote = _accepted_quote(session, token)
        loaded = load_executable_quote(session, token, get_settings())
        assert loaded.pair_address == PAIR_A
        assert loaded.quote_id == quote.id
        order = simulate_manual_order(
            session,
            get_settings(),
            mint_address=MINT,
            side="BUY",
            notional_usd="5",
            client_order_id="pair-lock-ok-buy",
        )
        assert order.status == "FILLED"
        assert order.paper_quote_id == quote.id
    finally:
        session.close()


def test_wrong_pair_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        _accepted_quote(session, token, pair_address=ALT_POOL)
        _expect_reject(session, token, "PAIR_LOCK_MISMATCH")
        session.refresh(token)
        assert token.pair_address == PAIR_A
    finally:
        session.close()


def test_missing_pair_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        _accepted_quote(session, token, pair_address=None)
        _expect_reject(session, token, "PAIR_LOCK_MISMATCH")
        missing_lock = _trade_token(session, mint=MINT_B, pair=None)
        _accepted_quote(session, missing_lock, mint_address=MINT_B, pair_address=PAIR_A)
        _expect_reject(session, missing_lock, "MISSING_TRACKED_PAIR")
        session.refresh(missing_lock)
        assert missing_lock.pair_address is None
    finally:
        session.close()


def test_alternate_high_liquidity_pair_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        _accepted_quote(session, token, pair_address=ALT_POOL, liquidity_usd=HIGH_LIQ, price_usd=2.5)
        _expect_reject(session, token, "PAIR_LOCK_MISMATCH")
        selection = select_identified_pair(
            [
                {
                    "chainId": "solana",
                    "pairAddress": ALT_POOL,
                    "baseToken": {"address": MINT},
                    "liquidity": {"usd": HIGH_LIQ},
                    "priceUsd": "2.5",
                }
            ],
            token,
            None,
        )
        assert selection.reject_reason == "PAIR_MISMATCH"
        assert selection.pair_address == PAIR_A
        session.refresh(token)
        assert token.pair_address == PAIR_A
    finally:
        session.close()


def test_correct_mint_wrong_pool_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        _accepted_quote(session, token, mint_address=GATO_MINT, pair_address=OTHER_POOL)
        _expect_reject(session, token, "PAIR_LOCK_MISMATCH")
    finally:
        session.close()


def test_wrong_chain_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        token.chain = "ethereum"
        session.commit()
        _accepted_quote(session, token)
        _expect_reject(session, token, "WRONG_CHAIN")
    finally:
        session.close()


def test_unverified_pair_identity_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        _accepted_quote(session, token, pair_match_status="SELECTED_PAIR")
        _expect_reject(session, token, "PAIR_LOCK_MISMATCH")
        _accepted_quote(session, token, pair_match_status="PAIR_MISMATCH")
        _expect_reject(session, token, "PAIR_LOCK_MISMATCH")
    finally:
        session.close()


def test_stale_pair_lock_evidence_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        _accepted_quote(session, token, pair_address=PAIR_A, pair_match_status="TRACKED_PAIR")
        token.pair_address = GATO_POOL
        session.commit()
        _expect_reject(session, token, "PAIR_LOCK_MISMATCH")
        session.refresh(token)
        assert token.pair_address == GATO_POOL
    finally:
        session.close()


def test_manual_buy_and_sell_are_protected(monkeypatch) -> None:
    _loose(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _trade_token(session, mint=MINT, pair=PAIR_A)
        _accepted_quote(session, token, pair_address=ALT_POOL, liquidity_usd=HIGH_LIQ)
        buy = simulate_manual_order(
            session,
            get_settings(),
            mint_address=MINT,
            side="BUY",
            notional_usd="5",
            client_order_id="pair-lock-bad-buy",
        )
        assert buy.status == "REJECTED"
        assert buy.reject_reason == "PAIR_LOCK_MISMATCH"
        assert session.scalar(select(func.count()).select_from(PaperPosition)) == 0
        _accepted_quote(session, token, pair_address=PAIR_A)
        filled = simulate_manual_order(
            session,
            get_settings(),
            mint_address=MINT,
            side="BUY",
            notional_usd="5",
            client_order_id="pair-lock-good-buy",
        )
        assert filled.status == "FILLED"
        qty = quantity(session.scalar(select(PaperPosition)).quantity)
        cash = ensure_default_portfolio(session, get_settings()).cash_available_usd
        _accepted_quote(session, token, pair_address=ALT_POOL)
        sell = simulate_manual_order(
            session,
            get_settings(),
            mint_address=MINT,
            side="SELL",
            quantity_value=str(qty),
            client_order_id="pair-lock-bad-sell",
        )
        assert sell.status == "REJECTED"
        assert sell.reject_reason == "PAIR_LOCK_MISMATCH"
        session.expire_all()
        position = session.scalar(select(PaperPosition))
        assert quantity(position.quantity) == qty
        assert ensure_default_portfolio(session, get_settings()).cash_available_usd == cash
    finally:
        session.close()


def test_automatic_buy_and_sell_are_protected(monkeypatch) -> None:
    _forbid_providers(monkeypatch)
    _loose(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _buy_ready(session, MINT_BUY)
        _decision_quote(session, token, pair_address=ALT_POOL, liquidity_usd=HIGH_LIQ)
        entry = run_auto_entry_cycle(session, get_settings(), token_addresses=[MINT_BUY])
        assert entry.entered == 0
        assert session.scalar(select(func.count()).select_from(PaperOrder).where(PaperOrder.status == "FILLED")) == 0
        assert any(item.get("reason") == "PAIR_LOCK_MISMATCH" for item in entry.attempts)

        _wipe(session)
        long_token = _trade_token(session, mint=MINT, pair=PAIR_A)
        _accepted_quote(session, long_token, pair_address=PAIR_A)
        opened = simulate_manual_order(
            session,
            get_settings(),
            mint_address=MINT,
            side="BUY",
            notional_usd="5",
            client_order_id="pair-lock-auto-open",
        )
        assert opened.status == "FILLED"
        position = session.scalar(select(PaperPosition))
        position.opened_at = utc_now() - timedelta(hours=30)
        session.commit()
        _accepted_quote(session, long_token, pair_address=ALT_POOL, price_usd=0.5)
        exit_summary = run_auto_exit_cycle(session, get_settings())
        assert exit_summary.exited == 0
        assert exit_summary.pending == 1
        assert exit_summary.attempts[0]["outcome"] == EXIT_PENDING_DATA
        assert exit_summary.attempts[0]["reason"] == "PAIR_LOCK_MISMATCH"
        session.refresh(position)
        assert quantity(position.quantity) > 0
    finally:
        session.close()


def test_historical_gato_order_preserved_with_entry_warning(client: TestClient, monkeypatch) -> None:
    _loose(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL)
        quote = _accepted_quote(
            session,
            token,
            mint_address=GATO_MINT,
            pair_address=OTHER_POOL,
            price_usd=1.01,
            pair_match_status="TRACKED_PAIR",
        )
        portfolio = ensure_default_portfolio(session, get_settings())
        order = PaperOrder(
            portfolio_id=portfolio.id,
            client_order_id="historical-gato-pair-lock",
            token_id=token.id,
            mint_address=GATO_MINT,
            side="BUY",
            status="FILLED",
            requested_notional_usd="5.00000000",
            paper_quote_id=quote.id,
            observed_price_usd="1.01000000",
            simulated_price_usd="1.01505000",
            fill_quantity="4.911132323928662266",
            fill_notional_usd="4.98504487",
            fee_usd="0.01495513",
            slippage_usd="0.02475513",
            fee_bps="30.00000000",
            slippage_bps="50.00000000",
            created_at=utc_now(),
            filled_at=utc_now(),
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
            opened_at=utc_now(),
            updated_at=utc_now(),
        )
        session.add(position)
        session.commit()
        before = {
            "orders": session.scalar(select(func.count()).select_from(PaperOrder)),
            "qty": position.quantity,
            "cost": position.cost_basis_usd,
            "avg": position.average_cost_usd,
            "pnl": position.realized_pnl_usd,
            "cash": portfolio.cash_available_usd,
            "quote_pair": quote.pair_address,
            "quote_price": quote.price_usd,
        }
        view = build_portfolio_view(session, portfolio, get_settings())
        held = next(item for item in view.positions if item["mint_address"] == GATO_MINT)
        assert held["entry_pair_warning"] == ENTRY_PAIR_WARNING
        assert held["entry_pair_address"] == OTHER_POOL
        assert held["tracked_pair_address"] == GATO_POOL
        assert held["realized_pnl_usd"] == "0.00000000"
        assert held["cost_basis_usd"] == "4.98504487"
        assert view.realized_pnl == money(portfolio.realized_pnl_usd)

        sell = simulate_manual_order(
            session,
            get_settings(),
            mint_address=GATO_MINT,
            side="SELL",
            quantity_value=position.quantity,
            client_order_id="pair-lock-gato-sell",
        )
        assert sell.status == "REJECTED"
        assert sell.reject_reason == "PAIR_LOCK_MISMATCH"

        session.expire_all()
        stored_order = session.scalar(select(PaperOrder).where(PaperOrder.client_order_id == "historical-gato-pair-lock"))
        stored_pos = session.scalar(select(PaperPosition))
        stored_quote = session.get(PaperMarketQuote, quote.id)
        stored_book = ensure_default_portfolio(session, get_settings())
        assert stored_order.fill_quantity == before["qty"]
        assert stored_order.fill_notional_usd == before["cost"]
        assert stored_order.observed_price_usd == "1.01000000"
        assert stored_pos.quantity == before["qty"]
        assert stored_pos.cost_basis_usd == before["cost"]
        assert stored_pos.average_cost_usd == before["avg"]
        assert stored_pos.realized_pnl_usd == before["pnl"]
        assert stored_book.cash_available_usd == before["cash"]
        assert stored_quote.pair_address == before["quote_pair"]
        assert stored_quote.price_usd == before["quote_price"]
        assert session.scalar(select(func.count()).select_from(PaperOrder).where(PaperOrder.status == "FILLED")) == 1

        payload = client.get("/api/v1/paper/portfolio").json()
        api_pos = next(item for item in payload["positions"] if item["mint_address"] == GATO_MINT)
        assert api_pos["entry_pair_warning"] == ENTRY_PAIR_WARNING
        assert api_pos["realized_pnl_usd"] == "0.00000000"
        assert payload["realized_pnl_usd"] == stored_book.realized_pnl_usd
    finally:
        session.close()


def test_snapshot_fallback_still_disabled() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=PAIR_A)
        snap = MarketSnapshot(
            token_id=token.id,
            price_usd=1.25,
            liquidity_usd=25000,
            pair_address=PAIR_A,
            recorded_at=utc_now() - timedelta(seconds=2),
            discovery_source="scheduled_discovery",
        )
        session.add(snap)
        session.commit()
        _expect_reject(session, token, "MISSING_QUOTE")
        _accepted_quote(
            session,
            token,
            freshness_basis="RETRIEVAL_UNPROVEN",
            market_observed_at=None,
        )
        _expect_reject(session, token, "UNPROVEN_QUOTE_FRESHNESS")
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert session.scalar(select(func.count()).select_from(PaperTrade)) == 0
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
        assert settings.paper_auto_trading is False
    finally:
        session.close()
