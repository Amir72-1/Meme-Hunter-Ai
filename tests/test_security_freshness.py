"""Security freshness for opportunity scoring and paper decisions. Isolated test DB only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_session_factory
from app.models import (
    LiquidityAnalysisRecord,
    OpportunityAssessment,
    PaperOrder,
    PaperPortfolio,
    PaperPosition,
    TokenRiskAssessment,
)
from app.services.opportunity_scan import latest_opportunity, _persist
from app.services.opportunity_scoring import assess_opportunity, score_security_adjustment
from app.services.paper_decision_engine import BUY_CANDIDATE, WAIT, evaluate_token
from app.services.security_freshness import (
    CONFIRMED_CURRENT,
    CONFIRMED_STALE,
    UNAVAILABLE,
    evaluate_security_freshness,
)
from tests.test_opportunity import NOW, TOKEN_A, _snap, _token
from tests.test_paper_decisions import (
    MINT_BUY,
    _buy_ready,
    _forbid_providers,
    _gate,
    _opportunity,
    _quote,
    _security,
    _snapshots,
    _token as _paper_token,
    _wipe,
)

FRESH = NOW - timedelta(hours=2)
STALE = NOW - timedelta(hours=7)
NAIVE_STALE = datetime(2026, 11, 2, 4, 0)  # naive UTC, 8h before NOW


def _unknown_risk(**kwargs) -> TokenRiskAssessment:
    payload = {
        "token_id": 1,
        "scanned_at": FRESH,
        "observed_at": FRESH,
        "status": "scored",
        "observed_risk": 22.5,
        "observed_risk_band": "moderate_low",
        "risk_score": 22.5,
        "risk_band": "moderate_low",
        "confidence": 0.8,
        "completeness": 0.8,
        "explanation": "partial",
        "category_scores_json": (
            '[{"name":"holder_concentration","weight":0.2,"score":null,'
            '"status":"UNKNOWN","reason":"Holder percentages unavailable"}]'
        ),
    }
    payload.update(kwargs)
    if "scanned_at" in kwargs and "observed_at" not in kwargs:
        payload["observed_at"] = kwargs["scanned_at"]
    return TokenRiskAssessment(**payload)


def test_security_within_six_hours_is_current() -> None:
    settings = get_settings()
    risk = _unknown_risk(scanned_at=FRESH)
    freshness = evaluate_security_freshness(risk, settings, NOW)
    assert freshness.current is True
    assert freshness.stale is False
    assert freshness.age_hours == 2.0
    component = score_security_adjustment(risk, settings, now=NOW)
    assert component.status == CONFIRMED_CURRENT
    assert component.score is not None and component.score < 0
    assert component.metrics["age_hours"] == 2.0


def test_security_older_than_six_hours_is_stale() -> None:
    settings = get_settings()
    risk = _unknown_risk(scanned_at=STALE)
    freshness = evaluate_security_freshness(risk, settings, NOW)
    assert freshness.stale is True
    assert freshness.reason == "SECURITY_STALE"
    assert freshness.age_hours == 7.0
    result = assess_opportunity(settings, _token(), [_snap(1, recorded_at=NOW)], [], risk, None, now=NOW)
    assert result.security_coverage == CONFIRMED_STALE
    assert result.security_adjustment == 0
    assert result.security_age_hours == 7.0
    assert result.security_stale_reason == "SECURITY_STALE"
    assert "security_adjustment" in result.missing_components
    assert any("not treated as fresh confirmed" in warning for warning in result.warnings)
    assert any("UNKNOWN" in warning and "holder_concentration" in warning for warning in result.warnings)


def test_missing_security_timestamp_fails_closed() -> None:
    settings = get_settings()
    risk = SimpleNamespace(observed_at=None, scanned_at=None, completeness=1.0, confidence=1.0)
    freshness = evaluate_security_freshness(risk, settings, NOW)
    assert freshness.stale is True
    assert freshness.reason == "MISSING_TIMESTAMP"
    ingest_only = score_security_adjustment(
        TokenRiskAssessment(
            token_id=1,
            scanned_at=NOW,
            observed_at=None,
            status="scored",
            observed_risk=20,
            risk_score=20,
            confidence=1.0,
            completeness=1.0,
            explanation="x",
        ),
        settings,
        now=NOW,
    )
    current = score_security_adjustment(
        TokenRiskAssessment(
            token_id=1,
            scanned_at=NOW,
            observed_at=NOW,
            status="scored",
            observed_risk=20,
            risk_score=20,
            confidence=1.0,
            completeness=1.0,
            explanation="x",
        ),
        settings,
        now=NOW,
    )
    assert ingest_only.status == CONFIRMED_STALE
    assert ingest_only.score is None
    assert current.status == CONFIRMED_CURRENT


def test_naive_utc_and_aware_clock() -> None:
    settings = get_settings()
    risk = _unknown_risk(scanned_at=NAIVE_STALE, observed_at=NAIVE_STALE)
    freshness = evaluate_security_freshness(risk, settings, NOW)
    assert freshness.stale is True
    assert freshness.assessed_at is not None
    assert freshness.assessed_at.tzinfo is timezone.utc
    offset_clock = NOW.astimezone(timezone(timedelta(hours=3)))
    still_stale = evaluate_security_freshness(risk, settings, offset_clock)
    assert still_stale.stale is True
    future = _unknown_risk(scanned_at=NOW + timedelta(hours=1))
    invalid = evaluate_security_freshness(future, settings, NOW)
    assert invalid.stale is True
    assert invalid.reason == "INVALID_TIMESTAMP"


def test_newer_low_confidence_overrides_older_high_opportunity(monkeypatch) -> None:
    _forbid_providers(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _paper_token(session, MINT_BUY, "GATO")
        snaps = _snapshots(session, token)
        clock = utc_like_now()
        older = _opportunity(
            session,
            token,
            snaps,
            assessed_at=clock - timedelta(seconds=2),
            status="SCORED",
            ranking_label="HIGH_OPPORTUNITY",
            opportunity_score=80.0,
            confidence=0.80,
            data_completeness=0.80,
        )
        newer = _opportunity(
            session,
            token,
            snaps,
            assessed_at=clock,
            status="LOW_CONFIDENCE",
            ranking_label="LOW_OPPORTUNITY",
            opportunity_score=37.0,
            confidence=0.49,
            data_completeness=0.75,
        )
        _security(session, token, scanned_at=utc_like_now())
        _quote(session, token)
        latest = latest_opportunity(session, token.id)
        assert latest is not None
        assert latest.id == newer.id
        assert latest.id != older.id
        evaluation = evaluate_token(session, token, get_settings())
        assert _gate(evaluation, "opportunity")["code"] == "OPPORTUNITY_LOW_CONFIDENCE"
        assert evaluation.result != BUY_CANDIDATE
        assert evaluation.result == WAIT
        stored_old = session.get(OpportunityAssessment, older.id)
        assert stored_old is not None
        assert stored_old.ranking_label == "HIGH_OPPORTUNITY"
        assert stored_old.opportunity_score == 80.0
    finally:
        session.close()


def utc_like_now() -> datetime:
    from app.timeutil import utc_now

    return utc_now()


def test_stale_security_blocks_buy_candidate(monkeypatch) -> None:
    _forbid_providers(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _buy_ready(session, MINT_BUY)
        risk = session.scalar(select(TokenRiskAssessment).where(TokenRiskAssessment.token_id == token.id))
        assert risk is not None
        original_score = risk.risk_score
        original_status = risk.status
        aged = utc_like_now() - timedelta(hours=7)
        risk.scanned_at = aged
        risk.observed_at = aged
        session.commit()
        evaluation = evaluate_token(session, token, get_settings())
        assert evaluation.result == WAIT
        assert _gate(evaluation, "security")["code"] == "SECURITY_STALE"
        assert evaluation.result != BUY_CANDIDATE
        session.refresh(risk)
        assert risk.risk_score == original_score
        assert risk.status == original_status
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == 0
    finally:
        session.close()


def test_fresh_security_still_requires_other_gates(monkeypatch) -> None:
    _forbid_providers(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _paper_token(session, MINT_BUY, "BUY")
        from app.models import MarketSnapshot
        from app.timeutil import utc_now
        from tests.test_paper_decisions import PAIR

        now = utc_now()
        snaps = []
        for index, age in enumerate((180, 120)):
            snap = MarketSnapshot(
                token_id=token.id,
                price_usd=1.0 + index * 0.01,
                liquidity_usd=25000,
                market_cap=20000,
                fdv=22000,
                pair_address=PAIR,
                recorded_at=now - timedelta(seconds=age),
                discovery_source="test",
            )
            session.add(snap)
            snaps.append(snap)
        session.commit()
        _opportunity(session, token, snaps)
        _security(session, token, scanned_at=now)
        evaluation = evaluate_token(session, token, get_settings())
        assert _gate(evaluation, "security")["code"] == "SECURITY_RELIABLE"
        assert evaluation.result != BUY_CANDIDATE
        assert _gate(evaluation, "quote")["verdict"] != "PASS"
    finally:
        session.close()


def test_unknown_holders_and_locks_stay_unknown() -> None:
    settings = get_settings()
    risk = _unknown_risk(scanned_at=FRESH)
    lock = LiquidityAnalysisRecord(
        token_id=1,
        lock_status="UNKNOWN",
        lock_evidence="not independently verified",
        liquidity_usd=25000,
        scanned_at=NOW,
    )
    result = assess_opportunity(
        settings,
        _token(),
        [_snap(1, recorded_at=NOW, liquidity_usd=25000)],
        [],
        risk,
        lock,
        now=NOW,
    )
    assert any("holder_concentration" in warning for warning in result.warnings)
    liquidity = next(item for item in result.components if item.name == "liquidity_quality")
    assert any("UNKNOWN" in warning for warning in liquidity.warnings)
    assert lock.lock_status == "UNKNOWN"
    assert "UNKNOWN" in (risk.category_scores_json or "")


def test_historical_rows_unchanged_when_persisting_new_opportunity() -> None:
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _paper_token(session, TOKEN_A, "ALP")
        snaps = _snapshots(session, token)
        aged = STALE.replace(tzinfo=timezone.utc) if STALE.tzinfo else STALE
        risk = _security(
            session,
            token,
            scanned_at=aged,
            observed_at=aged,
            category_scores_json=(
                '[{"name":"holder_concentration","status":"UNKNOWN","weight":0.2,"score":null}]'
            ),
        )
        before = {
            "id": risk.id,
            "scanned_at": risk.scanned_at,
            "risk_score": risk.risk_score,
            "completeness": risk.completeness,
            "category_scores_json": risk.category_scores_json,
        }
        from app.services.opportunity_scan import assess_stored_token

        result = assess_stored_token(session, get_settings(), token)
        _persist(session, token.id, result)
        session.refresh(risk)
        assert risk.id == before["id"]
        assert risk.risk_score == before["risk_score"]
        assert risk.completeness == before["completeness"]
        assert risk.category_scores_json == before["category_scores_json"]
        assert result.security_coverage in {CONFIRMED_STALE, CONFIRMED_CURRENT, UNAVAILABLE}
        latest = latest_opportunity(session, token.id)
        assert latest is not None
        assert latest.security_coverage == result.security_coverage
    finally:
        session.close()


def test_freshness_evaluation_does_not_change_paper_book(monkeypatch) -> None:
    _forbid_providers(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _buy_ready(session, MINT_BUY)
        from app.services.paper_trading import ensure_default_portfolio

        ensure_default_portfolio(session, get_settings())
        before_orders = session.scalar(select(func.count()).select_from(PaperOrder))
        before_pos = session.scalar(select(func.count()).select_from(PaperPosition))
        cash = session.scalar(select(PaperPortfolio.cash_available_usd))
        risk = session.scalar(select(TokenRiskAssessment))
        assert risk is not None
        aged = utc_like_now() - timedelta(hours=8)
        risk.scanned_at = aged
        risk.observed_at = aged
        session.commit()
        evaluate_token(session, token, get_settings())
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == before_orders
        assert session.scalar(select(func.count()).select_from(PaperPosition)) == before_pos
        assert session.scalar(select(PaperPortfolio.cash_available_usd)) == cash
    finally:
        session.close()


def _high_risk(**kwargs) -> TokenRiskAssessment:
    payload = {
        "token_id": 1,
        "scanned_at": FRESH,
        "observed_at": FRESH,
        "status": "scored",
        "observed_risk": 80.0,
        "observed_risk_band": "critical",
        "risk_score": 80.0,
        "risk_band": "critical",
        "confidence": 0.9,
        "completeness": 1.0,
        "explanation": "critical",
        "category_scores_json": "[]",
    }
    payload.update(kwargs)
    if "scanned_at" in kwargs and "observed_at" not in kwargs:
        payload["observed_at"] = kwargs["scanned_at"]
    return TokenRiskAssessment(**payload)


def test_fresh_high_risk_penalty() -> None:
    settings = get_settings()
    result = assess_opportunity(settings, _token(), [_snap(1)], [], _high_risk(), None, now=NOW)
    assert result.security_coverage == CONFIRMED_CURRENT
    assert result.security_adjustment == -16.0
    assert result.opportunity_score == result.positive_opportunity_score + result.security_adjustment


def test_stale_high_risk_penalty_retained_no_rank_improvement() -> None:
    settings = get_settings()
    snaps = [_snap(1)]
    fresh = assess_opportunity(settings, _token(), snaps, [], _high_risk(scanned_at=FRESH), None, now=NOW)
    stale = assess_opportunity(settings, _token(), snaps, [], _high_risk(scanned_at=STALE), None, now=NOW)
    assert stale.security_coverage == CONFIRMED_STALE
    assert stale.security_adjustment == fresh.security_adjustment == -16.0
    assert stale.opportunity_score == fresh.opportunity_score
    assert stale.ranking_label != "HIGH_OPPORTUNITY"
    assert stale.opportunity_score <= fresh.opportunity_score


def test_stale_moderate_has_no_positive_adjustment() -> None:
    settings = get_settings()
    result = assess_opportunity(settings, _token(), [_snap(1)], [], _unknown_risk(scanned_at=STALE), None, now=NOW)
    assert result.security_coverage == CONFIRMED_STALE
    assert result.security_adjustment == 0.0


def test_missing_rpc_timestamp_persists_null(monkeypatch) -> None:
    from tests.dexscreener_fakes import run
    from tests.test_security import RpcScript, _clean as _clean_security
    from app.models import Token, TokenSecurityScan
    from app.services.security_scan import scan_tokens

    session = get_session_factory()()
    _clean_security(session)
    token = Token(token_address=TOKEN_A, name="A", symbol="A", chain="solana")
    session.add(token)
    session.commit()
    script = RpcScript()
    script.account = None

    async def boom(_request):
        raise AssertionError("not used")

    original = script.handler

    def fail(request):
        import json
        import httpx

        payload = json.loads(request.content.decode())
        if payload.get("method") == "getAccountInfo":
            raise httpx.HTTPError("rpc unavailable")
        return original(request)

    script.handler = fail  # type: ignore[method-assign]

    async def body():
        async with script.client() as rpc:
            return await scan_tokens(session, rpc, token_address=TOKEN_A, force=True)

    run(body())
    row = session.scalar(select(TokenRiskAssessment).where(TokenRiskAssessment.token_id == token.id))
    scan_row = session.scalar(select(TokenSecurityScan).where(TokenSecurityScan.token_id == token.id))
    assert row is not None
    assert row.observed_at is None
    assert row.scanned_at is not None
    assert row.recorded_at is not None
    assert scan_row is not None
    assert scan_row.observed_at is None
    session.close()


def test_cached_rpc_keeps_original_observed_at() -> None:
    import httpx

    from app.services.solana_rpc import SolanaRpcClient
    from tests.dexscreener_fakes import run
    from tests.test_security import RpcScript, mint_account

    script = RpcScript()
    script.account = mint_account()
    first_at = {"value": None}

    async def body():
        async with SolanaRpcClient(
            settings=get_settings(),
            transport=httpx.MockTransport(script.handler),
            cache_ttl_seconds=60,
        ) as rpc:
            first = await rpc.get_account_info("MintCache111111111111111111111111111111111")
            first_at["value"] = first.observed_at
            second = await rpc.get_account_info("MintCache111111111111111111111111111111111")
            return first, second, rpc.accounting.cache_hits

    first, second, hits = run(body())
    assert second.from_cache is True
    assert hits >= 1
    assert second.observed_at == first.observed_at == first_at["value"]


def test_opportunity_api_overlays_stale_security_without_rewrite(client, monkeypatch) -> None:
    _forbid_providers(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token = _paper_token(session, MINT_BUY, "GATO")
        snaps = _snapshots(session, token)
        stored = _opportunity(
            session,
            token,
            snaps,
            status="SCORED",
            ranking_label="HIGH_OPPORTUNITY",
            opportunity_score=80.0,
            confidence=0.80,
            data_completeness=0.80,
            security_coverage="CONFIRMED",
        )
        aged = utc_like_now() - timedelta(hours=8)
        _security(
            session,
            token,
            scanned_at=aged,
            observed_at=aged,
            observed_risk=80.0,
            observed_risk_band="critical",
            risk_score=80.0,
            risk_band="critical",
        )
        orders_before = session.scalar(select(func.count()).select_from(PaperOrder))
        listed = client.get("/api/v1/opportunities")
        assert listed.status_code == 200
        detail = client.get(f"/api/v1/opportunities/{MINT_BUY}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["freshness"]["security_is_stale"] is True
        assert body["freshness"]["stored_ranking_label"] == "HIGH_OPPORTUNITY"
        assert body["assessment"]["security_coverage"] == stored.security_coverage
        assert body["assessment"]["opportunity_score"] == 80.0
        assert body["freshness"]["source"] == "persisted"
        history = client.get(f"/api/v1/opportunities/{MINT_BUY}/history")
        assert history.status_code == 200
        assert history.json()["items"][0]["ranking_label"] == "HIGH_OPPORTUNITY"
        session.refresh(stored)
        assert stored.ranking_label == "HIGH_OPPORTUNITY"
        assert stored.opportunity_score == 80.0
        assert session.scalar(select(func.count()).select_from(PaperOrder)) == orders_before
    finally:
        session.close()


def test_stale_security_stop_loss_exit_still_allowed(monkeypatch) -> None:
    from app.services.paper_auto_exit import evaluate_exit
    from tests.test_paper_auto_exit import _latest_quote, _open_long

    _forbid_providers(monkeypatch)
    session = get_session_factory()()
    try:
        _wipe(session)
        token, position = _open_long(session)
        aged = utc_like_now() - timedelta(hours=9)
        _security(session, token, scanned_at=aged, observed_at=aged, risk_score=88.0, risk_band="critical")
        monitor = evaluate_exit(session, position, get_settings(), persist_mark=False)
        assert monitor.triggered is False
        stop = float(monitor.stop_loss_usd)
        _latest_quote(session, token, price_usd=stop * 0.9)
        again = evaluate_exit(session, position, get_settings(), persist_mark=False)
        assert again.triggered is True
        assert again.signal == "STOP_LOSS"
        session.refresh(position)
        assert float(position.quantity) > 0
        assert session.scalar(select(func.count()).select_from(PaperOrder).where(PaperOrder.side == "SELL")) in {0, None}
        sells = list(session.scalars(select(PaperOrder).where(PaperOrder.side == "SELL")).all())
        assert sells == []
    finally:
        session.close()

