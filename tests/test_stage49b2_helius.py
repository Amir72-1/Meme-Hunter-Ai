import json
import sqlite3
from datetime import timedelta
from pathlib import Path

from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage47c_reliability import HELIUS_RPC_ORIGIN, redact_endpoint
from app.services.stage49a4_runner import (
    GenuineCampaignProvider,
    ProspectiveRunner,
    block_time_from_rpc,
    campaign_request_permitted,
    campaign_request_spec,
    campaign_rpc_post_url,
    initialize_campaign,
)
from app.services.stage49b1_qualification import rpc_configuration_capacity
from app.services.stage49b_launcher import (
    STAGE49B2H_PHRASE,
    authorize_stage49b,
    final_stage49b2_manifest,
    final_stage49b2h_manifest,
    launch_operator_campaign,
    preflight_stage49b,
)
from tests.test_stage49b1_qualification import GOOD_MINT, GOOD_POOL, START
from tests.test_stage49b2_recovery import RATE_MINT, RecoveryHttp, _run

PUBLIC_RPC_HASH = "6adb53e1d8ff6f0ea1b5aa66b8fec1f10589e6e533a8390a95a41bd136ce9ea5"


def test_rpc_configurations_keep_the_exit_reserve_and_fit_two_hours() -> None:
    existing = rpc_configuration_capacity(29)
    proposed = rpc_configuration_capacity(60)
    expanded = rpc_configuration_capacity(100)
    assert existing["complete_qualifications"] == 1
    assert existing["recovery_allowance"] == 2
    assert existing["preliminary_mint_screens"] == 3
    assert proposed["complete_qualifications"] == 3
    assert proposed["recovery_allowance"] == 6
    assert proposed["preliminary_mint_screens"] == 8
    assert expanded["complete_qualifications"] == 6
    assert expanded["recovery_allowance"] == 12
    assert expanded["preliminary_mint_screens"] == 9
    for review in (existing, proposed, expanded):
        assert review["mint_screens_are_qualifications"] is False
        assert review["exit_reserve_spent_on_new_candidates"] is False
        assert review["pre_entry_liquidity_rpc"] == 2
        assert review["protected_liquidity_refresh_rpc"] == 10
        assert review["post_entry_security_rpc"] == 3
        assert review["exit_reserve_rpc"] == 8
        assert review["estimated_helius_credits"] == "UNKNOWN"
        assert review["fits_two_hours"] is True
        assert review["provider_request_ceiling"] == 258 + review["rpc_maximum"] + 4


def test_helius_manifest_is_inactive_and_leaves_the_public_proposal_unchanged(tmp_path: Path) -> None:
    public = final_stage49b2_manifest()
    manifest = final_stage49b2h_manifest()
    stored_public = json.loads(Path("data/stage49_offline/stage49b2_operational_proposal.json").read_text(encoding="utf-8"))
    stored = json.loads(Path("data/stage49_offline/stage49b2h_operational_proposal.json").read_text(encoding="utf-8"))
    allocation = manifest["request_allocation"]
    assert public["manifest_sha256"] == PUBLIC_RPC_HASH
    assert stored_public["manifest_sha256"] == PUBLIC_RPC_HASH
    assert stored_public["activated"] is False
    assert stored["manifest_sha256"] == manifest["manifest_sha256"]
    assert manifest["activated"] is False
    assert manifest["increase_authorized"] is False
    assert manifest["provider_requests_sent"] == 0
    assert manifest["mode"] == "PAPER_ONLY"
    assert manifest["orders_enabled"] is False
    assert manifest["wallet_connected"] is False
    assert manifest["budgets"] == {"gecko": 258, "solana_rpc": 60, "news_rss": 4, "social": 0, "combined": 322}
    assert manifest["solana_rpc_endpoint"] == HELIUS_RPC_ORIGIN
    assert "api-key" not in json.dumps(manifest)
    assert manifest["helius_contract"]["estimated_credit_consumption"] == "UNKNOWN"
    assert manifest["helius_contract"]["documented_credits_per_call"] == {
        "getAccountInfo": 1,
        "getTokenLargestAccounts": 1,
    }
    assert allocation["solana_rpc_qualification"] == 33
    assert allocation["solana_rpc_qualification_recovery"] == 6
    assert allocation["solana_rpc_mint_screens"] == 8
    assert allocation["solana_rpc_pre_entry_liquidity"] == 2
    assert allocation["solana_rpc_exit_liquidity"] == 8
    assert allocation["solana_rpc_post_entry"] == 3
    assert allocation["solana_rpc_unallocated"] == 0
    assert allocation["solana_rpc_total"] == 60
    assert allocation["gecko_total"] == 258
    assert allocation["news"] == 4
    assert allocation["combined"] == 322
    assert (
        allocation["solana_rpc_qualification"]
        + allocation["solana_rpc_qualification_recovery"]
        + allocation["solana_rpc_mint_screens"]
        + allocation["solana_rpc_pre_entry_liquidity"]
        + allocation["solana_rpc_exit_liquidity"]
        + allocation["solana_rpc_post_entry"]
        + allocation["solana_rpc_unallocated"]
        == 60
    )
    selected = preflight_stage49b(campaign="stage49b2h")
    assert selected["provider_requests_sent"] == 0
    assert selected["manifest_sha256"] == manifest["manifest_sha256"]
    assert preflight_stage49b()["campaign_id"] == "stage49b-prospective-paper"
    record = authorize_stage49b(
        STAGE49B2H_PHRASE,
        tmp_path / "ledger.json",
        manifest["manifest_sha256"],
        deadline="2026-12-31T00:00:00+00:00",
        database=tmp_path / "not-created.db",
        now=START,
    )
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert not (tmp_path / "not-created.db").exists()
    completed = Path("data/stage49b2h_offline/prospective.db")
    if completed.is_file():
        historical = sqlite3.connect(f"{completed.resolve().as_uri()}?mode=ro", uri=True)
        historical.row_factory = sqlite3.Row
        stored = historical.execute("SELECT state, stop_reason FROM campaign").fetchone()
        historical.close()
        assert stored["state"] == "EXPIRED"
        assert stored["stop_reason"] == "deadline"
    ledger_path = Path("data/stage49_offline/stage49b2h_authorization.json")
    if ledger_path.is_file():
        historical_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        assert historical_ledger.get("state") == "PAPER_LAUNCHED"
        assert historical_ledger.get("activated") is False


def test_helius_origin_is_permitted_without_a_key_in_the_spec(monkeypatch) -> None:
    monkeypatch.setenv("HELIUS_API_KEY", "unit-test-helius-key")
    spec = campaign_request_spec(
        {
            "kind": "security",
            "mint": GOOD_MINT,
            "pool": GOOD_POOL,
            "rpc_endpoint": HELIUS_RPC_ORIGIN,
        }
    )
    assert spec is not None
    assert spec["endpoint"] == HELIUS_RPC_ORIGIN
    assert spec["rpc_method"] == "getAccountInfo"
    assert campaign_request_permitted(spec) is True
    url = campaign_rpc_post_url(spec)
    assert "unit-test-helius-key" in url
    assert "unit-test-helius-key" not in redact_endpoint(url)
    assert campaign_request_permitted({**spec, "endpoint": url}) is False
    for method, kind, extra in (
        ("getTokenLargestAccounts", "holders", {}),
        ("getMultipleAccounts", "vaults", {"addresses": [GOOD_MINT, GOOD_POOL]}),
        ("getBlockTime", "liquidity_time", {"slot": 10}),
        ("getRecentPrioritizationFees", "priority", {}),
        ("getMinimumBalanceForRentExemption", "rent", {}),
    ):
        built = campaign_request_spec({"kind": kind, "mint": GOOD_MINT, "pool": GOOD_POOL, "rpc_endpoint": HELIUS_RPC_ORIGIN, **extra})
        assert built is not None
        assert built["rpc_method"] == method
        assert built["endpoint"] == HELIUS_RPC_ORIGIN
        assert campaign_request_permitted(built) is True
    forbidden = {**spec, "rpc_method": "sendTransaction"}
    assert campaign_request_permitted(forbidden) is False
    assert block_time_from_rpc({"jsonrpc": "2.0", "result": None}) is None
    assert block_time_from_rpc({"jsonrpc": "2.0", "result": 1_700_000_000}) is not None


def test_stored_helius_samples_match_the_campaign_result_shape() -> None:
    account = json.loads(
        Path("data/stage47d_offline/evidence/security-4K2Mx5mxQzuyiL3LHVb8iBTtH3FeYhUAf3ovQ6QxUTrM-getAccountInfo.json").read_text(
            encoding="utf-8"
        )
    )
    holders = json.loads(
        Path(
            "data/stage47d_offline/evidence/security-4K2Mx5mxQzuyiL3LHVb8iBTtH3FeYhUAf3ovQ6QxUTrM-getTokenLargestAccounts.json"
        ).read_text(encoding="utf-8")
    )
    assert account["url"] == "https://mainnet.helius-rpc.com/"
    assert account["request"]["method"] == "getAccountInfo"
    assert isinstance(account["body"]["result"]["context"]["slot"], int)
    assert "value" in account["body"]["result"]
    assert holders["request"]["method"] == "getTokenLargestAccounts"
    assert isinstance(holders["body"]["result"]["value"], list)
    assert "api-key=" not in json.dumps(account)
    assert "api-key=" not in json.dumps(holders)


class _HeliusRecovery(RecoveryHttp):
    def __call__(self, spec: dict) -> dict:
        if spec.get("provider") == "solana_rpc":
            assert spec.get("endpoint") == HELIUS_RPC_ORIGIN
            assert "api-key" not in str(spec.get("endpoint"))
        return super().__call__(spec)


def _helius_launch(tmp_path: Path, name: str, transport: object) -> tuple[Path, ProspectiveRunner]:
    database = tmp_path / f"{name}.db"
    ledger = tmp_path / f"{name}.json"
    manifest = final_stage49b2h_manifest()
    authorize_stage49b(
        STAGE49B2H_PHRASE,
        ledger,
        manifest["manifest_sha256"],
        deadline="2026-12-31T00:00:00+00:00",
        database=database,
        now=START,
    )
    launch_operator_campaign(
        phrase=STAGE49B2H_PHRASE,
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


def test_helius_recovery_releases_the_failed_qualification_and_continues(tmp_path: Path) -> None:
    transport = _HeliusRecovery()
    database, runner = _helius_launch(tmp_path, "recover", transport)
    try:
        _run(runner, transport, 40)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    endpoint = connection.execute("SELECT solana_rpc_endpoint FROM campaign").fetchone()[0]
    rate = connection.execute("SELECT state, rationale, evidence_json FROM candidates WHERE mint = ?", (RATE_MINT,)).fetchone()
    good = connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (GOOD_MINT,)).fetchone()
    reserved = connection.execute("SELECT qualification_reserved FROM budgets WHERE provider = 'solana_rpc'").fetchone()[0]
    scheduled = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'discover' AND status = 'SCHEDULED'").fetchone()[0]
    connection.close()
    evidence = json.loads(rate["evidence_json"])
    good_evidence = json.loads(good["evidence_json"])
    assert endpoint == HELIUS_RPC_ORIGIN
    assert rate["state"] == "INSUFFICIENT_DATA"
    assert "recovery exhausted" in rate["rationale"]
    assert evidence["qualification"]["status"] == "INCOMPLETE"
    assert transport.holder_failures == 3
    assert good_evidence.get("qualification")
    assert reserved in {0, 3, 16}
    assert scheduled >= 1


class _MalformedHttp(_HeliusRecovery):
    def __call__(self, spec: dict) -> dict:
        if spec.get("provider") == "solana_rpc":
            assert spec.get("endpoint") == HELIUS_RPC_ORIGIN
        if spec.get("rpc_method") == "getAccountInfo":
            params = spec.get("params") if isinstance(spec.get("params"), list) else []
            if params and params[0] == RATE_MINT:
                return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "result": {"context": {"slot": 1}, "value": None}}}
        return super().__call__(spec)


def test_malformed_helius_account_stops_the_qualification(tmp_path: Path) -> None:
    transport = _MalformedHttp()
    database, runner = _helius_launch(tmp_path, "malformed", transport)
    try:
        _run(runner, transport, 20)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    rate = connection.execute("SELECT rationale, evidence_json FROM candidates WHERE mint = ?", (RATE_MINT,)).fetchone()
    connection.close()
    evidence = json.loads(rate["evidence_json"])
    assert evidence["qualification"]["status"] == "INCOMPLETE"
    assert rate["rationale"] == "ACCOUNT_NOT_FOUND"


class _RpcDown(_HeliusRecovery):
    def __init__(self, status: int) -> None:
        super().__init__()
        self.status = status
        self.rpc = 0

    def __call__(self, spec: dict) -> dict:
        if spec.get("provider") == "solana_rpc":
            assert spec.get("endpoint") == HELIUS_RPC_ORIGIN
            self.rpc += 1
            return {"status": self.status, "headers": {}, "body": {"error": "TIMEOUT" if self.status == 0 else "unavailable"}}
        return super().__call__(spec)


def test_helius_timeout_and_outage_release_the_qualification(tmp_path: Path) -> None:
    for name, status in (("timeout", 0), ("outage", 500)):
        transport = _RpcDown(status)
        database, runner = _helius_launch(tmp_path, name, transport)
        try:
            _run(runner, transport, 40)
        finally:
            runner.close()
        connection = sqlite3.connect(database)
        connection.row_factory = sqlite3.Row
        reserved = connection.execute("SELECT qualification_reserved FROM budgets WHERE provider = 'solana_rpc'").fetchone()[0]
        active = connection.execute("SELECT evidence_json FROM candidates").fetchall()
        orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        endpoint = connection.execute("SELECT solana_rpc_endpoint FROM campaign").fetchone()[0]
        connection.close()
        assert endpoint == HELIUS_RPC_ORIGIN
        assert transport.rpc >= 3
        assert reserved == 0
        assert orders == 0
        assert all('"status": "ACTIVE"' not in row["evidence_json"] for row in active)


def test_complete_helius_outage_keeps_discovery_scheduled(tmp_path: Path) -> None:
    class _Down:
        def __call__(self, spec: dict) -> dict:
            assert campaign_request_permitted(spec)
            if spec.get("provider") == "solana_rpc":
                assert spec.get("endpoint") == HELIUS_RPC_ORIGIN
            return {"status": 500, "headers": {}, "body": {}}

    transport = _Down()
    database, runner = _helius_launch(tmp_path, "down", transport)
    try:
        _run(runner, transport, 80)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    reserved = connection.execute("SELECT qualification_reserved FROM budgets WHERE provider = 'solana_rpc'").fetchone()[0]
    failed = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'discover' AND status = 'FAILED'").fetchone()[0]
    scheduled = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'discover' AND status = 'SCHEDULED'").fetchone()[0]
    orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    connection.close()
    assert reserved == 0
    assert orders == 0
    assert failed >= 2
    assert scheduled >= 1


def test_cached_backoff_is_shorter_for_an_exceptional_candidate(tmp_path: Path) -> None:
    database = tmp_path / "backoff.db"
    initialize_campaign(database, now=START, provider_mode="mock", budgets={"gecko": 258, "solana_rpc": 60, "news_rss": 4})
    runner = ProspectiveRunner(database, provider=None, disk_free=MIN_FREE_DISK_BYTES)

    def delays(reserve: str, qualifies: bool) -> list[int]:
        evidence = {"rank": {"qualifies_for_rpc": qualifies, "tie_break": {"reserve_usd": reserve}}}
        runner.connection.execute("DELETE FROM candidates")
        runner.connection.execute(
            """
            INSERT INTO candidates (
                mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
                history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
            ) VALUES (?, ?, 'X', 'GATHERING_EVIDENCE', 40, ?, ?, ?, '[]', ?, 'waiting', 'UNKNOWN', 'UNKNOWN', 'stage48-research-v1')
            """,
            (GOOD_MINT, GOOD_POOL, START.isoformat(), START.isoformat(), START.isoformat(), json.dumps(evidence)),
        )
        row = runner.connection.execute("SELECT * FROM candidates").fetchone()
        return [runner._monitor_delay(row, evidence, START, repeated=repeated) for repeated in (False, True, True, True, True)]

    try:
        ordinary = delays("600", True)
        exceptional = delays("9000", True)
        unqualified = delays("100", False)
        runner.connection.execute(
            """
            INSERT INTO positions (
                mint, pool, quantity, entry_price, cost_basis, peak_price, opened_at, status
            ) VALUES (?, ?, '1', '1', '1', '1', ?, 'OPEN')
            """,
            (GOOD_MINT, GOOD_POOL, START.isoformat()),
        )
        row = runner.connection.execute("SELECT * FROM candidates").fetchone()
        protective = runner._monitor_delay(row, {"rank": {"qualifies_for_rpc": True, "tie_break": {"reserve_usd": "9000"}}}, START, repeated=True)
    finally:
        runner.close()
    assert ordinary == [300, 600, 1200, 1800, 1800]
    assert exceptional == [300, 600, 600, 600, 600]
    assert unqualified == [300, 600, 1200, 1800, 1800]
    assert protective == 60


def test_three_helius_packages_fit_and_the_fourth_does_not_spend_the_exit_reserve(tmp_path: Path) -> None:
    from app.services.solana_pda import b58encode

    database = tmp_path / "packages.db"
    initialize_campaign(
        database,
        now=START,
        provider_mode="genuine",
        budgets={"gecko": 258, "solana_rpc": 60, "news_rss": 4},
        solana_rpc_endpoint=HELIUS_RPC_ORIGIN,
    )
    runner = ProspectiveRunner(database, provider=None, disk_free=MIN_FREE_DISK_BYTES)
    try:
        for index in range(4):
            evidence = {
                "rank": {
                    "score": 45,
                    "qualifies_for_rpc": True,
                    "tie_break": {
                        "reserve_usd": str(10000 - index),
                        "net_buys": 2,
                        "buyers": 2,
                        "pool_created_at": "2026-12-06T00:00:00+00:00",
                    },
                }
            }
            runner.connection.execute(
                """
                INSERT INTO candidates (
                    mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
                    history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
                ) VALUES (?, ?, ?, 'GATHERING_EVIDENCE', 45, ?, ?, ?, '[]', ?, 'ranked', 'UNKNOWN', 'UNKNOWN', 'stage48-research-v1')
                """,
                (
                    b58encode(bytes([40 + index]) * 32),
                    b58encode(bytes([80 + index]) * 32),
                    f"T{index}",
                    START.isoformat(),
                    START.isoformat(),
                    START.isoformat(),
                    json.dumps(evidence),
                ),
            )
        for _ in range(3):
            runner._rank_and_qualify(START)
            pending = runner.connection.execute(
                "SELECT * FROM jobs WHERE kind = 'pool_route' AND status = 'SCHEDULED'"
            ).fetchone()
            assert pending is not None
            evidence = json.loads(
                runner.connection.execute(
                    "SELECT evidence_json FROM candidates WHERE id = ?",
                    (pending["candidate_id"],),
                ).fetchone()[0]
            )
            evidence["pool_route"] = {"supported": True, "protocol": "pumpswap", "decoder": "inspect_pumpswap_pool_layout"}
            evidence["pool_supported"] = True
            runner.connection.execute(
                "UPDATE candidates SET evidence_json = ? WHERE id = ?",
                (json.dumps(evidence), pending["candidate_id"]),
            )
            runner.connection.execute(
                "UPDATE jobs SET status = 'COMPLETED' WHERE job_key = ?",
                (pending["job_key"],),
            )
            runner._rank_and_qualify(START)
            active = [
                row
                for row in runner.connection.execute("SELECT evidence_json FROM candidates")
                if json.loads(row["evidence_json"]).get("qualification", {}).get("status") == "ACTIVE"
            ]
            assert len(active) == 1
            runner.connection.execute(
                "UPDATE budgets SET consumed = consumed + 11 WHERE provider = 'solana_rpc'"
            )
            for row in runner.connection.execute("SELECT id, evidence_json FROM candidates"):
                evidence = json.loads(row["evidence_json"])
                qualification = evidence.get("qualification")
                if isinstance(qualification, dict) and qualification.get("status") == "ACTIVE":
                    qualification["status"] = "COMPLETE"
                    evidence["qualification"] = qualification
                    runner.connection.execute(
                        "UPDATE candidates SET evidence_json = ? WHERE id = ?",
                        (json.dumps(evidence), row["id"]),
                    )
            runner._release_unused_recovery()
        runner._rank_and_qualify(START)
        statuses = []
        screened = 0
        for row in runner.connection.execute("SELECT evidence_json FROM candidates"):
            evidence = json.loads(row["evidence_json"])
            qualification = evidence.get("qualification") if isinstance(evidence.get("qualification"), dict) else {}
            if qualification.get("status"):
                statuses.append(qualification["status"])
            if evidence.get("mint_screen") == "SCHEDULED":
                screened += 1
        reserved = runner.connection.execute(
            "SELECT qualification_reserved, consumed, maximum FROM budgets WHERE provider = 'solana_rpc'"
        ).fetchone()
        screens = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'mint_screen'").fetchone()[0]
        deferred = [
            row["detail"]
            for row in runner.connection.execute("SELECT detail FROM events WHERE kind = 'qualification_deferred'")
        ]
    finally:
        runner.close()
    assert statuses == ["COMPLETE", "COMPLETE", "COMPLETE"]
    assert deferred == ["three qualification packages are already reserved"]
    assert screened == 0
    assert screens == 0
    assert reserved["consumed"] == 33
    assert reserved["qualification_reserved"] == 3
    assert reserved["maximum"] - reserved["consumed"] - reserved["qualification_reserved"] == 24
    assert 24 - 10 == 14
    assert 14 < 16


def test_unavailable_block_time_is_not_replaced_on_the_helius_spec() -> None:
    spec = campaign_request_spec({"kind": "liquidity_time", "slot": 15, "rpc_endpoint": HELIUS_RPC_ORIGIN, "mint": GOOD_MINT, "pool": GOOD_POOL})
    assert spec is not None
    assert spec["endpoint"] == HELIUS_RPC_ORIGIN
    assert spec["params"] == [15]
    assert block_time_from_rpc({"jsonrpc": "2.0", "error": {"code": -32004, "message": "Block not available"}}) is None
    assert block_time_from_rpc({"jsonrpc": "2.0", "result": {"context": {"slot": 15}}}) is None
