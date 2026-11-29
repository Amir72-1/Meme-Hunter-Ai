"""Stage 16 offline PumpSwap fee layout analysis. No live HTTP/RPC."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import PaperOrder, PaperPortfolio
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
    assemble_onchain_liquidity,
    encode_pumpswap_pool,
)
from app.services.pumpswap_pair_identity import assemble_pair_identity
from app.services.onchain_observation import compose_onchain_observation
from app.services.pumpswap_pool_layout import DOCUMENTED_POOL_BYTES, inspect_pumpswap_pool_layout
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from app.services.stage16_fee_analysis import (
    analyze_layout_only,
    analyze_stage16_fees,
    load_stage15_files,
    verify_stage15_evidence,
)
from tests.test_combined_quote_evidence import NOW
from tests.test_paper_quotes import _wipe
from tests.test_pumpswap_liquidity import BASE_VAULT, QUOTE_VAULT, _b64_account, _mint, _pool_account, _vault


def _pool_bytes(**kwargs) -> bytes:
    return encode_pumpswap_pool(
        base_mint=GATO_MINT,
        quote_mint=WSOL_MINT,
        base_vault=BASE_VAULT,
        quote_vault=QUOTE_VAULT,
        **kwargs,
    )


def test_stage15_ledger_integrity_offline() -> None:
    record, report = load_stage15_files()
    evidence = verify_stage15_evidence(record, report)
    assert evidence["consumed_three_attempts"] is True
    assert evidence["no_retries_in_methods"] is True
    assert evidence["pool_owner_is_pumpswap"] is True
    assert evidence["report_mint"] == GATO_MINT
    assert evidence["report_pool"] == GATO_POOL
    assert evidence["context_slot"] == 472526751
    assert evidence["block_time"] == 1795347472


def test_valid_documented_layout_keeps_fees_unknown() -> None:
    account = _b64_account(PUMPSWAP_PROGRAM, _pool_bytes())
    layout = inspect_pumpswap_pool_layout(account, GATO_POOL)
    assert layout.status == "INSPECTED"
    assert layout.lp_supply == 0
    assert layout.creator_fee_bps == "UNKNOWN"
    assert layout.virtual_quote_reserves == "UNKNOWN"
    assert layout.lp_fee_bps == 20
    assert layout.protocol_fee_bps == 5
    assert layout.extra_undocumented_bytes == 0
    assert layout.details["inferred_undocumented_offsets"] is False


def test_unsupported_truncated_and_missing_tail() -> None:
    bad = bytearray(_pool_bytes())
    bad[0:8] = b"\x00" * 8
    unsupported = analyze_layout_only(_b64_account(PUMPSWAP_PROGRAM, bytes(bad)))
    assert unsupported["reject_reason"] == "UNSUPPORTED_POOL_VERSION"
    assert unsupported["creator_fee_bps"] == "UNKNOWN"

    truncated = analyze_layout_only(_b64_account(PUMPSWAP_PROGRAM, _pool_bytes()[:100]))
    assert truncated["reject_reason"] == "TRUNCATED_ACCOUNT"

    short = analyze_layout_only(_b64_account(PUMPSWAP_PROGRAM, _pool_bytes()[:203]))
    assert short["reject_reason"] == "MISSING_DOCUMENTED_TAIL"
    assert short["lp_supply"] is None


def test_live_account_extra_bytes_are_not_decoded_as_fees() -> None:
    result = analyze_stage16_fees(settings=get_settings())
    assert result["live_rpc"] is False
    assert result["live_http"] is False
    assert result["layout"]["data_len"] == 301
    assert result["layout"]["extra_undocumented_bytes"] == 301 - DOCUMENTED_POOL_BYTES
    assert result["layout"]["creator_fee_bps"] == "UNKNOWN"
    assert result["layout"]["virtual_quote_reserves"] == "UNKNOWN"
    assert result["layout"]["identity_base_mint"] == GATO_MINT
    assert result["layout"]["identity_quote_mint"] == WSOL_MINT
    assert result["unknown_costs"]["network_fee"] == "UNKNOWN"
    assert result["unknown_costs"]["priority_fee"] == "UNKNOWN"
    assert result["unknown_costs"]["sol_usd"] == "UNKNOWN"
    assert result["usd_trade_sizes"][0]["reject_reason"] == "MISSING_SOL_USD"
    for row in result["wsol_trade_sizes"]:
        assert row["reject_reason"] == "MISSING_FEE_DATA"
        assert row["executable_quote"] is False
        assert row["historical_only"] is True
    assert result["executable_quote"] is False
    assert result["paper_fee_bps_unchanged"] == 30.0
    assert result["paper_slippage_bps_unchanged"] == 50.0


def test_missing_fee_and_virtual_fields_do_not_become_zero() -> None:
    account = _b64_account(PUMPSWAP_PROGRAM, _pool_bytes() + b"\xff" * 58)
    layout = inspect_pumpswap_pool_layout(account, GATO_POOL)
    assert layout.extra_undocumented_bytes == 58
    assert layout.creator_fee_bps == "UNKNOWN"
    assert layout.virtual_quote_reserves == "UNKNOWN"
    assert layout.details["unknown_fees_treated_as_zero"] is False


def _obs(base_amount: str, quote_amount: str):
    kwargs = dict(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, base_amount, 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, quote_amount, 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=1,
        block_time=int((NOW - timedelta(seconds=4)).timestamp()),
        now=NOW,
        settings=get_settings(),
    )
    identity = assemble_pair_identity(**{k: v for k, v in kwargs.items() if k != "retrieved_at"})
    reserves = assemble_onchain_liquidity(**kwargs, retrieved_at=NOW)
    return compose_onchain_observation(identity=identity, reserves=reserves, now=NOW)


def test_invalid_reserves_high_impact_and_no_sol_usd() -> None:
    empty = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "0", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "2000000000", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=1,
        block_time=int((NOW - timedelta(seconds=4)).timestamp()),
        now=NOW,
        settings=get_settings(),
        retrieved_at=NOW,
    )
    assert empty.reject_reason == "MISSING_LIQUIDITY"
    assert empty.liquidity_usd is None

    obs = _obs("1000000000", "2000000000")
    unknown_creator = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.01"),
        settings=get_settings(),
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=None,
        virtual_quote_reserves=0,
    )
    assert unknown_creator.reject_reason == "MISSING_FEE_DATA"
    assert unknown_creator.executable_quote is False

    impact = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("0.5"),
        settings=get_settings(),
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=0,
        virtual_quote_reserves=0,
    )
    assert impact.reject_reason == "HIGH_PRICE_IMPACT"
    assert impact.executable_quote is False

    thin = simulate_pumpswap_round_trip(
        obs,
        quote_in_ui=Decimal("3"),
        settings=get_settings(),
        now=NOW,
        lp_fee_bps=DOCUMENTED_LP_FEE_BPS,
        protocol_fee_bps=DOCUMENTED_PROTOCOL_FEE_BPS,
        creator_fee_bps=0,
        virtual_quote_reserves=0,
    )
    assert thin.reject_reason == "INSUFFICIENT_LIQUIDITY"

    missing_usd = analyze_stage16_fees(settings=get_settings(), sol_usd=None)
    assert missing_usd["unknown_costs"]["sol_usd"] == "UNKNOWN"
    assert missing_usd["executable_quote"] is False


def test_no_orders_or_quote_promotion() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        before = session.scalar(select(func.count(PaperOrder.id))) or 0
        before_p = session.scalar(select(func.count(PaperPortfolio.id))) or 0
        result = analyze_stage16_fees(settings=get_settings())
        assert result["buy_sell"] is False
        assert result["production_writes"] is False
        assert result["not_current_executable_quote"] is True
        assert (session.scalar(select(func.count(PaperOrder.id))) or 0) == before
        assert (session.scalar(select(func.count(PaperPortfolio.id))) or 0) == before_p
    finally:
        session.close()
