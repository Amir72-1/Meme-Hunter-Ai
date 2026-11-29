"""Stage 32 controlled observation collection. Isolated. Mocked HTTP only."""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import text

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.market_data import CLOCK_INGEST_ONLY, CLOCK_PROVIDER
from app.services.pilot_request_ledger import IsolatedRequestLedger, STATUS_RESERVED
from app.services.stage31_observation_pipeline import isolated_engine
from app.services.stage32_observation_collection import (
    STOP,
    ObservationRequest,
    collect_mocked_observations,
    run_stage32_observation_collection,
)
from app.timeutil import utc_now

MINT = "Stage32Mint1111111111111111111111111111111"
POOL = "Stage32Pool1111111111111111111111111111111"
OTHER = "OtherPool11111111111111111111111111111111"


def _when() -> datetime:
    return utc_now() - timedelta(seconds=10)


def _req(**overrides) -> ObservationRequest:
    payload = dict(
        token_mint=MINT,
        tracked_pair=POOL,
        provider="dexscreener",
        max_requests=3,
        purpose="unit_test",
    )
    payload.update(overrides)
    return ObservationRequest(**payload)


def _mock(*, ts: bool = True, pair: str = POOL, liq: float | None = 25000, price: str = "1.0", when: datetime | None = None) -> dict:
    when = when or _when()
    body: dict = {
        "pairAddress": pair,
        "priceUsd": price,
        "marketCap": 50000,
        "volume": {"h24": 1000},
        "pairCreatedAt": int((when - timedelta(days=3)).timestamp() * 1000),
    }
    if liq is not None:
        body["liquidity"] = {"usd": liq}
    if ts:
        body["updatedAt"] = int(when.timestamp() * 1000)
    return {"http_status": 200, "ok": True, "retrieved_at": when + timedelta(seconds=2), "payload": body}


def _engine_ledger(tmp_path: Path, max_requests: int = 3):
    engine = isolated_engine(tmp_path / "s32.db")
    ledger = IsolatedRequestLedger(tmp_path / "ledger.json", max_attempts=max_requests)
    return engine, ledger


def test_valid_provider_timestamps(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path)
    out = collect_mocked_observations(_req(max_requests=1), [_mock()], engine=engine, ledger=ledger)
    row = out.observations[0]
    assert row["observation_time_source"] == CLOCK_PROVIDER
    assert row["provider_observation_time"] is not None
    assert row["provider_retrieved_at"] != row["provider_observation_time"]
    assert row["ingested_at"] is not None
    assert row["provider_observation_time"] != row["ingested_at"]
    engine.dispose()


def test_missing_provider_timestamps(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path)
    out = collect_mocked_observations(_req(max_requests=1), [_mock(ts=False)], engine=engine, ledger=ledger)
    row = out.observations[0]
    assert row["provider_observation_time"] is None
    assert row["observation_time_source"] == CLOCK_INGEST_ONLY
    assert row["eligible_for_provider_clock_backtest"] is False
    engine.dispose()


def test_duplicate_observations(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path, max_requests=2)
    mocks = [_mock(), _mock()]
    out = collect_mocked_observations(_req(max_requests=2), mocks, engine=engine, ledger=ledger)
    assert out.observations[1]["validation_status"] == "DUPLICATE"
    assert out.persisted == 1
    engine.dispose()


def test_pair_mismatch(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path, max_requests=1)
    out = collect_mocked_observations(_req(max_requests=1), [_mock(pair=OTHER)], engine=engine, ledger=ledger)
    assert "pair_mismatch" in (out.observations[0].get("reject_reasons") or [])
    assert out.observations[0]["eligible_for_provider_clock_backtest"] is False
    engine.dispose()


def test_missing_liquidity(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path, max_requests=1)
    out = collect_mocked_observations(_req(max_requests=1), [_mock(liq=None)], engine=engine, ledger=ledger)
    assert out.observations[0]["liquidity_usd"] is None
    assert "missing_liquidity" in (out.observations[0].get("reject_reasons") or [])
    engine.dispose()


def test_future_timestamps(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path, max_requests=1)
    future = utc_now() + timedelta(hours=4)
    out = collect_mocked_observations(_req(max_requests=1), [_mock(when=future)], engine=engine, ledger=ledger)
    assert "future_timestamp" in (out.observations[0].get("reject_reasons") or [])
    engine.dispose()


def test_request_budget_exhaustion(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path, max_requests=1)
    first = collect_mocked_observations(
        _req(max_requests=1),
        [_mock(), _mock(price="1.2", when=_when() + timedelta(minutes=2))],
        engine=engine,
        ledger=ledger,
    )
    assert first.attempts == 1
    assert first.status == STOP
    assert first.stopped_reason == "REQUEST_BUDGET_EXHAUSTED"
    second = collect_mocked_observations(
        _req(max_requests=1),
        [_mock(price="9", when=_when() + timedelta(minutes=3))],
        engine=engine,
        ledger=ledger,
    )
    assert second.status == STOP
    assert second.attempts == 0
    assert second.persisted == 0
    engine.dispose()


def test_interrupted_requests(tmp_path: Path) -> None:
    engine, ledger = _engine_ledger(tmp_path, max_requests=2)
    interrupted = collect_mocked_observations(
        _req(max_requests=2),
        [_mock()],
        engine=engine,
        ledger=ledger,
        interrupt_after_reserve=True,
    )
    assert interrupted.status == STOP
    assert interrupted.stopped_reason == "INTERRUPTED"
    assert interrupted.ledger["status"] == STATUS_RESERVED
    assert interrupted.persisted == 0
    retry = collect_mocked_observations(_req(max_requests=2), [_mock()], engine=engine, ledger=ledger)
    assert retry.status == STOP
    assert retry.stopped_reason == "HTTP_BUDGET"
    engine.dispose()


def test_no_production_writes(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    out = run_stage32_observation_collection(settings=get_settings(), workdir=tmp_path)
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    assert before == after
    assert out["catalog_unchanged"] is True
    assert out["live_catalog_written"] is False
    assert (tmp_path / "report.json").is_file()


def test_no_actual_http_requests() -> None:
    source = inspect.getsource(collect_mocked_observations)
    assert "httpx" not in source
    assert "DexScreenerClient" not in source
    module = inspect.getsource(inspect.getmodule(collect_mocked_observations))
    assert "import httpx" not in module


def test_no_scheduler_or_trading(tmp_path: Path) -> None:
    out = run_stage32_observation_collection(settings=get_settings(), workdir=tmp_path)
    assert out["scheduler_started"] is False
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert out["collection"]["actual_http"] is False
    assert out["collection"]["retries"] == 0
    with isolated_engine(tmp_path / "stage32.db").connect() as conn:
        n = conn.execute(text("SELECT COUNT(*) FROM stage31_market_observations")).scalar()
    assert int(n or 0) >= 1
