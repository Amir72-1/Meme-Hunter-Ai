"""Stage 22 official SDK fee/quote verification. No Solana RPC. No production writes."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.config import get_settings
from app.services.pumpswap_official_pool_layout import (
    DEFAULT_PUBKEY,
    POOL_SIZE,
    decode_official_pool,
    is_canonical_pump_pool,
)
from app.services.pumpswap_pool_layout import DOCUMENTED_POOL_BYTES
from app.services.pumpswap_sdk_reference import (
    EVIDENCE_SDK,
    SdkFees,
    buy_quote_input,
    calculate_fee_tier,
    compute_fees_bps,
    pool_market_cap,
    sdk_fee,
    SdkFeeTier,
)
from app.services.pumpswap_virtual_reserves import (
    I128_MAX,
    MISSING,
    UNKNOWN,
    effective_quote_reserves,
    encode_i128_le,
)
from app.services.stage20_program_verification import STATUS_UNVERIFIED
from app.services.stage22_sdk_verification import (
    run_stage22_sdk_verification,
    sdk_provenance_integrity,
)


def test_sdk_pin_mit_and_integrity() -> None:
    pin = sdk_provenance_integrity()
    assert pin["ok"] is True
    assert pin["package"] == "@pump-fun/pump-swap-sdk"
    assert pin["pinned_version"] == "2.1.0"
    assert pin["license"] == "MIT"
    assert pin["dist_integrity"] == "sha512-O0ulb5In/pMzxpcWIkzU17N27HQNZhGGof4fhgXZUkRj/vDbrZsDrViNoouhR52bvtfRf61e/bSvEg/h+35ueA=="
    assert pin["tarball_sha256"] == "1ef56832347f06653acf154d8e2072f1bfc9343f0e6c203cf4517bb1948e8865"
    assert pin["npm_install_run"] is False
    assert pin["install_scripts_executed"] is False
    assert pin["idl_copied"] is False
    assert pin["github_public_clone"] is False
    assert pin["executable_quote"] is False
    tarball = Path("vendor/pump-fun-pump-swap-sdk/pump-swap-sdk-2.1.0.tgz")
    assert hashlib.sha256(tarball.read_bytes()).hexdigest() == pin["tarball_sha256"]


def test_sdk_fee_is_independent_ceil_not_floor() -> None:
    assert sdk_fee(1, 20) == 1
    assert sdk_fee(1, 5) == 1
    assert sdk_fee(10_000, 20) == 20
    independent = sdk_fee(1, 20) + sdk_fee(1, 5) + sdk_fee(1, 5)
    combined = sdk_fee(1, 30)
    assert independent == 3
    assert combined == 1
    assert independent != combined


def test_fee_tiers_and_market_cap_match_sdk_spec() -> None:
    tiers = [
        SdkFeeTier(100_000_000_000_000, SdkFees(15, 5, 5)),
        SdkFeeTier(500_000_000_000_000, SdkFees(20, 5, 5)),
        SdkFeeTier(2_500_000_000_000_000, SdkFees(15, 2, 3)),
    ]
    assert calculate_fee_tier(tiers, 1) == SdkFees(15, 5, 5)
    assert calculate_fee_tier(tiers, 500_000_000_000_000) == SdkFees(20, 5, 5)
    assert calculate_fee_tier(tiers, 2_500_000_000_000_001) == SdkFees(15, 2, 3)
    assert pool_market_cap(base_mint_supply=1_000_000, base_reserve=1_000_000, quote_reserve=2_000_000) == 2_000_000
    global_fees = compute_fees_bps(
        lp_fee_bps=42,
        protocol_fee_bps=42,
        creator_fee_bps=42,
        fee_config=None,
        creator=DEFAULT_PUBKEY,
        base_mint=DEFAULT_PUBKEY,
        base_mint_supply=1,
        base_reserve=1,
        quote_reserve=1,
    )
    assert global_fees == SdkFees(42, 42, 42)


def test_signed_virtual_reserves_isolated() -> None:
    ok = effective_quote_reserves(quote_vault_balance=100, virtual_quote_reserves=-42, protocol_fees=3, creator_fees=5)
    assert ok.status == "OK"
    assert ok.effective_quote_reserves == 58
    assert ok.real_quote_liquidity == 92
    assert ok.boost_sigma == -34
    missing = effective_quote_reserves(quote_vault_balance=100, virtual_quote_reserves=UNKNOWN)
    assert missing.reject_reason == MISSING
    overflow = effective_quote_reserves(quote_vault_balance=100, virtual_quote_reserves=I128_MAX)
    assert overflow.status == "REJECTED"
    assert encode_i128_le(-42) == (-42).to_bytes(16, "little", signed=True)


def test_buy_quote_input_uses_net_minus_one() -> None:
    result = buy_quote_input(
        quote=10_000_000,
        base_reserve=1_000_000_000,
        quote_reserve=1_000_000_000,
        virtual_quote_reserves=0,
        fees=SdkFees(20, 5, 5),
        coin_creator=DEFAULT_PUBKEY,
    )
    assert result["evidence"] == EVIDENCE_SDK
    assert result["input_amount_minus_one"] == result["internal_quote_without_fees"] - 1
    assert result["executable_quote"] is False


def test_short_pool_does_not_zero_missing_virtual() -> None:
    raw = b"\x00" * DOCUMENTED_POOL_BYTES
    from app.services.pumpswap_liquidity import POOL_DISCRIMINATOR

    raw = POOL_DISCRIMINATOR + raw[8:]
    decoded = decode_official_pool(raw)
    assert decoded["reject_reason"] == "PARTIAL_LAYOUT"
    assert decoded["fields"]["virtual_quote_reserves"] == UNKNOWN
    assert "virtual_quote_reserves" in decoded["missing_fields"]


def test_stage22_offline_no_executable(tmp_path: Path) -> None:
    live_ledger = Path("data/stage18_live/rpc_ledger.json")
    live_report = Path("data/stage18_live/report.json")
    sim = Path("app/services/pumpswap_quote_simulation.py")
    before_l = hashlib.sha256(live_ledger.read_bytes()).hexdigest()
    before_r = hashlib.sha256(live_report.read_bytes()).hexdigest()
    before_s = hashlib.sha256(sim.read_bytes()).hexdigest()
    settings = get_settings()
    envelope = run_stage22_sdk_verification(settings=settings, workdir=tmp_path)
    assert envelope["live_rpc"] is False
    assert envelope["live_http"] is False
    assert envelope["buy_sell"] is False
    assert envelope["executable_quote"] is False
    assert envelope["production_simulator_modified"] is False
    assert envelope["sdk"]["ok"] is True
    assert envelope["paper_fee_bps_unchanged"] == settings.paper_fee_bps
    assert envelope["paper_slippage_bps_unchanged"] == settings.paper_slippage_bps
    pool = envelope["stage18_pool"]
    assert pool["data_len"] == 301
    assert pool["pool_size_sdk"] == POOL_SIZE == 287
    assert pool["unknown_trailing_bytes"] == 14
    assert pool["canonical_pump_pool"] in {True, False}
    assert pool["fields"]["virtual_quote_reserves"] != UNKNOWN
    assert isinstance(pool["fields"]["virtual_quote_reserves"], int)
    assert envelope["virtual_reserves"]["unknown_not_coerced_to_zero"] is True
    hist = envelope["historical_simulation"]
    assert hist["on_chain_fee_schedule"]["status"] == "BLOCKED"
    assert hist["status"] == "COMPARED_WITH_GLOBALCONFIG_FALLBACK"
    assert len(hist["rows"]) == 4
    for row in hist["rows"]:
        assert row["network_fee"] == UNKNOWN
        assert row["priority_fee"] == UNKNOWN
        assert row["executable_quote"] is False
    counts = envelope["compatibility"]["counts"]
    assert counts[STATUS_UNVERIFIED] >= 1
    assert envelope["compatibility"]["allows_executable_quote"] is False
    assert envelope["sdk_parity_is_not_onchain_proof"] is True
    assert hashlib.sha256(live_ledger.read_bytes()).hexdigest() == before_l
    assert hashlib.sha256(live_report.read_bytes()).hexdigest() == before_r
    assert hashlib.sha256(sim.read_bytes()).hexdigest() == before_s


def test_canonical_pda_helper_is_deterministic() -> None:
    mint = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"
    first = is_canonical_pump_pool("11111111111111111111111111111111", mint)
    second = is_canonical_pump_pool("11111111111111111111111111111111", mint)
    assert first is second is False
