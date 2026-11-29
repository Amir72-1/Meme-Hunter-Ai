"""Stage 33 offline preflight for a bounded DexScreener GATO observation pilot.

Does not execute live HTTP. Does not write meme_hunter.db.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.data_protection import database_identity, is_live_production_catalog, project_live_catalog_path
from app.models import Token
from app.services.dexscreener_client import SOLANA_CHAIN_ID
from app.services.market_data import DEX_PROVIDER_TS_KEYS, NOT_PROVIDER_OBSERVATION_KEYS, extract_provider_timestamp
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError, STATUS_EMPTY
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage30_opportunity_audit import open_readonly_catalog
from app.services.stage31_observation_pipeline import apply_isolated_schema, coverage_from_isolated, isolated_engine
from app.services.stage32_observation_collection import STOP, ObservationRequest, collect_mocked_observations
from app.timeutil import as_utc, utc_now

PROVIDER = "dexscreener"
MAX_HTTP_GET_ATTEMPTS = 2
MAX_RETRIES = 0
FOLLOW_REDIRECTS = False
PLANNED_METHOD = "GET"
PLANNED_PATH = f"/token-pairs/v1/{SOLANA_CHAIN_ID}/{GATO_MINT}"
LIVE_AUTHORIZATION = "CONFIRM_STAGE34_LIVE_DEXSCREENER_GATO_OBSERVATION"
PURPOSE = "stage33_gato_dexscreener_observation_preflight"


def isolated_stage33_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage33_offline"


def isolated_stage33_db_path(root: Path | None = None) -> Path:
    return (root or isolated_stage33_dir()) / "stage33.db"


def isolated_stage33_ledger_path(root: Path | None = None) -> Path:
    return (root or isolated_stage33_dir()) / "request_ledger.json"


def planned_request_url(settings: Settings | None = None) -> str:
    base = (settings or get_settings()).dexscreener_base_url.rstrip("/")
    return f"{base}{PLANNED_PATH}"


def gato_observation_request() -> ObservationRequest:
    return ObservationRequest(
        token_mint=GATO_MINT,
        tracked_pair=GATO_POOL,
        provider=PROVIDER,
        max_requests=MAX_HTTP_GET_ATTEMPTS,
        purpose=PURPOSE,
    )


def verify_gato_identity(session: Session | None) -> dict[str, Any]:
    expected = {
        "mint": GATO_MINT,
        "pool": GATO_POOL,
        "chain": SOLANA_CHAIN_ID,
        "provider": PROVIDER,
    }
    if session is None:
        return {
            **expected,
            "catalog_token_found": False,
            "stored_pair_address": None,
            "stored_chain": None,
            "mint_matches": False,
            "pool_matches": False,
            "chain_matches": False,
            "identity_ok": False,
            "substituted_pool": False,
            "note": "Live catalog was not opened. Planned identifiers are the Stage GATO constants only.",
        }
    token = session.scalar(select(Token).where(Token.token_address == GATO_MINT))
    stored_pair = (token.pair_address or "").strip() if token is not None else None
    stored_chain = (token.chain or "").strip().lower() if token is not None else None
    mint_ok = token is not None and token.token_address == GATO_MINT
    pool_ok = stored_pair == GATO_POOL
    chain_ok = stored_chain == SOLANA_CHAIN_ID
    return {
        **expected,
        "catalog_token_found": token is not None,
        "stored_pair_address": stored_pair,
        "stored_chain": stored_chain,
        "mint_matches": mint_ok,
        "pool_matches": pool_ok,
        "chain_matches": chain_ok,
        "identity_ok": bool(mint_ok and pool_ok and chain_ok),
        "substituted_pool": False,
        "note": (
            "Tracked pool is the stored GATO PumpSwap pool. Another DexScreener pairAddress is rejected."
            if pool_ok
            else "Stored pair does not match the planned GATO pool. The planned pool is not replaced."
        ),
    }


def select_tracked_pair(payload: Any, *, mint: str, pool: str) -> tuple[dict[str, Any] | None, str | None]:
    items: list[dict[str, Any]] = []
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, dict)]
    elif isinstance(payload, dict):
        if isinstance(payload.get("pairs"), list):
            items = [item for item in payload["pairs"] if isinstance(item, dict)]
        else:
            items = [payload]
    tracked = None
    for item in items:
        pair = str(item.get("pairAddress") or "").strip()
        if pair == pool:
            tracked = item
            break
    if tracked is None:
        return None, "PAIR_MISMATCH"
    chain = str(tracked.get("chainId") or "").strip().lower()
    if chain and chain != SOLANA_CHAIN_ID:
        return None, "WRONG_CHAIN"
    base = tracked.get("baseToken") if isinstance(tracked.get("baseToken"), dict) else {}
    quote = tracked.get("quoteToken") if isinstance(tracked.get("quoteToken"), dict) else {}
    addresses = {str(base.get("address") or ""), str(quote.get("address") or "")}
    if mint not in addresses:
        return None, "WRONG_TOKEN"
    return tracked, None


def timestamp_limitations() -> dict[str, Any]:
    return {
        "candidate_observation_keys": list(DEX_PROVIDER_TS_KEYS),
        "not_observation_keys": list(NOT_PROVIDER_OBSERVATION_KEYS)
        + ["HTTP Date", "retrieved_at", "ingested_at", "recorded_at"],
        "http_200_is_not_provider_timestamp": True,
        "stage10_token_pairs_evidence": (
            "Stage 10 live DexScreener token-pairs documents for GATO had "
            "timestamp_fields_present=[]. Parser candidates were absent."
        ),
        "missing_provider_time": "NULL + INGEST_CLOCK_ONLY; excluded from strict provider-clock backtests",
        "live_client_must_not_retry": True,
        "default_dexscreener_client_retries": "settings.dexscreener_max_retries (must be forced to 0 for the live pilot)",
        "default_follow_redirects": True,
        "pilot_follow_redirects": FOLLOW_REDIRECTS,
    }


def live_authorization_required() -> dict[str, Any]:
    return {
        "authorization_phrase": LIVE_AUTHORIZATION,
        "scope": (
            f"At most {MAX_HTTP_GET_ATTEMPTS} DexScreener {PLANNED_METHOD} {PLANNED_PATH} "
            f"with follow_redirects={FOLLOW_REDIRECTS}, retries={MAX_RETRIES}, no RPC, "
            "persist only to the Stage 33 isolated research database."
        ),
        "not_authorized_now": True,
        "stage33_executes_live_http": False,
        "note": "Supply the authorization phrase in a later stage. Stage 33 does not dispatch.",
    }


def run_mocked_gato_pilot(
    mocked_responses: list[dict[str, Any]],
    *,
    engine: Engine,
    ledger: IsolatedRequestLedger,
    interrupt_after_reserve: bool = False,
) -> dict[str, Any]:
    """Mocked Dex GET sequence. HTTP failures consume budget and do not auto-retry."""

    request = gato_observation_request()
    ledger.max_attempts = MAX_HTTP_GET_ATTEMPTS
    adapted_mocks: list[dict[str, Any]] = []
    for mock in mocked_responses:
        ok = bool(mock.get("ok", True)) and int(mock.get("http_status") or 200) < 400
        if not ok:
            try:
                ledger.allow_provider_request()
            except LedgerError as exc:
                return {
                    "status": STOP,
                    "stopped_reason": exc.code,
                    "attempts": int(ledger.load().get("attempt_count") or 0),
                    "persisted": 0,
                    "observations": [],
                    "actual_http": False,
                    "retries": 0,
                    "ledger": ledger.load(),
                }
            if ledger.exhausted():
                return {
                    "status": STOP,
                    "stopped_reason": "REQUEST_BUDGET_EXHAUSTED",
                    "attempts": int(ledger.load().get("attempt_count") or 0),
                    "persisted": 0,
                    "observations": [],
                    "actual_http": False,
                    "retries": 0,
                    "ledger": ledger.load(),
                }
            url = planned_request_url()
            ledger.reserve_attempt(url=url)
            if interrupt_after_reserve:
                return {
                    "status": STOP,
                    "stopped_reason": "INTERRUPTED",
                    "attempts": int(ledger.load().get("attempt_count") or 0),
                    "persisted": 0,
                    "observations": [],
                    "actual_http": False,
                    "retries": 0,
                    "ledger": ledger.load(),
                }
            ledger.record_response(
                {
                    "http_status": mock.get("http_status", 500),
                    "ok": False,
                    "error": mock.get("error") or "HTTP_FAILURE",
                    "payload": mock.get("payload"),
                    "retrieved_at": as_utc(mock.get("retrieved_at")) or utc_now(),
                }
            )
            return {
                "status": STOP,
                "stopped_reason": "HTTP_FAILURE",
                "attempts": int(ledger.load().get("attempt_count") or 0),
                "persisted": 0,
                "observations": [],
                "actual_http": False,
                "retries": 0,
                "automatic_retry": False,
                "ledger": ledger.load(),
            }
        pair, reject = select_tracked_pair(mock.get("payload"), mint=GATO_MINT, pool=GATO_POOL)
        if reject:
            pair_payload = {"pairAddress": (pair or {}).get("pairAddress") if pair else "OTHER", "chainId": SOLANA_CHAIN_ID}
            if reject == "PAIR_MISMATCH":
                pair_payload = mock.get("payload") if isinstance(mock.get("payload"), dict) else {"pairAddress": "OTHER"}
                if isinstance(mock.get("payload"), list) and mock["payload"]:
                    pair_payload = mock["payload"][0]
            adapted_mocks.append(
                {
                    **mock,
                    "url": planned_request_url(),
                    "payload": pair_payload if isinstance(pair_payload, dict) else {"pairAddress": "OTHER"},
                }
            )
        else:
            adapted_mocks.append({**mock, "url": planned_request_url(), "payload": pair})

    result = collect_mocked_observations(
        request,
        adapted_mocks,
        engine=engine,
        ledger=ledger,
        interrupt_after_reserve=interrupt_after_reserve,
        persist_identity=True,
    )
    return {
        "status": result.status,
        "stopped_reason": result.stopped_reason,
        "attempts": result.attempts,
        "persisted": result.persisted,
        "observations": result.observations,
        "actual_http": False,
        "retries": 0,
        "automatic_retry": False,
        "trading_authorized": False,
        "executable_quote": False,
        "ledger": result.ledger,
    }


def run_stage33_observation_preflight(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    mocked_responses: list[dict[str, Any]] | None = None,
    catalog_session: Session | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    root = Path(workdir) if workdir is not None else isolated_stage33_dir()
    root.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    db_path = isolated_stage33_db_path(root)
    url = f"sqlite:///{db_path.as_posix()}"
    if is_live_production_catalog(url):
        raise RuntimeError("Stage 33 refuses the live catalog path.")
    if db_path.exists() and mocked_responses is None:
        db_path.unlink()
    migration = apply_isolated_schema(url)
    engine = isolated_engine(db_path)
    ledger_path = isolated_stage33_ledger_path(root)
    if mocked_responses is None and ledger_path.exists():
        ledger_path.unlink()
    ledger = IsolatedRequestLedger(ledger_path, max_attempts=MAX_HTTP_GET_ATTEMPTS)
    initial_ledger = ledger.load()

    owned = False
    session = catalog_session
    if session is None:
        session = open_readonly_catalog()
        owned = session is not None
    try:
        identity = verify_gato_identity(session)
    finally:
        if owned and session is not None:
            session.close()

    now = utc_now() - timedelta(seconds=15)
    mocks = mocked_responses
    if mocks is None:
        mocks = [
            {
                "http_status": 200,
                "ok": True,
                "retrieved_at": now + timedelta(seconds=1),
                "payload": [
                    {
                        "chainId": SOLANA_CHAIN_ID,
                        "pairAddress": GATO_POOL,
                        "priceUsd": "0.006",
                        "liquidity": {"usd": 15000},
                        "marketCap": 100000,
                        "volume": {"h24": 2000},
                        "baseToken": {"address": GATO_MINT},
                        "quoteToken": {"address": "So11111111111111111111111111111111111111112"},
                    }
                ],
            }
        ]
    collection = run_mocked_gato_pilot(mocks, engine=engine, ledger=ledger)
    coverage = coverage_from_isolated(engine)
    engine.dispose()
    after = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope = {
        "stage": 33,
        "mode": "PAPER_ONLY",
        "offline_preflight": True,
        "live_http_executed": False,
        "safety_preflight": safety,
        "planned_request": {
            "method": PLANNED_METHOD,
            "url": planned_request_url(settings),
            "path": PLANNED_PATH,
            "provider": PROVIDER,
            "follow_redirects": FOLLOW_REDIRECTS,
            "retries": MAX_RETRIES,
            "max_attempts": MAX_HTTP_GET_ATTEMPTS,
            "solana_rpc": False,
            "background_polling": False,
            "fallback_providers": False,
        },
        "token_pool_identity": identity,
        "maximum_http_request_count": MAX_HTTP_GET_ATTEMPTS,
        "durable_ledger": {
            "path": str(ledger_path),
            "initial_status": initial_ledger.get("status") or STATUS_EMPTY,
            "initial_attempt_count": int(initial_ledger.get("attempt_count") or 0),
            "max_attempts": MAX_HTTP_GET_ATTEMPTS,
            "reserve_before_dispatch": True,
            "final": collection.get("ledger"),
        },
        "expected_response_fields": {
            "chainId": SOLANA_CHAIN_ID,
            "pairAddress": GATO_POOL,
            "baseToken.address": GATO_MINT,
            "priceUsd": "string or number",
            "liquidity.usd": "number or absent (NULL, never zero-filled)",
            "marketCap": "optional",
            "volume.h24": "optional",
            "observation_timestamp_candidates": list(DEX_PROVIDER_TS_KEYS),
        },
        "timestamp_limitations": timestamp_limitations(),
        "isolated_database": str(db_path),
        "isolated_migration": migration.as_public(),
        "mocked_collection": {
            "status": collection.get("status"),
            "attempts": collection.get("attempts"),
            "persisted": collection.get("persisted"),
            "stopped_reason": collection.get("stopped_reason"),
            "actual_http": False,
        },
        "coverage": coverage,
        "live_authorization_required": live_authorization_required(),
        "trading_authorized": False,
        "executable_quote": False,
        "orders_created": False,
        "scheduler_started": False,
        "live_solana_rpc": False,
        "catalog_before": before,
        "catalog_after": after,
        "catalog_unchanged": before.get("size_bytes") == after.get("size_bytes")
        and before.get("mtime_epoch") == after.get("mtime_epoch"),
        "evaluated_at": utc_now().isoformat(),
    }
    path = root / "report.json"
    path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    return envelope
