import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49a4_runner import (
    TRADE_OBSERVATION_CEILING,
    GenuineCampaignProvider,
    ProspectiveRunner,
    campaign_request_permitted,
)
from app.services.stage49b1_qualification import rank_market_observation
from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    STAGE49B2_PHRASE,
    authorize_stage49b,
    final_stage49b2_manifest,
    final_stage49b_manifest,
    launch_operator_campaign,
    preflight_stage49b,
)
from tests.test_stage49b1_qualification import (
    BAD_MINT,
    BAD_POOL,
    GOOD_MINT,
    GOOD_POOL,
    START,
    WEAK_MINT,
    WEAK_POOL,
    QualificationHttp,
    _included,
    _pool_row,
    _trade,
)

RATE_MINT = __import__("app.services.solana_pda", fromlist=["b58encode"]).b58encode(bytes([31]) * 32)
RATE_POOL = __import__("app.services.solana_pda", fromlist=["b58encode"]).b58encode(bytes([32]) * 32)


def test_identical_scores_break_ties_by_reserve_then_mint() -> None:
    smaller = rank_market_observation(
        {"price_usd": "1", "reserve_usd": "600", "buys": 3, "sells": 1, "buyers": 2, "pool_created_at": "2026-12-05T00:00:00Z"},
        retrieved_at=START.isoformat(),
    )
    larger = rank_market_observation(
        {"price_usd": "1", "reserve_usd": "9000", "buys": 3, "sells": 1, "buyers": 2, "pool_created_at": "2026-12-05T00:00:00Z"},
        retrieved_at=START.isoformat(),
    )
    assert smaller["score"] == larger["score"]
    assert Decimal_reserve(larger) > Decimal_reserve(smaller)
    assert smaller["qualifies_for_rpc"] is True


def Decimal_reserve(rank: dict) -> float:
    return float(rank["tie_break"]["reserve_usd"])


class RecoveryHttp(QualificationHttp):
    def __init__(self) -> None:
        super().__init__()
        self.holder_failures = 0

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        endpoint = str(spec.get("endpoint") or "")
        if "new_pools" in endpoint:
            self.specs.append(spec)
            self.discoveries += 1
            if self.discoveries == 1:
                return {
                    "status": 200,
                    "headers": {},
                    "body": {
                        "data": [
                            _pool_row(RATE_MINT, RATE_POOL, "RATE", 1, 500000, activity=True, when=self.now),
                            _pool_row(GOOD_MINT, GOOD_POOL, "GOOD", 1, 20000, activity=True, when=self.now),
                        ],
                        "included": _included()
                        + [
                            {
                                "id": f"solana_{RATE_MINT}",
                                "type": "token",
                                "attributes": {"address": RATE_MINT, "symbol": "RATE", "name": "RATE"},
                            }
                        ],
                    },
                }
            if self.discoveries == 2:
                return {"status": 200, "headers": {}, "body": {"data": [_pool_row(BAD_MINT, BAD_POOL, "BAD", 1, 20000, activity=True, when=self.now)], "included": _included(BAD_MINT, BAD_POOL, "BAD")}}
            return {"status": 200, "headers": {}, "body": {"data": []}}
        if spec.get("rpc_method") == "getAccountInfo":
            params = spec.get("params") if isinstance(spec.get("params"), list) else []
            if params and params[0] == RATE_POOL:
                self.specs.append(spec)
                from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, encode_pumpswap_pool
                from app.services.pumpswap_sdk_reference import WSOL_MINT
                from tests.test_stage49b1_qualification import BASE_VAULT, QUOTE_VAULT, WALLET, _account, _rpc

                return _rpc(_account(PUMPSWAP_PROGRAM, encode_pumpswap_pool(base_mint=RATE_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET)))
        if spec.get("rpc_method") == "getTokenLargestAccounts":
            params = spec.get("params") if isinstance(spec.get("params"), list) else []
            target = params[0] if params else ""
            if target == RATE_MINT and self.holder_failures < 3:
                self.holder_failures += 1
                self.specs.append(spec)
                return {"status": 429, "headers": {"retry-after": "10"}, "body": {}}
        return super().__call__(spec)


def test_holder_rate_limit_releases_the_slot_and_the_next_candidate_trades(tmp_path: Path) -> None:
    database = tmp_path / "recover.db"
    ledger = tmp_path / "recover.json"
    manifest = final_stage49b_manifest()
    authorize_stage49b(AUTHORIZATION_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = RecoveryHttp()
    launch_operator_campaign(
        phrase=AUTHORIZATION_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        confirm_launch=True,
        database=database,
        ledger_path=ledger,
        now=START,
        transport=transport,
        disk_free=MIN_FREE_DISK_BYTES,
        ticks=0,
    )
    runner = ProspectiveRunner(database, GenuineCampaignProvider(transport), disk_free=MIN_FREE_DISK_BYTES)
    clock = START
    try:
        for _ in range(600):
            transport.now = clock
            runner.tick(clock)
            clock += timedelta(seconds=12)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    orders = [row["side"] for row in connection.execute("SELECT side FROM orders ORDER BY id")]
    rate = connection.execute("SELECT state, rationale, evidence_json FROM candidates WHERE mint = ?", (RATE_MINT,)).fetchone()
    evidence = json.loads(rate["evidence_json"])
    active = connection.execute("SELECT evidence_json FROM candidates").fetchall()
    budgets = {row["provider"]: dict(row) for row in connection.execute("SELECT * FROM budgets")}
    monitors = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind IN ('monitor', 'exit_check') AND dispatch_state = 'DISPATCHED'").fetchone()[0]
    discoveries = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'discover' AND status = 'COMPLETED'").fetchone()[0]
    recoveries = connection.execute("SELECT COUNT(*) FROM events WHERE kind = 'qualification_recovery'").fetchone()[0]
    holder_times = [
        datetime.fromisoformat(row["at"])
        for row in connection.execute(
            "SELECT at FROM provider_calls WHERE job_key LIKE ? ORDER BY id",
            (f"holders-{RATE_MINT}%",),
        )
    ]
    position = connection.execute("SELECT status, rpc_reserve FROM positions ORDER BY id DESC").fetchone()
    connection.close()
    holder_gaps = [(holder_times[index + 1] - holder_times[index]).total_seconds() for index in range(len(holder_times) - 1)]
    assert rate["state"] == "INSUFFICIENT_DATA"
    assert "recovery exhausted" in rate["rationale"]
    assert evidence["qualification"]["status"] == "INCOMPLETE"
    assert orders[:2] == ["BUY", "SELL"]
    assert all('"status": "ACTIVE"' not in row["evidence_json"] for row in active)
    assert budgets["solana_rpc"]["qualification_reserved"] == 0
    assert budgets["gecko"]["qualification_reserved"] <= 3
    assert budgets["gecko"]["consumed"] <= 258
    assert budgets["solana_rpc"]["consumed"] <= 29
    assert budgets["news_rss"]["consumed"] <= 4
    assert budgets["gecko"]["consumed"] + budgets["solana_rpc"]["consumed"] + budgets["news_rss"]["consumed"] <= 291
    assert monitors <= TRADE_OBSERVATION_CEILING
    assert discoveries >= 3
    assert transport.holder_failures == 3
    assert recoveries == 2
    assert holder_gaps and min(holder_gaps) >= 10
    assert position["status"] == "CLOSED"
    assert int(position["rpc_reserve"]) == 11
    assert budgets["solana_rpc"]["monitoring_reserved"] == 0
    assert budgets["gecko"]["monitoring_reserved"] == 0


def test_expiry_releases_an_abandoned_qualification(tmp_path: Path) -> None:
    from app.services.stage49a4_runner import initialize_campaign

    database = tmp_path / "expire.db"
    initialize_campaign(database, now=START, provider_mode="genuine", duration_seconds=60)
    runner = ProspectiveRunner(database, provider=object(), disk_free=MIN_FREE_DISK_BYTES)
    runner.connection.execute(
        """
        INSERT INTO candidates (
            mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
            history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
        ) VALUES (?, ?, 'RATE', 'GATHERING_EVIDENCE', 40, ?, ?, ?, '[]', ?, 'open', 'UNKNOWN', 'UNKNOWN', 'stage48-research-v1')
        """,
        (RATE_MINT, RATE_POOL, START.isoformat(), START.isoformat(), START.isoformat(), json.dumps({"qualification": {"status": "ACTIVE", "step": "holders"}})),
    )
    runner.connection.execute("UPDATE budgets SET qualification_reserved = 12 WHERE provider = 'solana_rpc'")
    runner.tick(START + timedelta(seconds=60))
    state = runner.connection.execute("SELECT state, rationale FROM candidates").fetchone()
    evidence = json.loads(runner.connection.execute("SELECT evidence_json FROM candidates").fetchone()[0])
    reserved = runner.connection.execute("SELECT qualification_reserved FROM budgets WHERE provider = 'solana_rpc'").fetchone()[0]
    runner.close()
    assert state["state"] == "INSUFFICIENT_DATA"
    assert state["rationale"] == "campaign deadline"
    assert evidence["qualification"]["status"] == "INCOMPLETE"
    assert reserved == 0


def test_stage49b2_manifest_keeps_the_ceilings_and_adds_recovery(tmp_path: Path) -> None:
    manifest = final_stage49b2_manifest()
    allocation = manifest["request_allocation"]
    assert manifest["activated"] is False
    assert manifest["budgets"] == {"gecko": 258, "solana_rpc": 29, "news_rss": 4, "social": 0, "combined": 291}
    assert allocation["gecko_total"] == 258
    assert allocation["solana_rpc_total"] == 29
    assert allocation["solana_rpc_qualification_recovery"] == 2
    assert allocation["solana_rpc_unallocated"] == 3
    assert allocation["combined"] == 291
    assert allocation["shortfall"] is None
    assert manifest["provider_proposal"]["applied"] is False
    assert manifest["solana_rpc_endpoint"] == "https://api.mainnet-beta.solana.com"
    stored = json.loads(Path("data/stage49_offline/stage49b2_operational_proposal.json").read_text(encoding="utf-8"))
    assert stored["manifest_sha256"] == manifest["manifest_sha256"]
    assert stored["activated"] is False
    selected = preflight_stage49b(campaign="stage49b2")
    assert selected["provider_requests_sent"] == 0
    assert selected["manifest_sha256"] == manifest["manifest_sha256"]
    assert preflight_stage49b()["campaign_id"] == "stage49b-prospective-paper"
    ledger = tmp_path / "stage49b2_authorization.json"
    record = authorize_stage49b(
        STAGE49B2_PHRASE,
        ledger,
        manifest["manifest_sha256"],
        deadline="2026-12-31T00:00:00+00:00",
        database=tmp_path / "not-created.db",
        now=START,
    )
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert not (tmp_path / "not-created.db").exists()
    assert not Path("data/stage49b2_offline/prospective.db").exists()


def _launch(tmp_path: Path, name: str, transport: object, *, phrase: str = AUTHORIZATION_PHRASE) -> tuple[Path, ProspectiveRunner]:
    database = tmp_path / f"{name}.db"
    ledger = tmp_path / f"{name}.json"
    manifest = final_stage49b2_manifest() if phrase == STAGE49B2_PHRASE else final_stage49b_manifest()
    authorize_stage49b(phrase, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    launch_operator_campaign(
        phrase=phrase,
        manifest_hash=manifest["manifest_sha256"],
        confirm_launch=True,
        database=database,
        ledger_path=ledger,
        now=START,
        transport=transport,
        disk_free=MIN_FREE_DISK_BYTES,
        ticks=0,
    )
    return database, ProspectiveRunner(database, GenuineCampaignProvider(transport), disk_free=MIN_FREE_DISK_BYTES)


def _run(runner: ProspectiveRunner, transport: object, ticks: int) -> None:
    clock = START
    for _ in range(ticks):
        if hasattr(transport, "now"):
            transport.now = clock
        runner.tick(clock)
        clock += timedelta(seconds=12)


class _StatusHttp:
    def __init__(self, status: int, *, retry_after: str | None = None) -> None:
        self.status = status
        self.retry_after = retry_after
        self.calls = 0

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        self.calls += 1
        headers = {} if self.retry_after is None else {"retry-after": self.retry_after}
        return {"status": self.status, "headers": headers, "body": {}}


class CooldownHttp(QualificationHttp):
    def __init__(self) -> None:
        super().__init__()
        self.holder_failures = 0

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        endpoint = str(spec.get("endpoint") or "")
        if "new_pools" in endpoint:
            self.specs.append(spec)
            self.discoveries += 1
            included = _included() + [
                {"id": f"solana_{RATE_MINT}", "type": "token", "attributes": {"address": RATE_MINT, "symbol": "RATE", "name": "RATE"}}
            ]
            if self.discoveries == 1:
                return {"status": 200, "headers": {}, "body": {"data": [_pool_row(RATE_MINT, RATE_POOL, "RATE", 1, 500000, activity=True, when=self.now)], "included": included}}
            return {"status": 200, "headers": {}, "body": {"data": []}}
        if spec.get("rpc_method") == "getAccountInfo":
            params = spec.get("params") if isinstance(spec.get("params"), list) else []
            if params and params[0] == RATE_POOL:
                self.specs.append(spec)
                from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, encode_pumpswap_pool
                from app.services.pumpswap_sdk_reference import WSOL_MINT
                from tests.test_stage49b1_qualification import BASE_VAULT, QUOTE_VAULT, WALLET, _account, _rpc

                return _rpc(_account(PUMPSWAP_PROGRAM, encode_pumpswap_pool(base_mint=RATE_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET)))
        if spec.get("rpc_method") == "getTokenLargestAccounts":
            self.holder_failures += 1
            self.specs.append(spec)
            return {"status": 429, "headers": {"retry-after": "30"}, "body": {}}
        return super().__call__(spec)


class CacheHttp(QualificationHttp):
    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        endpoint = str(spec.get("endpoint") or "")
        if "new_pools" in endpoint:
            self.specs.append(spec)
            self.discoveries += 1
            if self.discoveries == 1:
                return {"status": 200, "headers": {}, "body": {"data": [_pool_row(GOOD_MINT, GOOD_POOL, "GOOD", 1, 20000, activity=True, when=self.now)], "included": _included()}}
            return {"status": 200, "headers": {}, "body": {"data": []}}
        if endpoint.endswith("/trades"):
            self.specs.append(spec)
            return {"status": 200, "headers": {}, "body": {"data": [_trade(GOOD_MINT, 1.25, self.now, "cached-trade")]}}
        if spec.get("rpc_method") == "getBlockTime":
            self.specs.append(spec)
            return {"status": 500, "headers": {}, "body": {}}
        return super().__call__(spec)


class WeakOnlyHttp(QualificationHttp):
    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        if "new_pools" in str(spec.get("endpoint") or ""):
            self.specs.append(spec)
            self.discoveries += 1
            if self.discoveries == 1:
                return {"status": 200, "headers": {}, "body": {"data": [_pool_row(WEAK_MINT, WEAK_POOL, "WEAK", 1, None, activity=False, when=self.now)], "included": _included(WEAK_MINT, WEAK_POOL, "WEAK")}}
            return {"status": 200, "headers": {}, "body": {"data": []}}
        return super().__call__(spec)


def test_retry_after_holds_the_provider_until_the_cooldown_ends(tmp_path: Path) -> None:
    transport = CooldownHttp()
    _database, runner = _launch(tmp_path, "cooldown", transport)
    try:
        _run(runner, transport, 20)
    finally:
        runner.close()
    connection = sqlite3.connect(_database)
    connection.row_factory = sqlite3.Row
    calls = list(connection.execute("SELECT at, job_key FROM provider_calls WHERE provider = 'solana_rpc' ORDER BY id"))
    connection.close()
    holder_calls = [row for row in calls if str(row["job_key"]).startswith("holders-")]
    assert transport.holder_failures >= 2
    assert len(holder_calls) >= 2
    assert (datetime.fromisoformat(holder_calls[1]["at"]) - datetime.fromisoformat(holder_calls[0]["at"])).total_seconds() >= 30


def test_cached_trade_backs_off_and_does_not_open_a_position(tmp_path: Path) -> None:
    transport = CacheHttp()
    database, runner = _launch(tmp_path, "cache", transport)
    try:
        _run(runner, transport, 80)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    cached = connection.execute("SELECT COUNT(*) FROM events WHERE kind = 'cached_observation'").fetchone()[0]
    history = json.loads(connection.execute("SELECT history_json FROM candidates WHERE mint = ?", (GOOD_MINT,)).fetchone()[0])
    due = [datetime.fromisoformat(row["due_at"]) for row in connection.execute("SELECT due_at FROM jobs WHERE kind = 'monitor' ORDER BY due_at")]
    connection.close()
    gaps = [(due[index + 1] - due[index]).total_seconds() for index in range(len(due) - 1)]
    trade_ids = {row.get("trade_id") for row in history if row.get("trade_id")}
    assert orders == 0
    assert cached >= 1
    assert trade_ids == {"cached-trade"}
    assert max(gaps) >= 600


def test_provider_outage_creates_no_orders_or_abandoned_qualification(tmp_path: Path) -> None:
    transport = _StatusHttp(500)
    database, runner = _launch(tmp_path, "outage", transport)
    try:
        _run(runner, transport, 80)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    active = connection.execute("SELECT evidence_json FROM candidates").fetchall()
    reserved = connection.execute("SELECT qualification_reserved FROM budgets WHERE provider = 'solana_rpc'").fetchone()[0]
    failed = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'discover' AND status = 'FAILED'").fetchone()[0]
    campaign = connection.execute("SELECT state FROM campaign").fetchone()
    connection.close()
    assert orders == 0
    assert failed >= 2
    assert reserved == 0
    assert all('"status": "ACTIVE"' not in row["evidence_json"] for row in active)
    assert campaign["state"] == "RUNNING"


def test_no_eligible_candidate_does_not_reserve_qualification(tmp_path: Path) -> None:
    transport = WeakOnlyHttp()
    database, runner = _launch(tmp_path, "weak", transport)
    try:
        _run(runner, transport, 40)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    reserved = connection.execute("SELECT SUM(qualification_reserved) FROM budgets").fetchone()[0]
    row = connection.execute("SELECT state, rationale, evidence_json FROM candidates WHERE mint = ?", (WEAK_MINT,)).fetchone()
    monitors = connection.execute(
        "SELECT COUNT(*) FROM jobs WHERE kind = 'monitor' AND mint = ? AND dispatch_state = 'DISPATCHED'",
        (WEAK_MINT,),
    ).fetchone()[0]
    connection.close()
    assert orders == 0
    assert reserved == 0
    assert row["state"] == "INSUFFICIENT_DATA"
    assert row["rationale"] == "unqualified candidate has no further scheduled checks"
    assert "qualification" not in json.loads(row["evidence_json"])
    assert monitors == 1


def test_due_discovery_runs_before_an_ordinary_monitor(tmp_path: Path) -> None:
    transport = QualificationHttp()
    database, runner = _launch(tmp_path, "fair", transport)
    runner.connection.execute(
        """
        INSERT INTO jobs (job_key, kind, provider, priority, due_at, status, candidate_id, mint, pool)
        VALUES ('monitor-before-discovery', 'monitor', 'gecko', 35, ?, 'SCHEDULED', NULL, NULL, NULL)
        """,
        (START.isoformat(),),
    )
    try:
        transport.now = START
        runner.tick(START)
        discover = runner.connection.execute("SELECT status FROM jobs WHERE job_key = 'discover-0'").fetchone()
        monitor = runner.connection.execute("SELECT status FROM jobs WHERE job_key = 'monitor-before-discovery'").fetchone()
        starved = runner.connection.execute("SELECT detail FROM events WHERE kind = 'discovery_starved'").fetchone()
    finally:
        runner.close()
    assert discover["status"] == "COMPLETED"
    assert monitor["status"] == "SCHEDULED"
    assert starved is None


def test_a_late_discovery_records_delay_and_starvation(tmp_path: Path) -> None:
    transport = QualificationHttp()
    _database, runner = _launch(tmp_path, "late", transport)
    runner.connection.execute("UPDATE jobs SET due_at = ? WHERE job_key = 'discover-0'", ((START - timedelta(seconds=120)).isoformat(),))
    try:
        transport.now = START
        runner.tick(START)
        delayed = runner.connection.execute("SELECT detail FROM events WHERE kind = 'discovery_delayed'").fetchone()
        runner.connection.execute(
            """
            INSERT INTO jobs (job_key, kind, provider, priority, due_at, status)
            VALUES ('discover-late', 'discover', 'gecko', 32, ?, 'SCHEDULED')
            """,
            ((START + timedelta(seconds=600) - timedelta(seconds=700)).isoformat(),),
        )
        later = START + timedelta(seconds=600)
        transport.now = later
        runner.tick(later)
        starved = runner.connection.execute("SELECT detail FROM events WHERE kind = 'discovery_starved'").fetchone()
    finally:
        runner.close()
    assert delayed is not None and delayed["detail"].startswith("queue_age_seconds=")
    assert starved is not None and int(starved["detail"].split("=")[1]) >= 600


def test_stage49b2_phrase_initializes_its_own_campaign(tmp_path: Path) -> None:
    database, runner = _launch(tmp_path, "identity", _StatusHttp(500), phrase=STAGE49B2_PHRASE)
    try:
        campaign = runner.connection.execute("SELECT campaign_id, mode, orders_enabled, wallet_connected FROM campaign").fetchone()
    finally:
        runner.close()
    assert campaign["campaign_id"] == "stage49b2-prospective-paper"
    assert campaign["mode"] == "PAPER_ONLY"
    assert campaign["orders_enabled"] == 0
    assert campaign["wallet_connected"] == 0
