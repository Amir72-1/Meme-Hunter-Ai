"""Read-only GeckoTerminal pool-trade inspection. PAPER_ONLY. Not an executable quote source."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.services.solana_pda import is_valid_pubkey
from app.timeutil import as_utc, utc_now

GECKOTERMINAL_BASE = "https://api.geckoterminal.com/api/v2"
NETWORK_SOLANA = "solana"
SOURCE = "geckoterminal_pool_trades"
NOTE = (
    "GeckoTerminal pool trades are inspected for timestamp provenance only. "
    "They are not promoted to executable paper quotes. HTTP retrieval time is not "
    "a market observation time. pairCreatedAt is not used."
)


class TradeInspectError(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass
class PoolTradeObservation:
    network: str
    pool_address: str
    trade_id: str | None
    tx_hash: str | None
    block_number: int | None
    block_timestamp: datetime
    kind: str | None
    token_mint: str
    price_usd: Decimal
    from_token_address: str | None
    to_token_address: str | None
    is_anomalous: bool | None
    age_seconds: float
    retrieved_at: datetime
    source: str = SOURCE
    executable_quote: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class PoolTradeProbe:
    indexed: bool
    http_status: int | None
    trade_count: int
    observation: PoolTradeObservation | None
    reject_reason: str | None
    detail: str
    suitable_for_quote_development: bool
    retrieved_at: datetime
    endpoint: str


def trades_path(network: str, pool_address: str) -> str:
    return f"/networks/{network}/pools/{pool_address}/trades"


def pool_path(network: str, pool_address: str) -> str:
    return f"/networks/{network}/pools/{pool_address}"


def parse_block_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return as_utc(value)
    if isinstance(value, (int, float)):
        number = float(value)
        seconds = number / 1000.0 if number > 10_000_000_000 else number
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                return parse_block_timestamp(float(text))
            except (TypeError, ValueError):
                return None
        return as_utc(parsed)
    return None


def _as_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite() or amount <= 0:
        return None
    return amount


def _norm_addr(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _pool_from_item(item: dict[str, Any]) -> str | None:
    relationships = item.get("relationships")
    if not isinstance(relationships, dict):
        return None
    pool = relationships.get("pool")
    if not isinstance(pool, dict):
        return None
    data = pool.get("data")
    if not isinstance(data, dict):
        return None
    ident = data.get("id")
    if not isinstance(ident, str) or not ident.strip():
        return None
    if "_" in ident:
        return ident.split("_", 1)[1]
    return ident.strip()


def select_token_usd_price(
    attributes: dict[str, Any],
    token_mint: str,
) -> tuple[Decimal, str]:
    mint = token_mint.strip()
    from_addr = _norm_addr(attributes.get("from_token_address"))
    to_addr = _norm_addr(attributes.get("to_token_address"))
    kind = str(attributes.get("kind") or "").strip().lower() or None
    price_from = _as_decimal(attributes.get("price_from_in_usd"))
    price_to = _as_decimal(attributes.get("price_to_in_usd"))
    from_is = from_addr == mint
    to_is = to_addr == mint
    if from_is and to_is:
        raise TradeInspectError(
            "AMBIGUOUS_TOKEN_PRICE",
            "Trade lists the requested mint on both sides. USD price mapping is ambiguous.",
        )
    if not from_is and not to_is:
        raise TradeInspectError(
            "WRONG_TOKEN",
            "Trade does not involve the requested mint. Price is not used.",
        )
    if kind == "buy" and not to_is:
        raise TradeInspectError(
            "AMBIGUOUS_DIRECTION",
            "Trade kind is buy but the requested mint is not the to-token.",
        )
    if kind == "sell" and not from_is:
        raise TradeInspectError(
            "AMBIGUOUS_DIRECTION",
            "Trade kind is sell but the requested mint is not the from-token.",
        )
    if to_is:
        if price_to is None:
            raise TradeInspectError(
                "MISSING_PRICE",
                "Requested mint is the to-token but price_to_in_usd is missing or invalid.",
            )
        return price_to, "price_to_in_usd"
    if price_from is None:
        raise TradeInspectError(
            "MISSING_PRICE",
            "Requested mint is the from-token but price_from_in_usd is missing or invalid.",
        )
    return price_from, "price_from_in_usd"


def _trade_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        return [data]
    return []


def inspect_latest_pool_trade(
    payload: Any,
    *,
    pool_address: str,
    token_mint: str,
    settings: Settings | None = None,
    now: datetime | None = None,
    retrieved_at: datetime | None = None,
) -> PoolTradeObservation:
    """Parse the newest trade. Does not create an executable paper quote."""

    settings = settings or get_settings()
    now = as_utc(now or utc_now())
    retrieved_at = as_utc(retrieved_at) or now
    pool = pool_address.strip()
    mint = token_mint.strip()
    if not is_valid_pubkey(pool):
        raise TradeInspectError("INVALID_POOL", "pool_address must be a valid Solana public key.")
    if not is_valid_pubkey(mint):
        raise TradeInspectError("INVALID_MINT", "token_mint must be a valid Solana public key.")
    items = _trade_items(payload)
    if not items:
        raise TradeInspectError("NO_TRADES", "GeckoTerminal returned no trades for this pool.")
    item = items[0]
    reported_pool = _pool_from_item(item)
    if reported_pool and reported_pool != pool:
        raise TradeInspectError(
            "WRONG_POOL",
            f"Trade belongs to pool {reported_pool}, not the requested pool {pool}.",
        )
    attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
    if not isinstance(attributes, dict):
        raise TradeInspectError("INVALID_TRADE", "Trade payload has no attributes.")
    if attributes.get("is_anomalous") is True:
        raise TradeInspectError("ANOMALOUS_TRADE", "Trade is flagged anomalous and is not used.")
    stamp = parse_block_timestamp(attributes.get("block_timestamp"))
    if stamp is None:
        raise TradeInspectError(
            "MISSING_TIMESTAMP",
            "Trade has no usable blockchain block_timestamp. Retrieval time is not substituted.",
        )
    age = (now - stamp).total_seconds()
    if age < 0:
        raise TradeInspectError(
            "FUTURE_TIMESTAMP",
            "Trade block_timestamp is after the evaluation clock. Freshness fails closed.",
        )
    window = float(settings.paper_max_quote_age_seconds)
    if age > window:
        raise TradeInspectError(
            "STALE_TRADE",
            f"Trade is {age:.1f}s old, older than the {window:.1f}s paper quote window.",
        )
    price, field = select_token_usd_price(attributes, mint)
    kind = str(attributes.get("kind") or "").strip().lower() or None
    block_number = attributes.get("block_number")
    try:
        block_int = int(block_number) if block_number is not None else None
    except (TypeError, ValueError):
        block_int = None
    trade_id = item.get("id") if isinstance(item.get("id"), str) else None
    tx_hash = _norm_addr(attributes.get("tx_hash"))
    return PoolTradeObservation(
        network=NETWORK_SOLANA,
        pool_address=pool,
        trade_id=trade_id,
        tx_hash=tx_hash,
        block_number=block_int,
        block_timestamp=stamp,
        kind=kind,
        token_mint=mint,
        price_usd=price,
        from_token_address=_norm_addr(attributes.get("from_token_address")),
        to_token_address=_norm_addr(attributes.get("to_token_address")),
        is_anomalous=bool(attributes.get("is_anomalous")) if attributes.get("is_anomalous") is not None else None,
        age_seconds=round(age, 4),
        retrieved_at=retrieved_at,
        notes=[
            NOTE,
            f"USD price taken from {field}. executable_quote remains false.",
        ],
    )


class GeckoTerminalClient:
    def __init__(
        self,
        *,
        timeout_seconds: float = 10.0,
        transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
        base_url: str = GECKOTERMINAL_BASE,
    ) -> None:
        self._timeout = timeout_seconds
        self._transport = transport
        self._base_url = base_url.rstrip("/")
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> GeckoTerminalClient:
        kwargs: dict[str, Any] = {
            "base_url": self._base_url,
            "timeout": httpx.Timeout(self._timeout, connect=5.0),
            "headers": {
                "Accept": "application/json",
                "User-Agent": "MEME-HUNTER-AI/0.1 (paper-trading research)",
            },
            "follow_redirects": True,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        self._client = httpx.AsyncClient(**kwargs)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get_json(self, path: str) -> tuple[int, Any]:
        if self._client is None:
            raise TradeInspectError("CLIENT", "GeckoTerminal client is not started.")
        response = await self._client.get(path)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        return response.status_code, payload

    async def get_pool_trades(self, network: str, pool_address: str) -> tuple[int, Any]:
        return await self._get_json(trades_path(network, pool_address))

    async def get_pool(self, network: str, pool_address: str) -> tuple[int, Any]:
        return await self._get_json(pool_path(network, pool_address))


async def probe_pool_trades(
    *,
    pool_address: str,
    token_mint: str,
    network: str = NETWORK_SOLANA,
    settings: Settings | None = None,
    client: GeckoTerminalClient | None = None,
    now: datetime | None = None,
) -> PoolTradeProbe:
    """One-shot read-only inspection. Does not persist quotes or place orders."""

    settings = settings or get_settings()
    retrieved = utc_now()
    endpoint = f"{GECKOTERMINAL_BASE}{trades_path(network, pool_address)}"
    owns = client is None
    active = client
    try:
        if owns:
            active = GeckoTerminalClient(timeout_seconds=float(settings.dexscreener_timeout_seconds))
            await active.__aenter__()
        assert active is not None
        status, payload = await active.get_pool_trades(network, pool_address)
    except httpx.HTTPError as exc:
        if owns and active is not None:
            await active.__aexit__(None, None, None)
        return PoolTradeProbe(
            indexed=False,
            http_status=None,
            trade_count=0,
            observation=None,
            reject_reason="PROVIDER_UNAVAILABLE",
            detail=str(exc),
            suitable_for_quote_development=False,
            retrieved_at=retrieved,
            endpoint=endpoint,
        )
    if owns and active is not None:
        await active.__aexit__(None, None, None)

    items = _trade_items(payload)
    if status == 404:
        return PoolTradeProbe(
            indexed=False,
            http_status=status,
            trade_count=0,
            observation=None,
            reject_reason="POOL_NOT_INDEXED",
            detail="GeckoTerminal returned 404. Pool is not treated as indexed.",
            suitable_for_quote_development=False,
            retrieved_at=retrieved,
            endpoint=endpoint,
        )
    if status != 200:
        return PoolTradeProbe(
            indexed=False,
            http_status=status,
            trade_count=len(items),
            observation=None,
            reject_reason="PROVIDER_UNAVAILABLE",
            detail=f"GeckoTerminal HTTP {status}.",
            suitable_for_quote_development=False,
            retrieved_at=retrieved,
            endpoint=endpoint,
        )
    try:
        observation = inspect_latest_pool_trade(
            payload,
            pool_address=pool_address,
            token_mint=token_mint,
            settings=settings,
            now=now or retrieved,
            retrieved_at=retrieved,
        )
    except TradeInspectError as exc:
        return PoolTradeProbe(
            indexed=True,
            http_status=status,
            trade_count=len(items),
            observation=None,
            reject_reason=exc.reason,
            detail=exc.message,
            suitable_for_quote_development=False,
            retrieved_at=retrieved,
            endpoint=endpoint,
        )
    return PoolTradeProbe(
        indexed=True,
        http_status=status,
        trade_count=len(items),
        observation=observation,
        reject_reason=None,
        detail=NOTE,
        suitable_for_quote_development=True,
        retrieved_at=retrieved,
        endpoint=endpoint,
    )
