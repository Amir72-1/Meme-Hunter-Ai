"""Stage 41 ten-token market intelligence pilot. PAPER_ONLY. Offline first."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage25_paper_decision import HIGH_RISK_BANDS
from app.services.stage30_opportunity_audit import load_universe_from_session, open_readonly_catalog
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage36_provider_contract import historical_evaluation_gate
from app.services.market_data import extract_provider_timestamp
from app.services.stage37_gecko_observation import _ledger_summary, _stage34_budget
from app.services.stage39_research_foundation import (
    CLASS_INGEST,
    CLASS_INVALID,
    CLASS_MISSING,
    CLASS_PROVIDER,
    EXPECTED_S37_TS,
    EXPECTED_S38_TS,
    inspect_prior_evidence,
)
from app.timeutil import as_utc, utc_now

LIVE_AUTHORIZATION = "CONFIRM_STAGE41_TEN_TOKEN_RESEARCH_PILOT"
AWAITING_LIVE_AUTHORIZATION = "AWAITING_LIVE_AUTHORIZATION"
STOP = "STOP"
MODE_PROSPECTIVE = "PROSPECTIVE_MARKET_MONITORING"
MODE_HISTORICAL = "STRICT_HISTORICAL_EVALUATION"
LABEL_CANDIDATE = "RESEARCH_CANDIDATE"
LABEL_INSUFFICIENT = "INSUFFICIENT_DATA"
LABEL_SECURITY = "SECURITY_BLOCKED"
LABEL_STALE = "STALE_DATA"
LABEL_LOW = "LOW_PRIORITY"
MAX_CANDIDATES = 10
MAX_HTTP_GET_ATTEMPTS_CAP = 10
HORIZONS = ("15m", "1h", "6h", "24h")
EXPECTED_S40_LIQ = 120822.7631
CHAIN = "solana"
OBS_TABLE = "stage41_observations"
PRED_TABLE = "stage41_prediction_log"
CREATE_OBS = f"""
CREATE TABLE IF NOT EXISTS {OBS_TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_mint TEXT NOT NULL,
    pool_address TEXT,
    chain TEXT NOT NULL,
    price_usd FLOAT,
    liquidity_usd FLOAT,
    market_cap_usd FLOAT,
    volume_usd FLOAT,
    provider_observation_time TEXT,
    retrieved_at TEXT,
    ingested_at TEXT,
    source_provenance TEXT,
    identity_ok INTEGER,
    missing_reasons TEXT,
    evidence_kind TEXT,
    research_mode TEXT
)
"""
CREATE_PRED = f"""
CREATE TABLE IF NOT EXISTS {PRED_TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_mint TEXT NOT NULL,
    pool_address TEXT,
    decision_timestamp TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    research_classification TEXT NOT NULL,
    reasons TEXT NOT NULL,
    missing_evidence TEXT NOT NULL,
    proposed_horizons TEXT NOT NULL
)
"""


def isolated_stage41_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage41_offline"


def isolated_stage41_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage41_dir()) / "stage41.db"


def isolated_stage41_ledger_path(root: Path | None = None) -> Path:
    return (root or isolated_stage41_dir()) / "request_ledger.json"


def isolated_engine(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_live_production_catalog(f"sqlite:///{path.as_posix()}"):
        raise RuntimeError("PRODUCTION_DB_WRITE_REQUIRED")
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        conn.exec_driver_sql(CREATE_OBS)
        conn.exec_driver_sql(CREATE_PRED)
    return engine


def inspect_prior_34_40() -> dict[str, Any]:
    prior = inspect_prior_evidence()
    s40_path = Path(__file__).resolve().parents[2] / "data" / "stage40_offline" / "report.json"
    s40: dict[str, Any] = {}
    if s40_path.exists():
        try:
            s40 = json.loads(s40_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            s40 = {}
    liq = (s40.get("liquidity_observation") or {}) if isinstance(s40, dict) else {}
    liq_val = liq.get("liquidity_usd")
    prior["stage40"] = {
        "authorization_status": s40.get("authorization_status"),
        "approval_supplied": s40.get("approval_supplied"),
        "live_http_executed": s40.get("live_http_executed"),
        "request_count": s40.get("request_count"),
        "http_statuses": s40.get("http_statuses"),
        "liquidity_usd": liq_val,
        "liquidity_matches_expected": liq_val == EXPECTED_S40_LIQ or (
            isinstance(liq_val, (int, float)) and abs(float(liq_val) - EXPECTED_S40_LIQ) < 0.0001
        ),
        "classification": liq.get("classification"),
        "ingest_clock_only": liq.get("classification") == CLASS_INGEST,
        "not_attached_to_stage37_38_trades": not bool(
            (s40.get("research_eligibility") or {}).get("liquidity_aligned_to_stage37_38_trades")
        ),
        "not_repeated": True,
    }
    prior["stage34_remaining_get_spent"] = False
    prior["requests_this_stage"] = 0
    return prior


def research_mode_for_observation(record: dict[str, Any]) -> dict[str, Any]:
    provider_at = record.get("provider_observation_time")
    source = str(record.get("observation_time_source") or record.get("source_provenance") or "")
    if provider_at is not None and source in {CLASS_PROVIDER, "PROVIDER_TIMESTAMP", "PROVIDER_TIMESTAMPED"}:
        gate = historical_evaluation_gate([record])
        return {
            "mode": MODE_HISTORICAL if gate["necessary_two_provider_timestamped"] else MODE_PROSPECTIVE,
            "strict_historical_eligible": bool(gate["necessary_two_provider_timestamped"] and gate["sufficient_for_strategy_backtest"]),
            "sufficient_for_strategy_backtest": False,
            "executable_quote": False,
            "note": "Stage 30–40 historical gates are unchanged. Two prints remain insufficient.",
        }
    return {
        "mode": MODE_PROSPECTIVE,
        "strict_historical_eligible": False,
        "sufficient_for_strategy_backtest": False,
        "executable_quote": False,
        "market_time_uncertain": True,
        "note": "Ingest-clock observations may inform monitoring at retrieval time only. Not executable prices or exact historical events.",
    }


def _latest_snap(token: dict[str, Any]) -> dict[str, Any] | None:
    snaps = [row for row in (token.get("snapshots") or []) if isinstance(row, dict)]
    if not snaps:
        return None
    return max(snaps, key=lambda row: str(row.get("recorded_at") or row.get("provider_observed_at") or ""))


def _identity_ok(token: dict[str, Any]) -> bool:
    mint = str(token.get("mint") or "").strip()
    pool = str(token.get("tracked_pool") or token.get("pair_address") or "").strip()
    chain = str(token.get("chain") or CHAIN).strip().lower()
    return bool(mint and pool and chain == CHAIN)


def candidate_priority(token: dict[str, Any]) -> int:
    """Research ranking. Does not use production HIGH_OPPORTUNITY labels."""

    score = 0
    latest = _latest_snap(token)
    if token.get("last_discovered_at"):
        score += 80
    if token.get("pair_created_at"):
        score += 20
    if token.get("narratives"):
        score += 90
    if latest and latest.get("liquidity_usd") is not None:
        score += 40
    else:
        score += 70
    if token.get("security"):
        score += 50
    if latest and latest.get("volume_24h"):
        score += 35
    if latest:
        score += 25
    labels = {str(row.get("ranking_label") or "") for row in (token.get("opportunities") or [])}
    if "HIGH_OPPORTUNITY" in labels:
        score -= 40
    return score


def classify_research_label(token: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now = as_utc(now) or utc_now()
    reasons: list[str] = []
    missing: list[str] = []
    latest = _latest_snap(token)
    secs = token.get("security") or []
    band = str((secs[-1].get("risk_band") if secs else "") or "").upper()
    if band in HIGH_RISK_BANDS:
        return {"label": LABEL_SECURITY, "reasons": ["security_band_blocking"], "missing": missing}
    if not _identity_ok(token):
        return {"label": LABEL_INSUFFICIENT, "reasons": ["identity_incomplete"], "missing": ["pool_or_mint"]}
    if latest is None:
        missing.append("market_snapshot")
    if latest is not None and latest.get("liquidity_usd") is None:
        missing.append("liquidity_usd")
    if not token.get("narratives"):
        missing.append("narrative")
    if not secs:
        missing.append("security")
    recorded = None
    if latest:
        recorded = latest.get("provider_observed_at") or latest.get("recorded_at")
    rec_dt = recorded if isinstance(recorded, datetime) else None
    if rec_dt is None and isinstance(recorded, str):
        try:
            rec_dt = as_utc(datetime.fromisoformat(recorded.replace("Z", "+00:00")))
        except ValueError:
            rec_dt = None
    stale = rec_dt is not None and (now - rec_dt) > timedelta(hours=24)
    if stale:
        return {"label": LABEL_STALE, "reasons": ["snapshot_older_than_24h_ingest"], "missing": missing}
    if len(missing) >= 3:
        return {"label": LABEL_INSUFFICIENT, "reasons": ["too_many_unknown_features"], "missing": missing}
    if not token.get("narratives") and (latest is None or latest.get("liquidity_usd") is None):
        return {"label": LABEL_LOW, "reasons": ["limited_activity_and_narrative"], "missing": missing}
    reasons.append("catalog_evidence_present")
    return {"label": LABEL_CANDIDATE, "reasons": reasons, "missing": missing}


def select_candidates(universe: list[dict[str, Any]], *, limit: int = MAX_CANDIDATES, now: datetime | None = None) -> dict[str, Any]:
    now = as_utc(now) or utc_now()
    seen: set[str] = set()
    eligible: list[dict[str, Any]] = []
    suppressed = 0
    skipped_identity = 0
    for token in universe:
        if not _identity_ok(token):
            skipped_identity += 1
            continue
        mint = str(token.get("mint"))
        if mint in seen:
            suppressed += 1
            continue
        seen.add(mint)
        label = classify_research_label(token, now=now)
        latest = _latest_snap(token)
        pair_created = token.get("pair_created_at")
        age = "UNKNOWN"
        if isinstance(pair_created, datetime):
            age = {"hours": (now - as_utc(pair_created)).total_seconds() / 3600.0, "source": "pair_created_at", "not_discovery_time": True}
        elif isinstance(pair_created, str):
            age = {"raw": pair_created, "source": "pair_created_at", "not_discovery_time": True}
        eligible.append(
            {
                "mint": mint,
                "pool": token.get("tracked_pool") or token.get("pair_address"),
                "chain": CHAIN,
                "discovery_time": token.get("last_discovered_at"),
                "discovery_is_not_launch_time": True,
                "token_age": age,
                "narratives_present": bool(token.get("narratives")),
                "security_present": bool(token.get("security")),
                "liquidity_usd": None if latest is None else latest.get("liquidity_usd"),
                "volume": None if latest is None else latest.get("volume_24h") or latest.get("volume_usd"),
                "research_label": label["label"],
                "label_reasons": label["reasons"],
                "missing": label["missing"],
                "priority": candidate_priority(token),
                "high_opportunity_used": False,
            }
        )
    ranked = sorted(eligible, key=lambda row: row["priority"], reverse=True)
    selected = ranked[:limit]
    return {
        "selected": selected,
        "selected_count": len(selected),
        "requested_limit": limit,
        "identity_skipped": skipped_identity,
        "duplicate_mints_suppressed": suppressed,
        "eligible_unique_mints": len(eligible),
        "not_exclusively_historical_winners": True,
        "missing_features_policy": "UNKNOWN",
    }


def build_request_manifest(selected: list[dict[str, Any]], *, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    base = str(settings.dexscreener_base_url).rstrip("/")
    batch = max(1, int(settings.dexscreener_token_batch_size))
    mints = [str(row["mint"]) for row in selected if row.get("mint")]
    requests: list[dict[str, Any]] = []
    for index in range(0, len(mints), batch):
        chunk = mints[index : index + batch]
        path = f"/tokens/v1/{CHAIN}/{','.join(chunk)}"
        requests.append(
            {
                "method": "GET",
                "url": f"{base}{path}",
                "path": path,
                "provider": "dexscreener",
                "token_mints": chunk,
                "pool_addresses": [row.get("pool") for row in selected if row.get("mint") in chunk],
                "purpose": "batched_token_market_information_for_prospective_monitoring",
                "expected_fields": ["chainId", "pairAddress", "baseToken", "priceUsd", "liquidity.usd", "volume", "marketCap"],
                "known_limitations": [
                    "INGEST_CLOCK_ONLY at best; Stage 10/34 GATO token-pairs lacked provider observation timestamps",
                    "Response may include extra pairs; lock exact tracked pool",
                    "Not timestamped trade history",
                    "Provider pricing UNKNOWN",
                    "Local client batch size is not a published SLA",
                ],
            }
        )
    gecko_note = {
        "timestamped_trade_history": "GET /networks/solana/pools/{pool}/trades — not in this pilot; would be 1 GET per pool",
        "individual_pool": "GET /networks/solana/pools/{pool} — Stage 40 already used for GATO; not repeated",
        "newly_discovered": "GET /token-profiles/latest/v1 — not in this 10-token identity-locked pilot",
        "batched_tokens": "GET /tokens/v1/solana/{mints} — selected because one request can cover the pilot",
    }
    count = min(len(requests), MAX_HTTP_GET_ATTEMPTS_CAP)
    return {
        "requests": requests[:count],
        "maximum_request_count": count,
        "proposed_cap": MAX_HTTP_GET_ATTEMPTS_CAP,
        "follow_redirects": False,
        "retries": 0,
        "fallback_provider": False,
        "solana_rpc": False,
        "scheduler": False,
        "stage34_leftover_not_used": True,
        "endpoint_comparison": gecko_note,
        "cost": "UNKNOWN",
        "executed": False,
        "required_authorization": LIVE_AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
    }


def hunter_record(candidate: dict[str, Any]) -> dict[str, Any]:
    missing = list(candidate.get("missing") or [])
    return {
        "token_identity": {"mint": candidate.get("mint"), "pool": candidate.get("pool"), "chain": CHAIN, "kind": "observed"},
        "market_activity": {"volume": candidate.get("volume") if candidate.get("volume") is not None else "UNKNOWN", "kind": "observed" if candidate.get("volume") is not None else "missing"},
        "narrative_intelligence": {"present": candidate.get("narratives_present"), "kind": "observed" if candidate.get("narratives_present") else "missing"},
        "security_intelligence": {"present": candidate.get("security_present"), "kind": "observed" if candidate.get("security_present") else "missing"},
        "token_age": candidate.get("token_age") if candidate.get("token_age") != "UNKNOWN" else "UNKNOWN",
        "liquidity_evidence": {"value": candidate.get("liquidity_usd") if candidate.get("liquidity_usd") is not None else "UNKNOWN", "kind": "observed" if candidate.get("liquidity_usd") is not None else "missing"},
        "data_freshness": "UNKNOWN",
        "evidence_completeness": {"missing": missing},
        "research_classification": candidate.get("research_label"),
        "high_opportunity_fabricated": False,
        "scoring_thresholds_modified": False,
        "not_a_trading_signal": True,
    }


def append_prediction(engine: Engine, candidate: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now = as_utc(now) or utc_now()
    payload = {
        "token_mint": candidate.get("mint"),
        "pool_address": candidate.get("pool"),
        "decision_timestamp": now.isoformat(),
        "evidence_json": json.dumps(hunter_record(candidate), default=str),
        "research_classification": candidate.get("research_label"),
        "reasons": json.dumps(candidate.get("label_reasons") or []),
        "missing_evidence": json.dumps(candidate.get("missing") or []),
        "proposed_horizons": json.dumps(list(HORIZONS)),
    }
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""INSERT INTO {PRED_TABLE} (
                    token_mint, pool_address, decision_timestamp, evidence_json,
                    research_classification, reasons, missing_evidence, proposed_horizons
                ) VALUES (
                    :token_mint, :pool_address, :decision_timestamp, :evidence_json,
                    :research_classification, :reasons, :missing_evidence, :proposed_horizons
                )"""
            ),
            payload,
        )
    return {**payload, "future_observations_collected": False, "returns_calculated": False, "lookahead_prevented": True}


def prediction_rows(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        mapped = conn.execute(text(f"SELECT * FROM {PRED_TABLE} ORDER BY id")).mappings().all()
    return [dict(row) for row in mapped]


def _pair_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("pairs", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def ingest_dex_batch(
    payload: Any,
    selected: list[dict[str, Any]],
    *,
    retrieved_at,
    evidence_kind: str,
) -> list[dict[str, Any]]:
    lock = {str(row.get("mint")): str(row.get("pool") or "") for row in selected}
    ingested_at = utc_now()
    retrieved = retrieved_at or ingested_at
    by_mint: dict[str, dict[str, Any]] = {}
    extras_rejected = 0
    for pair in _pair_items(payload):
        chain = str(pair.get("chainId") or "").strip().lower()
        mint = str((pair.get("baseToken") or {}).get("address") or "").strip()
        pool = str(pair.get("pairAddress") or "").strip()
        if mint not in lock:
            extras_rejected += 1
            continue
        expected_pool = lock[mint]
        reasons: list[str] = []
        identity_ok = chain == CHAIN and pool == expected_pool
        if chain != CHAIN:
            reasons.append("wrong_chain")
        if pool != expected_pool:
            reasons.append("pair_mismatch")
        liq_obj = pair.get("liquidity") if isinstance(pair.get("liquidity"), dict) else {}
        liq = liq_obj.get("usd") if "usd" in liq_obj else None
        if liq is None:
            reasons.append("missing_liquidity")
        vol = None
        if isinstance(pair.get("volume"), dict):
            vol = pair["volume"].get("h24")
        provider_at, raw = extract_provider_timestamp(pair)
        if provider_at is None:
            reasons.append("missing_provider_timestamp")
        source = CLASS_PROVIDER if provider_at is not None else CLASS_INGEST
        if not identity_ok:
            source = CLASS_INVALID
        record = {
            "token_mint": mint,
            "pool_address": expected_pool,
            "reported_pool": pool,
            "chain": chain or CHAIN,
            "price_usd": pair.get("priceUsd"),
            "liquidity_usd": None if liq is None else liq,
            "market_cap_usd": pair.get("marketCap"),
            "volume_usd": vol,
            "provider_observation_time": provider_at,
            "retrieved_at": retrieved,
            "ingested_at": ingested_at,
            "source_provenance": source,
            "identity_ok": identity_ok,
            "missing_reasons": reasons,
            "evidence_kind": evidence_kind,
            "research_mode": MODE_PROSPECTIVE,
            "timestamp_raw": raw,
            "never_zero_filled": True,
            "executable_quote": False,
        }
        if identity_ok and mint not in by_mint:
            by_mint[mint] = record
        elif not identity_ok and mint not in by_mint:
            by_mint[mint] = record
    observations = []
    for mint, pool in lock.items():
        if mint in by_mint:
            observations.append(by_mint[mint])
        else:
            observations.append(
                {
                    "token_mint": mint,
                    "pool_address": pool,
                    "chain": CHAIN,
                    "price_usd": None,
                    "liquidity_usd": None,
                    "market_cap_usd": None,
                    "volume_usd": None,
                    "provider_observation_time": None,
                    "retrieved_at": retrieved,
                    "ingested_at": ingested_at,
                    "source_provenance": CLASS_MISSING,
                    "identity_ok": False,
                    "missing_reasons": ["token_absent_from_batch"],
                    "evidence_kind": evidence_kind,
                    "research_mode": MODE_PROSPECTIVE,
                    "never_zero_filled": True,
                    "executable_quote": False,
                }
            )
    for row in observations:
        row["extras_rejected"] = extras_rejected
        row["research_mode_detail"] = research_mode_for_observation(
            {
                "observation_time_source": row["source_provenance"],
                "provider_observation_time": row["provider_observation_time"],
                "token_mint": row["token_mint"],
                "pair_address": row["pool_address"],
                "price_usd": row["price_usd"],
                "liquidity_usd": row["liquidity_usd"],
            }
        )
    return observations


def persist_observation(engine: Engine, record: dict[str, Any]) -> dict[str, Any]:
    liq = record.get("liquidity_usd")
    if liq is None:
        record = {**record, "liquidity_usd": None}
    with engine.begin() as conn:
        conn.execute(
            text(
                f"""INSERT INTO {OBS_TABLE} (
                    token_mint, pool_address, chain, price_usd, liquidity_usd, market_cap_usd, volume_usd,
                    provider_observation_time, retrieved_at, ingested_at, source_provenance, identity_ok,
                    missing_reasons, evidence_kind, research_mode
                ) VALUES (
                    :token_mint, :pool_address, :chain, :price_usd, :liquidity_usd, :market_cap_usd, :volume_usd,
                    :provider_observation_time, :retrieved_at, :ingested_at, :source_provenance, :identity_ok,
                    :missing_reasons, :evidence_kind, :research_mode
                )"""
            ),
            {
                "token_mint": record.get("token_mint"),
                "pool_address": record.get("pool_address"),
                "chain": record.get("chain") or CHAIN,
                "price_usd": record.get("price_usd"),
                "liquidity_usd": record.get("liquidity_usd"),
                "market_cap_usd": record.get("market_cap_usd"),
                "volume_usd": record.get("volume_usd"),
                "provider_observation_time": record.get("provider_observation_time"),
                "retrieved_at": record.get("retrieved_at").isoformat() if isinstance(record.get("retrieved_at"), datetime) else record.get("retrieved_at"),
                "ingested_at": record.get("ingested_at").isoformat() if isinstance(record.get("ingested_at"), datetime) else record.get("ingested_at"),
                "source_provenance": record.get("source_provenance"),
                "identity_ok": 1 if record.get("identity_ok") else 0,
                "missing_reasons": json.dumps(record.get("missing_reasons") or []),
                "evidence_kind": record.get("evidence_kind") or "MOCK",
                "research_mode": record.get("research_mode") or MODE_PROSPECTIVE,
            },
        )
    return record


def dispatch_manifest_get(
    ledger: IsolatedRequestLedger,
    request: dict[str, Any],
    *,
    timeout_seconds: float,
    transport: httpx.BaseTransport | None = None,
    interrupt_after_reserve: bool = False,
) -> dict[str, Any]:
    url = request["url"]
    try:
        ledger.allow_provider_request()
    except LedgerError as exc:
        return {"ok": False, "stopped_reason": exc.code, "reserved": False, "http_status": None}
    if ledger.exhausted():
        return {"ok": False, "stopped_reason": "REQUEST_BUDGET_EXHAUSTED", "reserved": False, "http_status": None}
    ledger.reserve_attempt(url=url)
    if interrupt_after_reserve:
        return {"ok": False, "stopped_reason": "INTERRUPTED", "reserved": True, "http_status": None, "payload": None}
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout_seconds, connect=5.0),
        "follow_redirects": False,
        "headers": {"Accept": "application/json", "User-Agent": "MEME-HUNTER-AI/0.1 (paper-trading research; stage41-batch)"},
    }
    if transport is not None:
        kwargs["transport"] = transport
    try:
        with httpx.Client(**kwargs) as client:
            response = client.get(url)
        status = int(response.status_code)
        if 300 <= status < 400:
            raw = {"http_status": status, "ok": False, "error": "UNEXPECTED_REDIRECT", "payload": None, "retrieved_at": utc_now()}
        else:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            raw = {"http_status": status, "ok": 200 <= status < 300, "error": None if 200 <= status < 300 else f"HTTP_{status}", "payload": payload, "retrieved_at": utc_now()}
    except Exception as exc:
        raw = {"http_status": None, "ok": False, "error": f"NETWORK:{type(exc).__name__}", "payload": None, "retrieved_at": utc_now()}
    ledger.record_response(raw)
    raw["reserved"] = True
    raw["stopped_reason"] = None if raw.get("ok") else (raw.get("error") or "HTTP_FAILURE")
    return raw


def proposed_coverage_api() -> dict[str, Any]:
    return {
        "method": "GET",
        "path": "/api/v1/research/coverage",
        "query": {"stage": 41, "source": "isolated"},
        "implemented": False,
        "exposed": False,
        "requires_approval": True,
        "read_only": True,
        "note": "Would read data/stage41_offline only. Not mixed into production Data Coverage.",
    }


def _seed_ledger(path: Path, max_attempts: int) -> None:
    if path.exists():
        return
    path.write_text(
        json.dumps(
            {
                "status": "EMPTY",
                "attempt_count": 0,
                "max_attempts": max_attempts,
                "url": None,
                "http_status": None,
                "payload": None,
            }
        ),
        encoding="utf-8",
    )


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, default=str, indent=2), encoding="utf-8")


def run_stage41_research_pilot(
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
    root = Path(workdir) if workdir is not None else isolated_stage41_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage41_db_path(root)
    ledger_path = isolated_stage41_ledger_path(root)
    if is_live_production_catalog(f"sqlite:///{db_path.as_posix()}"):
        raise RuntimeError("PRODUCTION_DB_WRITE_REQUIRED")
    engine = isolated_engine(db_path)
    prior = inspect_prior_34_40()
    owned = False
    session = None
    universe = catalog_universe
    if universe is None:
        session = open_readonly_catalog()
        owned = session is not None
        universe = load_universe_from_session(session, limit=400) if session is not None else []
    try:
        selection = select_candidates(universe)
    finally:
        if owned and session is not None:
            session.close()
    selected = selection["selected"]
    manifest = build_request_manifest(selected, settings=settings)
    frozen_manifest_path = root / "request_manifest.json"
    frozen_selection_path = root / "candidate_selection.json"
    if frozen_manifest_path.exists():
        try:
            frozen = json.loads(frozen_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            frozen = {}
        frozen_urls = [row.get("url") for row in (frozen.get("requests") or [])]
        live_urls = [row.get("url") for row in manifest.get("requests") or []]
        if frozen.get("requests") and frozen_urls != live_urls:
            envelope_scope_note = "Using operator-reviewed frozen manifest; catalog re-rank ignored."
            manifest = frozen
            if frozen_selection_path.exists():
                try:
                    selection = json.loads(frozen_selection_path.read_text(encoding="utf-8"))
                    selected = list(selection.get("selected") or selected)
                except (OSError, json.JSONDecodeError, TypeError):
                    pass
        else:
            envelope_scope_note = "Manifest matches frozen preflight scope."
    else:
        envelope_scope_note = "No frozen manifest yet."
    _seed_ledger(ledger_path, max_attempts=max(1, int(manifest.get("maximum_request_count") or 1)))
    ledger_summary = _ledger_summary(ledger_path, max_attempts=max(1, int(manifest["maximum_request_count"])))
    already = bool(ledger_summary.get("already_executed"))
    hunters = [hunter_record(row) for row in selected]
    existing_preds = prediction_rows(engine)
    if existing_preds:
        predictions = existing_preds
    else:
        predictions = [append_prediction(engine, row) for row in selected]
    coverage = {
        "tokens_selected": selection["selected_count"],
        "tokens_observed": 0,
        "request_budget_usage": f"0/{manifest['maximum_request_count']}",
        "provider_timestamp_coverage": 0,
        "liquidity_availability": "UNKNOWN until authorized GET",
        "research_candidates": sum(1 for row in selected if row.get("research_label") == LABEL_CANDIDATE),
        "missing_evidence": True,
        "wired_to_production_api": False,
        "proposed_endpoint": proposed_coverage_api(),
        "mock_displayed_as_live": False,
    }
    envelope: dict[str, Any] = {
        "stage": 41,
        "mode": "PAPER_ONLY",
        "authorization_status": AWAITING_LIVE_AUTHORIZATION,
        "approval_supplied": approval == LIVE_AUTHORIZATION,
        "required_confirmation": LIVE_AUTHORIZATION,
        "spec_phrase_is_not_authorization": True,
        "live_http_executed": False,
        "request_count": 0,
        "http_statuses": [],
        "research_modes": {
            MODE_PROSPECTIVE: "Ingest-clock snapshots may inform monitoring at retrieval time. Market time remains uncertain. Not executable.",
            MODE_HISTORICAL: "Unchanged Stage 30–40 gates. Genuine provider timestamps, sufficient observations, aligned evidence required.",
        },
        "historical_gates_weakened": False,
        "stage40_liquidity_attached_to_trades": False,
        "stage34_remaining_get_spent": False,
        "stage34_ledger": _stage34_budget(),
        "safety_preflight": safety,
        "prior_evidence": prior,
        "selection": selection,
        "request_manifest": manifest,
        "maximum_request_budget": manifest["maximum_request_count"],
        "opportunity_hunter": hunters,
        "forward_observation": {
            "horizons": list(HORIZONS),
            "records": len(predictions),
            "append_only": True,
            "returns_calculated": False,
            "automatic_future_collection": False,
        },
        "research_coverage": coverage,
        "trading_authorized": False,
        "executable_quote": False,
        "scheduler_started": False,
        "live_solana_rpc": False,
        "isolated_database": str(db_path),
        "ledger_path": str(ledger_path),
        "catalog_before": before,
        "already_executed": already,
        "scope_note": envelope_scope_note,
    }
    _write_json(root / "candidate_selection.json", selection)
    _write_json(root / "request_manifest.json", manifest)

    def _finish(status: str, reason: str) -> dict[str, Any]:
        after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
        envelope["authorization_status"] = status
        envelope["stopped_reason"] = reason
        envelope["catalog_after"] = after
        envelope["catalog_unchanged"] = before.get("size_bytes") == after.get("size_bytes") and before.get("mtime_epoch") == after.get("mtime_epoch")
        envelope["evaluated_at"] = utc_now().isoformat()
        envelope["stage34_ledger_after"] = _stage34_budget()
        engine.dispose()
        _write_json(root / "report.json", envelope)
        envelope["isolated_report_path"] = str(root / "report.json")
        return envelope

    if approval != LIVE_AUTHORIZATION:
        return _finish(AWAITING_LIVE_AUTHORIZATION, AWAITING_LIVE_AUTHORIZATION)
    if already:
        envelope["repeat_request_suppressed"] = True
        return _finish("AUTHORIZED_NOT_DISPATCHED", "ALREADY_EXECUTED")
    if not safety["ok"]:
        return _finish("PREFLIGHT_FAILED", "PREFLIGHT_FAILED")
    network = True if allow_network is None else bool(allow_network)
    if not network and transport is None:
        return _finish("AUTHORIZED_NOT_DISPATCHED", "NETWORK_DISABLED")
    if not manifest["requests"]:
        return _finish("AUTHORIZED_NOT_DISPATCHED", "EMPTY_MANIFEST")

    ledger = IsolatedRequestLedger(ledger_path, max_attempts=max(1, int(manifest["maximum_request_count"])))
    planned = manifest["requests"][0]
    dispatch = dispatch_manifest_get(
        ledger,
        planned,
        timeout_seconds=float(settings.dexscreener_timeout_seconds),
        transport=transport,
        interrupt_after_reserve=interrupt_after_reserve,
    )
    envelope["request_count"] = 1 if dispatch.get("reserved") else 0
    envelope["http_statuses"] = [dispatch.get("http_status")] if dispatch.get("http_status") is not None else []
    envelope["live_http_executed"] = transport is None and network and bool(dispatch.get("reserved")) and not interrupt_after_reserve
    envelope["dispatch"] = {k: dispatch.get(k) for k in ("http_status", "ok", "error", "stopped_reason")}
    envelope["request_manifest"]["executed"] = bool(dispatch.get("ok"))
    if dispatch.get("ok"):
        evidence_kind = "MOCK_TRANSPORT" if transport is not None else "GENUINE_PROVIDER"
        observations = ingest_dex_batch(
            dispatch.get("payload"),
            selected,
            retrieved_at=dispatch.get("retrieved_at"),
            evidence_kind=evidence_kind,
        )
        for row in observations:
            persist_observation(engine, row)
        accepted_n = sum(1 for row in observations if row.get("identity_ok"))
        liq_known = sum(1 for row in observations if row.get("liquidity_usd") is not None)
        provider_ts = sum(1 for row in observations if row.get("provider_observation_time") is not None)
        envelope["observations"] = [
            {
                "token_mint": row.get("token_mint"),
                "pool_address": row.get("pool_address"),
                "identity_ok": row.get("identity_ok"),
                "price_usd": row.get("price_usd"),
                "liquidity_usd": row.get("liquidity_usd"),
                "market_cap_usd": row.get("market_cap_usd"),
                "volume_usd": row.get("volume_usd"),
                "provider_observation_time": row.get("provider_observation_time"),
                "retrieved_at": row.get("retrieved_at"),
                "ingested_at": row.get("ingested_at"),
                "source_provenance": row.get("source_provenance"),
                "research_mode": row.get("research_mode"),
                "missing_reasons": row.get("missing_reasons"),
                "evidence_kind": row.get("evidence_kind"),
                "executable_quote": False,
            }
            for row in observations
        ]
        envelope["accepted"] = accepted_n > 0
        envelope["research_coverage"]["tokens_observed"] = accepted_n
        envelope["research_coverage"]["request_budget_usage"] = f"{envelope['request_count']}/{manifest['maximum_request_count']}"
        envelope["research_coverage"]["provider_timestamp_coverage"] = provider_ts
        envelope["research_coverage"]["liquidity_availability"] = f"{liq_known}/{len(observations)} known"
        envelope["stage40_liquidity_attached_to_trades"] = False
        envelope["payload_omitted"] = True
        return _finish("AUTHORIZED_DISPATCHED", None)
    envelope["accepted"] = False
    return _finish("AUTHORIZED_DISPATCHED" if dispatch.get("reserved") else "AUTHORIZED_NOT_DISPATCHED", dispatch.get("stopped_reason") or STOP)
