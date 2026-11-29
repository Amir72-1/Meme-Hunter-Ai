"""Stage 15 live-RPC gates. Mocked HTTP only in pytest."""

from __future__ import annotations

from app.config import get_settings
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage14_rpc_snapshot import (
    STAGE14_APPROVAL,
    STAGE15_APPROVAL,
    run_stage14_rpc_snapshot,
)
from app.services.stage15_live_rpc import run_stage15_live_rpc
from tests.test_stage14_rpc_snapshot import FRESH_BLOCK, RpcScript, SLOT


def test_stage14_still_refuses_live_network(tmp_path) -> None:
    script = RpcScript()
    result = run_stage14_rpc_snapshot(
        approval=STAGE14_APPROVAL,
        ledger_path=tmp_path / "s14.json",
        transport=script.transport(),
        allow_network=True,
        settings=get_settings(),
    )
    assert result["aborted"] == "LIVE_RPC_DISABLED"
    assert script.hits == []


def test_stage15_mocked_discovery_budget_and_no_executable(tmp_path) -> None:
    script = RpcScript()
    script.block_time = FRESH_BLOCK
    script.snapshot_slot = SLOT
    script.discovery_slot = SLOT
    envelope = run_stage15_live_rpc(
        approval=STAGE15_APPROVAL,
        allow_network=False,
        transport=script.transport(),
        workdir=tmp_path,
        settings=get_settings(),
    )
    snap = envelope["snapshot"]
    assert script.hits == ["getMultipleAccounts", "getMultipleAccounts", "getBlockTime"]
    assert snap["http_attempts"] == 3
    assert snap["cross_request_discovery"] is True
    assert snap["pool_address"] == GATO_POOL
    assert snap["expected_base_mint"] == GATO_MINT
    assert snap["executable_quote"] is False
    assert envelope["buy_sell"] is False
    assert envelope["production_writes"] is False
    assert (tmp_path / "rpc_ledger.json").exists()
    assert (tmp_path / "report.json").exists()


def test_stage15_reporting_crash_does_not_repeat(tmp_path) -> None:
    script = RpcScript()

    def boom(_report: dict) -> None:
        raise RuntimeError("report crash")

    try:
        run_stage14_rpc_snapshot(
            approval=STAGE15_APPROVAL,
            ledger_path=tmp_path / "crash.json",
            transport=script.transport(),
            allow_network=False,
            snapshot_addresses=None,
            settings=get_settings(),
            report_hook=boom,
        )
        raise AssertionError("must crash")
    except RuntimeError:
        pass
    assert script.hits == ["getMultipleAccounts", "getMultipleAccounts", "getBlockTime"]
    recovered = run_stage14_rpc_snapshot(
        approval=STAGE15_APPROVAL,
        ledger_path=tmp_path / "crash.json",
        transport=script.transport(),
        allow_network=False,
        snapshot_addresses=None,
        settings=get_settings(),
    )
    assert script.hits == ["getMultipleAccounts", "getMultipleAccounts", "getBlockTime"]
    assert recovered["recovered_from_ledger"] is True
    assert recovered["http_attempts"] == 3


def test_stage15_wrong_approval_and_preflight_zero_posts(tmp_path) -> None:
    script = RpcScript()
    denied = run_stage15_live_rpc(
        approval="nope",
        transport=script.transport(),
        workdir=tmp_path,
        settings=get_settings(),
    )
    assert denied["aborted"] == "APPROVAL_REQUIRED"
    assert script.hits == []
