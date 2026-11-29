"""Bounded DexScreener pair-by-address inspection. PAPER_ONLY. Mock-tested.

Does not place orders, persist quotes, start schedulers, or call Solana RPC.
HTTP retrieval time and pairCreatedAt are never market observation times.
Observations are never executable quotes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.config import Settings, get_settings
from app.services.dexscreener_client import DexScreenerError, SOLANA_CHAIN_ID
from app.services.freshness_pilot import (
    DEX_TIMESTAMP_CANDIDATES,
    FRESH,
    INSUFFICIENT_DATA,
    NOT_OBSERVATION_TIME_FIELDS,
    POOL_MISMATCH,
    STALE,
    STATUS_ACCEPTED,
    STATUS_REJECTED,
    TIMESTAMP_UNPROVEN,
    _dex_identity,
    observation_age_seconds,
    present_timestamp_fields,
)
from app.services.market_data import to_float
from app.services.paper_quote_service import (
    FRESHNESS_PROVIDER,
    FRESHNESS_UNPROVEN,
    PROVIDER_TS_KEYS,
    extract_provider_timestamp,
)
from app.timeutil import as_utc, utc_now

SOURCE = "dexscreener_pair_by_address"
PAIR_BY_ADDRESS_PATH_TEMPLATE = "/pairs/v1/{chain}/{pair}"
# Same 1s allowance as pumpswap_liquidity.SLOT_TIME_CLOCK_SKEW_SECONDS
# (integer unix seconds vs sub-second wall clocks). Larger future deltas reject.
PROVIDER_CLOCK_SKEW_SECONDS = 1.0
TIMESTAMP_PROVENANCE_PROVIDER = FRESHNESS_PROVIDER
TIMESTAMP_PROVENANCE_UNPROVEN = FRESHNESS_UNPROVEN
TIMESTAMP_PROVENANCE_PAIR_CREATED = "PAIR_CREATED_AT_NOT_USED"


@dataclass
class PairByAddressObservation:
    source: str = SOURCE
    chain: str | None = None
    tracked_pool: str | None = None
    observed_pool: str | None = None
    mint: str | None = None
    base_mint: str | None = None
    quote_mint: str | None = None
    pair_match: bool = False
    mint_ok: bool = False
    chain_ok: bool = False
    price_usd: float | None = None
    liquidity_usd: float | None = None
    provider_observed_at: datetime | None = None
    retrieved_at: datetime | None = None
    observation_age_seconds: float | None = None
    timestamp_field_used: str | None = None
    timestamp_fields_present: list[str] = field(default_factory=list)
    timestamp_provenance: str = TIMESTAMP_PROVENANCE_UNPROVEN
    freshness_class: str = TIMESTAMP_UNPROVEN
    validation_status: str = STATUS_REJECTED
    reject_reason: str | None = None
    missing_fields: list[str] = field(default_factory=list)
    executable_quote: bool = False
    http_status: int | None = None
    details: dict[str, Any] = field(default_factory=dict)


def pair_by_address_path(pair_address: str, chain: str = SOLANA_CHAIN_ID) -> str:
    return PAIR_BY_ADDRESS_PATH_TEMPLATE.format(chain=chain, pair=pair_address.strip())


def coerce_pair_items(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        if isinstance(payload.get("pairs"), list):
            return [item for item in payload["pairs"] if isinstance(item, dict)]
        if isinstance(payload.get("pair"), dict):
            return [payload["pair"]]
        return [payload]
    return []


def lock_exact_pair(payload: Any, tracked_pool: str) -> dict[str, Any] | None:
    """Require exact pairAddress. Do not fall back to another document."""

    wanted = tracked_pool.strip()
    if not wanted:
        return None
    for item in coerce_pair_items(payload):
        if str(item.get("pairAddress") or "").strip() == wanted:
            return item
    return None


def _classify_timestamp(
    *,
    field_used: str | None,
    provider_at: datetime | None,
    retrieved_at: datetime,
    max_age: float,
    skew_seconds: float,
) -> tuple[str, str | None, str, float | None]:
    """Return freshness_class, reject_reason, provenance, age_seconds."""

    retrieved = as_utc(retrieved_at) or utc_now()
    if not field_used:
        return TIMESTAMP_UNPROVEN, "MISSING_TIMESTAMP", TIMESTAMP_PROVENANCE_UNPROVEN, None
    observed = as_utc(provider_at)
    if observed is None:
        return TIMESTAMP_UNPROVEN, "INVALID_TIMESTAMP", TIMESTAMP_PROVENANCE_UNPROVEN, None
    age = (retrieved - observed).total_seconds()
    if age < -float(skew_seconds):
        return TIMESTAMP_UNPROVEN, "FUTURE_PROVIDER_TIMESTAMP", TIMESTAMP_PROVENANCE_UNPROVEN, round(age, 6)
    if age < 0:
        age = 0.0
    if age > max_age:
        return STALE, "STALE_PROVIDER_TIMESTAMP", TIMESTAMP_PROVENANCE_PROVIDER, round(age, 6)
    return FRESH, None, TIMESTAMP_PROVENANCE_PROVIDER, round(age, 6)


def inspect_pair_by_address(
    payload: Any,
    *,
    mint: str,
    tracked_pool: str,
    retrieved_at: datetime | None = None,
    settings: Settings | None = None,
    http_status: int | None = 200,
    provider_error: str | None = None,
) -> PairByAddressObservation:
    """Validate one pair-by-address document. Never promotes an executable quote."""

    settings = settings or get_settings()
    retrieved = as_utc(retrieved_at) or utc_now()
    obs = PairByAddressObservation(
        mint=mint,
        tracked_pool=tracked_pool,
        retrieved_at=retrieved,
        http_status=http_status,
        executable_quote=False,
        details={
            "source": SOURCE,
            "path_template": PAIR_BY_ADDRESS_PATH_TEMPLATE,
            "retrieval_time_not_observation_time": True,
            "pairCreatedAt_not_used_as_observation_time": True,
            "parser_candidate_keys": list(PROVIDER_TS_KEYS),
            "clock_skew_seconds": PROVIDER_CLOCK_SKEW_SECONDS,
            "executable_quote": False,
        },
    )
    if provider_error or (http_status is not None and http_status != 200):
        obs.freshness_class = INSUFFICIENT_DATA
        obs.validation_status = STATUS_REJECTED
        obs.reject_reason = "PROVIDER_UNAVAILABLE"
        obs.missing_fields = ["provider_payload"]
        obs.details["provider_error"] = provider_error
        return obs

    pair = lock_exact_pair(payload, tracked_pool)
    items = coerce_pair_items(payload)
    if pair is None:
        other = None
        if items:
            other = str(items[0].get("pairAddress") or "").strip() or None
        obs.observed_pool = other
        obs.chain = str(items[0].get("chainId") or "").lower() if items else None
        obs.pair_match = False
        obs.freshness_class = POOL_MISMATCH if other and other != tracked_pool.strip() else INSUFFICIENT_DATA
        obs.validation_status = STATUS_REJECTED
        obs.reject_reason = "POOL_MISMATCH" if obs.freshness_class == POOL_MISMATCH else "PAIR_NOT_FOUND"
        obs.missing_fields = ["observed_pool"] if not other else []
        obs.timestamp_fields_present = present_timestamp_fields(items[0], DEX_TIMESTAMP_CANDIDATES) if items else []
        return obs

    chain = str(pair.get("chainId") or "").lower()
    obs.chain = chain
    obs.chain_ok = chain == SOLANA_CHAIN_ID
    obs.observed_pool = str(pair.get("pairAddress") or "").strip() or None
    obs.pair_match = obs.observed_pool == tracked_pool.strip()
    identity_ok, identity_reject, base_mint, quote_mint = _dex_identity(pair, mint)
    obs.base_mint = base_mint
    obs.quote_mint = quote_mint
    obs.mint_ok = identity_ok
    obs.price_usd = to_float(pair.get("priceUsd"))
    liq_obj = pair.get("liquidity")
    obs.liquidity_usd = to_float(liq_obj.get("usd")) if isinstance(liq_obj, dict) else None
    ts_present = present_timestamp_fields(pair, DEX_TIMESTAMP_CANDIDATES)
    not_obs = present_timestamp_fields(pair, NOT_OBSERVATION_TIME_FIELDS)
    provider_at, raw_ts = extract_provider_timestamp(pair)
    field_used = next((key for key in DEX_TIMESTAMP_CANDIDATES if key in ts_present), None)
    obs.timestamp_fields_present = ts_present
    obs.timestamp_field_used = field_used
    obs.provider_observed_at = provider_at
    obs.details.update(
        {
            "timestamp_fields_present": ts_present,
            "non_observation_time_fields_present": not_obs,
            "provider_timestamp_raw": raw_ts,
            "price_usd_present": pair.get("priceUsd") not in (None, ""),
            "missing_liquidity_is_null": obs.liquidity_usd is None,
        }
    )

    missing: list[str] = []
    if not obs.chain_ok:
        obs.freshness_class = INSUFFICIENT_DATA
        obs.reject_reason = "WRONG_CHAIN"
        missing.append("chain")
    elif identity_reject:
        obs.freshness_class = INSUFFICIENT_DATA
        obs.reject_reason = identity_reject
        missing.append("identity")
    elif not obs.pair_match:
        obs.freshness_class = POOL_MISMATCH
        obs.reject_reason = "POOL_MISMATCH"
    elif obs.price_usd is None and (
        pair.get("priceNative") not in (None, "") or pair.get("priceNativeUsd") not in (None, "")
    ):
        obs.freshness_class = INSUFFICIENT_DATA
        obs.reject_reason = "UNSUPPORTED_PRICE_DENOMINATION"
        missing.append("price_usd")
    elif obs.price_usd is None:
        obs.freshness_class = INSUFFICIENT_DATA
        obs.reject_reason = "MISSING_PRICE"
        missing.append("price_usd")
    else:
        klass, ts_reason, provenance, age = _classify_timestamp(
            field_used=field_used,
            provider_at=obs.provider_observed_at,
            retrieved_at=retrieved,
            max_age=float(settings.paper_max_quote_age_seconds),
            skew_seconds=PROVIDER_CLOCK_SKEW_SECONDS,
        )
        obs.freshness_class = klass
        obs.reject_reason = ts_reason
        obs.timestamp_provenance = provenance
        obs.observation_age_seconds = age
        if obs.liquidity_usd is None:
            missing.append("liquidity.usd")
        if klass == FRESH:
            obs.validation_status = STATUS_ACCEPTED
        if klass == TIMESTAMP_UNPROVEN:
            missing.append("provider_observed_at")

    if obs.liquidity_usd is None and "liquidity.usd" not in missing:
        missing.append("liquidity.usd")
    obs.missing_fields = list(dict.fromkeys(missing))
    if obs.observation_age_seconds is None:
        obs.observation_age_seconds = observation_age_seconds(obs.provider_observed_at, retrieved)
    if not_obs:
        obs.details["pair_created_provenance"] = TIMESTAMP_PROVENANCE_PAIR_CREATED
    obs.executable_quote = False
    obs.details["executable_quote"] = False
    if obs.freshness_class != FRESH:
        obs.validation_status = STATUS_REJECTED
    return obs


async def fetch_pair_by_address_mocked(
    client: Any,
    pair_address: str,
    *,
    chain: str = SOLANA_CHAIN_ID,
) -> Any:
    """Thin wrapper. Callers must inject a mocked DexScreenerClient transport."""

    if chain.lower() != SOLANA_CHAIN_ID:
        raise DexScreenerError("pair-by-address adapter only requests Solana")
    return await client.get_pairs_by_address(pair_address, chain_id=chain)
