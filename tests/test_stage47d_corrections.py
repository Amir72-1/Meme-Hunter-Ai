"""Stage 47D transport, news persistence, and offline study. No sockets and no campaign writes."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from app.services.stage46_gecko_discovery import parse_new_pools
from app.services.stage47_continuous_agent import STAGE47B_AUTHORIZATION, isolated_stage47_dir
from app.services.stage47_worker import (
    SOLANA_RPC,
    SPL_TOKEN_PROGRAM,
    TOKEN_2022_PROGRAM,
    LiveTransport,
    MockTransport,
    ResearchWorker,
    build_solana_rpc_request,
    classify_solana_rpc_response,
    extract_articles,
    recover_stored_news,
)
from app.services.stage47c_reliability import COINDESK_APPROVED_URL, isolated_stage47c_dir
from app.services.stage47d_validation import (
    STAGE47D_AUTHORIZATION,
    KNOWN_MINT,
    KNOWN_POOL,
    campaign_manifest_47d,
    dispatch_stage47d_campaign,
    exceptional_candidate_study,
    isolated_stage47d_dir,
    prepare_stage47d_pilot,
)
from tests.test_stage47b_worker import START, _page, _sha

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><item><title>{title}</title><link>https://example.test/{slug}</link><pubDate>Fri, 27 Nov 2026 00:00:00 GMT</pubDate></item></channel></rss>"""


class _Response:
    def __init__(self, text: str) -> None:
        self.status_code = 200
        self.text = text
        self.headers: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.stage47_continuous_agent.free_disk_bytes", lambda _path: 3 * 1024 * 1024 * 1024)
    monkeypatch.setattr("app.services.stage47_continuous_agent.authoritative_attempt_count", lambda _root: 0)
    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr(httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))


def _worker(tmp_path: Path, handler) -> ResearchWorker:
    worker = ResearchWorker(tmp_path, MockTransport(handler))
    worker.arm(STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=_sha(), clock=START)
    worker.agent.start(clock=START)
    return worker


def test_transport_serializes_mint_params_for_both_methods(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict] = []

    def post(url: str, json: dict | None = None, **_kwargs: object) -> _Response:
        captured.append({"url": url, "json": json})
        owner = SPL_TOKEN_PROGRAM if json and json["method"] == "getAccountInfo" else TOKEN_2022_PROGRAM
        body = {"jsonrpc": "2.0", "id": 1, "result": {"value": {"owner": owner}}}
        if json and json["method"] == "getTokenLargestAccounts":
            body = {"jsonrpc": "2.0", "id": 1, "result": {"value": [{"address": KNOWN_MINT, "amount": "1"}]}}
        return _Response(json_text(body))

    monkeypatch.setattr(httpx, "post", post)
    transport = LiveTransport({"live_http_permitted": True}, execute_live=True)
    endpoint = "https://mainnet.helius-rpc.com/?api-key=stage47d-test-key"
    for method in ("getAccountInfo", "getTokenLargestAccounts"):
        request = build_solana_rpc_request(method, KNOWN_MINT)
        transport.send("solana_rpc", "POST", endpoint, rpc_method=method, rpc_request=request)
    assert captured[0]["json"] == {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getAccountInfo",
        "params": [KNOWN_MINT, {"encoding": "jsonParsed"}],
    }
    assert captured[1]["json"]["params"] == [KNOWN_MINT]
    assert KNOWN_POOL not in json.dumps(captured)
    assert "stage47d-test-key" not in json.dumps([item["json"] for item in captured])
    with pytest.raises(RuntimeError, match="INVALID_RPC_PARAMS"):
        transport.send(
            "solana_rpc",
            "POST",
            endpoint,
            rpc_method="getAccountInfo",
            rpc_request={"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo", "params": []},
        )
    assert len(captured) == 2


def test_rpc_success_requires_a_valid_result() -> None:
    invalid = classify_solana_rpc_response(
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Missing param at index 0"}},
        request_id=1,
        method="getAccountInfo",
    )
    assert invalid["error_class"] == "INVALID_RPC_PARAMS"
    assert invalid["retry"] is False
    assert invalid["security"] == "UNKNOWN"
    assert classify_solana_rpc_response({"jsonrpc": "2.0", "id": 2, "result": {}}, request_id=1, method="getAccountInfo")["error_class"] == "RPC_ID_MISMATCH"
    assert classify_solana_rpc_response({"jsonrpc": "2.0", "id": 1, "result": {"value": None}}, request_id=1, method="getAccountInfo")["error_class"] == "NULL_RPC_RESULT"
    assert classify_solana_rpc_response({"jsonrpc": "2.0", "id": 1, "result": {"value": {}}}, request_id=1, method="getAccountInfo")["error_class"] == "MISSING_RPC_FIELDS"
    unexpected = classify_solana_rpc_response(
        {"jsonrpc": "2.0", "id": 1, "result": {"value": {"owner": "11111111111111111111111111111111"}}},
        request_id=1,
        method="getAccountInfo",
    )
    assert unexpected["error_class"] == "UNEXPECTED_ACCOUNT_OWNER"
    spl = classify_solana_rpc_response(
        {"jsonrpc": "2.0", "id": 1, "result": {"value": {"owner": SPL_TOKEN_PROGRAM}}},
        request_id=1,
        method="getAccountInfo",
    )
    token_2022 = classify_solana_rpc_response(
        {"jsonrpc": "2.0", "id": 1, "result": {"value": {"owner": TOKEN_2022_PROGRAM}}},
        request_id=1,
        method="getAccountInfo",
    )
    assert spl["token_program"] == "SPL"
    assert token_2022["token_program"] == "TOKEN_2022"
    assert spl["token_2022_method_support"] == "UNKNOWN"
    assert token_2022["token_2022_method_support"] == "UNKNOWN"
    malformed = classify_solana_rpc_response(
        {"jsonrpc": "2.0", "id": 1, "result": {"value": [{"address": "not-a-mint"}]}},
        request_id=1,
        method="getTokenLargestAccounts",
    )
    assert malformed["error_class"] == "MALFORMED_TOKEN_ACCOUNTS"


def test_security_job_sends_the_mint_and_keeps_a_failed_attempt(tmp_path: Path) -> None:
    def handler(_provider: str, _url: str, _rpc_method: str | None) -> dict:
        return {"status": 200, "body": {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "Missing param at index 0"}}}

    worker = _worker(tmp_path, handler)
    pool = parse_new_pools(_page(), retrieved_at=START.isoformat())["records"][0]
    worker._admit(pool, START)
    job_id = f"security-{pool['pool_address']}-getAccountInfo"
    assert worker._security_job(worker._job(job_id), START) is True
    sent = worker.transport.calls[0]["rpc_request"]
    assert sent["params"][0] == pool["base_token_mint"]
    assert sent["params"][0] != pool["pool_address"]
    assert worker._job(job_id)["status"] == "FAILED"
    assert worker._job(job_id)["error_class"] == "INVALID_RPC_PARAMS"
    assert worker.agent.status()["budgets_used"]["solana_rpc"] == 1
    assert worker._security_job(worker._job(job_id), START + timedelta(seconds=11)) is True
    assert len(worker.transport.calls) == 1
    bad = dict(pool)
    bad["pool_address"] = "AHXPnZx4Gj9qbKCigoyT7S619bdtWne3eJ8x5mojkQqj"
    bad["base_token_mint"] = bad["pool_address"]
    bad["base_token_mint_valid"] = False
    worker._admit(bad, START)
    bad_job = f"security-{bad['pool_address']}-getAccountInfo"
    assert worker._security_job(worker._job(bad_job), START + timedelta(seconds=11)) is True
    assert worker._job(bad_job)["error_class"] == "INVALID_RPC_PARAMS"
    assert len(worker.transport.calls) == 1


def test_news_accumulation_survives_spacing_and_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    feeds = (
        {"name": "One", "category": "cryptocurrency", "url": "https://example.test/one.xml"},
        {"name": "Two", "category": "technology", "url": "https://example.test/two.xml"},
    )
    monkeypatch.setattr("app.services.stage47_worker.DEFAULT_RSS_FEEDS", feeds)

    def handler(_provider: str, url: str, _rpc_method: str | None) -> dict:
        title = "First dispatch" if url.endswith("one.xml") else "Second dispatch"
        slug = "one" if url.endswith("one.xml") else "two"
        return {"status": 200, "body": {"text": RSS.format(title=title, slug=slug)}}

    worker = _worker(tmp_path, handler)
    assert worker._news(0, START, START) is False
    assert len(worker.transport.calls) == 1
    resumed = worker._news(0, START, START + timedelta(seconds=11))
    assert resumed is True
    assert len(worker.transport.calls) == 2
    saved = json.loads((tmp_path / "evidence" / "news-0.json").read_text(encoding="utf-8"))
    assert [item["title"] for item in saved["articles"]] == ["First dispatch", "Second dispatch"]
    assert saved["new_observations"] == 2
    reader = ResearchWorker(tmp_path, MockTransport(handler))
    assert reader._news(0, START, START + timedelta(seconds=30)) is True
    assert reader.transport.calls == []
    reread = json.loads((tmp_path / "evidence" / "news-0.json").read_text(encoding="utf-8"))
    assert [item["title"] for item in reread["articles"]] == ["First dispatch", "Second dispatch"]
    with reader.agent.connect() as connection:
        connection.execute("DELETE FROM news_feed_results")
        connection.commit()
    assert reader._news(0, START, START + timedelta(seconds=40)) is True
    recovered = json.loads((tmp_path / "evidence" / "news-0.json").read_text(encoding="utf-8"))
    assert recovered["recovered_historical"] == 2
    assert recovered["new_observations"] == 0
    assert reader.transport.calls == []


def test_truncated_xml_is_not_a_complete_feed() -> None:
    text = RSS.format(title="Cut off", slug="cut")
    articles, kind = extract_articles({"text": text, "truncated": True}, source="The Verge")
    assert articles == []
    assert kind == "OVERSIZED"


def test_followups_past_the_window_are_not_missed_jobs(tmp_path: Path) -> None:
    worker = _worker(tmp_path, lambda *_args: {"status": 200, "body": {}})
    started = worker.campaign()["started_at"]
    expires = START + timedelta(seconds=1000)
    with worker.agent.connect() as connection:
        connection.execute("UPDATE campaign SET expires_at = ? WHERE id = 1", (expires.isoformat(),))
        connection.commit()
    worker._save_job("monitor-inside", "monitor", START + timedelta(seconds=10), "SCHEDULED", "gecko", "inside")
    worker._save_job("monitor-outside", "monitor", expires + timedelta(seconds=60), "SCHEDULED", "gecko", "outside")
    worker._expire(expires)
    assert worker._job("monitor-outside")["status"] == "OUTSIDE_CAMPAIGN_WINDOW"
    assert worker._job("monitor-inside")["status"] == "MISSED"
    assert worker.campaign()["started_at"] == started
    assert worker.campaign()["expires_at"] == expires.isoformat()


def test_status_uses_the_stored_execution_mode(tmp_path: Path) -> None:
    worker = _worker(tmp_path, lambda *_args: {"status": 200, "body": {}})
    worker.live_execution = True
    worker._persist_execution_mode()
    reader = ResearchWorker(tmp_path, MockTransport(lambda *_args: {"status": 200, "body": {}}))
    status = reader.status(START)
    assert status["live_http"] is True
    assert status["execution_mode"] == "GENUINE_HTTP"
    assert status["stored_worker_state"] == status["worker_state"]
    assert "process_health" in status


def test_validation_manifest_is_not_activated(tmp_path: Path) -> None:
    manifest = campaign_manifest_47d()
    encoded = json.dumps(manifest)
    assert STAGE47D_AUTHORIZATION not in encoded
    assert KNOWN_POOL not in json.dumps(manifest["requests"][0]["body"])
    assert manifest["requests"][0]["body"]["params"][0] == KNOWN_MINT
    assert manifest["requests"][1]["body"]["params"] == [KNOWN_MINT]
    assert manifest["coindesk_approved_url"] == COINDESK_APPROVED_URL
    assert manifest["budgets"] == {"gecko": 0, "solana_rpc": 2, "news_rss": 3, "social": 0, "combined": 5}
    assert manifest["token_2022_eligible"] is False
    assert manifest["orders_enabled"] is False
    prepared = prepare_stage47d_pilot(tmp_path / "pilot")
    assert prepared["activated"] is False
    assert prepared["manifest_sha256"] == manifest["manifest_sha256"]
    assert not (tmp_path / "pilot" / "stage47.db").exists()
    with pytest.raises(RuntimeError, match="PILOT_NOT_ACTIVATED"):
        dispatch_stage47d_campaign(STAGE47D_AUTHORIZATION, allow_network=True)
    with pytest.raises(RuntimeError, match="EXISTING_CAMPAIGN_PROTECTED"):
        prepare_stage47d_pilot(isolated_stage47c_dir())


def test_stored_stage47c_evidence_is_only_read() -> None:
    evidence = isolated_stage47c_dir() / "evidence"
    database = isolated_stage47c_dir() / "stage47.db"
    original = isolated_stage47_dir() / "stage47.db"
    before = (
        database.stat().st_mtime_ns,
        database.stat().st_size,
        original.stat().st_mtime_ns,
        (isolated_stage47c_dir() / "request_ledger.json").read_bytes(),
        (isolated_stage47c_dir() / "campaign_manifest.json").read_bytes(),
    )
    recovered = recover_stored_news(evidence)
    study = exceptional_candidate_study(evidence, database)
    assert recovered["new_observations"] == 0
    assert recovered["recovered_historical_unique_articles"] > recovered["campaign_saved_unique_articles"]
    assert any(item["classification"] == "HTTP_REDIRECT_BODY" for item in recovered["feeds"])
    assert study["identity"]["mint"] == KNOWN_MINT
    assert study["identity"]["symbol"] == "freg"
    assert study["reported_plus_30_4x_is_final_multiple"] is False
    assert study["security_at_every_checkpoint"] == "UNKNOWN"
    assert study["orders_created"] is False
    after = (
        database.stat().st_mtime_ns,
        database.stat().st_size,
        original.stat().st_mtime_ns,
        (isolated_stage47c_dir() / "request_ledger.json").read_bytes(),
        (isolated_stage47c_dir() / "campaign_manifest.json").read_bytes(),
    )
    assert after == before


def json_text(payload: dict) -> str:
    return json.dumps(payload)


def test_validation_worker_uses_exact_requests_and_keeps_articles_across_turns(tmp_path: Path) -> None:
    from app.services.stage47d_validation import VALIDATION_FEEDS
    from app.services.stage47d_worker import Stage47DWorker
    from app.services.stage47_worker import SPL_TOKEN_PROGRAM
    from tests.test_stage47b_worker import Clock

    prepare_stage47d_pilot(tmp_path)
    live_db = isolated_stage47c_dir() / "stage47.db"
    before = live_db.stat().st_mtime_ns
    stage47d_root = isolated_stage47d_dir()
    stage47d_db = stage47d_root / "stage47.db"
    stage47d_before = (stage47d_db.stat().st_mtime_ns, stage47d_db.stat().st_size) if stage47d_db.exists() else None
    stage47d_ledger = stage47d_root / "request_ledger.json"
    ledger_before = stage47d_ledger.read_bytes() if stage47d_ledger.exists() else None

    def handler(provider: str, url: str, rpc_method: str | None) -> dict:
        if provider == "solana_rpc" and rpc_method == "getAccountInfo":
            return {"status": 200, "body": {"jsonrpc": "2.0", "id": 1, "result": {"value": {"owner": SPL_TOKEN_PROGRAM, "data": {"parsed": {"info": {"mintAuthority": None, "freezeAuthority": None}}}}}}}
        if provider == "solana_rpc":
            return {"status": 200, "body": {"jsonrpc": "2.0", "id": 1, "result": {"value": [{"address": KNOWN_MINT, "amount": "5"}]}}}
        if "coindesk" in url:
            return {"status": 308, "body": {"redirect": "/arc/outboundfeeds/rss", "followed": False}}
        title = "Telegraph dispatch" if "cointelegraph" in url else "BBC dispatch"
        return {"status": 200, "body": {"text": RSS.format(title=title, slug=title.split()[0].lower())}}

    worker = Stage47DWorker(tmp_path, MockTransport(handler), mock=True)
    sha = campaign_manifest_47d()["manifest_sha256"]
    worker.arm(STAGE47D_AUTHORIZATION, operator_action=True, manifest_sha=sha, clock=START)
    clock = Clock()
    status = worker.run_validation(clock=clock, sleeper=clock.sleep, confirmation=STAGE47D_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert status["stop_reason"] == "validation_complete"
    assert status["execution_mode"] == "MOCK"
    assert status["live_http"] is False
    rpc = [call["rpc_request"] for call in worker.transport.calls if call["provider"] == "solana_rpc"]
    assert [item["method"] for item in rpc] == ["getAccountInfo", "getTokenLargestAccounts"]
    assert rpc[0]["params"] == [KNOWN_MINT, {"encoding": "jsonParsed"}]
    assert rpc[1]["params"] == [KNOWN_MINT]
    assert KNOWN_POOL not in json.dumps(rpc)
    assert not any(call["provider"] == "gecko" for call in worker.transport.calls)
    assert [call["url"] for call in worker.transport.calls if call["provider"] == "news_rss"] == [item["url"] for item in VALIDATION_FEEDS]
    stored = json.loads((tmp_path / "evidence" / f"security-{KNOWN_POOL}-getAccountInfo.json").read_text(encoding="utf-8"))
    assert stored["request"]["params"][0] == KNOWN_MINT
    assert stored["id_matches"] is True
    saved = json.loads((tmp_path / "evidence" / "news-0.json").read_text(encoding="utf-8"))
    assert {item["title"] for item in saved["articles"]} == {"Telegraph dispatch", "BBC dispatch"}
    assert saved["unique_articles"] == 2
    assert live_db.stat().st_mtime_ns == before
    if stage47d_before is None:
        assert not stage47d_db.exists()
    else:
        assert (stage47d_db.stat().st_mtime_ns, stage47d_db.stat().st_size) == stage47d_before
    if ledger_before is not None:
        assert stage47d_ledger.read_bytes() == ledger_before
