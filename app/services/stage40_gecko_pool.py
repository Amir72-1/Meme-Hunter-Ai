"""Stage 40 bounded GeckoTerminal pool liquidity GET. PAPER_ONLY.

Max one GET. No retries, redirects, Dex leftover spend, RPC, or scheduler.
Spec text containing the confirmation phrase is not operator authorization.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.geckoterminal_quote import inspect_pool_liquidity
from app.services.geckoterminal_trades import (
    GECKOTERMINAL_BASE,
    NETWORK_SOLANA,
    TradeInspectError,
    pool_path,
)
from app.services.market_data_source_plan import provider_endpoint_comparison
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage30_opportunity_audit import load_universe_from_session, open_readonly_catalog
from app.services.stage33_observation_pilot import verify_gato_identity
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage36_provider_contract import historical_evaluation_gate
from app.services.stage37_gecko_observation import (
    _existing_report,
    _ledger_summary,
    _stage34_budget,
)
from app.services.stage39_research_foundation import (
    CLASS_INGEST,
    CLASS_INVALID,
    CLASS_MISSING,
    EXPECTED_S37_TS,
    EXPECTED_S38_TS,
    PROPOSED_ALIGNMENT_TOLERANCE_SECONDS,
    align_price_and_liquidity,
    classify_liquidity_evidence,
    inspect_prior_evidence,
    persist_liquidity,
    plan_requests,
)
from app.timeutil import utc_now

LIVE_AUTHORIZATION = "CONFIRM_STAGE40_BOUNDED_OFFLINE_AUTHORIZED_RESEARCH_COLLECTION"
AWAITING_LIVE_AUTHORIZATION = "AWAITING_LIVE_AUTHORIZATION"
STOP = "STOP"
ACCEPTED = "ACCEPTED"
MAX_HTTP_GET_ATTEMPTS = 1
MAX_RETRIES = 0
FOLLOW_REDIRECTS = False
PLANNED_METHOD = "GET"
PLANNED_PATH = pool_path(NETWORK_SOLANA, GATO_POOL)
USER_AGENT = "MEME-HUNTER-AI/0.1 (paper-trading research; stage40-gecko-pool)"
LIQ_TABLE = "stage40_liquidity_evidence"
CREATE_LIQ_SQL = f"""
CREATE TABLE IF NOT EXISTS {LIQ_TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_mint TEXT NOT NULL,
    chain TEXT NOT NULL,
    pool_address TEXT NOT NULL,
    liquidity_usd FLOAT,
    base_reserve TEXT,
    quote_reserve TEXT,
    provider TEXT NOT NULL,
    source_observation_time TEXT,
    retrieved_at TEXT,
    ingested_at TEXT,
    timestamp_provenance TEXT NOT NULL,
    identity_ok INTEGER NOT NULL,
    data_quality TEXT NOT NULL,
    missing_reasons TEXT,
    evidence_kind TEXT NOT NULL,
    classification TEXT NOT NULL,
    zero_explicitly_observed INTEGER NOT NULL DEFAULT 0
)
"""


def isolated_stage40_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage40_offline"


def isolated_stage40_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage40_dir()) / "stage40.db"


def isolated_stage40_ledger_path(root: Path | None = None) -> Path:
    return (root or isolated_stage40_dir()) / "request_ledger.json"


def planned_request_url() -> str:
    return f"{GECKOTERMINAL_BASE.rstrip('/')}{PLANNED_PATH}"


def endpoint_compatibility() -> dict[str, Any]:
    gecko = provider_endpoint_comparison()["geckoterminal_pool"]
    return {
        "planned_url": planned_request_url(),
        "adapter_path": gecko["path"],
        "path_matches_adapter": PLANNED_PATH == pool_path(NETWORK_SOLANA, GATO_POOL),
        "authoritative_observation_timestamp": gecko["authoritative_observation_timestamp"],
        "liquidity_field": gecko["liquidity_field"],
        "pool_created_at_is_observation_time": False,
        "executable_quote": False,
        "fallback_provider": False,
        "solana_rpc": False,
        "max_concurrency": 1,
    }


def _rel_mint(node: Any) -> str | None:
    if not isinstance(node, dict):
        return None
    data = node.get("data")
    if not isinstance(data, dict):
        return None
    ident = data.get("id")
    if not isinstance(ident, str) or not ident.strip():
        return None
    if ident.startswith("solana_"):
        return ident.split("_", 1)[1]
    return ident.strip()


def pool_payload_to_liquidity_record(
    payload: Any,
    *,
    retrieved_at,
    ingested_at,
    evidence_kind: str,
    expected_pool: str = GATO_POOL,
    expected_mint: str = GATO_MINT,
) -> dict[str, Any]:
    inspect_pool_liquidity(payload, pool_address=expected_pool, retrieved_at=retrieved_at)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise TradeInspectError("INVALID_POOL_PAYLOAD", "Pool detail has no data object.")
    attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
    rel = data.get("relationships") if isinstance(data.get("relationships"), dict) else {}
    base_mint = _rel_mint(rel.get("base_token"))
    quote_mint = _rel_mint(rel.get("quote_token"))
    involved = {item for item in (base_mint, quote_mint) if item}
    mint_ok = (not involved) or expected_mint in involved
    raw_reserve = attrs.get("reserve_in_usd")
    zero_explicit = raw_reserve is not None and str(raw_reserve).strip() in {"0", "0.0", "0.00"}
    missing = raw_reserve is None or str(raw_reserve).strip() == ""
    liq: float | None
    if missing:
        liq = None
    else:
        try:
            liq = float(Decimal(str(raw_reserve)))
        except (ArithmeticError, ValueError, TypeError):
            liq = None
    record = {
        "token_mint": expected_mint,
        "chain": "solana",
        "pool_address": expected_pool,
        "expected_mint": expected_mint,
        "expected_pool": expected_pool,
        "liquidity_usd": liq,
        "base_reserve": attrs.get("base_token_reserve") or attrs.get("reserve_in_usd"),
        "quote_reserve": attrs.get("quote_token_reserve"),
        "provider": "geckoterminal",
        "source_observation_time": None,
        "retrieved_at": retrieved_at,
        "ingested_at": ingested_at,
        "timestamp_provenance": CLASS_INGEST,
        "evidence_kind": evidence_kind,
        "zero_explicitly_observed": zero_explicit,
        "onchain_slot_verified": False,
        "base_mint": base_mint,
        "quote_mint": quote_mint,
        "network": str(data.get("id") or "").split("_", 1)[0] if isinstance(data.get("id"), str) else None,
        "pool_created_at_not_used_as_observation": True,
    }
    if not mint_ok:
        record["token_mint"] = next(iter(involved)) if involved else expected_mint
        record["expected_mint"] = expected_mint
    classified = classify_liquidity_evidence(record, now=ingested_at if isinstance(ingested_at, datetime) else utc_now())
    classified["base_mint"] = base_mint
    classified["quote_mint"] = quote_mint
    classified["mint_orientation_ok"] = mint_ok
    classified["pool_created_at"] = attrs.get("pool_created_at")
    if not mint_ok:
        classified["classification"] = CLASS_INVALID
        classified["identity_ok"] = False
        classified["missing_reasons"] = list(classified.get("missing_reasons") or []) + ["wrong_token"]
    return classified


def _one_shot_get(url: str, *, timeout_seconds: float, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout_seconds, connect=5.0),
        "follow_redirects": False,
        "headers": {"Accept": "application/json", "User-Agent": USER_AGENT},
    }
    if transport is not None:
        kwargs["transport"] = transport
    with httpx.Client(**kwargs) as client:
        response = client.get(url)
    retrieved_at = utc_now()
    status = int(response.status_code)
    if 300 <= status < 400:
        return {
            "http_status": status,
            "ok": False,
            "error": "UNEXPECTED_REDIRECT",
            "payload": None,
            "retrieved_at": retrieved_at,
            "location": response.headers.get("location"),
        }
    try:
        payload = response.json()
    except ValueError:
        payload = None
    ok = 200 <= status < 300
    return {
        "http_status": status,
        "ok": ok,
        "error": None if ok else f"HTTP_{status}",
        "payload": payload,
        "retrieved_at": retrieved_at,
        "location": None,
    }


def dispatch_pool_get(
    ledger: IsolatedRequestLedger,
    *,
    timeout_seconds: float,
    transport: httpx.BaseTransport | None = None,
    interrupt_after_reserve: bool = False,
) -> dict[str, Any]:
    url = planned_request_url()
    try:
        ledger.allow_provider_request()
    except LedgerError as exc:
        return {"status": STOP, "stopped_reason": exc.code, "http_status": None, "reserved": False}
    if ledger.exhausted():
        return {"status": STOP, "stopped_reason": "REQUEST_BUDGET_EXHAUSTED", "http_status": None, "reserved": False}
    ledger.reserve_attempt(url=url)
    if interrupt_after_reserve:
        return {
            "status": STOP,
            "stopped_reason": "INTERRUPTED",
            "http_status": None,
            "ok": False,
            "error": "INTERRUPTED",
            "payload": None,
            "retrieved_at": utc_now(),
            "location": None,
            "reserved": True,
        }
    try:
        raw = _one_shot_get(url, timeout_seconds=timeout_seconds, transport=transport)
    except Exception as exc:
        raw = {
            "http_status": None,
            "ok": False,
            "error": f"NETWORK:{type(exc).__name__}",
            "payload": None,
            "retrieved_at": utc_now(),
            "location": None,
        }
    ledger.record_response(raw)
    raw["reserved"] = True
    raw["status"] = STOP if not raw.get("ok") else ACCEPTED
    raw["stopped_reason"] = None if raw.get("ok") else (raw.get("error") or "HTTP_FAILURE")
    return raw


def isolated_engine(path: Path):
    from sqlalchemy import create_engine

    path.parent.mkdir(parents=True, exist_ok=True)
    if is_live_production_catalog(f"sqlite:///{path.as_posix()}"):
        raise RuntimeError("PRODUCTION_DB_WRITE_REQUIRED")
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        conn.exec_driver_sql(CREATE_LIQ_SQL)
    return engine


def persist_stage40_liquidity(engine, classified: dict[str, Any]) -> dict[str, Any]:
    return persist_liquidity(engine, classified, table=LIQ_TABLE)


def catalog_candidates(*, universe: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    owned = False
    session = None
    if universe is None:
        session = open_readonly_catalog()
        owned = session is not None
        universe = load_universe_from_session(session, limit=200) if session is not None else []
    try:
        tokens: list[dict[str, Any]] = []
        for item in universe:
            mint = str(item.get("mint") or "")
            pool = str(item.get("tracked_pool") or item.get("pair_address") or "")
            snaps = list(item.get("snapshots") or [])
            latest = max(snaps, key=lambda row: str(row.get("recorded_at") or ""), default=None)
            liq_missing = latest is None or latest.get("liquidity_usd") is None
            tokens.append(
                {
                    "mint": mint,
                    "pool": pool,
                    "fingerprint": f"{mint}:{pool}",
                    "provider": "geckoterminal",
                    "newly_discovered": item.get("last_discovered_at") is not None,
                    "breaking_news_narrative": bool(item.get("narratives")),
                    "unusual_volume": False,
                    "missing_critical_evidence": liq_missing,
                    "stale_high_priority": latest is not None and latest.get("provider_observed_at") is None,
                    "liquidity_change": False,
                    "watchlist": True,
                    "security_assessment_available": bool(item.get("security")),
                    "data_freshness": latest is not None,
                    "already_collected": mint == GATO_MINT and pool == GATO_POOL,
                    "reason": "catalog_readonly",
                    "observed_discovery_time": item.get("last_discovered_at"),
                }
            )
        return tokens
    finally:
        if owned and session is not None:
            session.close()


def proposed_pilots(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    out = {}
    for size in (10, 25, 50):
        plan = plan_requests(
            candidates,
            budget={"requests_per_day": size, "per_provider": {"geckoterminal": size, "dexscreener": 0, "solana_rpc": 0}},
        )
        out[str(size)] = {
            "pilot_size": size,
            "executed": False,
            "candidate_selection_criteria": [
                "newly_discovered (observed last_discovered_at)",
                "emerging_viral_narratives (observed narrative rows)",
                "breaking-news_relevance (same narrative rows; not inferred headlines)",
                "unusual_volume (not inferred in Stage 40 catalog mapping)",
                "available_security_evidence",
                "missing_critical_market_evidence (null snapshot liquidity)",
                "freshness of existing observations (snapshot present)",
            ],
            "proposed_provider_endpoints": [
                f"GET {GECKOTERMINAL_BASE}/networks/solana/pools/{{tracked_pool}}"
            ],
            "maximum_request_count": size,
            "planned_request_count": plan["request_count"],
            "duplicate_suppressed": plan["duplicate_suppressed"],
            "expected_evidence_types": ["geckoterminal_pool.reserve_in_usd as INGEST_CLOCK_ONLY or MISSING"],
            "known_provider_limitations": [
                "pool_created_at is not observation time",
                "reserve_in_usd is not executable depth",
                "no genuine provider liquidity clock in local adapters",
            ],
            "estimated_cost": "UNKNOWN",
            "required_operator_authorization": "Future exact phrase in a Stage 41+ spec; not this Stage 40 GET.",
            "not_executed": True,
        }
    return out


def opportunity_hunter_record(*, liquidity: dict[str, Any] | None, catalog_row: dict[str, Any] | None) -> dict[str, Any]:
    def unk(observed):
        return observed if observed not in (None, "", []) else "UNKNOWN"

    return {
        "token_identity": {"mint": GATO_MINT, "pool": GATO_POOL, "chain": "solana", "kind": "observed"},
        "discovery_time": {"value": unk((catalog_row or {}).get("last_discovered_at")), "provenance": "catalog.last_discovered_at", "kind": "observed" if (catalog_row or {}).get("last_discovered_at") else "missing"},
        "narrative_relevance": {"value": "UNKNOWN" if not (catalog_row or {}).get("narratives") else "present", "kind": "observed" if (catalog_row or {}).get("narratives") else "missing"},
        "price_momentum": {"value": "UNKNOWN", "kind": "inferred_not_computed", "note": "No look-ahead series built in Stage 40."},
        "volume_acceleration": {"value": "UNKNOWN", "kind": "inferred_not_computed"},
        "liquidity_evidence": {
            "value": None if liquidity is None else liquidity.get("liquidity_usd"),
            "classification": None if liquidity is None else liquidity.get("classification"),
            "kind": "observed" if liquidity else "missing",
        },
        "security_confidence": {"value": "UNKNOWN" if not (catalog_row or {}).get("security") else "catalog_row_present", "kind": "observed" if (catalog_row or {}).get("security") else "missing"},
        "holder_concentration": {"value": "UNKNOWN", "kind": "missing"},
        "evidence_completeness": {
            "provider_timestamped_prices": 2,
            "aligned_liquidity": False,
        },
        "missing_data_reasons": list((liquidity or {}).get("missing_reasons") or ["liquidity_not_collected_this_run"]),
        "high_opportunity_fabricated": False,
        "scoring_thresholds_modified": False,
        "predictive_performance_claimed": False,
    }


def research_coverage_panel_design() -> dict[str, Any]:
    return {
        "name": "Research Coverage",
        "wired_to_production_api": False,
        "wired_to_routes": False,
        "mock_displayed_as_live": False,
        "proposed_fields": [
            "genuine_provider_observations",
            "liquidity_evidence_quality",
            "tokens_monitored",
            "request_budget_consumption",
            "provider_availability",
            "data_freshness",
            "missing_evidence",
        ],
        "note": "Design only. Isolated Stage 33–40 DBs must not appear on production Data Coverage.",
    }


def _finish(envelope: dict[str, Any], root: Path, before: dict[str, Any]) -> dict[str, Any]:
    after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope["catalog_after"] = after
    envelope["catalog_unchanged"] = (
        before.get("size_bytes") == after.get("size_bytes") and before.get("mtime_epoch") == after.get("mtime_epoch")
    )
    envelope["evaluated_at"] = utc_now().isoformat()
    path = root / "report.json"
    path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    (root / "research_coverage_panel.json").write_text(
        json.dumps(research_coverage_panel_design(), indent=2), encoding="utf-8"
    )
    return envelope


def run_stage40_gecko_pool(
    *,
    approval: str | None = None,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    transport: httpx.BaseTransport | None = None,
    allow_network: bool | None = None,
    interrupt_after_reserve: bool = False,
    catalog_universe: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage40_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage40_db_path(root)
    ledger_path = isolated_stage40_ledger_path(root)
    if not is_live_production_catalog(f"sqlite:///{db_path.as_posix()}"):
        engine_seed = isolated_engine(db_path)
        engine_seed.dispose()
    if not ledger_path.exists():
        ledger_path.write_text(
            json.dumps(
                {
                    "status": "EMPTY",
                    "attempt_count": 0,
                    "max_attempts": MAX_HTTP_GET_ATTEMPTS,
                    "url": None,
                    "http_status": None,
                    "http_ok": None,
                    "http_error": None,
                    "payload": None,
                    "retrieved_at": None,
                    "reserved_at": None,
                    "recorded_at": None,
                }
            ),
            encoding="utf-8",
        )
    prior = inspect_prior_evidence()
    session = open_readonly_catalog()
    try:
        identity = verify_gato_identity(session)
    finally:
        if session is not None:
            session.close()
    candidates = catalog_candidates(universe=catalog_universe)
    pilots = proposed_pilots(candidates)
    prior_report = _existing_report(root)
    ledger_summary = _ledger_summary(ledger_path, max_attempts=MAX_HTTP_GET_ATTEMPTS)
    already_executed = bool(ledger_summary.get("already_executed"))
    prior_liq = (prior_report or {}).get("liquidity_observation") if isinstance(prior_report, dict) else None

    envelope: dict[str, Any] = {
        "stage": 40,
        "mode": "PAPER_ONLY",
        "authorization_status": AWAITING_LIVE_AUTHORIZATION,
        "approval_supplied": approval == LIVE_AUTHORIZATION,
        "required_confirmation": LIVE_AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
        "live_http_executed": False,
        "request_count": 0,
        "http_statuses": [],
        "max_concurrency": 1,
        "dexscreener_get_executed": False,
        "stage34_remaining_get_spent": False,
        "stage34_ledger": _stage34_budget(),
        "live_solana_rpc": False,
        "scheduler_started": False,
        "trading_authorized": False,
        "executable_quote": False,
        "orders_created": False,
        "safety_preflight": safety,
        "token_pool_identity": identity,
        "endpoint_compatibility": endpoint_compatibility(),
        "planned_request": {
            "method": PLANNED_METHOD,
            "url": planned_request_url(),
            "path": PLANNED_PATH,
            "max_attempts": MAX_HTTP_GET_ATTEMPTS,
            "follow_redirects": FOLLOW_REDIRECTS,
            "retries": MAX_RETRIES,
            "provider": "geckoterminal",
        },
        "prior_evidence": prior,
        "already_executed": already_executed,
        "repeat_request_suppressed": False,
        "existing_ledger": ledger_summary,
        "isolated_database": str(db_path),
        "ledger_path": str(ledger_path),
        "catalog_before": before,
        "proposed_pilots": pilots,
        "research_coverage_panel": research_coverage_panel_design(),
        "multi_token_pilots_executed": False,
    }

    def _eligibility(liq: dict[str, Any] | None) -> dict[str, Any]:
        gate = historical_evaluation_gate(
            [
                {
                    "token_mint": GATO_MINT,
                    "pair_address": GATO_POOL,
                    "provider_observation_time": EXPECTED_S37_TS,
                    "provider_retrieved_at": EXPECTED_S37_TS,
                    "ingested_at": EXPECTED_S37_TS,
                    "observation_time_source": "PROVIDER_TIMESTAMP",
                    "price_usd": 0.0018409155390548997,
                    "liquidity_usd": None,
                    "expected_mint": GATO_MINT,
                    "expected_pair": GATO_POOL,
                    "validation_status": "ACCEPTED",
                },
                {
                    "token_mint": GATO_MINT,
                    "pair_address": GATO_POOL,
                    "provider_observation_time": EXPECTED_S38_TS,
                    "provider_retrieved_at": EXPECTED_S38_TS,
                    "ingested_at": EXPECTED_S38_TS,
                    "observation_time_source": "PROVIDER_TIMESTAMP",
                    "price_usd": 0.0018875271891279194,
                    "liquidity_usd": None,
                    "expected_mint": GATO_MINT,
                    "expected_pair": GATO_POOL,
                    "validation_status": "ACCEPTED",
                },
            ]
        )
        s37_price = {
            "chain": "solana",
            "token_mint": GATO_MINT,
            "pair_address": GATO_POOL,
            "provider_name": "geckoterminal",
            "provider_observation_time": EXPECTED_S37_TS,
        }
        alignment = None
        if liq:
            alignment = align_price_and_liquidity(s37_price, liq)
        return {
            **gate,
            "sufficient_for_strategy_backtest": False,
            "liquidity_aligned_to_stage37_38_trades": bool(alignment and alignment.get("aligned")),
            "alignment": alignment,
        }

    def _preserve(status: str, reason: str) -> dict[str, Any]:
        envelope["authorization_status"] = status
        envelope["stopped_reason"] = reason
        envelope["repeat_request_suppressed"] = already_executed
        envelope["liquidity_observation"] = prior_liq
        envelope["accepted"] = bool(prior_liq and prior_liq.get("classification") not in {None, CLASS_INVALID, CLASS_MISSING})
        envelope["research_eligibility"] = _eligibility(prior_liq if isinstance(prior_liq, dict) else None)
        envelope["opportunity_hunter"] = opportunity_hunter_record(liquidity=prior_liq if isinstance(prior_liq, dict) else None, catalog_row=None)
        envelope["stage34_ledger_after"] = _stage34_budget()
        return _finish(envelope, root, before)

    if approval != LIVE_AUTHORIZATION:
        return _preserve(AWAITING_LIVE_AUTHORIZATION, AWAITING_LIVE_AUTHORIZATION)
    if already_executed:
        return _preserve("AUTHORIZED_NOT_DISPATCHED", "ALREADY_EXECUTED")
    if not safety["ok"]:
        envelope["authorization_status"] = "PREFLIGHT_FAILED"
        envelope["stopped_reason"] = "PREFLIGHT_FAILED"
        return _finish(envelope, root, before)
    if not identity.get("identity_ok"):
        envelope["authorization_status"] = "AUTHORIZED_NOT_DISPATCHED"
        envelope["stopped_reason"] = "IDENTITY_MISMATCH"
        return _finish(envelope, root, before)
    if is_live_production_catalog(f"sqlite:///{db_path.as_posix()}"):
        envelope["authorization_status"] = "AUTHORIZED_NOT_DISPATCHED"
        envelope["stopped_reason"] = "PRODUCTION_DB_WRITE_REQUIRED"
        return _finish(envelope, root, before)
    network = True if allow_network is None else bool(allow_network)
    if not network and transport is None:
        envelope["authorization_status"] = "AUTHORIZED_NOT_DISPATCHED"
        envelope["stopped_reason"] = "NETWORK_DISABLED"
        return _finish(envelope, root, before)

    engine = isolated_engine(db_path)
    ledger = IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET_ATTEMPTS)
    dispatch = dispatch_pool_get(
        ledger,
        timeout_seconds=float(settings.dexscreener_timeout_seconds),
        transport=transport,
        interrupt_after_reserve=interrupt_after_reserve,
    )
    envelope["request_count"] = 1 if dispatch.get("reserved") else 0
    envelope["http_statuses"] = [dispatch.get("http_status")] if dispatch.get("http_status") is not None else []
    envelope["live_http_executed"] = transport is None and network and bool(dispatch.get("reserved")) and not interrupt_after_reserve
    envelope["ledger"] = {k: v for k, v in ledger.load().items() if k != "payload"}
    envelope["ledger"]["payload_omitted"] = True
    envelope["dispatch"] = {
        "http_status": dispatch.get("http_status"),
        "ok": dispatch.get("ok"),
        "error": dispatch.get("error"),
        "stopped_reason": dispatch.get("stopped_reason"),
        "retries": 0,
        "automatic_retry": False,
        "interrupted": interrupt_after_reserve,
        "max_concurrency": 1,
    }
    stored = None
    if dispatch.get("ok"):
        try:
            stored = pool_payload_to_liquidity_record(
                dispatch.get("payload"),
                retrieved_at=dispatch.get("retrieved_at"),
                ingested_at=utc_now(),
                evidence_kind="MOCK_TRANSPORT" if transport is not None else "GENUINE_PROVIDER",
            )
            stored = persist_stage40_liquidity(engine, stored)
            envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
            envelope["accepted"] = stored.get("classification") not in {CLASS_INVALID}
            envelope["stopped_reason"] = None if envelope["accepted"] else stored.get("classification")
            envelope["substituted_pool"] = False
        except TradeInspectError as exc:
            envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
            envelope["accepted"] = False
            envelope["stopped_reason"] = exc.reason
            envelope["substituted_pool"] = False
    else:
        envelope["authorization_status"] = "AUTHORIZED_DISPATCHED" if dispatch.get("reserved") else "AUTHORIZED_NOT_DISPATCHED"
        envelope["stopped_reason"] = dispatch.get("stopped_reason")
        envelope["accepted"] = False
    envelope["liquidity_observation"] = stored
    envelope["research_eligibility"] = _eligibility(stored)
    envelope["opportunity_hunter"] = opportunity_hunter_record(liquidity=stored, catalog_row=None)
    envelope["stage34_ledger_after"] = _stage34_budget()
    envelope["stage34_remaining_get_spent"] = False
    engine.dispose()
    return _finish(envelope, root, before)
