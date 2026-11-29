"""Stage 37 GeckoTerminal GATO trades GET. Mocked HTTP unless transport provided."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.market_data import CLOCK_PROVIDER
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage31_observation_pipeline import isolated_engine
from app.services.stage34_live_observation import isolated_stage34_ledger_path
from app.services.stage37_gecko_observation import (
    AWAITING_LIVE_AUTHORIZATION,
    LIVE_AUTHORIZATION,
    MAX_HTTP_GET_ATTEMPTS,
    PLANNED_PATH,
    _persist_trade,
    endpoint_compatibility,
    planned_request_url,
    run_stage37_gecko_observation,
    select_tracked_trade,
)
from app.timeutil import utc_now

OTHER = "OtherPool11111111111111111111111111111111"
WSOL = "So11111111111111111111111111111111111111112"


def _ts(seconds: float = 8) -> str:
    stamp = utc_now() - timedelta(seconds=seconds)
    return stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _trade(
    *,
    pool: str = GATO_POOL,
    mint: str = GATO_MINT,
    ts: str | None = None,
    price: str = "0.0019",
    kind: str = "buy",
    from_addr: str | None = None,
    to_addr: str | None = None,
) -> dict:
    return {
        "id": f"solana_{pool}_tx1",
        "type": "trade",
        "attributes": {
            "block_number": 1,
            "tx_hash": "a" * 64,
            "price_from_in_usd": "150.0",
            "price_to_in_usd": price,
            "block_timestamp": ts or _ts(),
            "kind": kind,
            "volume_in_usd": "12.0",
            "from_token_address": from_addr if from_addr is not None else WSOL,
            "to_token_address": to_addr if to_addr is not None else mint,
            "is_anomalous": False,
        },
        "relationships": {"pool": {"data": {"id": f"solana_{pool}", "type": "pool"}}},
    }


def _payload(*trades: dict) -> dict:
    return {"data": list(trades)}


def _transport(handler):
    return httpx.MockTransport(handler)


def _run(tmp_path: Path, handler, **kwargs):
    return run_stage37_gecko_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(handler),
        allow_network=False,
        **kwargs,
    )


def test_awaiting_authorization(tmp_path: Path) -> None:
    out = run_stage37_gecko_observation(approval=None, settings=get_settings(), workdir=tmp_path, allow_network=True)
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["live_http_executed"] is False
    assert out["request_count"] == 0
    assert out["dexscreener_get_executed"] is False
    assert LIVE_AUTHORIZATION == "CONFIRM_STAGE37_GECKOTERMINAL_GATO_TRADE_OBSERVATION"
    assert MAX_HTTP_GET_ATTEMPTS == 1
    assert endpoint_compatibility()["authoritative_observation_timestamp"] is True


def test_mocked_provider_timestamp(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert request.method == "GET"
        assert PLANNED_PATH in str(request.url)
        return httpx.Response(200, json=_payload(_trade()))

    out = _run(tmp_path, handler)
    assert calls["n"] == 1
    assert out["http_statuses"] == [200]
    assert out["accepted"] is True
    obs = out["observation"]
    assert obs["observation_time_source"] == CLOCK_PROVIDER
    assert obs["provider_observation_time"] is not None
    assert obs["provider_observation_time"] != obs["provider_retrieved_at"]
    assert obs["ingested_at"] is not None
    assert obs["liquidity_usd"] is None
    assert obs["liquidity_status"] == "MISSING"
    assert obs["pair_address"] == GATO_POOL
    assert obs["tx_hash"] == "a" * 64
    assert obs["kind"] == "buy"
    assert obs["observation_kind"] == "MOCK_TRANSPORT"
    assert out["executable_quote"] is False
    assert out["pool_liquidity_get_executed"] is False
    assert out["stage34_remaining_get_spent"] is False
    assert out["contract"]["classification"] == "PROVIDER_TIMESTAMPED"
    assert out["research_eligibility"]["sufficient_for_strategy_backtest"] is False
    assert out["research_eligibility"]["one_provider_timestamped_insufficient"] is True


def test_wrong_pool_not_substituted(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_payload(_trade(pool=OTHER)))

    out = _run(tmp_path, handler)
    assert out["stopped_reason"] == "PAIR_MISMATCH"
    assert out["observation"] is None
    assert out["substituted_pool"] is False


def test_wrong_token_orientation(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_payload(_trade(kind="buy", from_addr=GATO_MINT, to_addr=WSOL)),
        )

    out = _run(tmp_path, handler)
    assert out["stopped_reason"] == "WRONG_ORIENTATION"
    assert out["accepted"] is False


def test_redirect_stops(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://example.invalid/other"})

    out = _run(tmp_path, handler)
    assert out["stopped_reason"] == "UNEXPECTED_REDIRECT"
    assert out["dispatch"]["automatic_retry"] is False


def test_missing_timestamp(tmp_path: Path) -> None:
    trade = _trade()
    del trade["attributes"]["block_timestamp"]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_payload(trade))

    out = _run(tmp_path, handler)
    assert out["stopped_reason"] == "MISSING_TIMESTAMP"
    assert out["accepted"] is False


def test_future_timestamp_rejected() -> None:
    future = (utc_now() + timedelta(hours=2)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    trade, reason = select_tracked_trade(_payload(_trade(ts=future)), mint=GATO_MINT, pool=GATO_POOL)
    assert trade is None
    assert reason == "FUTURE_TIMESTAMP"


def test_duplicate_observation_rejected(tmp_path: Path) -> None:
    stamp = _ts(12)
    trade = _trade(ts=stamp)
    selected, reason = select_tracked_trade(_payload(trade), mint=GATO_MINT, pool=GATO_POOL)
    assert reason is None and selected is not None

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_payload(trade))

    first = _run(tmp_path, handler)
    assert first["accepted"] is True
    engine = isolated_engine(tmp_path / "stage37.db")
    dup = _persist_trade(engine, selected, utc_now())
    engine.dispose()
    assert dup["validation_status"] == "DUPLICATE"
    assert "duplicate_observation" in dup["reject_reasons"]


def test_request_budget_exhaustion(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_payload(_trade()))

    first = _run(tmp_path, handler)
    assert first["accepted"] is True
    second = _run(tmp_path, handler)
    assert second["stopped_reason"] == "ALREADY_EXECUTED"
    assert second["repeat_request_suppressed"] is True
    assert second["live_http_executed"] is False
    assert calls["n"] == 1


def test_interrupted_dispatch_leaves_reserved(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_payload(_trade()))

    out = _run(tmp_path, handler, interrupt_after_reserve=True)
    assert out["stopped_reason"] == "INTERRUPTED"
    assert calls["n"] == 0
    ledger = IsolatedRequestLedger(tmp_path / "request_ledger.json", max_attempts=1)
    assert ledger.load()["status"] == "RESERVED"
    replay = _run(tmp_path, handler)
    assert replay["stopped_reason"] == "ALREADY_EXECUTED"
    assert calls["n"] == 0


def test_no_production_writes_and_no_dex_budget(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    dex_before = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load() if isolated_stage34_ledger_path().exists() else None

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_payload(_trade()))

    out = _run(tmp_path, handler)
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    assert before == after
    assert out["catalog_unchanged"] is True
    assert planned_request_url().endswith(f"/pools/{GATO_POOL}/trades")
    if dex_before is not None:
        dex_after = IsolatedRequestLedger(isolated_stage34_ledger_path(), max_attempts=2).load()
        assert dex_after.get("attempt_count") == dex_before.get("attempt_count")
