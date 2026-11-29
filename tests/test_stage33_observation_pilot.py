"""Stage 33 GATO DexScreener observation preflight. Mocked HTTP only."""

from __future__ import annotations

import inspect
from datetime import timedelta
from pathlib import Path

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.dexscreener_client import SOLANA_CHAIN_ID
from app.services.market_data import CLOCK_INGEST_ONLY, CLOCK_PROVIDER
from app.services.pilot_request_ledger import IsolatedRequestLedger, STATUS_RESERVED
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage31_observation_pipeline import isolated_engine
from app.services.stage33_observation_pilot import (
    LIVE_AUTHORIZATION,
    MAX_HTTP_GET_ATTEMPTS,
    PLANNED_METHOD,
    PLANNED_PATH,
    planned_request_url,
    run_mocked_gato_pilot,
    run_stage33_observation_preflight,
    select_tracked_pair,
    verify_gato_identity,
)
from app.timeutil import utc_now

OTHER_POOL = "OtherPool11111111111111111111111111111111"


def _when():
    return utc_now() - timedelta(seconds=10)


def _pair(*, pool: str = GATO_POOL, mint: str = GATO_MINT, ts: bool = True, liq: float | None = 15000, price: str = "0.006") -> dict:
    body = {
        "chainId": SOLANA_CHAIN_ID,
        "pairAddress": pool,
        "priceUsd": price,
        "marketCap": 100000,
        "volume": {"h24": 2000},
        "baseToken": {"address": mint},
        "quoteToken": {"address": "So11111111111111111111111111111111111111112"},
    }
    if liq is not None:
        body["liquidity"] = {"usd": liq}
    if ts:
        body["updatedAt"] = int(_when().timestamp() * 1000)
    return body


def _ok(payload) -> dict:
    return {"http_status": 200, "ok": True, "retrieved_at": _when() + timedelta(seconds=1), "payload": payload}


def _eng(tmp_path: Path):
    engine = isolated_engine(tmp_path / "s33.db")
    ledger = IsolatedRequestLedger(tmp_path / "ledger.json", max_attempts=MAX_HTTP_GET_ATTEMPTS)
    return engine, ledger


def test_correct_pool_and_mint() -> None:
    pair, reject = select_tracked_pair([_pair(), _pair(pool=OTHER_POOL)], mint=GATO_MINT, pool=GATO_POOL)
    assert reject is None
    assert pair is not None
    assert pair["pairAddress"] == GATO_POOL
    assert pair["baseToken"]["address"] == GATO_MINT
    assert pair["chainId"] == SOLANA_CHAIN_ID


def test_wrong_pair_rejection(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    out = run_mocked_gato_pilot([_ok([_pair(pool=OTHER_POOL)])], engine=engine, ledger=ledger)
    assert out["observations"]
    reasons = out["observations"][0].get("reject_reasons") or []
    assert "pair_mismatch" in reasons
    engine.dispose()


def test_missing_provider_timestamp(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    out = run_mocked_gato_pilot([_ok([_pair(ts=False)])], engine=engine, ledger=ledger)
    row = out["observations"][0]
    assert row["provider_observation_time"] is None
    assert row["observation_time_source"] == CLOCK_INGEST_ONLY
    engine.dispose()


def test_valid_provider_timestamp(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    out = run_mocked_gato_pilot([_ok([_pair(ts=True)])], engine=engine, ledger=ledger)
    row = out["observations"][0]
    assert row["observation_time_source"] == CLOCK_PROVIDER
    assert row["provider_observation_time"] is not None
    assert row["provider_retrieved_at"] != row["provider_observation_time"]
    engine.dispose()


def test_missing_liquidity(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    out = run_mocked_gato_pilot([_ok([_pair(liq=None)])], engine=engine, ledger=ledger)
    assert out["observations"][0]["liquidity_usd"] is None
    engine.dispose()


def test_duplicate_response(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    pair = _pair()
    out = run_mocked_gato_pilot([_ok([pair]), _ok([pair])], engine=engine, ledger=ledger)
    assert out["observations"][1]["validation_status"] == "DUPLICATE"
    engine.dispose()


def test_http_failure_no_automatic_retry(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    out = run_mocked_gato_pilot(
        [
            {"http_status": 500, "ok": False, "error": "server", "payload": None},
            _ok([_pair()]),
        ],
        engine=engine,
        ledger=ledger,
    )
    assert out["status"] == "STOP"
    assert out["stopped_reason"] == "HTTP_FAILURE"
    assert out["attempts"] == 1
    assert out["persisted"] == 0
    assert out["automatic_retry"] is False
    assert out["retries"] == 0
    engine.dispose()


def test_request_budget_exhaustion(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    first = run_mocked_gato_pilot(
        [_ok([_pair()]), _ok([_pair(price="0.007")])],
        engine=engine,
        ledger=ledger,
    )
    assert first["attempts"] == 2
    second = run_mocked_gato_pilot([_ok([_pair(price="0.008")])], engine=engine, ledger=ledger)
    assert second["status"] == "STOP"
    assert second["stopped_reason"] == "REQUEST_BUDGET_EXHAUSTED"
    engine.dispose()


def test_interrupted_request(tmp_path: Path) -> None:
    engine, ledger = _eng(tmp_path)
    out = run_mocked_gato_pilot([_ok([_pair()])], engine=engine, ledger=ledger, interrupt_after_reserve=True)
    assert out["stopped_reason"] == "INTERRUPTED"
    assert out["ledger"]["status"] == STATUS_RESERVED
    retry = run_mocked_gato_pilot([_ok([_pair()])], engine=engine, ledger=ledger)
    assert retry["status"] == "STOP"
    engine.dispose()


def test_no_production_writes(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    out = run_stage33_observation_preflight(settings=get_settings(), workdir=tmp_path)
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    assert before == after
    assert out["catalog_unchanged"] is True
    assert out["live_http_executed"] is False
    assert out["planned_request"]["method"] == PLANNED_METHOD
    assert out["planned_request"]["path"] == PLANNED_PATH
    assert GATO_MINT in out["planned_request"]["url"]
    assert out["live_authorization_required"]["authorization_phrase"] == LIVE_AUTHORIZATION
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert out["scheduler_started"] is False
    assert MAX_HTTP_GET_ATTEMPTS == 2


def test_planned_url_and_identity_constants() -> None:
    url = planned_request_url(get_settings())
    assert url.endswith(PLANNED_PATH)
    assert url.startswith("https://")
    identity = verify_gato_identity(None)
    assert identity["substituted_pool"] is False
    assert identity["mint"] == GATO_MINT
    assert identity["pool"] == GATO_POOL


def test_module_does_not_call_httpx() -> None:
    source = inspect.getsource(inspect.getmodule(run_mocked_gato_pilot))
    assert "httpx" not in source
    assert "DexScreenerClient" not in source
