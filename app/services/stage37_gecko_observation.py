"""Stage 37 bounded live GeckoTerminal GATO trades GET. PAPER_ONLY.

One-shot GET, no redirects, no retries, no DexScreener, no pool-liquidity GET, no RPC.
Liquidity stays NULL (unproven). Not an executable quote.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.geckoterminal_trades import (
    GECKOTERMINAL_BASE,
    NETWORK_SOLANA,
    TradeInspectError,
    _pool_from_item,
    _trade_items,
    parse_block_timestamp,
    select_token_usd_price,
    trades_path,
)
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage30_opportunity_audit import open_readonly_catalog
from app.services.stage31_observation_pipeline import (
    adapt_gecko_trade_payload,
    coverage_from_isolated,
    isolated_engine,
    persist_identity_observation,
    persist_observation,
)
from app.services.stage33_observation_pilot import verify_gato_identity
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.market_data_source_plan import provider_endpoint_comparison
from app.services.stage36_provider_contract import evaluate_against_contract, historical_evaluation_gate
from app.timeutil import as_utc, utc_now

LIVE_AUTHORIZATION = "CONFIRM_STAGE37_GECKOTERMINAL_GATO_TRADE_OBSERVATION"
AWAITING_LIVE_AUTHORIZATION = "AWAITING_LIVE_AUTHORIZATION"
STOP = "STOP"
ACCEPTED = "ACCEPTED"
MAX_HTTP_GET_ATTEMPTS = 1
MAX_RETRIES = 0
FOLLOW_REDIRECTS = False
PLANNED_METHOD = "GET"
PLANNED_PATH = trades_path(NETWORK_SOLANA, GATO_POOL)
USER_AGENT = "MEME-HUNTER-AI/0.1 (paper-trading research; stage37-gecko-trades)"


def isolated_stage37_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage37_offline"


def isolated_stage37_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage37_dir()) / "stage37.db"


def isolated_stage37_ledger_path(root: Path | None = None) -> Path:
    return (root or isolated_stage37_dir()) / "request_ledger.json"


def planned_request_url() -> str:
    return f"{GECKOTERMINAL_BASE.rstrip('/')}{PLANNED_PATH}"


def endpoint_compatibility() -> dict[str, Any]:
    gecko = provider_endpoint_comparison()["geckoterminal_trades"]
    return {
        "planned_url": planned_request_url(),
        "adapter_path": gecko["path"],
        "path_matches_adapter": PLANNED_PATH.endswith("/trades") and "pools/" in PLANNED_PATH,
        "authoritative_observation_timestamp": gecko["authoritative_observation_timestamp"],
        "timestamp_field": gecko["timestamp_field"],
        "liquidity_on_trades": False,
        "executable_quote": False,
        "fallback_provider": False,
        "solana_rpc": False,
    }


def select_tracked_trade(payload: Any, *, mint: str, pool: str, now=None) -> tuple[dict[str, Any] | None, str | None]:
    items = _trade_items(payload)
    if not items:
        return None, "NO_TRADES"
    now = as_utc(now) or utc_now()
    chosen: dict[str, Any] | None = None
    chosen_ts = None
    wrong_pool = False
    wrong_token = False
    wrong_orientation = False
    future = False
    missing_ts = False
    for item in items:
        reported = _pool_from_item(item)
        if reported and reported != pool:
            wrong_pool = True
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
        if not isinstance(attrs, dict):
            continue
        try:
            select_token_usd_price(attrs, mint)
        except TradeInspectError as exc:
            if exc.reason == "WRONG_TOKEN":
                wrong_token = True
            elif exc.reason in {"AMBIGUOUS_DIRECTION", "AMBIGUOUS_TOKEN_PRICE"}:
                wrong_orientation = True
            continue
        stamp = parse_block_timestamp(attrs.get("block_timestamp"))
        if stamp is None:
            missing_ts = True
            continue
        if stamp > now:
            future = True
            continue
        if chosen_ts is None or stamp > chosen_ts:
            chosen = item
            chosen_ts = stamp
    if chosen is None:
        if wrong_pool:
            return None, "PAIR_MISMATCH"
        if wrong_orientation:
            return None, "WRONG_ORIENTATION"
        if wrong_token:
            return None, "WRONG_TOKEN"
        if future:
            return None, "FUTURE_TIMESTAMP"
        if missing_ts:
            return None, "MISSING_TIMESTAMP"
        return None, "MISSING_TIMESTAMP"
    attrs = dict(chosen.get("attributes") or {})
    attrs["pool_address"] = pool
    return {**chosen, "attributes": attrs, "pool_address": pool}, None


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


def dispatch_live_get(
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


def _persist_trade(engine, trade: dict[str, Any], retrieved_at) -> dict[str, Any]:
    adapted = adapt_gecko_trade_payload(
        trade,
        token_mint=GATO_MINT,
        retrieved_at=retrieved_at,
        ingested_at=utc_now(),
        expected_pair=GATO_POOL,
        liquidity_usd=None,
    )
    attrs = trade.get("attributes") if isinstance(trade.get("attributes"), dict) else {}
    price_field = None
    try:
        price, price_field = select_token_usd_price(attrs, GATO_MINT)
        adapted["price_usd"] = float(price)
        adapted["raw_payload_reference"] = f"geckoterminal:{attrs.get('block_timestamp')}:{price_field}"
    except TradeInspectError:
        pass
    adapted["expected_mint"] = GATO_MINT
    adapted["expected_pair"] = GATO_POOL
    adapted["liquidity_usd"] = None
    stored = persist_observation(engine, adapted)
    stored["liquidity_usd"] = None
    attrs = attrs if isinstance(attrs, dict) else {}
    stored["trade_id"] = trade.get("id")
    stored["tx_hash"] = attrs.get("tx_hash")
    stored["kind"] = attrs.get("kind")
    stored["price_field"] = price_field
    persist_identity_observation(
        engine,
        {
            "token_mint": GATO_MINT,
            "pool_address": GATO_POOL,
            "dex": "geckoterminal",
            "evidence_source": "stage37_live_geckoterminal_trades",
            "observation_timestamp": stored.get("provider_observation_time"),
            "verification_status": "HISTORICAL_OBSERVATION",
            "notes": (
                "Stage 37 live Gecko trades GET. Liquidity not on trade payload (MISSING, not zero). "
                "Not current verification. Not an executable quote."
            ),
        },
    )
    return stored


def _stage34_budget() -> dict[str, Any]:
    path = isolated_stage34_ledger_path()
    if not path.exists():
        return {"present": False, "attempt_count": None, "remaining_unspent": True}
    ledger = IsolatedRequestLedger(path, max_attempts=2)
    record = ledger.load()
    return {
        "present": True,
        "attempt_count": int(record.get("attempt_count") or 0),
        "max_attempts": int(record.get("max_attempts") or 2),
        "remaining": ledger.remaining(),
        "remaining_unspent": True,
        "path": str(path),
    }


def _ledger_summary(path: Path, max_attempts: int = MAX_HTTP_GET_ATTEMPTS) -> dict[str, Any]:
    if not path.exists():
        return {"path": str(path), "present": False, "status": "EMPTY", "attempt_count": 0, "remaining": max_attempts}
    ledger = IsolatedRequestLedger(path, max_attempts=max_attempts)
    record = ledger.load()
    return {
        "path": str(path),
        "present": True,
        "status": record.get("status"),
        "attempt_count": int(record.get("attempt_count") or 0),
        "max_attempts": int(record.get("max_attempts") or max_attempts),
        "remaining": ledger.remaining(),
        "http_status": record.get("http_status"),
        "http_ok": record.get("http_ok"),
        "url": record.get("url"),
        "already_executed": int(record.get("attempt_count") or 0) > 0,
    }


def _existing_report(root: Path) -> dict[str, Any] | None:
    path = root / "report.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _public_observation(stored: dict[str, Any] | None) -> dict[str, Any] | None:
    if stored is None:
        return None
    return {
        "validation_status": stored.get("validation_status"),
        "observation_time_source": stored.get("observation_time_source"),
        "provider_observation_time": stored.get("provider_observation_time"),
        "provider_retrieved_at": stored.get("provider_retrieved_at"),
        "ingested_at": stored.get("ingested_at"),
        "price_usd": stored.get("price_usd"),
        "liquidity_usd": None if stored.get("liquidity_usd") is None else stored.get("liquidity_usd"),
        "liquidity_status": "MISSING" if stored.get("liquidity_usd") is None else "KNOWN",
        "volume_usd": stored.get("volume_usd"),
        "pair_address": stored.get("pair_address"),
        "provider_name": stored.get("provider_name"),
        "trade_id": stored.get("trade_id"),
        "tx_hash": stored.get("tx_hash"),
        "kind": stored.get("kind"),
        "reject_reasons": stored.get("reject_reasons"),
        "evidence_quality": stored.get("evidence_quality"),
        "eligible_for_provider_clock_backtest": stored.get("eligible_for_provider_clock_backtest"),
        "executable_quote": False,
        "observation_kind": stored.get("observation_kind") or "GENUINE_PROVIDER",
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
    return envelope


def run_stage37_gecko_observation(
    *,
    approval: str | None = None,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    transport: httpx.BaseTransport | None = None,
    allow_network: bool | None = None,
    interrupt_after_reserve: bool = False,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage37_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage37_db_path() if workdir is None else Path(workdir) / "stage37.db"
    ledger_path = isolated_stage37_ledger_path(root)
    url = planned_request_url()
    stage34 = _stage34_budget()

    session = open_readonly_catalog()
    try:
        identity = verify_gato_identity(session)
    finally:
        if session is not None:
            session.close()

    prior_report = _existing_report(root)
    ledger_summary = _ledger_summary(ledger_path)
    already_executed = bool(ledger_summary.get("already_executed"))
    prior_observation = None
    if isinstance(prior_report, dict):
        prior_observation = prior_report.get("observation") if isinstance(prior_report.get("observation"), dict) else None
    envelope: dict[str, Any] = {
        "stage": 37,
        "mode": "PAPER_ONLY",
        "authorization_status": AWAITING_LIVE_AUTHORIZATION,
        "approval_supplied": approval == LIVE_AUTHORIZATION,
        "required_confirmation": LIVE_AUTHORIZATION,
        "live_http_executed": False,
        "request_count": 0,
        "http_statuses": [],
        "dexscreener_get_executed": False,
        "stage34_remaining_get_spent": False,
        "stage34_ledger": stage34,
        "pool_liquidity_get_executed": False,
        "live_solana_rpc": False,
        "safety_preflight": safety,
        "token_pool_identity": identity,
        "endpoint_compatibility": endpoint_compatibility(),
        "planned_request": {
            "method": PLANNED_METHOD,
            "url": url,
            "path": PLANNED_PATH,
            "max_attempts": MAX_HTTP_GET_ATTEMPTS,
            "follow_redirects": FOLLOW_REDIRECTS,
            "retries": MAX_RETRIES,
            "provider": "geckoterminal",
        },
        "liquidity_policy": "MISSING_ON_TRADES_NOT_ZERO_FILLED",
        "liquidity_copied_from_dexscreener": False,
        "executable_quote": False,
        "trading_authorized": False,
        "orders_created": False,
        "scheduler_started": False,
        "isolated_database": str(db_path),
        "ledger_path": str(ledger_path),
        "catalog_before": before,
        "already_executed": already_executed,
        "repeat_request_suppressed": False,
        "existing_ledger": ledger_summary,
        "existing_evidence": {
            "report_present": prior_report is not None,
            "observation": prior_observation,
            "http_statuses": (prior_report or {}).get("http_statuses"),
            "request_count": (prior_report or {}).get("request_count"),
            "authorization_status": (prior_report or {}).get("authorization_status"),
            "note": (
                "Prior informal or official Stage 37 isolated evidence. "
                "Not a new HTTP GET. Not an executable quote."
            ),
        },
        "observation_kind_policy": {
            "mock_transport": "MOCK_TRANSPORT",
            "live_provider": "GENUINE_PROVIDER",
            "distinguishable": True,
        },
    }

    def _eligibility(obs: dict[str, Any] | None) -> dict[str, Any]:
        rows = [obs] if obs else []
        gate = historical_evaluation_gate(rows)
        return {
            **gate,
            "one_provider_timestamped_insufficient": True,
            "strategy_profitability_calculated": False,
            "historical_returns_calculated": False,
            "predictive_accuracy_calculated": False,
            "historical_identity_promoted_to_current_verification": False,
        }

    if approval != LIVE_AUTHORIZATION:
        envelope["stopped_reason"] = AWAITING_LIVE_AUTHORIZATION
        envelope["repeat_request_suppressed"] = already_executed
        envelope["observation"] = _public_observation(prior_observation) if prior_observation else None
        envelope["accepted"] = bool(prior_observation and prior_observation.get("validation_status") == "ACCEPTED")
        envelope["contract"] = (prior_report or {}).get("contract")
        envelope["coverage"] = (prior_report or {}).get("coverage")
        envelope["research_eligibility"] = _eligibility(prior_observation)
        envelope["http_statuses"] = list((prior_report or {}).get("http_statuses") or [])
        envelope["request_count"] = 0
        envelope["prior_http_request_count"] = int((prior_report or {}).get("request_count") or ledger_summary.get("attempt_count") or 0)
        envelope["stage34_ledger_after"] = _stage34_budget()
        return _finish(envelope, root, before)

    if already_executed:
        envelope["authorization_status"] = "AUTHORIZED_NOT_DISPATCHED"
        envelope["stopped_reason"] = "ALREADY_EXECUTED"
        envelope["repeat_request_suppressed"] = True
        envelope["live_http_executed"] = False
        envelope["request_count"] = 0
        envelope["prior_http_request_count"] = int(ledger_summary.get("attempt_count") or 0)
        envelope["http_statuses"] = list((prior_report or {}).get("http_statuses") or [])
        envelope["observation"] = _public_observation(prior_observation) if prior_observation else None
        envelope["accepted"] = bool(prior_observation and prior_observation.get("validation_status") == "ACCEPTED")
        envelope["contract"] = (prior_report or {}).get("contract")
        envelope["coverage"] = (prior_report or {}).get("coverage")
        envelope["research_eligibility"] = _eligibility(prior_observation)
        envelope["ledger"] = {k: v for k, v in ledger_summary.items()}
        envelope["stage34_ledger_after"] = _stage34_budget()
        return _finish(envelope, root, before)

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
    dispatch = dispatch_live_get(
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
        "redirect_location": dispatch.get("location"),
        "retries": 0,
        "automatic_retry": False,
        "interrupted": interrupt_after_reserve,
    }

    stored = None
    reject = None
    if dispatch.get("ok"):
        trade, reject = select_tracked_trade(dispatch.get("payload"), mint=GATO_MINT, pool=GATO_POOL)
        if reject:
            envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
            envelope["stopped_reason"] = reject
            envelope["accepted"] = False
            envelope["substituted_pool"] = False
        else:
            stored = _persist_trade(engine, trade, dispatch.get("retrieved_at"))
            stored["observation_kind"] = "MOCK_TRANSPORT" if transport is not None else "GENUINE_PROVIDER"
            if stored.get("validation_status") == "DUPLICATE":
                envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
                envelope["stopped_reason"] = "DUPLICATE"
                envelope["accepted"] = False
                envelope["substituted_pool"] = False
            else:
                contract = evaluate_against_contract({**stored, "expected_mint": GATO_MINT, "expected_pair": GATO_POOL})
                envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
                envelope["accepted"] = stored.get("validation_status") not in {"INVALID", "DUPLICATE"}
                envelope["stopped_reason"] = None
                envelope["substituted_pool"] = False
                envelope["contract"] = contract
    else:
        envelope["authorization_status"] = "AUTHORIZED_DISPATCHED" if dispatch.get("reserved") else "AUTHORIZED_NOT_DISPATCHED"
        envelope["stopped_reason"] = dispatch.get("stopped_reason")
        envelope["accepted"] = False

    envelope["observation"] = _public_observation(stored)
    envelope["pair_reject"] = reject
    envelope["coverage"] = coverage_from_isolated(engine)
    envelope["research_eligibility"] = _eligibility(stored)
    envelope["stage34_ledger_after"] = _stage34_budget()
    envelope["stage34_remaining_get_spent"] = False
    engine.dispose()
    return _finish(envelope, root, before)
