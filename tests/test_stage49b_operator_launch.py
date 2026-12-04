import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.services.solana_pda import b58encode
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49a4_runner import SOLANA_RPC, campaign_request_permitted, default_database
from app.services.stage49_paper import FREG_POOL, fresh_pool_paper_cost
from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    authorize_stage49b,
    emergency_stop_stage49b,
    final_stage49b_manifest,
    launch_operator_campaign,
    published_provider_limits,
    report_stage49b,
    run_campaign_ticks,
)
from tools.stage49b_launcher import main

START = datetime(2026, 12, 1, tzinfo=timezone.utc)
DEADLINE = "2026-12-31T00:00:00+00:00"
MINT = b58encode(bytes([7]) * 32)
POOL = b58encode(bytes([9]) * 32)
HASH = "6593298dd89e10c69244d75669df2f76149156baa70f675e0316ee4f38ba8d59"


def _verified() -> dict:
    return {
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


def _records() -> dict:
    return {
        "pool": POOL,
        "sol_usd": "100",
        "fee_bps": {"dex": 30, "protocol": 5, "creator": 5},
        "priority_samples": [0, 0],
        "reserve_usd": "20000",
        "liquidity": _verified(),
    }


def _body(price: str, observed_at: int, *, security: bool = True, provider_time: str | None = None) -> dict:
    stamp = provider_time or f"2026-12-01T00:{observed_at:02d}:00+00:00"
    evidence = {
        "mint": MINT,
        "pool": POOL,
        "symbol": "fresh",
        "price_usd": price,
        "reserve_usd": "20000",
        "buys": 8,
        "sells": 3,
        "buyers": 6,
        "observed_at": observed_at,
        "provider_observed_at": stamp,
        "security_available": security,
        "identity_verified": True,
        "owners_verified": True,
        "mint_authority": "VERIFIED_REVOKED",
        "freeze_authority": "VERIFIED_REVOKED",
        "liquidity_withdraw_authority": "VERIFIED_REVOKED",
        "supply": "100",
        "accounts": [
            {"token_account": f"acct-{index}", "owner": f"wallet-{index}", "owner_verified": True, "share": "0.02", "amount": "2"}
            for index in range(5)
        ],
        "liquidity": _verified(),
        "evidence_records": _records(),
        "news_match": False,
    }
    return {
        "data": [
            {
                "id": f"solana_{POOL}",
                "type": "pool",
                "attributes": {
                    "address": POOL,
                    "pool_created_at": "2026-12-01T00:00:00Z",
                    "base_token_price_usd": price,
                    "reserve_in_usd": "20000",
                    "pool_updated_at": stamp,
                },
                "relationships": {
                    "base_token": {"data": {"id": f"solana_{MINT}", "type": "token"}},
                    "quote_token": {"data": {"id": "solana_So11111111111111111111111111111111111111112", "type": "token"}},
                    "dex": {"data": {"id": "dex", "type": "dex"}},
                },
            }
        ],
        "included": [
            {"id": f"solana_{MINT}", "type": "token", "attributes": {"address": MINT, "name": "Fresh", "symbol": "fresh"}},
            {
                "id": "solana_So11111111111111111111111111111111111111112",
                "type": "token",
                "attributes": {"address": "So11111111111111111111111111111111111111112", "symbol": "SOL"},
            },
            {"id": "dex", "type": "dex", "attributes": {"name": "Test"}},
        ],
        "campaign_evidence": evidence,
    }


class ScriptedHttp:
    def __init__(self, responses: list[dict]) -> None:
        self.responses = responses
        self.specs: list[dict] = []
        self.index = 0

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        assert spec.get("rpc_method") != "sendTransaction"
        self.specs.append(spec)
        if spec.get("provider") == "news_rss":
            return {"status": 200, "headers": {}, "body": {"text": "<rss><channel></channel></rss>"}}
        endpoint = str(spec.get("endpoint") or "")
        if spec.get("provider") == "gecko" and "new_pools" in endpoint:
            self.discoveries = getattr(self, "discoveries", 0) + 1
            if self.discoveries > 1:
                self.index += 1
                return {"status": 200, "headers": {}, "body": {"data": []}}
        current = self.index
        self.index += 1
        return self.responses[min(current, len(self.responses) - 1)]


def _http(prices: list[str], *, security: bool = True) -> ScriptedHttp:
    return ScriptedHttp(
        [{"status": 200, "headers": {}, "body": _body(price, index, security=security)} for index, price in enumerate(prices)]
    )


def _release_lock(path: Path, now: datetime) -> None:
    import sqlite3

    connection = sqlite3.connect(path)
    connection.execute("UPDATE worker_lock SET heartbeat = ?", ((now - timedelta(seconds=31)).isoformat(),))
    connection.commit()
    connection.close()


def _completed_campaign_remains() -> None:
    completed = default_database()
    if not completed.exists():
        return
    import sqlite3

    started = sqlite3.connect(f"file:{completed.resolve().as_posix()}?mode=ro", uri=True).execute(
        "SELECT started_at, state FROM campaign WHERE id = 1"
    ).fetchone()
    assert started[0] == "2026-12-04T18:48:27.772297+00:00"
    assert started[1] == "EXPIRED"


def _authorize(tmp_path: Path, name: str) -> tuple[Path, Path]:
    database = tmp_path / name
    ledger = tmp_path / f"{name}.json"
    authorize_stage49b(AUTHORIZATION_PHRASE, ledger, HASH, deadline=DEADLINE, database=database, now=START)
    return database, ledger


def test_published_limits_match_the_configured_endpoints() -> None:
    limits = published_provider_limits()
    gecko = limits["geckoterminal"]
    rpc = limits["solana_rpc"]
    assert gecko["documentation_url"] == "https://api.geckoterminal.com/docs/index.html"
    assert gecko["documentation_checked_on"] == "2026-12-01"
    assert gecko["calls_per_minute_approximate"] == 10
    assert gecko["public_endpoint_cache_seconds"] == 60
    assert gecko["limits_may_fluctuate"] is True
    assert gecko["configured_base"] in "https://api.geckoterminal.com/api/v2/networks/solana/pools/multi/"
    assert rpc["documentation_url"] == "https://solana.com/docs/references/clusters"
    assert rpc["requests_per_10_seconds_per_ip"] == 100
    assert rpc["requests_per_10_seconds_per_ip_single_method"] == 40
    assert rpc["public_rpc_intended_for_production"] is False
    assert rpc["configured_endpoint"] == SOLANA_RPC
    assert rpc["documented_mainnet_endpoint"] == "https://api.mainnet.solana.com"
    assert limits["live_probe"] is False
    assert final_stage49b_manifest()["manifest_sha256"] == HASH
    blocked = fresh_pool_paper_cost(_records(), pool=FREG_POOL, size=5, reserve_usd="20000", liquidity=_verified())
    assert blocked["entry_supported"] is False
    assert blocked["used_freg_evidence"] is False
    positive = dict(_records())
    positive["priority_samples"] = [50]
    priced = fresh_pool_paper_cost(positive, pool=POOL, size=5, reserve_usd="20000", liquidity=_verified())
    assert priced["entry_supported"] is False
    assert priced["priority_fee_source"] == "POSITIVE_SAMPLE_WITHOUT_SINGLE_POOL_COMPUTE_LIMIT"


def test_operator_workflow_enters_monitors_and_exits_on_mocked_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database, ledger = _authorize(tmp_path, "campaign.db")
    transport = _http(["1", "1", "1.25", "2.0", "0.9"])
    monkeypatch.setattr("app.services.stage49b_launcher.default_campaign_transport", transport)
    main(
        [
            "--launch",
            "--confirm-launch",
            "--phrase",
            AUTHORIZATION_PHRASE,
            "--manifest-hash",
            HASH,
            "--database",
            str(database),
            "--ledger",
            str(ledger),
        ]
    )
    import sqlite3

    started = datetime.fromisoformat(sqlite3.connect(database).execute("SELECT started_at FROM campaign WHERE id = 1").fetchone()[0])
    status = run_campaign_ticks(database, transport, started, 4, disk_free=MIN_FREE_DISK_BYTES)
    assert status["orders"] == 3
    assert status["open_positions"] == 0
    assert status["result_class"] == "GENUINE_DATA_PAPER"
    assert status["orders_enabled"] is False
    assert status["execution_ready"] is False
    assert transport.specs[0]["method"] == "GET"
    assert transport.specs[1]["method"] == "POST"
    assert transport.specs[1]["endpoint"] == SOLANA_RPC
    assert all(spec["rpc_method"] != "sendTransaction" for spec in transport.specs)
    report = report_stage49b(database)
    assert report["activated"] is False
    assert report["mode"] == "PAPER_ONLY"
    stored = json.loads(ledger.read_text(encoding="utf-8"))
    assert stored["state"] == "PAPER_LAUNCHED"
    assert stored["activated"] is False
    with pytest.raises(RuntimeError, match="CAMPAIGN_ALREADY_LAUNCHED"):
        launch_operator_campaign(
            phrase=AUTHORIZATION_PHRASE,
            manifest_hash=HASH,
            confirm_launch=True,
            database=database,
            ledger_path=ledger,
            now=START,
            transport=transport,
            disk_free=MIN_FREE_DISK_BYTES,
        )
    _completed_campaign_remains()


def test_operator_gates_cover_empty_duplicate_rate_limit_reserve_crash_and_expiry(tmp_path: Path) -> None:
    empty_db, empty_ledger = _authorize(tmp_path, "empty.db")
    empty = launch_operator_campaign(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=HASH,
        confirm_launch=True,
        database=empty_db,
        ledger_path=empty_ledger,
        now=START,
        ticks=2,
        transport=_http(["1", "1", "1"], security=False),
        disk_free=MIN_FREE_DISK_BYTES,
    )
    assert empty["orders"] == 0
    duplicate_db, duplicate_ledger = _authorize(tmp_path, "duplicate.db")
    same = _body("1", 0)
    duplicate_http = ScriptedHttp(
        [
            {"status": 200, "headers": {}, "body": same},
            {"status": 200, "headers": {}, "body": same},
            {"status": 200, "headers": {}, "body": same},
        ]
    )
    launch_operator_campaign(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=HASH,
        confirm_launch=True,
        database=duplicate_db,
        ledger_path=duplicate_ledger,
        now=START,
        ticks=2,
        transport=duplicate_http,
        disk_free=MIN_FREE_DISK_BYTES,
    )
    repeated = run_campaign_ticks(duplicate_db, duplicate_http, START + timedelta(seconds=600), 1, disk_free=MIN_FREE_DISK_BYTES)
    assert repeated["orders"] == 0
    import sqlite3

    kinds = [row[0] for row in sqlite3.connect(duplicate_db).execute("SELECT kind FROM events")]
    assert "cached_observation" in kinds
    rate_db, rate_ledger = _authorize(tmp_path, "rate.db")
    rate_http = ScriptedHttp([{"status": 429, "headers": {"Retry-After": "30"}, "body": {}}])
    launch_operator_campaign(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=HASH,
        confirm_launch=True,
        database=rate_db,
        ledger_path=rate_ledger,
        now=START,
        ticks=1,
        transport=rate_http,
        disk_free=MIN_FREE_DISK_BYTES,
    )
    assert rate_http.index == 1
    import sqlite3

    connection = sqlite3.connect(rate_db)
    connection.execute(
        "INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool) VALUES ('discover-again', 'discover', 'gecko', 40, ?, 'SCHEDULED', NULL, NULL, NULL)",
        (START.isoformat(),),
    )
    connection.commit()
    connection.close()
    _release_lock(rate_db, START + timedelta(seconds=5))
    run_campaign_ticks(rate_db, rate_http, START + timedelta(seconds=5), 1, disk_free=MIN_FREE_DISK_BYTES)
    assert rate_http.index == 1
    run_campaign_ticks(rate_db, rate_http, START + timedelta(seconds=40), 1, disk_free=MIN_FREE_DISK_BYTES)
    assert rate_http.index == 2
    reserve_db, reserve_ledger = _authorize(tmp_path, "reserve.db")
    launch_operator_campaign(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=HASH,
        confirm_launch=True,
        database=reserve_db,
        ledger_path=reserve_ledger,
        now=START,
        ticks=0,
        transport=_http(["1"]),
        disk_free=MIN_FREE_DISK_BYTES,
    )
    import sqlite3

    connection = sqlite3.connect(reserve_db)
    connection.execute("UPDATE budgets SET consumed = 30 WHERE provider = 'gecko'")
    connection.commit()
    connection.close()
    reserved = run_campaign_ticks(reserve_db, _http(["1", "1", "1.25"]), START, 3, disk_free=MIN_FREE_DISK_BYTES)
    assert reserved["orders"] == 0
    crash_db, crash_ledger = _authorize(tmp_path, "crash.db")
    with pytest.raises(RuntimeError, match="INJECTED_CRASH"):
        launch_operator_campaign(
            phrase=AUTHORIZATION_PHRASE,
            manifest_hash=HASH,
            confirm_launch=True,
            database=crash_db,
            ledger_path=crash_ledger,
            now=START,
            ticks=1,
            transport=_http(["1", "1", "1.25", "2.0", "0.9"]),
            disk_free=MIN_FREE_DISK_BYTES,
            fault="before_dispatch",
        )
    _release_lock(crash_db, START)
    recovered = run_campaign_ticks(
        crash_db,
        _http(["1", "1", "1.25", "2.0", "0.9"]),
        START,
        1,
        disk_free=MIN_FREE_DISK_BYTES,
    )
    assert recovered["orders"] == 0
    assert recovered["budgets"]["gecko"]["consumed"] == 1
    expiry_db, expiry_ledger = _authorize(tmp_path, "expiry.db")
    expiry_http = _http(["1", "1", "1.25", "1.25"])
    opened = launch_operator_campaign(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=HASH,
        confirm_launch=True,
        database=expiry_db,
        ledger_path=expiry_ledger,
        now=START,
        ticks=2,
        transport=expiry_http,
        disk_free=MIN_FREE_DISK_BYTES,
    )
    assert opened["orders"] == 1
    assert opened["open_positions"] == 1
    expired = run_campaign_ticks(expiry_db, expiry_http, START + timedelta(seconds=7200), 1, disk_free=MIN_FREE_DISK_BYTES)
    assert expired["agent_state"] == "EXPIRED"
    assert expired["open_positions"] == 1
    assert expired["orders"] == 1
    stopped = emergency_stop_stage49b(expiry_db, START + timedelta(seconds=7200))
    assert stopped["emergency_stop"] is True
    assert stopped["stop_liquidates_positions"] is False
    assert stopped["open_positions"] == 1
    low_disk = tmp_path / "low.db"
    low_ledger = tmp_path / "low.json"
    authorize_stage49b(AUTHORIZATION_PHRASE, low_ledger, HASH, deadline=DEADLINE, database=low_disk, now=START)
    with pytest.raises(RuntimeError, match="LOW_DISK"):
        launch_operator_campaign(
            phrase=AUTHORIZATION_PHRASE,
            manifest_hash=HASH,
            confirm_launch=True,
            database=low_disk,
            ledger_path=low_ledger,
            now=START,
            transport=_http(["1"]),
            disk_free=MIN_FREE_DISK_BYTES - 1,
        )
    assert low_disk.exists() is False
    _completed_campaign_remains()
