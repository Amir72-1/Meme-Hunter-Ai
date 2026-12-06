import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.services.stage49a4_runner import dispatch_stage49b, default_database
from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    authorize_stage49b,
    emergency_stop_stage49b,
    evidence_preservation,
    final_stage49b_manifest,
    launch_stage49b,
    logs_stage49b,
    preflight_stage49b,
    report_stage49b,
    stop_stage49b,
)
from app.services.stage49_paper import FREG_POOL, classify_liquidity, freg_historical_liquidity
from tools.stage49b_launcher import main

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
MINT = "FreshMint11111111111111111111111111111111"
POOL = "FreshPool11111111111111111111111111111111"


def _obs(**overrides):
    payload = {
        "mint": MINT,
        "pool": POOL,
        "symbol": "fresh",
        "price_usd": "1",
        "reserve_usd": "20000",
        "buys": 8,
        "sells": 3,
        "buyers": 6,
        "observed_at": 1,
        "security_available": True,
        "identity_verified": True,
        "owners_verified": True,
        "costs_known": True,
        "mint_authority": "VERIFIED_REVOKED",
        "freeze_authority": "VERIFIED_REVOKED",
        "liquidity_withdraw_authority": "VERIFIED_REVOKED",
        "supply": "100",
        "accounts": [
            {"token_account": f"acct-{index}", "owner": f"wallet-{index}", "owner_verified": True, "share": "0.02", "amount": "2"}
            for index in range(5)
        ],
    }
    payload.update(overrides)
    return payload


def _verified(**overrides):
    snapshot = {
        "pool_identity_verified": True,
        "base_mint_verified": True,
        "quote_mint_verified": True,
        "vault_addresses_verified": True,
        "decimals_verified": True,
        "layout_applicable": True,
        "timestamps_compatible": True,
        "reserve_valuation_supported": True,
        "provider_reserve_usd": "20000",
        "vault_reserve_usd": "20000",
    }
    snapshot.update(overrides)
    return snapshot


def test_liquidity_classes_and_historical_freg_block_only_itself() -> None:
    verified = classify_liquidity(_verified())
    assert verified["classification"] == "VERIFIED_LIQUIDITY"
    assert verified["blocks_entry"] is False
    discrepancy = classify_liquidity(_verified(provider_reserve_usd="68816.0215", vault_reserve_usd="0.000001614"))
    assert discrepancy["classification"] == "LIQUIDITY_DISCREPANCY"
    assert discrepancy["blocks_entry"] is True
    assert discrepancy["rug_pull"] is False
    stale = classify_liquidity(_verified(timestamps_compatible=False))
    assert stale["classification"] == "STALE_LIQUIDITY"
    unknown = classify_liquidity(_verified(timestamps_compatible=None))
    assert unknown["classification"] == "UNKNOWN_LIQUIDITY_FRESHNESS"
    assert unknown["blocks_entry"] is True
    missing = classify_liquidity(_verified(provider_reserve_usd=None, vault_reserve_usd=None, reserve_valuation_supported=False))
    assert missing["classification"] == "MISSING_LIQUIDITY"
    historical = freg_historical_liquidity()
    assert historical["classification"] == "UNVERIFIED_VAULT_IDENTITY"
    assert historical["disagreement"] is True
    assert historical["blocks_entry"] is True
    assert historical["rug_pull"] is False
    assert historical["security_decision"] == "BLOCK_ENTRY"
    assert historical["beneficial_ownership"] == "UNKNOWN_OWNERSHIP"
    assert historical["used_for_unrelated_candidates"] is False
    assert historical["pool"] == FREG_POOL
    preserved = evidence_preservation()
    if preserved["present"]:
        campaigns = preserved["campaigns"]
        assert campaigns["stage49a3-owner-account-preview"]["consumed"] == 1
        assert campaigns["stage49a3-execution-cost-preview"]["consumed"] == 7
        assert campaigns["stage49a4-sol-usd-preview"]["consumed"] == 1
        assert preserved["reset"] is False


def test_launcher_mock_campaign_enters_and_a_blocked_candidate_does_not_stop_the_next(tmp_path: Path) -> None:
    manifest = final_stage49b_manifest()
    assert manifest["activated"] is False
    assert manifest["budgets"] == {"gecko": 258, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 291}
    assert manifest["fully_investigated_candidates_supported"] == 1
    assert manifest["second_full_hold_supported"] is False
    assert manifest["trades_guaranteed"] is False
    assert manifest["sol_usd_refresh"]["requests_included"] == 4
    assert manifest["historical_gecko_cap_150"] == "INTERNAL_STAGE47B_CAMPAIGN_RESTRICTION"
    assert manifest["live_rate_limit_probe"] is False
    stored = json.loads(Path("data/stage49_offline/stage49b_operational_proposal.json").read_text(encoding="utf-8"))
    assert stored["manifest_sha256"] == manifest["manifest_sha256"]
    assert stored["activated"] is False
    assert stored["replaces_prior_manifests"] is False
    preflight = preflight_stage49b(manifest["manifest_sha256"])
    assert preflight["activated"] is False
    assert preflight["genuine_launch"] is False
    with pytest.raises(RuntimeError, match="PILOT_NOT_ACTIVATED"):
        dispatch_stage49b()
    with pytest.raises(RuntimeError, match="PILOT_NOT_ACTIVATED"):
        launch_stage49b(phrase=AUTHORIZATION_PHRASE, manifest_hash=manifest["manifest_sha256"], confirm_launch=False, database=tmp_path / "no.db", responses=[_obs()])
    with pytest.raises(RuntimeError, match="GENUINE_CAMPAIGN_NOT_ACTIVATED"):
        launch_stage49b(
            phrase=AUTHORIZATION_PHRASE,
            manifest_hash=manifest["manifest_sha256"],
            confirm_launch=True,
            database=tmp_path / "prospective.db",
            responses=[_obs()],
        )
    ledger = tmp_path / "authorization.json"
    record = authorize_stage49b(AUTHORIZATION_PHRASE, ledger, manifest["manifest_sha256"])
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert record["activated"] is False
    blocked = tmp_path / "blocked.db"
    blocked_status = launch_stage49b(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        confirm_launch=True,
        database=blocked,
        now=START,
        responses=[_obs(liquidity=_verified(provider_reserve_usd="68816", vault_reserve_usd="1"), observed_at=index) for index in range(5)],
    )
    assert blocked_status["orders"] == 0
    fresh = tmp_path / "fresh.db"
    fresh_status = launch_stage49b(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        confirm_launch=True,
        database=fresh,
        now=START,
        responses=[
            _obs(observed_at=0, price_usd="1"),
            _obs(observed_at=1, price_usd="1"),
            _obs(observed_at=2, price_usd="1.25"),
            _obs(observed_at=3, price_usd="2.0"),
            _obs(observed_at=4, price_usd="0.9"),
        ],
    )
    assert fresh_status["orders"] == 3
    assert fresh_status["open_positions"] == 0
    assert fresh_status["orders_enabled"] is False
    assert fresh_status["execution_ready"] is False
    assert fresh_status["activated"] is False
    empty = tmp_path / "empty.db"
    empty_status = launch_stage49b(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        confirm_launch=True,
        database=empty,
        now=START,
        responses=[_obs(security_available=False, observed_at=index) for index in range(4)],
    )
    assert empty_status["orders"] == 0
    continued = tmp_path / "continued.db"
    nxt = {"mint": "NextMint111111111111111111111111111111111", "pool": "NextPool111111111111111111111111111111111", "symbol": "next"}
    blocked_liquidity = _verified(provider_reserve_usd="68816", vault_reserve_usd="1")
    continued_status = launch_stage49b(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        confirm_launch=True,
        database=continued,
        now=START,
        ticks=7,
        responses=[
            _obs(liquidity=blocked_liquidity, observed_at=0),
            _obs(liquidity=blocked_liquidity, observed_at=1),
            _obs(**nxt, observed_at=0, price_usd="1"),
            _obs(**nxt, observed_at=1, price_usd="1"),
            _obs(**nxt, observed_at=2, price_usd="1.25"),
            _obs(**nxt, observed_at=3, price_usd="2.0"),
            _obs(**nxt, observed_at=4, price_usd="0.9"),
        ],
    )
    assert continued_status["orders"] == 3
    assert continued_status["open_positions"] == 0
    stopped = stop_stage49b(fresh, START)
    assert stopped["agent_state"] == "STOPPED"
    emergency = emergency_stop_stage49b(blocked, START)
    assert emergency["emergency_stop"] is True
    assert emergency["stop_liquidates_positions"] is False
    assert any(row["kind"] == "stop" for row in logs_stage49b(fresh))
    report = report_stage49b(empty)
    assert report["activated"] is False
    assert report["evidence_reset"] is False
    with pytest.raises(SystemExit, match="LAUNCH_NOT_CONFIRMED"):
        main(["--launch", "--confirm-launch", "--phrase", AUTHORIZATION_PHRASE])
    missing_ledger = tmp_path / "missing-ledger.json"
    missing_database = tmp_path / "must-not-launch.db"
    with pytest.raises(SystemExit, match="AUTHORIZATION_LEDGER_MISSING"):
        main([
            "--launch",
            "--confirm-launch",
            "--phrase",
            AUTHORIZATION_PHRASE,
            "--manifest-hash",
            manifest["manifest_sha256"],
            "--ledger",
            str(missing_ledger),
            "--database",
            str(missing_database),
        ])
    assert missing_database.exists() is False
    completed = default_database()
    if completed.exists():
        import sqlite3

        started = sqlite3.connect(f"file:{completed.resolve().as_posix()}?mode=ro", uri=True).execute(
            "SELECT started_at, state FROM campaign WHERE id = 1"
        ).fetchone()
        assert started[0] == "2026-12-04T18:48:27.772297+00:00"
        assert started[1] == "EXPIRED"
