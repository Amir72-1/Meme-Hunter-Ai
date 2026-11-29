"""Stage 45 offline preflight. No RPC and no production catalog writes."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.data_protection import project_live_catalog_path
from app.services.stage43_fresh_discovery import isolated_stage43_dir, stage34_unspent
from app.services.stage44_sti_foundation import isolated_stage44_dir
from app.services.solana_pda import is_valid_pubkey
from app.services.stage45_wallet_preflight import (
    STATUS,
    _canonical_sha256,
    _fixture_transactions,
    normalize_fixture_transactions,
    prepare_public_wallet_discovery,
    reconstruct_solana_transaction,
    run_stage45_authorized_pilot,
    run_stage45_offline,
    select_genuine_public_wallet,
    select_signature_page,
)


def test_reconstruction_keeps_usd_unknown_and_skips_failed_duplicates() -> None:
    normalized = normalize_fixture_transactions(_fixture_transactions())
    directions = [row["direction"] for row in normalized["events"]]
    assert directions == ["BUY", "FAILED_TRANSACTION", "TRANSFER_IN"]
    buy = normalized["events"][0]
    assert buy["multi_hop"] is True
    assert buy["quote_usd"] == "UNKNOWN"
    assert buy["fee_usd"] == "UNKNOWN"
    assert buy["trade"] is True
    assert buy["swap_programs"] == ["PumpSwap"]
    assert buy["native_sol_delta_lamports"] == -5000
    assert buy["account_rent"] == "UNSUPPORTED"
    assert normalized["events"][1]["trade"] is False
    assert normalized["events"][2]["trade"] is False
    assert "duplicate" in normalized["skipped"]
    assert "failed" in normalized["skipped"]
    assert normalized["performance_without_usd"]["closed"] == []


def test_balance_delta_without_a_known_program_is_not_a_swap() -> None:
    wallet = "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM"
    event = reconstruct_solana_transaction(
        {
            "slot": 1,
            "blockTime": 1764000000,
            "transaction": {"signatures": ["sig-unidentified"], "message": {"accountKeys": [wallet], "instructions": []}},
            "meta": {
                "err": None,
                "fee": 5000,
                "preTokenBalances": [
                    {"owner": wallet, "mint": "So11111111111111111111111111111111111111112", "uiTokenAmount": {"uiAmount": 2.0}},
                    {"owner": wallet, "mint": "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump", "uiTokenAmount": {"uiAmount": 0.0}},
                ],
                "postTokenBalances": [
                    {"owner": wallet, "mint": "So11111111111111111111111111111111111111112", "uiTokenAmount": {"uiAmount": 1.0}},
                    {"owner": wallet, "mint": "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump", "uiTokenAmount": {"uiAmount": 10.0}},
                ],
            },
        },
        wallet,
    )
    assert event["trade"] is False
    assert event["direction"] == "UNKNOWN"
    assert event["reason"] == "balance_delta_without_identified_swap_program"


def test_genuine_wallet_comes_from_stored_provider_evidence() -> None:
    selected = select_genuine_public_wallet()
    again = select_genuine_public_wallet()
    assert selected == again
    assert selected["suitable"] is True
    assert selected["evidence_kind"] == "GENUINE_PROVIDER"
    assert selected["ranked_by_profit"] is False
    assert selected["profitability_classification"] == "UNKNOWN"
    assert is_valid_pubkey(selected["selected"])
    assert selected["selected"] != "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM"


def test_discovery_does_not_promote_mocks_or_uncollected_wallets() -> None:
    wallet = "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM"
    prepared = prepare_public_wallet_discovery(
        [
            {"wallet": wallet, "evidence_kind": "MOCK", "history_collected": False},
            {"wallet": wallet, "evidence_kind": "GENUINE_PROVIDER", "history_collected": False},
            {"wallet": "not-a-wallet", "evidence_kind": "GENUINE_PROVIDER", "history_collected": True},
        ]
    )
    assert prepared["genuine_count"] == 0
    assert prepared["collection_triggered"] is False
    assert prepared["mocked_displayed_as_genuine"] is False


def test_live_dispatch_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="AWAITING_LIVE_AUTHORIZATION"):
        run_stage45_offline(tmp_path, execute_live=True)


def test_offline_preflight_preserves_catalog_and_prior_stages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = project_live_catalog_path()
    before = (catalog.stat().st_mtime_ns, catalog.stat().st_size)
    stage43 = (isolated_stage43_dir() / "request_ledger.json").read_bytes()
    stage44 = (isolated_stage44_dir() / "report.json").read_bytes()

    def refuse(*_args, **_kwargs):
        raise AssertionError("external request")

    monkeypatch.setattr(httpx.Client, "request", refuse)
    monkeypatch.setattr(httpx.AsyncClient, "request", refuse)
    report = run_stage45_offline(tmp_path)
    assert report["status"] == STATUS
    assert report["live_rpc_executed"] is False
    assert report["catalog_unchanged"] is True
    assert report["wallet_discovery"]["genuine_count"] == 0
    assert report["trader_intelligence"]["automatic_buy_sell"] is False
    assert report["collection_manifest"]["executed"] is False
    assert report["collection_manifest"]["sequence"][0]["limit"] == 20
    assert report["collection_manifest"]["sequence"][1]["max"] == 5
    assert report["collection_manifest"]["max_rpc_calls"] == 6
    assert report["prior_evidence"]["stage43_attempt_count"] == 4
    assert report["prior_evidence"]["stage34_remaining_unspent"] is True
    assert report["prior_evidence"]["stage44_stage45_not_executed"] is True
    assert (catalog.stat().st_mtime_ns, catalog.stat().st_size) == before
    assert (isolated_stage43_dir() / "request_ledger.json").read_bytes() == stage43
    assert (isolated_stage44_dir() / "report.json").read_bytes() == stage44
    assert stage34_unspent()["remaining_unspent"] is True
    saved = json.loads((tmp_path / "collection_manifest.json").read_text(encoding="utf-8"))
    assert saved["status"] == STATUS
    assert saved["manifest_sha256"] == _canonical_sha256(saved)
    assert saved["rpc"]["endpoint"] == "https://api.mainnet-beta.solana.com"
    assert saved["rpc"]["configured_endpoint_recorded"] is False
    assert is_valid_pubkey(saved["wallet_selected"])
    assert saved["wallet_profitability_classification"] == "UNKNOWN"
    ledger = json.loads((tmp_path / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["status"] == "RESERVED"
    assert ledger["attempt_count"] == 0
    assert ledger["dispatched"] is False
    assert ledger["manifest_sha256"] == saved["manifest_sha256"]
    assert report["decoder_coverage"]["jupiter"] == "UNSUPPORTED"
    assert report["decoder_coverage"]["account_rent"] == "UNSUPPORTED"
    assert report["trader_study"]["ranking_by_total_profit_alone"] is False
    assert (tmp_path / "stage45.db").is_file()


def test_signature_page_keeps_oldest_successful_five() -> None:
    rows = [{"signature": f"sig-{index}", "slot": 100 - index, "err": None} for index in range(7)]
    rows.append({"signature": "failed", "slot": 1, "err": {"InstructionError": [0, "Custom"]}})
    selected = select_signature_page(rows)
    assert [row["signature"] for row in selected] == ["sig-6", "sig-5", "sig-4", "sig-3", "sig-2"]
    assert "failed" not in [row["signature"] for row in selected]


def test_authorized_pilot_uses_the_frozen_budget(tmp_path: Path) -> None:
    run_stage45_offline(tmp_path)
    posts: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        posts.append(body)
        if body["method"] == "getSignaturesForAddress":
            result = [
                {"signature": "newer", "slot": 20, "err": None},
                {"signature": "older", "slot": 10, "err": None},
                {"signature": "bad", "slot": 5, "err": {"InstructionError": [0, "Custom"]}},
            ]
        else:
            result = None
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    with pytest.raises(RuntimeError, match="CONFIRMATION_PHRASE_MISMATCH"):
        run_stage45_authorized_pilot("nope", root=tmp_path, transport=httpx.MockTransport(handler))
    assert posts == []
    report = run_stage45_authorized_pilot(
        "CONFIRM_STAGE45_WALLET_HISTORY_RESEARCH_PILOT",
        root=tmp_path,
        transport=httpx.MockTransport(handler),
    )
    assert report["live_rpc_executed"] is False
    assert report["rpc_calls"] == 3
    assert report["max_rpc_calls"] == 6
    assert [row["signature"] for row in report["selected_signatures"]] == ["older", "newer"]
    assert posts[0]["params"][1] == {"limit": 20, "commitment": "confirmed"}
    assert posts[1]["params"][0] == "older"
    assert posts[1]["params"][1]["encoding"] == "jsonParsed"
    assert posts[1]["params"][1]["commitment"] == "confirmed"
    assert report["events"][0]["reason"] == "transaction_unavailable"
    assert report["events"][0]["trade"] is False
    assert report["profitability_classification"] == "UNKNOWN"
    assert report["trading_authorized"] is False
    ledger = json.loads((tmp_path / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["attempt_count"] == 3
    assert ledger["calls"][0]["status"] == "RECORDED"
    with pytest.raises(RuntimeError, match="LEDGER_ALREADY_USED"):
        run_stage45_authorized_pilot(
            "CONFIRM_STAGE45_WALLET_HISTORY_RESEARCH_PILOT",
            root=tmp_path,
            transport=httpx.MockTransport(handler),
        )
    with pytest.raises(RuntimeError, match="STAGE45_LEDGER_ALREADY_DISPATCHED"):
        run_stage45_offline(tmp_path)
    assert len(posts) == 3


def test_product_vision_is_recorded() -> None:
    text = Path("docs/PRODUCT_VISION.md").read_text(encoding="utf-8")
    assert "autonomous trading agent" in text
    assert "PAPER_ONLY" in text
    assert "Do not implement a conversational chatbot." in text
