"""Stage 9: mocked freshness pilot. Isolated copies only. No live HTTP/RPC."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from app.config import get_settings
from app.database import get_engine, get_session_factory, reset_engine
from app.data_protection import project_live_catalog_path
from app.models import MarketSnapshot, PaperOrder, PaperPosition, Token, utc_now
from app.services.freshness_pilot import (
    FRESH,
    GATO_MINT,
    INSUFFICIENT_DATA,
    MAX_RETRIES,
    POOL_MISMATCH,
    STALE,
    TIMESTAMP_UNPROVEN,
    FreshnessPilotError,
    PilotHttpResult,
    ScriptedPilotProvider,
    catalog_fingerprint,
    classify_observation,
    ensure_pilot_table,
    live_pilot_proposal,
    refuse_live_network,
    run_freshness_pilot,
    select_pilot_tokens,
)
from app.services.query_index_migration import QueryIndexMigrationError, apply_query_index_migration
from app.services.sqlite_backup import copy_sqlite_online, verify_sqlite_integrity
from tests.test_geckoterminal_trades import OTHER_POOL, POOL, _payload, _trade
from tests.test_paper_quotes import PAIR_A

PROD = Path(__file__).resolve().parent.parent / "meme_hunter.db"
TEST_URL = os.environ.get("DATABASE_URL")
MINT_B = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
MINT_C = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
MINT_D = "7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs"
MINT_E = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
POOL_C = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwkevhfxYV"


def _restore() -> None:
    if TEST_URL:
        os.environ["DATABASE_URL"] = TEST_URL
        get_settings.cache_clear()
        reset_engine(TEST_URL)


def _session():
    return get_session_factory()()


def _now_ms(age_seconds: float) -> int:
    stamp = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return int(stamp.timestamp() * 1000)


def _dex_pair(mint: str, pool: str, *, age: float = 1, liquidity=10000, price="0.01", **extra) -> dict:
    payload = {
        "chainId": "solana",
        "dexId": "pumpswap",
        "pairAddress": pool,
        "baseToken": {"address": mint, "name": "T", "symbol": "T"},
        "quoteToken": {
            "address": "So11111111111111111111111111111111111111112",
            "name": "SOL",
            "symbol": "SOL",
        },
        "priceUsd": price,
        "liquidity": liquidity if isinstance(liquidity, dict) else {"usd": liquidity},
        "updatedAt": _now_ms(age),
    }
    payload.update(extra)
    return payload


def test_thresholds_and_live_guards() -> None:
    settings = get_settings()
    assert settings.paper_max_quote_age_seconds == 60.0
    assert settings.security_min_completeness == 0.50
    assert MAX_RETRIES == 0
    with pytest.raises(FreshnessPilotError) as exc:
        refuse_live_network(True)
    assert exc.value.code == "LIVE_NETWORK_DISABLED"
    proposal = live_pilot_proposal()
    assert proposal["requires_separate_approval"] is True
    assert proposal["executable_quotes"] is False
    live = project_live_catalog_path()
    with pytest.raises(QueryIndexMigrationError) as refused:
        apply_query_index_migration(f"sqlite:///{live.as_posix()}", get_engine())
    assert refused.value.code == "LIVE_PRODUCTION_REFUSED"
    with pytest.raises(FreshnessPilotError):
        ensure_pilot_table(get_engine(), f"sqlite:///{live.as_posix()}")


def test_classify_uses_sixty_second_window() -> None:
    settings = get_settings()
    now = utc_now()
    fresh, status, reason, _ = classify_observation(
        settings=settings,
        tracked_pool=PAIR_A,
        observed_pool=PAIR_A,
        mint_ok=True,
        chain_ok=True,
        price_usd=1.0,
        provider_observed_at=now - timedelta(seconds=10),
        retrieved_at=now,
        http_error=None,
    )
    assert fresh == FRESH and status == "ACCEPTED"
    stale, _, stale_reason, _ = classify_observation(
        settings=settings,
        tracked_pool=PAIR_A,
        observed_pool=PAIR_A,
        mint_ok=True,
        chain_ok=True,
        price_usd=1.0,
        provider_observed_at=now - timedelta(seconds=61),
        retrieved_at=now,
        http_error=None,
    )
    assert stale == STALE
    assert stale_reason == "STALE_PROVIDER_TIMESTAMP"
    unproven, _, _, missing = classify_observation(
        settings=settings,
        tracked_pool=PAIR_A,
        observed_pool=PAIR_A,
        mint_ok=True,
        chain_ok=True,
        price_usd=1.0,
        provider_observed_at=None,
        retrieved_at=now,
        http_error=None,
    )
    assert unproven == TIMESTAMP_UNPROVEN
    assert "provider_observed_at" in missing
    mismatch, _, _, _ = classify_observation(
        settings=settings,
        tracked_pool=PAIR_A,
        observed_pool=OTHER_POOL,
        mint_ok=True,
        chain_ok=True,
        price_usd=1.0,
        provider_observed_at=now,
        retrieved_at=now,
        http_error=None,
    )
    assert mismatch == POOL_MISMATCH


def _upsert_token(session, mint: str, **fields) -> Token:
    token = session.scalar(select(Token).where(Token.token_address == mint))
    if token is None:
        token = Token(token_address=mint, chain="solana", **fields)
        session.add(token)
        session.flush()
        return token
    for key, value in fields.items():
        setattr(token, key, value)
    session.flush()
    return token


def _seed_five() -> None:
    session = _session()
    now = utc_now()
    gato = _upsert_token(session, GATO_MINT, symbol="GATO", pair_address=PAIR_A)
    missing = _upsert_token(session, MINT_B, symbol="BONK", pair_address=OTHER_POOL)
    liquid = _upsert_token(session, MINT_C, symbol="USDC", pair_address=POOL_C)
    nopool = _upsert_token(session, MINT_D, symbol="ETH", pair_address=None)
    extra = _upsert_token(session, MINT_E, symbol="USDT", pair_address=POOL_C)
    session.add(MarketSnapshot(token_id=gato.id, price_usd=0.006, liquidity_usd=5000, pair_address=PAIR_A, recorded_at=now))
    session.add(MarketSnapshot(token_id=missing.id, price_usd=0.001, liquidity_usd=None, pair_address=OTHER_POOL, recorded_at=now))
    session.add(MarketSnapshot(token_id=liquid.id, price_usd=1.0, liquidity_usd=25000, pair_address=POOL_C, recorded_at=now))
    session.add(MarketSnapshot(token_id=nopool.id, price_usd=None, liquidity_usd=None, recorded_at=now - timedelta(days=3)))
    session.add(MarketSnapshot(token_id=extra.id, price_usd=1.0, liquidity_usd=8000, pair_address=POOL_C, recorded_at=now))
    session.commit()
    session.close()


def test_selection_includes_gato_and_ignores_opportunity_scores() -> None:
    _seed_five()
    session = _session()
    picked = select_pilot_tokens(session, limit=5)
    session.close()
    mints = [item.mint for item in picked]
    assert GATO_MINT in mints
    assert picked[0].mint == GATO_MINT
    reasons = {item.selection_reason for item in picked}
    assert "gato_tracked_pool_provenance" in reasons
    assert "latest_liquidity_null" in reasons
    assert all("opportunity" not in item.selection_reason for item in picked)
    assert all(item.tracked_pool == item.tracked_pool for item in picked)


def test_mocked_collection_scenarios(monkeypatch) -> None:
    _seed_five()
    monkeypatch.setattr(
        "app.services.dexscreener_client.DexScreenerClient.__init__",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("live dex client")),
    )
    monkeypatch.setattr(
        "app.services.geckoterminal_trades.GeckoTerminalClient.__init__",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("live gecko client")),
    )
    session = _session()
    engine = session.get_bind()
    snaps_before = session.scalar(select(func.count(MarketSnapshot.id)))
    orders_before = session.scalar(select(func.count(PaperOrder.id)))
    scripted = ScriptedPilotProvider()
    now = utc_now()
    scripted.dex_by_mint[GATO_MINT] = PilotHttpResult(
        ok=True, payload=_dex_pair(GATO_MINT, PAIR_A, age=2), http_status=200, retrieved_at=now
    )
    scripted.gecko_by_mint[GATO_MINT] = PilotHttpResult(
        ok=True, payload=_payload(_trade(price_to_in_usd="0.0068")), http_status=200
    )
    scripted.dex_by_mint[MINT_B] = PilotHttpResult(
        ok=True, payload=_dex_pair(MINT_B, PAIR_A, age=2), http_status=200
    )
    scripted.gecko_by_mint[MINT_B] = PilotHttpResult(ok=True, payload=_payload(_trade()), http_status=200)
    scripted.dex_by_mint[MINT_C] = PilotHttpResult(
        ok=True,
        payload=_dex_pair(MINT_C, POOL_C, age=2, liquidity={"usd": None}),
        http_status=200,
    )
    scripted.gecko_by_mint[MINT_C] = PilotHttpResult(ok=False, error="TIMEOUT", http_status=408)
    scripted.dex_by_mint[MINT_D] = PilotHttpResult(
        ok=True, payload=_dex_pair(MINT_D, POOL_C, age=2), http_status=200
    )
    scripted.gecko_by_mint[MINT_D] = PilotHttpResult(ok=False, error="HTTP_429", http_status=429)
    stale_pair = _dex_pair(MINT_E, POOL_C, age=120)
    del stale_pair["updatedAt"]
    scripted.dex_by_mint[MINT_E] = PilotHttpResult(ok=True, payload=stale_pair, http_status=200)
    stale_trade = _trade(to_token_address=MINT_E, block_timestamp="2020-01-01T00:00:00Z")
    stale_trade["relationships"] = {"pool": {"data": {"id": f"solana_{POOL_C}", "type": "pool"}}}
    scripted.gecko_by_mint[MINT_E] = PilotHttpResult(ok=True, payload=_payload(stale_trade), http_status=200)
    report = run_freshness_pilot(
        session,
        engine,
        os.environ["DATABASE_URL"],
        allow_network=False,
        provider=scripted,
        mints=[GATO_MINT, MINT_B, MINT_C, MINT_D, MINT_E],
    )
    assert report.network is False
    assert report.scheduler is False
    assert report.paper_order is False
    assert report.executable_quotes_promoted == 0
    assert report.budget.consumed <= report.budget.max_http_requests
    assert report.budget.max_retries == 0
    assert len(scripted.calls) == report.budget.consumed
    classes = {(row.mint, row.provider): row.freshness_class for row in report.observations}
    assert classes[(GATO_MINT, "dexscreener")] == FRESH
    assert classes[(MINT_B, "dexscreener")] == POOL_MISMATCH
    assert classes[(MINT_C, "geckoterminal")] == INSUFFICIENT_DATA
    assert classes[(MINT_D, "geckoterminal")] == INSUFFICIENT_DATA
    assert classes[(MINT_E, "dexscreener")] == TIMESTAMP_UNPROVEN
    assert classes[(MINT_E, "geckoterminal")] == STALE
    gato_dex = next(row for row in report.observations if row.mint == GATO_MINT and row.provider == "dexscreener")
    assert gato_dex.executable_quote is False
    missing_liq = next(row for row in report.observations if row.mint == MINT_C and row.provider == "dexscreener")
    assert missing_liq.liquidity_usd is None
    assert session.scalar(select(func.count(MarketSnapshot.id))) == snaps_before
    assert session.scalar(select(func.count(PaperOrder.id))) == orders_before
    table_n = session.execute(text("SELECT COUNT(*) FROM freshness_pilot_observations")).scalar()
    assert int(table_n or 0) == len(report.observations)
    session.close()


def test_wrong_mint_and_conflict() -> None:
    _seed_five()
    session = _session()
    engine = session.get_bind()
    scripted = ScriptedPilotProvider()
    wrong = _dex_pair(MINT_C, PAIR_A, age=1)
    wrong["baseToken"] = {"address": MINT_C, "name": "X", "symbol": "X"}
    wrong["quoteToken"] = {"address": MINT_C, "name": "Y", "symbol": "Y"}
    scripted.dex_by_mint[GATO_MINT] = PilotHttpResult(ok=True, payload=wrong, http_status=200)
    scripted.gecko_by_mint[GATO_MINT] = PilotHttpResult(
        ok=True, payload=_payload(_trade(price_to_in_usd="9.5")), http_status=200
    )
    for mint, pool in ((MINT_B, OTHER_POOL), (MINT_C, POOL_C), (MINT_E, POOL_C)):
        scripted.dex_by_mint[mint] = PilotHttpResult(ok=True, payload=_dex_pair(mint, pool, age=1, price="0.01"), http_status=200)
        scripted.gecko_by_mint[mint] = PilotHttpResult(ok=False, error="SKIP", http_status=404)
    scripted.dex_by_mint[MINT_D] = PilotHttpResult(ok=True, payload=_dex_pair(MINT_D, POOL_C, age=1), http_status=200)
    scripted.gecko_by_mint[MINT_D] = PilotHttpResult(ok=False, error="SKIP", http_status=404)
    report = run_freshness_pilot(
        session,
        engine,
        os.environ["DATABASE_URL"],
        provider=scripted,
        mints=[GATO_MINT, MINT_B, MINT_C, MINT_D, MINT_E],
    )
    gato_dex = next(row for row in report.observations if row.mint == GATO_MINT and row.provider == "dexscreener")
    assert gato_dex.freshness_class == INSUFFICIENT_DATA
    assert gato_dex.reject_reason == "WRONG_MINT"
    session.close()


def test_allow_network_rejected_on_test_db() -> None:
    session = _session()
    with pytest.raises(FreshnessPilotError) as exc:
        run_freshness_pilot(
            session,
            session.get_bind(),
            os.environ["DATABASE_URL"],
            provider=ScriptedPilotProvider(),
            allow_network=True,
        )
    assert exc.value.code == "LIVE_NETWORK_DISABLED"
    session.close()


def test_isolated_copy_preserves_history_and_does_not_migrate_live() -> None:
    if not PROD.exists():
        pytest.skip("production catalog is not present")
    tmpdir = Path(tempfile.mkdtemp(prefix="stage9_"))
    dest = tmpdir / "stage9_pilot.db"
    live_mtime = PROD.stat().st_mtime
    live_size = PROD.stat().st_size
    copy_sqlite_online(PROD, dest)
    assert verify_sqlite_integrity(dest) == "ok"
    url = f"sqlite:///{dest.as_posix()}"
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    engine = reset_engine(url)
    session = get_session_factory()()
    try:
        before = catalog_fingerprint(session)
        assert before["tokens"] >= 1
        picked = select_pilot_tokens(session, limit=5)
        assert len(picked) <= 5
        assert any(item.mint == GATO_MINT for item in picked)
        print("stage9_pilot_tokens", [{"mint": item.mint, "pool": item.tracked_pool, "reason": item.selection_reason} for item in picked])
        scripted = ScriptedPilotProvider()
        for item in picked:
            pool = item.tracked_pool or PAIR_A
            scripted.dex_by_mint[item.mint] = PilotHttpResult(
                ok=True, payload=_dex_pair(item.mint, pool, age=2), http_status=200
            )
            scripted.gecko_by_mint[item.mint] = PilotHttpResult(ok=False, error="MOCK_GECKO_SKIP", http_status=404)
        report = run_freshness_pilot(session, engine, url, provider=scripted)
        after = catalog_fingerprint(session)
        assert after["tokens"] == before["tokens"]
        assert after["snapshots"] == before["snapshots"]
        assert after["paper_orders"] == before["paper_orders"]
        assert after["gato_quantity"] == before["gato_quantity"]
        assert after["gato_entry_pair_warning"] == before["gato_entry_pair_warning"]
        assert report.executable_quotes_promoted == 0
        assert PROD.stat().st_mtime == live_mtime
        assert PROD.stat().st_size == live_size
        print(
            "stage9_isolated",
            {
                "tokens": before["tokens"],
                "snapshots": before["snapshots"],
                "orders": before["paper_orders"],
                "gato_qty": before["gato_quantity"],
                "gato_warning": before["gato_entry_pair_warning"],
                "gato_pool": before["gato_tracked_pool"],
                "obs": len(report.observations),
                "classes": {row.freshness_class: 1 for row in report.observations},
            },
        )
    finally:
        session.close()
        engine.dispose()
        _restore()
        dest.unlink(missing_ok=True)
        try:
            tmpdir.rmdir()
        except OSError:
            pass
