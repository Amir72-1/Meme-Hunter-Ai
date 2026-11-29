"""Stage 47C offline repairs. No sockets and no use of the recorded Stage 47B budget."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services.stage47_continuous_agent import (
    STAGE47B_AUTHORIZATION,
    authoritative_attempt_count as runtime_attempt_count,
    campaign_manifest,
    classify_execution_liquidity,
    classify_pool_migration,
    decide_research,
    isolated_stage47_dir,
    reject_if_runtime_ledger_spent,
)
from app.services.stage47_supervisor import assess_worker, supervise_once
from app.services.stage47_worker import MockTransport, ResearchWorker, extract_articles, pid_alive
from app.services.stage47c_reliability import (
    HELIUS_RPC_ORIGIN,
    RETIRED_STAGE47C_AUTHORIZATION,
    STAGE47C_AUTHORIZATION,
    campaign_manifest_47c,
    dispatch_stage47c_campaign,
    gecko_attempt_findings,
    isolated_stage47c_dir,
    helius_rpc_url,
    prepare_stage47c_pilot,
    record_operational_failure,
    redact_endpoint,
    schedule_feasibility,
)
from tests.test_stage47b_worker import START, Clock, _page, _sha

@pytest.fixture(autouse=True)
def _offline_disk_above_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.stage47_continuous_agent.free_disk_bytes", lambda _path: 3 * 1024 * 1024 * 1024)
    monkeypatch.setattr("app.services.stage47_continuous_agent.authoritative_attempt_count", lambda _root: 0)


RSS = """<?xml version="1.0"?><rss version="2.0"><channel><item><title>Markets report</title><link>https://example.test/markets</link><pubDate>Fri, 27 Nov 2026 00:00:00 GMT</pubDate></item></channel></rss>"""
ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Official exchange announces a listing</title><link href="https://example.test/atom"/><updated>2026-11-27T00:00:00Z</updated></entry></feed>"""


def test_rss_bodies_do_not_crash_and_redirects_are_not_articles() -> None:
    articles, kind = extract_articles({"text": "x"}, source="CoinDesk")
    assert articles == []
    assert kind == "PLAIN_TEXT"
    html_articles, html_kind = extract_articles({"text": "<html><body>denied</body></html>"}, source="CoinDesk")
    assert html_articles == []
    assert html_kind == "HTML"
    broken, broken_kind = extract_articles({"text": "<rss><item></rss>"}, source="CoinDesk")
    assert broken == []
    assert broken_kind == "MALFORMED_XML"
    parsed, parsed_kind = extract_articles({"text": RSS}, source="CoinDesk")
    assert parsed_kind == "RSS_OR_ATOM"
    assert parsed[0]["title"] == "Markets report"
    atom, atom_kind = extract_articles(ATOM, source="The Verge")
    assert atom_kind == "RSS_OR_ATOM"
    assert atom[0]["title"].startswith("Official")
    empty, empty_kind = extract_articles("", source="BBC")
    assert empty == []
    assert empty_kind == "EMPTY"
    oversized, oversized_kind = extract_articles("y" * 200_001, source="BBC")
    assert oversized == []
    assert oversized_kind == "OVERSIZED"


def test_liquidity_and_migration_block_a_price_increase() -> None:
    collapse = classify_execution_liquidity(
        {"price_usd": 0.01, "reserve_in_usd": 1000},
        {"price_usd": 0.02, "reserve_in_usd": 0.00004, "price_change_percentage": {"h1": "90"}},
    )
    assert "LIQUIDITY_COLLAPSE" in collapse["classifications"]
    assert "PRICE_LIQUIDITY_DIVERGENCE" in collapse["classifications"]
    assert "MISSING_LIQUIDITY" not in collapse["classifications"]
    missing = classify_execution_liquidity({"price_usd": 0.01, "reserve_in_usd": 1000}, {"price_usd": 0.02})
    assert missing["classifications"] == ["MISSING_LIQUIDITY"]
    migration = classify_pool_migration(
        [
            {"base_token_mint": "MintSame111", "pool_address": "PoolA"},
            {"base_token_mint": "MintSame111", "pool_address": "PoolB"},
        ]
    )
    assert migration["prices_joined"] is False
    assert migration["migrations"][0]["classifications"] == ["POSSIBLE_POOL_MIGRATION", "MIGRATION_UNVERIFIED"]
    decision = decide_research(
        {"pool_address": "PoolA", "reserve_in_usd": 0.00004, "execution_classifications": collapse["classifications"]},
        {"safe": True, "missing": [], "security_blocked": False},
        observations=4,
        decided_at=START.isoformat(),
    )
    assert decision["decision"] == "REQUEST_MORE_EVIDENCE"
    assert decision["order_placed"] is False
    assert decision["price_change_is_not_executable_profit"] is True


def test_failed_campaign_is_not_resumed_and_pilot_stays_closed(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("httpx.get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr("httpx.post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))
    worker = ResearchWorker(tmp_path, MockTransport(lambda *_args: {"status": 200, "body": _page()}))
    worker.arm(STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=_sha(), clock=START)
    with worker.agent.connect() as connection:
        connection.execute("UPDATE campaign SET worker_state = 'FAILED', stop_reason = 'OPERATIONAL_FAILURE' WHERE id = 1")
        connection.commit()
    status = worker.serve(clock=Clock(), sleeper=lambda _seconds: None, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=_sha())
    assert status["stop_reason"] == "OPERATIONAL_FAILURE"
    assert worker.transport.calls == []
    assert worker.campaign()["expires_at"]
    replacement = isolated_stage47c_dir()
    ledger_before = (replacement / "request_ledger.json").read_bytes()
    manifest_before = (replacement / "campaign_manifest.json").read_bytes()
    recorded_db = replacement / "stage47.db"
    recorded_stamp = (recorded_db.stat().st_mtime_ns, recorded_db.stat().st_size)
    pilot = tmp_path / "pilot"
    prepare_stage47c_pilot(pilot)
    with pytest.raises(RuntimeError, match="HELIUS_API_KEY_MISSING"):
        dispatch_stage47c_campaign(STAGE47C_AUTHORIZATION, operator_action=True, allow_network=True, root=pilot)
    monkeypatch.setenv("HELIUS_API_KEY", "unit-test-helius-key-not-a-secret-value")
    permit = dispatch_stage47c_campaign(STAGE47C_AUTHORIZATION, operator_action=True, allow_network=True, root=pilot)
    assert permit["authorized"] is True
    assert permit["live_http_permitted"] is True
    assert permit["live_http"] is False
    assert permit["requests_sent"] == 0
    assert permit["orders_enabled"] is False
    assert "unit-test-helius-key-not-a-secret-value" not in json.dumps(permit)
    assert (replacement / "request_ledger.json").read_bytes() == ledger_before
    assert (replacement / "campaign_manifest.json").read_bytes() == manifest_before
    assert (recorded_db.stat().st_mtime_ns, recorded_db.stat().st_size) == recorded_stamp
    assert not (pilot / "stage47.db").exists()
    with pytest.raises(RuntimeError, match="CONFIRMATION_PHRASE_MISMATCH"):
        dispatch_stage47c_campaign(RETIRED_STAGE47C_AUTHORIZATION, operator_action=True, allow_network=False, root=pilot)
    gate = dispatch_stage47c_campaign(STAGE47C_AUTHORIZATION, operator_action=True, allow_network=False, root=pilot)
    assert gate["live_http"] is False
    assert gate["requests_sent"] == 0
    assert gate["supervision_enabled"] is True
    assert gate["max_restarts"] == 3
    prepared = prepare_stage47c_pilot(tmp_path / "pilot")
    assert prepared["activated"] is False
    ledger = json.loads((tmp_path / "pilot" / "request_ledger.json").read_text(encoding="utf-8"))
    assert ledger["attempt_count"] == 0
    assert ledger["dispatched"] is False


def test_gecko_findings_flag_unbatched_requests() -> None:
    start = datetime(2026, 11, 27, 22, 25, 37, tzinfo=timezone.utc)
    rows = [{"call_id": "discover-3", "reserved_at": start.isoformat()}]
    for index in range(5):
        rows.append({"call_id": f"monitor-pool{index}-900", "reserved_at": (start + timedelta(seconds=2 + index)).isoformat()})
    finding = gecko_attempt_findings(rows)
    assert finding["individual_monitor_requests"] == 5
    assert finding["batched"] is False
    assert finding["gaps_under_10_seconds"] >= 5


def test_supervisor_refuses_blocks_and_restarts_without_resetting_budget(tmp_path) -> None:
    from app.services.stage47_continuous_agent import isolated_stage47_dir

    before = isolated_stage47_dir() / "stage47.db"
    before_bytes = before.stat().st_mtime_ns if before.is_file() else None
    refused = supervise_once(isolated_stage47_dir(), now=datetime.now(timezone.utc), launch=lambda: (_ for _ in ()).throw(AssertionError("launched")))
    assert refused["action"] == "REFUSED"
    assert refused["restarted"] is False
    if before_bytes is not None:
        assert before.stat().st_mtime_ns == before_bytes
    now = datetime.now(timezone.utc)
    assert assess_worker({"worker_state": "STOPPED", "stop_reason": "LOW_DISK_SPACE"}, None, now=now, process_alive=False, restart_count=0)["restart"] is False
    assert assess_worker({"worker_state": "EMERGENCY_STOP", "stop_reason": "emergency_stop"}, 1, now=now, process_alive=False, restart_count=0)["restart"] is False
    stale = assess_worker(
        {"worker_state": "RUNNING", "stop_reason": None, "last_heartbeat": (now - timedelta(hours=2)).isoformat(), "expires_at": (now + timedelta(hours=1)).isoformat()},
        4321,
        now=now,
        process_alive=True,
        restart_count=0,
    )
    assert stale["restart"] is False
    assert "STALE_HEARTBEAT" in stale["findings"]
    limited = assess_worker(
        {"worker_state": "RUNNING", "expires_at": (now + timedelta(hours=1)).isoformat()},
        99,
        now=now,
        process_alive=False,
        restart_count=3,
    )
    assert limited["reason"] == "RESTART_LIMIT"

    root = tmp_path / "supervised"
    ready = tmp_path / "ready"
    proof = tmp_path / "proof"
    crash = tmp_path / "crash.py"
    recover = tmp_path / "recover.py"
    crash.write_text(
        "\n".join(
            [
                "import os, sys",
                "from datetime import datetime, timezone",
                "from pathlib import Path",
                "root, ready = map(Path, sys.argv[1:])",
                "from datetime import timedelta",
                "from app.services.stage47_worker import MockTransport, ResearchWorker",
                "worker = ResearchWorker(root, MockTransport(lambda *_args: {'status': 200, 'body': {}}))",
                "now = datetime.now(timezone.utc)",
                "expires = now + timedelta(days=1)",
                "with worker.agent.connect() as connection:",
                "    connection.execute(\"INSERT INTO campaign(id, campaign_id, manifest_sha, authorized_at, started_at, expires_at, worker_state, stop_reason, last_heartbeat, live_execution) VALUES (1, 'stage47b-operational-worker', 'sha', ?, ?, ?, 'STOPPED', NULL, NULL, 0)\", (now.isoformat(), now.isoformat(), expires.isoformat()))",
                "    connection.commit()",
                "worker.agent.start(clock=now)",
                "worker.agent.reserve('keep-me', provider='gecko', method='GET', purpose='keep-me', clock=now)",
                "worker.acquire_lock(now, token='child')",
                "worker._set_state('RUNNING', None, now)",
                "ready.write_text(worker.campaign()['expires_at'], encoding='utf-8')",
                "os._exit(1)",
            ]
        ),
        encoding="utf-8",
    )
    recover.write_text(
        "\n".join(
            [
                "import sqlite3, sys",
                "from pathlib import Path",
                "root, proof = map(Path, sys.argv[1:])",
                "connection = sqlite3.connect(root / 'stage47.db')",
                "expires = connection.execute('select expires_at from campaign where id = 1').fetchone()[0]",
                "count = connection.execute('select count(*) from ledger_calls').fetchone()[0]",
                "proof.write_text(expires + '|' + str(count), encoding='utf-8')",
            ]
        ),
        encoding="utf-8",
    )
    project = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in __import__("os").environ.items() if key not in {"MHA_AUDIT_READONLY", "DATABASE_URL"}}
    env["PYTHONPATH"] = str(project)
    log = tmp_path / "crash.log"
    with log.open("w", encoding="utf-8") as handle:
        process = subprocess.Popen([sys.executable, str(crash), str(root), str(ready)], cwd=str(project), env=env, stdout=handle, stderr=handle)
    deadline = __import__("time").time() + 45
    while not ready.exists() and __import__("time").time() < deadline:
        __import__("time").sleep(0.05)
    assert ready.exists(), log.read_text(encoding="utf-8") if log.exists() else "no log"
    assert process.wait(timeout=20) != 0
    expires = ready.read_text(encoding="utf-8")
    launched = {"count": 0}

    def launch() -> None:
        launched["count"] += 1
        subprocess.check_call([sys.executable, str(recover), str(root), str(proof)], cwd=str(project), env=env, timeout=20)

    decision = supervise_once(root, now=datetime.now(timezone.utc), launch=launch, process_alive=pid_alive, max_restarts=1)
    assert decision["restarted"] is True
    assert launched["count"] == 1
    assert decision["deadline_preserved"] is True
    assert decision["budget_rows_preserved"] is True
    assert proof.read_text(encoding="utf-8") == f"{expires}|1"
    again = supervise_once(root, now=datetime.now(timezone.utc), launch=launch, process_alive=lambda _pid: False, max_restarts=1)
    assert again["restarted"] is False
    assert launched["count"] == 1


def test_faults_do_not_stop_the_accelerated_day(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("httpx.get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr("httpx.post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))
    from app.services.stage46_gecko_discovery import NEW_POOLS_URL
    from app.services.stage47_worker import GECKO_MULTI

    state = {"discover": 0, "timeouts": 0, "gecko429": 0}

    def migrated() -> dict:
        page = _page()
        first = page["data"][0]
        second = json.loads(json.dumps(page["data"][1]))
        mint = first["relationships"]["base_token"]["data"]["id"]
        second["relationships"]["base_token"]["data"]["id"] = mint
        page["data"] = [first, second]
        return page

    def collapsed(url: str) -> dict:
        addresses = url.split("/pools/multi/", 1)[1].split(",")
        page = _page()
        rows = []
        for address in addresses:
            row = json.loads(json.dumps(page["data"][0]))
            row["id"] = f"solana_{address}"
            row["attributes"]["address"] = address
            row["attributes"]["base_token_price_usd"] = "0.02"
            row["attributes"]["reserve_in_usd"] = "0.00004"
            row["attributes"]["price_change_percentage"] = {"h1": "90"}
            rows.append(row)
        page["data"] = rows
        return page

    def handler(provider: str, url: str, rpc_method: str | None) -> dict:
        if provider == "news_rss":
            index = state.get("feed", 0)
            state["feed"] = index + 1
            kind = index % 9
            if kind == 0:
                return {"status": 308, "body": {"redirect": "/arc/outboundfeeds/rss", "status": "308"}}
            if kind == 1:
                return {"status": 200, "body": {"text": "<html><body>error</body></html>"}}
            if kind == 2:
                return {"status": 200, "body": {"text": "<rss><item></rss>"}}
            if kind == 3:
                return {"status": 200, "body": {"text": RSS}}
            if kind == 4:
                return {"status": 429, "retry_after": 10, "body": {}}
            if kind == 5 and state["timeouts"] == 0:
                state["timeouts"] += 1
                raise TimeoutError("slow feed")
            if kind == 6:
                return {"status": 200, "body": {"text": ATOM}}
            return {"status": 200, "body": [{"title": "Markets report", "published_at": START, "source": "BBC Technology"}]}
        if provider == "gecko" and url == NEW_POOLS_URL:
            state["discover"] += 1
            return {"status": 200, "body": migrated() if state["discover"] == 2 else _page()}
        if provider == "gecko" and url.startswith(GECKO_MULTI):
            if state["gecko429"] == 0:
                state["gecko429"] += 1
                return {"status": 429, "retry_after": 30, "body": {}}
            return {"status": 200, "body": collapsed(url)}
        if provider == "solana_rpc" and rpc_method == "getTokenLargestAccounts" and state.get("rpc429", 0) == 0:
            state["rpc429"] = 1
            return {"status": 429, "retry_after": 30, "body": {}}
        return {"status": 200, "body": [{"address": "11111111111111111111111111111111"}]}

    clock = Clock()
    worker = ResearchWorker(tmp_path, MockTransport(handler))
    status = worker.serve(clock=clock, sleeper=clock.sleep, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=campaign_manifest()["manifest_sha256"])
    assert status["worker_state"] == "EXPIRED"
    assert any("," in call["url"] for call in worker.transport.calls if call["provider"] == "gecko")
    with worker.agent.connect() as connection:
        payloads = [row[0] for row in connection.execute("SELECT payload_json FROM decisions")]
    joined = "\n".join(payloads)
    assert "LIQUIDITY_COLLAPSE" in joined
    assert "MIGRATION_UNVERIFIED" in joined
    assert "PAPER_ENTRY_CANDIDATE" not in joined
    used = dict(status["budgets_used"])
    clock.now = START + timedelta(days=2)
    again = worker.serve(clock=clock, sleeper=clock.sleep, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=_sha())
    assert again["expires_at"] == status["expires_at"]
    assert again["budgets_used"] == used


def test_record_failure_preserves_ledger(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.stage47c_reliability.pid_alive", lambda _pid: False)
    monkeypatch.setattr("app.services.stage47c_reliability.EXPECTED_START", "2026-11-27T21:40:37.570368+00:00")
    db = tmp_path / "stage47.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        CREATE TABLE campaign (id INTEGER PRIMARY KEY, campaign_id TEXT, manifest_sha TEXT, authorized_at TEXT, started_at TEXT, expires_at TEXT, worker_state TEXT, stop_reason TEXT, last_heartbeat TEXT, live_execution INTEGER);
        CREATE TABLE agent_state (id INTEGER PRIMARY KEY, state TEXT, scheduling_enabled INTEGER, emergency_stop INTEGER, last_heartbeat TEXT, strategy_version TEXT, updated_at TEXT);
        CREATE TABLE ledger_calls (call_id TEXT PRIMARY KEY, provider TEXT, status TEXT);
        CREATE TABLE scheduled_jobs (job_id TEXT PRIMARY KEY, status TEXT);
        CREATE TABLE worker_events (id INTEGER PRIMARY KEY AUTOINCREMENT, level TEXT, message TEXT, recorded_at TEXT);
        """
    )
    connection.execute(
        "INSERT INTO campaign VALUES (1, 'stage47b-operational-worker', 'sha', '2026-11-27T21:40:37.570368+00:00', '2026-11-27T21:40:37.570368+00:00', '2026-11-28T21:40:37.570368+00:00', 'RUNNING', NULL, '2026-11-27T22:40:39.940764+00:00', 0)"
    )
    connection.execute("INSERT INTO agent_state VALUES (1, 'RUNNING', 0, 0, '2026-11-27T22:40:39.940764+00:00', 'v', '2026-11-27T22:40:39.940764+00:00')")
    for index in range(25):
        connection.execute("INSERT INTO ledger_calls VALUES (?, 'gecko', 'RECORDED')", (f"c{index}",))
    for index, status in enumerate(["COMPLETED"] * 17 + ["MISSED"] * 3 + ["FAILED"] * 6 + ["SCHEDULED"] * 5):
        connection.execute("INSERT INTO scheduled_jobs VALUES (?, ?)", (f"j{index}", status))
    connection.commit()
    connection.close()
    result = record_operational_failure(tmp_path)
    assert result["ledger_reset"] is False
    connection = sqlite3.connect(db)
    row = connection.execute("SELECT worker_state, stop_reason, started_at, expires_at, last_heartbeat FROM campaign").fetchone()
    assert row[0] == "FAILED"
    assert row[1] == "OPERATIONAL_FAILURE"
    assert row[2:] == ("2026-11-27T21:40:37.570368+00:00", "2026-11-28T21:40:37.570368+00:00", "2026-11-27T22:40:39.940764+00:00")
    assert connection.execute("SELECT COUNT(*) FROM ledger_calls").fetchone()[0] == 25
    connection.close()


def test_helius_key_stays_out_of_the_manifest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HELIUS_API_KEY", "unit-test-helius-key")
    manifest = campaign_manifest_47c()
    encoded = json.dumps(manifest)
    assert "unit-test-helius-key" not in encoded
    assert manifest["endpoints"]["solana_rpc"] == HELIUS_RPC_ORIGIN
    assert manifest["helius"]["plan"] == "free"
    assert manifest["helius"]["credits_per_call"]["getTokenLargestAccounts"] == 1
    assert manifest["helius"]["api_key_in_manifest"] is False
    assert manifest["supervision_enabled"] is True
    assert manifest["max_restarts"] == 3
    assert manifest["budgets"] == {"gecko": 24, "solana_rpc": 16, "news_rss": 24, "social": 0, "combined": 64}
    secret_url = helius_rpc_url()
    assert "unit-test-helius-key" in secret_url
    assert "unit-test-helius-key" not in redact_endpoint(secret_url)
    assert "api-key=" not in redact_endpoint(secret_url)


def test_two_hour_schedule_fits_eligible_hour_followups() -> None:
    schedule = schedule_feasibility()
    assert schedule["sufficient_for_eligible_hour_followups"] is True
    assert schedule["followup_3600_eligible_admission_seconds"] == [0, 900, 1800, 2700]
    assert 3600 not in schedule["followup_3600_eligible_admission_seconds"]
    assert schedule["still_eligible_after_300_second_cooldown"] == [0, 900, 1800, 2700]


def test_documented_coindesk_url_stays_approved() -> None:
    manifest = campaign_manifest_47c()
    correction = manifest["proposed_feed_corrections"][0]
    assert correction["approved_url"] == "https://www.coindesk.com/arc/outboundfeeds/rss/"
    assert correction["approved_endpoint_changed"] is False
    assert correction["approved_url"] in manifest["endpoints"]["rss"]


def test_stored_cointelegraph_response_does_not_crash_the_parser() -> None:
    evidence = Path(__file__).resolve().parents[1] / "data" / "stage47_offline" / "evidence" / "news-1-1.json"
    payload = json.loads(evidence.read_text(encoding="utf-8"))
    body = payload["body"]
    assert isinstance(body, dict)
    assert "what happened in crypto today" in body["text"].lower()
    articles, kind = extract_articles(body, source="Cointelegraph")
    assert kind == "MALFORMED_XML"
    assert articles == []


def test_sqlite_ledger_is_authoritative_and_json_file_is_unchanged(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.stage47_continuous_agent.authoritative_attempt_count", runtime_attempt_count)
    root = isolated_stage47_dir()
    ledger_path = root / "request_ledger.json"
    before = ledger_path.read_bytes()
    assert runtime_attempt_count(root) == 25
    stored = json.loads(before.decode("utf-8"))
    assert stored["status"] == "UNUSED"
    assert stored["attempt_count"] == 0
    assert stored["dispatched"] is False
    with pytest.raises(RuntimeError, match="LEDGER_ALREADY_USED"):
        reject_if_runtime_ledger_spent(root)
    assert ledger_path.read_bytes() == before

    spent = tmp_path / "spent"
    spent.mkdir()
    connection = sqlite3.connect(spent / "stage47.db")
    connection.execute("CREATE TABLE ledger_calls (call_id TEXT PRIMARY KEY)")
    connection.execute("INSERT INTO ledger_calls VALUES ('kept')")
    connection.commit()
    connection.close()
    static = spent / "request_ledger.json"
    static.write_text('{"status": "UNUSED", "attempt_count": 0, "dispatched": false}\n', encoding="utf-8")
    original = static.read_bytes()
    assert runtime_attempt_count(spent) == 1
    with pytest.raises(RuntimeError, match="LEDGER_ALREADY_USED"):
        reject_if_runtime_ledger_spent(spent)
    assert static.read_bytes() == original
