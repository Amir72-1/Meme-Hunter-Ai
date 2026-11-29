"""Paper-trading read APIs and a manual simulation endpoint. No automatic orders."""

from __future__ import annotations

import json
from decimal import Decimal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import PaperDecision, PaperOrder, PaperTrade, Token
from app.schemas import (
    CombinedEvidenceInspectResponse,
    CombinedEvidenceRecordOut,
    PairIdentityInspectResponse,
    PairIdentityRecordOut,
    PaperDecisionOut,
    PaperDecisionScanRequest,
    PaperDecisionScanResponse,
    PaperLimitsOut,
    PaperOpportunityDecisionOut,
    PaperOrderOut,
    PaperPortfolioResponse,
    PaperPositionOut,
    PaperQuoteOut,
    PaperSimulateRequest,
    PaperStatusResponse,
    PaperTradeOut,
)
from app.services.combined_evidence_store import (
    CombinedEvidenceStoreError,
    inspect_combined_evidence,
)
from app.services.pumpswap_pair_identity import PairIdentityError, inspect_pair_identity
from app.services.paper_decision_engine import (
    DecisionRequestError,
    decision_public,
    evaluate_and_store,
    get_opportunity_decision,
    scan_decisions,
)
from app.services.paper_quote_service import (
    QuoteRequestError,
    get_latest_stored_quote,
    quote_to_public,
    refresh_paper_quote,
)
from app.services.paper_money import money_text
from app.services.paper_trading import (
    build_portfolio_view,
    get_default_portfolio,
    simulate_manual_order,
)
from app.services.stage24_fee_aware_preview import preview_historical_quote
from app.services.stage25_paper_decision import paper_decision_summary
from app.services.stage26_readiness_checklist import paper_readiness_checklist
from app.services.stage29_order_preflight import paper_order_preflight

router = APIRouter(prefix="/api/v1/paper", tags=["paper"])


def _limits(settings: Settings) -> PaperLimitsOut:
    return PaperLimitsOut(
        max_allocation_pct=settings.paper_max_allocation_pct,
        max_exposure_pct=settings.paper_max_exposure_pct,
        max_daily_realized_loss_usd=settings.paper_max_daily_realized_loss_usd,
        max_open_positions=settings.paper_max_open_positions,
        min_liquidity_usd=settings.paper_min_liquidity_usd,
        max_quote_age_seconds=settings.paper_max_quote_age_seconds,
        fee_bps=settings.paper_fee_bps,
        slippage_bps=settings.paper_slippage_bps,
        max_slippage_bps=settings.paper_max_slippage_bps,
    )


def _order_out(order: PaperOrder) -> PaperOrderOut:
    assumptions = json.loads(order.assumptions_json) if order.assumptions_json else None
    return PaperOrderOut(
        id=order.id,
        client_order_id=order.client_order_id,
        mint_address=order.mint_address,
        side=order.side,
        status=order.status,
        requested_notional_usd=order.requested_notional_usd,
        requested_quantity=order.requested_quantity,
        quote_snapshot_id=order.quote_snapshot_id,
        paper_quote_id=order.paper_quote_id,
        observed_price_usd=order.observed_price_usd,
        observed_at=order.observed_at,
        simulated_price_usd=order.simulated_price_usd,
        fill_quantity=order.fill_quantity,
        fill_notional_usd=order.fill_notional_usd,
        fee_usd=order.fee_usd,
        slippage_usd=order.slippage_usd,
        reject_reason=order.reject_reason,
        assumptions=assumptions,
        fee_bps=order.fee_bps,
        slippage_bps=order.slippage_bps,
        created_at=order.created_at,
        filled_at=order.filled_at,
    )


def _uninitialized_portfolio_response() -> PaperPortfolioResponse:
    return PaperPortfolioResponse(
        id=None,
        name="default",
        mode="PAPER_ONLY",
        currency="USD",
        starting_cash_usd="UNKNOWN",
        cash_available_usd="UNKNOWN",
        cash_reserved_usd="UNKNOWN",
        realized_pnl_usd="UNKNOWN",
        fees_paid_usd="UNKNOWN",
        slippage_paid_usd="UNKNOWN",
        unrealized_pnl_usd=None,
        positions_market_value_usd=None,
        equity_usd=None,
        valuation_status="NOT_INITIALIZED",
        unknown_positions=[],
        positions=[],
        initialized=False,
        book_status="NOT_INITIALIZED",
        note=(
            "Paper book is NOT_INITIALIZED. GET did not create a portfolio. "
            "Initialization is a separate write path (process startup or an explicit paper action)."
        ),
    )


@router.get("/portfolio", response_model=PaperPortfolioResponse)
def get_portfolio(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaperPortfolioResponse:
    portfolio = get_default_portfolio(db)
    if portfolio is None:
        return _uninitialized_portfolio_response()
    view = build_portfolio_view(db, portfolio, settings)
    return PaperPortfolioResponse(
        id=portfolio.id,
        name=portfolio.name,
        mode=portfolio.mode,
        currency=portfolio.currency,
        starting_cash_usd=portfolio.starting_cash_usd,
        cash_available_usd=money_text(view.cash_available),
        cash_reserved_usd=money_text(view.cash_reserved),
        realized_pnl_usd=money_text(view.realized_pnl),
        fees_paid_usd=portfolio.fees_paid_usd,
        slippage_paid_usd=portfolio.slippage_paid_usd,
        unrealized_pnl_usd=money_text(view.unrealized_pnl) if view.unrealized_pnl is not None else None,
        positions_market_value_usd=(
            money_text(view.positions_market_value) if view.positions_market_value is not None else None
        ),
        equity_usd=money_text(view.equity) if view.equity is not None else None,
        valuation_status=view.valuation_status,
        unknown_positions=view.unknown_positions,
        positions=[PaperPositionOut(**item) for item in view.positions],
        initialized=True,
        book_status="READY",
        note=(
            "PAPER_ONLY simulated book. Cash is USD. Equity is UNKNOWN when any open position "
            "lacks a fresh valid USD quote. No live wallet."
        ),
    )


@router.get("/positions")
def get_positions(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    portfolio = get_default_portfolio(db)
    if portfolio is None:
        return {
            "items": [],
            "valuation_status": "NOT_INITIALIZED",
            "initialized": False,
            "book_status": "NOT_INITIALIZED",
            "note": "Paper book is NOT_INITIALIZED. GET did not create a portfolio.",
        }
    view = build_portfolio_view(db, portfolio, settings)
    return {
        "items": view.positions,
        "valuation_status": view.valuation_status,
        "initialized": True,
        "book_status": "READY",
        "note": "Open and flat paper positions. Missing quotes are UNKNOWN, not zero.",
    }


@router.get("/orders")
def get_orders(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    portfolio = get_default_portfolio(db)
    if portfolio is None:
        return {
            "items": [],
            "initialized": False,
            "book_status": "NOT_INITIALIZED",
            "note": "Paper book is NOT_INITIALIZED. GET did not create a portfolio.",
        }
    rows = list(
        db.scalars(
            select(PaperOrder)
            .where(PaperOrder.portfolio_id == portfolio.id)
            .order_by(PaperOrder.id.desc())
            .limit(limit)
        ).all()
    )
    return {
        "items": [_order_out(row).model_dump() for row in rows],
        "initialized": True,
        "book_status": "READY",
        "note": "Append-only simulated orders. FILLED is not on-chain execution.",
    }


@router.get("/trades")
def get_trades(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    portfolio = get_default_portfolio(db)
    if portfolio is None:
        return {
            "items": [],
            "initialized": False,
            "book_status": "NOT_INITIALIZED",
            "note": "Paper book is NOT_INITIALIZED. GET did not create a portfolio.",
        }
    rows = list(
        db.scalars(
            select(PaperTrade)
            .where(PaperTrade.portfolio_id == portfolio.id)
            .order_by(PaperTrade.id.desc())
            .limit(limit)
        ).all()
    )
    items = [
        PaperTradeOut(
            id=row.id,
            order_id=row.order_id,
            mint_address=row.mint_address,
            side=row.side,
            quantity=row.quantity,
            observed_price_usd=row.observed_price_usd,
            simulated_price_usd=row.simulated_price_usd,
            notional_usd=row.notional_usd,
            fee_usd=row.fee_usd,
            slippage_usd=row.slippage_usd,
            realized_pnl_usd=row.realized_pnl_usd,
            quote_snapshot_id=row.quote_snapshot_id,
            created_at=row.created_at,
        ).model_dump()
        for row in rows
    ]
    return {"items": items, "note": "Simulated fills. Observed price and simulated execution price are stored separately."}


@router.get("/decisions")
def get_decisions(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    portfolio = get_default_portfolio(db)
    if portfolio is None:
        return {
            "items": [],
            "initialized": False,
            "book_status": "NOT_INITIALIZED",
            "note": "Paper book is NOT_INITIALIZED. GET did not create a portfolio.",
        }
    rows = list(
        db.scalars(
            select(PaperDecision)
            .where(PaperDecision.portfolio_id == portfolio.id)
            .order_by(PaperDecision.id.desc())
            .limit(limit)
        ).all()
    )
    items = [
        PaperDecisionOut(
            id=row.id,
            mint_address=row.mint_address,
            order_id=row.order_id,
            decision_type=row.decision_type,
            outcome=row.outcome,
            reason=row.reason,
            details=json.loads(row.details_json) if row.details_json else None,
            created_at=row.created_at,
        ).model_dump()
        for row in rows
    ]
    return {
        "items": items,
        "note": "Paper decision log including opportunity evaluations. No automatic orders.",
    }


@router.post("/decisions/evaluate/{token_address}", response_model=PaperOpportunityDecisionOut)
def evaluate_opportunity_decision(
    token_address: str,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaperOpportunityDecisionOut:
    if not settings.paper_trading_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Paper trading is disabled")
    try:
        row, _skipped = evaluate_and_store(db, token_address, settings, force=force)
    except DecisionRequestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return PaperOpportunityDecisionOut(**decision_public(row))


@router.post("/decisions/scan", response_model=PaperDecisionScanResponse)
def scan_opportunity_decisions(
    payload: PaperDecisionScanRequest = Body(default_factory=PaperDecisionScanRequest),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaperDecisionScanResponse:
    if not settings.paper_trading_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Paper trading is disabled")
    summary = scan_decisions(
        db,
        settings,
        limit=payload.limit,
        force=payload.force,
        token_addresses=payload.token_addresses,
    )
    return PaperDecisionScanResponse(
        status=summary.status,
        scan_id=summary.scan_id,
        tokens_considered=summary.tokens_considered,
        tokens_evaluated=summary.tokens_evaluated,
        skipped=summary.skipped,
        buy_candidate=summary.buy_candidate,
        wait=summary.wait,
        reject=summary.reject,
        orders_created=0,
        automatic_execution=False,
        external_provider_calls=0,
        decisions=summary.decisions,
        errors=summary.errors,
        note=summary.note,
    )


@router.get("/decisions/{decision_id}", response_model=PaperOpportunityDecisionOut)
def get_opportunity_decision_row(
    decision_id: int,
    db: Session = Depends(get_db),
) -> PaperOpportunityDecisionOut:
    try:
        row = get_opportunity_decision(db, decision_id)
    except DecisionRequestError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return PaperOpportunityDecisionOut(**decision_public(row))


@router.get("/status", response_model=PaperStatusResponse)
def paper_status(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaperStatusResponse:
    portfolio = get_default_portfolio(db)
    if portfolio is None:
        return PaperStatusResponse(
            mode="PAPER_ONLY",
            auto_trading=False,
            live_trading=False,
            wallet_connected=False,
            automatic_orders=False,
            starting_cash_usd="UNKNOWN",
            cash_available_usd="UNKNOWN",
            equity_usd=None,
            valuation_status="NOT_INITIALIZED",
            initialized=False,
            book_status="NOT_INITIALIZED",
            limits=_limits(settings),
            note="Paper book is NOT_INITIALIZED. GET did not create a portfolio.",
        )
    view = build_portfolio_view(db, portfolio, settings)
    return PaperStatusResponse(
        mode="PAPER_ONLY",
        auto_trading=False,
        live_trading=False,
        wallet_connected=False,
        automatic_orders=False,
        starting_cash_usd=portfolio.starting_cash_usd,
        cash_available_usd=money_text(view.cash_available),
        equity_usd=money_text(view.equity) if view.equity is not None else None,
        valuation_status=view.valuation_status,
        initialized=True,
        book_status="READY",
        limits=_limits(settings),
        note=(
            "PAPER_ONLY. Manual simulation only. On-demand quotes are stored separately "
            "from discovery snapshots. Automatic buy/sell is not enabled. No wallet or private keys."
        ),
    )


@router.post("/simulate", response_model=PaperOrderOut)
def simulate_order(
    payload: PaperSimulateRequest = Body(...),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaperOrderOut:
    if not settings.paper_trading_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Paper trading is disabled")
    side = payload.side.upper()
    if side not in {"BUY", "SELL"}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="side must be BUY or SELL")
    order = simulate_manual_order(
        db,
        settings,
        mint_address=payload.token_address,
        side=side,
        quantity_value=payload.quantity,
        notional_usd=payload.notional_usd,
        client_order_id=payload.client_order_id,
    )
    return _order_out(order)


def _quote_http(exc: QuoteRequestError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@router.post("/quotes/refresh/{token_address}", response_model=PaperQuoteOut)
async def refresh_stored_quote(
    token_address: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaperQuoteOut:
    if not settings.paper_trading_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Paper trading is disabled")
    try:
        row = await refresh_paper_quote(db, token_address, settings)
    except QuoteRequestError as exc:
        raise _quote_http(exc) from exc
    token = db.get(Token, row.token_id) if row.token_id else None
    payload = quote_to_public(row, settings, token=token)
    payload["external_request"] = not payload["cache_hit"]
    return PaperQuoteOut(**payload)


@router.get("/evidence/{mint}", response_model=CombinedEvidenceInspectResponse)
def get_combined_evidence(
    mint: str,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CombinedEvidenceInspectResponse:
    try:
        payload = inspect_combined_evidence(db, mint, settings=settings, limit=limit)
    except CombinedEvidenceStoreError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message) from exc
    latest = CombinedEvidenceRecordOut(**payload["latest"]) if payload["latest"] else None
    history = [CombinedEvidenceRecordOut(**item) for item in payload["history"]]
    return CombinedEvidenceInspectResponse(
        mint_address=payload["mint_address"],
        latest=latest,
        history=history,
        count=payload["count"],
        executable=False,
        quote_loader_source=False,
        external_request=False,
        wrote_database=False,
        max_quote_age_seconds=payload["max_quote_age_seconds"],
        note=payload["note"],
    )


@router.get("/identity/{mint}", response_model=PairIdentityInspectResponse)
def get_pair_identity(
    mint: str,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> PairIdentityInspectResponse:
    try:
        payload = inspect_pair_identity(db, mint, limit=limit)
    except PairIdentityError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.message) from exc
    latest = PairIdentityRecordOut(**payload["latest"]) if payload["latest"] else None
    history = [PairIdentityRecordOut(**item) for item in payload["history"]]
    return PairIdentityInspectResponse(
        mint_address=payload["mint_address"],
        configured=payload["configured"],
        status=payload["status"],
        tracked_pool_address=payload["tracked_pool_address"],
        latest=latest,
        history=history,
        count=payload["count"],
        identity_gate_accepts=payload["identity_gate_accepts"],
        identity_gate_reason=payload["identity_gate_reason"],
        executable=False,
        quote_loader_source=False,
        external_request=False,
        wrote_database=False,
        live_guarantee=False,
        note=payload["note"],
    )


@router.get("/order-preflight/{token_address}")
def paper_order_preflight_endpoint(
    token_address: str,
    direction: str = Query(default="BUY"),
    size: str = Query(default="0.01"),
    instruction: str | None = Query(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Read-only hypothetical paper-order preflight. No orders, quotes, or authorization."""

    if len(token_address) < 32 or len(token_address) > 64:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="INVALID_MINT")
    try:
        payload = paper_order_preflight(
            db,
            token_address,
            direction=direction,
            size=size,
            instruction=instruction,
            settings=settings,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    payload["wrote_database"] = False
    payload["external_request"] = False
    payload["scan"] = False
    payload["quote_created"] = False
    payload["order_created"] = False
    payload["buy_sell"] = False
    payload["executable_quote"] = False
    payload["trading_authorized"] = False
    payload["transaction_constructed"] = False
    payload["transaction_signed"] = False
    payload["transaction_submitted"] = False
    payload["human_authorization_status"] = "NOT_GRANTED"
    return payload


@router.get("/readiness-checklist/{token_address}")
def paper_readiness_checklist_endpoint(
    token_address: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Read-only operator checklist. No writes, RPC, quotes, or orders."""

    payload = paper_readiness_checklist(db, token_address, settings=settings)
    payload["wrote_database"] = False
    payload["external_request"] = False
    payload["scan"] = False
    payload["quote_created"] = False
    payload["buy_sell"] = False
    payload["executable_quote"] = False
    payload["trading_authorized"] = False
    return payload


@router.get("/decision-summary/{token_address}")
def paper_decision_summary_endpoint(
    token_address: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Read-only paper decision evidence. No writes, RPC, scans, or trading."""

    payload = paper_decision_summary(db, token_address, settings=settings)
    payload["wrote_database"] = False
    payload["external_request"] = False
    payload["scan"] = False
    payload["quote_created"] = False
    payload["buy_sell"] = False
    payload["executable_quote"] = False
    payload["trading_authorized"] = False
    return payload


@router.get("/pumpswap-historical-preview")
def pumpswap_historical_preview(
    mint: str = Query(..., min_length=32, max_length=64),
    quote_in_wsol: str = Query(default="0.01"),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Read-only Stage 23 historical FeeConfig preview. No RPC, DB writes, or BUY/SELL."""

    try:
        size = Decimal(quote_in_wsol)
    except Exception:
        size = Decimal("0")
    payload = preview_historical_quote(quote_in_wsol=size, expected_mint=mint, settings=settings)
    payload["wrote_database"] = False
    payload["external_request"] = False
    return payload


@router.get("/quotes/{token_address}", response_model=PaperQuoteOut)
def get_stored_quote(
    token_address: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaperQuoteOut:
    try:
        row = get_latest_stored_quote(db, token_address)
    except QuoteRequestError as exc:
        raise _quote_http(exc) from exc
    token = db.get(Token, row.token_id) if row.token_id else None
    payload = quote_to_public(row, settings, token=token)
    payload["external_request"] = False
    return PaperQuoteOut(**payload)
