"""Stage 10 live-pilot guards. HTTP is mocked except the optional isolated live runner."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.database import get_engine
from app.data_protection import project_live_catalog_path
from app.models import Token
from app.services.freshness_pilot import (
    GATO_MINT,
    STAGE10_APPROVAL,
    STAGE10_FIXED_SAMPLE,
    FreshnessPilotError,
    PilotHttpResult,
    ScriptedPilotProvider,
    lock_dex_pair,
    present_timestamp_fields,
    refuse_live_network,
    run_freshness_pilot,
)
from app.services.freshness_pilot_live import (
    ALLOWED_HOSTS,
    LivePilotHttp,
    extra_mutation_counts,
    safety_preflight,
)
from app.services.query_index_migration import QueryIndexMigrationError, apply_query_index_migration


def test_live_http_still_requires_stage10_approval() -> None:
    with pytest.raises(FreshnessPilotError) as exc:
        refuse_live_network(True)
    assert exc.value.code == "LIVE_NETWORK_DISABLED"
    refuse_live_network(True, STAGE10_APPROVAL)


def test_production_index_and_pilot_table_still_refused() -> None:
    live = project_live_catalog_path()
    url = f"sqlite:///{live.as_posix()}"
    with pytest.raises(QueryIndexMigrationError) as exc:
        apply_query_index_migration(url, get_engine())
    assert exc.value.code == "LIVE_PRODUCTION_REFUSED"


def test_preflight_aborts_when_destination_is_live() -> None:
    live = project_live_catalog_path()
    if not live.exists():
        pytest.skip("live catalog missing")
    settings = get_settings()
    result = safety_preflight(live, live, settings, f"sqlite:///{live.as_posix()}")
    assert result["ok"] is False
    assert "write_target_is_live" in result["failures"] or "database_url_is_live" in result["failures"]


def test_live_http_zero_retries_on_429() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "rate"})

    with LivePilotHttp(transport=httpx.MockTransport(handler)) as client:
        result = client.fetch_dexscreener(STAGE10_FIXED_SAMPLE[0][0])
    assert result.ok is False
    assert result.http_status == 429
    assert result.error == "HTTP_429"
    assert calls["n"] == 1


def test_live_http_timeout_counts_and_does_not_retry() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("slow")

    with LivePilotHttp(transport=httpx.MockTransport(handler)) as client:
        result = client.fetch_geckoterminal(STAGE10_FIXED_SAMPLE[0][0], STAGE10_FIXED_SAMPLE[0][1])
    assert result.ok is False
    assert result.error == "TIMEOUT"
    assert result.http_status == 408
    assert calls["n"] == 1


def test_unapproved_redirect_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    with LivePilotHttp(transport=httpx.MockTransport(handler)) as client:
        result = client.fetch_dexscreener(STAGE10_FIXED_SAMPLE[0][0])
    assert result.ok is False
    assert result.error == "REDIRECT_REFUSED"


def test_host_allowlist() -> None:
    assert ALLOWED_HOSTS == frozenset({"api.dexscreener.com", "api.geckoterminal.com"})


def test_lock_dex_pair_requires_tracked_pool() -> None:
    tracked = STAGE10_FIXED_SAMPLE[0][1]
    other = "So11111111111111111111111111111111111111112"
    payload = [
        {"pairAddress": other, "priceUsd": "9"},
        {"pairAddress": tracked, "priceUsd": "0.01", "updatedAt": 1},
    ]
    locked = lock_dex_pair(payload, tracked)
    assert locked is not None
    assert locked["priceUsd"] == "0.01"
    assert present_timestamp_fields(locked, ("updatedAt",)) == ["updatedAt"]
    assert present_timestamp_fields({"pairCreatedAt": 99}, ("updatedAt",)) == []


def test_mocked_live_approval_path_does_not_open_sockets(monkeypatch) -> None:
    def _boom(*_a, **_k):
        raise AssertionError("real httpx client")

    monkeypatch.setattr("httpx.Client.get", _boom)
    from app.database import get_session_factory
    from tests.test_paper_quotes import PAIR_A
    from tests.test_stage9_freshness_pilot import _dex_pair

    session = get_session_factory()()
    engine = session.get_bind()
    token = session.scalar(select(Token).where(Token.token_address == GATO_MINT))
    if token is None:
        session.close()
        pytest.skip("GATO fixture token missing")
    scripted = ScriptedPilotProvider()
    scripted.dex_by_mint[GATO_MINT] = PilotHttpResult(
        ok=True, payload=_dex_pair(GATO_MINT, token.pair_address or PAIR_A, age=2), http_status=200
    )
    scripted.gecko_by_mint[GATO_MINT] = PilotHttpResult(ok=False, error="HTTP_404", http_status=404)
    before = extra_mutation_counts(session)
    report = run_freshness_pilot(
        session,
        engine,
        os.environ["DATABASE_URL"],
        provider=scripted,
        allow_network=True,
        live_approval=STAGE10_APPROVAL,
        mints=[GATO_MINT],
        persist=False,
    )
    assert report.network is True
    assert report.executable_quotes_promoted == 0
    assert extra_mutation_counts(session) == before
    session.close()
