"""Stage 17 PumpSwap fee-configuration research. Offline only. No live RPC."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from app.config import get_settings
from app.services.onchain_observation import compose_onchain_observation
from app.services.pumpswap_fee_config import (
    CROSS_SLOT_FEE_EVIDENCE,
    GLOBAL_CONFIG_DISCRIMINATOR,
    MIN_GLOBAL_CONFIG_BYTES,
    MISSING_FEE_ACCOUNT,
    encode_pumpswap_global_config,
    inspect_pumpswap_global_config,
    match_fee_slot_to_snapshot,
    pumpswap_fee_research,
    pumpswap_global_config_pda,
)
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
    assemble_onchain_liquidity,
    encode_pumpswap_pool,
)
from app.services.pumpswap_pair_identity import assemble_pair_identity
from app.services.pumpswap_pool_layout import inspect_pumpswap_pool_layout
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.services.stage16_fee_analysis import analyze_stage16_fees, load_stage15_files, verify_stage15_evidence
from tests.test_combined_quote_evidence import NOW
from tests.test_pumpswap_liquidity import BASE_VAULT, QUOTE_VAULT, _b64_account, _mint, _pool_account, _vault


def _obs():
    kwargs = dict(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "19601828931815", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1898481720483", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=1,
        block_time=int((NOW - timedelta(seconds=4)).timestamp()),
        now=NOW,
        settings=get_settings(),
    )
    identity = assemble_pair_identity(**kwargs)
    reserves = assemble_onchain_liquidity(**kwargs, retrieved_at=NOW)
    return compose_onchain_observation(identity=identity, reserves=reserves, now=NOW)


def test_stage15_offsets_remain_consistent() -> None:
    record, report = load_stage15_files()
    evidence = verify_stage15_evidence(record, report)
    assert evidence["consumed_three_attempts"] is True
    result = analyze_stage16_fees(settings=get_settings())
    assert result["layout"]["data_len"] == 301
    assert result["layout"]["extra_undocumented_bytes"] == 58
    assert result["layout"]["identity_base_mint"] == GATO_MINT
    pool = inspect_pumpswap_pool_layout(
        _b64_account(PUMPSWAP_PROGRAM, encode_pumpswap_pool(
            base_mint=GATO_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT
        )),
        GATO_POOL,
    )
    assert pool.status == "INSPECTED"
    assert pool.details["lp_protocol_fees_on_chain_verified"] is False


def test_documented_global_config_layout_and_pda() -> None:
    address, bump = pumpswap_global_config_pda()
    assert bump >= 0
    assert len(address) >= 32
    admin = GATO_MINT
    raw = encode_pumpswap_global_config(
        admin=admin,
        lp_fee_basis_points=20,
        protocol_fee_basis_points=5,
        coin_creator_fee_basis_points=30,
    )
    assert len(raw) == MIN_GLOBAL_CONFIG_BYTES
    assert raw[:8] == GLOBAL_CONFIG_DISCRIMINATOR
    inspected = inspect_pumpswap_global_config(
        _b64_account(PUMPSWAP_PROGRAM, raw),
        context_slot=10,
        expected_address=address,
    )
    assert inspected.status == "INSPECTED"
    assert inspected.lp_fee_basis_points == 20
    assert inspected.protocol_fee_basis_points == 5
    assert inspected.coin_creator_fee_basis_points == 30
    assert inspected.layout_status == "DOCUMENTATION_CANDIDATE"
    assert inspected.details["layout_verified_on_chain"] is False


def test_unsupported_truncated_wrong_discriminator_wrong_owner() -> None:
    admin = GATO_MINT
    raw = encode_pumpswap_global_config(admin=admin, lp_fee_basis_points=20, protocol_fee_basis_points=5, coin_creator_fee_basis_points=1)
    truncated = inspect_pumpswap_global_config(_b64_account(PUMPSWAP_PROGRAM, raw[:100]))
    assert truncated.reject_reason == "TRUNCATED_ACCOUNT"
    bad = bytearray(raw)
    bad[0:8] = b"\x00" * 8
    wrong_disc = inspect_pumpswap_global_config(_b64_account(PUMPSWAP_PROGRAM, bytes(bad)))
    assert wrong_disc.reject_reason == "UNSUPPORTED_POOL_VERSION"
    wrong_owner = inspect_pumpswap_global_config(_b64_account(GATO_MINT, raw))
    assert wrong_owner.reject_reason == "WRONG_PROGRAM"


def test_missing_fee_account_unknown_creator_and_cross_slot() -> None:
    missing = inspect_pumpswap_global_config(None)
    assert missing.reject_reason == MISSING_FEE_ACCOUNT
    assert match_fee_slot_to_snapshot(snapshot_slot=472526751, fee_slot=472526752) == CROSS_SLOT_FEE_EVIDENCE
    assert match_fee_slot_to_snapshot(snapshot_slot=1, fee_slot=1) is None
    assert match_fee_slot_to_snapshot(snapshot_slot=None, fee_slot=1) == "MISSING_CONTEXT_SLOT"
    live = analyze_stage16_fees(settings=get_settings())
    assert live["unknown_costs"]["creator_fee_bps"] == "UNKNOWN"
    assert live["executable_quote"] is False


def test_vault_amm_rejects_virtual_reserves_and_does_not_need_them() -> None:
    obs = _obs()
    bonding = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=get_settings(),
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=0,
        virtual_quote_reserves=10**12,
    )
    assert bonding.reject_reason == "UNSUPPORTED_VIRTUAL_RESERVE_ASSUMPTION"
    assert bonding.executable_quote is False
    vault_only = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=get_settings(),
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=0,
        virtual_quote_reserves=None,
    )
    assert vault_only.status == "ESTIMATED"
    assert vault_only.executable_quote is False
    assert vault_only.details["pumpswap_amm_uses_vault_reserves_only"] is True
    unknown_creator = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=get_settings(),
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=None,
        virtual_quote_reserves=None,
    )
    assert unknown_creator.reject_reason == "MISSING_FEE_DATA"


def test_research_plan_is_not_executed() -> None:
    research = pumpswap_fee_research()
    assert research["sources"]["in_repo_idl"] is False
    assert research["sources"]["live_rpc"] is False
    assert research["virtual_reserves"]["required_for_pumpswap_amm"] is False
    assert research["lp_protocol_fees"]["silently_promoted_to_verified"] is False
    assert research["lp_protocol_fees"]["configuration_dependent"] is True
    assert research["creator_fee"]["assumed_zero"] is False
    assert research["future_readonly_rpc_plan"]["executed"] is False
    assert research["future_readonly_rpc_plan"]["minimum_http_posts"] == 2
    assert research["executable_quote"] is False
    address, _bump = pumpswap_global_config_pda()
    assert address in research["future_readonly_rpc_plan"]["required_accounts"][-1]
