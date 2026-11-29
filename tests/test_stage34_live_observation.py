"""Stage 34 live DexScreener GATO observation. Mocked HTTP unless transport provided."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.dexscreener_client import SOLANA_CHAIN_ID
from app.services.market_data import CLOCK_INGEST_ONLY, CLOCK_PROVIDER
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage33_observation_pilot import LIVE_AUTHORIZATION, PLANNED_PATH, planned_request_url
from app.services.stage34_live_observation import (
    AWAITING_LIVE_AUTHORIZATION,
    run_stage34_live_observation,
)
from app.timeutil import utc_now

OTHER = "OtherPool11111111111111111111111111111111"


def _pair(*, pool: str = GATO_POOL, ts: bool = False, liq: float | None = 20000) -> dict:
    body = {
        "chainId": SOLANA_CHAIN_ID,
        "pairAddress": pool,
        "priceUsd": "0.0061",
        "marketCap": 111000,
        "volume": {"h24": 3333},
        "baseToken": {"address": GATO_MINT},
        "quoteToken": {"address": "So11111111111111111111111111111111111111112"},
    }
    if liq is not None:
        body["liquidity"] = {"usd": liq}
    if ts:
        body["updatedAt"] = int((utc_now() - timedelta(seconds=8)).timestamp() * 1000)
    return body


def _transport(handler):
    return httpx.MockTransport(handler)


def test_awaiting_authorization_without_phrase(tmp_path: Path) -> None:
    out = run_stage34_live_observation(approval=None, settings=get_settings(), workdir=tmp_path, allow_network=True)
    assert out["authorization_status"] == AWAITING_LIVE_AUTHORIZATION
    assert out["live_http_executed"] is False
    assert out["request_count"] == 0


def test_mocked_success_and_timestamps(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert request.method == "GET"
        assert str(request.url).endswith(PLANNED_PATH)
        return httpx.Response(200, json=[_pair(ts=True)])

    out = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(handler),
        allow_network=False,
    )
    assert calls["n"] == 1
    assert out["request_count"] == 1
    assert out["http_statuses"] == [200]
    assert out["accepted"] is True
    obs = out["observation"]
    assert obs["observation_time_source"] == CLOCK_PROVIDER
    assert obs["provider_observation_time"] is not None
    assert obs["pair_address"] == GATO_POOL
    assert out["trading_authorized"] is False
    assert out["executable_quote"] is False
    assert out["live_http_executed"] is False


def test_missing_provider_timestamp(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[_pair(ts=False)])

    out = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(handler),
        allow_network=False,
    )
    assert out["observation"]["provider_observation_time"] is None
    assert out["observation"]["observation_time_source"] == CLOCK_INGEST_ONLY


def test_wrong_pair_not_substituted(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[_pair(pool=OTHER)])

    out = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(handler),
        allow_network=False,
    )
    assert out["stopped_reason"] == "PAIR_MISMATCH"
    assert out["observation"] is None
    assert out["substituted_pool"] is False


def test_unexpected_redirect_stops(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://example.invalid/other"})

    out = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(handler),
        allow_network=False,
    )
    assert out["stopped_reason"] == "UNEXPECTED_REDIRECT"
    assert out["request_count"] == 1
    assert out["dispatch"]["automatic_retry"] is False


def test_budget_exhausted_after_two_attempts(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[_pair()])

    transport = _transport(handler)
    first = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=transport,
        allow_network=False,
    )
    second = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=transport,
        allow_network=False,
    )
    third = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=transport,
        allow_network=False,
    )
    assert first["request_count"] == 1
    assert second["request_count"] == 2
    assert third["request_count"] == 2
    assert third["stopped_reason"] in {"REQUEST_BUDGET_EXHAUSTED", "HTTP_BUDGET"}
    assert third["live_http_executed"] is False


def test_interrupted_attempt_is_consumed(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("interrupted")

    out = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(handler),
        allow_network=False,
    )
    assert out["request_count"] == 1
    assert out["ledger"]["status"] == "RECORDED"
    assert str(out["stopped_reason"]).startswith("NETWORK:")

    retry = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(lambda _r: httpx.Response(200, json=[_pair()])),
        allow_network=False,
    )
    assert retry["request_count"] == 2


def test_no_production_writes(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[_pair()])

    out = run_stage34_live_observation(
        approval=LIVE_AUTHORIZATION,
        settings=get_settings(),
        workdir=tmp_path,
        transport=_transport(handler),
        allow_network=False,
    )
    after = (live.stat().st_size, live.stat().st_mtime) if live.exists() else (None, None)
    assert before == after
    assert out["catalog_unchanged"] is True
    assert out["scheduler_started"] is False
    assert planned_request_url(get_settings()).endswith(f"/{GATO_MINT}")
