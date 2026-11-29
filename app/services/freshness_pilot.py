"""Stage 9 bounded market-data freshness pilot.

Mocked providers only. Never writes meme_hunter.db. Never starts the scheduler,
never places paper orders, and never promotes observations to executable quotes.
HTTP retrieval time is not a market observation time.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import Column, DateTime, Float, Integer, MetaData, String, Table, Text, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import is_live_production_catalog, project_live_catalog_path
from app.models import MarketSnapshot, PaperOrder, PaperPortfolio, PaperPosition, Token
from app.services.geckoterminal_trades import TradeInspectError, inspect_latest_pool_trade
from app.services.market_data import to_float
from app.services.paper_quote_service import PROVIDER_TS_KEYS, extract_provider_timestamp
from app.services.paper_trading import ENTRY_PAIR_WARNING, _entry_pair_fields
from app.timeutil import as_utc, utc_now

logger = logging.getLogger("meme_hunter.freshness_pilot")

GATO_MINT = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"
PILOT_MAX_TOKENS = 5
PROVIDERS = ("dexscreener", "geckoterminal")
MAX_ATTEMPTS_PER_TOKEN_PER_PROVIDER = 1
MAX_HTTP_REQUESTS = PILOT_MAX_TOKENS * len(PROVIDERS)
MAX_RETRIES = 0
STAGE10_APPROVAL = "CONFIRM_STAGE10_LIVE_MARKET_DATA_PILOT"
STAGE10_FIXED_SAMPLE: tuple[tuple[str, str], ...] = (
    (GATO_MINT, "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m"),
    ("Egixshu1ZCTsZdGfpCpAVKrWxJydAh98pGfa6vVSpump", "6bDRk5H9crEaSbMA6pibYvr5L3vzmQowLFRbrJAspb3E"),
    ("37q7HETkhKc24nzbBbNM78zj4eMZXAeE9L2TMTAHqpay", "GhiUA1whqmvqHfXVHjaSyfwbtkY3784gQ2zVU3GXsc6H"),
    ("3Uw2Qj29qDr5YmCS8pdaBmYaLPc69y9XQD7LxEVEpump", "GFxQW2tbLfgwL5CV5eqzpXr3DBgu6VYkyJq8oADstk4v"),
    ("AuvN7jB3op4zgt7zNGhQvdPNHLdq6ihQ9fSsmcXspump", "2LjXHh5xUrqzBwi3Z5GFgghvkc6wyqmBoNjfkFuXfwGP"),
)
DEX_TIMESTAMP_CANDIDATES = ("updatedAt", "priceTimestamp", "lastTradeTimestamp", "timestamp")
GECKO_TIMESTAMP_CANDIDATES = ("block_timestamp", "block_time", "timestamp")
NOT_OBSERVATION_TIME_FIELDS = ("pairCreatedAt", "pool_created_at", "createdAt")

FRESH = "FRESH"
STALE = "STALE"
TIMESTAMP_UNPROVEN = "TIMESTAMP_UNPROVEN"
POOL_MISMATCH = "POOL_MISMATCH"
INSUFFICIENT_DATA = "INSUFFICIENT_DATA"

STATUS_ACCEPTED = "ACCEPTED"
STATUS_REJECTED = "REJECTED"

PROVIDER_FIELD_AUDIT = {
    "dexscreener": {
        "verifiable": [
            "chainId",
            "pairAddress",
            "baseToken.address",
            "quoteToken.address",
            "priceUsd",
            "liquidity.usd (nullable)",
            "updatedAt / priceTimestamp / lastTradeTimestamp / timestamp (when present)",
        ],
        "not_observation_time": [
            "HTTP retrieval time",
            "pairCreatedAt (pool birth)",
            "discovery snapshot recorded_at",
        ],
        "cannot_verify": [
            "executable depth",
            "on-chain reserve lock",
            "paper fill price",
        ],
    },
    "geckoterminal": {
        "verifiable": [
            "network/pool address",
            "trade block_timestamp",
            "price_from_in_usd / price_to_in_usd for the mint",
            "from_token_address / to_token_address",
        ],
        "not_observation_time": [
            "HTTP retrieval time",
            "pool_created_at (pool birth, not liquidity stamp)",
        ],
        "cannot_verify": [
            "DexScreener pair lock by itself",
            "executable quote (this pilot never promotes gecko rows)",
        ],
    },
    "solana_rpc": {
        "used_in_stage9": False,
        "note": "RPC is disabled. Cooldown/budget machinery is not invoked.",
    },
    "discovery_snapshots": {
        "note": (
            "market_snapshots.recorded_at is ingest time and is not a provider market timestamp. "
            "Pilot evidence is stored separately so historical snapshots are not rewritten."
        ),
    },
}

PILOT_METADATA = MetaData()
freshness_pilot_observations = Table(
    "freshness_pilot_observations",
    PILOT_METADATA,
    Column("id", Integer, primary_key=True),
    Column("token_id", Integer, nullable=True),
    Column("mint_address", String(88), nullable=False),
    Column("provider", String(64), nullable=False),
    Column("chain", String(32), nullable=True),
    Column("tracked_pool", String(88), nullable=True),
    Column("observed_pool", String(88), nullable=True),
    Column("price_usd", Float, nullable=True),
    Column("liquidity_usd", Float, nullable=True),
    Column("provider_observed_at", DateTime, nullable=True),
    Column("retrieved_at", DateTime, nullable=False),
    Column("freshness_class", String(32), nullable=False),
    Column("validation_status", String(32), nullable=False),
    Column("missing_fields_json", Text, nullable=True),
    Column("reject_reason", String(128), nullable=True),
    Column("executable_quote", Integer, nullable=False, default=0),
    Column("http_status", Integer, nullable=True),
    Column("request_consumed", Integer, nullable=False, default=1),
    Column("details_json", Text, nullable=True),
    Column("recorded_at", DateTime, nullable=False),
)


class FreshnessPilotError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PilotHttpResult:
    ok: bool
    payload: Any = None
    http_status: int | None = None
    error: str | None = None
    retrieved_at: datetime | None = None


class PilotProvider(Protocol):
    def fetch_dexscreener(self, mint: str) -> PilotHttpResult: ...

    def fetch_geckoterminal(self, mint: str, pool: str | None) -> PilotHttpResult: ...


@dataclass
class ScriptedPilotProvider:
    """In-memory provider. Does not open sockets."""

    dex_by_mint: dict[str, PilotHttpResult] = field(default_factory=dict)
    gecko_by_mint: dict[str, PilotHttpResult] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)

    def fetch_dexscreener(self, mint: str) -> PilotHttpResult:
        self.calls.append(("dexscreener", mint))
        return self.dex_by_mint.get(
            mint,
            PilotHttpResult(ok=False, error="NO_SCRIPTED_DEX", http_status=None),
        )

    def fetch_geckoterminal(self, mint: str, pool: str | None) -> PilotHttpResult:
        self.calls.append(("geckoterminal", mint))
        return self.gecko_by_mint.get(
            mint,
            PilotHttpResult(ok=False, error="NO_SCRIPTED_GECKO", http_status=None),
        )


@dataclass
class PilotToken:
    token_id: int
    mint: str
    symbol: str | None
    chain: str
    tracked_pool: str | None
    latest_liquidity_usd: float | None
    snapshot_count: int
    selection_reason: str


@dataclass
class PilotObservation:
    mint: str
    provider: str
    chain: str | None
    tracked_pool: str | None
    observed_pool: str | None
    price_usd: float | None
    liquidity_usd: float | None
    provider_observed_at: datetime | None
    retrieved_at: datetime
    freshness_class: str
    validation_status: str
    missing_fields: list[str]
    reject_reason: str | None
    executable_quote: bool
    http_status: int | None
    request_consumed: int
    details: dict[str, Any]


@dataclass
class PilotBudget:
    max_tokens: int = PILOT_MAX_TOKENS
    max_attempts_per_token_per_provider: int = MAX_ATTEMPTS_PER_TOKEN_PER_PROVIDER
    max_http_requests: int = MAX_HTTP_REQUESTS
    max_retries: int = MAX_RETRIES
    consumed: int = 0
    skipped_over_budget: int = 0

    def consume(self) -> bool:
        if self.consumed >= self.max_http_requests:
            self.skipped_over_budget += 1
            return False
        if self.max_retries != 0:
            raise FreshnessPilotError("RETRY_POLICY", "Pilot retries must stay at zero.")
        self.consumed += 1
        return True


@dataclass
class PilotReport:
    tokens: list[PilotToken]
    observations: list[PilotObservation]
    budget: PilotBudget
    catalog_before: dict[str, Any]
    catalog_after: dict[str, Any]
    gato: dict[str, Any]
    wrote_production: bool
    network: bool
    scheduler: bool
    scan: bool
    paper_order: bool
    executable_quotes_promoted: int
    conflicting_mints: list[str]
    note: str


def refuse_live_network(allow_network: bool, approval: str | None = None) -> None:
    if not allow_network:
        return
    if approval != STAGE10_APPROVAL:
        raise FreshnessPilotError(
            "LIVE_NETWORK_DISABLED",
            "Live DexScreener/GeckoTerminal HTTP requires the Stage 10 approval phrase. "
            "Solana RPC remains forbidden.",
        )


def ensure_pilot_table(engine: Engine, database_url: str) -> None:
    if is_live_production_catalog(database_url):
        raise FreshnessPilotError(
            "LIVE_PRODUCTION_REFUSED",
            f"Refusing to create pilot tables on {project_live_catalog_path()}. Use an isolated copy.",
        )
    PILOT_METADATA.create_all(engine)


def catalog_fingerprint(session: Session) -> dict[str, Any]:
    tokens = int(session.scalar(select(func.count(Token.id))) or 0)
    snaps = int(session.scalar(select(func.count(MarketSnapshot.id))) or 0)
    orders = int(session.scalar(select(func.count(PaperOrder.id))) or 0)
    positions = int(session.scalar(select(func.count(PaperPosition.id))) or 0)
    gato = session.scalar(select(Token).where(Token.token_address == GATO_MINT))
    qty = session.scalar(select(PaperPosition.quantity).where(PaperPosition.mint_address == GATO_MINT))
    warning = None
    portfolio = session.scalar(select(PaperPortfolio).order_by(PaperPortfolio.id.asc()).limit(1))
    if gato is not None and portfolio is not None:
        warning = _entry_pair_fields(session, portfolio.id, GATO_MINT, gato).get("entry_pair_warning")
    return {
        "tokens": tokens,
        "snapshots": snaps,
        "paper_orders": orders,
        "paper_positions": positions,
        "gato_present": gato is not None,
        "gato_tracked_pool": (gato.pair_address if gato is not None else None),
        "gato_quantity": qty,
        "gato_entry_pair_warning": warning,
    }


def _latest_snap_map(session: Session) -> dict[int, Any]:
    ranked = (
        select(
            MarketSnapshot.token_id.label("token_id"),
            MarketSnapshot.liquidity_usd.label("liquidity_usd"),
            func.count(MarketSnapshot.id).over(partition_by=MarketSnapshot.token_id).label("snap_count"),
            func.row_number()
            .over(
                partition_by=MarketSnapshot.token_id,
                order_by=(MarketSnapshot.recorded_at.desc(), MarketSnapshot.id.desc()),
            )
            .label("rn"),
        ).subquery()
    )
    return {int(row.token_id): row for row in session.execute(select(ranked).where(ranked.c.rn == 1)).all()}


def select_pilot_tokens(
    session: Session,
    *,
    limit: int = PILOT_MAX_TOKENS,
    mints: list[str] | None = None,
) -> list[PilotToken]:
    """Pick up to five stored tokens. Never ranks by opportunity scores."""

    limit = min(max(int(limit), 1), PILOT_MAX_TOKENS)
    snap_rows = _latest_snap_map(session)
    if mints:
        explicit: list[PilotToken] = []
        for mint in mints[:limit]:
            token = session.scalar(select(Token).where(Token.token_address == mint))
            if token is None:
                continue
            snap = snap_rows.get(token.id)
            explicit.append(
                PilotToken(
                    token_id=token.id,
                    mint=token.token_address,
                    symbol=token.symbol,
                    chain=token.chain or "solana",
                    tracked_pool=(token.pair_address or None),
                    latest_liquidity_usd=None if snap is None else snap.liquidity_usd,
                    snapshot_count=0 if snap is None else int(snap.snap_count or 0),
                    selection_reason="explicit_mint",
                )
            )
        return explicit
    tokens = list(session.scalars(select(Token).order_by(Token.id.asc())).all())
    by_mint = {token.token_address: token for token in tokens}
    picked: list[Token] = []
    reasons: dict[int, str] = {}

    def _add(token: Token | None, reason: str) -> None:
        if token is None or any(item.id == token.id for item in picked):
            return
        if len(picked) >= limit:
            return
        picked.append(token)
        reasons[token.id] = reason

    _add(by_mint.get(GATO_MINT), "gato_tracked_pool_provenance")
    missing_liq = next(
        (
            token
            for token in tokens
            if token.token_address != GATO_MINT
            and snap_rows.get(token.id) is not None
            and snap_rows[token.id].liquidity_usd is None
        ),
        None,
    )
    _add(missing_liq, "latest_liquidity_null")
    with_liq = next(
        (
            token
            for token in tokens
            if token.token_address != GATO_MINT
            and snap_rows.get(token.id) is not None
            and snap_rows[token.id].liquidity_usd is not None
        ),
        None,
    )
    _add(with_liq, "latest_liquidity_present")
    no_pool = next(
        (
            token
            for token in tokens
            if not (token.pair_address or "").strip() and token.token_address != GATO_MINT
        ),
        None,
    )
    _add(no_pool, "missing_tracked_pool")
    has_pool = next(
        (
            token
            for token in tokens
            if (token.pair_address or "").strip() and token.token_address != GATO_MINT
        ),
        None,
    )
    _add(has_pool, "has_tracked_pool")
    for token in tokens:
        if len(picked) >= limit:
            break
        _add(token, "catalog_fill_by_id")

    out: list[PilotToken] = []
    for token in picked:
        snap = snap_rows.get(token.id)
        out.append(
            PilotToken(
                token_id=token.id,
                mint=token.token_address,
                symbol=token.symbol,
                chain=token.chain or "solana",
                tracked_pool=(token.pair_address or None),
                latest_liquidity_usd=None if snap is None else snap.liquidity_usd,
                snapshot_count=0 if snap is None else int(snap.snap_count or 0),
                selection_reason=reasons[token.id],
            )
        )
    return out


def classify_observation(
    *,
    settings: Settings,
    tracked_pool: str | None,
    observed_pool: str | None,
    mint_ok: bool,
    chain_ok: bool,
    price_usd: float | None,
    provider_observed_at: datetime | None,
    retrieved_at: datetime,
    http_error: str | None,
    identity_reject: str | None = None,
) -> tuple[str, str, str | None, list[str]]:
    missing: list[str] = []
    if http_error:
        return INSUFFICIENT_DATA, STATUS_REJECTED, http_error, ["provider_payload"]
    if identity_reject:
        return INSUFFICIENT_DATA, STATUS_REJECTED, identity_reject, ["identity"]
    if not chain_ok:
        return INSUFFICIENT_DATA, STATUS_REJECTED, "WRONG_CHAIN", ["chain"]
    if not mint_ok:
        return INSUFFICIENT_DATA, STATUS_REJECTED, "WRONG_MINT", ["mint"]
    tracked = (tracked_pool or "").strip() or None
    observed = (observed_pool or "").strip() or None
    if not tracked:
        missing.append("tracked_pool")
        return INSUFFICIENT_DATA, STATUS_REJECTED, "MISSING_TRACKED_PAIR", missing
    if not observed:
        missing.append("observed_pool")
        return INSUFFICIENT_DATA, STATUS_REJECTED, "MISSING_POOL", missing
    if observed != tracked:
        return POOL_MISMATCH, STATUS_REJECTED, "POOL_MISMATCH", missing
    if price_usd is None:
        missing.append("price_usd")
        return INSUFFICIENT_DATA, STATUS_REJECTED, "MISSING_PRICE", missing
    if provider_observed_at is None:
        missing.append("provider_observed_at")
        return TIMESTAMP_UNPROVEN, STATUS_REJECTED, "RETRIEVAL_UNPROVEN", missing
    observed_at = as_utc(provider_observed_at)
    retrieved = as_utc(retrieved_at) or utc_now()
    if observed_at is None:
        missing.append("provider_observed_at")
        return TIMESTAMP_UNPROVEN, STATUS_REJECTED, "RETRIEVAL_UNPROVEN", missing
    age = (retrieved - observed_at).total_seconds()
    max_age = float(settings.paper_max_quote_age_seconds)
    if age < 0:
        return INSUFFICIENT_DATA, STATUS_REJECTED, "FUTURE_PROVIDER_TIMESTAMP", missing
    if age > max_age:
        return STALE, STATUS_REJECTED, "STALE_PROVIDER_TIMESTAMP", missing
    return FRESH, STATUS_ACCEPTED, None, missing


def _addr(token_obj: Any) -> str | None:
    if not isinstance(token_obj, dict):
        return None
    value = str(token_obj.get("address") or "").strip()
    return value or None


def _dex_identity(pair: dict[str, Any], mint: str) -> tuple[bool, str | None, str | None, str | None]:
    base = _addr(pair.get("baseToken"))
    quote = _addr(pair.get("quoteToken"))
    if not base or not quote:
        return False, "MISSING_IDENTITY_FIELDS", base, quote
    if base == mint and quote == mint:
        return False, "AMBIGUOUS_BASE_QUOTE", base, quote
    if base != mint and quote != mint:
        return False, "WRONG_MINT", base, quote
    return True, None, base, quote


def present_timestamp_fields(payload: Any, candidates: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    if not isinstance(payload, dict):
        return found
    for key in candidates:
        if key in payload and payload.get(key) not in (None, ""):
            found.append(key)
    attrs = payload.get("attributes") if isinstance(payload.get("attributes"), dict) else None
    if attrs:
        for key in candidates:
            if key in attrs and attrs.get(key) not in (None, "") and key not in found:
                found.append(key)
    return found


def lock_dex_pair(payload: Any, tracked_pool: str | None) -> dict[str, Any] | None:
    items: list[dict[str, Any]]
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, dict)]
    elif isinstance(payload, dict):
        if isinstance(payload.get("pairs"), list):
            items = [item for item in payload["pairs"] if isinstance(item, dict)]
        else:
            items = [payload]
    else:
        return None
    wanted = (tracked_pool or "").strip()
    if not wanted:
        return None
    for item in items:
        if str(item.get("pairAddress") or "").strip() == wanted:
            return item
    return items[0] if items else None


def observation_age_seconds(provider_at: datetime | None, retrieved_at: datetime) -> float | None:
    stamp = as_utc(provider_at)
    retrieved = as_utc(retrieved_at)
    if stamp is None or retrieved is None:
        return None
    return round((retrieved - stamp).total_seconds(), 6)


def _obs(
    provider: str,
    mint: str,
    tracked: str | None,
    observed: str | None,
    chain: str | None,
    price: float | None,
    liquidity: float | None,
    provider_at: datetime | None,
    retrieved_at: datetime,
    freshness: str,
    status: str,
    missing: list[str],
    reason: str | None,
    http_status: int | None,
    details: dict[str, Any],
) -> PilotObservation:
    return PilotObservation(
        mint=mint,
        provider=provider,
        chain=chain,
        tracked_pool=tracked,
        observed_pool=observed,
        price_usd=price,
        liquidity_usd=liquidity,
        provider_observed_at=as_utc(provider_at) if provider_at else None,
        retrieved_at=as_utc(retrieved_at) or utc_now(),
        freshness_class=freshness,
        validation_status=status,
        missing_fields=missing,
        reject_reason=reason,
        executable_quote=False,
        http_status=http_status,
        request_consumed=1,
        details=details,
    )


def _parse_dex(
    pair: dict[str, Any] | None,
    mint: str,
    tracked: str | None,
    retrieved_at: datetime,
    settings: Settings,
) -> PilotObservation:
    missing: list[str] = []
    if not isinstance(pair, dict):
        klass, status, reason, missing = classify_observation(
            settings=settings,
            tracked_pool=tracked,
            observed_pool=None,
            mint_ok=False,
            chain_ok=False,
            price_usd=None,
            provider_observed_at=None,
            retrieved_at=retrieved_at,
            http_error="EMPTY_DEX_PAYLOAD",
        )
        return _obs(
            "dexscreener", mint, tracked, None, None, None, None, None, retrieved_at, klass, status, missing, reason, None, {}
        )
    chain = str(pair.get("chainId") or "").lower()
    observed_pool = str(pair.get("pairAddress") or "").strip() or None
    price = to_float(pair.get("priceUsd"))
    identity_ok, identity_reject, base_mint, quote_mint = _dex_identity(pair, mint)
    if price is None and (pair.get("priceNative") not in (None, "") or pair.get("priceNativeUsd") not in (None, "")):
        identity_reject = identity_reject or "UNSUPPORTED_PRICE_DENOMINATION"
        identity_ok = False
    liq_obj = pair.get("liquidity")
    liquidity = to_float(liq_obj.get("usd")) if isinstance(liq_obj, dict) else None
    if liquidity is None:
        missing.append("liquidity.usd")
    ts_present = present_timestamp_fields(pair, DEX_TIMESTAMP_CANDIDATES)
    not_obs = present_timestamp_fields(pair, NOT_OBSERVATION_TIME_FIELDS)
    provider_at, raw_ts = extract_provider_timestamp(pair)
    if provider_at is None:
        missing.append("provider_timestamp")
    klass, status, reason, more = classify_observation(
        settings=settings,
        tracked_pool=tracked,
        observed_pool=observed_pool,
        mint_ok=identity_ok,
        chain_ok=chain == "solana",
        price_usd=price,
        provider_observed_at=provider_at,
        retrieved_at=retrieved_at,
        http_error=None,
        identity_reject=identity_reject,
    )
    missing = list(dict.fromkeys([*missing, *more]))
    details = {
        "timestamp_fields_present": ts_present,
        "timestamp_field_used": next((key for key in DEX_TIMESTAMP_CANDIDATES if key in ts_present), None),
        "non_observation_time_fields_present": not_obs,
        "provider_timestamp_raw": raw_ts,
        "observation_age_seconds": observation_age_seconds(provider_at, retrieved_at),
        "pairCreatedAt_not_used_as_observation_time": True,
        "retrieval_time_not_observation_time": True,
        "missing_liquidity_is_null": liquidity is None,
        "base_mint": base_mint,
        "quote_mint": quote_mint,
        "price_usd_present": pair.get("priceUsd") not in (None, ""),
        "parser_candidate_keys": list(PROVIDER_TS_KEYS),
    }
    return _obs(
        "dexscreener",
        mint,
        tracked,
        observed_pool,
        "solana" if chain == "solana" else chain or None,
        price,
        liquidity,
        provider_at,
        retrieved_at,
        klass,
        status,
        missing,
        reason,
        None,
        details,
    )


def _parse_gecko(
    payload: Any,
    mint: str,
    tracked: str | None,
    retrieved_at: datetime,
    settings: Settings,
) -> PilotObservation:
    if not tracked:
        klass, status, reason, missing = classify_observation(
            settings=settings,
            tracked_pool=None,
            observed_pool=None,
            mint_ok=True,
            chain_ok=True,
            price_usd=None,
            provider_observed_at=None,
            retrieved_at=retrieved_at,
            http_error=None,
        )
        return _obs("geckoterminal", mint, None, None, "solana", None, None, None, retrieved_at, klass, status, missing, reason, None, {})
    try:
        trade = inspect_latest_pool_trade(
            payload,
            pool_address=tracked,
            token_mint=mint,
            settings=settings,
            now=retrieved_at,
            retrieved_at=retrieved_at,
        )
    except TradeInspectError as exc:
        reason = exc.reason
        freshness = INSUFFICIENT_DATA
        if reason == "WRONG_POOL":
            freshness = POOL_MISMATCH
        elif reason == "MISSING_TIMESTAMP":
            freshness = TIMESTAMP_UNPROVEN
        elif reason == "STALE_TRADE":
            freshness = STALE
        first = payload.get("data", payload) if isinstance(payload, dict) else payload
        first_item = first[0] if isinstance(first, list) and first else first
        return _obs(
            "geckoterminal",
            mint,
            tracked,
            tracked,
            "solana",
            None,
            None,
            None,
            retrieved_at,
            freshness,
            STATUS_REJECTED,
            ["geckoterminal_trade"],
            reason,
            None,
            {
                "inspect_error": exc.message,
                "executable_quote": False,
                "timestamp_fields_present": present_timestamp_fields(first_item, GECKO_TIMESTAMP_CANDIDATES)
                if isinstance(first_item, dict)
                else [],
                "retrieval_time_not_observation_time": True,
            },
        )
    price = float(trade.price_usd)
    klass, status, reason, missing = classify_observation(
        settings=settings,
        tracked_pool=tracked,
        observed_pool=trade.pool_address,
        mint_ok=True,
        chain_ok=True,
        price_usd=price,
        provider_observed_at=trade.block_timestamp,
        retrieved_at=retrieved_at,
        http_error=None,
    )
    missing.append("liquidity_usd")
    return _obs(
        "geckoterminal",
        mint,
        tracked,
        trade.pool_address,
        "solana",
        price,
        None,
        trade.block_timestamp,
        retrieved_at,
        klass,
        status,
        list(dict.fromkeys(missing)),
        reason,
        None,
        {
            "trade_id": trade.trade_id,
            "tx_hash": trade.tx_hash,
            "liquidity_null": True,
            "pool_created_at_not_used": True,
            "retrieval_time_not_observation_time": True,
            "inspect_executable_quote": trade.executable_quote,
            "timestamp_fields_present": ["block_timestamp"] if trade.block_timestamp is not None else [],
            "timestamp_field_used": "block_timestamp" if trade.block_timestamp is not None else None,
            "observation_age_seconds": observation_age_seconds(trade.block_timestamp, retrieved_at),
        },
    )


def _http_failure(
    provider: str,
    mint: str,
    tracked: str | None,
    result: PilotHttpResult,
    retrieved_at: datetime,
    settings: Settings,
) -> PilotObservation:
    error = result.error or "PROVIDER_UNAVAILABLE"
    if result.http_status == 429:
        error = "HTTP_429"
    elif result.http_status == 408 or "TIMEOUT" in (result.error or "").upper():
        error = "HTTP_TIMEOUT"
    klass, status, reason, missing = classify_observation(
        settings=settings,
        tracked_pool=tracked,
        observed_pool=None,
        mint_ok=True,
        chain_ok=True,
        price_usd=None,
        provider_observed_at=None,
        retrieved_at=retrieved_at,
        http_error=error,
    )
    return _obs(
        provider,
        mint,
        tracked,
        None,
        "solana",
        None,
        None,
        None,
        retrieved_at,
        klass,
        status,
        missing,
        reason,
        result.http_status,
        {"error": result.error, "retries": 0},
    )


def _persist_observation(session: Session, token_id: int, row: PilotObservation) -> None:
    session.execute(
        freshness_pilot_observations.insert().values(
            token_id=token_id,
            mint_address=row.mint,
            provider=row.provider,
            chain=row.chain,
            tracked_pool=row.tracked_pool,
            observed_pool=row.observed_pool,
            price_usd=row.price_usd,
            liquidity_usd=row.liquidity_usd,
            provider_observed_at=row.provider_observed_at.replace(tzinfo=None) if row.provider_observed_at else None,
            retrieved_at=row.retrieved_at.replace(tzinfo=None),
            freshness_class=row.freshness_class,
            validation_status=row.validation_status,
            missing_fields_json=json.dumps(row.missing_fields),
            reject_reason=row.reject_reason,
            executable_quote=0,
            http_status=row.http_status,
            request_consumed=row.request_consumed,
            details_json=json.dumps(row.details),
            recorded_at=utc_now().replace(tzinfo=None),
        )
    )


def _conflicts(rows: list[PilotObservation], settings: Settings) -> list[str]:
    by_mint: dict[str, list[PilotObservation]] = {}
    for row in rows:
        if row.validation_status == STATUS_ACCEPTED and row.price_usd and row.price_usd > 0:
            by_mint.setdefault(row.mint, []).append(row)
    flagged: list[str] = []
    limit = float(settings.paper_quote_max_move_multiple)
    for mint, items in by_mint.items():
        if len(items) < 2:
            continue
        prices = [item.price_usd or 0.0 for item in items]
        hi, lo = max(prices), min(prices)
        if lo <= 0:
            continue
        if hi / lo > limit:
            flagged.append(mint)
            for item in items:
                item.details["provider_price_conflict"] = True
                item.details["conflict_ratio"] = hi / lo
                item.executable_quote = False
    return flagged


def run_freshness_pilot(
    session: Session,
    engine: Engine,
    database_url: str,
    settings: Settings | None = None,
    *,
    provider: PilotProvider,
    allow_network: bool = False,
    live_approval: str | None = None,
    persist: bool = True,
    token_limit: int = PILOT_MAX_TOKENS,
    mints: list[str] | None = None,
    now: datetime | None = None,
) -> PilotReport:
    refuse_live_network(allow_network, live_approval)
    if is_live_production_catalog(database_url):
        raise FreshnessPilotError(
            "LIVE_PRODUCTION_REFUSED",
            f"Pilot writes are forbidden on {project_live_catalog_path()}.",
        )
    settings = settings or get_settings()
    if float(settings.paper_max_quote_age_seconds) < 60.0:
        raise FreshnessPilotError("THRESHOLD_GUARD", "paper_max_quote_age_seconds must not be weakened below 60.")
    ensure_pilot_table(engine, database_url)
    before = catalog_fingerprint(session)
    tokens = select_pilot_tokens(session, limit=token_limit, mints=mints)
    budget = PilotBudget()
    observations: list[PilotObservation] = []
    clock = as_utc(now) or utc_now()

    for token in tokens:
        for provider_name in PROVIDERS:
            if not budget.consume():
                continue
            if provider_name == "dexscreener":
                result = provider.fetch_dexscreener(token.mint)
            else:
                result = provider.fetch_geckoterminal(token.mint, token.tracked_pool)
            retrieved_at = as_utc(result.retrieved_at) or clock
            if not result.ok:
                observations.append(
                    _http_failure(provider_name, token.mint, token.tracked_pool, result, retrieved_at, settings)
                )
                continue
            if provider_name == "dexscreener":
                pair = lock_dex_pair(result.payload, token.tracked_pool)
                row = _parse_dex(pair, token.mint, token.tracked_pool, retrieved_at, settings)
            else:
                row = _parse_gecko(result.payload, token.mint, token.tracked_pool, retrieved_at, settings)
            row.http_status = result.http_status
            observations.append(row)

    conflicts = _conflicts(observations, settings)
    if persist:
        by_mint = {item.mint: item for item in tokens}
        for row in observations:
            _persist_observation(session, by_mint[row.mint].token_id, row)
        session.commit()

    after = catalog_fingerprint(session)
    gato = {
        "mint": GATO_MINT,
        "quantity_before": before["gato_quantity"],
        "quantity_after": after["gato_quantity"],
        "warning_before": before["gato_entry_pair_warning"],
        "warning_after": after["gato_entry_pair_warning"],
        "tracked_pool": before["gato_tracked_pool"],
        "provenance_code": ENTRY_PAIR_WARNING,
    }
    return PilotReport(
        tokens=tokens,
        observations=observations,
        budget=budget,
        catalog_before=before,
        catalog_after=after,
        gato=gato,
        wrote_production=False,
        network=bool(allow_network),
        scheduler=False,
        scan=False,
        paper_order=False,
        executable_quotes_promoted=sum(1 for row in observations if row.executable_quote),
        conflicting_mints=conflicts,
        note=(
            "Isolated freshness pilot. Missing liquidity stays NULL. "
            "FRESH uses the 60-second provider-timestamp window and is not an executable paper quote. "
            "Discovery snapshot timestamps are not used as proof of execution price."
        ),
    )


def live_pilot_proposal() -> dict[str, Any]:
    return {
        "requires_separate_approval": True,
        "max_tokens": PILOT_MAX_TOKENS,
        "providers": list(PROVIDERS),
        "max_http_requests": MAX_HTTP_REQUESTS,
        "max_retries": MAX_RETRIES,
        "rpc": False,
        "writes": "isolated catalog copy only",
        "indexes": "do not apply Stage 7 indexes to production",
        "executable_quotes": False,
        "scheduler": False,
        "trading": False,
        "approval_phrase": STAGE10_APPROVAL,
        "solana_rpc": False,
    }


if __name__ == "__main__":
    refuse_live_network(True)
