"""Stage 32 controlled on-demand observation collection. PAPER_ONLY.

Mocked payloads only. Isolated Stage 31 schema. No live HTTP, scheduler, or catalog writes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Engine

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage31_observation_pipeline import (
    adapt_dex_pair_payload,
    adapt_gecko_trade_payload,
    apply_isolated_schema,
    coverage_from_isolated,
    isolated_engine,
    persist_identity_observation,
    persist_observation,
)
from app.timeutil import as_utc, utc_now

ALLOWED_PROVIDERS = frozenset({"dexscreener", "geckoterminal"})
STOP = "STOP"
COLLECTED = "COLLECTED"
REJECTED = "REJECTED"
MOCK_DEX_URL = "mock://dexscreener/token-pairs"
MOCK_GECKO_URL = "mock://geckoterminal/trades"
MAX_RETRIES = 0


@dataclass
class ObservationRequest:
    token_mint: str
    tracked_pair: str
    provider: str
    max_requests: int
    purpose: str


@dataclass
class CollectionResult:
    status: str
    attempts: int = 0
    persisted: int = 0
    stopped_reason: str | None = None
    observations: list[dict[str, Any]] = field(default_factory=list)
    ledger: dict[str, Any] | None = None
    actual_http: bool = False
    retries: int = 0
    fallback_provider: bool = False
    trading_authorized: bool = False
    executable_quote: bool = False
    scheduler_started: bool = False
    live_catalog_written: bool = False


def isolated_stage32_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage32_offline"


def isolated_stage32_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage32_dir()) / "stage32.db"


def isolated_stage32_ledger_path(root: Path | None = None) -> Path:
    return (root or isolated_stage32_dir()) / "request_ledger.json"


def _mock_url(provider: str) -> str:
    return MOCK_GECKO_URL if provider == "geckoterminal" else MOCK_DEX_URL


def _adapt(provider: str, payload: dict[str, Any], request: ObservationRequest, retrieved_at: datetime) -> dict[str, Any]:
    ingested = utc_now()
    if provider == "geckoterminal":
        return adapt_gecko_trade_payload(
            payload,
            token_mint=request.token_mint,
            retrieved_at=retrieved_at,
            ingested_at=ingested,
            expected_pair=request.tracked_pair,
            liquidity_usd=payload.get("liquidity_usd"),
        )
    return adapt_dex_pair_payload(
        payload,
        token_mint=request.token_mint,
        retrieved_at=retrieved_at,
        ingested_at=ingested,
        expected_pair=request.tracked_pair,
    )


def collect_mocked_observations(
    request: ObservationRequest,
    mocked_responses: list[dict[str, Any]],
    *,
    engine: Engine,
    ledger: IsolatedRequestLedger,
    settings: Settings | None = None,
    persist_identity: bool = True,
    interrupt_after_reserve: bool = False,
) -> CollectionResult:
    """One mocked payload per reserved attempt. Never opens a network client."""

    del settings
    provider = (request.provider or "").strip().lower()
    if provider not in ALLOWED_PROVIDERS:
        return CollectionResult(status=REJECTED, stopped_reason="UNSUPPORTED_PROVIDER")
    if int(request.max_requests) <= 0:
        return CollectionResult(status=STOP, stopped_reason="REQUEST_BUDGET_EXHAUSTED")

    ledger.max_attempts = int(request.max_requests)
    result = CollectionResult(status=COLLECTED)
    previous: dict[str, Any] | None = None

    for index, mock in enumerate(mocked_responses):
        if ledger.exhausted():
            result.status = STOP
            result.stopped_reason = "REQUEST_BUDGET_EXHAUSTED"
            result.ledger = ledger.load()
            return result
        try:
            ledger.allow_provider_request()
        except LedgerError as exc:
            result.status = STOP
            result.stopped_reason = exc.code
            result.ledger = ledger.load()
            return result

        url = str(mock.get("url") or _mock_url(provider))
        reserved = ledger.reserve_attempt(url=url)
        result.attempts = int(reserved["attempt_count"])
        if interrupt_after_reserve:
            result.status = STOP
            result.stopped_reason = "INTERRUPTED"
            result.ledger = ledger.load()
            return result

        retrieved = as_utc(mock.get("retrieved_at")) or utc_now()
        payload = mock.get("payload") if isinstance(mock.get("payload"), dict) else {}
        ledger.record_response(
            {
                "http_status": mock.get("http_status", 200),
                "ok": bool(mock.get("ok", True)),
                "error": mock.get("error"),
                "payload": payload,
                "retrieved_at": retrieved,
            }
        )
        adapted = _adapt(provider, payload, request, retrieved)
        adapted["purpose"] = request.purpose
        adapted["expected_mint"] = request.token_mint
        adapted["expected_pair"] = request.tracked_pair
        stored = persist_observation(engine, adapted, previous=previous)
        result.observations.append(stored)
        if stored.get("validation_status") != "DUPLICATE":
            result.persisted += 1
            previous = stored
        if persist_identity and stored.get("pair_address"):
            persist_identity_observation(
                engine,
                {
                    "token_mint": request.token_mint,
                    "pool_address": stored.get("pair_address") or request.tracked_pair,
                    "dex": provider,
                    "evidence_source": f"stage32_{provider}_mock",
                    "observation_timestamp": stored.get("provider_observation_time"),
                    "verification_status": "HISTORICAL_OBSERVATION",
                    "notes": f"purpose={request.purpose}; not current verification",
                },
            )
        if index + 1 >= int(request.max_requests):
            break

    if result.attempts >= int(request.max_requests) or ledger.exhausted():
        result.status = COLLECTED if result.persisted else result.status
        if ledger.exhausted() and len(mocked_responses) > int(request.max_requests):
            result.stopped_reason = result.stopped_reason or "REQUEST_BUDGET_EXHAUSTED"
            result.status = STOP if result.persisted == 0 and result.attempts >= int(request.max_requests) else result.status
    result.ledger = ledger.load()
    if ledger.exhausted() and len(mocked_responses) > result.attempts:
        result.status = STOP
        result.stopped_reason = "REQUEST_BUDGET_EXHAUSTED"
    return result


def dashboard_compatibility() -> dict[str, Any]:
    return {
        "production_endpoints_changed": False,
        "overview_reads_isolated_research_db": False,
        "coverage_endpoint": "/api/v1/readiness/coverage",
        "coverage_source": "live market_snapshots and catalog assessments only",
        "isolated_research_display": (
            "Stage 32 observations are not wired into Overview. A later read-only research "
            "panel could list provider_observation_time vs ingested_at with explicit "
            "INGEST_CLOCK_ONLY labels. Historical live snapshots must not be labeled current."
        ),
        "historical_not_claimed_live": True,
        "unresolved_dashboard_api_errors": (
            "Prior Overview 500s were FastAPI startup failing on missing "
            "paper_pair_identity_evidence triggers. That guard skip is separate from Stage 32."
        ),
    }


def run_stage32_observation_collection(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    request: ObservationRequest | None = None,
    mocked_responses: list[dict[str, Any]] | None = None,
    persist_fixtures: bool = True,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage32_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage32_db_path(root)
    url = f"sqlite:///{db_path.as_posix()}"
    if is_live_production_catalog(url):
        raise RuntimeError("Stage 32 refuses the live catalog path.")
    if persist_fixtures and db_path.exists():
        db_path.unlink()
    migration = apply_isolated_schema(url)
    engine = isolated_engine(db_path)
    ledger_path = isolated_stage32_ledger_path(root)
    if persist_fixtures and ledger_path.exists():
        ledger_path.unlink()
    req = request or ObservationRequest(
        token_mint="Stage32Mint1111111111111111111111111111111",
        tracked_pair="Stage32Pool1111111111111111111111111111111",
        provider="dexscreener",
        max_requests=2,
        purpose="stage32_timestamp_quality_research",
    )
    now = utc_now() - timedelta(seconds=20)
    mocks = mocked_responses
    if mocks is None:
        mocks = [
            {
                "http_status": 200,
                "ok": True,
                "retrieved_at": now + timedelta(seconds=1),
                "payload": {
                    "pairAddress": req.tracked_pair,
                    "priceUsd": "1.0",
                    "liquidity": {"usd": 25000},
                    "marketCap": 80000,
                    "volume": {"h24": 1200},
                    "updatedAt": int(now.timestamp() * 1000),
                },
            },
            {
                "http_status": 200,
                "ok": True,
                "retrieved_at": now + timedelta(minutes=1, seconds=1),
                "payload": {
                    "pairAddress": req.tracked_pair,
                    "priceUsd": "1.05",
                    "liquidity": {"usd": 26000},
                    "marketCap": 84000,
                    "volume": {"h24": 1300},
                    "updatedAt": int((now + timedelta(minutes=1)).timestamp() * 1000),
                },
            },
        ]
    ledger = IsolatedRequestLedger(ledger_path, max_attempts=int(req.max_requests))
    collection = collect_mocked_observations(req, mocks, engine=engine, ledger=ledger, settings=settings)
    coverage = coverage_from_isolated(engine)
    engine.dispose()
    after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope = {
        "stage": 32,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "collection_workflow": {
            "accepts": ["token_mint", "tracked_pair", "provider", "max_requests", "purpose"],
            "providers": sorted(ALLOWED_PROVIDERS),
            "dispatch": "atomic ledger reserve then mocked payload; no httpx",
            "persistence": "stage31_market_observations in isolated sqlite",
            "retries": MAX_RETRIES,
            "fallback_providers": False,
        },
        "request": {
            "token_mint": req.token_mint,
            "tracked_pair": req.tracked_pair,
            "provider": req.provider,
            "max_requests": req.max_requests,
            "purpose": req.purpose,
        },
        "collection": {
            "status": collection.status,
            "attempts": collection.attempts,
            "persisted": collection.persisted,
            "stopped_reason": collection.stopped_reason,
            "actual_http": collection.actual_http,
            "retries": collection.retries,
            "observations": [
                {
                    "observation_time_source": row.get("observation_time_source"),
                    "provider_observation_time": row.get("provider_observation_time"),
                    "provider_retrieved_at": row.get("provider_retrieved_at"),
                    "ingested_at": row.get("ingested_at"),
                    "liquidity_usd": row.get("liquidity_usd"),
                    "validation_status": row.get("validation_status"),
                    "evidence_quality": row.get("evidence_quality"),
                    "eligible_for_provider_clock_backtest": row.get("eligible_for_provider_clock_backtest"),
                }
                for row in collection.observations
            ],
        },
        "request_ledger": collection.ledger,
        "isolated_migration": migration.as_public(),
        "coverage": coverage,
        "dashboard_compatibility": dashboard_compatibility(),
        "trading_authorized": False,
        "executable_quote": False,
        "orders_created": False,
        "scheduler_started": False,
        "live_solana_rpc": False,
        "external_request": False,
        "live_catalog_written": False,
        "catalog_before": before,
        "catalog_after": after,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes")
        and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "isolated_database": str(db_path),
        "evaluated_at": utc_now().isoformat(),
    }
    path = root / "report.json"
    path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    return envelope
