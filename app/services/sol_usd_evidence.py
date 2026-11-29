"""Independently timestamped SOL/USD evidence. Mocked providers only.

Never inferred from GATO/USD. HTTP retrieval time is not a price observation.
This module does not write the catalog or place orders.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.config import Settings, get_settings
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN
from app.services.pumpswap_liquidity import WSOL_MINT
from app.timeutil import as_utc, utc_now

MOCK_SOL_USD_PROVIDER = "mock_independent_sol_usd"
SOL_USD_MARKET_ID = f"solana:{WSOL_MINT}/usd"
STATUS_VERIFIED = "VERIFIED"
STATUS_REJECTED = "REJECTED"


@dataclass
class SolUsdObservation:
    provider: str
    quote_mint: str
    market_id: str
    price_usd: Decimal | None
    observed_at: datetime | None
    retrieved_at: datetime | None
    freshness_basis: str
    status: str
    reject_reason: str | None
    provider_ref: str | None = None
    notes: str = (
        "SOL/USD must be independently observed. GATO/USD and pool ratios are not SOL/USD. "
        "Retrieval time is metadata only."
    )
    details: dict[str, Any] = field(default_factory=dict)


def inspect_sol_usd(
    payload: Any,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    expected_quote_mint: str = WSOL_MINT,
    expected_market_id: str = SOL_USD_MARKET_ID,
    expected_provider: str | None = None,
) -> SolUsdObservation:
    """Parse mocked SOL/USD. Does not call HTTP and does not infer from GATO."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    window = float(settings.paper_max_quote_age_seconds)
    observation = SolUsdObservation(
        provider="",
        quote_mint=expected_quote_mint,
        market_id=expected_market_id,
        price_usd=None,
        observed_at=None,
        retrieved_at=None,
        freshness_basis=FRESHNESS_UNPROVEN,
        status=STATUS_REJECTED,
        reject_reason=None,
        details={
            "http_retrieval_is_not_observation_time": True,
            "inferred_from_gato_usd": False,
            "window_seconds": window,
        },
    )
    if not isinstance(payload, dict):
        observation.reject_reason = "INVALID_PAYLOAD"
        return observation
    provider = str(payload.get("provider") or "").strip()
    observation.provider = provider
    observation.provider_ref = str(payload.get("provider_ref") or payload.get("id") or "") or None
    retrieved = _parse_time(payload.get("retrieved_at"))
    observation.retrieved_at = retrieved
    quote_mint = str(payload.get("quote_mint") or payload.get("mint") or "").strip()
    market_id = str(payload.get("market_id") or "").strip()
    if expected_provider and provider != expected_provider:
        observation.reject_reason = "WRONG_MARKET"
        observation.notes = f"{observation.notes} Provider {provider!r} is not {expected_provider!r}."
        return observation
    if quote_mint and quote_mint != expected_quote_mint:
        observation.reject_reason = "WRONG_MARKET"
        observation.notes = f"{observation.notes} Quote mint {quote_mint} is not WSOL."
        return observation
    if market_id and market_id != expected_market_id:
        observation.reject_reason = "WRONG_MARKET"
        observation.notes = f"{observation.notes} Market {market_id} is not {expected_market_id}."
        return observation
    if not provider:
        observation.reject_reason = "MISSING_PROVIDER"
        return observation
    observation.quote_mint = expected_quote_mint
    observation.market_id = market_id or expected_market_id
    price = _as_decimal(payload.get("price_usd"))
    observation.price_usd = price
    if price is None or price <= 0:
        observation.reject_reason = "INVALID_SOL_USD"
        observation.notes = f"{observation.notes} SOL/USD must be a positive Decimal."
        return observation
    observed = _parse_time(payload.get("observed_at") or payload.get("provider_timestamp"))
    observation.observed_at = observed
    if observed is None:
        observation.reject_reason = "MISSING_TIMESTAMP"
        observation.freshness_basis = FRESHNESS_UNPROVEN
        observation.notes = f"{observation.notes} Retrieval time is not substituted."
        return observation
    observation.freshness_basis = FRESHNESS_PROVIDER
    age = (now - observed).total_seconds()
    observation.details["age_seconds"] = age
    if age < 0:
        observation.reject_reason = "FUTURE_TIMESTAMP"
        return observation
    if age > window:
        observation.reject_reason = "STALE_SOL_USD"
        return observation
    observation.status = STATUS_VERIFIED
    observation.reject_reason = None
    return observation


def _parse_time(value: Any) -> datetime | None:
    from app.services.geckoterminal_trades import parse_block_timestamp

    return as_utc(parse_block_timestamp(value)) if value is not None else None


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
