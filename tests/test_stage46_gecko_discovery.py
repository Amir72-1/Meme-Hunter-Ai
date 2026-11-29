"""Offline GeckoTerminal new-pool parsing. No live HTTP."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.services.stage46_gecko_discovery import (
    AUTHORIZATION,
    NEW_POOLS_URL,
    compare_pool_observations,
    dispatch_stage46_gecko_campaign,
    evaluate_candidate,
    interpret_security,
    parse_multi_pools,
    parse_new_pools,
    relate_narrative,
    run_stage46_gecko_authorized_pilot,
    run_stage46_provider_upgrade,
    select_candidates,
)
from app.services.stage45_wallet_preflight import PUBLIC_RPC

POOL_A = "7iVCXQn4u6tiTEfNVqbWSEsRdEi69E9oYsSMiepuECwi"
POOL_B = "AHXPnZx4Gj9qbKCigoyT7S619bdtWne3eJ8x5mojkQqj"
MINT_A = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"
MINT_B = "9aDfdcvpTVVLmfeJLEg1b4yj8fKFMxVS2mqqVHHRUjcZ"
WSOL = "So11111111111111111111111111111111111111112"
GATO_POOL = "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m"


def _payload(pool: str, mint: str, created: str, *, price_change: str = "0", market_cap=None, fdv="10", name="Alpha") -> dict:
    return {
        "data": [
            {
                "id": f"solana_{pool}",
                "type": "pool",
                "attributes": {
                    "address": pool,
                    "pool_created_at": created,
                    "base_token_price_usd": "0.01",
                    "reserve_in_usd": "1000",
                    "market_cap_usd": market_cap,
                    "fdv_usd": fdv,
                    "volume_usd": {"h1": "50"},
                    "transactions": {"h1": {"buys": 3, "sells": 1, "buyers": 2, "sellers": 1}},
                    "price_change_percentage": {"h1": price_change},
                },
                "relationships": {
                    "base_token": {"data": {"id": f"solana_{mint}", "type": "token"}},
                    "quote_token": {"data": {"id": f"solana_{WSOL}", "type": "token"}},
                    "dex": {"data": {"id": "pumpswap", "type": "dex"}},
                },
            }
        ],
        "included": [
            {"id": f"solana_{mint}", "type": "token", "attributes": {"address": mint, "name": name, "symbol": "ALP"}},
            {"id": f"solana_{WSOL}", "type": "token", "attributes": {"address": WSOL, "name": "Wrapped SOL", "symbol": "SOL"}},
            {"id": "pumpswap", "type": "dex", "attributes": {"name": "PumpSwap"}},
        ],
    }


def test_new_pool_parser_keeps_missing_fields_unknown_and_separates_fdv() -> None:
    parsed = parse_new_pools(_payload(POOL_A, MINT_A, "2026-11-26T12:00:00Z", market_cap=None, fdv="999"), retrieved_at="2026-11-26T12:05:00Z")
    row = parsed["records"][0]
    assert row["pool_address"] == POOL_A
    assert row["pool_created_at"] == "2026-11-26T12:00:00Z"
    assert row["token_created_at"] == "UNKNOWN"
    assert row["pool_creation_is_not_mint_creation"] is True
    assert row["base_token_mint"] == MINT_A
    assert row["quote_token_mint"] == WSOL
    assert row["token_name"] == "Alpha"
    assert row["token_symbol"] == "ALP"
    assert row["dex"] == "PumpSwap"
    assert row["price_usd"] == 0.01
    assert row["reserve_in_usd"] == 1000
    assert row["market_cap_usd"] == "UNKNOWN"
    assert row["fdv_usd"] == 999
    assert row["market_cap_copied_from_fdv"] is False
    assert row["transactions"]["h1"]["buyers"] == 2
    assert row["provider_observed_at"] == "UNKNOWN"
    assert row["retrieved_at"] == "2026-11-26T12:05:00Z"
    assert parsed["live_endpoint_verified"] is False
    empty = parse_new_pools({"data": [{"attributes": {}}]}, retrieved_at="2026-11-26T12:05:00Z")
    assert empty["records"][0]["token_name"] == "UNKNOWN"
    assert empty["records"][0]["pool_address_valid"] is False


def test_selection_ignores_price_and_keeps_rejections() -> None:
    early = parse_new_pools(_payload(POOL_A, MINT_A, "2026-11-26T12:00:00Z", price_change="0"), retrieved_at="t")["records"][0]
    late = parse_new_pools(_payload(POOL_B, MINT_B, "2026-11-26T12:30:00Z", price_change="500", name="Beta"), retrieved_at="t")["records"][0]
    invalid = parse_new_pools(_payload("not-a-pool", MINT_A, "2026-11-26T11:00:00Z"), retrieved_at="t")["records"][0]
    gato = parse_new_pools(_payload(GATO_POOL, MINT_A, "2026-11-26T11:30:00Z"), retrieved_at="t")["records"][0]
    chosen = select_candidates([late, invalid, early, gato], limit=1)
    assert chosen["selection_uses_future_price"] is False
    assert chosen["selected"][0]["pool_address"] == POOL_A
    reasons = {row["pool_address"]: row["rejection_reasons"] for row in chosen["rejected"]}
    assert "invalid_pool_address" in reasons["not-a-pool"]
    assert "already_studied_gato_pool" in reasons[GATO_POOL]
    assert "beyond_candidate_cap" in reasons[POOL_B]


def test_multi_pool_identity_and_timestamp_provenance() -> None:
    first = parse_multi_pools(_payload(POOL_A, MINT_A, "2026-11-26T12:00:00Z"), retrieved_at="2026-11-26T12:05:00Z")
    second_payload = _payload(POOL_A, MINT_A, "2026-11-26T12:00:00Z")
    second_payload["data"][0]["attributes"]["base_token_price_usd"] = "0.02"
    second_payload["data"][0]["attributes"]["reserve_in_usd"] = "1500"
    second_payload["data"][0]["attributes"]["volume_usd"] = {"h1": "80"}
    second_payload["data"][0]["attributes"]["transactions"] = {"h1": {"buys": 5, "sells": 2, "buyers": 4, "sellers": 2}}
    second = parse_multi_pools(second_payload, retrieved_at="2026-11-26T12:10:00Z")
    assert list(second["by_address"]) == [POOL_A]
    change = compare_pool_observations(first["records"][0], second["records"][0])
    assert change["identity"] == "STABLE"
    assert change["price_delta"] == pytest.approx(0.01)
    assert change["liquidity_delta"] == pytest.approx(500)
    assert change["rolling_h1_volume_difference"] == pytest.approx(30)
    assert change["interval_volume_usd"] == "UNKNOWN"
    assert change["buyers_h1_delta"] == 2
    assert change["provider_observed_at"] == "UNKNOWN"
    assert change["retrieved_at"] != first["records"][0]["pool_created_at"]
    moved = dict(second["records"][0])
    moved["base_token_mint"] = MINT_B
    assert compare_pool_observations(first["records"][0], moved)["identity"] == "BASE_MINT_CHANGED"


def test_security_blocker_and_missing_evidence() -> None:
    missing = interpret_security(None)
    assert missing["safe"] is False
    assert missing["security_blocked"] is False
    assert missing["reason"] == "missing_security_is_not_safe"
    raw = {"freeze_authority_status": "VERIFIED_PRESENT", "mint_authority_status": "VERIFIED_REVOKED", "holder_concentration": 0.2, "reserve_in_usd": 1000}
    blocked = interpret_security(raw)
    assert blocked["security_blocked"] is True
    decision = evaluate_candidate({"pool_address": POOL_A, "reserve_in_usd": 1000}, raw, observations=2)
    assert decision["decision"] == "REJECT"
    assert decision["order_placed"] is False
    waiting = evaluate_candidate({"pool_address": POOL_A, "reserve_in_usd": "UNKNOWN"}, None, observations=1)
    assert waiting["decision"] == "REQUEST_MORE_EVIDENCE"


def test_narrative_name_match_is_not_credible_news() -> None:
    related = relate_narrative(
        {"pool_address": POOL_A, "token_name": "Alpha"},
        [{"text": "Alpha the celebrity launched a film", "source": "headline", "published_at": "2026-11-26T12:00:00Z"}],
    )
    assert related["relations"][0]["kind"] == "COINCIDENTAL_NAME"
    assert related["historical_name_match_is_not_sufficient"] is True
    assert related["prospective_monitoring"] is True
    assert related["official_affiliation"] is False


def test_v2_campaign_preserves_original_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.stage46_early_discovery import run_stage46_offline

    run_stage46_offline(tmp_path)
    original = (tmp_path / "collection_campaign_manifest.json").read_bytes()
    ledger = (tmp_path / "request_ledger.json").read_bytes()

    def refuse(*_args, **_kwargs):
        raise AssertionError("external request")

    monkeypatch.setattr(httpx.Client, "request", refuse)
    monkeypatch.setattr(httpx.AsyncClient, "request", refuse)
    with pytest.raises(RuntimeError, match="AWAITING_LIVE_AUTHORIZATION"):
        dispatch_stage46_gecko_campaign(AUTHORIZATION)
    with pytest.raises(RuntimeError, match="AWAITING_LIVE_AUTHORIZATION"):
        run_stage46_provider_upgrade(tmp_path, execute_live=True)
    report = run_stage46_provider_upgrade(tmp_path)
    assert report["live_http_executed"] is False
    assert report["genuine_new_pools_collected"] == 0
    assert (tmp_path / "collection_campaign_manifest.json").read_bytes() == original
    assert (tmp_path / "request_ledger.json").read_bytes() == ledger
    manifest = json.loads((tmp_path / "collection_campaign_manifest_v2.json").read_text(encoding="utf-8"))
    saved_ledger = json.loads((tmp_path / "request_ledger_v2.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "stage46-gecko-v2"
    assert manifest["executed"] is False
    assert manifest["original_manifest_reused"] is False
    assert manifest["max_requests"] == 14
    assert manifest["known_cost"] == "UNKNOWN"
    assert manifest["requests"][0]["url"].endswith("/networks/solana/new_pools?include=base_token,quote_token,dex&page=1")
    assert saved_ledger["attempt_count"] == 0
    assert saved_ledger["max_attempts"] == 14
    assert saved_ledger["status"] == "RESERVED"
    loop = json.loads((tmp_path / "agent_loop_contract.json").read_text(encoding="utf-8"))
    assert loop["loop"][0] == "DISCOVER"
    assert loop["default_decision"] == "WAIT"
    assert loop["not_a_chatbot"] is True


def _two_pools() -> dict:
    first = _payload(POOL_A, MINT_A, "2026-11-26T12:00:00Z")
    second = _payload(POOL_B, MINT_B, "2026-11-26T12:05:00Z", name="Other")
    second["data"][0]["relationships"]["quote_token"] = {"data": {"id": "solana_usdt", "type": "token"}}
    second["included"][1] = {
        "id": "solana_usdt",
        "type": "token",
        "attributes": {"address": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", "name": "USDT", "symbol": "USDT"},
    }
    return {"data": first["data"] + second["data"], "included": first["included"] + second["included"]}


def _mint_result() -> dict:
    return {
        "jsonrpc": "2.0",
        "result": {
            "value": {
                "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                "data": {
                    "parsed": {
                        "type": "mint",
                        "info": {"mintAuthority": None, "freezeAuthority": None, "decimals": 6, "supply": "1000000"},
                    }
                },
            }
        },
    }


def test_authorized_pilot_uses_exact_budget_and_preserves_prior_ledgers(tmp_path: Path) -> None:
    from app.services.stage46_early_discovery import run_stage46_offline

    run_stage46_offline(tmp_path)
    run_stage46_provider_upgrade(tmp_path)
    original = (tmp_path / "collection_campaign_manifest.json").read_bytes()
    original_ledger = (tmp_path / "request_ledger.json").read_bytes()
    v2 = (tmp_path / "collection_campaign_manifest_v2.json").read_bytes()
    start = datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc)
    state = {"now": start}
    seen: list[tuple[str, str, str]] = []

    def clock() -> datetime:
        return state["now"]

    def sleeper(seconds: float) -> None:
        state["now"] = state["now"] + timedelta(seconds=seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), state["now"].isoformat()))
        if request.method == "GET" and str(request.url) == NEW_POOLS_URL:
            return httpx.Response(200, json=_two_pools())
        if request.method == "POST" and str(request.url) == PUBLIC_RPC:
            body = json.loads(request.content.decode("utf-8"))
            if body["method"] == "getAccountInfo":
                assert body["params"] == [MINT_A, {"encoding": "jsonParsed"}]
                return httpx.Response(200, json=_mint_result())
            assert body["method"] == "getTokenLargestAccounts"
            assert body["params"] == [MINT_A]
            return httpx.Response(200, json={"jsonrpc": "2.0", "result": {"value": [{"address": MINT_B, "uiAmount": 0.2}]}})
        if request.method == "GET" and POOL_A in str(request.url) and "/pools/multi/" in str(request.url):
            assert POOL_B not in str(request.url)
            return httpx.Response(200, json=_payload(POOL_A, MINT_A, "2026-11-26T12:00:00Z", price_change="25"))
        return httpx.Response(500, json={"detail": "unexpected"})

    report = run_stage46_gecko_authorized_pilot(
        AUTHORIZATION,
        root=tmp_path,
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleeper=sleeper,
    )
    assert [item[0] for item in seen] == ["GET", "POST", "POST", "GET", "GET", "GET"]
    assert seen[0][1] == NEW_POOLS_URL
    assert seen[3][2] == (start + timedelta(seconds=300)).isoformat()
    assert seen[4][2] == (start + timedelta(seconds=900)).isoformat()
    assert seen[5][2] == (start + timedelta(seconds=3600)).isoformat()
    assert report["attempt_count"] == 6
    assert report["selected_count"] == 1
    assert report["rejected_count"] == 1
    assert report["selection_uses_future_price"] is False
    assert report["order_placed"] is False
    assert report["automatic_orders"] is False
    selected_decision = next(item for item in report["decisions"] if item["pool_address"] == POOL_A)
    rejected_decision = next(item for item in report["decisions"] if item["pool_address"] == POOL_B)
    assert selected_decision["decision"] == "MONITOR"
    assert selected_decision["order_placed"] is False
    assert rejected_decision["decision"] == "REQUEST_MORE_EVIDENCE"
    assert "quote_not_wsol_or_usdc" in rejected_decision["rejection_reasons"]
    assert all(item.get("interval_volume_usd") == "UNKNOWN" for item in report["comparisons"])
    assert (tmp_path / "collection_campaign_manifest.json").read_bytes() == original
    assert (tmp_path / "request_ledger.json").read_bytes() == original_ledger
    assert (tmp_path / "collection_campaign_manifest_v2.json").read_bytes() == v2
    with pytest.raises(RuntimeError, match="LEDGER_ALREADY_USED"):
        run_stage46_gecko_authorized_pilot(AUTHORIZATION, root=tmp_path, transport=httpx.MockTransport(handler), clock=clock, sleeper=sleeper)


def test_failed_discovery_does_not_spend_security_budget(tmp_path: Path) -> None:
    from app.services.stage46_early_discovery import run_stage46_offline

    run_stage46_offline(tmp_path)
    run_stage46_provider_upgrade(tmp_path)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        return httpx.Response(503, json={"detail": "unavailable"})

    report = run_stage46_gecko_authorized_pilot(
        AUTHORIZATION,
        root=tmp_path,
        transport=httpx.MockTransport(handler),
        clock=lambda: datetime(2026, 11, 26, 18, 0, tzinfo=timezone.utc),
        sleeper=lambda _seconds: None,
    )
    assert seen == ["GET"]
    assert report["status"] == "STOPPED"
    assert report["attempt_count"] == 1
    assert report["selected_count"] == 0
    with pytest.raises(RuntimeError, match="CONFIRMATION_PHRASE_MISMATCH"):
        run_stage46_gecko_authorized_pilot("NOT_THE_PHRASE", root=tmp_path)
