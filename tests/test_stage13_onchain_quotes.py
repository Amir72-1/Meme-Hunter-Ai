"""Stage 13 mocked on-chain observation and fee-aware quotes. No live HTTP/RPC."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, inspect as sa_inspect, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import PaperOrder, PaperPortfolio, Token
from app.services.onchain_observation import (
    CROSS_SLOT_UNVALIDATED,
    IDENTITY_NOT_CURRENT,
    compose_onchain_observation,
)
from app.services.paper_trading import ENTRY_PAIR_WARNING
from app.services.pumpswap_infrastructure_audit import pumpswap_infrastructure_audit
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    WSOL_MINT,
    assemble_onchain_liquidity,
)
from app.services.pumpswap_pair_identity import assemble_pair_identity
from app.services.pumpswap_quote_simulation import simulate_pumpswap_round_trip
from app.services.pumpswap_sell_impact import DOCUMENTED_LP_FEE_BPS, DOCUMENTED_PROTOCOL_FEE_BPS
from tests.test_combined_quote_evidence import NOW, OTHER_MINT, OTHER_POOL, _reserves
from tests.test_paper_quotes import _wipe
from tests.test_pumpswap_liquidity import BASE_VAULT, QUOTE_VAULT, SLOT, _mint, _pool_account, _vault
def _identity(**overrides):
    kwargs = {
        "pool_address": GATO_POOL,
        "expected_base_mint": GATO_MINT,
        "expected_quote_mint": WSOL_MINT,
        "pool_account": _pool_account(),
        "base_vault_account": _vault(GATO_MINT, GATO_POOL, "19601828931815", 6),
        "quote_vault_account": _vault(WSOL_MINT, GATO_POOL, "1898481720483", 9),
        "base_mint_account": _mint(6),
        "quote_mint_account": _mint(9),
        "context_slot": 470059156,
        "block_time": int((NOW - timedelta(seconds=4)).timestamp()),
        "now": NOW,
    }
    kwargs.update(overrides)
    return assemble_pair_identity(**kwargs)


def _thin_reserves(**overrides):
    kwargs = {
        "pool_address": GATO_POOL,
        "expected_base_mint": GATO_MINT,
        "expected_quote_mint": WSOL_MINT,
        "pool_account": _pool_account(),
        "base_vault_account": _vault(GATO_MINT, GATO_POOL, "1000000000", 6),
        "quote_vault_account": _vault(WSOL_MINT, GATO_POOL, "2000000000", 9),
        "base_mint_account": _mint(6),
        "quote_mint_account": _mint(9),
        "context_slot": SLOT,
        "block_time": int((NOW - timedelta(seconds=4)).timestamp()),
        "now": NOW,
        "settings": get_settings(),
        "retrieved_at": NOW,
    }
    kwargs.update(overrides)
    return assemble_onchain_liquidity(**kwargs)


def _sim(obs, **overrides):
    kwargs = {
        "quote_in_ui": Decimal("0.01"),
        "settings": get_settings(),
        "now": NOW,
        "lp_fee_bps": DOCUMENTED_LP_FEE_BPS,
        "protocol_fee_bps": DOCUMENTED_PROTOCOL_FEE_BPS,
        "creator_fee_bps": 0,
        "virtual_quote_reserves": 0,
    }
    kwargs.update(overrides)
    return simulate_pumpswap_round_trip(obs, **kwargs)


def test_valid_verified_pool_state_is_not_executable() -> None:
    identity = _identity()
    reserves = _reserves()
    obs = compose_onchain_observation(identity=identity, reserves=reserves, now=NOW)
    assert identity.status == "VERIFIED"
    assert reserves.status == "VERIFIED"
    assert obs.verification_status == "VERIFIED"
    assert obs.identity_matches_observation_slot is True
    assert obs.identity_is_current_execution_guarantee is False
    assert obs.executable_quote is False
    assert obs.freshness_basis == "PROVIDER_TIMESTAMP"
    assert obs.retrieved_at == NOW
    assert obs.slot_observed_at != obs.retrieved_at or obs.slot_block_time is not None
    sim = _sim(obs)
    assert sim.status == "ESTIMATED"
    assert sim.executable_quote is False
    assert sim.network_fee == "UNKNOWN"
    assert sim.priority_fee == "UNKNOWN"
    assert sim.round_trip_break_even["all_in"] == "UNKNOWN"
    assert sim.details["paper_fee_bps"] == 30.0
    assert sim.details["paper_slippage_bps"] == 50.0
    assert sim.price_impact["reported_separately_from_fees"] is True
    assert sim.details["security_requirements_bypassed"] is False
    assert sim.details["gato_entry_provenance_unchanged"] is True


def test_wrong_pool_and_wrong_mint() -> None:
    identity = _identity(
        pool_address=OTHER_POOL,
        base_vault_account=_vault(GATO_MINT, OTHER_POOL, "19601828931815", 6),
        quote_vault_account=_vault(WSOL_MINT, OTHER_POOL, "1898481720483", 9),
    )
    reserves = _reserves(
        pool_address=OTHER_POOL,
        base_vault_account=_vault(GATO_MINT, OTHER_POOL, "19601828931815", 6),
        quote_vault_account=_vault(WSOL_MINT, OTHER_POOL, "1898481720483", 9),
    )
    obs = compose_onchain_observation(identity=identity, reserves=reserves, now=NOW)
    assert identity.status == "VERIFIED"
    assert "WRONG_POOL" in obs.reject_reasons
    wrong_mint = compose_onchain_observation(
        identity=_identity(
            expected_base_mint=OTHER_MINT,
            pool_account=_pool_account(base_mint=OTHER_MINT),
            base_vault_account=_vault(OTHER_MINT, GATO_POOL, "19601828931815", 6),
        ),
        reserves=_reserves(
            expected_base_mint=OTHER_MINT,
            pool_account=_pool_account(base_mint=OTHER_MINT),
            base_vault_account=_vault(OTHER_MINT, GATO_POOL, "19601828931815", 6),
        ),
        expected_mint=GATO_MINT,
        now=NOW,
    )
    assert "WRONG_TOKEN_MINT" in wrong_mint.reject_reasons
    assert wrong_mint.executable_quote is False


def test_wrong_vault_owner() -> None:
    identity = _identity(base_vault_account=_vault(GATO_MINT, OTHER_POOL, "19601828931815", 6))
    assert identity.status == "REJECTED"
    assert identity.reject_reason == "WRONG_VAULT_OWNER"
    obs = compose_onchain_observation(identity=identity, reserves=_reserves(), now=NOW)
    assert "WRONG_VAULT_OWNER" in obs.reject_reasons or "UNKNOWN_POOL_IDENTITY" in obs.reject_reasons


def test_stale_reserves_and_missing_block_time() -> None:
    stale = _reserves(block_time=int((NOW - timedelta(seconds=90)).timestamp()))
    assert stale.reject_reason == "STALE_SLOT_TIME"
    obs = compose_onchain_observation(identity=_identity(), reserves=stale, now=NOW)
    assert "STALE_SLOT_TIME" in obs.reject_reasons
    missing = _reserves(block_time=None)
    assert missing.reject_reason == "MISSING_BLOCK_TIME"
    missing_obs = compose_onchain_observation(identity=_identity(), reserves=missing, now=NOW)
    assert "MISSING_BLOCK_TIME" in missing_obs.reject_reasons


def test_conflicting_slots_and_missing_decimals() -> None:
    identity = _identity(context_slot=1)
    reserves = _reserves(context_slot=2)
    obs = compose_onchain_observation(identity=identity, reserves=reserves, now=NOW)
    assert CROSS_SLOT_UNVALIDATED in obs.reject_reasons
    assert IDENTITY_NOT_CURRENT in obs.reject_reasons
    assert obs.identity_is_current_execution_guarantee is False
    missing_dec_identity = _identity()
    # Force missing decimals after a verified-looking reserve reject path.
    broken = _reserves(base_vault_account=_vault(GATO_MINT, GATO_POOL, "19601828931815", 9))
    assert broken.reject_reason == "INVALID_TOKEN_DECIMALS"
    dec_obs = compose_onchain_observation(identity=missing_dec_identity, reserves=broken, now=NOW)
    assert "INVALID_TOKEN_DECIMALS" in dec_obs.reject_reasons


def test_missing_fee_data_high_impact_and_thin_liquidity() -> None:
    obs = compose_onchain_observation(identity=_identity(), reserves=_reserves(), now=NOW)
    missing = _sim(obs, creator_fee_bps=None)
    assert missing.reject_reason == "MISSING_FEE_DATA"
    assert missing.pool_trading_fees["creator_fee_bps"] == "UNKNOWN"
    unsupported = _sim(obs, lp_fee_bps=99)
    assert unsupported.reject_reason == "UNSUPPORTED_POOL_MECHANICS"
    thin_id = _identity(
        context_slot=SLOT,
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1000000000", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "2000000000", 9),
        block_time=int((NOW - timedelta(seconds=4)).timestamp()),
    )
    thin = compose_onchain_observation(identity=thin_id, reserves=_thin_reserves(), now=NOW)
    assert thin.verification_status == "VERIFIED"
    impact = _sim(thin, quote_in_ui=Decimal("0.5"))
    assert impact.reject_reason == "HIGH_PRICE_IMPACT"
    assert impact.executable_quote is False
    huge = _sim(thin, quote_in_ui=Decimal("3"))
    assert huge.reject_reason == "INSUFFICIENT_LIQUIDITY"
    empty = _reserves(base_vault_account=_vault(GATO_MINT, GATO_POOL, "0", 6))
    assert empty.reject_reason == "MISSING_LIQUIDITY"
    assert empty.liquidity_usd is None
    empty_obs = compose_onchain_observation(identity=_identity(), reserves=empty, now=NOW)
    assert empty_obs.reserve_evidence.get("liquidity_usd") is None
    assert empty_obs.details.get("missing_liquidity_stays_null") is True


def test_audit_and_gato_warning_unchanged() -> None:
    audit = pumpswap_infrastructure_audit()
    assert audit["pool_identity_certificates"]["implemented"] is True
    assert audit["quote_provenance"]["gato_entry_warning"] == ENTRY_PAIR_WARNING
    assert ENTRY_PAIR_WARNING == "UNSUPPORTED_ENTRY_PAIR_PROVENANCE"
    assert audit["paper_execution_validation"]["on_chain_sim_never_fills"] is True
    assert "token_address" in set(sa_inspect(Token).columns.keys())


def test_no_paper_orders_or_production_side_effects() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        before_orders = session.scalar(select(func.count(PaperOrder.id))) or 0
        before_portfolios = session.scalar(select(func.count(PaperPortfolio.id))) or 0
        obs = compose_onchain_observation(identity=_identity(), reserves=_reserves(), now=NOW)
        sim = _sim(obs)
        assert sim.executable_quote is False
        after_orders = session.scalar(select(func.count(PaperOrder.id))) or 0
        after_portfolios = session.scalar(select(func.count(PaperPortfolio.id))) or 0
        assert after_orders == before_orders
        assert after_portfolios == before_portfolios
    finally:
        session.close()
