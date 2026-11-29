"""Isolated signed virtual-quote-reserve model. PAPER_ONLY.

Does not import or modify the production quote simulator.
SDK 2.1.0: effective_quote_reserves = quote_vault_balance + virtual_quote_reserves (signed).
Fee buckets are excluded from sell/deposit liquidity, not from the pricing sum.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

UNKNOWN = "UNKNOWN"
I128_MIN = -(1 << 127)
I128_MAX = (1 << 127) - 1
U64_MAX = (1 << 64) - 1

MISSING = "MISSING_VIRTUAL_QUOTE_RESERVES"
OVERFLOW = "SIGNED_I128_OVERFLOW"
UNDERFLOW = "SIGNED_I128_UNDERFLOW"
FEE_BUCKET_UNDERFLOW = "FEE_BUCKET_UNDERFLOW"
UNSUPPORTED_FIELD = "UNSUPPORTED_FIELD"


@dataclass
class EffectiveQuoteReserves:
    status: str
    reject_reason: str | None
    virtual_quote_reserves: int | None
    quote_vault_balance: int | None
    protocol_fees: int | None
    creator_fees: int | None
    effective_quote_reserves: int | None
    real_quote_liquidity: int | None
    boost_sigma: int | None
    unknown_fields: tuple[str, ...]
    executable_quote: bool = False
    details: dict[str, Any] | None = None


def decode_i128_le(raw: bytes) -> int:
    if len(raw) != 16:
        raise ValueError("i128 requires 16 bytes")
    return int.from_bytes(raw, "little", signed=True)


def encode_i128_le(value: int) -> bytes:
    if value < I128_MIN or value > I128_MAX:
        raise OverflowError(OVERFLOW)
    return int(value).to_bytes(16, "little", signed=True)


def _reject(reason: str, **kwargs: Any) -> EffectiveQuoteReserves:
    return EffectiveQuoteReserves(
        status="REJECTED",
        reject_reason=reason,
        virtual_quote_reserves=kwargs.get("virtual_quote_reserves"),
        quote_vault_balance=kwargs.get("quote_vault_balance"),
        protocol_fees=kwargs.get("protocol_fees"),
        creator_fees=kwargs.get("creator_fees"),
        effective_quote_reserves=None,
        real_quote_liquidity=None,
        boost_sigma=None,
        unknown_fields=tuple(kwargs.get("unknown_fields") or ()),
        executable_quote=False,
        details=kwargs.get("details"),
    )


def effective_quote_reserves(
    *,
    quote_vault_balance: int | None,
    virtual_quote_reserves: int | object | None,
    protocol_fees: int | object | None = 0,
    creator_fees: int | object | None = 0,
    boost_reserves: int | object | None = None,
) -> EffectiveQuoteReserves:
    """Compute pricing and liquidity quote figures with fail-closed UNKNOWN."""

    unknown: list[str] = []
    if virtual_quote_reserves is None or virtual_quote_reserves is UNKNOWN:
        unknown.append("virtual_quote_reserves")
        return _reject(MISSING, quote_vault_balance=quote_vault_balance, unknown_fields=unknown)
    if quote_vault_balance is None or quote_vault_balance is UNKNOWN:
        unknown.append("quote_vault_balance")
        return _reject("MISSING_QUOTE_VAULT", unknown_fields=unknown)
    if protocol_fees is UNKNOWN:
        unknown.append("protocol_fees")
        return _reject("MISSING_PROTOCOL_FEES", unknown_fields=unknown)
    if creator_fees is UNKNOWN:
        unknown.append("creator_fees")
        return _reject("MISSING_CREATOR_FEES", unknown_fields=unknown)
    if boost_reserves not in (None, 0) and boost_reserves is not UNKNOWN:
        return _reject(
            UNSUPPORTED_FIELD,
            virtual_quote_reserves=int(virtual_quote_reserves) if isinstance(virtual_quote_reserves, int) else None,
            quote_vault_balance=int(quote_vault_balance) if isinstance(quote_vault_balance, int) else None,
            details={"boost_reserves": "positive boost reserves are not a pricing input; use documented boost sigma"},
            unknown_fields=("boost_reserves",),
        )
    if boost_reserves is UNKNOWN:
        return _reject(UNSUPPORTED_FIELD, unknown_fields=("boost_reserves",))

    try:
        vault = int(quote_vault_balance)
        virtual = int(virtual_quote_reserves)
        proto = 0 if protocol_fees is None else int(protocol_fees)
        creator = 0 if creator_fees is None else int(creator_fees)
    except (TypeError, ValueError):
        return _reject("INVALID_INTEGER_FIELD")

    if vault < 0 or vault > U64_MAX:
        return _reject(OVERFLOW, quote_vault_balance=vault, virtual_quote_reserves=virtual)
    if virtual < I128_MIN or virtual > I128_MAX:
        return _reject(OVERFLOW, quote_vault_balance=vault, virtual_quote_reserves=virtual)
    if proto < 0 or creator < 0 or proto > U64_MAX or creator > U64_MAX:
        return _reject(OVERFLOW, protocol_fees=proto, creator_fees=creator)

    pricing = vault + virtual
    if pricing < I128_MIN:
        return _reject(
            UNDERFLOW,
            quote_vault_balance=vault,
            virtual_quote_reserves=virtual,
            protocol_fees=proto,
            creator_fees=creator,
        )
    if pricing > I128_MAX:
        return _reject(
            OVERFLOW,
            quote_vault_balance=vault,
            virtual_quote_reserves=virtual,
            protocol_fees=proto,
            creator_fees=creator,
        )

    liquidity = vault - proto - creator
    if liquidity < 0:
        return _reject(
            FEE_BUCKET_UNDERFLOW,
            quote_vault_balance=vault,
            virtual_quote_reserves=virtual,
            protocol_fees=proto,
            creator_fees=creator,
            details={"pricing_sum": pricing},
        )

    boost_sigma = virtual + proto + creator
    return EffectiveQuoteReserves(
        status="OK",
        reject_reason=None,
        virtual_quote_reserves=virtual,
        quote_vault_balance=vault,
        protocol_fees=proto,
        creator_fees=creator,
        effective_quote_reserves=pricing,
        real_quote_liquidity=liquidity,
        boost_sigma=boost_sigma,
        unknown_fields=(),
        executable_quote=False,
        details={
            "formula": "quote_vault_balance + virtual_quote_reserves",
            "liquidity_formula": "quote_vault_balance - protocol_fees - creator_fees",
            "boost_sigma_formula": "virtual_quote_reserves + protocol_fees + creator_fees",
            "negative_virtual_supported": True,
            "unknown_not_coerced_to_zero": True,
            "source": "Official SDK reference @pump-fun/pump-swap-sdk@2.1.0 Pool comments / README",
        },
    )
