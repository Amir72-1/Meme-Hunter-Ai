"""Stage 38 second GeckoTerminal GATO trades GET. PAPER_ONLY.

Exactly one GET. No retries, no DexScreener, no pool-liquidity GET, no RPC.
Requires a provider timestamp strictly newer than Stage 37. Isolated Stage 38 DB only.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.geckoterminal_trades import (
    TradeInspectError,
    _trade_items,
    parse_block_timestamp,
    select_token_usd_price,
)
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage30_opportunity_audit import open_readonly_catalog
from app.services.stage31_observation_pipeline import (
    OBS_TABLE,
    adapt_gecko_trade_payload,
    coverage_from_isolated,
    isolated_engine,
    persist_identity_observation,
    persist_observation,
)
from app.services.stage33_observation_pilot import verify_gato_identity
from app.services.stage35_observation_quality import CLASS_PROVIDER
from app.services.stage36_provider_contract import evaluate_against_contract, historical_evaluation_gate
from app.services.stage37_gecko_observation import (
    FOLLOW_REDIRECTS,
    MAX_RETRIES,
    PLANNED_METHOD,
    PLANNED_PATH,
    _existing_report,
    _ledger_summary,
    _public_observation,
    _stage34_budget,
    dispatch_live_get,
    isolated_stage37_db_path,
    isolated_stage37_dir,
    isolated_stage37_ledger_path,
    planned_request_url,
    select_tracked_trade,
)
from app.timeutil import as_utc, utc_now

LIVE_AUTHORIZATION = "CONFIRM_STAGE38_GECKOTERMINAL_GATO_SECOND_OBSERVATION"
AWAITING_LIVE_AUTHORIZATION = "AWAITING_LIVE_AUTHORIZATION"
STOP = "STOP"
MAX_HTTP_GET_ATTEMPTS = 1
EXPECTED_STAGE37_PROVIDER_TS = datetime(2026, 11, 23, 13, 55, 15, tzinfo=timezone.utc)


def isolated_stage38_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage38_offline"


def isolated_stage38_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage38_dir()) / "stage38.db"


def isolated_stage38_ledger_path(root: Path | None = None) -> Path:
    return (root or isolated_stage38_dir()) / "request_ledger.json"


def parse_iso(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return as_utc(value)
    if not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        return as_utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def load_stage37_prior(*, report_path: Path, db_path: Path, ledger_path: Path | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {}
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
    obs = report.get("observation") if isinstance(report.get("observation"), dict) else {}
    evidence = report.get("existing_evidence") if isinstance(report.get("existing_evidence"), dict) else {}
    evidence_obs = evidence.get("observation") if isinstance(evidence.get("observation"), dict) else {}
    identity = report.get("token_pool_identity") if isinstance(report.get("token_pool_identity"), dict) else {}
    report_pool = str(obs.get("pair_address") or evidence_obs.get("pair_address") or identity.get("pool") or "")
    timestamps: list[datetime] = []
    rows: list[dict[str, Any]] = []
    if db_path.exists():
        engine = isolated_engine(db_path)
        try:
            with engine.connect() as conn:
                mapped = conn.execute(text(f"SELECT * FROM {OBS_TABLE} ORDER BY id")).mappings().all()
                rows = [dict(row) for row in mapped]
        finally:
            engine.dispose()
    for row in rows:
        stamp = parse_iso(row.get("provider_observation_time"))
        if stamp is not None:
            timestamps.append(stamp)
    for candidate in (obs.get("provider_observation_time"), evidence_obs.get("provider_observation_time")):
        report_ts = parse_iso(candidate)
        if report_ts is not None and all(report_ts != item for item in timestamps):
            timestamps.append(report_ts)
    db_pools = {str(row.get("pair_address") or "") for row in rows if row.get("pair_address")}
    pool_ok = report_pool == GATO_POOL and (not db_pools or db_pools <= {GATO_POOL})
    expected = EXPECTED_STAGE37_PROVIDER_TS
    matched = any(stamp == expected for stamp in timestamps)
    ledger = _ledger_summary(ledger_path or isolated_stage37_ledger_path())
    current_auth = report.get("authorization_status")
    prior_dispatch_auth = evidence.get("authorization_status")
    return {
        "report_path": str(report_path),
        "db_path": str(db_path),
        "report_present": report_path.exists(),
        "db_present": db_path.exists(),
        "report_pool": report_pool or None,
        "db_pools": sorted(db_pools),
        "pool_matches_tracked": pool_ok,
        "tracked_pool": GATO_POOL,
        "prior_provider_timestamps": [stamp.isoformat() for stamp in timestamps],
        "prior_count": len(timestamps),
        "expected_provider_timestamp": expected.isoformat().replace("+00:00", "Z"),
        "preserved_timestamp_matches_expected": matched,
        "stage37_accepted_observation": bool(
            (obs.get("validation_status") == "ACCEPTED") or (evidence_obs.get("validation_status") == "ACCEPTED") or report.get("accepted")
        ),
        "stage37_current_authorization_status": current_auth,
        "stage37_prior_dispatch_authorization_status": prior_dispatch_auth,
        "stage37_official_confirmation_supplied": bool(report.get("approval_supplied")),
        "stage37_official_confirmation_not_backdated": True,
        "stage37_classification": (report.get("contract") or {}).get("classification")
        or ((report.get("existing_evidence") or {}).get("observation") or {}).get("observation_time_source"),
        "stage37_ledger": ledger,
        "stage37_http_not_repeated": True,
        "stage37_price_usd": obs.get("price_usd") if obs.get("price_usd") is not None else evidence_obs.get("price_usd"),
        "stage37_trade_id": obs.get("trade_id") or evidence_obs.get("trade_id"),
        "stage37_liquidity_status": obs.get("liquidity_status") or evidence_obs.get("liquidity_status") or "MISSING",
        "note": (
            "Stage 37 isolated GET is preserved as historical evidence. "
            "Current Stage 37 authorization_status is not rewritten into official confirmation."
        ),
    }


def select_distinct_tracked_trade(
    payload: Any,
    *,
    mint: str,
    pool: str,
    prior_timestamps: list[datetime],
    now=None,
) -> tuple[dict[str, Any] | None, str | None]:
    items = _trade_items(payload)
    if not items:
        return None, "NO_TRADES"
    max_prior = None
    priors = [as_utc(item) for item in prior_timestamps if item is not None]
    if priors:
        max_prior = max(priors)
    newer: list[tuple[datetime, dict[str, Any]]] = []
    last_reject = None
    saw_valid_not_newer = False
    for item in items:
        one, why = select_tracked_trade({"data": [item]}, mint=mint, pool=pool, now=now)
        if one is None:
            last_reject = why or last_reject
            continue
        stamp = parse_block_timestamp((one.get("attributes") or {}).get("block_timestamp"))
        if stamp is None:
            last_reject = "MISSING_TIMESTAMP"
            continue
        stamp = as_utc(stamp)
        if max_prior is not None and stamp <= max_prior:
            saw_valid_not_newer = True
            continue
        newer.append((stamp, one))
    if newer:
        newer.sort(key=lambda item: item[0], reverse=True)
        return newer[0][1], None
    if saw_valid_not_newer:
        return None, "NO_NEW_OBSERVATION"
    if last_reject in {"PAIR_MISMATCH", "WRONG_TOKEN", "WRONG_ORIENTATION", "FUTURE_TIMESTAMP", "MISSING_TIMESTAMP"}:
        return None, last_reject
    return None, "NO_NEW_OBSERVATION"


def compare_stage37_stage38(prior: dict[str, Any], stored: dict[str, Any] | None) -> dict[str, Any]:
    s37_ts = parse_iso((prior.get("prior_provider_timestamps") or [None])[0] if prior.get("prior_provider_timestamps") else None)
    if prior.get("prior_provider_timestamps"):
        parsed = [parse_iso(item) for item in prior["prior_provider_timestamps"]]
        parsed = [item for item in parsed if item is not None]
        s37_ts = max(parsed) if parsed else None
    s38_ts = parse_iso((stored or {}).get("provider_observation_time")) if stored else None
    return {
        "stage37_provider_timestamp": s37_ts.isoformat() if s37_ts else None,
        "stage38_provider_timestamp": s38_ts.isoformat() if s38_ts else None,
        "stage37_trade_id": prior.get("stage37_trade_id"),
        "stage38_trade_id": (stored or {}).get("trade_id"),
        "stage37_price_usd": prior.get("stage37_price_usd"),
        "stage38_price_usd": (stored or {}).get("price_usd"),
        "pair_identity_match": (stored or {}).get("pair_address") == GATO_POOL if stored else prior.get("pool_matches_tracked"),
        "stage37_classification": prior.get("stage37_classification"),
        "stage38_classification": (stored or {}).get("observation_time_source"),
        "stage37_liquidity_status": prior.get("stage37_liquidity_status"),
        "stage38_liquidity_status": "MISSING" if stored is None or stored.get("liquidity_usd") is None else "KNOWN",
        "strictly_newer": bool(s37_ts and s38_ts and s38_ts > s37_ts),
        "trade_identifiers_distinct": bool(
            stored
            and prior.get("stage37_trade_id")
            and stored.get("trade_id")
            and prior.get("stage37_trade_id") != stored.get("trade_id")
        )
        if stored
        else False,
    }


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
            "evidence_source": "stage38_live_geckoterminal_trades",
            "observation_timestamp": stored.get("provider_observation_time"),
            "verification_status": "HISTORICAL_OBSERVATION",
            "notes": (
                "Stage 38 live Gecko trades GET. Distinct vs Stage 37. "
                "Liquidity MISSING unless independently verified. Not an executable quote."
            ),
        },
    )
    return stored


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


def _gate_rows(prior: dict[str, Any], stored: dict[str, Any] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for stamp_text in prior.get("prior_provider_timestamps") or []:
        stamp = parse_iso(stamp_text)
        if stamp is None:
            continue
        rows.append(
            {
                "token_mint": GATO_MINT,
                "pair_address": GATO_POOL,
                "provider_observation_time": stamp,
                "provider_retrieved_at": stamp,
                "ingested_at": stamp,
                "observation_time_source": "PROVIDER_TIMESTAMP",
                "price_usd": prior.get("stage37_price_usd"),
                "liquidity_usd": None,
                "expected_mint": GATO_MINT,
                "expected_pair": GATO_POOL,
                "validation_status": "ACCEPTED",
            }
        )
    if stored is not None:
        rows.append({**stored, "expected_mint": GATO_MINT, "expected_pair": GATO_POOL, "liquidity_usd": None})
    return rows


def run_stage38_gecko_observation(
    *,
    approval: str | None = None,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    transport: httpx.BaseTransport | None = None,
    allow_network: bool | None = None,
    interrupt_after_reserve: bool = False,
    stage37_report_path: Path | str | None = None,
    stage37_db_path: Path | str | None = None,
    stage37_ledger_path: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage38_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage38_db_path() if workdir is None else Path(workdir) / "stage38.db"
    ledger_path = isolated_stage38_ledger_path(root)
    prior = load_stage37_prior(
        report_path=Path(stage37_report_path) if stage37_report_path else isolated_stage37_dir() / "report.json",
        db_path=Path(stage37_db_path) if stage37_db_path else isolated_stage37_db_path(),
        ledger_path=Path(stage37_ledger_path) if stage37_ledger_path else isolated_stage37_ledger_path(),
    )

    session = open_readonly_catalog()
    try:
        identity = verify_gato_identity(session)
    finally:
        if session is not None:
            session.close()

    prior_report = _existing_report(root)
    ledger_summary = _ledger_summary(ledger_path, max_attempts=MAX_HTTP_GET_ATTEMPTS)
    already_executed = bool(ledger_summary.get("already_executed"))
    prior_observation = None
    if isinstance(prior_report, dict) and isinstance(prior_report.get("observation"), dict):
        prior_observation = prior_report.get("observation")

    envelope: dict[str, Any] = {
        "stage": 38,
        "mode": "PAPER_ONLY",
        "authorization_status": AWAITING_LIVE_AUTHORIZATION,
        "approval_supplied": approval == LIVE_AUTHORIZATION,
        "required_confirmation": LIVE_AUTHORIZATION,
        "live_http_executed": False,
        "request_count": 0,
        "http_statuses": [],
        "dexscreener_get_executed": False,
        "stage34_remaining_get_spent": False,
        "stage34_ledger": _stage34_budget(),
        "pool_liquidity_get_executed": False,
        "live_solana_rpc": False,
        "safety_preflight": safety,
        "token_pool_identity": identity,
        "stage37_prior": prior,
        "planned_request": {
            "method": PLANNED_METHOD,
            "url": planned_request_url(),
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
        "distinct_provider_timestamp": None,
        "sufficient_for_strategy_backtest": False,
        "already_executed": already_executed,
        "repeat_request_suppressed": False,
        "existing_ledger": ledger_summary,
        "existing_evidence": {
            "report_present": prior_report is not None,
            "observation": prior_observation,
            "http_statuses": (prior_report or {}).get("http_statuses"),
            "request_count": (prior_report or {}).get("request_count"),
            "authorization_status": (prior_report or {}).get("authorization_status"),
            "note": "Prior informal or official Stage 38 isolated evidence. Not a new HTTP GET.",
        },
    }

    def _attach_preserved(status: str, reason: str) -> dict[str, Any]:
        envelope["authorization_status"] = status
        envelope["stopped_reason"] = reason
        envelope["repeat_request_suppressed"] = already_executed
        envelope["live_http_executed"] = False
        envelope["request_count"] = 0
        envelope["prior_http_request_count"] = int(ledger_summary.get("attempt_count") or 0)
        envelope["http_statuses"] = list((prior_report or {}).get("http_statuses") or [])
        envelope["observation"] = _public_observation(prior_observation) if prior_observation else None
        envelope["accepted"] = bool(prior_observation and prior_observation.get("validation_status") == "ACCEPTED")
        envelope["contract"] = (prior_report or {}).get("contract")
        envelope["coverage"] = (prior_report or {}).get("coverage")
        envelope["comparison"] = (prior_report or {}).get("comparison") or compare_stage37_stage38(prior, prior_observation)
        envelope["distinct_provider_timestamp"] = bool((envelope["comparison"] or {}).get("strictly_newer"))
        rows = _gate_rows(prior, prior_observation)
        gate = historical_evaluation_gate(rows)
        envelope["stage30_gate"] = {
            "provider_timestamped_count": gate["provider_timestamped_count"],
            "necessary_two_provider_timestamped": gate["necessary_two_provider_timestamped"],
            "sufficient_for_strategy_backtest": False,
            "stage30_eligible": gate["stage30_eligible"],
            "invented_returns": False,
        }
        envelope["two_provider_timestamped_necessary"] = gate["necessary_two_provider_timestamped"]
        envelope["research_eligibility"] = {
            **gate,
            "sufficient_for_strategy_backtest": False,
            "strategy_profitability_calculated": False,
            "predictive_accuracy_calculated": False,
        }
        envelope["stage34_ledger_after"] = _stage34_budget()
        envelope["stage34_remaining_get_spent"] = False
        return _finish(envelope, root, before)

    if approval != LIVE_AUTHORIZATION:
        return _attach_preserved(AWAITING_LIVE_AUTHORIZATION, AWAITING_LIVE_AUTHORIZATION)
    if already_executed:
        return _attach_preserved("AUTHORIZED_NOT_DISPATCHED", "ALREADY_EXECUTED")
    if not safety["ok"]:
        envelope["authorization_status"] = "PREFLIGHT_FAILED"
        envelope["stopped_reason"] = "PREFLIGHT_FAILED"
        return _finish(envelope, root, before)
    if not identity.get("identity_ok") or not prior.get("pool_matches_tracked"):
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
    prior_dt = [parse_iso(item) for item in prior.get("prior_provider_timestamps") or []]
    prior_dt = [item for item in prior_dt if item is not None]
    if dispatch.get("ok"):
        trade, reject = select_distinct_tracked_trade(
            dispatch.get("payload"),
            mint=GATO_MINT,
            pool=GATO_POOL,
            prior_timestamps=prior_dt,
        )
        if reject:
            envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
            envelope["stopped_reason"] = reject
            envelope["accepted"] = False
            envelope["substituted_pool"] = False
            envelope["distinct_provider_timestamp"] = False
        else:
            stored = _persist_trade(engine, trade, dispatch.get("retrieved_at"))
            stored["observation_kind"] = "MOCK_TRANSPORT" if transport is not None else "GENUINE_PROVIDER"
            stored["liquidity_usd"] = None
            if stored.get("validation_status") == "DUPLICATE":
                envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
                envelope["stopped_reason"] = "DUPLICATE"
                envelope["accepted"] = False
                envelope["substituted_pool"] = False
                envelope["distinct_provider_timestamp"] = False
            else:
                contract = evaluate_against_contract(
                    {**stored, "expected_mint": GATO_MINT, "expected_pair": GATO_POOL, "liquidity_usd": None}
                )
                envelope["authorization_status"] = "AUTHORIZED_DISPATCHED"
                envelope["accepted"] = stored.get("validation_status") != "INVALID" and contract.get("classification") == CLASS_PROVIDER
                envelope["stopped_reason"] = None if envelope["accepted"] else "CONTRACT_REJECTED"
                envelope["substituted_pool"] = False
                envelope["distinct_provider_timestamp"] = True
                envelope["contract"] = contract
    else:
        envelope["authorization_status"] = "AUTHORIZED_DISPATCHED" if dispatch.get("reserved") else "AUTHORIZED_NOT_DISPATCHED"
        envelope["stopped_reason"] = dispatch.get("stopped_reason")
        envelope["accepted"] = False

    gate = historical_evaluation_gate(_gate_rows(prior, stored))
    envelope["stage30_gate"] = {
        "provider_timestamped_count": gate["provider_timestamped_count"],
        "necessary_two_provider_timestamped": gate["necessary_two_provider_timestamped"],
        "sufficient_for_strategy_backtest": False,
        "stage30_eligible": gate["stage30_eligible"],
        "invented_returns": False,
    }
    envelope["two_provider_timestamped_necessary"] = gate["necessary_two_provider_timestamped"]
    envelope["research_eligibility"] = {
        **gate,
        "sufficient_for_strategy_backtest": False,
        "strategy_profitability_calculated": False,
        "predictive_accuracy_calculated": False,
    }
    envelope["observation"] = _public_observation(stored)
    envelope["comparison"] = compare_stage37_stage38(prior, stored)
    envelope["pair_reject"] = reject
    envelope["coverage"] = coverage_from_isolated(engine)
    envelope["stage34_ledger_after"] = _stage34_budget()
    envelope["stage34_remaining_get_spent"] = False
    engine.dispose()
    return _finish(envelope, root, before)
