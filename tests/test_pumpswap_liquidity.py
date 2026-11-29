"""PumpSwap on-chain liquidity adapter. Mocked RPC only. No live HTTP or orders."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import PaperOrder, PaperPortfolio
from app.services.paper_quote_service import FRESHNESS_PROVIDER, FRESHNESS_UNPROVEN
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    SLOT_TIME_CLOCK_SKEW_SECONDS,
    WSOL_MINT,
    assemble_onchain_liquidity,
    encode_pumpswap_pool,
    evaluate_slot_observation_age,
    inspect_pumpswap_pool_liquidity,
    json_parsed_account,
    plan_combined_quote,
)
from app.services.rpc_accounting import KIND_RATE_LIMITED, RpcAttemptBudget
from app.services.rpc_cooldown import clear_rpc_cooldown, get_cooldown_store
from app.services.solana_rpc import SolanaRpcClient
from app.services.token_security import TOKEN_2022_PROGRAM, TOKEN_PROGRAM
from app.timeutil import utc_now
from tests.dexscreener_fakes import run
from tests.test_paper_quotes import _token, _wipe

NOW = datetime(2026, 11, 14, 21, 0, tzinfo=timezone.utc)
SLOT = 469468963
BASE_VAULT = "5jMpkf4JF4noHftLgNKyPNh6roVfPSGSjuEk3U4eLKRa"
QUOTE_VAULT = "43DVcZR4kQFjh4Xm2i3DcneRxNjZp7HMud8yDrJWrDr8"
OTHER_MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"


def _b64_account(owner: str, raw: bytes) -> dict:
    return {
        "owner": owner,
        "lamports": 1,
        "executable": False,
        "data": [base64.b64encode(raw).decode("ascii"), "base64"],
    }


def _pool_account(owner: str = PUMPSWAP_PROGRAM, **fields) -> dict:
    raw = encode_pumpswap_pool(
        base_mint=fields.get("base_mint", GATO_MINT),
        quote_mint=fields.get("quote_mint", WSOL_MINT),
        base_vault=fields.get("base_vault", BASE_VAULT),
        quote_vault=fields.get("quote_vault", QUOTE_VAULT),
    )
    return _b64_account(owner, raw)


def _vault(mint: str, owner: str, amount: str, decimals: int, program: str = TOKEN_PROGRAM) -> dict:
    tag = "spl-token-2022" if program == TOKEN_2022_PROGRAM else "spl-token"
    return json_parsed_account(
        owner=program,
        parsed_type="account",
        program=tag,
        info={
            "mint": mint,
            "owner": owner,
            "tokenAmount": {
                "amount": amount,
                "decimals": decimals,
                "uiAmount": float(Decimal(amount) / (Decimal(10) ** decimals)),
                "uiAmountString": str(Decimal(amount) / (Decimal(10) ** decimals)),
            },
        },
    )


def _mint(decimals: int, program: str = TOKEN_PROGRAM, extensions=None) -> dict:
    tag = "spl-token-2022" if program == TOKEN_2022_PROGRAM else "spl-token"
    info = {"decimals": decimals, "isInitialized": True, "supply": "1", "mintAuthority": None, "freezeAuthority": None}
    if extensions is not None:
        info["extensions"] = extensions
    return json_parsed_account(owner=program, parsed_type="mint", program=tag, info=info)


def _accounts_bundle(**overrides) -> list:
    rows = [
        overrides.get("pool", _pool_account()),
        overrides.get("base_vault", _vault(GATO_MINT, GATO_POOL, "1000000000", 6)),
        overrides.get("quote_vault", _vault(WSOL_MINT, GATO_POOL, "2000000000", 9)),
        overrides.get("base_mint", _mint(6)),
        overrides.get("quote_mint", _mint(9)),
    ]
    return rows


class StepClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current = self.current + timedelta(seconds=seconds)


class LiquidityRpc:
    def __init__(self, clock: StepClock | None = None, advance_seconds: float = 0) -> None:
        self.calls: list[str] = []
        self.discovery = [_pool_account()]
        self.snapshot = _accounts_bundle()
        self.slot = SLOT
        self.block_time: int | None | httpx.Response = int(NOW.timestamp()) - 12
        self.rate_limit_next = 0
        self.error_method: str | None = None
        self.clock = clock
        self.advance_seconds = advance_seconds

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        method = payload.get("method")
        self.calls.append(method)
        if self.clock is not None and self.advance_seconds:
            self.clock.advance(self.advance_seconds)
        if self.rate_limit_next > 0:
            self.rate_limit_next -= 1
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate"})
        if self.error_method == method:
            return httpx.Response(500, json={"error": "provider"})
        if method == "getMultipleAccounts":
            params = payload.get("params") or []
            keys = params[0] if params else []
            values = self.discovery if len(keys) == 1 else self.snapshot
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"context": {"slot": self.slot}, "value": values},
                },
            )
        if method == "getBlockTime":
            if isinstance(self.block_time, httpx.Response):
                return self.block_time
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": self.block_time})
        return httpx.Response(404, json={"error": "not mocked"})

    def client(self, **kwargs) -> SolanaRpcClient:
        settings = get_settings()
        return SolanaRpcClient(
            settings=settings,
            transport=httpx.MockTransport(self.handler),
            cache_ttl_seconds=0,
            **kwargs,
        )


def _inspect(script: LiquidityRpc, **kwargs):
    async def body():
        async with script.client() as rpc:
            return await inspect_pumpswap_pool_liquidity(rpc, now=NOW, settings=get_settings(), **kwargs)

    return run(body())


def test_correct_pool_and_vault_mapping() -> None:
    script = LiquidityRpc()
    evidence = _inspect(script)
    assert script.calls == ["getMultipleAccounts", "getMultipleAccounts", "getBlockTime"]
    assert evidence.status == "VERIFIED"
    assert evidence.reject_reason is None
    assert evidence.base_mint == GATO_MINT
    assert evidence.quote_mint == WSOL_MINT
    assert evidence.base_vault == BASE_VAULT
    assert evidence.quote_vault == QUOTE_VAULT
    assert evidence.base_ui_amount == Decimal("1000")
    assert evidence.quote_ui_amount == Decimal("2")
    assert evidence.context_slot == SLOT
    assert evidence.freshness_basis == FRESHNESS_PROVIDER
    assert evidence.observed_at == datetime.fromtimestamp(int(NOW.timestamp()) - 12, tz=timezone.utc)
    assert evidence.liquidity_usd is None
    assert evidence.details["liquidity_is_executable_depth"] is False
    assert "getAccountInfo" not in script.calls


def test_wrong_program_owner() -> None:
    script = LiquidityRpc()
    script.discovery = [_pool_account(owner=TOKEN_PROGRAM)]
    script.snapshot = _accounts_bundle(pool=_pool_account(owner=TOKEN_PROGRAM))
    evidence = _inspect(script)
    assert evidence.status == "REJECTED"
    assert evidence.reject_reason == "WRONG_PROGRAM"


def test_wrong_token_mint() -> None:
    script = LiquidityRpc()
    bad = _pool_account(base_mint=OTHER_MINT)
    script.discovery = [bad]
    script.snapshot = _accounts_bundle(pool=bad, base_vault=_vault(OTHER_MINT, GATO_POOL, "1", 6), base_mint=_mint(6))
    evidence = _inspect(script)
    assert evidence.reject_reason == "WRONG_TOKEN_MINT"


def test_incorrect_token_decimals() -> None:
    script = LiquidityRpc()
    script.snapshot = _accounts_bundle(
        base_vault=_vault(GATO_MINT, GATO_POOL, "1000000000", 9),
        base_mint=_mint(6),
    )
    evidence = _inspect(script)
    assert evidence.reject_reason == "INVALID_TOKEN_DECIMALS"


def test_mixed_slots_rejected() -> None:
    settings = get_settings()
    evidence = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=100,
        block_time=int(NOW.timestamp()) - 5,
        now=NOW,
        settings=settings,
        account_slots={"pool": 100, "base_vault": 101},
    )
    assert evidence.reject_reason == "INCONSISTENT_SLOTS"
    assert evidence.base_amount_raw is None


def test_missing_block_time() -> None:
    script = LiquidityRpc()
    script.block_time = None
    evidence = _inspect(script)
    assert evidence.reject_reason == "MISSING_BLOCK_TIME"
    assert evidence.observed_at is None
    assert evidence.freshness_basis == FRESHNESS_UNPROVEN
    assert evidence.retrieved_at is not None
    assert evidence.observed_at != evidence.retrieved_at


def test_rpc_latency_clock_accepts_slot_that_looked_future_at_inspect_start() -> None:
    start = NOW
    clock = StepClock(start)
    script = LiquidityRpc(clock=clock, advance_seconds=3)
    script.block_time = int((start + timedelta(seconds=4)).timestamp())

    async def body():
        async with script.client() as rpc:
            return await inspect_pumpswap_pool_liquidity(
                rpc, now=None, settings=get_settings(), clock=clock
            )

    evidence = run(body())
    assert clock.current >= start + timedelta(seconds=9)
    assert evidence.status == "VERIFIED"
    assert evidence.reject_reason is None
    assert evidence.details["freshness_clock_is_post_rpc"] is True
    start_eval = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000000", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "2000000000", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=script.block_time,
        now=start,
        settings=get_settings(),
    )
    assert start_eval.reject_reason == "FUTURE_SLOT_TIME"


def test_genuine_future_slot_beyond_skew_rejected() -> None:
    observed, age, reason, basis = evaluate_slot_observation_age(
        block_time=int((NOW + timedelta(seconds=5)).timestamp()),
        now=NOW,
        settings=get_settings(),
    )
    assert reason == "FUTURE_SLOT_TIME"
    assert basis == FRESHNESS_PROVIDER
    assert observed is not None
    assert age is not None and age < -SLOT_TIME_CLOCK_SKEW_SECONDS
    within = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1000000000", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=int(NOW.timestamp()) + 1,
        now=NOW,
        settings=get_settings(),
    )
    assert within.status == "VERIFIED"
    invalid = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1000000000", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=-1,
        now=NOW,
        settings=get_settings(),
    )
    assert invalid.reject_reason == "INVALID_BLOCK_TIME"


def test_inspect_start_clock_does_not_mark_current_slot_future() -> None:
    script = LiquidityRpc()
    script.block_time = int(utc_now().timestamp()) - 2

    async def body():
        async with script.client() as rpc:
            return await inspect_pumpswap_pool_liquidity(rpc, now=None, settings=get_settings())

    evidence = run(body())
    assert evidence.status == "VERIFIED"
    assert evidence.reject_reason is None
    assert evidence.freshness_basis == FRESHNESS_PROVIDER


def test_stale_and_future_slot_time() -> None:
    settings = get_settings()
    stale = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1000000000", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=int((NOW - timedelta(seconds=61)).timestamp()),
        now=NOW,
        settings=settings,
    )
    assert stale.reject_reason == "STALE_SLOT_TIME"
    future = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1000000000", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=int((NOW + timedelta(seconds=5)).timestamp()),
        now=NOW,
        settings=settings,
    )
    assert future.reject_reason == "FUTURE_SLOT_TIME"


def test_token_2022_account_handling() -> None:
    ok = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000", 6, TOKEN_2022_PROGRAM),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1000000000", 9),
        base_mint_account=_mint(6, TOKEN_2022_PROGRAM),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=int(NOW.timestamp()) - 3,
        now=NOW,
        settings=get_settings(),
    )
    assert ok.status == "VERIFIED"
    assert ok.details["base_token_standard"] == "token-2022"
    fee = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000", 6, TOKEN_2022_PROGRAM),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1000000000", 9),
        base_mint_account=_mint(6, TOKEN_2022_PROGRAM, extensions=[{"extension": "transferFeeConfig"}]),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=int(NOW.timestamp()) - 3,
        now=NOW,
        settings=get_settings(),
    )
    assert fee.reject_reason == "UNSUPPORTED_TOKEN_LAYOUT"
    binary = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_b64_account(TOKEN_2022_PROGRAM, b"\x00" * 165),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1", 9),
        base_mint_account=_mint(6, TOKEN_2022_PROGRAM),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=int(NOW.timestamp()) - 3,
        now=NOW,
        settings=get_settings(),
    )
    assert binary.reject_reason == "UNSUPPORTED_TOKEN_LAYOUT"


def test_rpc_rate_limited() -> None:
    limited = LiquidityRpc()
    limited.rate_limit_next = 10

    async def boom():
        async with limited.client(stop_on_first_429=True) as rpc:
            return await inspect_pumpswap_pool_liquidity(rpc, now=utc_now())

    evidence = run(boom())
    assert evidence.status == "UNAVAILABLE"
    assert evidence.reject_reason == "RPC_RATE_LIMITED"
    clear_rpc_cooldown()


def test_rpc_budget_exhausted() -> None:
    clear_rpc_cooldown()
    budgeted = LiquidityRpc()

    async def empty():
        async with budgeted.client(attempt_budget=RpcAttemptBudget(0), stop_on_first_429=True) as rpc:
            return await inspect_pumpswap_pool_liquidity(rpc, now=utc_now())

    skipped = run(empty())
    assert skipped.reject_reason == "RPC_BUDGET_EXHAUSTED"
    assert skipped.rpc_calls == 0


def test_rpc_cooldown_blocks_without_http() -> None:
    get_cooldown_store().activate(
        until_at=utc_now() + timedelta(seconds=60),
        reason=KIND_RATE_LIMITED,
        retry_after_seconds=None,
        backoff_seconds=60,
        consecutive_429=3,
    )
    async def blocked():
        async with LiquidityRpc().client() as rpc:
            return await inspect_pumpswap_pool_liquidity(rpc, now=utc_now())

    cooled = run(blocked())
    assert cooled.reject_reason == "RPC_COOLDOWN"
    assert cooled.rpc_calls == 0
    clear_rpc_cooldown()


def test_no_paper_orders_or_portfolio_changes() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        _token(session, pair=GATO_POOL)
        before_orders = session.scalar(select(func.count()).select_from(PaperOrder))
        before_books = session.scalar(select(func.count()).select_from(PaperPortfolio))
        evidence = _inspect(LiquidityRpc())
        assert evidence.status == "VERIFIED"
        session.expire_all()
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == before_orders
        assert session.scalar(select(func.count()).select_from(PaperPortfolio)) == before_books
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
        assert settings.paper_auto_trading is False
        assert settings.paper_max_quote_age_seconds == 60.0
        plan = plan_combined_quote(price_observed_at=NOW, liquidity=evidence, settings=settings)
        assert plan["would_connect_to_orders"] is False
        assert plan["timestamps_are_independent"] is True
        assert plan["liquidity_freshness_seconds"] == 60.0
    finally:
        session.close()
