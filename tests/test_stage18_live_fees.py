"""Stage 18 six-account fee snapshot. Mocked RPC only in pytest."""

from __future__ import annotations

import json

import httpx

from app.config import get_settings
from app.services.pumpswap_fee_config import (
    CROSS_SLOT_FEE_EVIDENCE,
    GLOBAL_CONFIG_DISCRIMINATOR,
    UNSUPPORTED_CONFIG_LAYOUT,
    encode_pumpswap_global_config,
    match_fee_slot_to_snapshot,
)
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, PUMPSWAP_PROGRAM, WSOL_MINT
from app.services.stage18_live_fees import (
    STAGE18_ADDRESSES,
    STAGE18_APPROVAL,
    STAGE18_BASE_VAULT,
    STAGE18_GLOBAL_CONFIG,
    STAGE18_QUOTE_VAULT,
    run_stage18_fee_snapshot,
    run_stage18_live_fees,
)
from tests.test_combined_quote_evidence import NOW
from tests.test_pumpswap_liquidity import SLOT, _b64_account, _mint, _pool_account, _vault
from tests.test_stage14_rpc_snapshot import FRESH_BLOCK, STALE_BLOCK


def _config_account(
    *,
    lp: int = 20,
    protocol: int = 5,
    creator: int = 30,
    extra: bytes = b"",
    owner: str = PUMPSWAP_PROGRAM,
    raw: bytes | None = None,
):
    body = raw if raw is not None else encode_pumpswap_global_config(
        admin=GATO_MINT,
        lp_fee_basis_points=lp,
        protocol_fee_basis_points=protocol,
        coin_creator_fee_basis_points=creator,
        extra=extra,
    )
    return _b64_account(owner, body)


def _bundle() -> list:
    return [
        _pool_account(base_vault=STAGE18_BASE_VAULT, quote_vault=STAGE18_QUOTE_VAULT),
        _vault(GATO_MINT, GATO_POOL, "19601828931815", 6),
        _vault(WSOL_MINT, GATO_POOL, "1898481720483", 9),
        _mint(6),
        _mint(9),
    ]


class FeeRpc:
    def __init__(self) -> None:
        self.hits: list[str] = []
        self.snapshot = _bundle() + [_config_account()]
        self.slot: int | None = SLOT
        self.block_time: int | None = FRESH_BLOCK
        self.timeout = False
        self.http_error = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        method = payload.get("method")
        self.hits.append(method)
        if self.timeout:
            raise httpx.TimeoutException("timeout")
        if self.http_error:
            return httpx.Response(500, json={"error": "provider"})
        if method == "getMultipleAccounts":
            keys = (payload.get("params") or [[]])[0]
            assert list(keys) == STAGE18_ADDRESSES
            context = {"slot": self.slot} if self.slot is not None else {}
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": 1, "result": {"context": context, "value": self.snapshot}},
            )
        if method == "getBlockTime":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": self.block_time})
        return httpx.Response(404, json={"error": "not mocked"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def _run(tmp_path, script: FeeRpc, **kwargs):
    return run_stage18_fee_snapshot(
        approval=STAGE18_APPROVAL,
        ledger_path=kwargs.pop("ledger_path", tmp_path / "s18.json"),
        transport=script.transport(),
        settings=get_settings(),
        now=NOW,
        **kwargs,
    )


def test_correct_layout_not_executable(tmp_path) -> None:
    script = FeeRpc()
    result = _run(tmp_path, script)
    assert script.hits == ["getMultipleAccounts", "getBlockTime"]
    assert result["http_attempts"] == 2
    assert result["accounts_share_one_http_envelope"] is True
    assert result["global_config"]["discriminator_ok"] is True
    assert result["global_config"]["lp_fee_basis_points"] == 20
    assert result["global_config"]["protocol_fee_basis_points"] == 5
    assert result["global_config"]["coin_creator_fee_basis_points"] == 30
    assert result["freshness_class"] == "FRESH"
    assert result["verification_status"] == "VERIFIED"
    assert result["swap_model_supports_fees"] is True
    assert result["wsol_simulations"]
    assert all(row["executable_quote"] is False for row in result["wsol_simulations"])
    assert result["executable_quote"] is False
    assert result["paper_quote_created"] is False


def test_layout_failures(tmp_path) -> None:
    disc = FeeRpc()
    raw = bytearray(
        encode_pumpswap_global_config(
            admin=GATO_MINT, lp_fee_basis_points=20, protocol_fee_basis_points=5, coin_creator_fee_basis_points=1
        )
    )
    raw[:8] = b"\x00" * 8
    disc.snapshot = _bundle() + [_config_account(raw=bytes(raw))]
    assert _run(tmp_path, disc, ledger_path=tmp_path / "d.json")["global_config"]["reject_reason"] == UNSUPPORTED_CONFIG_LAYOUT

    owner = FeeRpc()
    owner.snapshot = _bundle() + [_config_account(owner=GATO_MINT)]
    assert _run(tmp_path, owner, ledger_path=tmp_path / "o.json")["global_config"]["reject_reason"] == "WRONG_PROGRAM"

    trunc = FeeRpc()
    trunc.snapshot = _bundle() + [_b64_account(PUMPSWAP_PROGRAM, b"\x00" * 20)]
    assert _run(tmp_path, trunc, ledger_path=tmp_path / "t.json")["global_config"]["reject_reason"] == "TRUNCATED_ACCOUNT"

    missing = FeeRpc()
    missing.snapshot = _bundle() + [None]
    assert _run(tmp_path, missing, ledger_path=tmp_path / "m.json")["global_config"]["reject_reason"] == "MISSING_FEE_ACCOUNT"

    fees = FeeRpc()
    fees.snapshot = _bundle() + [_config_account(lp=20, protocol=5, creator=50_000)]
    assert _run(tmp_path, fees, ledger_path=tmp_path / "f.json")["global_config"]["reject_reason"] == UNSUPPORTED_CONFIG_LAYOUT


def test_missing_and_stale_block_time(tmp_path) -> None:
    missing = FeeRpc()
    missing.block_time = None
    none = _run(tmp_path, missing, ledger_path=tmp_path / "bt.json")
    assert none["freshness_reject"] == "MISSING_BLOCK_TIME"
    stale = FeeRpc()
    stale.block_time = STALE_BLOCK
    aged = _run(tmp_path, stale, ledger_path=tmp_path / "st.json")
    assert aged["freshness_class"] == "STALE_SLOT_TIME"
    noslot = FeeRpc()
    noslot.slot = None
    empty = _run(tmp_path, noslot, ledger_path=tmp_path / "ns.json")
    assert empty["reject_reason"] == "MISSING_CONTEXT_SLOT"
    assert noslot.hits == ["getMultipleAccounts"]


def test_first_failure_skips_block_time(tmp_path) -> None:
    script = FeeRpc()
    script.timeout = True
    result = _run(tmp_path, script, ledger_path=tmp_path / "to.json")
    assert script.hits == ["getMultipleAccounts"]
    assert result["http_attempts"] == 1
    assert result["rpc_error"] == "TIMEOUT"
    recovered = _run(tmp_path, script, ledger_path=tmp_path / "to.json")
    assert script.hits == ["getMultipleAccounts"]
    assert recovered["recovered_from_ledger"] is True


def test_conflicting_slot_evidence() -> None:
    assert match_fee_slot_to_snapshot(snapshot_slot=1, fee_slot=2) == CROSS_SLOT_FEE_EVIDENCE
    assert match_fee_slot_to_snapshot(snapshot_slot=9, fee_slot=9) is None


def test_reporting_crash_no_duplicate(tmp_path) -> None:
    script = FeeRpc()
    ledger = tmp_path / "crash.json"

    def boom(_report: dict) -> None:
        raise RuntimeError("crash")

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


def test_live_wrapper_gates_and_no_quote_row(tmp_path) -> None:
    script = FeeRpc()
    denied = run_stage18_live_fees(approval="nope", transport=script.transport(), workdir=tmp_path)
    assert denied["aborted"] == "APPROVAL_REQUIRED"
    assert script.hits == []
    envelope = run_stage18_live_fees(
        approval=STAGE18_APPROVAL,
        transport=script.transport(),
        workdir=tmp_path / "ok",
        now=NOW,
        settings=get_settings(),
    )
    assert envelope["executable_quote"] is False
    assert envelope["buy_sell"] is False
    assert envelope["production_writes"] is False
    assert envelope["snapshot"]["global_config"]["address"] == STAGE18_GLOBAL_CONFIG
    assert envelope["snapshot"]["global_config"]["discriminator_hex"] == GLOBAL_CONFIG_DISCRIMINATOR.hex()
    assert envelope["snapshot"]["paper_quote_created"] is False
