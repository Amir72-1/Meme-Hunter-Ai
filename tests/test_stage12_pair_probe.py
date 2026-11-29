"""Stage 12 one-shot pair probe. Mocked HTTP only."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx

from app.config import get_settings
from app.services.freshness_pilot import FRESH, TIMESTAMP_UNPROVEN
from sqlalchemy import inspect as sa_inspect

from app.models import Token
from app.services.pilot_request_ledger import IsolatedRequestLedger, LedgerError
from app.services.stage12_pair_probe import (
    MAX_HTTP_REQUESTS,
    STAGE12_APPROVAL,
    STAGE12_MINT,
    STAGE12_POOL,
    STAGE12_URL,
    OneShotDexGet,
    Stage12Error,
    catalog_token_lookup_column,
    run_stage12_pair_probe,
)
from tests.dexscreener_fakes import pair_payload


def _pair(**overrides) -> dict:
    payload = pair_payload(
        STAGE12_MINT,
        pairAddress=STAGE12_POOL,
        dexId="pumpswap",
        priceUsd="0.0025",
        liquidity={"usd": 170000},
    )
    payload.update(overrides)
    return payload


def _transport(payload: dict | list | httpx.Response) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.scheme != "https" or request.url.host != "api.dexscreener.com":
            return httpx.Response(599, json={"error": "wrong host"})
        if str(request.url) != STAGE12_URL and request.url.path != f"/pairs/v1/solana/{STAGE12_POOL}":
            return httpx.Response(404, json={"error": "wrong path"})
        if isinstance(payload, httpx.Response):
            return payload
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


def test_approval_and_network_gate_make_zero_requests() -> None:
    settings = get_settings()
    denied = run_stage12_pair_probe(approval="nope", settings=settings, allow_network=True)
    assert denied["aborted"] == "APPROVAL_REQUIRED"
    assert denied["http_attempts"] == 0
    offline = run_stage12_pair_probe(approval=STAGE12_APPROVAL, settings=settings, allow_network=False)
    assert offline["aborted"] == "NETWORK_DISABLED"
    assert offline["http_attempts"] == 0
    no_ledger = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        settings=settings,
        allow_network=True,
        transport=_transport(_pair()),
    )
    assert no_ledger["aborted"] == "LEDGER_REQUIRED"
    assert no_ledger["http_attempts"] == 0


def test_stage10_shape_is_timestamp_unproven(tmp_path) -> None:
    payload = _pair()
    payload.pop("updatedAt", None)
    result = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        allow_network=False,
        transport=_transport(payload),
        settings=get_settings(),
        ledger_path=tmp_path / "stage12.json",
    )
    assert result["http_attempts"] == 1
    assert result["http_status"] == 200
    assert result["pair_fields"]["timestamp_candidates_present"] == []
    assert result["freshness_class"] == TIMESTAMP_UNPROVEN
    assert result["validation"]["executable_quote"] is False
    assert result["paper_quote_created"] is False
    assert result["buy_sell"] is False


def test_fresh_updated_at_still_not_executable(tmp_path) -> None:
    payload = _pair(updatedAt=int(datetime.now(timezone.utc).timestamp() * 1000) - 2000)
    result = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        transport=_transport(payload),
        settings=get_settings(),
        ledger_path=tmp_path / "stage12.json",
    )
    assert result["freshness_class"] == FRESH
    assert result["validation"]["pair_match"] is True
    assert result["validation"]["mint_ok"] is True
    assert result["executable_quote"] is False


def test_one_attempt_budget_no_retry(tmp_path) -> None:
    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(500, json={"error": "fail"})

    result = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        transport=httpx.MockTransport(handler),
        settings=get_settings(),
        ledger_path=tmp_path / "stage12.json",
    )
    assert hits["n"] == 1
    assert result["http_attempts"] == 1
    assert result["freshness_class"] != FRESH
    with OneShotDexGet(transport=httpx.MockTransport(handler)) as client:
        client.attempts = 1
        try:
            client.get_once(STAGE12_URL)
            raise AssertionError("second attempt must abort")
        except Stage12Error as exc:
            assert exc.code == "HTTP_BUDGET"
    assert MAX_HTTP_REQUESTS == 1


def test_token_orm_has_token_address_not_mint() -> None:
    columns = set(sa_inspect(Token).columns.keys())
    assert "token_address" in columns
    assert "mint" not in columns
    assert catalog_token_lookup_column() == "token_address"
    assert "mint" not in Token.__mapper__.columns


def test_reporting_crash_after_successful_get_does_not_repeat_http(tmp_path) -> None:
    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(200, json=_pair())

    ledger = tmp_path / "crash.json"

    def boom(_report: dict) -> None:
        raise RuntimeError("reporting crash")

    try:
        run_stage12_pair_probe(
            approval=STAGE12_APPROVAL,
            transport=httpx.MockTransport(handler),
            settings=get_settings(),
            ledger_path=ledger,
            report_hook=boom,
        )
        raise AssertionError("reporting must crash")
    except RuntimeError:
        pass
    assert hits["n"] == 1
    recovered = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        transport=httpx.MockTransport(handler),
        settings=get_settings(),
        ledger_path=ledger,
    )
    assert hits["n"] == 1
    assert recovered["recovered_from_ledger"] is True
    assert recovered["provider_request_issued"] is False
    assert recovered["http_attempts"] == 1
    assert recovered["executable_quote"] is False


def test_restart_with_exhausted_budget_does_not_reset(tmp_path) -> None:
    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(404, json=None)

    ledger = tmp_path / "exhausted.json"
    first = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        transport=httpx.MockTransport(handler),
        settings=get_settings(),
        ledger_path=ledger,
    )
    assert first["http_attempts"] == 1
    second = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        transport=httpx.MockTransport(handler),
        settings=get_settings(),
        ledger_path=ledger,
    )
    assert hits["n"] == 1
    assert second["recovered_from_ledger"] is True
    assert second["http_attempts"] == 1


def test_reserved_without_response_fails_closed(tmp_path) -> None:
    ledger = IsolatedRequestLedger(tmp_path / "reserved.json", max_attempts=1)
    ledger.reserve_attempt(url=STAGE12_URL)
    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(200, json=_pair())

    result = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        transport=httpx.MockTransport(handler),
        settings=get_settings(),
        ledger_path=tmp_path / "reserved.json",
    )
    assert hits["n"] == 0
    assert result["aborted"] == "HTTP_BUDGET"
    assert result["provider_request_issued"] is False


def test_corrupt_ledger_fails_closed(tmp_path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not-json", encoding="utf-8")
    hits = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        hits["n"] += 1
        return httpx.Response(200, json=_pair())

    result = run_stage12_pair_probe(
        approval=STAGE12_APPROVAL,
        transport=httpx.MockTransport(handler),
        settings=get_settings(),
        ledger_path=path,
    )
    assert hits["n"] == 0
    assert result["aborted"] == "BUDGET_UNRECOVERABLE"
    try:
        IsolatedRequestLedger(path).load()
        raise AssertionError("corrupt ledger must raise")
    except LedgerError as exc:
        assert exc.code == "BUDGET_UNRECOVERABLE"
