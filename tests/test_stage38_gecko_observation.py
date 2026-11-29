"""Stage 38 second Gecko GATO trades GET. Mocked HTTP unless live transport."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.market_data import CLOCK_PROVIDER
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage31_observation_pipeline import adapt_gecko_trade_payload, isolated_engine, persist_observation
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage37_gecko_observation import PLANNED_PATH
from app.services.stage38_gecko_observation import (
    AWAITING_LIVE_AUTHORIZATION,
    LIVE_AUTHORIZATION,
    run_stage38_gecko_observation,
    select_distinct_tracked_trade,
)
from app.timeutil import utc_now

WSOL = "So11111111111111111111111111111111111111112"
OTHER = "OtherPool11111111111111111111111111111111"
PRIOR = utc_now() - timedelta(hours=4)


def _iso(seconds: float) -> str:
    return (utc_now() - timedelta(seconds=seconds)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _trade(*, pool: str = GATO_POOL, ts: str | None = None, price: str = "0.0021", trade_id: str | None = None) -> dict:
    stamp = ts or _iso(12)
    return {
        "id": trade_id or f"solana_{pool}_{stamp}",
        "type": "trade",
        "attributes": {
            "block_number": 2,
            "tx_hash": "b" * 64,
            "price_from_in_usd": "150.0",
            "price_to_in_usd": price,
            "block_timestamp": stamp,
            "kind": "buy",
            "volume_in_usd": "9.0",
            "from_token_address": WSOL,
            "to_token_address": GATO_MINT,
            "is_anomalous": False,
        },
        "relationships": {"pool": {"data": {"id": f"solana_{pool}", "type": "pool"}}},
    }


def _seed_stage37(tmp_path: Path, *, pool: str = GATO_POOL, ts=PRIOR) -> tuple[Path, Path]:
    db = tmp_path / "s37.db"
    engine = isolated_engine(db)
    adapted = adapt_gecko_trade_payload(
        _trade(pool=pool, ts=ts.replace(microsecond=0).isoformat().replace("+00:00", "Z") if hasattr(ts, "isoformat") else str(ts)),
        token_mint=GATO_MINT,
        retrieved_at=ts,
        ingested_at=ts,
        expected_pair=pool,
        liquidity_usd=None,
    )
    adapted["pair_address"] = pool
    adapted["expected_mint"] = GATO_MINT
    adapted["expected_pair"] = pool
    persist_observation(engine, adapted)
    engine.dispose()
    report = tmp_path / "s37_report.json"
    report.write_text(
        json.dumps(
            {
                "accepted": True,
                "authorization_status": AWAITING_LIVE_AUTHORIZATION,
                "approval_supplied": False,
                "observation": {
                    "pair_address": pool,
                    "provider_observation_time": ts.isoformat() if hasattr(ts, "isoformat") else ts,
                    "observation_time_source": CLOCK_PROVIDER,
                    "validation_status": "ACCEPTED",
                    "price_usd": 0.00184,
                    "liquidity_status": "MISSING",
                    "trade_id": "stage37-trade",
                },
                "token_pool_identity": {"pool": pool, "mint": GATO_MINT},
                "contract": {"classification": "PROVIDER_TIMESTAMPED"},
            }
        ),
        encoding="utf-8",
    )
    return report, db


def _run(tmp_path: Path, report: Path, db: Path, handler, **kwargs):
    return run_stage38_gecko_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path / "out",
        transport=httpx.MockTransport(handler),
        allow_network=False,
        stage37_report_path=report,
        stage37_db_path=db,
        **kwargs,
    )


def test_awaiting_authorization(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path)
    out = run_stage38_gecko_observation(
        approval=None,
        settings=get_settings(),
        workdir=tmp_path / "out",
        allow_network=True,
        stage37_report_path=report,
        stage37_db_path=db,
    )
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["request_count"] == 0
    assert LIVE_AUTHORIZATION == "CONFIRM_STAGE38_GECKOTERMINAL_GATO_SECOND_OBSERVATION"
    assert out["stage37_prior"]["stage37_official_confirmation_supplied"] is False


def test_fuzzy_phrase_rejected(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path)
    out = run_stage38_gecko_observation(
        approval="I already authorized Stage 38",
        settings=get_settings(),
        workdir=tmp_path / "out",
        allow_network=True,
        stage37_report_path=report,
        stage37_db_path=db,
    )
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["live_http_executed"] is False


def test_distinct_provider_timestamp(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path)
    new_ts = _iso(9)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert PLANNED_PATH in str(request.url)
        return httpx.Response(
            200,
            json={
                "data": [
                    _trade(ts=PRIOR.replace(microsecond=0).isoformat().replace("+00:00", "Z"), trade_id="old"),
                    _trade(ts=new_ts, price="0.0022", trade_id="new"),
                ]
            },
        )

    out = _run(tmp_path, report, db, handler)
    assert calls["n"] == 1
    assert out["accepted"] is True
    assert out["distinct_provider_timestamp"] is True
    assert out["observation"]["liquidity_usd"] is None
    assert out["observation"]["liquidity_status"] == "MISSING"
    assert out["observation"]["observation_time_source"] == CLOCK_PROVIDER
    assert out["observation"]["trade_id"] == "new"
    assert out["observation"]["provider_observation_time"] != out["observation"]["provider_retrieved_at"]
    assert out["contract"]["classification"] == "PROVIDER_TIMESTAMPED"
    assert out["two_provider_timestamped_necessary"] is True
    assert out["sufficient_for_strategy_backtest"] is False
    assert out["stage34_remaining_get_spent"] is False
    assert out["comparison"]["strictly_newer"] is True


def test_same_timestamp_not_distinct(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path)
    prior_iso = PRIOR.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [_trade(ts=prior_iso)]})

    out = _run(tmp_path, report, db, handler)
    assert out["request_count"] == 1
    assert out["stopped_reason"] == "NO_NEW_OBSERVATION"
    assert out["accepted"] is False


def test_older_timestamp_rejected() -> None:
    older = (PRIOR - timedelta(hours=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    trade, reason = select_distinct_tracked_trade(
        {"data": [_trade(ts=older)]},
        mint=GATO_MINT,
        pool=GATO_POOL,
        prior_timestamps=[PRIOR],
    )
    assert trade is None
    assert reason == "NO_NEW_OBSERVATION"


def test_wrong_prior_pool_no_http(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path, pool=OTHER)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"data": [_trade()]})

    out = _run(tmp_path, report, db, handler)
    assert calls["n"] == 0
    assert out["stopped_reason"] == "IDENTITY_MISMATCH"
    assert out["live_http_executed"] is False


def test_identity_mismatch_in_payload(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [_trade(pool=OTHER)]})

    out = _run(tmp_path, report, db, handler)
    assert out["stopped_reason"] == "PAIR_MISMATCH"
    assert out["accepted"] is False


def test_budget_one_get(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"data": [_trade()]})

    first = _run(tmp_path, report, db, handler)
    second = _run(tmp_path, report, db, handler)
    assert first["request_count"] == 1
    assert second["request_count"] == 0
    assert second["stopped_reason"] == "ALREADY_EXECUTED"
    assert calls["n"] == 1


def test_interrupted_dispatch_leaves_reserved(tmp_path: Path) -> None:
    report, db = _seed_stage37(tmp_path)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"data": [_trade()]})

    out = _run(tmp_path, report, db, handler, interrupt_after_reserve=True)
    assert out["stopped_reason"] == "INTERRUPTED"
    assert calls["n"] == 0
    ledger = IsolatedRequestLedger(tmp_path / "out" / "request_ledger.json", max_attempts=1)
    assert ledger.load()["status"] == "RESERVED"
    replay = _run(tmp_path, report, db, handler)
    assert replay["stopped_reason"] == "ALREADY_EXECUTED"
    assert calls["n"] == 0


def test_no_production_or_dex_spend(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_before = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
    report, db = _seed_stage37(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [_trade()]})

    out = _run(tmp_path, report, db, handler)
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_after = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
    assert before == after
    assert out["catalog_unchanged"] is True
    assert dex_after.get("attempt_count") == dex_before.get("attempt_count")
    assert out["executable_quote"] is False
    assert out["trading_authorized"] is False
