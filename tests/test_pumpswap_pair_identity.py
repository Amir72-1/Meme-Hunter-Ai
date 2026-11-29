"""On-chain PumpSwap pair identity certificates. Mocked RPC only. No live fills."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory, schema_creates_new_tables
from app.models import PaperMarketQuote, PaperOrder, PaperPairIdentityEvidence, PaperPortfolio, PaperTrade
from app.services.paper_quotes import QuoteRejected, load_executable_quote
from app.services.pumpswap_liquidity import (
    GATO_MINT,
    GATO_POOL,
    PUMPSWAP_PROGRAM,
    WSOL_MINT,
    assemble_onchain_liquidity,
)
from app.services.pumpswap_pair_identity import (
    CATALOG_ONLY_PAIR_IDENTITY,
    IDENTITY_NO_MARKET_TTL,
    PAIR_IDENTITY_INVALIDATED,
    PAIR_IDENTITY_UNVERIFIED,
    WRONG_TOKEN_PROGRAM,
    assemble_pair_identity,
    inspect_pumpswap_pair_identity,
    persist_pair_identity,
    require_current_pair_identity,
)
from app.services.token_security import TOKEN_PROGRAM
from tests.dexscreener_fakes import run
from tests.test_paper_quotes import PAIR_A, _token, _wipe
from tests.test_pumpswap_liquidity import (
    BASE_VAULT,
    NOW,
    OTHER_MINT,
    QUOTE_VAULT,
    SLOT,
    LiquidityRpc,
    _mint,
    _pool_account,
    _vault,
)


def _inspect(script: LiquidityRpc, **kwargs):
    async def body():
        async with script.client() as rpc:
            return await inspect_pumpswap_pair_identity(
                rpc, now=NOW, settings=get_settings(), **kwargs
            )

    return run(body())


def _assemble(**overrides):
    payload = {
        "pool_address": GATO_POOL,
        "expected_base_mint": GATO_MINT,
        "expected_quote_mint": WSOL_MINT,
        "expected_chain": "solana",
        "expected_base_decimals": 6,
        "pool_account": _pool_account(),
        "base_vault_account": _vault(GATO_MINT, GATO_POOL, "1000000000", 6),
        "quote_vault_account": _vault(WSOL_MINT, GATO_POOL, "2000000000", 9),
        "base_mint_account": _mint(6),
        "quote_mint_account": _mint(9),
        "context_slot": SLOT,
        "block_time": int(NOW.timestamp()) - 12,
        "now": NOW,
        "settings": get_settings(),
    }
    payload.update(overrides)
    return assemble_pair_identity(**payload)


def _accepted_quote(session, token, **overrides) -> PaperMarketQuote:
    payload = {
        "token_id": token.id,
        "mint_address": token.token_address,
        "pair_address": token.pair_address,
        "price_usd": 1.0,
        "liquidity_usd": 25000.0,
        "source": "dexscreener_on_demand",
        "retrieved_at": NOW,
        "market_observed_at": NOW,
        "freshness_basis": "PROVIDER_TIMESTAMP",
        "status": "ACCEPTED",
        "pair_match_status": "TRACKED_PAIR",
        "cache_hit": 0,
    }
    payload.update(overrides)
    row = PaperMarketQuote(**payload)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_correct_pumpswap_pool_identity() -> None:
    script = LiquidityRpc()
    evidence = _inspect(script)
    assert evidence.status == "VERIFIED"
    assert evidence.reject_reason is None
    assert evidence.executable is False
    assert evidence.blockchain == "solana"
    assert evidence.pool_program_owner == PUMPSWAP_PROGRAM
    assert evidence.verified_base_mint == GATO_MINT
    assert evidence.verified_quote_mint == WSOL_MINT
    assert evidence.base_vault_address == BASE_VAULT
    assert evidence.quote_vault_address == QUOTE_VAULT
    assert evidence.base_vault_owner == GATO_POOL
    assert evidence.quote_vault_owner == GATO_POOL
    assert evidence.base_decimals == 6
    assert evidence.quote_decimals == 9
    assert evidence.context_slot == SLOT
    assert evidence.identity_freshness_policy == IDENTITY_NO_MARKET_TTL
    assert evidence.details["market_quote_max_age_seconds_not_applied"] is True
    assert evidence.details["catalog_pair_address_is_not_proof"] is True


def test_identity_allows_empty_vaults_unlike_reserves() -> None:
    empty = _assemble(
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "0", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "0", 9),
    )
    assert empty.status == "VERIFIED"
    reserves = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "0", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "0", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=int(NOW.timestamp()) - 12,
        now=NOW,
        settings=get_settings(),
    )
    assert reserves.reject_reason == "MISSING_LIQUIDITY"


def test_wrong_program_owner() -> None:
    script = LiquidityRpc()
    script.discovery = [_pool_account(owner=TOKEN_PROGRAM)]
    script.snapshot = [_pool_account(owner=TOKEN_PROGRAM), None, None, None, None]
    evidence = _inspect(script)
    assert evidence.status == "REJECTED"
    assert evidence.reject_reason == "WRONG_PROGRAM"


def test_wrong_base_or_quote_mint() -> None:
    bad_base = _assemble(pool_account=_pool_account(base_mint=OTHER_MINT))
    assert bad_base.reject_reason == "WRONG_TOKEN_MINT"
    bad_quote = _assemble(pool_account=_pool_account(quote_mint=OTHER_MINT))
    assert bad_quote.reject_reason == "WRONG_TOKEN_MINT"


def test_wrong_vault_authority() -> None:
    evidence = _assemble(base_vault_account=_vault(GATO_MINT, OTHER_MINT, "1", 6))
    assert evidence.reject_reason == "WRONG_VAULT_OWNER"


def test_wrong_token_program() -> None:
    vault = _vault(GATO_MINT, GATO_POOL, "1", 6)
    vault["owner"] = PUMPSWAP_PROGRAM
    evidence = _assemble(base_vault_account=vault)
    assert evidence.reject_reason == WRONG_TOKEN_PROGRAM


def test_incorrect_decimals() -> None:
    evidence = _assemble(
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1", 9),
        base_mint_account=_mint(6),
    )
    assert evidence.reject_reason == "INVALID_TOKEN_DECIMALS"
    wsol = _assemble(quote_mint_account=_mint(6), quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1", 6))
    assert wsol.reject_reason == "INVALID_TOKEN_DECIMALS"


def test_mixed_slots_rejected() -> None:
    evidence = _assemble(account_slots={"pool": SLOT, "base_vault": SLOT + 1})
    assert evidence.reject_reason == "INCONSISTENT_SLOTS"


def test_missing_block_timestamp() -> None:
    script = LiquidityRpc()
    script.block_time = None
    evidence = _inspect(script)
    assert evidence.reject_reason == "MISSING_BLOCK_TIME"
    assert evidence.status == "REJECTED"
    assert evidence.slot_time_basis == "RETRIEVAL_UNPROVEN"
    assert evidence.details["identity_ignores_paper_max_quote_age_seconds"] is True


def test_old_slot_is_not_rejected_by_60s_quote_rule() -> None:
    hour_ago = int((NOW - timedelta(hours=1)).timestamp())
    evidence = _assemble(block_time=hour_ago)
    assert evidence.status == "VERIFIED"
    assert evidence.reject_reason is None
    stale_liq = assemble_onchain_liquidity(
        pool_address=GATO_POOL,
        expected_base_mint=GATO_MINT,
        expected_quote_mint=WSOL_MINT,
        pool_account=_pool_account(),
        base_vault_account=_vault(GATO_MINT, GATO_POOL, "1", 6),
        quote_vault_account=_vault(WSOL_MINT, GATO_POOL, "1", 9),
        base_mint_account=_mint(6),
        quote_mint_account=_mint(9),
        context_slot=SLOT,
        block_time=hour_ago,
        now=NOW,
        settings=get_settings(),
    )
    assert stale_liq.reject_reason == "STALE_SLOT_TIME"


def test_changed_tracked_pool_invalidates_certificate() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL, identity=False)
        row = persist_pair_identity(session, _assemble(), token=token, ingested_at=NOW)
        assert row.status == "VERIFIED"
        require_current_pair_identity(session, token)
        token.pair_address = PAIR_A
        session.commit()
        try:
            require_current_pair_identity(session, token)
            raise AssertionError("changed pool must invalidate identity")
        except Exception as exc:
            assert getattr(exc, "reason", None) == PAIR_IDENTITY_INVALIDATED
        stored = session.get(PaperPairIdentityEvidence, row.id)
        assert stored.pool_address == GATO_POOL
        assert stored.status == "VERIFIED"
    finally:
        session.close()


def test_stale_unverified_certificate_is_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL, identity=False)
        persist_pair_identity(session, _assemble(), token=token, ingested_at=NOW)
        later = _assemble()
        later.status = "REJECTED"
        later.reject_reason = "WRONG_PROGRAM"
        persist_pair_identity(session, later, token=token, ingested_at=NOW + timedelta(seconds=5))
        try:
            require_current_pair_identity(session, token)
            raise AssertionError("superseded certificate must not remain current")
        except Exception as exc:
            assert getattr(exc, "reason", None) == PAIR_IDENTITY_UNVERIFIED
        assert session.scalar(select(func.count()).select_from(PaperPairIdentityEvidence)) == 2
    finally:
        session.close()


def test_catalog_only_identity_rejected() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL, identity=False)
        _accepted_quote(session, token)
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("catalog pair_address must not execute")
        except QuoteRejected as exc:
            assert exc.reason == CATALOG_ONLY_PAIR_IDENTITY
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
    finally:
        session.close()


def test_identity_does_not_promote_unproven_quote() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL, identity=False)
        persist_pair_identity(session, _assemble(), token=token, ingested_at=NOW)
        _accepted_quote(
            session,
            token,
            freshness_basis="RETRIEVAL_UNPROVEN",
            market_observed_at=None,
        )
        try:
            load_executable_quote(session, token, get_settings(), now=NOW)
            raise AssertionError("identity must not promote an unproven quote")
        except QuoteRejected as exc:
            assert exc.reason == "UNPROVEN_QUOTE_FRESHNESS"
        assert session.scalar(select(func.count()).select_from(PaperMarketQuote)) == 1
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
    finally:
        session.close()


def test_append_only_identity_and_no_portfolio_side_effects() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _token(session, pair=GATO_POOL, identity=False)
        first = persist_pair_identity(session, _assemble(), token=token, ingested_at=NOW)
        second = persist_pair_identity(
            session, _assemble(), token=token, ingested_at=NOW + timedelta(seconds=3)
        )
        assert second.previous_evidence_id == first.id
        assert first.evidence_source == "solana_rpc_pumpswap_pool_identity"
        session.expire_all()
        unchanged = session.get(PaperPairIdentityEvidence, first.id)
        assert unchanged.context_slot == SLOT
        assert unchanged.status == "VERIFIED"
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
        assert session.scalar(select(func.count()).select_from(PaperTrade)) == 0
        assert session.scalar(select(PaperPortfolio)) is None
        assert schema_creates_new_tables("sqlite:///./meme_hunter.db") is False
        settings = get_settings()
        assert settings.paper_auto_entry_enabled is False
        assert settings.paper_auto_exit_enabled is False
        assert settings.paper_auto_trading is False
    finally:
        session.close()


def test_wrong_chain_rejected() -> None:
    evidence = _assemble(expected_chain="ethereum")
    assert evidence.reject_reason == "WRONG_CHAIN"
