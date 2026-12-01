"""Stage 48 offline decision tests. They do not send provider requests or place orders."""

from __future__ import annotations

import json
from pathlib import Path

from app.services.stage47_worker import canonical_article_url, classify_article, security_inputs_from_rpc
from app.services.stage47d_validation import KNOWN_POOL, isolated_stage47c_dir, isolated_stage47d_dir
from app.services.stage48_engine import (
    evaluate_checkpoint,
    exit_policy,
    freg_provider_validation_case,
    replay_campaign,
    replay_news,
)

START = "2026-11-27T00:00:00+00:00"
MINT = "5sPtvdmak8h3tTQPVXK7kt1rvjHknPTqafM9Qn3XN7cp"


def _mint_body() -> dict:
    return {
        "result": {
            "context": {"slot": 1},
            "value": {
                "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": {
                    "program": "spl-token-2022",
                    "parsed": {
                        "type": "mint",
                        "info": {
                            "mintAuthority": None,
                            "freezeAuthority": None,
                            "supply": "100",
                            "extensions": [{"extension": "metadataPointer", "state": {"authority": None, "metadataAddress": MINT}}],
                        }
                    }
                },
            },
        }
    }


def _history(reserve: str, price: str) -> list[dict]:
    return [
        {"pool": "pool", "mint": MINT, "symbol": "freg", "name": "freg", "reserve_usd": "1000", "price_usd": "1", "transactions": {"m5": {"buys": 3, "sells": 1, "buyers": 3}}, "file": "discover-0.json"},
        {"pool": "pool", "mint": MINT, "symbol": "freg", "name": "freg", "reserve_usd": reserve, "price_usd": price, "transactions": {"m5": {"buys": 8, "sells": 2, "buyers": 6}}, "file": "monitor-batch-300-test.json"},
    ]


def test_parsed_mint_fields_and_method_support_stay_specific() -> None:
    evidence, extensions = security_inputs_from_rpc("getAccountInfo", MINT, _mint_body(), [], error_class=None)
    assert evidence["mint_authority_status"] == "VERIFIED_REVOKED"
    assert evidence["freeze_authority_status"] == "VERIFIED_REVOKED"
    assert evidence["token_program"] == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
    assert extensions["extensions"]["metadataPointer"] == "VERIFIED_PRESENT"
    assert extensions["token_2022_method_support"]["observed"] == "SUCCESS_FOR_THIS_MINT"
    assert extensions["token_2022_method_support"]["universal_compatibility"] is False
    missing, _extensions = security_inputs_from_rpc("getAccountInfo", MINT, {"result": {"value": {}}}, [], error_class=None)
    assert missing["mint_authority_status"] == "UNKNOWN"
    assert missing["token_program"] == "UNKNOWN"


def test_freg_concentration_is_not_called_a_developer_or_pool() -> None:
    root = isolated_stage47d_dir() / "evidence"
    account = root / f"security-{KNOWN_POOL}-getAccountInfo.json"
    before = account.stat().st_mtime_ns
    case = freg_provider_validation_case(root)
    assert case["used_as_stage47c_history"] is False
    assert case["safe"] is False
    assert case["largest_account_ownership"] == "UNKNOWN_OWNERSHIP"
    assert case["largest_account_excluded"] is False
    assert case["assumed_developer"] is False
    assert case["assumed_liquidity_pool"] is False
    assert str(case["largest_account_share"]).startswith("0.95538")
    assert account.stat().st_mtime_ns == before


def test_article_identity_keeps_url_and_does_not_collapse_different_links() -> None:
    from datetime import datetime, timezone

    now = datetime(2026, 11, 27, tzinfo=timezone.utc)
    seen: dict[str, set[str]] = {}
    first = classify_article(
        {"title": "Tech Life", "url": "https://www.bbc.co.uk/sounds/play/one?utm_source=rss", "source": "BBC Technology", "feed_id": "bbc", "published_at": now, "retrieved_at": now},
        now=now,
        seen_titles=seen,
    )
    second = classify_article(
        {"title": "Tech Life", "url": "https://www.bbc.co.uk/sounds/play/two", "source": "BBC Technology", "feed_id": "bbc", "published_at": now},
        now=now,
        seen_titles=seen,
    )
    assert first["url"].endswith("utm_source=rss")
    assert first["canonical_url"] == "https://www.bbc.co.uk/sounds/play/one"
    assert canonical_article_url(first["url"]) == first["canonical_url"]
    assert first["published_at"]
    assert first["retrieved_at"]
    assert first["fingerprint"] != second["fingerprint"]
    assert first["relevance"] == "UNSCORED"


def test_security_blocker_overrides_a_high_opportunity_score() -> None:
    blocked = evaluate_checkpoint(
        _history("2000", "2"),
        {"available": True, "json_rpc_success": True, "authorities": {"mint": "VERIFIED_PRESENT", "freeze": "VERIFIED_REVOKED"}, "security_blocked": True, "largest_account_share": "0.10"},
        "aggressive",
        news_match=False,
        costs_known=True,
        owners_verified=True,
    )
    assert blocked["decision"] == "REJECT"
    assert blocked["execution_ready"] is False
    assert blocked["executable_position_usd"] == "0"
    assert blocked["order_placed"] is False
    waiting = evaluate_checkpoint(
        _history("2000", "2"),
        {"available": False, "reason": "NOT_YET_COLLECTED", "authorities": "UNKNOWN"},
        "balanced",
        news_match=False,
    )
    assert waiting["decision"] == "REQUEST_MORE_EVIDENCE"
    assert waiting["opportunity"]["score"] > 0
    assert waiting["executable_position_usd"] == "0"
    assert "matching_news_not_required" in waiting["missing_evidence"]


def test_exit_policy_does_not_claim_a_fill_during_collapse() -> None:
    policy = exit_policy(
        [{"reserve_usd": "1000", "price_usd": "1"}, {"reserve_usd": "0.4", "price_usd": "2"}],
        "balanced",
    )
    assert policy["state"] == "PAPER_EXIT_CANDIDATE"
    assert policy["stop_can_fail_during_collapse"] is True
    assert policy["guaranteed_protection"] is False
    assert policy["order_placed"] is False


def test_replay_reads_history_without_writing_it(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    body = {
        "data": [
            {
                "attributes": {"address": "pool-1", "base_token_price_usd": "1", "reserve_in_usd": "1000", "pool_created_at": START},
                "relationships": {},
            }
        ]
    }
    (evidence / "discover-0.json").write_text(json.dumps({"body": body}), encoding="utf-8")
    campaign = replay_campaign(evidence, label="fixture")
    assert campaign["execution_eligible"] == 0
    assert campaign["stage47d_security_used"] is False
    assert campaign["realized_simulated_return"] is None
    live = isolated_stage47c_dir() / "stage47.db"
    news = isolated_stage47d_dir() / "evidence"
    before_db = live.stat().st_mtime_ns
    before_news = (news / "news-0.json").stat().st_mtime_ns
    replayed = replay_news(news)
    assert replayed["files_unchanged"] is True
    assert replayed["files_written"] == 0
    assert replayed["recovered_unique_articles"] >= 45
    assert live.stat().st_mtime_ns == before_db
    assert (news / "news-0.json").stat().st_mtime_ns == before_news
