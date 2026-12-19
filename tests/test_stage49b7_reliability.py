"""Stage 49B.7 response decoding, slot release, and eligible scheduling. No provider calls."""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from app.services.pump_bonding_curve import DEFAULT_PUBKEY, curve_fee_bps_from_accounts
from app.services.pumpswap_feeconfig_layout import PUMP_FEE_PROGRAM_ID, encode_fee_config
from app.services.pumpswap_sdk_reference import SdkFeeTier, SdkFees
from app.services.solana_pda import b58encode
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage47c_reliability import HELIUS_RPC_ORIGIN
from app.services.stage49a4_runner import (
    GenuineCampaignProvider,
    ProspectiveRunner,
    initialize_campaign,
    observation_from_campaign_response,
    qualification_occupies_slot,
)
from app.services.stage49b1_qualification import (
    DIAGNOSTIC_RESPONSE_CHARS,
    MAX_PROVIDER_RESPONSE_BYTES,
    complete_provider_body,
    parse_multiple_accounts,
    sanitized_raw_response,
)
from app.services.stage49b1_reliability import parse_news_feed
from app.services.stage49b_launcher import default_campaign_transport
from tests.test_stage49b1_qualification import ADMIN, START

FIELDS = {
    "creator": DEFAULT_PUBKEY,
    "creator_fee_bps": 0,
    "is_mayhem_mode": False,
    "virtual_token_reserves": 1_000_000_000_000,
    "virtual_quote_reserves": 30_000_000_000,
    "quote_mint": DEFAULT_PUBKEY,
}


def _fee_bytes() -> bytes:
    return encode_fee_config(admin=ADMIN, flat_fees=SdkFees(25, 5, 0), fee_tiers=[SdkFeeTier(0, SdkFees(25, 5, 0))])


def _account(data: bytes) -> dict:
    return {
        "owner": PUMP_FEE_PROGRAM_ID,
        "executable": False,
        "lamports": 1,
        "data": [base64.b64encode(data).decode("ascii"), "base64"],
    }


def _fee_body(*, pad: int = 0) -> dict:
    raw = _fee_bytes()
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"context": {"slot": 1}, "value": [_account(raw), _account(raw)]},
    }
    if pad:
        body["padding"] = "x" * pad
    return body


def _runner(tmp_path: Path, name: str) -> ProspectiveRunner:
    database = tmp_path / f"{name}.db"
    initialize_campaign(
        database,
        now=START,
        provider_mode="genuine",
        budgets={"gecko": 258, "solana_rpc": 60, "news_rss": 4},
        solana_rpc_endpoint=HELIUS_RPC_ORIGIN,
    )
    return ProspectiveRunner(database, provider=None, disk_free=MIN_FREE_DISK_BYTES)


def _rank(score: int = 45, *, qualifies: bool = True, net_buys: int = 1) -> dict:
    return {
        "score": score,
        "qualifies_for_rpc": qualifies,
        "tie_break": {
            "reserve_usd": "1000",
            "net_buys": net_buys,
            "buyers": 2,
            "pool_created_at": "2026-12-13T13:26:00Z",
        },
    }


def _insert(runner: ProspectiveRunner, index: int, evidence: dict, *, symbol: str, history: list | None = None) -> str:
    mint = b58encode(index.to_bytes(32, "big"))
    pool = b58encode((index + 1000).to_bytes(32, "big"))
    runner.connection.execute(
        """
        INSERT INTO candidates (
            mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
            history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
        ) VALUES (?, ?, ?, 'DISCOVERED', 45, ?, ?, ?, ?, ?, 'ranked', 'UNKNOWN', 'UNKNOWN', 'stage48-research-v1')
        """,
        (
            mint,
            pool,
            symbol,
            START.isoformat(),
            START.isoformat(),
            START.isoformat(),
            json.dumps(history or []),
            json.dumps(evidence),
        ),
    )
    return mint


def _market(retrieved_at: str) -> list[dict]:
    return [{"source": "market", "retrieved_at": retrieved_at, "price_usd": "1", "reserve_usd": "1000"}]


def test_large_helius_json_decodes_and_diagnostic_truncation_does_not_hide_accounts() -> None:
    body = _fee_body(pad=9000)
    assert len(json.dumps(body)) > DIAGNOSTIC_RESPONSE_CHARS
    observation = observation_from_campaign_response({"kind": "fees"}, {"status": 200, "body": body}, START.isoformat())
    assert observation["raw_provider"]["body"] == {"truncated": True, "bytes": len(json.dumps(body, default=str))}
    assert parse_multiple_accounts(observation["raw_provider"]["body"]) == []
    accounts = parse_multiple_accounts(complete_provider_body(observation))
    assert len(accounts) == 2
    assert accounts[0]["owner"] == PUMP_FEE_PROGRAM_ID
    assert accounts[1]["data"][0] == body["result"]["value"][1]["data"][0]
    decoded = curve_fee_bps_from_accounts(accounts, FIELDS, mint_supply=None)
    assert decoded["supported"] is True
    assert decoded["fee_account_role"] == "bonding_curve_fee_config"
    restored = json.loads(json.dumps(observation))
    assert parse_multiple_accounts(complete_provider_body(restored))[1]["data"][0] == accounts[1]["data"][0]
    assert restored["raw_provider"]["body"]["truncated"] is True


def test_small_fee_response_still_decodes() -> None:
    body = _fee_body()
    assert len(json.dumps(body)) <= DIAGNOSTIC_RESPONSE_CHARS
    observation = observation_from_campaign_response({"kind": "fees"}, {"status": 200, "body": body}, START.isoformat())
    assert observation["raw_provider"]["body"]["result"]["value"][1]["owner"] == PUMP_FEE_PROGRAM_ID
    decoded = curve_fee_bps_from_accounts(parse_multiple_accounts(complete_provider_body(observation)), FIELDS, mint_supply=None)
    assert decoded["supported"] is True


@pytest.mark.parametrize(
    "value",
    [
        [],
        [None, None],
        [_account(_fee_bytes())],
        [{"owner": PUMP_FEE_PROGRAM_ID, "data": ["%%%", "base64"]}, {"owner": PUMP_FEE_PROGRAM_ID, "data": ["%%%", "base64"]}],
    ],
)
def test_missing_null_and_malformed_fee_accounts_are_not_verified(value: list) -> None:
    body = {"jsonrpc": "2.0", "result": {"value": value}}
    observation = observation_from_campaign_response({"kind": "fees"}, {"status": 200, "body": body}, START.isoformat())
    decoded = curve_fee_bps_from_accounts(parse_multiple_accounts(complete_provider_body(observation)), FIELDS, mint_supply=None)
    assert decoded["supported"] is False
    assert decoded["reason"] in {"FEE_CONFIG_MISSING", "FEE_CONFIG_UNSUPPORTED", "MISSING_FEE_ACCOUNT"}


def test_truncated_diagnostic_alone_is_not_a_complete_fee_response() -> None:
    payload = {"raw_provider": {"body": {"truncated": True, "bytes": 11388}}}
    assert complete_provider_body(payload) == {}
    decoded = curve_fee_bps_from_accounts(parse_multiple_accounts(complete_provider_body(payload)), FIELDS, mint_supply=None)
    assert decoded == {"supported": False, "reason": "FEE_CONFIG_MISSING"}
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": "FEE_CONFIG_MISSING"}) is True


def test_oversized_response_fails_closed_before_decoding() -> None:
    body = {"text": "x" * (MAX_PROVIDER_RESPONSE_BYTES + 1)}
    observation = observation_from_campaign_response({"kind": "news"}, {"status": 200, "body": body}, START.isoformat())
    assert observation["articles"] == []
    assert observation["provider_body"] == {}

    def transport(_spec):
        return {"status": 200, "body": body}

    provider = GenuineCampaignProvider(transport)
    with pytest.raises(RuntimeError, match="RESPONSE_TOO_LARGE"):
        provider.fetch({"kind": "news", "provider": "news_rss"})


def test_large_rss_document_produces_articles_and_malformed_xml_does_not() -> None:
    items = []
    for index in range(40):
        items.append(
            "<item>"
            f"<title>Headline {index} {'n' * 80}</title>"
            f"<link>https://www.coindesk.com/story-{index}</link>"
            "<pubDate>Thu, 17 Dec 2026 18:00:00 +0000</pubDate>"
            "</item>"
        )
    xml = '<?xml version="1.0"?><rss><channel>' + "".join(items) + "</channel></rss>"
    assert len(xml) > 4000
    observation = observation_from_campaign_response(
        {"kind": "news"},
        {"status": 200, "body": {"text": xml}},
        START.isoformat(),
    )
    assert len(observation["articles"]) == 40
    assert observation["articles"][0]["title"].startswith("Headline 0")
    assert observation["articles"][0]["published_at"] is not None
    assert observation["articles"][0]["source"] == "CoinDesk"
    assert parse_news_feed({"text": xml[:4000]}, START.isoformat()) == []
    assert parse_news_feed({"text": "<rss><channel><item><title>broken"}, START.isoformat()) == []
    bounded = sanitized_raw_response({"status": 200, "body": {"text": xml}})
    assert bounded["body"]["truncated"] is True
    assert len(observation["articles"]) == 40


def test_campaign_transport_keeps_complete_rss_and_rejects_oversize(monkeypatch: pytest.MonkeyPatch) -> None:
    xml = '<?xml version="1.0"?><rss><channel>' + ("<item><title>A</title><link>https://example.test/a</link></item>" * 80) + "</channel></rss>"
    assert len(xml) > 4000

    class _Response:
        def __init__(self, content: bytes, status_code: int = 200) -> None:
            self.content = content
            self.status_code = status_code
            self.headers = {}
            self.encoding = "utf-8"
            self.text = content.decode("utf-8")

    def fake_get(*_args, **_kwargs):
        return _Response(xml.encode("utf-8"))

    monkeypatch.setattr("httpx.get", fake_get)
    spec = {
        "provider": "news_rss",
        "method": "GET",
        "endpoint": "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "rpc_method": None,
        "params": None,
        "follow_redirects": False,
    }
    accepted = default_campaign_transport(spec)
    assert accepted["status"] == 200
    assert accepted["body"]["text"] == xml
    assert len(parse_news_feed(accepted["body"], START.isoformat())) == 80

    def huge_get(*_args, **_kwargs):
        return _Response(b"x" * (MAX_PROVIDER_RESPONSE_BYTES + 8))

    monkeypatch.setattr("httpx.get", huge_get)
    rejected = default_campaign_transport(spec)
    assert rejected["status"] == 0
    assert rejected["error_class"] == "RESPONSE_TOO_LARGE"
    assert rejected["body"]["error"] == "RESPONSE_TOO_LARGE"


def test_malformed_rpc_json_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Response:
        content = b"{not-json"
        status_code = 200
        headers = {}
        encoding = "utf-8"
        text = "{not-json"

    monkeypatch.setattr("httpx.post", lambda *_args, **_kwargs: _Response())
    monkeypatch.setattr("app.services.stage49b_launcher.campaign_rpc_post_url", lambda _spec: "https://mainnet.helius-rpc.com")
    spec = {
        "provider": "solana_rpc",
        "method": "POST",
        "endpoint": "https://mainnet.helius-rpc.com",
        "rpc_method": "getAccountInfo",
        "params": ["mint", {"encoding": "base64"}],
        "follow_redirects": False,
    }
    result = default_campaign_transport(spec)
    assert result["status"] == 0
    assert result["error_class"] == "MALFORMED_JSON"


def test_fee_config_missing_releases_the_slot_once_and_stays_unqualified() -> None:
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": "FEE_CONFIG_MISSING"}) is True
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": "FEE_ACCOUNT_ABSENT"}) is False
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": "FEE_CONFIG_MISSING_NOTE"}) is True


def test_three_terminal_fee_failures_release_slots_for_a_fourth_candidate(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "fee-release")
    try:
        held = []
        for index in range(3):
            held.append(
                _insert(
                    runner,
                    10 + index,
                    {"rank": _rank(), "qualification": {"status": "INCOMPLETE", "reason": "FEE_ACCOUNT_ABSENT", "step": "owners"}},
                    symbol=f"FEE{index}",
                    history=_market(START.isoformat()),
                )
            )
            runner.connection.execute(
                "UPDATE candidates SET state = 'INSUFFICIENT_DATA', rationale = 'FEE_ACCOUNT_ABSENT' WHERE mint = ?",
                (held[-1],),
            )
        nxt = _insert(runner, 40, {"rank": _rank(net_buys=3)}, symbol="NEXT", history=_market(START.isoformat()))
        assert runner._full_packages_begun() == 0
        runner._rank_and_qualify(START)
        runner._rank_and_qualify(START)
        routes = [row["mint"] for row in runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'")]
        states = [
            dict(row)
            for row in runner.connection.execute(
                "SELECT mint, state, rationale FROM candidates WHERE mint IN (?, ?, ?)",
                held,
            )
        ]
        orders = runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        reserved = runner.connection.execute(
            "SELECT qualification_reserved FROM budgets WHERE provider = 'solana_rpc'"
        ).fetchone()[0]
    finally:
        runner.close()
    assert routes == [nxt]
    assert all(row["state"] == "INSUFFICIENT_DATA" and row["rationale"] == "FEE_ACCOUNT_ABSENT" for row in states)
    assert orders == 0
    assert reserved == 0


def test_mixed_qualification_outcomes_keep_the_package_cap(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "mixed")
    try:
        _insert(
            runner,
            11,
            {"rank": _rank(), "qualification": {"status": "INCOMPLETE", "reason": "FEE_ACCOUNT_ABSENT"}},
            symbol="FAILED",
        )
        _insert(runner, 12, {"rank": _rank(), "qualification": {"status": "COMPLETE", "reason": None}}, symbol="DONE")
        _insert(runner, 13, {"rank": _rank(), "qualification": {"status": "ACTIVE"}}, symbol="ACTIVE")
        _insert(runner, 14, {"rank": _rank()}, symbol="WAIT", history=_market(START.isoformat()))
        assert runner._full_packages_begun() == 2
        runner._rank_and_qualify(START)
        routes = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'pool_route'").fetchone()[0]
        active = runner.connection.execute("SELECT COUNT(*) FROM candidates WHERE evidence_json LIKE '%\"status\": \"ACTIVE\"%'").fetchone()[0]
    finally:
        runner.close()
    assert routes == 0
    assert active == 1


def test_temporary_provider_failure_still_retries(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "retry")
    try:
        mint = _insert(
            runner,
            15,
            {"rank": _rank(), "qualification": {"status": "ACTIVE", "step": "fees", "recovery_attempts": 0}},
            symbol="RETRY",
        )
        candidate = runner.connection.execute("SELECT * FROM candidates WHERE mint = ?", (mint,)).fetchone()
        runner.connection.execute(
            """
            INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
            VALUES ('fees-retry', 'fees', 'solana_rpc', 25, ?, 'FAILED', ?, ?, ?)
            """,
            (START.isoformat(), candidate["id"], candidate["mint"], candidate["pool"]),
        )
        job = runner.connection.execute("SELECT * FROM jobs WHERE job_key = 'fees-retry'").fetchone()
        runner._recover_or_abandon(job, START, "PROVIDER_FAILURE")
        stored = json.loads(runner.connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (mint,)).fetchone()[0])
        retries = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'fees' AND status = 'SCHEDULED'").fetchone()[0]
        state = runner.connection.execute("SELECT state FROM candidates WHERE mint = ?", (mint,)).fetchone()[0]
    finally:
        runner.close()
    assert stored["qualification"]["status"] == "ACTIVE"
    assert stored["qualification"]["recovery_attempts"] == 1
    assert retries == 1
    assert state == "DISCOVERED"
    assert qualification_occupies_slot(stored["qualification"]) is True


def test_released_slot_selects_the_highest_ranked_eligible_candidate(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "schedule")
    try:
        for index in range(3):
            _insert(
                runner,
                20 + index,
                {"rank": _rank(), "qualification": {"status": "INCOMPLETE", "reason": "FEE_ACCOUNT_ABSENT"}},
                symbol=f"HELD{index}",
            )
        chosen = None
        for index in range(116):
            mint = _insert(
                runner,
                50 + index,
                {"rank": _rank(net_buys=index)},
                symbol=f"WAIT{index}",
                history=_market(START.isoformat()),
            )
            if index == 115:
                chosen = mint
        low_mints = []
        for index in range(5):
            low_mints.append(
                _insert(
                    runner,
                    200 + index,
                    {"rank": _rank(25, qualifies=False, net_buys=99)},
                    symbol=f"LOW{index}",
                    history=_market(START.isoformat()),
                )
            )
        runner._rank_and_qualify(START)
        runner._rank_and_qualify(START)
        routes = [row["mint"] for row in runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'")]
        monitors = runner.connection.execute(
            f"SELECT COUNT(*) FROM jobs WHERE kind = 'monitor' AND mint IN ({','.join('?' for _ in low_mints)})",
            low_mints,
        ).fetchone()[0]
        reserved = runner.connection.execute(
            "SELECT qualification_reserved, maximum, consumed FROM budgets WHERE provider = 'solana_rpc'"
        ).fetchone()
    finally:
        runner.close()
    assert routes == [chosen]
    assert monitors == 0
    assert reserved["qualification_reserved"] == 0
    assert reserved["consumed"] == 0
    assert reserved["maximum"] == 60


def test_stale_eligible_candidate_is_refreshed_before_qualification(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "stale")
    try:
        mint = _insert(
            runner,
            16,
            {"rank": _rank()},
            symbol="STALE",
            history=_market(START.isoformat()),
        )
        later = START + timedelta(seconds=61)
        runner._rank_and_qualify(later)
        routes = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'pool_route'").fetchone()[0]
        refresh = runner.connection.execute(
            "SELECT kind, status, mint FROM jobs WHERE kind = 'monitor'"
        ).fetchone()
        evidence = json.loads(runner.connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (mint,)).fetchone()[0])
    finally:
        runner.close()
    assert routes == 0
    assert refresh["mint"] == mint
    assert refresh["status"] == "SCHEDULED"
    assert evidence.get("qualification") is None
    assert evidence.get("security_available") is not True


def test_non_rpc_candidates_stop_at_the_market_observation_limit(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "limit")
    try:
        mint = _insert(
            runner,
            17,
            {"rank": _rank(25, qualifies=False)},
            symbol="LOW",
            history=_market(START.isoformat()) + _market((START + timedelta(seconds=30)).isoformat()),
        )
        candidate = runner.connection.execute("SELECT * FROM candidates WHERE mint = ?", (mint,)).fetchone()
        runner._schedule_followup(
            candidate,
            {"priority": 40, "entry_allowed": False, "liquidity_blocks": False, "state": "DISCOVERED"},
            START + timedelta(seconds=30),
        )
        state = runner.connection.execute("SELECT state, rationale FROM candidates WHERE mint = ?", (mint,)).fetchone()
        monitors = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE mint = ? AND kind = 'monitor'", (mint,)).fetchone()[0]
    finally:
        runner.close()
    assert state["state"] == "INSUFFICIENT_DATA"
    assert state["rationale"] == "unqualified candidate has no further scheduled checks"
    assert monitors == 0


def test_missing_security_fields_do_not_become_verified() -> None:
    observation = observation_from_campaign_response(
        {"kind": "security", "mint": "mint"},
        {"status": 200, "body": {"jsonrpc": "2.0", "result": {"value": None}}},
        START.isoformat(),
    )
    assert observation["security_available"] is False
    assert observation["mint_authority"] == "UNKNOWN"
    assert observation["freeze_authority"] == "UNKNOWN"
    assert observation.get("mint_decode", {}).get("decoded") is not True


def _active_fee_candidate(runner: ProspectiveRunner, index: int, *, protocol: str = "pump_fun_bonding_curve") -> sqlite3.Row:
    mint = _insert(
        runner,
        index,
        {
            "rank": _rank(),
            "protocol": protocol,
            "bonding_curve": FIELDS,
            "supply": 1_000_000_000,
            "qualification": {"status": "ACTIVE", "step": "owners", "recovery_attempts": 0},
        },
        symbol=f"FEE{index}",
        history=_market(START.isoformat()),
    )
    candidate = runner.connection.execute("SELECT * FROM candidates WHERE mint = ?", (mint,)).fetchone()
    runner.connection.execute(
        """
        INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
        VALUES (?, 'fees', 'solana_rpc', 25, ?, 'RESPONDED', ?, ?, ?)
        """,
        (f"fees-{mint}", START.isoformat(), candidate["id"], candidate["mint"], candidate["pool"]),
    )
    return runner.connection.execute("SELECT * FROM jobs WHERE job_key = ?", (f"fees-{mint}",)).fetchone()


def _apply_fee(runner: ProspectiveRunner, job: sqlite3.Row, body: dict | None, *, payload: dict | None = None) -> dict:
    if payload is None:
        payload = observation_from_campaign_response({"kind": "fees"}, {"status": 200, "body": body or {}}, START.isoformat())
    return runner._apply_qualification_step(job, payload, START)


def _qualification(runner: ProspectiveRunner, mint: str) -> dict:
    evidence = json.loads(runner.connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (mint,)).fetchone()[0])
    return evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}


def test_explicit_null_fee_account_releases_one_slot_and_stays_untradable(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "absent")
    try:
        job = _active_fee_candidate(runner, 30)
        body = {"jsonrpc": "2.0", "result": {"value": [_account(_fee_bytes()), None]}}
        assert runner._full_packages_begun() == 1
        result = _apply_fee(runner, job, body)
        runner._apply_qualification_step(job, observation_from_campaign_response({"kind": "fees"}, {"status": 200, "body": body}, START.isoformat()), START)
        stored = _qualification(runner, job["mint"])
        state = runner.connection.execute(
            "SELECT state, security_decision FROM candidates WHERE mint = ?",
            (job["mint"],),
        ).fetchone()
        orders = runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        begun = runner._full_packages_begun()
    finally:
        runner.close()
    assert result["status"] == "FEE_ACCOUNT_ABSENT"
    assert stored["status"] == "INCOMPLETE"
    assert stored["reason"] == "FEE_ACCOUNT_ABSENT"
    assert qualification_occupies_slot(stored) is False
    assert begun == 0
    assert state["state"] == "INSUFFICIENT_DATA"
    assert state["security_decision"] != "VERIFIED"
    assert stored["status"] != "COMPLETE"
    assert orders == 0


def test_present_valid_fee_account_keeps_the_slot(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "present")
    try:
        job = _active_fee_candidate(runner, 31)
        result = _apply_fee(runner, job, _fee_body())
        stored = _qualification(runner, job["mint"])
        begun = runner._full_packages_begun()
        state = runner.connection.execute("SELECT state FROM candidates WHERE mint = ?", (job["mint"],)).fetchone()[0]
    finally:
        runner.close()
    assert result["status"] == "QUALIFICATION_CONTINUED"
    assert stored["status"] == "ACTIVE"
    assert stored.get("reason") is None
    assert begun == 1
    assert state == "DISCOVERED"


@pytest.mark.parametrize(
    "body",
    [
        {"jsonrpc": "2.0", "error": {"code": -32000, "message": "temporary"}},
        {"jsonrpc": "2.0", "result": {}},
        {"jsonrpc": "2.0", "result": {"value": "nope"}},
    ],
)
def test_jsonrpc_error_and_malformed_result_recover_without_releasing(tmp_path: Path, body: dict) -> None:
    runner = _runner(tmp_path, "recover")
    try:
        job = _active_fee_candidate(runner, 32)
        result = _apply_fee(runner, job, body)
        stored = _qualification(runner, job["mint"])
        retries = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'fees' AND status = 'SCHEDULED'").fetchone()[0]
        state = runner.connection.execute("SELECT state FROM candidates WHERE mint = ?", (job["mint"],)).fetchone()[0]
        begun = runner._full_packages_begun()
    finally:
        runner.close()
    assert stored["status"] == "ACTIVE"
    assert stored["recovery_attempts"] == 1
    assert retries == 1
    assert begun == 1
    assert state == "DISCOVERED"
    assert result["status"] in {"JSONRPC_ERROR", "FEE_RESPONSE_INCOMPLETE"}
    assert qualification_occupies_slot(stored) is True


def test_missing_provider_body_and_truncated_diagnostic_recover_without_releasing(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "missing-body")
    try:
        job = _active_fee_candidate(runner, 33)
        missing = _apply_fee(runner, job, None, payload={"raw_provider": {"body": {"truncated": True, "bytes": 11388}}})
        stored_missing = _qualification(runner, job["mint"])
        truncated_job = _active_fee_candidate(runner, 34)
        truncated = _apply_fee(
            runner,
            truncated_job,
            None,
            payload={"provider_body": {"truncated": True, "bytes": 11388}, "raw_provider": {"body": {"truncated": True, "bytes": 11388}}},
        )
        stored_truncated = _qualification(runner, truncated_job["mint"])
        begun = runner._full_packages_begun()
    finally:
        runner.close()
    assert missing["status"] == "FEE_RESPONSE_INCOMPLETE"
    assert truncated["status"] == "FEE_RESPONSE_INCOMPLETE"
    assert stored_missing["status"] == "ACTIVE"
    assert stored_truncated["status"] == "ACTIVE"
    assert qualification_occupies_slot(stored_missing) is True
    assert qualification_occupies_slot(stored_truncated) is True
    assert begun == 2


@pytest.mark.parametrize(
    "body",
    [
        {"jsonrpc": "2.0", "result": {"value": [_account(_fee_bytes())]}},
        {"jsonrpc": "2.0", "result": {"value": [_account(_fee_bytes()), {"owner": "11111111111111111111111111111111", "data": ["", "base64"]}]}},
        {
            "jsonrpc": "2.0",
            "result": {
                "value": [
                    _account(_fee_bytes()),
                    {"owner": PUMP_FEE_PROGRAM_ID, "data": ["%%%", "base64"]},
                ]
            },
        },
    ],
)
def test_invalid_fee_evidence_does_not_become_confirmed_absence(tmp_path: Path, body: dict) -> None:
    runner = _runner(tmp_path, "invalid")
    try:
        job = _active_fee_candidate(runner, 35)
        result = _apply_fee(runner, job, body)
        stored = _qualification(runner, job["mint"])
        state = runner.connection.execute("SELECT state FROM candidates WHERE mint = ?", (job["mint"],)).fetchone()[0]
        orders = runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        begun = runner._full_packages_begun()
    finally:
        runner.close()
    assert result["status"] != "FEE_ACCOUNT_ABSENT"
    assert stored["reason"] != "FEE_ACCOUNT_ABSENT"
    assert stored["status"] == "INCOMPLETE"
    assert qualification_occupies_slot(stored) is True
    assert begun == 1
    assert state == "INSUFFICIENT_DATA"
    assert orders == 0


def test_confirmed_absence_lets_the_highest_ranked_waiter_proceed(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "absent-next")
    try:
        job = _active_fee_candidate(runner, 36)
        waiter = _insert(runner, 41, {"rank": _rank(net_buys=9)}, symbol="NEXT", history=_market(START.isoformat()))
        _insert(runner, 42, {"rank": _rank(net_buys=1)}, symbol="LOWER", history=_market(START.isoformat()))
        body = {"jsonrpc": "2.0", "result": {"value": [None, None]}}
        _apply_fee(runner, job, body)
        routes = [row["mint"] for row in runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'")]
        begun = runner._full_packages_begun()
        orders = runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    finally:
        runner.close()
    assert routes == [waiter]
    assert begun == 0
    assert orders == 0
