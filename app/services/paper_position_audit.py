"""Read-only audit of stored paper BUY/position units. Never writes or places orders."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PaperMarketQuote, PaperOrder, PaperPosition, PaperTrade, Token
from app.services.paper_money import money, quantity
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.timeutil import as_utc

QTY_IS_UI_PAPER_UNITS = (
    "Paper position.quantity is simulated UI-style token units quantized to 18 decimal "
    "places. It is not raw mint atoms. GATO on-chain decimals are 6."
)


@dataclass
class PaperEntryAudit:
    mint_address: str
    order_id: int | None
    trade_id: int | None
    position_id: int | None
    quote_id: int | None
    quote_source: str | None
    quote_pair_address: str | None
    tracked_pool: str | None
    quote_matched_tracked_pumpswap_pool: bool
    observed_price_usd: Decimal | None
    simulated_price_usd: Decimal | None
    fill_quantity: Decimal | None
    fill_notional_usd: Decimal | None
    fee_usd: Decimal | None
    slippage_usd: Decimal | None
    fee_bps: Decimal | None
    slippage_bps: Decimal | None
    cost_basis_usd: Decimal | None
    average_cost_usd: Decimal | None
    cash_spent_usd: Decimal | None
    quantity_is_raw_atoms: bool
    redenomination_detected: bool
    entry_price_supported_by_tracked_pool: bool
    notes: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def audit_paper_entry(
    session: Session,
    mint: str = GATO_MINT,
    *,
    expected_pool: str = GATO_POOL,
) -> PaperEntryAudit:
    """Inspect stored BUY/position. Does not update rows."""

    token = session.scalar(select(Token).where(Token.token_address == mint).limit(1))
    tracked = (token.pair_address if token is not None else None) or expected_pool
    order = session.scalar(
        select(PaperOrder)
        .where(PaperOrder.mint_address == mint, PaperOrder.side == "BUY", PaperOrder.status == "FILLED")
        .order_by(PaperOrder.id.asc())
        .limit(1)
    )
    position = session.scalar(select(PaperPosition).where(PaperPosition.mint_address == mint).limit(1))
    trade = None
    if order is not None:
        trade = session.scalar(select(PaperTrade).where(PaperTrade.order_id == order.id).limit(1))
    quote = None
    quote_id = order.paper_quote_id if order is not None else None
    if quote_id is not None:
        quote = session.get(PaperMarketQuote, quote_id)
    assumptions: dict[str, Any] = {}
    if order is not None and order.assumptions_json:
        try:
            parsed = json.loads(order.assumptions_json)
            if isinstance(parsed, dict):
                assumptions = parsed
        except json.JSONDecodeError:
            assumptions = {}
    quote_pair = None
    if quote is not None:
        quote_pair = quote.pair_address
    elif assumptions.get("quote_pair_address"):
        quote_pair = str(assumptions.get("quote_pair_address"))
    matched = bool(quote_pair and tracked and quote_pair == tracked)
    qty = quantity(order.fill_quantity) if order is not None and order.fill_quantity else None
    pos_qty = quantity(position.quantity) if position is not None else None
    redenomination = bool(qty is not None and pos_qty is not None and qty != pos_qty)
    observed = money(order.observed_price_usd) if order is not None and order.observed_price_usd else None
    simulated = money(order.simulated_price_usd) if order is not None and order.simulated_price_usd else None
    notes = [QTY_IS_UI_PAPER_UNITS]
    if not matched:
        notes.append(
            "The BUY quote pair is not the currently tracked PumpSwap pool. "
            "Simulated entry price is paper slippage math, not PumpSwap spot."
        )
    if observed is not None and simulated is not None:
        notes.append(
            f"simulated_price_usd {format(simulated, 'f')} = observed "
            f"{format(observed, 'f')} scaled by paper slippage_bps; it is not an AMM mid."
        )
    cash_spent = None
    if order is not None and order.fill_notional_usd and order.fee_usd:
        cash_spent = money(Decimal(order.fill_notional_usd) + Decimal(order.fee_usd))
    return PaperEntryAudit(
        mint_address=mint,
        order_id=order.id if order is not None else None,
        trade_id=trade.id if trade is not None else None,
        position_id=position.id if position is not None else None,
        quote_id=quote_id,
        quote_source=quote.source if quote is not None else assumptions.get("observed_price_field"),
        quote_pair_address=quote_pair,
        tracked_pool=tracked,
        quote_matched_tracked_pumpswap_pool=matched,
        observed_price_usd=observed,
        simulated_price_usd=simulated,
        fill_quantity=qty,
        fill_notional_usd=money(order.fill_notional_usd) if order is not None and order.fill_notional_usd else None,
        fee_usd=money(order.fee_usd) if order is not None and order.fee_usd else None,
        slippage_usd=money(order.slippage_usd) if order is not None and order.slippage_usd else None,
        fee_bps=money(order.fee_bps) if order is not None and order.fee_bps else None,
        slippage_bps=money(order.slippage_bps) if order is not None and order.slippage_bps else None,
        cost_basis_usd=money(position.cost_basis_usd) if position is not None else None,
        average_cost_usd=money(position.average_cost_usd) if position is not None else None,
        cash_spent_usd=cash_spent,
        quantity_is_raw_atoms=False,
        redenomination_detected=redenomination,
        entry_price_supported_by_tracked_pool=matched,
        notes=notes,
        details={
            "assumptions": assumptions,
            "quote_status": quote.status if quote is not None else None,
            "quote_freshness_basis": quote.freshness_basis if quote is not None else None,
            "market_observed_at": (
                as_utc(quote.market_observed_at).isoformat()
                if quote is not None and quote.market_observed_at is not None
                else None
            ),
            "position_quantity": format(pos_qty, "f") if pos_qty is not None else None,
            "paper_qty_quantum": "0.000000000000000001",
            "on_chain_gato_decimals": 6,
            "cash_delta_includes_fee": True,
            "cost_basis_excludes_fee": True,
            "would_connect_to_orders": False,
        },
    )
