"""Stage 12: one DexScreener pair-by-address GET. No persistence, RPC, or trading."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import PaperMarketQuote, PaperOrder, PaperPosition, Token
from app.services.dexscreener_pair_adapter import (
    inspect_pair_by_address,
    lock_exact_pair,
)
from app.services.freshness_pilot import (
    DEX_TIMESTAMP_CANDIDATES,
    GATO_MINT,
    NOT_OBSERVATION_TIME_FIELDS,
    present_timestamp_fields,
)
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.timeutil import as_utc, utc_now

STAGE12_APPROVAL = "CONFIRM_STAGE12_LIVE_PAIR_VERIFICATION"
STAGE12_POOL = "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m"
STAGE12_MINT = GATO_MINT
STAGE12_URL = f"https://api.dexscreener.com/pairs/v1/solana/{STAGE12_POOL}"
STAGE12_HOST = "api.dexscreener.com"
MAX_HTTP_REQUESTS = 1
MAX_RETRIES = 0
USER_AGENT = "MEME-HUNTER-AI/0.1 (paper-trading research; stage12-pair-probe)"


class Stage12Error(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class OneShotDexGet:
    """Synchronous Dex GET. Zero retries. No redirects. Budget of one."""

    timeout_seconds: float = 10.0
    connect_timeout_seconds: float = 5.0
    transport: httpx.BaseTransport | None = None
    calls: list[str] = field(default_factory=list)
    attempts: int = 0
    _client: httpx.Client | None = None

    def __enter__(self) -> OneShotDexGet:
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(self.timeout_seconds, connect=self.connect_timeout_seconds),
            "follow_redirects": False,
            "headers": {"Accept": "application/json", "User-Agent": USER_AGENT},
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        self._client = httpx.Client(**kwargs)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def get_once(self, url: str) -> dict[str, Any]:
        if self.attempts >= MAX_HTTP_REQUESTS:
            raise Stage12Error("HTTP_BUDGET", "Stage 12 allows at most one HTTP attempt.")
        host = (urlparse(url).hostname or "").lower()
        if host != STAGE12_HOST:
            raise Stage12Error("HOST_NOT_ALLOWED", f"Refusing HTTP to host {host!r}.")
        if url != STAGE12_URL:
            raise Stage12Error("URL_NOT_ALLOWED", "Stage 12 may request only the GATO tracked-pool pair URL.")
        if self._client is None:
            raise Stage12Error("CLIENT", "HTTP client is not started.")
        self.attempts += 1
        self.calls.append(url)
        retrieved = utc_now()
        try:
            response = self._client.get(url)
        except httpx.TimeoutException:
            return {
                "ok": False,
                "error": "TIMEOUT",
                "http_status": 408,
                "payload": None,
                "retrieved_at": retrieved,
            }
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "http_status": None,
                "payload": None,
                "retrieved_at": retrieved,
            }
        if response.status_code in {301, 302, 303, 307, 308}:
            return {
                "ok": False,
                "error": "REDIRECT_REFUSED",
                "http_status": response.status_code,
                "payload": None,
                "retrieved_at": retrieved,
            }
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code != 200:
            return {
                "ok": False,
                "error": f"HTTP_{response.status_code}",
                "http_status": response.status_code,
                "payload": payload,
                "retrieved_at": retrieved,
            }
        return {
            "ok": True,
            "error": None,
            "http_status": 200,
            "payload": payload,
            "retrieved_at": retrieved,
        }


def safety_preflight(settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    failures: list[str] = []
    if settings.paper_auto_entry_enabled:
        failures.append("paper_auto_entry_enabled")
    if settings.paper_auto_exit_enabled:
        failures.append("paper_auto_exit_enabled")
    if settings.paper_auto_trading:
        failures.append("paper_auto_trading")
    if float(settings.paper_max_quote_age_seconds) != 60.0:
        failures.append("paper_max_quote_age_seconds_changed")
    return {
        "ok": not failures,
        "failures": failures,
        "auto_entry": settings.paper_auto_entry_enabled,
        "auto_exit": settings.paper_auto_exit_enabled,
        "auto_trading": settings.paper_auto_trading,
        "auto_discovery_enabled_setting": settings.auto_discovery_enabled,
        "quote_age_seconds": settings.paper_max_quote_age_seconds,
        "scheduler_started_this_process": False,
        "fastapi_lifespan_started": False,
        "wallet_operations": False,
        "solana_rpc": False,
        "production_writes": False,
        "env_modified": False,
        "note": (
            "This process does not import app.main, start uvicorn, or start discovery/"
            "paper schedulers. The live catalog is not opened for writes."
        ),
    }


def _payload_shape(payload: Any) -> dict[str, Any]:
    if payload is None:
        return {"type": "null"}
    if isinstance(payload, list):
        return {
            "type": "list",
            "length": len(payload),
            "item0_keys": sorted(payload[0].keys()) if payload and isinstance(payload[0], dict) else [],
        }
    if isinstance(payload, dict):
        keys = sorted(payload.keys())
        nested = None
        if isinstance(payload.get("pairs"), list) and payload["pairs"] and isinstance(payload["pairs"][0], dict):
            nested = sorted(payload["pairs"][0].keys())
        elif isinstance(payload.get("pair"), dict):
            nested = sorted(payload["pair"].keys())
        return {"type": "object", "keys": keys, "pair_keys": nested}
    return {"type": type(payload).__name__}


def describe_pair_fields(payload: Any, tracked_pool: str) -> dict[str, Any]:
    pair = lock_exact_pair(payload, tracked_pool)
    if pair is None:
        items = payload if isinstance(payload, list) else []
        first = items[0] if items and isinstance(items[0], dict) else payload if isinstance(payload, dict) else None
        return {
            "pair_document_found": False,
            "top_level_keys": sorted(first.keys()) if isinstance(first, dict) else [],
            "timestamp_candidates_present": present_timestamp_fields(first, DEX_TIMESTAMP_CANDIDATES)
            if isinstance(first, dict)
            else [],
            "non_observation_time_fields_present": present_timestamp_fields(first, NOT_OBSERVATION_TIME_FIELDS)
            if isinstance(first, dict)
            else [],
        }
    base = pair.get("baseToken") if isinstance(pair.get("baseToken"), dict) else {}
    quote = pair.get("quoteToken") if isinstance(pair.get("quoteToken"), dict) else {}
    liq = pair.get("liquidity") if isinstance(pair.get("liquidity"), dict) else {}
    candidate_presence = {key: key in pair and pair.get(key) not in (None, "") for key in DEX_TIMESTAMP_CANDIDATES}
    return {
        "pair_document_found": True,
        "top_level_keys": sorted(pair.keys()),
        "chainId": pair.get("chainId"),
        "pairAddress": pair.get("pairAddress"),
        "dexId": pair.get("dexId"),
        "baseToken.address": base.get("address"),
        "quoteToken.address": quote.get("address"),
        "priceUsd_present": pair.get("priceUsd") not in (None, ""),
        "priceUsd": pair.get("priceUsd"),
        "liquidity.usd_present": liq.get("usd") not in (None, "") if liq else False,
        "liquidity.usd": liq.get("usd") if liq else None,
        "timestamp_candidates_present": present_timestamp_fields(pair, DEX_TIMESTAMP_CANDIDATES),
        "timestamp_candidate_presence": candidate_presence,
        "non_observation_time_fields_present": present_timestamp_fields(pair, NOT_OBSERVATION_TIME_FIELDS),
        "pairCreatedAt_not_used": True,
    }


def _observation_report(obs: Any) -> dict[str, Any]:
    payload = asdict(obs)
    retrieved = payload.get("retrieved_at")
    observed = payload.get("provider_observed_at")
    payload["retrieved_at"] = retrieved.isoformat() if retrieved is not None else None
    payload["provider_observed_at"] = observed.isoformat() if observed is not None else None
    payload["executable_quote"] = False
    return payload


def catalog_token_lookup_column() -> str:
    """Tokens are keyed by token_address. There is no tokens.mint column."""

    return Token.token_address.key


def read_gato_catalog_readonly(session: Session) -> dict[str, Any]:
    """Read-only GATO book snapshot. Uses Token.token_address, never Token.mint."""

    column = catalog_token_lookup_column()
    if column != "token_address":
        raise Stage12Error("CATALOG_SCHEMA", "Token mint lookup must use token_address.")
    token = session.scalar(select(Token).where(Token.token_address == STAGE12_MINT).limit(1))
    quantity = None
    if token is not None:
        position = session.scalar(
            select(PaperPosition)
            .where(PaperPosition.mint_address == token.token_address)
            .order_by(PaperPosition.id.desc())
            .limit(1)
        )
        if position is not None:
            quantity = str(position.quantity)
    orders = session.scalar(select(func.count(PaperOrder.id))) or 0
    quotes = session.scalar(select(func.count(PaperMarketQuote.id))) or 0
    return {
        "token_lookup_column": column,
        "gato_found": token is not None,
        "gato_quantity": quantity,
        "paper_orders": int(orders),
        "paper_market_quotes": int(quotes),
        "production_writes": False,
    }


def _empty_report(preflight: dict[str, Any]) -> dict[str, Any]:
    return {
        "preflight": preflight,
        "url": STAGE12_URL,
        "mint": STAGE12_MINT,
        "tracked_pool": STAGE12_POOL,
        "http_attempts": 0,
        "max_http_requests": MAX_HTTP_REQUESTS,
        "retries": MAX_RETRIES,
        "solana_rpc": False,
        "scheduler": False,
        "production_writes": False,
        "paper_quote_created": False,
        "buy_sell": False,
        "executable_quote": False,
        "recovered_from_ledger": False,
        "provider_request_issued": False,
    }


def _finalize_from_raw(
    report: dict[str, Any],
    raw: dict[str, Any],
    *,
    settings: Settings,
    report_hook: Callable[[dict[str, Any]], None] | None,
    catalog_session: Session | None,
) -> dict[str, Any]:
    report["http_status"] = raw["http_status"]
    report["http_ok"] = raw["ok"]
    report["http_error"] = raw["error"]
    retrieved_raw = raw.get("retrieved_at")
    if isinstance(retrieved_raw, str):
        retrieved_raw = datetime.fromisoformat(retrieved_raw)
    retrieved = as_utc(retrieved_raw) if retrieved_raw is not None else None
    report["retrieved_at"] = retrieved.isoformat() if retrieved is not None else None
    report["response_shape"] = _payload_shape(raw["payload"])
    report["pair_fields"] = describe_pair_fields(raw["payload"], STAGE12_POOL)
    if report_hook is not None:
        report_hook(report)
    obs = inspect_pair_by_address(
        raw["payload"],
        mint=STAGE12_MINT,
        tracked_pool=STAGE12_POOL,
        retrieved_at=retrieved,
        settings=settings,
        http_status=raw["http_status"] if raw["http_status"] is not None else 0,
        provider_error=None if raw["ok"] else raw["error"],
    )
    obs.executable_quote = False
    report["validation"] = _observation_report(obs)
    report["freshness_class"] = obs.freshness_class
    report["reject_reason"] = obs.reject_reason
    report["executable_quote"] = False
    if catalog_session is not None:
        report["catalog_readonly"] = read_gato_catalog_readonly(catalog_session)
    return report


def run_stage12_pair_probe(
    *,
    approval: str,
    settings: Settings | None = None,
    allow_network: bool = False,
    transport: httpx.BaseTransport | None = None,
    ledger_path: Path | str | None = None,
    report_hook: Callable[[dict[str, Any]], None] | None = None,
    catalog_session: Session | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    preflight = safety_preflight(settings)
    report = _empty_report(preflight)
    if approval != STAGE12_APPROVAL:
        report["aborted"] = "APPROVAL_REQUIRED"
        return report
    if not allow_network and transport is None:
        report["aborted"] = "NETWORK_DISABLED"
        return report
    if not preflight["ok"]:
        report["aborted"] = "PREFLIGHT_FAILED"
        return report
    if ledger_path is None:
        report["aborted"] = "LEDGER_REQUIRED"
        return report

    ledger = IsolatedRequestLedger(Path(ledger_path), max_attempts=MAX_HTTP_REQUESTS)
    try:
        snapshot = ledger.load()
    except LedgerError as exc:
        report["aborted"] = exc.code
        report["http_attempts"] = None
        report["ledger_error"] = exc.message
        return report

    report["http_attempts"] = int(snapshot["attempt_count"])
    if ledger.has_recoverable_response():
        raw = ledger.recovered_http_result()
        report["http_attempts"] = int(ledger.load()["attempt_count"])
        report["http_calls"] = [STAGE12_URL] if report["http_attempts"] else []
        report["recovered_from_ledger"] = True
        report["provider_request_issued"] = False
        return _finalize_from_raw(
            report,
            raw,
            settings=settings,
            report_hook=report_hook,
            catalog_session=catalog_session,
        )

    try:
        ledger.allow_provider_request()
        ledger.reserve_attempt(url=STAGE12_URL)
    except LedgerError as exc:
        report["aborted"] = exc.code
        report["http_attempts"] = int(ledger.load()["attempt_count"]) if snapshot else 1
        report["ledger_error"] = exc.message
        report["provider_request_issued"] = False
        return report

    with OneShotDexGet(
        timeout_seconds=float(settings.dexscreener_timeout_seconds),
        transport=transport,
    ) as client:
        raw = client.get_once(STAGE12_URL)
        report["http_attempts"] = client.attempts
        report["http_calls"] = list(client.calls)
    ledger.record_response(raw)
    report["http_attempts"] = int(ledger.load()["attempt_count"])
    report["provider_request_issued"] = True
    report["recovered_from_ledger"] = False
    return _finalize_from_raw(
        report,
        raw,
        settings=settings,
        report_hook=report_hook,
        catalog_session=catalog_session,
    )
