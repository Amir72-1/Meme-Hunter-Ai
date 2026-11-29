"""Validate recorded USD token quotes for paper simulation. Never invent a price."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import PaperMarketQuote, Token
from app.services.paper_money import ZERO, PaperMoneyError, money
from app.services.paper_quote_service import (
    FRESHNESS_PROVIDER,
    MISSING_TRACKED_PAIR,
    PAIR_LOCK_MISMATCH,
    PAIR_TRACKED,
    STATUS_ACCEPTED,
    WRONG_CHAIN,
    paper_quote_is_executable,
)
from app.services.pumpswap_pair_identity import PairIdentityError, require_current_pair_identity
from app.timeutil import as_utc, utc_now

ON_DEMAND_SOURCE = "dexscreener_on_demand"
SNAPSHOT_RECORDED_AT = "SNAPSHOT_RECORDED_AT"


@dataclass
class PaperQuote:
    snapshot_id: int | None
    token_id: int
    mint_address: str
    price_usd: Decimal
    observed_at: datetime
    age_seconds: float
    liquidity_usd: Decimal | None
    source: str = ON_DEMAND_SOURCE
    quote_id: int | None = None
    freshness_basis: str = FRESHNESS_PROVIDER
    pair_address: str | None = None


class QuoteRejected(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _money_price(value: object, missing: str, invalid: str) -> Decimal:
    if value is None:
        raise QuoteRejected(missing, "No token price in USD. Market cap and FDV are not executable prices.")
    try:
        price = money(value)
    except PaperMoneyError as exc:
        raise QuoteRejected(invalid, str(exc)) from exc
    if price <= ZERO:
        raise QuoteRejected(invalid, "Token price must be greater than zero.")
    return price


def _money_liquidity(value: object, settings: Settings) -> Decimal:
    if value is None:
        raise QuoteRejected(
            "MISSING_LIQUIDITY",
            "Liquidity is missing. Missing liquidity is not treated as zero or as sufficient depth.",
        )
    try:
        liquidity = money(value)
    except PaperMoneyError as exc:
        raise QuoteRejected("INVALID_LIQUIDITY", str(exc)) from exc
    if liquidity <= ZERO:
        raise QuoteRejected(
            "INSUFFICIENT_LIQUIDITY",
            "Recorded liquidity is not positive. This is not treated as tradeable depth.",
        )
    minimum = money(settings.paper_min_liquidity_usd)
    if liquidity < minimum:
        raise QuoteRejected(
            "INSUFFICIENT_LIQUIDITY",
            f"Recorded liquidity {format(liquidity, 'f')} is below the paper minimum {format(minimum, 'f')}.",
        )
    return liquidity


def _age_or_stale(observed_at: datetime | None, now: datetime, settings: Settings, missing: str) -> float:
    if observed_at is None:
        raise QuoteRejected(missing, "Quote has no market observation timestamp.")
    age = (now - observed_at).total_seconds()
    if age < 0:
        raise QuoteRejected(
            "INVALID_TIMESTAMP",
            "Quote observation time is after the evaluation clock. Freshness fails closed.",
        )
    max_age = float(settings.paper_max_quote_age_seconds)
    if age > max_age:
        raise QuoteRejected(
            "STALE_QUOTE",
            f"Quote age {age:.1f}s exceeds maximum {max_age:.1f}s.",
        )
    return age


def enforce_pair_lock(row: PaperMarketQuote, token: Token) -> None:
    """Executable fills require the quote pool to equal the token's verified tracked pool."""

    chain = (token.chain or "").strip().lower()
    if chain and chain != "solana":
        raise QuoteRejected(
            WRONG_CHAIN,
            f"Token chain {token.chain!r} is not solana. Paper execution is Solana-only.",
        )
    tracked = (token.pair_address or "").strip()
    if not tracked:
        raise QuoteRejected(
            MISSING_TRACKED_PAIR,
            "Token has no verified tracked pool. Quotes cannot be executed without a pair lock.",
        )
    quoted = (row.pair_address or "").strip()
    if not quoted:
        raise QuoteRejected(
            PAIR_LOCK_MISMATCH,
            "Quote has no pair address. Missing pool identity is not executable.",
        )
    if quoted != tracked:
        raise QuoteRejected(
            PAIR_LOCK_MISMATCH,
            f"Quote pair {quoted} is not the tracked pool {tracked}. "
            "Alternate pools are not used even if they report higher liquidity.",
        )
    mint = (row.mint_address or "").strip()
    if mint and mint != token.token_address.strip():
        raise QuoteRejected(
            PAIR_LOCK_MISMATCH,
            "Quote mint does not match the token being traded.",
        )
    lock_status = (row.pair_match_status or "").strip()
    if lock_status != PAIR_TRACKED:
        raise QuoteRejected(
            PAIR_LOCK_MISMATCH,
            "Pair identity is not independently verified as TRACKED_PAIR. "
            f"Observed pair_match_status={lock_status or 'missing'}.",
        )


def _from_on_demand(row: PaperMarketQuote, token: Token, settings: Settings, now: datetime) -> PaperQuote | None:
    if row.status != STATUS_ACCEPTED:
        return None
    if row.freshness_basis != FRESHNESS_PROVIDER or row.market_observed_at is None:
        return None
    if not paper_quote_is_executable(row, settings, now=now, token=token):
        return None
    observed_at = as_utc(row.market_observed_at)
    price = _money_price(row.price_usd, "MISSING_PRICE", "INVALID_PRICE")
    liquidity = _money_liquidity(row.liquidity_usd, settings)
    age = _age_or_stale(observed_at, now, settings, "MISSING_QUOTE_TIMESTAMP")
    return PaperQuote(
        snapshot_id=None,
        token_id=token.id,
        mint_address=token.token_address,
        price_usd=price,
        observed_at=observed_at,
        age_seconds=age,
        liquidity_usd=liquidity,
        source=row.source or ON_DEMAND_SOURCE,
        quote_id=row.id,
        freshness_basis=row.freshness_basis,
        pair_address=row.pair_address,
    )


def _latest_on_demand(session: Session, token_id: int) -> PaperMarketQuote | None:
    return session.scalar(
        select(PaperMarketQuote)
        .where(PaperMarketQuote.token_id == token_id)
        .order_by(PaperMarketQuote.retrieved_at.desc(), PaperMarketQuote.id.desc())
        .limit(1)
    )


def load_executable_quote(
    session: Session,
    token: Token,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> PaperQuote:
    """Executable fills require a provider-observed on-demand quote. Discovery snapshots are not fills."""

    now = as_utc(now or utc_now())
    on_demand = _latest_on_demand(session, token.id)
    if on_demand is None:
        raise QuoteRejected(
            "MISSING_QUOTE",
            "No on-demand paper quote with provider-observed market time exists. "
            "Discovery snapshots are not executable fills.",
        )
    if on_demand.status == STATUS_ACCEPTED:
        enforce_pair_lock(on_demand, token)
        try:
            require_current_pair_identity(session, token)
        except PairIdentityError as exc:
            raise QuoteRejected(exc.reason, exc.message) from exc
    accepted = _from_on_demand(on_demand, token, settings, now)
    if accepted is not None:
        return accepted
    if on_demand.status == "PROVIDER_UNAVAILABLE":
        raise QuoteRejected("PROVIDER_UNAVAILABLE", "DexScreener did not return a usable quote.")
    if on_demand.status == STATUS_ACCEPTED:
        if on_demand.freshness_basis != FRESHNESS_PROVIDER or on_demand.market_observed_at is None:
            raise QuoteRejected(
                "UNPROVEN_QUOTE_FRESHNESS",
                "On-demand retrieval time does not prove the underlying DexScreener price is fresh. "
                "Discovery snapshot recorded_at is not a market observation time.",
            )
        observed = as_utc(on_demand.market_observed_at)
        _age_or_stale(observed, now, settings, "MISSING_QUOTE_TIMESTAMP")
        _money_price(on_demand.price_usd, "MISSING_PRICE", "INVALID_PRICE")
        _money_liquidity(on_demand.liquidity_usd, settings)
    if on_demand.reject_reason:
        raise QuoteRejected(on_demand.reject_reason, on_demand.notes or on_demand.reject_reason)
    raise QuoteRejected("MISSING_QUOTE", "Stored on-demand quote is not executable.")
