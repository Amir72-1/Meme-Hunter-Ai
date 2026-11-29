"""Controlled security RPC budget and first-429 stop. Mocked HTTP only."""

from __future__ import annotations

from datetime import timedelta
from sqlalchemy import func, select

import httpx
import pytest

from app.config import get_settings
from app.database import get_session_factory
from app.models import (
    PaperOrder,
    PaperPortfolio,
    PaperPosition,
    Token,
    TokenRiskAssessment,
    TokenSecurityScan,
)
from app.services.rpc_accounting import KIND_BUDGET_EXHAUSTED, KIND_COOLDOWN_ACTIVE, KIND_RATE_LIMITED
from app.services.rpc_cooldown import get_cooldown_store
from app.services.security_scan import CONTROLLED_DEFAULT_MAX_ATTEMPTS, CONTROLLED_MAX_TOKENS, scan_tokens
from app.services.solana_rpc import SolanaRpcClient, SolanaRpcError
from app.timeutil import utc_now
from tests.dexscreener_fakes import TOKEN_A, TOKEN_B, run
from tests.test_security import RpcScript, _clean, mint_account

TOKEN_C = "TokenC333333333333333333333333333333333333333"


def _seed_tokens(addresses: list[str]) -> None:
    session = get_session_factory()()
    _clean(session)
    for index, address in enumerate(addresses):
        session.add(
            Token(
                token_address=address,
                name=f"T{index}",
                symbol=f"T{index}",
                chain="solana",
            )
        )
    session.commit()
    session.close()


def _paper_snapshot():
    session = get_session_factory()()
    orders = session.scalar(select(func.count()).select_from(PaperOrder)) or 0
    positions = session.scalar(select(func.count()).select_from(PaperPosition)) or 0
    cash = [
        row.cash_available_usd
        for row in session.scalars(select(PaperPortfolio)).all()
    ]
    session.close()
    return orders, positions, cash


def _no_sleep(monkeypatch) -> None:
    async def fake_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("app.services.solana_rpc.asyncio.sleep", fake_sleep)
    monkeypatch.setattr("app.services.solana_rpc.random.uniform", lambda _a, _b: 1.0)


def test_exactly_twelve_requests_cannot_become_thirteen(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    script = RpcScript()
    script.account = mint_account()

    async def body():
        from app.services.rpc_accounting import RpcAttemptBudget

        async with script.client() as rpc:
            rpc.attempt_budget = RpcAttemptBudget(max_attempts=CONTROLLED_DEFAULT_MAX_ATTEMPTS)
            rpc.stop_on_first_429 = True
            errors = []
            for index in range(20):
                try:
                    await rpc.rpc("getAccountInfo", [f"addr{index}", {"encoding": "jsonParsed"}])
                except SolanaRpcError as exc:
                    errors.append(exc)
                    break
            return rpc.accounting.copy(), errors

    accounting, errors = run(body())
    assert len(script.calls) == 12
    assert accounting.attempts == 12
    assert accounting.successes == 12
    assert accounting.stop_reason == KIND_BUDGET_EXHAUSTED
    assert errors
    assert errors[0].kind == KIND_BUDGET_EXHAUSTED
    assert errors[0].status_code != 429


def test_retries_count_toward_budget(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    script = RpcScript()
    script.account = mint_account()
    original = script.handler
    http_posts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        http_posts["n"] += 1
        if http_posts["n"] <= 2:
            payload = __import__("json").loads(request.content.decode())
            script.calls.append(payload.get("method"))
            return httpx.Response(503, json={"error": "busy"})
        return original(request)

    script.handler = handler  # type: ignore[method-assign]

    async def body():
        from app.services.rpc_accounting import RpcAttemptBudget

        async with script.client() as rpc:
            rpc.attempt_budget = RpcAttemptBudget(max_attempts=3)
            rpc.stop_on_first_429 = True
            await rpc.get_account_info("MintRetry11111111111111111111111111111111")
            try:
                await rpc.get_token_largest_accounts("MintRetry11111111111111111111111111111111")
            except SolanaRpcError as exc:
                return exc, rpc.accounting.copy()
            return None, rpc.accounting.copy()

    error, accounting = run(body())
    assert http_posts["n"] == 3
    assert accounting.attempts == 3
    assert accounting.retries == 2
    assert accounting.successes == 1
    assert error is not None
    assert error.kind == KIND_BUDGET_EXHAUSTED


def test_first_429_stops_immediately(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    script = RpcScript()
    script.account = mint_account()

    def handler(request: httpx.Request) -> httpx.Response:
        payload = __import__("json").loads(request.content.decode())
        script.calls.append(payload.get("method"))
        return httpx.Response(429, headers={"Retry-After": "120"}, json={"error": "rate"})

    script.handler = handler  # type: ignore[method-assign]

    async def body():
        from app.services.rpc_accounting import RpcAttemptBudget

        async with script.client() as rpc:
            rpc.attempt_budget = RpcAttemptBudget(max_attempts=12)
            rpc.stop_on_first_429 = True
            try:
                await rpc.get_account_info(TOKEN_A)
            except SolanaRpcError as first:
                try:
                    await rpc.get_token_largest_accounts(TOKEN_A)
                except SolanaRpcError as second:
                    return first, second, rpc.accounting.copy(), rpc.cooldown_active()
            return None, None, rpc.accounting.copy(), rpc.cooldown_active()

    first, second, accounting, cooling = run(body())
    assert first is not None
    assert first.kind == KIND_RATE_LIMITED
    assert first.status_code == 429
    assert second is not None
    assert second.kind in {KIND_COOLDOWN_ACTIVE, KIND_RATE_LIMITED}
    assert len(script.calls) == 1
    assert accounting.attempts == 1
    assert accounting.http_429 == 1
    assert accounting.retries == 0
    assert accounting.stop_reason == KIND_RATE_LIMITED
    assert cooling is True
    store = get_cooldown_store().snapshot()
    assert store.blocking is True or store.active is True
    assert store.reason == KIND_RATE_LIMITED


def test_active_cooldown_sends_zero_http(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    _seed_tokens([TOKEN_A, TOKEN_B, TOKEN_C])
    get_cooldown_store().activate(
        until_at=utc_now() + timedelta(hours=1),
        reason=KIND_RATE_LIMITED,
        retry_after_seconds=10.0,
        backoff_seconds=10.0,
        consecutive_429=1,
    )
    script = RpcScript()
    script.account = mint_account()
    session = get_session_factory()()

    async def body():
        async with script.client() as rpc:
            return await scan_tokens(
                session,
                rpc,
                get_settings(),
                force=True,
                controlled=True,
                max_rpc_attempts=12,
            )

    summary = run(body())
    session.close()
    assert script.calls == []
    assert summary.rpc_calls == 0
    assert summary.stop_reason == KIND_COOLDOWN_ACTIVE
    assert summary.tokens_scanned == 0
    assert summary.tokens_skipped_after_stop == 3
    assert summary.status == "partial"


def test_remaining_tokens_skipped_after_429(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    _seed_tokens([TOKEN_A, TOKEN_B, TOKEN_C])
    script = RpcScript()
    script.account = mint_account()
    script.largest = [{"address": TOKEN_A, "uiAmount": 10}]
    script._rate_remaining = 1
    session = get_session_factory()()

    async def body():
        async with script.client() as rpc:
            return await scan_tokens(
                session,
                rpc,
                get_settings(),
                force=True,
                controlled=True,
                max_rpc_attempts=12,
            )

    summary = run(body())
    assessments = list(session.scalars(select(TokenRiskAssessment)).all())
    session.close()
    assert len(script.calls) == 1
    assert summary.rpc_http_429 == 1
    assert summary.stop_reason == KIND_RATE_LIMITED
    assert summary.tokens_skipped_after_stop == 2
    assert summary.status == "partial"
    assert summary.tokens_considered == CONTROLLED_MAX_TOKENS
    assert len(assessments) == 1
    assert assessments[0].status in {"INSUFFICIENT_DATA", "LOW_CONFIDENCE"}


def test_partial_evidence_stays_unknown(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    _seed_tokens([TOKEN_A])
    script = RpcScript()
    script._rate_remaining = 1
    session = get_session_factory()()

    async def body():
        async with script.client() as rpc:
            return await scan_tokens(
                session,
                rpc,
                get_settings(),
                token_address=TOKEN_A,
                force=True,
                controlled=True,
                max_rpc_attempts=12,
            )

    summary = run(body())
    security = session.scalar(select(TokenSecurityScan))
    assessment = session.scalar(select(TokenRiskAssessment))
    session.close()
    assert summary.rpc_http_429 == 1
    assert security is not None
    assert security.mint_authority_status == "UNKNOWN"
    assert security.freeze_authority_status == "UNKNOWN"
    assert assessment is not None
    assert assessment.status == "INSUFFICIENT_DATA"
    assert assessment.risk_score is None
    assert assessment.completeness is not None
    assert security.mint_authority_status != "VERIFIED_REVOKED"


def test_method_and_attempt_counters(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    _seed_tokens([TOKEN_A])
    script = RpcScript()
    script.account = mint_account()
    script.largest = [{"address": TOKEN_A, "uiAmount": 50, "amount": "50"}]
    session = get_session_factory()()

    async def body():
        async with script.client() as rpc:
            summary = await scan_tokens(
                session,
                rpc,
                get_settings(),
                token_address=TOKEN_A,
                force=True,
                controlled=True,
                max_rpc_attempts=12,
            )
            return summary, rpc.accounting.copy()

    summary, accounting = run(body())
    session.close()
    assert accounting.attempts == len(script.calls)
    assert summary.rpc_calls == accounting.attempts
    assert summary.rpc_successes == accounting.successes
    assert summary.rpc_http_429 == 0
    assert accounting.attempts == accounting.successes
    assert set(accounting.methods) <= {"getAccountInfo", "getTokenSupply", "getTokenLargestAccounts"}
    assert accounting.methods["getAccountInfo"]["attempts"] >= 1
    assert accounting.methods["getTokenLargestAccounts"]["attempts"] == 1
    assert all(
        values["attempts"] == values["successes"] + values["failures"]
        for values in accounting.methods.values()
    )


def test_controlled_scan_does_not_change_paper_book(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    before = _paper_snapshot()
    _seed_tokens([TOKEN_A])
    script = RpcScript()
    script.account = mint_account()
    session = get_session_factory()()

    async def body():
        async with script.client() as rpc:
            return await scan_tokens(
                session,
                rpc,
                get_settings(),
                token_address=TOKEN_A,
                force=True,
                controlled=True,
            )

    run(body())
    session.close()
    assert _paper_snapshot() == before
    assert get_settings().paper_auto_entry_enabled is False
    assert get_settings().paper_auto_exit_enabled is False


def test_non_controlled_still_retries_429(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    script = RpcScript()
    script.account = mint_account()
    script._rate_remaining = 2

    async def body():
        async with script.client() as rpc:
            assert rpc.stop_on_first_429 is False
            assert rpc.attempt_budget is None
            result = await rpc.get_account_info(TOKEN_A)
            return result, rpc.accounting.copy()

    result, accounting = run(body())
    assert result is not None
    assert len(script.calls) == 3
    assert accounting.attempts == 3
    assert accounting.retries == 2
    assert accounting.http_429 == 2
    assert accounting.successes == 1
    assert accounting.stop_reason is None


def test_controlled_scan_caps_at_three_tokens(monkeypatch) -> None:
    _no_sleep(monkeypatch)
    _seed_tokens([TOKEN_A, TOKEN_B, TOKEN_C, "TokenD444444444444444444444444444444444444444"])
    script = RpcScript()
    script.account = mint_account()
    session = get_session_factory()()

    async def body():
        async with script.client() as rpc:
            return await scan_tokens(
                session,
                rpc,
                get_settings(),
                limit=25,
                force=True,
                controlled=True,
                max_rpc_attempts=12,
            )

    summary = run(body())
    session.close()
    assert summary.tokens_considered == 3
    assert summary.controlled is True
    assert summary.max_rpc_attempts == 12


def test_security_api_passes_controlled_budget(client, monkeypatch) -> None:
    captured: dict = {}

    async def fake_scan(*args, **kwargs):
        captured.update(kwargs)
        from app.services.security_scan import SecurityScanSummary

        return SecurityScanSummary(
            status="partial",
            tokens_considered=1,
            tokens_scanned=0,
            stop_reason=KIND_BUDGET_EXHAUSTED,
            rpc_calls=12,
            rpc_successes=12,
            rpc_http_429=0,
            controlled=True,
            max_rpc_attempts=12,
        )

    class Dummy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr("app.api.security.scan_tokens", fake_scan)
    monkeypatch.setattr("app.api.security.SolanaRpcClient", lambda **kwargs: Dummy())
    session = get_session_factory()()
    _clean(session)
    session.add(Token(token_address=TOKEN_A, name="A", symbol="A", chain="solana"))
    session.commit()
    session.close()

    batch = client.post(
        "/api/v1/security/scan",
        json={"limit": 3, "force": True, "controlled": True, "max_rpc_attempts": 12},
    )
    assert batch.status_code == 200
    body = batch.json()
    assert captured["controlled"] is True
    assert captured["max_rpc_attempts"] == 12
    assert body["rpc_attempts"] == 12
    assert body["stop_reason"] == KIND_BUDGET_EXHAUSTED
    assert body["controlled"] is True

    one = client.post(
        f"/api/v1/security/scan/{TOKEN_A}",
        params={"force": True, "controlled": True, "max_rpc_attempts": 8},
    )
    assert one.status_code == 200
    assert captured["token_address"] == TOKEN_A
    assert captured["controlled"] is True
    assert captured["max_rpc_attempts"] == 8
