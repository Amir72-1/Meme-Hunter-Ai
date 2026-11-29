"""Stage 34 bounded live DexScreener GATO observation. PAPER_ONLY.

One-shot GET, no redirects, no retries. Isolated Stage 33 research DB only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage30_opportunity_audit import open_readonly_catalog
from app.services.stage31_observation_pipeline import (
    adapt_dex_pair_payload,
    coverage_from_isolated,
    isolated_engine,
    persist_identity_observation,
    persist_observation,
)
from app.services.stage33_observation_pilot import (
    FOLLOW_REDIRECTS,
    LIVE_AUTHORIZATION,
    MAX_HTTP_GET_ATTEMPTS,
    MAX_RETRIES,
    PLANNED_METHOD,
    PLANNED_PATH,
    isolated_stage33_db_path,
    planned_request_url,
    select_tracked_pair,
    timestamp_limitations,
    verify_gato_identity,
)
from app.timeutil import utc_now

AWAITING_LIVE_AUTHORIZATION = "AWAITING_LIVE_AUTHORIZATION"
STOP = "STOP"
ACCEPTED = "ACCEPTED"
REJECTED = "REJECTED"
USER_AGENT = "MEME-HUNTER-AI/0.1 (paper-trading research; stage34-live-observation)"


def isolated_stage34_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage34_offline"


def isolated_stage34_ledger_path(root: Path | None = None) -> Path:
    return (root or isolated_stage34_dir()) / "request_ledger.json"


def _one_shot_get(
    url: str,
    *,
    timeout_seconds: float,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout_seconds, connect=5.0),
        "follow_redirects": False,
        "headers": {"Accept": "application/json", "User-Agent": USER_AGENT},
    }
    if transport is not None:
        kwargs["transport"] = transport
    retrieved_at = utc_now()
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
    payload: Any = None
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


def dispatch_live_get(
    ledger: IsolatedRequestLedger,
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    url = planned_request_url(settings)
    try:
        ledger.allow_provider_request()
    except LedgerError as exc:
        return {"status": STOP, "stopped_reason": exc.code, "http_status": None, "reserved": False}
    if ledger.exhausted():
        return {"status": STOP, "stopped_reason": "REQUEST_BUDGET_EXHAUSTED", "http_status": None, "reserved": False}
    ledger.reserve_attempt(url=url)
    try:
        raw = _one_shot_get(url, timeout_seconds=float(settings.dexscreener_timeout_seconds), transport=transport)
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


def _persist_if_accepted(engine, pair: dict[str, Any], retrieved_at) -> dict[str, Any]:
    adapted = adapt_dex_pair_payload(
        pair,
        token_mint=GATO_MINT,
        retrieved_at=retrieved_at,
        ingested_at=utc_now(),
        expected_pair=GATO_POOL,
    )
    adapted["expected_mint"] = GATO_MINT
    adapted["expected_pair"] = GATO_POOL
    stored = persist_observation(engine, adapted)
    persist_identity_observation(
        engine,
        {
            "token_mint": GATO_MINT,
            "pool_address": stored.get("pair_address") or GATO_POOL,
            "dex": "dexscreener",
            "evidence_source": "stage34_live_dexscreener",
            "observation_timestamp": stored.get("provider_observation_time"),
            "verification_status": "HISTORICAL_OBSERVATION",
            "notes": "Stage 34 live GET. Not current verification. Not an executable quote.",
        },
    )
    return stored


def run_stage34_live_observation(
    *,
    approval: str | None = None,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    transport: httpx.BaseTransport | None = None,
    allow_network: bool | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage34_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage33_db_path() if workdir is None else Path(workdir) / "stage33.db"
    ledger_path = isolated_stage34_ledger_path(root)
    url = planned_request_url(settings)

    session = open_readonly_catalog()
    try:
        identity = verify_gato_identity(session)
    finally:
        if session is not None:
            session.close()

    envelope: dict[str, Any] = {
        "stage": 34,
        "mode": "PAPER_ONLY",
        "authorization_status": AWAITING_LIVE_AUTHORIZATION,
        "approval_supplied": approval == LIVE_AUTHORIZATION,
        "live_http_executed": False,
        "request_count": 0,
        "http_statuses": [],
        "safety_preflight": safety,
        "token_pool_identity": identity,
        "planned_request": {
            "method": PLANNED_METHOD,
            "url": url,
            "path": PLANNED_PATH,
            "max_attempts": MAX_HTTP_GET_ATTEMPTS,
            "follow_redirects": FOLLOW_REDIRECTS,
            "retries": MAX_RETRIES,
        },
        "timestamp_limitations": timestamp_limitations(),
        "isolated_database": str(db_path),
        "ledger_path": str(ledger_path),
        "trading_authorized": False,
        "executable_quote": False,
        "orders_created": False,
        "scheduler_started": False,
        "live_solana_rpc": False,
        "catalog_before": before,
    }

    if approval != LIVE_AUTHORIZATION:
        envelope["authorization_status"] = AWAITING_LIVE_AUTHORIZATION
        envelope["stopped_reason"] = AWAITING_LIVE_AUTHORIZATION
        after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
        envelope["catalog_after"] = after
        envelope["catalog_unchanged"] = before.get("size_bytes") == after.get("size_bytes")
        path = root / "report.json"
        path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
        envelope["isolated_report_path"] = str(path)
        return envelope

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

    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = isolated_engine(db_path)
    ledger = IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET_ATTEMPTS)
    dispatch = dispatch_live_get(ledger, settings, transport=transport)
    envelope["request_count"] = int(ledger.load().get("attempt_count") or 0)
    envelope["http_statuses"] = [dispatch.get("http_status")] if dispatch.get("http_status") is not None else []
    envelope["live_http_executed"] = transport is None and network and bool(dispatch.get("reserved"))
    envelope["ledger"] = ledger.load()
    envelope["dispatch"] = {
        "http_status": dispatch.get("http_status"),
        "ok": dispatch.get("ok"),
        "error": dispatch.get("error"),
        "stopped_reason": dispatch.get("stopped_reason"),
        "redirect_location": dispatch.get("location"),
        "retries": 0,
        "automatic_retry": False,
    }

    stored = None
    reject = None
    pair = None
    if dispatch.get("ok"):
        pair, reject = select_tracked_pair(dispatch.get("payload"), mint=GATO_MINT, pool=GATO_POOL)
        if reject:
            envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
            envelope["stopped_reason"] = reject
            envelope["accepted"] = False
            envelope["substituted_pool"] = False
        else:
            stored = _persist_if_accepted(engine, pair, dispatch.get("retrieved_at"))
            envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
            envelope["accepted"] = stored.get("validation_status") != "INVALID"
            envelope["stopped_reason"] = None
            envelope["substituted_pool"] = False
    else:
        envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
        envelope["stopped_reason"] = dispatch.get("stopped_reason")
        envelope["accepted"] = False

    envelope["observation"] = None if stored is None else {
        "validation_status": stored.get("validation_status"),
        "observation_time_source": stored.get("observation_time_source"),
        "provider_observation_time": stored.get("provider_observation_time"),
        "provider_retrieved_at": stored.get("provider_retrieved_at"),
        "ingested_at": stored.get("ingested_at"),
        "price_usd": stored.get("price_usd"),
        "liquidity_usd": stored.get("liquidity_usd"),
        "market_cap_usd": stored.get("market_cap_usd"),
        "volume_usd": stored.get("volume_usd"),
        "pair_address": stored.get("pair_address"),
        "reject_reasons": stored.get("reject_reasons"),
        "evidence_quality": stored.get("evidence_quality"),
    }
    envelope["pair_reject"] = reject
    envelope["coverage"] = coverage_from_isolated(engine)
    engine.dispose()
    return _finish(envelope, root, before)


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
    return envelope
