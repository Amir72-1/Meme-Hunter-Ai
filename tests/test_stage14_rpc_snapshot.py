"""Stage 14 mocked Solana RPC snapshot pipeline. No live RPC or orders."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

import httpx
from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import PaperOrder, PaperPortfolio
from app.services.pilot_request_ledger import IsolatedRequestLedger
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    POOL_DISCRIMINATOR,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
    encode_pumpswap_pool,
)
from app.services.stage14_rpc_snapshot import (
    MAX_RETRIES,
    STAGE14_APPROVAL,
    run_stage14_rpc_snapshot,
)
from tests.test_combined_quote_evidence import NOW
from tests.test_paper_quotes import _wipe
from tests.test_pumpswap_liquidity import (
    BASE_VAULT,
    QUOTE_VAULT,
    SLOT,
    _b64_account,
    _mint,
    _pool_account,
    _vault,
)

ATOMIC_KEYS = [GATO_POOL, BASE_VAULT, QUOTE_VAULT, GATO_MINT, WSOL_MINT]
FRESH_BLOCK = int((NOW - timedelta(seconds=4)).timestamp())
STALE_BLOCK = int((NOW - timedelta(seconds=90)).timestamp())


def _bundle(**overrides) -> list:
    rows = [
        overrides.get("pool", _pool_account()),
        overrides.get("base_vault", _vault(GATO_MINT, GATO_POOL, "19601828931815", 6)),
        overrides.get("quote_vault", _vault(WSOL_MINT, GATO_POOL, "1898481720483", 9)),
        overrides.get("base_mint", _mint(6)),
        overrides.get("quote_mint", _mint(9)),
    ]
    return rows


def _thin_bundle() -> list:
    return [
        _pool_account(),
        _vault(GATO_MINT, GATO_POOL, "1000000000", 6),
        _vault(WSOL_MINT, GATO_POOL, "2000000000", 9),
        _mint(6),
        _mint(9),
    ]


class RpcScript:
    def __init__(self) -> None:
        self.hits: list[str] = []
        self.snapshot = _bundle()
        self.snapshot_slot = SLOT
        self.discovery = [_pool_account()]
        self.discovery_slot = SLOT
        self.block_time: int | None = FRESH_BLOCK
        self.timeout = False
        self.http_error_method: str | None = None
        self.rpc_error_method: str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.timeout:
            raise httpx.TimeoutException("timeout")
        payload = json.loads(request.content.decode())
        method = payload.get("method")
        self.hits.append(method)
        if self.http_error_method == method:
            return httpx.Response(500, json={"error": "provider"})
        if self.rpc_error_method == method:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "rpc"}})
        if method == "getMultipleAccounts":
            keys = (payload.get("params") or [[]])[0]
            if len(keys) == 1:
                values, slot = self.discovery, self.discovery_slot
            else:
                values, slot = self.snapshot, self.snapshot_slot
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": slot}, "value": values}},
            )
        if method == "getBlockTime":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": self.block_time})
        return httpx.Response(404, json={"error": "not mocked"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def _run(tmp_path, script: RpcScript, **kwargs):
    ledger = kwargs.pop("ledger_path", tmp_path / "stage14.json")
    args = {
        "approval": STAGE14_APPROVAL,
        "ledger_path": ledger,
        "transport": script.transport(),
        "settings": get_settings(),
        "snapshot_addresses": ATOMIC_KEYS,
        "now": NOW,
    }
    args.update(kwargs)
    return run_stage14_rpc_snapshot(**args)


def test_gates_make_zero_requests(tmp_path) -> None:
    script = RpcScript()
    denied = run_stage14_rpc_snapshot(approval="nope", ledger_path=tmp_path / "a.json", transport=script.transport())
    assert denied["aborted"] == "APPROVAL_REQUIRED"
    live = run_stage14_rpc_snapshot(
        approval=STAGE14_APPROVAL,
        ledger_path=tmp_path / "b.json",
        transport=script.transport(),
        allow_network=True,
    )
    assert live["aborted"] == "LIVE_RPC_DISABLED"
    assert script.hits == []
    assert MAX_RETRIES == 0


def test_valid_same_slot_snapshot_not_executable(tmp_path) -> None:
    script = RpcScript()
    result = _run(tmp_path, script)
    assert script.hits == ["getMultipleAccounts", "getBlockTime"]
    assert result["accounts_share_one_http_envelope"] is True
    assert result["block_time_is_separate_http"] is True
    assert result["context_slot"] == SLOT
    assert result["block_time"] == FRESH_BLOCK
    assert result["retrieved_at"] != result["slot_observed_at"]
    assert result["verification_status"] == "VERIFIED"
    assert result["executable_quote"] is False
    assert result["observation"]["identity_is_current_execution_guarantee"] is False
    sim = result["simulation"]
    assert sim["executable_quote"] is False
    assert sim["network_fee"] == "UNKNOWN"
    assert sim["priority_fee"] == "UNKNOWN"
    assert sim["pool_trading_fees"]["creator_fee_bps"] == "UNKNOWN"
    assert sim["reject_reason"] == "MISSING_FEE_DATA"
    assert sim["paper_fee_bps_unchanged"] == 30.0
    assert sim["paper_slippage_bps_unchanged"] == 50.0
    assert sim["price_impact"]["reported_separately_from_fees"] is True


def test_missing_mint_and_wrong_owners(tmp_path) -> None:
    missing = RpcScript()
    missing.snapshot = _bundle(base_mint=None)
    miss = _run(tmp_path / "m", missing)
    assert miss["identity_reject"] in {"MISSING_ACCOUNT", "MIXED_ACCOUNT_EVIDENCE"}
    assert miss["executable_quote"] is False

    owner = RpcScript()
    owner.snapshot = _bundle(pool=_pool_account(owner="11111111111111111111111111111111"))
    wrong = _run(tmp_path / "o", owner)
    assert wrong["identity_reject"] == "WRONG_PROGRAM"

    vault_mint = RpcScript()
    vault_mint.snapshot = _bundle(base_vault=_vault(WSOL_MINT, GATO_POOL, "19601828931815", 6))
    vm = _run(tmp_path / "v", vault_mint)
    assert vm["identity_reject"] == "WRONG_TOKEN_MINT"

    token_prog = RpcScript()
    token_prog.snapshot = _bundle(
        base_vault=_vault(GATO_MINT, GATO_POOL, "19601828931815", 6, program=PUMPSWAP_PROGRAM)
    )
    tp = _run(tmp_path / "t", token_prog)
    assert tp["identity_reject"] in {"WRONG_VAULT_OWNER", "WRONG_TOKEN_PROGRAM"}


def test_stale_and_missing_block_time(tmp_path) -> None:
    stale = RpcScript()
    stale.block_time = STALE_BLOCK
    result = _run(tmp_path / "s", stale)
    assert result["freshness_reject"] == "STALE_SLOT_TIME"
    assert "STALE_SLOT_TIME" in result["observation"]["reject_reasons"]
    missing = RpcScript()
    missing.block_time = None
    none = _run(tmp_path / "n", missing)
    assert none["freshness_reject"] == "MISSING_BLOCK_TIME"
    assert none["retrieved_at"] is not None
    assert none["slot_observed_at"] is None


def test_invalid_decimals_layout_and_version(tmp_path) -> None:
    dec = RpcScript()
    dec.snapshot = _bundle(base_vault=_vault(GATO_MINT, GATO_POOL, "19601828931815", 9))
    result = _run(tmp_path / "d", dec)
    assert result["identity_reject"] == "INVALID_TOKEN_DECIMALS"

    raw = bytearray(encode_pumpswap_pool(base_mint=GATO_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT))
    raw[0:8] = b"\x00" * 8
    bad = RpcScript()
    bad.snapshot = _bundle(pool=_b64_account(PUMPSWAP_PROGRAM, bytes(raw)))
    version = _run(tmp_path / "ver", bad)
    assert version["identity_reject"] == "UNSUPPORTED_POOL_VERSION"
    assert POOL_DISCRIMINATOR != bytes(raw[0:8])


def test_liquidity_fees_and_impact(tmp_path) -> None:
    empty = RpcScript()
    empty.snapshot = _bundle(base_vault=_vault(GATO_MINT, GATO_POOL, "0", 6))
    miss = _run(tmp_path / "e", empty, creator_fee_bps=0, virtual_quote_reserves=0)
    assert miss["reserve_reject"] == "MISSING_LIQUIDITY"
    assert miss["simulation"]["executable_quote"] is False

    thin = RpcScript()
    thin.snapshot = _thin_bundle()
    impact = _run(
        tmp_path / "i",
        thin,
        quote_in_ui=Decimal("0.5"),
        creator_fee_bps=0,
        virtual_quote_reserves=0,
    )
    assert impact["verification_status"] == "VERIFIED"
    assert impact["simulation"]["reject_reason"] == "HIGH_PRICE_IMPACT"

    fees = RpcScript()
    bad_fee = _run(tmp_path / "f", fees, lp_fee_bps=99, creator_fee_bps=0, virtual_quote_reserves=0)
    assert bad_fee["simulation"]["reject_reason"] == "UNSUPPORTED_POOL_MECHANICS"


def test_timeout_rpc_error_and_no_retry(tmp_path) -> None:
    timed = RpcScript()
    timed.timeout = True
    result = _run(tmp_path / "to", timed)
    assert result["rpc_error"] == "TIMEOUT"
    assert result["http_attempts"] == 1
    again = _run(tmp_path / "to", timed, ledger_path=tmp_path / "to" / "stage14.json")
    assert timed.hits == []
    assert again["recovered_from_ledger"] is True
    assert again["http_attempts"] == 1
    assert again["provider_request_issued"] is False

    err = RpcScript()
    err.http_error_method = "getMultipleAccounts"
    failed = _run(tmp_path / "er", err)
    assert failed["rpc_error"] == "HTTP_500"
    assert err.hits == ["getMultipleAccounts"]


def test_reporting_crash_restart_and_corrupt_ledger(tmp_path) -> None:
    script = RpcScript()
    ledger = tmp_path / "crash.json"

    def boom(_report: dict) -> None:
        raise RuntimeError("reporting crash")

    try:
        _run(tmp_path, script, ledger_path=ledger, report_hook=boom)
        raise AssertionError("must crash")
    except RuntimeError:
        pass
    assert script.hits == ["getMultipleAccounts", "getBlockTime"]
    recovered = _run(tmp_path, script, ledger_path=ledger)
    assert script.hits == ["getMultipleAccounts", "getBlockTime"]
    assert recovered["recovered_from_ledger"] is True
    assert recovered["http_attempts"] == 2
    assert recovered["executable_quote"] is False

    IsolatedRequestLedger(tmp_path / "reserved.json", max_attempts=2).reserve_attempt(url="https://api.mainnet-beta.solana.com")
    reserved_script = RpcScript()
    reserved = _run(tmp_path, reserved_script, ledger_path=tmp_path / "reserved.json")
    assert reserved["aborted"] == "HTTP_BUDGET"
    assert reserved_script.hits == []

    bad = tmp_path / "bad.json"
    bad.write_text("{nope", encoding="utf-8")
    corrupt_script = RpcScript()
    corrupt = _run(tmp_path, corrupt_script, ledger_path=bad)
    assert corrupt["aborted"] == "BUDGET_UNRECOVERABLE"
    assert corrupt_script.hits == []


def test_partial_account_and_conflicting_discovery_slots(tmp_path) -> None:
    partial = RpcScript()
    values = _bundle()
    values[2] = None
    partial.snapshot = values
    result = _run(tmp_path / "p", partial)
    assert result["identity_reject"] in {"MISSING_ACCOUNT", "MIXED_ACCOUNT_EVIDENCE"}

    disc = RpcScript()
    disc.discovery_slot = 1
    disc.snapshot_slot = 2
    crossed = run_stage14_rpc_snapshot(
        approval=STAGE14_APPROVAL,
        ledger_path=tmp_path / "cross.json",
        transport=disc.transport(),
        settings=get_settings(),
        snapshot_addresses=None,
        now=NOW,
    )
    assert disc.hits == ["getMultipleAccounts", "getMultipleAccounts", "getBlockTime"]
    assert crossed["cross_request_discovery"] is True
    assert crossed["accounts_share_one_http_envelope"] is False
    assert crossed["slot_relationship"] == "CROSS_REQUEST_DIFFERENT_SLOTS"
    assert crossed["discovery_slot"] == 1
    assert crossed["snapshot_slot"] == 2
    assert crossed["executable_quote"] is False


def test_no_orders_or_portfolio_writes(tmp_path) -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        before_o = session.scalar(select(func.count(PaperOrder.id))) or 0
        before_p = session.scalar(select(func.count(PaperPortfolio.id))) or 0
        result = _run(tmp_path, RpcScript(), creator_fee_bps=0, virtual_quote_reserves=0)
        assert result["buy_sell"] is False
        assert result["paper_quote_created"] is False
        assert result["production_writes"] is False
        assert (session.scalar(select(func.count(PaperOrder.id))) or 0) == before_o
        assert (session.scalar(select(func.count(PaperPortfolio.id))) or 0) == before_p
    finally:
        session.close()
