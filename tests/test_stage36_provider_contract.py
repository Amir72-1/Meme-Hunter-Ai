"""Stage 36 provider timestamp contract. Offline. No HTTP."""

from __future__ import annotations

import inspect
from datetime import timedelta
from pathlib import Path

from app.services.market_data import CLOCK_INGEST_ONLY, CLOCK_PROVIDER
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.stage31_observation_pipeline import adapt_dex_pair_payload, isolated_engine, persist_observation
from app.services.stage35_observation_quality import CLASS_INGEST, CLASS_INVALID, CLASS_PROVIDER, CLASS_UNSUPPORTED
from app.services.stage36_provider_contract import (
    evaluate_against_contract,
    historical_evaluation_gate,
    load_provider_contract,
    provider_contract_path,
    timestamped_source_assessment,
)
from app.timeutil import utc_now

NOW = utc_now() - timedelta(seconds=8)
OTHER = "OtherPool11111111111111111111111111111111"


def _dex(*, ts: bool = True, pair: str = GATO_POOL, liq: float | None = 25000, price: str = "0.01") -> dict:
    body: dict = {
        "chainId": "solana",
        "pairAddress": pair,
        "priceUsd": price,
        "baseToken": {"address": GATO_MINT},
        "quoteToken": {"address": "So11111111111111111111111111111111111111112"},
        "volume": {"h24": 10},
    }
    if liq is not None:
        body["liquidity"] = {"usd": liq}
    if ts:
        body["updatedAt"] = int(NOW.timestamp() * 1000)
    return body


def _row(*, ts: bool = True, **kwargs) -> dict:
    adapted = adapt_dex_pair_payload(
        _dex(ts=ts, pair=kwargs.get("pair", GATO_POOL), liq=kwargs.get("liq", 25000), price=kwargs.get("price", "0.01")),
        token_mint=GATO_MINT,
        retrieved_at=NOW + timedelta(seconds=2),
        ingested_at=NOW + timedelta(seconds=3),
        expected_pair=GATO_POOL,
    )
    adapted["expected_mint"] = GATO_MINT
    adapted["expected_pair"] = GATO_POOL
    return adapted


def test_contract_file_present() -> None:
    contract = load_provider_contract()
    assert provider_contract_path().exists()
    assert contract["mode"] == "PAPER_ONLY"
    assert contract["live_http"] is False
    assert contract["remaining_stage34_get_spent"] is False
    assert "PROVIDER_TIMESTAMPED" in contract["classifications"]
    assert contract["historical_evaluation_eligibility"]["ingest_clock_only_never_eligible"] is True


def test_timestamp_provenance_not_http_or_pair_created() -> None:
    row = _row(ts=True)
    out = evaluate_against_contract(row)
    assert out["classification"] == CLASS_PROVIDER
    assert out["provider_observation_time"] != out["provider_retrieved_at"]
    assert out["provider_observation_time"] != out["ingested_at"]
    assert out["clocks_separate"] is True
    faked = {
        **row,
        "provider_observation_time": row["ingested_at"],
        "observation_time_source": CLOCK_PROVIDER,
        "timestamp_backfill_source": "recorded_at",
    }
    assert evaluate_against_contract(faked)["classification"] == CLASS_INVALID


def test_identity_pair_mismatch() -> None:
    row = _row(ts=True, pair=OTHER)
    assert evaluate_against_contract(row)["classification"] == CLASS_INVALID


def test_missing_provider_timestamp_is_ingest() -> None:
    row = _row(ts=False)
    out = evaluate_against_contract(row)
    assert out["classification"] == CLASS_INGEST
    assert out["provider_observation_time"] is None
    assert out["eligible_for_provider_clock_backtest"] is False
    assert row["observation_time_source"] == CLOCK_INGEST_ONLY


def test_duplicates(tmp_path: Path) -> None:
    engine = isolated_engine(tmp_path / "s36.db")
    row = _row(ts=True)
    persist_observation(engine, row)
    second = persist_observation(engine, row)
    assert second["validation_status"] == "DUPLICATE"
    assert evaluate_against_contract({**second, "expected_pair": GATO_POOL})["classification"] == CLASS_UNSUPPORTED
    engine.dispose()


def test_missing_liquidity_not_zero() -> None:
    row = _row(ts=True, liq=None)
    out = evaluate_against_contract(row)
    assert out["liquidity_status"] == "MISSING"
    assert row["liquidity_usd"] is None
    assert row["liquidity_usd"] != 0


def test_research_eligibility_two_provider_not_sufficient() -> None:
    ingest_a = _row(ts=False, price="0.01")
    ingest_b = _row(ts=False, price="0.02")
    ingest_b["ingested_at"] = NOW + timedelta(hours=1)
    ingest_gate = historical_evaluation_gate([ingest_a, ingest_b])
    assert ingest_gate["necessary_two_provider_timestamped"] is False
    assert ingest_gate["stage30_eligible"] is False
    assert ingest_gate["sufficient_for_strategy_backtest"] is False
    assert ingest_gate["invented_returns"] is False

    t0 = utc_now() - timedelta(seconds=40)
    t1 = utc_now() - timedelta(seconds=8)
    first = adapt_dex_pair_payload(
        {**_dex(ts=False, price="0.01"), "updatedAt": int(t0.timestamp() * 1000)},
        token_mint=GATO_MINT,
        retrieved_at=t0 + timedelta(seconds=1),
        ingested_at=t0 + timedelta(seconds=2),
        expected_pair=GATO_POOL,
    )
    first["expected_mint"] = GATO_MINT
    first["expected_pair"] = GATO_POOL
    second = adapt_dex_pair_payload(
        {
            **_dex(ts=False, price="0.02"),
            "updatedAt": int(t1.timestamp() * 1000),
        },
        token_mint=GATO_MINT,
        retrieved_at=t1 + timedelta(seconds=1),
        ingested_at=t1 + timedelta(seconds=2),
        expected_pair=GATO_POOL,
    )
    second["expected_mint"] = GATO_MINT
    second["expected_pair"] = GATO_POOL
    token = {
        "mint": GATO_MINT,
        "tracked_pool": GATO_POOL,
        "pair_address": GATO_POOL,
        "last_discovered_at": t0 - timedelta(minutes=1),
        "snapshots": [
            {
                "price_usd": first["price_usd"],
                "liquidity_usd": first["liquidity_usd"],
                "pair_address": GATO_POOL,
                "recorded_at": first["ingested_at"],
                "provider_observed_at": first["provider_observation_time"],
                "market_observed_at": first["provider_observation_time"],
            },
            {
                "price_usd": second["price_usd"],
                "liquidity_usd": second["liquidity_usd"],
                "pair_address": GATO_POOL,
                "recorded_at": second["ingested_at"],
                "provider_observed_at": second["provider_observation_time"],
                "market_observed_at": second["provider_observation_time"],
            },
        ],
    }
    gate = historical_evaluation_gate([first, second], token=token)
    assert gate["necessary_two_provider_timestamped"] is True
    assert gate["sufficient_for_strategy_backtest"] is False
    assert CLASS_PROVIDER == evaluate_against_contract(first)["classification"]
    assert CLASS_PROVIDER == evaluate_against_contract(second)["classification"]


def test_offline_source_assessment_no_http() -> None:
    source = inspect.getsource(timestamped_source_assessment)
    assert "httpx" not in source
    assert "Client(" not in source
    out = timestamped_source_assessment()
    assert out["network_requests"] is False
    assert out["dexscreener_token_pairs_authoritative"] is False
    assert out["only_authoritative_trade_clock_in_local_code"] == "geckoterminal_trades.attributes.block_timestamp"
    gecko = out["endpoint_comparison"]["geckoterminal_trades"]
    assert gecko["authoritative_observation_timestamp"] is True
    assert gecko["timestamp_field"] == "attributes.block_timestamp"
    dex = out["endpoint_comparison"]["dexscreener_token_pairs"]
    assert dex["authoritative_observation_timestamp"] is False
