"""Stage 19 offline fee-model and simulation audit. No live HTTP/RPC."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path

from app.config import get_settings
from app.services.onchain_observation import STATUS_VERIFIED, VerifiedOnChainObservation
from app.services.pumpswap_amm_reference import (
    BUY_LP_STAYS_IN_VAULT,
    FEE_COMBINED_BPS_ONE_CEIL,
    FEE_SUM_INDEPENDENT_CEILS,
    UNKNOWN,
    independent_ceil_bps,
    independent_round_trip,
    raw_from_ui,
    split_gross_fees,
)
from app.services.pumpswap_fee_config import MIN_GLOBAL_CONFIG_BYTES, encode_pumpswap_global_config
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, PUMPSWAP_PROGRAM, WSOL_MINT
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.services.stage19_fee_audit import (
    STAGE18_SLOT,
    audit_global_config_tail,
    load_stage18_files,
    observation_from_stage18_report,
    run_stage19_fee_audit,
    verify_stage18_evidence,
)
from tests.test_combined_quote_evidence import NOW


def _obs(
    *,
    base_raw: int = 1_000_000_000,
    quote_raw: int = 1_000_000_000,
    base_decimals: int = 6,
    quote_decimals: int = 9,
) -> VerifiedOnChainObservation:
    return VerifiedOnChainObservation(
        token_mint=GATO_MINT,
        tracked_pool=GATO_POOL,
        pool_program_id=PUMPSWAP_PROGRAM,
        base_vault="GH91CTk66aLp2eqcjMUFBmYCQzBonGSpFFoqbt7ZJVbv",
        quote_vault="3pcj98B9o7gWRKQs1bwnMYr2Cc3mnRhC4mFpEJMKweud",
        base_reserve_raw=Decimal(base_raw),
        quote_reserve_raw=Decimal(quote_raw),
        base_ui_amount=Decimal(base_raw) / Decimal(10 ** base_decimals),
        quote_ui_amount=Decimal(quote_raw) / Decimal(10 ** quote_decimals),
        base_decimals=base_decimals,
        quote_decimals=quote_decimals,
        observation_slot=STAGE18_SLOT,
        slot_block_time=1795353210,
        slot_observed_at=NOW,
        retrieved_at=NOW,
        identity_certificate_ref="stage19_test",
        identity_certificate_slot=STAGE18_SLOT,
        identity_status="VERIFIED",
        reserve_status="VERIFIED",
        verification_status=STATUS_VERIFIED,
        identity_matches_observation_slot=True,
        identity_is_current_execution_guarantee=False,
        reserve_evidence={"liquidity_usd": None, "liquidity_usd_is_not_zero_when_missing": True},
        executable_quote=False,
    )


def test_stage18_historical_fees_and_unknown_tail() -> None:
    record, report, ledger_path, report_path = load_stage18_files()
    before_ledger = hashlib.sha256(ledger_path.read_bytes()).hexdigest()
    before_report = hashlib.sha256(report_path.read_bytes()).hexdigest()
    evidence = verify_stage18_evidence(record, report)
    assert evidence["consumed_two_attempts"] is True
    assert evidence["no_retries_in_methods"] is True
    assert evidence["snapshot_slot"] == STAGE18_SLOT
    assert evidence["pool_owner_is_pumpswap"] is True
    assert evidence["global_config_owner_is_pumpswap"] is True
    assert evidence["pool_discriminator_ok"] is True
    assert evidence["global_config_discriminator_ok"] is True
    assert evidence["global_config_data_len"] == 949
    assert evidence["pool_data_len"] == 301
    assert evidence["lp_fee_basis_points"] == 20
    assert evidence["protocol_fee_basis_points"] == 5
    assert evidence["coin_creator_fee_basis_points"] == 5
    assert evidence["base_reserve_raw"] == "35532863314517"
    assert evidence["quote_reserve_raw"] == "1165915463155"
    payload = record["payload"]["calls"][0]["rpc_result"]["value"][5]
    from app.services.pumpswap_pool_layout import pool_account_bytes

    tail = audit_global_config_tail(pool_account_bytes(payload))
    assert tail["tail_bytes"] == 628
    assert tail["tail_status"] == "UNKNOWN"
    assert tail["tail_decoded"] is False
    assert tail["guessed_offsets"] is False
    assert tail["in_repo_idl"] is False
    documented = encode_pumpswap_global_config(
        admin=GATO_MINT, lp_fee_basis_points=20, protocol_fee_basis_points=5, coin_creator_fee_basis_points=5
    )
    assert len(documented) == MIN_GLOBAL_CONFIG_BYTES
    assert hashlib.sha256(ledger_path.read_bytes()).hexdigest() == before_ledger
    assert hashlib.sha256(report_path.read_bytes()).hexdigest() == before_report


def test_unsupported_fee_semantics_and_incorrect_order() -> None:
    obs = _obs()
    settings = get_settings()
    unsupported = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=settings,
        now=NOW,
        lp_fee_bps=25,
        protocol_fee_bps=5,
        creator_fee_bps=5,
        virtual_quote_reserves=None,
    )
    assert unsupported.reject_reason == "UNSUPPORTED_POOL_MECHANICS"
    assert unsupported.executable_quote is False
    quote_in = 10_000_000
    documented = independent_round_trip(
        base_reserve=1_000_000_000,
        quote_reserve=1_000_000_000,
        quote_in=quote_in,
        lp_bps=20,
        protocol_bps=5,
        creator_bps=5,
        base_decimals=6,
        quote_decimals=9,
        fee_mode=FEE_SUM_INDEPENDENT_CEILS,
    )
    wrong_order = independent_round_trip(
        base_reserve=1_000_000_000,
        quote_reserve=1_000_000_000,
        quote_in=quote_in,
        lp_bps=20,
        protocol_bps=5,
        creator_bps=5,
        base_decimals=6,
        quote_decimals=9,
        apply_buy_fees_after_amm=True,
    )
    assert documented.buy_base_ui != wrong_order.buy_base_ui
    lp_stays = independent_round_trip(
        base_reserve=1_000_000_000,
        quote_reserve=1_000_000_000,
        quote_in=quote_in,
        lp_bps=20,
        protocol_bps=5,
        creator_bps=5,
        base_decimals=6,
        quote_decimals=9,
        buy_vault_policy=BUY_LP_STAYS_IN_VAULT,
    )
    assert lp_stays.buy.quote_reserve_after != documented.buy.quote_reserve_after


def test_incorrect_reserve_updates_and_rounding() -> None:
    documented = independent_round_trip(
        base_reserve=1_000_000_000,
        quote_reserve=1_000_000_000,
        quote_in=10_000_000,
        lp_bps=20,
        protocol_bps=5,
        creator_bps=5,
        base_decimals=6,
        quote_decimals=9,
    )
    original = independent_round_trip(
        base_reserve=1_000_000_000,
        quote_reserve=1_000_000_000,
        quote_in=10_000_000,
        lp_bps=20,
        protocol_bps=5,
        creator_bps=5,
        base_decimals=6,
        quote_decimals=9,
        sell_on_original_reserves=True,
    )
    assert documented.details["sell_used_post_buy_reserves"] is True
    assert original.details["sell_used_post_buy_reserves"] is False
    assert documented.sell_quote_ui != original.sell_quote_ui
    assert raw_from_ui(Decimal("0.0100000009"), 9) == 10_000_000
    lp, protocol, creator, total = split_gross_fees(1, 20, 5, 5, mode=FEE_SUM_INDEPENDENT_CEILS)
    combined_total = split_gross_fees(1, 20, 5, 5, mode=FEE_COMBINED_BPS_ONE_CEIL)[3]
    assert total == 3
    assert combined_total == 1
    assert independent_ceil_bps(10_000_000, 20) == 20_000


def test_tiny_large_insufficient_and_high_impact() -> None:
    settings = get_settings()
    tiny = independent_round_trip(
        base_reserve=1_000_000_000,
        quote_reserve=1_000_000_000,
        quote_in=1,
        lp_bps=20,
        protocol_bps=5,
        creator_bps=5,
        base_decimals=6,
        quote_decimals=9,
    )
    assert tiny.reject_reason == "INSUFFICIENT_LIQUIDITY"
    large = simulate_pumpswap_round_trip(
        _obs(),
        quote_in_ui=Decimal("2"),
        settings=settings,
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=5,
        virtual_quote_reserves=None,
    )
    assert large.reject_reason == "INSUFFICIENT_LIQUIDITY"
    impact = simulate_pumpswap_round_trip(
        _obs(base_raw=10_000_000, quote_raw=10_000_000),
        quote_in_ui=Decimal("0.001"),
        settings=settings,
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=5,
        virtual_quote_reserves=None,
    )
    assert impact.reject_reason == "HIGH_PRICE_IMPACT"
    assert impact.executable_quote is False


def test_missing_network_fees_and_no_executable(tmp_path: Path) -> None:
    envelope = run_stage19_fee_audit(settings=get_settings(), workdir=tmp_path)
    assert envelope["live_rpc"] is False
    assert envelope["live_http"] is False
    assert envelope["executable_quote"] is False
    assert envelope["buy_sell"] is False
    assert envelope["paper_fee_bps_unchanged"] == get_settings().paper_fee_bps
    assert envelope["mismatches"] == []
    rows = envelope["trade_size_audit"]["rows"]
    assert len(rows) == 4
    for row in rows:
        assert row["network_fee"] == UNKNOWN
        assert row["priority_fee"] == UNKNOWN
        assert row["sol_usd"] == UNKNOWN
        assert row["executable_quote"] is False
        assert row["slippage_allowance_applied"] is False
    assert envelope["cost_categories"]["network_fees"] == UNKNOWN
    obs = observation_from_stage18_report(load_stage18_files()[1])
    production = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=get_settings(),
        now=obs.slot_observed_at,
        lp_fee_bps=20,
        protocol_fee_bps=5,
        creator_fee_bps=5,
        virtual_quote_reserves=None,
    )
    assert production.network_fee == UNKNOWN
    assert production.priority_fee == UNKNOWN
    assert production.status == "ESTIMATED"
    assert str(production.buy_base_ui) == "303.846744"
    assert str(production.sell_quote_ui) == "0.009940089"
    assert production.executable_quote is False
    gato = envelope["gato_readonly"]
    if gato.get("gato_found"):
        assert gato["gato_quantity"] == "4.911132323928662266"
    assert (tmp_path / "report.json").exists()
    live_ledger = Path("data/stage18_live/rpc_ledger.json")
    assert envelope["stage18_ledger_sha256"] == hashlib.sha256(live_ledger.read_bytes()).hexdigest()
