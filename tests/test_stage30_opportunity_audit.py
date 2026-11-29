"""Stage 30 historical opportunity detection audit. Offline. No trades."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.opportunity_scoring import HIGH_OPPORTUNITY, LOW_OPPORTUNITY
from app.services.stage30_opportunity_audit import (
    NOT_EVALUABLE,
    evaluate_token,
    observation_clock,
    run_stage30_opportunity_audit,
)

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
POOL = "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m"
MINT = "Hist1111111111111111111111111111111111111"


def _snap(hours: float, price: float, *, liq: float | None = 25000, pair: str = POOL, provider: bool = True) -> dict:
    when = NOW + timedelta(hours=hours)
    row = {
        "price_usd": price,
        "liquidity_usd": liq,
        "pair_address": pair,
        "recorded_at": when + timedelta(minutes=5),
    }
    if provider:
        row["provider_observed_at"] = when
        row["market_observed_at"] = when
    return row


def _token(**overrides) -> dict:
    payload = {
        "mint": MINT,
        "tracked_pool": POOL,
        "pair_address": POOL,
        "last_discovered_at": NOW,
        "snapshots": [
            _snap(0, 1.0),
            _snap(1, 1.2),
            _snap(6, 1.5),
            _snap(24, 0.8),
            _snap(24 * 7, 2.0),
        ],
        "opportunities": [
            {"assessed_at": NOW, "opportunity_score": 0.8, "ranking_label": HIGH_OPPORTUNITY, "status": "SCORED"}
        ],
        "security": [{"scanned_at": NOW, "risk_band": "LOW", "status": "scored", "confidence": 0.8, "completeness": 0.8}],
        "narratives": [{"matched_at": NOW, "created_at": NOW}],
    }
    payload.update(overrides)
    return payload


def test_future_data_leakage() -> None:
    token = _token(
        opportunities=[
            {
                "assessed_at": NOW + timedelta(hours=24),
                "opportunity_score": 0.99,
                "ranking_label": HIGH_OPPORTUNITY,
                "status": "SCORED",
            }
        ]
    )
    out = evaluate_token(token)
    assert out["eligible"] is True
    assert out["historical_opportunity_score"] is None
    assert out["high_opportunity_at_time"] is False
    assert out["used_future_score"] is False
    assert out["fabricated_score"] is False


def test_missing_observation_timestamps() -> None:
    token = _token(
        snapshots=[
            {"price_usd": 1.0, "liquidity_usd": 25000, "pair_address": POOL, "recorded_at": NOW},
            {"price_usd": 2.0, "liquidity_usd": 25000, "pair_address": POOL, "recorded_at": NOW + timedelta(hours=2)},
        ]
    )
    clock, basis = observation_clock(token["snapshots"][0])
    assert clock is None
    assert basis == "INGEST_RECORDED_AT"
    out = evaluate_token(token)
    assert out["eligible"] is False
    assert "no_provider_price_observations" in out["reasons"]


def test_missing_liquidity() -> None:
    token = _token(snapshots=[_snap(0, 1.0, liq=None), _snap(1, 1.2, liq=None)])
    out = evaluate_token(token)
    assert out["eligible"] is False
    assert "missing_liquidity" in out["reasons"]
    assert out["horizons"]["1h"]["status"] == NOT_EVALUABLE


def test_pair_identity_mismatch() -> None:
    other = "OtherPool111111111111111111111111111111111"
    token = _token(snapshots=[_snap(0, 1.0, pair=other), _snap(1, 2.0, pair=other)])
    out = evaluate_token(token)
    assert out["eligible"] is False
    assert "pair_identity_mismatch" in out["reasons"]


def test_insufficient_price_history() -> None:
    token = _token(snapshots=[_snap(0, 1.0)])
    out = evaluate_token(token)
    assert out["eligible"] is False
    assert "insufficient_price_history" in out["reasons"]
    assert out["horizons"]["24h"]["status"] == NOT_EVALUABLE


def test_duplicate_snapshots() -> None:
    token = _token(
        snapshots=[
            _snap(0, 1.0),
            _snap(0, 1.0),
            _snap(1, 1.1),
            _snap(6, 1.2),
            _snap(24, 1.3),
            _snap(24 * 7, 1.4),
        ]
    )
    out = evaluate_token(token)
    assert out["eligible"] is True
    assert out["horizons"]["1h"]["status"] == "EVALUATED"
    assert abs(out["horizons"]["1h"]["return"] - 0.1) < 1e-9


def test_unevaluable_horizons() -> None:
    token = _token(snapshots=[_snap(0, 1.0), _snap(24, 2.0)])
    out = evaluate_token(token)
    assert out["eligible"] is True
    assert out["horizons"]["1h"]["status"] == NOT_EVALUABLE
    assert out["horizons"]["6h"]["status"] == NOT_EVALUABLE
    assert out["horizons"]["24h"]["status"] == "EVALUATED"
    assert out["horizons"]["7d"]["status"] == "EVALUATED"


def test_sample_count_correctness(tmp_path: Path) -> None:
    tokens = [_token(mint=f"{MINT}{i}", snapshots=[_snap(0, 1.0), _snap(1, 1.1 + i * 0.01)]) for i in range(3)]
    envelope = run_stage30_opportunity_audit(settings=get_settings(), universe=tokens, workdir=tmp_path)
    assert envelope["eligible_sample_sizes"]["1h"] == 3
    assert envelope["horizon_results"]["1h"]["sample_count"] == 3
    assert envelope["horizon_results"]["24h"]["sample_count"] == 3
    assert envelope["horizon_results"]["1h"]["metrics_evaluable"] is False
    assert envelope["horizon_results"]["1h"]["profitability_claimed"] is False
    assert envelope["meaningful_predictive_performance_can_be_assessed"] is False


def test_no_fabricated_opportunity_scores() -> None:
    token = _token(opportunities=[])
    out = evaluate_token(token)
    assert out["historical_opportunity_score"] is None
    assert out["fabricated_score"] is False


def test_no_database_writes(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = live.stat().st_mtime if live.exists() else None
    envelope = run_stage30_opportunity_audit(
        settings=get_settings(),
        universe=[_token()],
        workdir=tmp_path,
    )
    after = live.stat().st_mtime if live.exists() else None
    assert after == before
    assert envelope["catalog_unchanged"] is True
    assert envelope["scores_recomputed"] is False


def test_no_network_or_authorization(tmp_path: Path) -> None:
    envelope = run_stage30_opportunity_audit(settings=get_settings(), universe=[_token()], workdir=tmp_path)
    assert envelope["live_solana_rpc"] is False
    assert envelope["external_request"] is False
    assert envelope["trading_authorized"] is False
    assert envelope["executable_quote"] is False
    assert envelope["orders_created"] is False
    assert envelope["safety_preflight"]["ok"] is True


def test_false_positive_and_missed_cases(tmp_path: Path) -> None:
    high_down = _token(
        mint="HighDown111111111111111111111111111111111",
        snapshots=[_snap(0, 1.0), _snap(1, 0.9), _snap(6, 0.8), _snap(24, 0.5), _snap(24 * 7, 0.4)],
    )
    low_up = _token(
        mint="LowUp111111111111111111111111111111111111",
        opportunities=[{"assessed_at": NOW, "opportunity_score": 0.1, "ranking_label": LOW_OPPORTUNITY, "status": "SCORED"}],
        snapshots=[_snap(0, 1.0), _snap(1, 1.2), _snap(6, 1.4), _snap(24, 2.0), _snap(24 * 7, 3.0)],
    )
    envelope = run_stage30_opportunity_audit(settings=get_settings(), universe=[high_down, low_up], workdir=tmp_path)
    kinds = {item["kind"] for item in envelope["false_positives"]} | {item["kind"] for item in envelope["missed_opportunities"]}
    assert "verified_high_score_then_decline" in kinds
    assert "verified_not_high_then_increase" in kinds
