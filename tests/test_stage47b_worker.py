"""Offline end-to-end run of the Stage 47B worker. No sockets."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.services.stage46_gecko_discovery import NEW_POOLS_URL
from app.services.stage47_continuous_agent import STAGE47B_AUTHORIZATION, campaign_manifest
from app.services.stage47_worker import (
    GECKO_MULTI,
    SOLANA_RPC,
    LiveTransport,
    MockTransport,
    ResearchWorker,
    allowed_request,
    classify_article,
    classify_token_accounts,
)

POOLS = [
    ("7iVCXQn4u6tiTEfNVqbWSEsRdEi69E9oYsSMiepuECwi", "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump"),
    ("AHXPnZx4Gj9qbKCigoyT7S619bdtWne3eJ8x5mojkQqj", "9aDfdcvpTVVLmfeJLEg1b4yj8fKFMxVS2mqqVHHRUjcZ"),
    ("9kD314eyrd8cKGWV1Rs7YvnPzJyoHAr5ngL59in4XX71", "Hzi8intQP9nN6a39oFxNgoxK73gD4B4JiETSTrVpump"),
    ("573ecAdFYkAsLsoH9eJZre4FsDZHtMCjxQHVRuZ1Xox1", "2E2m3P6rrTKNxzNmohGzguxnH5fSgDKv4wkagowYpump"),
    ("5dUvvAngWE4MzhS1ujYP8n5KN4eP9nBVKBTToRUcqLVk", "4Wh9iQDNYcBNQfAw3YxcoAxyqQGiVMDU5KrwEZigpump"),
]
WSOL = "So11111111111111111111111111111111111111112"
START = datetime(2026, 11, 27, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _offline_disk_above_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The live volume is below the campaign floor. Offline tests stub that check and do not lower it."""

    monkeypatch.setattr("app.services.stage47_continuous_agent.free_disk_bytes", lambda _path: 3 * 1024 * 1024 * 1024)
    monkeypatch.setattr("app.services.stage47_continuous_agent.authoritative_attempt_count", lambda _root: 0)


def _page() -> dict:
    data = []
    included = [{"id": f"solana_{WSOL}", "type": "token", "attributes": {"address": WSOL, "name": "Wrapped SOL", "symbol": "SOL"}}, {"id": "pumpswap", "type": "dex", "attributes": {"name": "Pump.fun"}}]
    for pool, mint in POOLS:
        data.append(
            {
                "id": f"solana_{pool}",
                "type": "pool",
                "attributes": {
                    "address": pool,
                    "pool_created_at": "2026-11-27T00:00:00Z",
                    "base_token_price_usd": "0.01",
                    "reserve_in_usd": "1000",
                    "fdv_usd": "10",
                    "volume_usd": {"h1": "5"},
                    "transactions": {"h1": {"buys": 2, "sells": 1, "buyers": 2, "sellers": 1}},
                    "price_change_percentage": {"h1": "0"},
                },
                "relationships": {
                    "base_token": {"data": {"id": f"solana_{mint}", "type": "token"}},
                    "quote_token": {"data": {"id": f"solana_{WSOL}", "type": "token"}},
                    "dex": {"data": {"id": "pumpswap", "type": "dex"}},
                },
            }
        )
        included.append({"id": f"solana_{mint}", "type": "token", "attributes": {"address": mint, "name": "Sample", "symbol": "SMP"}})
    return {"data": data, "included": included}


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def test_gates_and_holder_news_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr(httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))
    with pytest.raises(RuntimeError, match="LIVE_NETWORK_DISABLED"):
        LiveTransport(None, execute_live=False)
    assert allowed_request("gecko", "GET", NEW_POOLS_URL) is True
    assert allowed_request("solana_rpc", "POST", SOLANA_RPC, "getAccountInfo") is True
    assert allowed_request("solana_rpc", "POST", SOLANA_RPC, "getBalance") is False
    assert allowed_request("social", "GET", "https://example.test") is False
    accounts = classify_token_accounts(
        [{"address": "11111111111111111111111111111111"}, {"address": "PoolVaultNotAssumed"}],
        verified_vaults=set(),
    )
    assert accounts["safe"] is False
    assert accounts["beneficial_ownership"] == "UNKNOWN"
    assert accounts["excluded"][0]["reason"] == "verified_burn"
    seen: dict[str, set[str]] = {}
    first = classify_article({"title": "Desk reports a rumor", "source": "CoinDesk", "published_at": START}, now=START, seen_titles=seen)
    second = classify_article({"title": "Desk reports a rumor", "source": "CoinDesk", "published_at": START}, now=START, seen_titles=seen)
    assert first["kind"] == "UNVERIFIED_RUMOR"
    assert second["syndicated_copy"] is True
    assert second["independent_corroboration"] is False
    assert first["viral"] is False
    named = classify_article({"title": "A coincidental token name", "source": "CoinDesk", "published_at": START}, now=START, seen_titles=seen)
    assert named["kind"] == "COINCIDENTAL_NAME"


def test_worker_runs_a_day_without_network(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr(httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))
    seen_largest = {"count": 0}

    def handler(provider: str, url: str, rpc_method: str | None) -> dict:
        assert allowed_request(provider, "POST" if provider == "solana_rpc" else "GET", url, rpc_method)
        if provider == "gecko" and url == NEW_POOLS_URL:
            return {"status": 200, "body": _page()}
        if provider == "gecko" and url.startswith(GECKO_MULTI):
            return {"status": 200, "body": _page()}
        if provider == "solana_rpc" and rpc_method == "getTokenLargestAccounts" and seen_largest["count"] == 0:
            seen_largest["count"] += 1
            return {"status": 429, "retry_after": 30, "body": {}}
        if provider == "solana_rpc":
            return {"status": 200, "body": [{"address": "11111111111111111111111111111111", "uiAmount": 1}]}
        return {"status": 200, "body": [{"title": "Markets report", "published_at": START}]}

    clock = Clock()
    worker = ResearchWorker(tmp_path, MockTransport(handler))
    sha = campaign_manifest()["manifest_sha256"]
    with pytest.raises(RuntimeError, match="MANIFEST_MISMATCH"):
        worker.arm(STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha="0" * 64, clock=clock())
    status = worker.serve(clock=clock, sleeper=clock.sleep, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert status["worker_state"] == "EXPIRED"
    assert status["live_http"] is False
    used = status["budgets_used"]
    assert used["gecko"] <= 150
    assert used["solana_rpc"] <= 40
    assert used["news_rss"] <= 240
    assert used["social"] == 0
    assert used["gecko"] > 0
    assert used["news_rss"] > 0
    assert status["missed_observations"] >= 0
    counts = {}
    for call in worker.transport.calls:
        counts[call["provider"]] = counts.get(call["provider"], 0) + 1
    assert counts["gecko"] >= 90
    assert counts["news_rss"] >= 180
    assert counts["solana_rpc"] >= 1
    assert counts.get("social", 0) == 0
    assert "example" not in {call["url"] for call in worker.transport.calls}

    other = ResearchWorker(tmp_path, MockTransport(handler))
    expires = other.campaign()["expires_at"]
    clock.now = START + timedelta(days=2)
    again = other.serve(clock=clock, sleeper=clock.sleep, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert again["worker_state"] == "EXPIRED"
    assert other.campaign()["expires_at"] == expires
    assert again["budgets_used"] == used


def _sha() -> str:
    return campaign_manifest()["manifest_sha256"]


def test_authorization_lock_rejection_and_budget(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr(httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))
    calls = {"n": 0}

    def handler(provider: str, url: str, rpc_method: str | None) -> dict:
        calls["n"] += 1
        assert allowed_request(provider, "POST" if provider == "solana_rpc" else "GET", url, rpc_method)
        return {"status": 200, "body": _page()}

    worker = ResearchWorker(tmp_path, MockTransport(handler))
    sha = _sha()
    with pytest.raises(RuntimeError, match="CONFIRMATION_PHRASE_MISMATCH"):
        worker.arm("CONFIRM_STAGE47_CONTINUOUS_RESEARCH_PILOT", operator_action=True, manifest_sha=sha, clock=START)
    with pytest.raises(RuntimeError, match="OPERATOR_ACTION_REQUIRED"):
        worker.arm(STAGE47B_AUTHORIZATION, operator_action=False, manifest_sha=sha, clock=START)
    worker.arm(STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha, clock=START)
    with pytest.raises(RuntimeError, match="REJECTED_ENDPOINT"):
        worker._dispatch("rejected", provider="solana_rpc", method="POST", purpose="rejected", url=SOLANA_RPC, rpc_method="sendTransaction", clock=START)
    assert worker.agent.status()["budgets_used"]["solana_rpc"] == 0
    assert calls["n"] == 0

    worker.acquire_lock(START, token="primary")
    rival = ResearchWorker(tmp_path, MockTransport(handler))
    with pytest.raises(RuntimeError, match="WORKER_LOCK_HELD"):
        rival.acquire_lock(START, token="other")
    worker.release_lock()
    rival.acquire_lock(START, token="other")
    rival.release_lock()

    from app.services.stage47_continuous_agent import BUDGETS

    monkeypatch.setitem(BUDGETS, "gecko", 1)
    worker.agent.start(clock=START)
    first = worker._dispatch("discover-budget", provider="gecko", method="GET", purpose="discover-budget", url=NEW_POOLS_URL, rpc_method=None, clock=START)
    assert int(first["status"]) == 200
    second = worker._dispatch("discover-budget-2", provider="gecko", method="GET", purpose="discover-budget-2", url=NEW_POOLS_URL, rpc_method=None, clock=START)
    assert second["status"] == "SKIPPED_BUDGET"
    assert calls["n"] == 1


def test_interruption_emergency_and_missed_slots(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr(httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))
    sha = _sha()

    def down(_provider: str, _url: str, _rpc_method: str | None) -> dict:
        raise ConnectionError("down")

    clock = Clock()

    def jump(_seconds: float) -> None:
        clock.now = START + timedelta(days=2)

    worker = ResearchWorker(tmp_path / "interrupt", MockTransport(down))
    failed = worker.serve(clock=clock, sleeper=jump, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert failed["worker_state"] == "EXPIRED"
    with worker.agent.connect() as connection:
        row = connection.execute("SELECT status FROM ledger_calls WHERE call_id = 'discover-0'").fetchone()
    assert row["status"] == "INTERRUPTED"
    spent = failed["budgets_used"]["gecko"]
    recovered = worker.serve(clock=clock, sleeper=jump, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert recovered["worker_state"] == "EXPIRED"
    assert recovered["budgets_used"]["gecko"] == spent
    assert worker.campaign()["expires_at"] == failed["expires_at"]

    def halt(provider: str, url: str, rpc_method: str | None) -> dict:
        emergency.request_stop(clock_b.now, emergency=True)
        return {"status": 200, "body": _page()}

    clock_b = Clock()
    emergency = ResearchWorker(tmp_path / "stop", MockTransport(halt))
    stopped = emergency.serve(clock=clock_b, sleeper=clock_b.sleep, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert stopped["worker_state"] == "EMERGENCY_STOP"
    assert stopped["emergency_stop"] is True
    assert len(emergency.transport.calls) == 1

    def graceful(_provider: str, _url: str, _rpc_method: str | None) -> dict:
        missed.request_stop(clock_c.now, emergency=False)
        return {"status": 200, "body": _page()}

    clock_c = Clock()
    missed = ResearchWorker(tmp_path / "missed", MockTransport(graceful))
    missed.arm(STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha, clock=START)
    clock_c.now = START + timedelta(minutes=30)
    finished = missed.serve(clock=clock_c, sleeper=clock_c.sleep, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert finished["worker_state"] == "STOPPED"
    with missed.agent.connect() as connection:
        rows = connection.execute("SELECT job_id, status FROM scheduled_jobs WHERE job_id LIKE 'discover-%'").fetchall()
    found = {item["job_id"]: item["status"] for item in rows}
    assert found["discover-0"] == "MISSED"
    assert found["discover-1"] == "MISSED"
    assert found["discover-2"] == "COMPLETED"
    assert len(missed.transport.calls) == 1


def test_low_disk_stops_without_deleting_evidence(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpx, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live get")))
    monkeypatch.setattr(httpx, "post", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live post")))
    free = {"bytes": 0}

    def _free(_path) -> int:
        return free["bytes"]

    monkeypatch.setattr("app.services.stage47_continuous_agent.free_disk_bytes", _free)
    sha = _sha()
    worker = ResearchWorker(tmp_path, MockTransport(lambda *_args: {"status": 200, "body": _page()}))
    with pytest.raises(RuntimeError, match="LOW_DISK_SPACE"):
        worker.arm(STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha, clock=START)
    assert worker.campaign() is None
    free["bytes"] = 3 * 1024 * 1024 * 1024
    worker.arm(STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha, clock=START)
    (worker.evidence / "keep.json").write_text("{}", encoding="utf-8")
    free["bytes"] = 1024
    clock = Clock()
    status = worker.serve(clock=clock, sleeper=clock.sleep, confirmation=STAGE47B_AUTHORIZATION, operator_action=True, manifest_sha=sha)
    assert status["stop_reason"] == "LOW_DISK_SPACE"
    assert status["worker_state"] == "STOPPED"
    assert worker.transport.calls == []
    assert (worker.evidence / "keep.json").read_text(encoding="utf-8") == "{}"
    assert worker.agent.status()["budgets_used"]["gecko"] == 0


def test_detached_mock_process_lock_and_recovery(tmp_path) -> None:
    import subprocess
    import sys
    import time

    root = tmp_path / "detached"
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    child = tmp_path / "child_worker.py"
    child.write_text(
        "\n".join(
            [
                "import sys, time",
                "from datetime import datetime, timezone",
                "from pathlib import Path",
                "root, ready, release = map(Path, sys.argv[1:])",
                "from datetime import timedelta",
                "from app.services.stage47_worker import MockTransport, ResearchWorker",
                "worker = ResearchWorker(root, MockTransport(lambda *_args: {'status': 200, 'body': {}}))",
                "now = datetime.now(timezone.utc)",
                "expires = now + timedelta(days=1)",
                "with worker.agent.connect() as connection:",
                "    connection.execute(\"INSERT INTO campaign(id, campaign_id, manifest_sha, authorized_at, started_at, expires_at, worker_state, stop_reason, last_heartbeat, live_execution) VALUES (1, 'stage47b-operational-worker', 'sha', ?, ?, ?, 'STOPPED', NULL, NULL, 0)\", (now.isoformat(), now.isoformat(), expires.isoformat()))",
                "    connection.commit()",
                "worker.acquire_lock(now, token='detached')",
                "ready.write_text('held', encoding='utf-8')",
                "for _ in range(200):",
                "    if release.exists():",
                "        break",
                "    time.sleep(0.05)",
                "worker.release_lock()",
            ]
        ),
        encoding="utf-8",
    )
    project = Path(__file__).resolve().parents[1]
    flags = 0x00000008 | 0x00000200
    log = tmp_path / "child.log"
    env = dict(**{key: value for key, value in __import__("os").environ.items() if key not in {"MHA_AUDIT_READONLY", "DATABASE_URL"}})
    env["PYTHONPATH"] = str(project)
    with log.open("w", encoding="utf-8") as handle:
        process = subprocess.Popen(
            [sys.executable, str(child), str(root), str(ready), str(release)],
            cwd=str(project),
            env=env,
            stdout=handle,
            stderr=handle,
            creationflags=flags,
        )
    deadline = time.time() + 45
    while not ready.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert ready.exists(), log.read_text(encoding="utf-8") if log.exists() else "child produced no log"
    rival = ResearchWorker(root, MockTransport(lambda *_args: {"status": 200, "body": {}}))
    with pytest.raises(RuntimeError, match="WORKER_LOCK_HELD"):
        rival.acquire_lock(datetime.now(timezone.utc), token="other")
    expires = rival.campaign()["expires_at"]
    release.write_text("go", encoding="utf-8")
    assert process.wait(timeout=20) == 0
    clock = Clock()
    deadline_at = datetime.fromisoformat(expires)
    if deadline_at.tzinfo is None:
        deadline_at = deadline_at.replace(tzinfo=timezone.utc)
    clock.now = deadline_at + timedelta(seconds=1)
    recovered = rival.serve(
        clock=clock,
        sleeper=clock.sleep,
        confirmation=STAGE47B_AUTHORIZATION,
        operator_action=True,
        manifest_sha=_sha(),
    )
    assert recovered["worker_state"] == "EXPIRED"
    assert rival.campaign()["expires_at"] == expires
    assert rival.transport.calls == []
