"""Stage 20 classifier. Official pin is Stage 21 provenance; missing-pin path still fail-closed."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path

from app.config import get_settings
from app.services.onchain_observation import STATUS_VERIFIED, VerifiedOnChainObservation
from app.services.pumpswap_amm_reference import (
    FEE_COMBINED_BPS_ONE_CEIL,
    FEE_SUM_INDEPENDENT_CEILS,
    independent_round_trip,
    split_gross_fees,
)
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL, PUMPSWAP_PROGRAM
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.services.stage20_program_verification import (
    STATUS_UNSUPPORTED,
    STATUS_UNVERIFIED,
    STATUS_VERIFIED,
    inventory_local_authoritative_sources,
    mha_generated_fixtures,
    run_stage20_program_verification,
)
from tests.test_combined_quote_evidence import NOW
from tests.test_stage19_fee_audit import _obs


def test_inventory_pins_official_idl_without_copying_it() -> None:
    inventory = inventory_local_authoritative_sources()
    assert inventory["official_idl_present"] is True
    assert inventory["official_idl_copied_into_repo"] is False
    assert inventory["official_program_source_present"] is False
    assert inventory["official_test_vectors_present"] is False
    assert inventory["copied_upstream_source"] is False
    assert inventory["license"] == "UNDECLARED"
    assert inventory["official_idl_pin"]["program_id"] == PUMPSWAP_PROGRAM
    assert inventory["rust_source_files"] == []
    assert inventory["fabricated_idl"] is False
    assert inventory["third_party_reverse_engineering_accepted"] is False
    assert inventory["live_rpc"] is False


def test_missing_official_sources_search_root(tmp_path: Path) -> None:
    inventory = inventory_local_authoritative_sources(tmp_path)
    assert inventory["official_idl_present"] is False
    envelope = run_stage20_program_verification(settings=get_settings(), workdir=tmp_path / "out", search_root=tmp_path)
    assert envelope["research_stopped"] == "NO_AUTHORITATIVE_LOCAL_SOURCE"
    assert envelope["compatibility"]["counts"][STATUS_VERIFIED] == 0
    assert envelope["executable_quote"] is False


def test_fail_closed_with_official_pin(tmp_path: Path) -> None:
    settings = get_settings()
    live_ledger = Path("data/stage18_live/rpc_ledger.json")
    live_report = Path("data/stage18_live/report.json")
    before_l = hashlib.sha256(live_ledger.read_bytes()).hexdigest()
    before_r = hashlib.sha256(live_report.read_bytes()).hexdigest()
    envelope = run_stage20_program_verification(settings=settings, workdir=tmp_path)
    assert envelope.get("research_stopped") is None
    assert envelope["executable_quote"] is False
    assert envelope["compatibility"]["allows_executable_quote"] is False
    assert envelope["compatibility"]["counts"][STATUS_VERIFIED] >= 1
    assert envelope["global_config_layout"]["rules"]["tail_unused_assumption"]["status"] == STATUS_UNSUPPORTED
    assert envelope["fee_application"]["rules"]["fee_rounding"]["status"] == STATUS_UNVERIFIED
    assert envelope["live_rpc"] is False
    assert envelope["buy_sell"] is False
    assert envelope["paper_fee_bps_unchanged"] == settings.paper_fee_bps
    assert hashlib.sha256(live_ledger.read_bytes()).hexdigest() == before_l
    assert hashlib.sha256(live_report.read_bytes()).hexdigest() == before_r
    assert envelope["stage18_unchanged"] is True
    gato = envelope["gato_readonly"]
    if gato.get("gato_found"):
        assert gato["gato_quantity"] == "4.911132323928662266"


def test_mha_fixtures_are_not_official_and_cover_fail_closed_cases() -> None:
    fixtures = mha_generated_fixtures()
    assert fixtures
    assert all(item["kind"] == "mha_generated" for item in fixtures)
    settings = get_settings()
    obs = _obs(base_raw=35_532_863_314_517, quote_raw=1_165_915_463_155)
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
    ordinary = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=settings,
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=5,
        virtual_quote_reserves=None,
    )
    assert ordinary.status == "ESTIMATED"
    assert ordinary.executable_quote is False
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
    _, _, _, independent_total = split_gross_fees(1, 20, 5, 5, mode=FEE_SUM_INDEPENDENT_CEILS)
    _, _, _, combined_total = split_gross_fees(1, 20, 5, 5, mode=FEE_COMBINED_BPS_ONE_CEIL)
    assert independent_total == 3
    assert combined_total == 1
    missing_creator = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=settings,
        now=NOW,
        lp_fee_bps=20,
        protocol_fee_bps=5,
        creator_fee_bps=None,
        virtual_quote_reserves=None,
    )
    assert missing_creator.reject_reason == "MISSING_FEE_DATA"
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
    assert ordinary.network_fee == "UNKNOWN"
    assert isinstance(obs, VerifiedOnChainObservation)
    assert obs.verification_status == STATUS_VERIFIED
    assert GATO_MINT and GATO_POOL
