"""Stage 10 live DexScreener/GeckoTerminal pilot. Isolated copy only. No RPC or trading."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.data_protection import is_live_production_catalog, project_live_catalog_path
from app.models import OpportunityAssessment, PaperMarketQuote, Token, TokenRiskAssessment
from app.services.freshness_pilot import (
    GATO_MINT,
    MAX_HTTP_REQUESTS,
    MAX_RETRIES,
    STAGE10_APPROVAL,
    STAGE10_FIXED_SAMPLE,
    FreshnessPilotError,
    PilotHttpResult,
    catalog_fingerprint,
    ensure_pilot_table,
    refuse_live_network,
    run_freshness_pilot,
)
from app.services.geckoterminal_trades import GECKOTERMINAL_BASE, NETWORK_SOLANA, trades_path
from app.services.sqlite_backup import copy_sqlite_online, verify_sqlite_integrity
from app.timeutil import utc_now

logger = logging.getLogger("meme_hunter.freshness_pilot_live")

ALLOWED_HOSTS = frozenset({"api.dexscreener.com", "api.geckoterminal.com"})
DEX_BASE = "https://api.dexscreener.com"
USER_AGENT = "MEME-HUNTER-AI/0.1 (paper-trading research; stage10-pilot)"


@dataclass
class LivePilotHttp:
    """Synchronous allowlisted HTTP. Zero retries. No unapproved redirects. No RPC."""

    timeout_seconds: float = 10.0
    connect_timeout_seconds: float = 5.0
    transport: httpx.BaseTransport | None = None
    calls: list[str] = field(default_factory=list)
    _client: httpx.Client | None = None

    def __enter__(self) -> LivePilotHttp:
        kwargs: dict = {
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

    def fetch_dexscreener(self, mint: str) -> PilotHttpResult:
        return self._get(f"{DEX_BASE}/token-pairs/v1/solana/{mint}")

    def fetch_geckoterminal(self, mint: str, pool: str | None) -> PilotHttpResult:
        if not pool:
            return PilotHttpResult(ok=False, error="MISSING_TRACKED_PAIR", http_status=None, retrieved_at=utc_now())
        return self._get(f"{GECKOTERMINAL_BASE}{trades_path(NETWORK_SOLANA, pool)}")

    def _get(self, url: str) -> PilotHttpResult:
        retrieved = utc_now()
        host = (urlparse(url).hostname or "").lower()
        if host not in ALLOWED_HOSTS:
            raise FreshnessPilotError("HOST_NOT_ALLOWED", f"Refusing HTTP to host {host!r}.")
        if self._client is None:
            raise FreshnessPilotError("CLIENT", "Live HTTP client is not started.")
        self.calls.append(url)
        try:
            response = self._client.get(url)
        except httpx.TimeoutException:
            return PilotHttpResult(ok=False, error="TIMEOUT", http_status=408, retrieved_at=retrieved)
        except httpx.HTTPError as exc:
            return PilotHttpResult(ok=False, error=str(exc), http_status=None, retrieved_at=retrieved)
        if response.status_code in {301, 302, 303, 307, 308}:
            location = response.headers.get("Location") or ""
            loc_host = (urlparse(location).hostname or "").lower()
            if loc_host and loc_host not in ALLOWED_HOSTS:
                return PilotHttpResult(
                    ok=False,
                    error="REDIRECT_REFUSED",
                    http_status=response.status_code,
                    retrieved_at=retrieved,
                )
            return PilotHttpResult(
                ok=False,
                error="REDIRECT_REFUSED",
                http_status=response.status_code,
                retrieved_at=retrieved,
            )
        if response.status_code == 429:
            return PilotHttpResult(ok=False, error="HTTP_429", http_status=429, retrieved_at=retrieved)
        if response.status_code != 200:
            payload = None
            try:
                payload = response.json()
            except ValueError:
                payload = None
            return PilotHttpResult(
                ok=False,
                error=f"HTTP_{response.status_code}",
                payload=payload,
                http_status=response.status_code,
                retrieved_at=retrieved,
            )
        try:
            payload = response.json()
        except ValueError:
            return PilotHttpResult(ok=False, error="INVALID_JSON", http_status=200, retrieved_at=retrieved)
        return PilotHttpResult(ok=True, payload=payload, http_status=200, retrieved_at=retrieved)


def extra_mutation_counts(session: Session) -> dict[str, int]:
    return {
        "paper_market_quotes": int(session.scalar(select(func.count(PaperMarketQuote.id))) or 0),
        "token_risk_assessments": int(session.scalar(select(func.count(TokenRiskAssessment.id))) or 0),
        "opportunity_assessments": int(session.scalar(select(func.count(OpportunityAssessment.id))) or 0),
    }


def safety_preflight(
    source: Path,
    destination: Path,
    settings: Settings,
    database_url: str,
) -> dict:
    failures: list[str] = []
    source = source.resolve()
    destination = destination.resolve()
    live = project_live_catalog_path().resolve()
    if not source.exists():
        failures.append("source_catalog_missing")
    if destination == source or destination == live:
        failures.append("write_target_is_live")
    if is_live_production_catalog(database_url):
        failures.append("database_url_is_live")
    if settings.paper_auto_entry_enabled:
        failures.append("paper_auto_entry_enabled")
    if settings.paper_auto_exit_enabled:
        failures.append("paper_auto_exit_enabled")
    if settings.paper_auto_trading:
        failures.append("paper_auto_trading")
    if float(settings.paper_max_quote_age_seconds) < 60.0:
        failures.append("quote_age_weakened")
    if MAX_RETRIES != 0:
        failures.append("retries_not_zero")
    if failures:
        return {
            "ok": False,
            "failures": failures,
            "integrity": None,
            "note": "Stage 10 aborted before HTTP.",
        }
    copy_sqlite_online(source, destination)
    integrity = verify_sqlite_integrity(destination)
    if integrity != "ok":
        return {
            "ok": False,
            "failures": ["integrity_check_failed"],
            "integrity": integrity,
            "source": str(source),
            "destination": str(destination),
        }
    return {
        "ok": True,
        "failures": [],
        "integrity": integrity,
        "source": str(source),
        "destination": str(destination),
        "live_path": str(live),
        "auto_discovery_enabled_setting": bool(settings.auto_discovery_enabled),
        "scheduler_started_this_process": False,
        "wallet_operations": False,
        "solana_rpc": False,
        "note": (
            "This process does not start uvicorn, the discovery scheduler, or paper auto-entry/exit. "
            "Writes target the isolated copy only."
        ),
    }


def require_fixed_sample(session: Session) -> None:
    for mint, pool in STAGE10_FIXED_SAMPLE:
        token = session.scalar(select(Token).where(Token.token_address == mint))
        if token is None:
            raise FreshnessPilotError("SAMPLE_MISSING", f"Fixed Stage 9 mint {mint} is not in the isolated catalog.")
        tracked = (token.pair_address or "").strip()
        if tracked != pool:
            raise FreshnessPilotError(
                "SAMPLE_POOL_CHANGED",
                f"Tracked pool for {mint} is {tracked!r}, expected Stage 9 pool {pool!r}. Sample was not expanded or retargeted.",
            )


def summarize_report(report) -> dict:
    rows = report.observations
    return {
        "attempted_requests": report.budget.consumed,
        "max_http_requests": MAX_HTTP_REQUESTS,
        "skipped_over_budget": report.budget.skipped_over_budget,
        "provider_failures": sum(1 for row in rows if row.http_status not in {200, None} or (row.reject_reason or "").startswith("HTTP_")),
        "http_timeouts": sum(1 for row in rows if row.reject_reason == "HTTP_TIMEOUT"),
        "http_429": sum(1 for row in rows if row.reject_reason == "HTTP_429"),
        "correctly_attributed": sum(
            1
            for row in rows
            if row.observed_pool and row.tracked_pool and row.observed_pool == row.tracked_pool and row.reject_reason not in {"WRONG_MINT", "WRONG_CHAIN", "AMBIGUOUS_BASE_QUOTE"}
        ),
        "timestamp_verifiable": sum(1 for row in rows if row.provider_observed_at is not None),
        "fresh": sum(1 for row in rows if row.freshness_class == "FRESH"),
        "stale": sum(1 for row in rows if row.freshness_class == "STALE"),
        "timestamp_unproven": sum(1 for row in rows if row.freshness_class == "TIMESTAMP_UNPROVEN"),
        "pool_mismatch": sum(1 for row in rows if row.freshness_class == "POOL_MISMATCH"),
        "insufficient_data": sum(1 for row in rows if row.freshness_class == "INSUFFICIENT_DATA"),
        "missing_liquidity": sum(1 for row in rows if row.liquidity_usd is None),
        "conflicting_prices": list(report.conflicting_mints),
        "executable_quotes_promoted": report.executable_quotes_promoted,
    }


def run_stage10_live_pilot(
    *,
    source: Path,
    destination: Path,
    approval: str,
    settings: Settings | None = None,
) -> dict:
    refuse_live_network(True, approval)
    settings = settings or get_settings()
    dest_url = f"sqlite:///{destination.resolve().as_posix()}"
    preflight = safety_preflight(source, destination, settings, dest_url)
    if not preflight["ok"]:
        raise FreshnessPilotError("PREFLIGHT_FAILED", "; ".join(preflight["failures"]))
    live_mtime = source.resolve().stat().st_mtime
    live_size = source.resolve().stat().st_size
    engine = create_engine(dest_url, future=True, connect_args={"check_same_thread": False, "timeout": 30})
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session: Session = factory()
    try:
        ensure_pilot_table(engine, dest_url)
        before = catalog_fingerprint(session)
        extras_before = extra_mutation_counts(session)
        preflight["catalog"] = before
        preflight["extras"] = extras_before
        require_fixed_sample(session)
        mints = [mint for mint, _pool in STAGE10_FIXED_SAMPLE]
        with LivePilotHttp(
            timeout_seconds=float(settings.dexscreener_timeout_seconds),
            connect_timeout_seconds=5.0,
        ) as http:
            report = run_freshness_pilot(
                session,
                engine,
                dest_url,
                settings,
                provider=http,
                allow_network=True,
                live_approval=approval,
                mints=mints,
            )
            http_calls = list(http.calls)
        after = catalog_fingerprint(session)
        extras_after = extra_mutation_counts(session)
        integrity_after = verify_sqlite_integrity(destination)
        live_untouched = source.resolve().stat().st_mtime == live_mtime and source.resolve().stat().st_size == live_size
        if before != after:
            raise FreshnessPilotError("CATALOG_MUTATED", "Isolated catalog historical tables changed besides the pilot table.")
        if extras_before != extras_after:
            raise FreshnessPilotError("HISTORY_MUTATED", "Quotes, risk, or opportunity rows changed.")
        if not live_untouched:
            raise FreshnessPilotError("LIVE_CATALOG_TOUCHED", "Live meme_hunter.db changed during the pilot.")
        if integrity_after != "ok":
            raise FreshnessPilotError("INTEGRITY_AFTER", integrity_after)
        if len(http_calls) > MAX_HTTP_REQUESTS or report.budget.consumed > MAX_HTTP_REQUESTS:
            raise FreshnessPilotError("BUDGET_EXCEEDED", "HTTP attempts exceeded 10.")
        rows = []
        for obs in report.observations:
            rows.append(
                {
                    "mint": obs.mint,
                    "provider": obs.provider,
                    "attempted": True,
                    "http_status": obs.http_status,
                    "pair_match": bool(obs.tracked_pool and obs.observed_pool and obs.tracked_pool == obs.observed_pool),
                    "tracked_pool": obs.tracked_pool,
                    "observed_pool": obs.observed_pool,
                    "chain": obs.chain,
                    "price_usd": obs.price_usd,
                    "liquidity_usd": obs.liquidity_usd,
                    "timestamp_available": obs.provider_observed_at is not None,
                    "provider_observed_at": obs.provider_observed_at.isoformat() if obs.provider_observed_at else None,
                    "retrieved_at": obs.retrieved_at.isoformat(),
                    "observation_age_seconds": (obs.details or {}).get("observation_age_seconds"),
                    "timestamp_fields_present": (obs.details or {}).get("timestamp_fields_present"),
                    "timestamp_field_used": (obs.details or {}).get("timestamp_field_used"),
                    "freshness_class": obs.freshness_class,
                    "reject_reason": obs.reject_reason,
                    "missing_fields": obs.missing_fields,
                    "executable_quote": obs.executable_quote,
                    "base_mint": (obs.details or {}).get("base_mint"),
                    "quote_mint": (obs.details or {}).get("quote_mint"),
                }
            )
        return {
            "preflight": preflight,
            "http_calls": http_calls,
            "tokens": [
                {"mint": item.mint, "tracked_pool": item.tracked_pool, "reason": item.selection_reason}
                for item in report.tokens
            ],
            "observations": rows,
            "summary": summarize_report(report),
            "gato": report.gato,
            "catalog_before": before,
            "catalog_after": after,
            "extras_before": extras_before,
            "extras_after": extras_after,
            "integrity_after": integrity_after,
            "live_catalog_untouched": live_untouched,
            "network": True,
            "solana_rpc": False,
            "scheduler": False,
            "paper_order": False,
            "note": report.note,
        }
    finally:
        session.close()
        engine.dispose()
