"""Construct pair-locked paper quotes from GeckoTerminal evidence. Not an order path."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import PaperMarketQuote, Token
from app.services.geckoterminal_trades import (
    GECKOTERMINAL_BASE,
    NETWORK_SOLANA,
    GeckoTerminalClient,
    PoolTradeObservation,
    TradeInspectError,
    inspect_latest_pool_trade,
    parse_block_timestamp,
    pool_path,
    trades_path,
)
from app.services.paper_quote_service import (
    FRESHNESS_PROVIDER,
    FRESHNESS_UNPROVEN,
    PAIR_MISMATCH,
    PAIR_TRACKED,
    STATUS_ACCEPTED,
    STATUS_REJECTED,
    paper_quote_is_executable,
)
from app.services.solana_pda import is_valid_pubkey
from app.timeutil import as_utc, utc_now

PRICE_SOURCE = "geckoterminal_pool_trades"
LIQUIDITY_SOURCE = "geckoterminal_pool_reserve_in_usd"
QUOTE_SOURCE = "geckoterminal_pool"
LIQUIDITY_NOTE = (
    "reserve_in_usd is documented total pool reserve USD, not guaranteed executable depth. "
    "pool_created_at is pool birth and is not a liquidity observation time. "
    "HTTP retrieval time is not substituted for a missing liquidity observation timestamp."
)


@dataclass
class PoolLiquidityObservation:
    pool_address: str
    reserve_in_usd: Decimal | None
    observed_at: datetime | None
    freshness_basis: str
    retrieved_at: datetime
    pool_created_at: datetime | None
    reject_reason: str | None
    detail: str


@dataclass
class ConstructedGeckoQuote:
    status: str
    reject_reason: str | None
    price_usd: Decimal | None
    liquidity_usd: Decimal | None
    market_observed_at: datetime | None
    freshness_basis: str
    liquidity_freshness_basis: str
    liquidity_observed_at: datetime | None
    pair_address: str
    pair_match_status: str
    tx_signature: str | None
    block_number: int | None
    trade_id: str | None
    notes: str
    details: dict[str, Any]
    executable: bool


def _as_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite():
        return None
    return amount


def inspect_pool_liquidity(
    payload: Any,
    *,
    pool_address: str,
    retrieved_at: datetime | None = None,
) -> PoolLiquidityObservation:
    retrieved = as_utc(retrieved_at) or utc_now()
    pool = pool_address.strip()
    if not is_valid_pubkey(pool):
        raise TradeInspectError("INVALID_POOL", "pool_address must be a valid Solana public key.")
    if not isinstance(payload, dict):
        raise TradeInspectError("INVALID_POOL_PAYLOAD", "Pool detail payload is not an object.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise TradeInspectError("POOL_NOT_INDEXED", "Pool detail has no data object.")
    attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
    reported = str(attrs.get("address") or "").strip()
    ident = str(data.get("id") or "")
    ident_pool = ident.split("_", 1)[1] if ident.startswith("solana_") else ident
    if reported and reported != pool and ident_pool != pool:
        raise TradeInspectError("WRONG_POOL", f"Pool detail address {reported or ident} != {pool}.")
    if reported and reported != pool:
        raise TradeInspectError("WRONG_POOL", f"Pool detail address {reported} != {pool}.")
    created = parse_block_timestamp(attrs.get("pool_created_at"))
    reserve = _as_decimal(attrs.get("reserve_in_usd"))
    if attrs.get("reserve_in_usd") is None or attrs.get("reserve_in_usd") == "":
        return PoolLiquidityObservation(
            pool_address=pool,
            reserve_in_usd=None,
            observed_at=None,
            freshness_basis=FRESHNESS_UNPROVEN,
            retrieved_at=retrieved,
            pool_created_at=created,
            reject_reason="MISSING_LIQUIDITY",
            detail=LIQUIDITY_NOTE + " reserve_in_usd is missing.",
        )
    if reserve is None or reserve <= 0:
        return PoolLiquidityObservation(
            pool_address=pool,
            reserve_in_usd=reserve,
            observed_at=None,
            freshness_basis=FRESHNESS_UNPROVEN,
            retrieved_at=retrieved,
            pool_created_at=created,
            reject_reason="INSUFFICIENT_LIQUIDITY",
            detail=LIQUIDITY_NOTE + " reserve_in_usd is not a positive amount.",
        )
    return PoolLiquidityObservation(
        pool_address=pool,
        reserve_in_usd=reserve,
        observed_at=None,
        freshness_basis=FRESHNESS_UNPROVEN,
        retrieved_at=retrieved,
        pool_created_at=created,
        reject_reason="UNPROVEN_LIQUIDITY_FRESHNESS",
        detail=LIQUIDITY_NOTE,
    )


def construct_gecko_quote(
    trade: PoolTradeObservation,
    liquidity: PoolLiquidityObservation,
    *,
    token: Token,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> ConstructedGeckoQuote:
    """Build a paper quote candidate. Does not place orders."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    tracked = (token.pair_address or "").strip()
    pair_status = PAIR_TRACKED if tracked and tracked == trade.pool_address else PAIR_MISMATCH
    notes = list(trade.notes) + [liquidity.detail]
    details = {
        "price_source": PRICE_SOURCE,
        "liquidity_source": LIQUIDITY_SOURCE,
        "price_observed_at": trade.block_timestamp.isoformat(),
        "liquidity_observed_at": None,
        "liquidity_is_executable_depth": False,
        "pool_created_at": liquidity.pool_created_at.isoformat() if liquidity.pool_created_at else None,
        "trade_kind": trade.kind,
        "from_token_address": trade.from_token_address,
        "to_token_address": trade.to_token_address,
        "executable_quote": False,
    }
    reject = None
    if token.token_address != trade.token_mint:
        reject = "WRONG_TOKEN"
    elif tracked and tracked != trade.pool_address:
        reject = PAIR_MISMATCH
    elif tracked and tracked != liquidity.pool_address:
        reject = PAIR_MISMATCH
    elif liquidity.reject_reason == "MISSING_LIQUIDITY":
        reject = "MISSING_LIQUIDITY"
    elif liquidity.reserve_in_usd is None:
        reject = "MISSING_LIQUIDITY"
    elif liquidity.reserve_in_usd < Decimal(str(settings.paper_min_liquidity_usd)):
        reject = "INSUFFICIENT_LIQUIDITY"
    elif liquidity.observed_at is None or liquidity.freshness_basis != FRESHNESS_PROVIDER:
        reject = "UNPROVEN_LIQUIDITY_FRESHNESS"
    else:
        liq_age = (now - liquidity.observed_at).total_seconds()
        if liq_age < 0:
            reject = "INVALID_TIMESTAMP"
        elif liq_age > float(settings.paper_max_quote_age_seconds):
            reject = "STALE_LIQUIDITY"

    status = STATUS_REJECTED if reject else STATUS_ACCEPTED
    liq_usd = float(liquidity.reserve_in_usd) if liquidity.reserve_in_usd is not None else None
    candidate = ConstructedGeckoQuote(
        status=status,
        reject_reason=reject,
        price_usd=trade.price_usd,
        liquidity_usd=None if liq_usd is None else liq_usd,
        market_observed_at=trade.block_timestamp,
        freshness_basis=FRESHNESS_PROVIDER,
        liquidity_freshness_basis=liquidity.freshness_basis,
        liquidity_observed_at=liquidity.observed_at,
        pair_address=trade.pool_address,
        pair_match_status=pair_status,
        tx_signature=trade.tx_hash,
        block_number=trade.block_number,
        trade_id=trade.trade_id,
        notes="; ".join(notes),
        details=details,
        executable=False,
    )
    if reject is None:
        # Executable only after persist+load gates; construction still does not submit orders.
        candidate.executable = (
            status == STATUS_ACCEPTED
            and candidate.liquidity_observed_at is not None
            and candidate.liquidity_freshness_basis == FRESHNESS_PROVIDER
        )
    candidate.details["executable_quote"] = candidate.executable
    if reject:
        candidate.notes = f"{candidate.notes} reject={reject}."
    return candidate


def persist_gecko_quote(
    session: Session,
    token: Token,
    constructed: ConstructedGeckoQuote,
    *,
    retrieved_at: datetime | None = None,
    http_status: int | None = None,
) -> PaperMarketQuote:
    previous = session.scalar(
        select(PaperMarketQuote)
        .where(PaperMarketQuote.token_id == token.id)
        .order_by(PaperMarketQuote.retrieved_at.desc(), PaperMarketQuote.id.desc())
        .limit(1)
    )
    row = PaperMarketQuote(
        token_id=token.id,
        mint_address=token.token_address,
        pair_address=constructed.pair_address,
        dex_name="pumpswap",
        price_usd=float(constructed.price_usd) if constructed.price_usd is not None else None,
        liquidity_usd=constructed.liquidity_usd,
        source=QUOTE_SOURCE,
        retrieved_at=as_utc(retrieved_at) or utc_now(),
        market_observed_at=constructed.market_observed_at,
        provider_timestamp_raw=(
            constructed.market_observed_at.isoformat() if constructed.market_observed_at else None
        ),
        freshness_basis=constructed.freshness_basis,
        status=constructed.status,
        reject_reason=constructed.reject_reason,
        pair_match_status=constructed.pair_match_status,
        previous_quote_id=previous.id if previous is not None else None,
        cache_hit=0,
        http_status=http_status,
        notes=constructed.notes,
        details_json=json.dumps(constructed.details),
        liquidity_source=LIQUIDITY_SOURCE,
        liquidity_observed_at=constructed.liquidity_observed_at,
        liquidity_freshness_basis=constructed.liquidity_freshness_basis,
        price_source=PRICE_SOURCE,
        tx_signature=constructed.tx_signature,
        block_number=constructed.block_number,
        trade_id=constructed.trade_id,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


async def collect_gecko_quote(
    session: Session,
    token: Token,
    *,
    pool_address: str,
    settings: Settings | None = None,
    client: GeckoTerminalClient | None = None,
    now: datetime | None = None,
) -> tuple[PaperMarketQuote, ConstructedGeckoQuote]:
    """Fetch trades then pool detail. Persist one quote. Does not place orders."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    pool = pool_address.strip()
    mint = token.token_address
    owns = client is None
    active = client
    retrieved = utc_now()
    try:
        if owns:
            active = GeckoTerminalClient(timeout_seconds=float(settings.dexscreener_timeout_seconds))
            await active.__aenter__()
        assert active is not None
        trade_status, trade_payload = await active.get_pool_trades(NETWORK_SOLANA, pool)
        pool_status, pool_payload = await active.get_pool(NETWORK_SOLANA, pool)
    finally:
        if owns and active is not None:
            await active.__aexit__(None, None, None)

    try:
        liquidity = inspect_pool_liquidity(pool_payload, pool_address=pool, retrieved_at=retrieved)
    except TradeInspectError as exc:
        liquidity = PoolLiquidityObservation(
            pool_address=pool,
            reserve_in_usd=None,
            observed_at=None,
            freshness_basis=FRESHNESS_UNPROVEN,
            retrieved_at=retrieved,
            pool_created_at=None,
            reject_reason=exc.reason,
            detail=exc.message,
        )
    try:
        trade = inspect_latest_pool_trade(
            trade_payload,
            pool_address=pool,
            token_mint=mint,
            settings=settings,
            now=now,
            retrieved_at=retrieved,
        )
        constructed = construct_gecko_quote(trade, liquidity, token=token, settings=settings, now=now)
    except TradeInspectError as exc:
        constructed = ConstructedGeckoQuote(
            status=STATUS_REJECTED,
            reject_reason=exc.reason,
            price_usd=None,
            liquidity_usd=float(liquidity.reserve_in_usd) if liquidity.reserve_in_usd is not None else None,
            market_observed_at=None,
            freshness_basis=FRESHNESS_UNPROVEN,
            liquidity_freshness_basis=liquidity.freshness_basis,
            liquidity_observed_at=liquidity.observed_at,
            pair_address=pool,
            pair_match_status=PAIR_TRACKED if (token.pair_address or "").strip() == pool else PAIR_MISMATCH,
            tx_signature=None,
            block_number=None,
            trade_id=None,
            notes=exc.message,
            details={"executable_quote": False, "liquidity_is_executable_depth": False},
            executable=False,
        )
    constructed.details["trade_http_status"] = trade_status
    constructed.details["pool_http_status"] = pool_status
    constructed.details["trades_endpoint"] = f"{GECKOTERMINAL_BASE}{trades_path(NETWORK_SOLANA, pool)}"
    constructed.details["pool_endpoint"] = f"{GECKOTERMINAL_BASE}{pool_path(NETWORK_SOLANA, pool)}"
    row = persist_gecko_quote(
        session,
        token,
        constructed,
        retrieved_at=retrieved,
        http_status=trade_status,
    )
    row.details_json = json.dumps(constructed.details)
    session.commit()
    session.refresh(row)
    constructed.executable = paper_quote_is_executable(row, settings, now=now, token=token)
    return row, constructed
