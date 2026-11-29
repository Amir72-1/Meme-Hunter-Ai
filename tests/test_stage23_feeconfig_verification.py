"""Stage 23 FeeConfig snapshot. Mocked RPC only in pytest. No live Solana."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from app.config import get_settings
from app.services.pumpswap_fee_config import (
    CROSS_SLOT_FEE_EVIDENCE,
    encode_pumpswap_global_config,
    match_fee_slot_to_snapshot,
)
from app.services.pumpswap_feeconfig_layout import (
    FEE_CONFIG_DISCRIMINATOR,
    PUMP_FEE_PROGRAM_ID,
    SDK_GOLDEN_PUMP_AMM_FEE_CONFIG,
    decode_fee_config,
    encode_fee_config,
    load_sdk_mainnet_feeconfig_bytes,
    pump_amm_fee_config_pda,
    pump_bonding_fee_config_pda,
)
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, PUMPSWAP_PROGRAM, WSOL_MINT
from app.services.pumpswap_official_layout import OFFICIAL_GLOBAL_CONFIG_BYTES
from app.services.pumpswap_official_pool_layout import DEFAULT_PUBKEY, encode_official_pool, pump_pool_authority_pda
from app.services.pumpswap_sdk_reference import SdkFees, SdkFeeTier, calculate_fee_tier
from app.services.stage18_live_fees import STAGE18_BASE_VAULT, STAGE18_GLOBAL_CONFIG, STAGE18_QUOTE_VAULT
from app.services.stage23_feeconfig_verification import (
    STAGE23_APPROVAL,
    run_stage23_feeconfig_verification,
    run_stage23_snapshot,
    stage23_preflight,
)
from app.services.token_security import TOKEN_PROGRAM
from tests.test_combined_quote_evidence import NOW
from tests.test_pumpswap_liquidity import SLOT, _b64_account, _mint, _vault
from tests.test_stage14_rpc_snapshot import FRESH_BLOCK, STALE_BLOCK


def _gc(*, configurable: bool = True, extra_len: int | None = None) -> dict:
    pad = OFFICIAL_GLOBAL_CONFIG_BYTES - 321
    extra = bytearray(b"\x00" * pad)
    extra[940 - 321] = 1 if configurable else 0
    if extra_len is not None:
        extra = bytearray(b"\x00" * extra_len)
    raw = encode_pumpswap_global_config(
        admin=GATO_MINT,
        lp_fee_basis_points=20,
        protocol_fee_basis_points=5,
        coin_creator_fee_basis_points=5,
        extra=bytes(extra),
    )
    return _b64_account(PUMPSWAP_PROGRAM, raw)


def _pool(*, canonical: bool = True, virtual: int = 0, extra: bytes = b"", coin_creator: str | None = None) -> dict:
    creator = pump_pool_authority_pda(GATO_MINT) if canonical else DEFAULT_PUBKEY
    raw = encode_official_pool(
        base_mint=GATO_MINT,
        quote_mint=WSOL_MINT,
        base_vault=STAGE18_BASE_VAULT,
        quote_vault=STAGE18_QUOTE_VAULT,
        creator=creator,
        coin_creator=coin_creator or GATO_MINT,
        virtual_quote_reserves=virtual,
        protocol_fees=10,
        creator_fees=20,
        extra=extra,
    )
    return _b64_account(PUMPSWAP_PROGRAM, raw)


def _fees() -> bytes:
    return encode_fee_config(
        admin=GATO_MINT,
        flat_fees=SdkFees(25, 5, 0),
        fee_tiers=[
            SdkFeeTier(0, SdkFees(20, 5, 30)),
            SdkFeeTier(10**24, SdkFees(10, 5, 5)),
        ],
        stable_fee_tiers=[SdkFeeTier(0, SdkFees(3, 70, 10))],
    )


def _bundle(**overrides) -> list:
    rows = [
        overrides.get("pool", _pool()),
        overrides.get("base_vault", _vault(GATO_MINT, GATO_POOL, "35532863314517", 6)),
        overrides.get("quote_vault", _vault(WSOL_MINT, GATO_POOL, "1165915463155", 9)),
        overrides.get("base_mint", _mint(6)),
        overrides.get("quote_mint", _mint(9)),
        overrides.get("global_config", _gc()),
        overrides.get("fee_config", _b64_account(PUMP_FEE_PROGRAM_ID, _fees())),
    ]
    return rows


class FeeConfigRpc:
    def __init__(self) -> None:
        self.hits: list[str] = []
        self.snapshot = _bundle()
        self.slot: int | None = SLOT
        self.block_time: int | None = FRESH_BLOCK
        self.timeout = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        method = payload.get("method")
        self.hits.append(method)
        if self.timeout:
            raise httpx.TimeoutException("timeout")
        if method == "getMultipleAccounts":
            keys = (payload.get("params") or [[]])[0]
            pre = stage23_preflight()
            assert list(keys) == pre["account_list"]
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


def _run(tmp_path, script: FeeConfigRpc, **kwargs):
    return run_stage23_snapshot(
        approval=kwargs.pop("approval", STAGE23_APPROVAL),
        ledger_path=kwargs.pop("ledger_path", tmp_path / "s23.json"),
        transport=script.transport(),
        settings=get_settings(),
        now=NOW,
        **kwargs,
    )


def test_preflight_derives_sdk_golden_pda() -> None:
    pre = stage23_preflight()
    assert pre["ok"] is True
    assert pre["status"] == "READY"
    pda, _ = pump_amm_fee_config_pda()
    assert pda == SDK_GOLDEN_PUMP_AMM_FEE_CONFIG == pre["fee_config_pda"]
    bonding, _ = pump_bonding_fee_config_pda()
    assert bonding != pda
    assert pre["pump_fee_program_id"] == PUMP_FEE_PROGRAM_ID
    assert pre["additional_config_accounts_required"] is False
    assert pre["live_rpc"] is False


def test_sdk_fixture_decoder_and_tier_boundary() -> None:
    raw = load_sdk_mainnet_feeconfig_bytes()
    decoded = decode_fee_config(raw)
    assert decoded["status"] == "INSPECTED"
    assert decoded["revision"] == "POST_STABLE"
    assert decoded["discriminator_ok"] is True
    assert raw[:8] == FEE_CONFIG_DISCRIMINATOR
    tiers = decoded["fields"]["fee_tiers"]
    assert len(tiers) == 25
    assert tiers[0].market_cap_lamports_threshold == 0
    assert tiers[0].fees.creator_fee_bps == 30
    low = calculate_fee_tier(tiers, 100_000_000_000)
    assert low == tiers[0].fees
    boundary = next(tier for tier in tiers if tier.market_cap_lamports_threshold == 420_000_000_000)
    just_below = calculate_fee_tier(tiers, 419_999_999_999)
    at = calculate_fee_tier(tiers, 420_000_000_000)
    assert just_below == tiers[0].fees
    assert at == boundary.fees


def test_happy_path_not_executable(tmp_path) -> None:
    script = FeeConfigRpc()
    result = _run(tmp_path, script)
    assert script.hits == ["getMultipleAccounts", "getBlockTime"]
    assert result["http_attempts"] == 2
    assert result["executable_quote"] is False
    assert result["fee_config"]["status"] == "INSPECTED"
    assert result["pool"]["canonical_pump_pool"] is True
    assert result["base_mint_supply"] == 1
    assert result["applicable_fee_tier"]["lp_fee_bps"] == 20
    assert result["applicable_fee_tier"]["creator_fee_charged_bps"] == 30
    assert result["applicable_fee_tier"]["stage18_fees_not_used"] is True
    assert result["wsol_simulations"]
    assert all(row["status"] == "ESTIMATED" and row["executable_quote"] is False for row in result["wsol_simulations"])
    assert all(row["network_fee"] == "UNKNOWN" for row in result["wsol_simulations"])
    hist = result["historical_comparison"]["rows"][0]
    assert hist["stage18_mha"]["slot"] == 472553429
    assert hist["new_snapshot_is_not_stage18_reconstruction"] is True


def test_incorrect_feeconfig_pda_not_used_for_bonding() -> None:
    amm, _ = pump_amm_fee_config_pda()
    bonding, _ = pump_bonding_fee_config_pda()
    assert amm == SDK_GOLDEN_PUMP_AMM_FEE_CONFIG
    assert bonding != amm


def test_wrong_owner_and_discriminator_and_revision(tmp_path) -> None:
    owner = FeeConfigRpc()
    owner.snapshot = _bundle(fee_config=_b64_account(PUMPSWAP_PROGRAM, _fees()))
    assert _run(tmp_path, owner, ledger_path=tmp_path / "o.json")["fee_config"]["reject_reason"] == "WRONG_PROGRAM"

    disc = FeeConfigRpc()
    raw = bytearray(_fees())
    raw[:8] = b"\x00" * 8
    disc.snapshot = _bundle(fee_config=_b64_account(PUMP_FEE_PROGRAM_ID, bytes(raw)))
    assert _run(tmp_path, disc, ledger_path=tmp_path / "d.json")["fee_config"]["reject_reason"] == "UNSUPPORTED_CONFIG_LAYOUT"

    short = FeeConfigRpc()
    short.snapshot = _bundle(fee_config=_b64_account(PUMP_FEE_PROGRAM_ID, FEE_CONFIG_DISCRIMINATOR + b"\x00" * 20))
    assert _run(tmp_path, short, ledger_path=tmp_path / "s.json")["fee_config"]["reject_reason"] == "UNSUPPORTED_CONFIG_LAYOUT"


def test_missing_mint_supply_and_wrong_decimals(tmp_path) -> None:
    missing = FeeConfigRpc()
    mint = _mint(6)
    mint["data"]["parsed"]["info"].pop("supply")
    missing.snapshot = _bundle(base_mint=mint)
    out = _run(tmp_path, missing, ledger_path=tmp_path / "ms.json")
    assert out["base_mint_supply_reject"] == "MISSING_MINT_SUPPLY"
    assert out["wsol_simulations"] == []

    wrong = FeeConfigRpc()
    wrong.snapshot = _bundle(quote_vault=_vault(WSOL_MINT, GATO_POOL, "100", 8))
    failed = _run(tmp_path, wrong, ledger_path=tmp_path / "wd.json")
    assert failed["reserve_status"] == "REJECTED"
    assert failed["wsol_simulations"] == []


def test_unsupported_pool_and_negative_virtual(tmp_path) -> None:
    trunc = FeeConfigRpc()
    trunc.snapshot = _bundle(pool=_b64_account(PUMPSWAP_PROGRAM, b"\x00" * 20))
    bad = _run(tmp_path, trunc, ledger_path=tmp_path / "p.json")
    assert bad["identity_status"] == "REJECTED" or bad["pool"]["decode"]["reject_reason"]

    neg = FeeConfigRpc()
    neg.snapshot = _bundle(pool=_pool(virtual=-42))
    ok = _run(tmp_path, neg, ledger_path=tmp_path / "n.json")
    assert ok["virtual_reserves"]["virtual_quote_reserves"] == -42
    assert ok["virtual_reserves"]["status"] == "OK"
    assert ok["wsol_simulations"]


def test_noncanonical_uses_flat_fees(tmp_path) -> None:
    script = FeeConfigRpc()
    script.snapshot = _bundle(pool=_pool(canonical=False))
    result = _run(tmp_path, script, ledger_path=tmp_path / "nc.json")
    assert result["pool"]["canonical_pump_pool"] is False
    assert result["applicable_fee_tier"]["lp_fee_bps"] == 25
    assert result["applicable_fee_tier"]["creator_fee_bps"] == 0


def test_default_coin_creator_zeroes_creator_fee(tmp_path) -> None:
    script = FeeConfigRpc()
    script.snapshot = _bundle(pool=_pool(coin_creator=DEFAULT_PUBKEY))
    result = _run(tmp_path, script, ledger_path=tmp_path / "cc.json")
    assert result["applicable_fee_tier"]["creator_fee_charged_bps"] == 0


def test_cross_slot_and_stale_block_time(tmp_path) -> None:
    assert match_fee_slot_to_snapshot(snapshot_slot=1, fee_slot=2) == CROSS_SLOT_FEE_EVIDENCE
    missing = FeeConfigRpc()
    missing.block_time = None
    none = _run(tmp_path, missing, ledger_path=tmp_path / "bt.json")
    assert none["freshness_reject"] == "MISSING_BLOCK_TIME"
    stale = FeeConfigRpc()
    stale.block_time = STALE_BLOCK
    aged = _run(tmp_path, stale, ledger_path=tmp_path / "st.json")
    assert aged["freshness_class"] == "STALE_SLOT_TIME"
    noslot = FeeConfigRpc()
    noslot.slot = None
    empty = _run(tmp_path, noslot, ledger_path=tmp_path / "ns.json")
    assert empty["reject_reason"] == "MISSING_CONTEXT_SLOT"
    assert noslot.hits == ["getMultipleAccounts"]


def test_first_failure_and_reporting_crash(tmp_path) -> None:
    script = FeeConfigRpc()
    script.timeout = True
    result = _run(tmp_path, script, ledger_path=tmp_path / "to.json")
    assert script.hits == ["getMultipleAccounts"]
    assert result["http_attempts"] == 1
    recovered = _run(tmp_path, script, ledger_path=tmp_path / "to.json")
    assert script.hits == ["getMultipleAccounts"]
    assert recovered["recovered_from_ledger"] is True

    ok = FeeConfigRpc()
    ledger = tmp_path / "crash.json"

    def boom(_report: dict) -> None:
        raise RuntimeError("crash")

    try:
        _run(tmp_path, ok, ledger_path=ledger, report_hook=boom)
        raise AssertionError("must crash")
    except RuntimeError:
        pass
    assert ok.hits == ["getMultipleAccounts", "getBlockTime"]
    again = _run(tmp_path, ok, ledger_path=ledger)
    assert ok.hits == ["getMultipleAccounts", "getBlockTime"]
    assert again["recovered_from_ledger"] is True
    assert again["executable_quote"] is False


def test_wrapper_gates_no_network_and_no_quote(tmp_path) -> None:
    script = FeeConfigRpc()
    denied = run_stage23_feeconfig_verification(approval="nope", transport=script.transport(), workdir=tmp_path)
    assert denied["aborted"] == "APPROVAL_REQUIRED"
    assert script.hits == []
    assert denied["rpc_authorization"] == "NOT_APPROVED"
    assert denied["executable_quote"] is False
    offline = run_stage23_feeconfig_verification(approval=STAGE23_APPROVAL, workdir=tmp_path / "off")
    assert offline["aborted"] == "NETWORK_NOT_ENABLED"
    assert offline["snapshot"]["live_solana_rpc"] is False
    envelope = run_stage23_feeconfig_verification(
        approval=STAGE23_APPROVAL,
        transport=script.transport(),
        workdir=tmp_path / "ok",
        now=NOW,
        settings=get_settings(),
    )
    assert envelope["executable_quote"] is False
    assert envelope["buy_sell"] is False
    assert envelope["production_writes"] is False
    assert envelope["paper_auto_entry_enabled"] is False
    assert envelope["paper_auto_exit_enabled"] is False
    assert envelope["catalog_unchanged"] is True
    assert envelope["snapshot"]["paper_quote_created"] is False
    assert TOKEN_PROGRAM
    assert STAGE18_GLOBAL_CONFIG
    assert Path("app/services/pumpswap_quote_simulation.py").exists()
