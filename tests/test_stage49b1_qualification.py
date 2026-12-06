import base64
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services.pumpswap_feeconfig_layout import PUMP_FEE_PROGRAM_ID, encode_fee_config, pump_amm_fee_config_pda
from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, encode_pumpswap_pool
from app.services.pumpswap_sdk_reference import SdkFeeTier, SdkFees, WSOL_MINT
from app.services.solana_pda import b58decode, b58encode
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49a4_runner import SOLANA_RPC, GenuineCampaignProvider, ProspectiveRunner, campaign_request_permitted
from app.services.stage49b1_qualification import extension_block, freshness_decision, rank_market_observation
from app.services.stage49b1_reliability import TOKEN_2022_PROGRAM, TOKEN_PROGRAM, decode_base64_mint
from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    authorize_stage49b,
    final_stage49b_manifest,
    launch_operator_campaign,
    run_campaign_ticks,
)

START = datetime(2026, 12, 5, tzinfo=timezone.utc)
GOOD_MINT = b58encode(bytes([11]) * 32)
GOOD_POOL = b58encode(bytes([12]) * 32)
WEAK_MINT = b58encode(bytes([13]) * 32)
WEAK_POOL = b58encode(bytes([14]) * 32)
BAD_MINT = b58encode(bytes([15]) * 32)
BAD_POOL = b58encode(bytes([16]) * 32)
HOLDER = b58encode(bytes([17]) * 32)
WALLET = b58encode(bytes([18]) * 32)
BASE_VAULT = b58encode(bytes([19]) * 32)
QUOTE_VAULT = b58encode(bytes([21]) * 32)
ADMIN = b58encode(bytes([3]) * 32)


def test_missing_market_data_does_not_raise_rank_and_missing_time_is_not_executable() -> None:
    rich = rank_market_observation(
        {"price_usd": "1", "reserve_usd": "20000", "buys": 8, "sells": 3, "buyers": 6, "provider_observed_at": START.isoformat()},
        retrieved_at=START.isoformat(),
    )
    thin = rank_market_observation({"price_usd": "1"}, retrieved_at=START.isoformat())
    assert rich["qualifies_for_rpc"] is True
    assert thin["qualifies_for_rpc"] is False
    assert thin["score"] < rich["score"]
    assert "liquidity" in thin["missing_not_scored"]
    missing = freshness_decision(None, START.isoformat())
    assert missing["executable"] is False
    assert missing["reason"] == "PROVIDER_OBSERVATION_TIME_MISSING"
    present = decode_base64_mint(_mint(present=True, owner=TOKEN_2022_PROGRAM), TOKEN_2022_PROGRAM)
    assert present["extension_verification_complete"] is False
    assert extension_block(present) == "TOKEN2022_EXTENSION_SEMANTICS_NOT_VERIFIED"


def test_realistic_responses_qualify_enter_and_exit_while_a_weak_candidate_waits(tmp_path: Path) -> None:
    database = tmp_path / "qualify.db"
    ledger = tmp_path / "qualify.json"
    manifest = final_stage49b_manifest()
    authorize_stage49b(AUTHORIZATION_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = QualificationHttp()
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
    clock = START
    runner = ProspectiveRunner(database, GenuineCampaignProvider(transport), disk_free=MIN_FREE_DISK_BYTES)
    try:
        for _ in range(600):
            transport.now = clock
            runner.tick(clock)
            clock += timedelta(seconds=12)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    orders = list(connection.execute("SELECT side FROM orders ORDER BY id"))
    good = connection.execute("SELECT state, evidence_json, history_json FROM candidates WHERE mint = ?", (GOOD_MINT,)).fetchone()
    weak = connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (WEAK_MINT,)).fetchone()
    bad = connection.execute("SELECT state, rationale FROM candidates WHERE mint = ?", (BAD_MINT,)).fetchone()
    budgets = {row["provider"]: dict(row) for row in connection.execute("SELECT * FROM budgets")}
    calls = list(connection.execute("SELECT provider, job_key, status FROM provider_calls ORDER BY id"))
    raw = connection.execute("SELECT COUNT(*) FROM raw_responses WHERE http_status = 200").fetchone()[0]
    position = connection.execute("SELECT status, rpc_reserve FROM positions").fetchone()
    connection.close()
    assert [row["side"] for row in orders] == ["BUY", "SELL", "SELL"]
    history = json.loads(good["history_json"])
    assert history[0]["provider_observed_at"] is None
    trade_ids = [row.get("trade_id") for row in history if row.get("trade_id")]
    assert trade_ids
    assert len(trade_ids) == len(set(trade_ids))
    for row in history:
        if row.get("trade_id"):
            assert row["price_usd"]
            assert row["provider_observed_at"]
            assert row["executable_quote"] is False
    assert any(str(spec.get("endpoint") or "").endswith("/trades") for spec in transport.specs)
    assert good["state"] == "POSITION_CLOSED"
    weak_evidence = json.loads(weak["evidence_json"])
    assert weak_evidence["rank"]["qualifies_for_rpc"] is False
    assert "qualification" not in weak_evidence
    assert bad["state"] == "REJECTED"
    assert bad["rationale"] == "MINT_AUTHORITY_PRESENT"
    assert budgets["gecko"]["consumed"] == 27
    assert budgets["solana_rpc"]["consumed"] == 23
    assert budgets["news_rss"]["consumed"] == 4
    assert sum(int(row["consumed"]) for row in budgets.values()) == 54
    assert sum(1 for spec in transport.specs if str(spec.get("endpoint") or "").endswith("/trades")) >= 1
    assert budgets["solana_rpc"]["qualification_reserved"] == 0
    assert position["status"] == "CLOSED"
    assert position["rpc_reserve"] == 11
    assert raw >= 12
    assert len(calls) == budgets["gecko"]["consumed"] + budgets["solana_rpc"]["consumed"] + budgets["news_rss"]["consumed"]
    methods = [spec.get("rpc_method") for spec in transport.specs if spec.get("provider") == "solana_rpc"]
    assert methods.count("getMultipleAccounts") >= 4
    assert methods.count("getBlockTime") == 5
    assert "getAccountInfo" in methods
    assert "getTokenLargestAccounts" in methods
    assert "getRecentPrioritizationFees" in methods
    assert "getMinimumBalanceForRentExemption" in methods


class QualificationHttp:
    def __init__(self) -> None:
        self.now = START
        self.specs: list[dict] = []
        self.discoveries = 0
        self.monitors = 0

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        assert spec.get("endpoint") != "https://api.mainnet.solana.com"
        assert spec.get("rpc_method") not in {"sendTransaction", "simulateTransaction", "signTransaction"}
        self.specs.append(spec)
        if spec.get("provider") == "news_rss":
            return {"status": 200, "headers": {}, "body": {"text": "<rss><channel></channel></rss>"}}
        endpoint = str(spec.get("endpoint") or "")
        if "token_price" in endpoint:
            return {"status": 200, "headers": {}, "body": {"data": {"attributes": {"token_prices": {WSOL_MINT: "100"}}}}}
        if "new_pools" in endpoint:
            self.discoveries += 1
            if self.discoveries == 1:
                return {"status": 200, "headers": {}, "body": {"data": [_pool_row(WEAK_MINT, WEAK_POOL, "WEAK", 1, None, activity=False, when=self.now), _pool_row(GOOD_MINT, GOOD_POOL, "GOOD", 1, 20000, activity=True, when=self.now)], "included": _included()}}
            if self.discoveries == 2:
                return {"status": 200, "headers": {}, "body": {"data": [_pool_row(BAD_MINT, BAD_POOL, "BAD", 1, 20000, activity=True, when=self.now)], "included": _included(BAD_MINT, BAD_POOL, "BAD")}}
            return {"status": 200, "headers": {}, "body": {"data": []}}
        if endpoint.endswith("/trades"):
            pool = endpoint.split("/pools/")[1].removesuffix("/trades")
            if pool != GOOD_POOL:
                return {"status": 200, "headers": {}, "body": {"data": []}}
            self.monitors += 1
            elapsed = (self.now - START).total_seconds()
            price = 1.25 if elapsed < 780 else 2.0 if elapsed < 960 else 1.5
            trade_id = f"good-trade-{self.monitors}"
            return {"status": 200, "headers": {}, "body": {"data": [_trade(GOOD_MINT, price, self.now, trade_id)]}}
        method = spec.get("rpc_method")
        params = spec.get("params") if isinstance(spec.get("params"), list) else []
        if method == "getAccountInfo":
            target = params[0] if params else ""
            if target == BAD_MINT:
                return _rpc(_account(TOKEN_PROGRAM, _mint(present=True)))
            if target == GOOD_POOL:
                return _rpc(_account(PUMPSWAP_PROGRAM, encode_pumpswap_pool(base_mint=GOOD_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET)))
            if target == BAD_POOL:
                return _rpc(_account(PUMPSWAP_PROGRAM, encode_pumpswap_pool(base_mint=BAD_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET)))
            return _rpc(_account(TOKEN_PROGRAM, _mint()))
        if method == "getTokenLargestAccounts":
            return _rpc_value([{"address": HOLDER, "amount": "20000", "decimals": 6}])
        if method == "getMultipleAccounts":
            addresses = params[0] if params else []
            if HOLDER in addresses:
                return _rpc_value([_parsed_holder()])
            if WALLET in addresses:
                return _rpc_value([{"executable": False, "owner": "11111111111111111111111111111111", "lamports": 1, "data": ["", "base64"]}])
            if BASE_VAULT in addresses:
                return _rpc_value([
                    _account(TOKEN_PROGRAM, _token_account(GOOD_MINT, GOOD_POOL, 1)),
                    _account(TOKEN_PROGRAM, _token_account(WSOL_MINT, GOOD_POOL, 200_000_000_000)),
                ])
            fee = _account(PUMP_FEE_PROGRAM_ID, _fee_bytes())
            return _rpc_value([fee, fee])
        if method == "getBlockTime":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": int(self.now.timestamp()) - 5}}
        if method == "getRecentPrioritizationFees":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 1}, "value": [{"slot": 1, "prioritizationFee": 0}, {"slot": 2, "prioritizationFee": 0}]}}}
        if method == "getMinimumBalanceForRentExemption":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": 1488440}}
        assert spec.get("endpoint") == SOLANA_RPC or spec.get("provider") == "gecko"
        return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "unsupported"}}}


class ProtectiveHttp(QualificationHttp):
    def __call__(self, spec: dict) -> dict:
        response = super().__call__(spec)
        endpoint = str(spec.get("endpoint") or "")
        if endpoint.endswith("/trades") and (self.now - START).total_seconds() >= 700:
            body = response.get("body")
            data = body.get("data") if isinstance(body, dict) else None
            if data:
                data[0]["attributes"]["price_to_in_usd"] = "0.9"
        return response


def _trade(mint: str, price: float, when: datetime, trade_id: str) -> dict:
    return {
        "id": trade_id,
        "type": "trade",
        "attributes": {
            "block_number": 1,
            "block_timestamp": when.isoformat(),
            "tx_hash": "sig",
            "kind": "buy",
            "from_token_address": WSOL_MINT,
            "to_token_address": mint,
            "price_from_in_usd": "100",
            "price_to_in_usd": str(price),
            "is_anomalous": False,
        },
    }


def _pool_row(mint: str, pool: str, symbol: str, price: float, reserve: float | None, *, activity: bool, when: datetime) -> dict:
    del when
    attributes = {"address": pool, "base_token_price_usd": price, "pool_created_at": "2026-12-05T00:00:00Z"}
    if reserve is not None:
        attributes["reserve_in_usd"] = reserve
    if activity:
        attributes["transactions"] = {"m5": {"buys": 8, "sells": 3, "buyers": 6, "sellers": 2}}
    return {
        "id": f"solana_{pool}",
        "type": "pool",
        "attributes": attributes,
        "relationships": {
            "base_token": {"data": {"id": f"solana_{mint}", "type": "token"}},
            "quote_token": {"data": {"id": f"solana_{WSOL_MINT}", "type": "token"}},
            "dex": {"data": {"id": "dex", "type": "dex"}},
        },
    }


def _included(mint: str = GOOD_MINT, pool: str = GOOD_POOL, symbol: str = "GOOD") -> list[dict]:
    return [
        {"id": f"solana_{mint}", "type": "token", "attributes": {"address": mint, "symbol": symbol, "name": symbol}},
        {"id": f"solana_{WEAK_MINT}", "type": "token", "attributes": {"address": WEAK_MINT, "symbol": "WEAK", "name": "WEAK"}},
        {"id": f"solana_{WSOL_MINT}", "type": "token", "attributes": {"address": WSOL_MINT, "symbol": "SOL"}},
        {"id": "dex", "type": "dex", "attributes": {"name": "PumpSwap"}},
    ]


def _mint(*, present: bool = False, owner: str = TOKEN_PROGRAM) -> bytes:
    raw = bytearray(82)
    raw[0:4] = (1 if present else 0).to_bytes(4, "little")
    if present:
        raw[4:36] = bytes([4]) * 32
    raw[36:44] = (1_000_000).to_bytes(8, "little")
    raw[44] = 6
    raw[45] = 1
    if owner == TOKEN_2022_PROGRAM:
        raw.extend((1).to_bytes(2, "little"))
        raw.extend((1).to_bytes(2, "little"))
        raw.extend(b"\x01")
    return bytes(raw)


def _token_account(mint: str, owner: str, amount: int) -> bytes:
    raw = bytearray(165)
    raw[0:32] = b58decode(mint)
    raw[32:64] = b58decode(owner)
    raw[64:72] = int(amount).to_bytes(8, "little")
    return bytes(raw)


def _fee_bytes() -> bytes:
    return encode_fee_config(admin=ADMIN, flat_fees=SdkFees(25, 5, 0), fee_tiers=[SdkFeeTier(0, SdkFees(25, 5, 0))])


def _account(owner: str, data: bytes) -> dict:
    return {"owner": owner, "executable": False, "lamports": 1, "data": [base64.b64encode(data).decode("ascii"), "base64"]}


def _parsed_holder() -> dict:
    return {
        "owner": TOKEN_PROGRAM,
        "executable": False,
        "lamports": 1,
        "data": {"program": "spl-token", "parsed": {"type": "account", "info": {"mint": GOOD_MINT, "owner": WALLET, "tokenAmount": {"amount": "20000", "decimals": 6}}}},
    }


def _rpc(value: dict) -> dict:
    return _rpc_value(value)


def _rpc_value(value) -> dict:
    return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 9}, "value": value}}}


def test_missing_liquidity_time_is_not_verified_and_a_trade_time_cannot_replace_it() -> None:
    from app.services.stage49_paper import classify_liquidity
    from app.services.stage49b1_qualification import block_time_from_rpc, liquidity_timestamps_compatible

    assert classify_liquidity(_verified_flags(timestamps_compatible=None))["classification"] == "UNKNOWN_LIQUIDITY_FRESHNESS"
    assert block_time_from_rpc({"result": int(START.timestamp())}) == START.isoformat()
    assert block_time_from_rpc({"result": None}) is None
    evidence = {
        "vault_slot": 9,
        "liquidity_time_slot": 9,
        "liquidity_block_time": None,
        "provider_observed_at": START.isoformat(),
        "sol_usd_retrieved_at": START.isoformat(),
    }
    assert liquidity_timestamps_compatible(evidence, START.isoformat()) is None
    evidence["liquidity_block_time"] = (START - timedelta(seconds=61)).isoformat()
    assert liquidity_timestamps_compatible(evidence, START.isoformat()) is False
    evidence["liquidity_block_time"] = START.isoformat()
    assert liquidity_timestamps_compatible(evidence, START.isoformat()) is True


def _verified_flags(**overrides):
    snapshot = {
        "pool_identity_verified": True,
        "base_mint_verified": True,
        "quote_mint_verified": True,
        "vault_addresses_verified": True,
        "decimals_verified": True,
        "layout_applicable": True,
        "timestamps_compatible": None,
        "reserve_valuation_supported": True,
        "provider_reserve_usd": "20000",
        "vault_reserve_usd": "20000",
    }
    snapshot.update(overrides)
    return snapshot


def test_stored_stage37_and_stage38_trades_match_the_campaign_parser() -> None:
    from app.services.stage49b1_qualification import campaign_trade_from_body

    for name in ("data/stage37_offline/request_ledger.json", "data/stage38_offline/request_ledger.json"):
        ledger = json.loads(Path(name).read_text(encoding="utf-8"))
        payload = ledger["payload"]
        item = payload["data"][0]
        attributes = item["attributes"]
        for key in ("block_timestamp", "tx_hash", "price_from_in_usd", "price_to_in_usd", "from_token_address", "to_token_address"):
            assert key in attributes
        assert item["type"] == "trade"
        mint = attributes["to_token_address"] if attributes["kind"] == "buy" else attributes["from_token_address"]
        quote = attributes["from_token_address"] if attributes["kind"] == "buy" else attributes["to_token_address"]
        if quote != WSOL_MINT:
            parsed = campaign_trade_from_body(payload, pool="pool", mint=mint, retrieved_at=attributes["block_timestamp"])
            assert parsed["reason"] == "WRONG_QUOTE"
            continue
        parsed = campaign_trade_from_body(payload, pool="pool", mint=mint, retrieved_at=attributes["block_timestamp"])
        assert parsed["accepted"] is True
        assert parsed["trade_id"] == item["id"]
        assert parsed["provider_observed_at"]
        assert parsed["liquidity_from_trade"] is False
        assert parsed["executable_fill"] is False
    stale = campaign_trade_from_body(
        {"data": [_trade(GOOD_MINT, 1, START, "stale-trade")]},
        pool=GOOD_POOL,
        mint=GOOD_MINT,
        retrieved_at=(START + timedelta(seconds=61)).isoformat(),
    )
    assert stale["reason"] == "STALE_TRADE"
    empty = campaign_trade_from_body({"data": []}, pool=GOOD_POOL, mint=GOOD_MINT, retrieved_at=START.isoformat())
    assert empty["reason"] == "EMPTY_TRADES"
    wrong = campaign_trade_from_body(
        {"data": [_trade(BAD_MINT, 1, START, "wrong-token")]},
        pool=GOOD_POOL,
        mint=GOOD_MINT,
        retrieved_at=START.isoformat(),
    )
    assert wrong["reason"] == "WRONG_TOKEN"
    future = campaign_trade_from_body(
        {"data": [_trade(GOOD_MINT, 1, START + timedelta(seconds=5), "future-trade")]},
        pool=GOOD_POOL,
        mint=GOOD_MINT,
        retrieved_at=START.isoformat(),
    )
    assert future["reason"] == "FUTURE_TIMESTAMP"
    mismatched = _trade(GOOD_MINT, 1, START, "wrong-pool")
    mismatched["relationships"] = {"pool": {"data": {"id": "solana_other-pool"}}}
    wrong_pool = campaign_trade_from_body(
        {"data": [mismatched]},
        pool=GOOD_POOL,
        mint=GOOD_MINT,
        retrieved_at=START.isoformat(),
    )
    assert wrong_pool["reason"] == "WRONG_POOL"


def test_repeated_trade_identity_is_not_a_new_price(tmp_path: Path) -> None:
    from app.services.stage49a4_runner import ProspectiveRunner, STRATEGY_VERSION, UNKNOWN, initialize_campaign

    database = tmp_path / "duplicate.db"
    initialize_campaign(database, now=START, provider_mode="genuine")
    runner = ProspectiveRunner(database, provider=object(), disk_free=MIN_FREE_DISK_BYTES)
    runner.connection.execute(
        """
        INSERT INTO candidates (
            mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
            history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
        ) VALUES (?, ?, 'GOOD', 'MONITORING', 40, ?, ?, ?, '[]', '{}', 'discovered', ?, 'UNKNOWN', ?)
        """,
        (GOOD_MINT, GOOD_POOL, START.isoformat(), START.isoformat(), START.isoformat(), UNKNOWN, STRATEGY_VERSION),
    )
    candidate = runner.connection.execute("SELECT * FROM candidates").fetchone()
    payload = {
        "mint": GOOD_MINT,
        "pool": GOOD_POOL,
        "symbol": "GOOD",
        "price_usd": "1.25",
        "reserve_usd": "20000",
        "trade_id": "same-trade",
        "provider_observed_at": START.isoformat(),
        "retrieved_at": START.isoformat(),
        "observed_at": "same-trade",
    }
    assert runner._record_market_observation(candidate, payload, START) == "fresh_provider_timestamp"
    assert runner._record_market_observation(candidate, {**payload, "price_usd": "9"}, START) == "cached_identical"
    stored = json.loads(runner.connection.execute("SELECT history_json FROM candidates").fetchone()[0])
    assert [row.get("price_usd") for row in stored] == ["1.25"]
    runner.close()


def test_missing_exit_liquidity_does_not_invent_a_fill(tmp_path: Path) -> None:
    from app.services.stage49a4_runner import ProspectiveRunner, STRATEGY_VERSION, UNKNOWN, initialize_campaign

    database = tmp_path / "exit.db"
    initialize_campaign(database, now=START, provider_mode="genuine")
    runner = ProspectiveRunner(database, provider=object(), disk_free=MIN_FREE_DISK_BYTES)
    runner.connection.execute(
        """
        INSERT INTO candidates (
            mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
            history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
        ) VALUES (?, ?, 'GOOD', 'POSITION_OPEN', 40, ?, ?, ?, '[]', '{}', 'open', ?, 'UNKNOWN', ?)
        """,
        (GOOD_MINT, GOOD_POOL, START.isoformat(), START.isoformat(), START.isoformat(), UNKNOWN, STRATEGY_VERSION),
    )
    runner.connection.execute(
        """
        INSERT INTO positions (
            mint, pool, quantity, entry_price, cost_basis, peak_price, opened_at, status
        ) VALUES (?, ?, '1', '1.25', '1.25', '1.25', ?, 'OPEN')
        """,
        (GOOD_MINT, GOOD_POOL, START.isoformat()),
    )
    candidate = runner.connection.execute("SELECT * FROM candidates").fetchone()
    runner._manage_position(
        candidate,
        {"price_usd": "2", "reserve_usd": UNKNOWN, "mint": GOOD_MINT, "pool": GOOD_POOL},
        {"security_decision": "CLEAR"},
        START,
    )
    assert runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    assert runner.connection.execute("SELECT status FROM positions").fetchone()[0] == "EXIT_PENDING"
    assert runner.connection.execute("SELECT state FROM candidates").fetchone()[0] == "EXIT_PENDING"
    runner.close()


def _open_runner(tmp_path: Path, name: str):
    from app.services.stage49a4_runner import STRATEGY_VERSION, UNKNOWN, initialize_campaign

    database = tmp_path / name
    initialize_campaign(database, now=START, provider_mode="genuine")
    runner = ProspectiveRunner(database, provider=object(), disk_free=MIN_FREE_DISK_BYTES)
    runner.connection.execute(
        """
        INSERT INTO candidates (
            mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
            history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
        ) VALUES (?, ?, 'GOOD', 'POSITION_OPEN', 40, ?, ?, ?, '[]', '{}', 'open', ?, 'UNKNOWN', ?)
        """,
        (GOOD_MINT, GOOD_POOL, START.isoformat(), START.isoformat(), START.isoformat(), UNKNOWN, STRATEGY_VERSION),
    )
    runner.connection.execute(
        """
        INSERT INTO positions (
            mint, pool, quantity, entry_price, cost_basis, peak_price, opened_at, status
        ) VALUES (?, ?, '1', '1.25', '1.25', '1.25', ?, 'OPEN')
        """,
        (GOOD_MINT, GOOD_POOL, START.isoformat()),
    )
    return runner


def _store_liquidity(runner, when: datetime) -> None:
    evidence = {
        "vault_slot": 9,
        "liquidity_time_slot": 9,
        "liquidity_block_time": when.isoformat(),
        "sol_usd_retrieved_at": when.isoformat(),
        "sol_usd": "100",
        "provider_observed_at": (START + timedelta(hours=1)).isoformat(),
    }
    runner.connection.execute("UPDATE candidates SET evidence_json = ?", (json.dumps(evidence),))


def test_protective_exit_uses_a_fresh_vault_and_does_not_follow_the_profit_path(tmp_path: Path) -> None:
    database = tmp_path / "protective.db"
    ledger = tmp_path / "protective.json"
    manifest = final_stage49b_manifest()
    authorize_stage49b(AUTHORIZATION_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = ProtectiveHttp()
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
    clock = START
    runner = ProspectiveRunner(database, GenuineCampaignProvider(transport), disk_free=MIN_FREE_DISK_BYTES)
    try:
        for _ in range(100):
            transport.now = clock
            runner.tick(clock)
            sides = [row[0] for row in runner.connection.execute("SELECT side FROM orders ORDER BY id")]
            if sides == ["BUY", "SELL"]:
                break
            clock += timedelta(seconds=12)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    orders = [row["side"] for row in connection.execute("SELECT side FROM orders ORDER BY id")]
    good = connection.execute("SELECT state, rationale FROM candidates WHERE mint = ?", (GOOD_MINT,)).fetchone()
    connection.close()
    assert orders == ["BUY", "SELL"]
    assert good["state"] == "POSITION_CLOSED"
    assert good["rationale"] == "stop condition"


def test_stale_vault_and_collapsed_reserve_do_not_invent_a_sell(tmp_path: Path) -> None:
    runner = _open_runner(tmp_path, "stale.db")
    _store_liquidity(runner, START - timedelta(seconds=61))
    candidate = runner.connection.execute("SELECT * FROM candidates").fetchone()
    runner._manage_position(
        candidate,
        {"price_usd": "0.5", "reserve_usd": "20000", "provider_observed_at": START.isoformat(), "mint": GOOD_MINT, "pool": GOOD_POOL},
        {"security_decision": "CLEAR"},
        START,
    )
    assert runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    assert runner.connection.execute("SELECT status FROM positions").fetchone()[0] == "EXIT_PENDING"
    assert runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'liquidity_refresh'").fetchone()[0] == 1
    stored = json.loads(runner.connection.execute("SELECT evidence_json FROM candidates").fetchone()[0])
    assert stored["liquidity_block_time"] == (START - timedelta(seconds=61)).isoformat()
    runner.close()

    collapsed = _open_runner(tmp_path, "collapse.db")
    _store_liquidity(collapsed, START)
    candidate = collapsed.connection.execute("SELECT * FROM candidates").fetchone()
    collapsed._manage_position(
        candidate,
        {"price_usd": "1.25", "reserve_usd": "0", "mint": GOOD_MINT, "pool": GOOD_POOL},
        {"security_decision": "CLEAR"},
        START,
    )
    assert collapsed.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    assert collapsed.connection.execute("SELECT status FROM positions").fetchone()[0] == "EXIT_PENDING"
    collapsed.close()


def test_unfunded_liquidity_refresh_stays_pending(tmp_path: Path) -> None:
    runner = _open_runner(tmp_path, "unfunded.db")
    runner.connection.execute("UPDATE budgets SET consumed = maximum WHERE provider = 'solana_rpc'")
    candidate = runner.connection.execute("SELECT * FROM candidates").fetchone()
    assert runner._schedule_liquidity_cycle(candidate, START, "exit") is False
    event = runner.connection.execute("SELECT kind FROM events WHERE kind = 'liquidity_refresh_unfunded'").fetchone()
    assert event is not None
    runner.close()


def test_rate_limit_is_counted_once_and_not_retried(tmp_path: Path) -> None:
    database = tmp_path / "limited.db"
    ledger = tmp_path / "limited.json"
    manifest = final_stage49b_manifest()
    authorize_stage49b(AUTHORIZATION_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)

    def transport(spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        return {"status": 429, "headers": {"retry-after": "30"}, "body": {}}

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
    first = runner.tick(START)
    runner.tick(START + timedelta(seconds=12))
    limited = [item for item in first if item.get("error") == "RATE_LIMITED"]
    assert limited
    assert all(item["retried"] is False for item in limited)
    assert runner.connection.execute("SELECT consumed FROM budgets WHERE provider = 'gecko'").fetchone()[0] == 1
    assert runner.connection.execute("SELECT status FROM jobs WHERE job_key = 'discover-0'").fetchone()[0] == "FAILED"
    scheduled = runner.connection.execute(
        "SELECT due_at FROM jobs WHERE provider = 'gecko' AND status = 'SCHEDULED'"
    ).fetchall()
    assert scheduled
    assert all(
        datetime.fromisoformat(row["due_at"]) >= START + timedelta(seconds=600) for row in scheduled
    )
    runner.close()


def test_expiry_leaves_an_unresolved_exit_pending(tmp_path: Path) -> None:
    from app.services.stage49a4_runner import initialize_campaign

    database = tmp_path / "expired.db"
    initialize_campaign(database, now=START, provider_mode="genuine", duration_seconds=7200)
    runner = ProspectiveRunner(database, provider=object(), disk_free=MIN_FREE_DISK_BYTES)
    runner.connection.execute(
        """
        INSERT INTO positions (
            mint, pool, quantity, entry_price, cost_basis, peak_price, opened_at, status
        ) VALUES (?, ?, '1', '1.25', '1.25', '1.25', ?, 'EXIT_PENDING')
        """,
        (GOOD_MINT, GOOD_POOL, START.isoformat()),
    )
    runner.tick(START + timedelta(seconds=7200))
    assert runner.connection.execute("SELECT state FROM campaign").fetchone()[0] == "EXPIRED"
    assert runner.connection.execute("SELECT status FROM positions").fetchone()[0] == "EXIT_PENDING"
    assert runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    runner.close()


def test_stage49b1_preflight_selects_its_own_manifest(tmp_path: Path) -> None:
    from app.services.stage49b_launcher import final_stage49b1_manifest, preflight_stage49b

    manifest = final_stage49b1_manifest()
    selected = preflight_stage49b(campaign="stage49b1")
    assert selected["manifest_sha256"] == manifest["manifest_sha256"]
    assert selected["campaign_id"] == "stage49b1-prospective-paper"
    assert selected["provider_requests_sent"] == 0
    assert selected["budgets"]["combined"] == 291
    assert selected["deadline_seconds"] == 7200
    assert selected["database"] == "data/stage49b1_offline/prospective.db"
    assert selected["permitted_gecko_endpoints"]["trades"].endswith("/pools/{pool}/trades")
    assert selected["request_allocation"]["shortfall"] is None
    assert selected["gecko_pacing"]["rolling_requests_per_minute"] == 5
    assert selected["gecko_pacing"]["minimum_spacing_seconds"] == 12
    assert selected["ledger"] == "data/stage49_offline/stage49b1_authorization.json"
    assert selected["evidence"]["reset"] is False
    assert preflight_stage49b()["manifest_sha256"] == final_stage49b_manifest()["manifest_sha256"]
    isolated = tmp_path / "stage49b1_authorization.json"
    from app.services.stage49b_launcher import STAGE49B1_PHRASE, authorize_stage49b

    record = authorize_stage49b(
        STAGE49B1_PHRASE,
        isolated,
        manifest["manifest_sha256"],
        deadline="2026-12-31T00:00:00+00:00",
        database=tmp_path / "not-created.db",
        now=START,
    )
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert record["campaign_id"] == "stage49b1-prospective-paper"
    assert not (tmp_path / "not-created.db").exists()
    completed = Path("data/stage49b1_offline/prospective.db")
    if completed.exists():
        preserved = sqlite3.connect(completed.resolve().as_uri() + "?mode=ro", uri=True)
        preserved.row_factory = sqlite3.Row
        campaign = preserved.execute("SELECT campaign_id, state, stop_reason FROM campaign WHERE id = 1").fetchone()
        preserved.close()
        assert campaign["campaign_id"] == "stage49b1-prospective-paper"
        assert campaign["state"] == "EXPIRED"
        assert campaign["stop_reason"] == "deadline"
    ledger = Path("data/stage49_offline/stage49b1_authorization.json")
    if ledger.exists():
        launched = json.loads(ledger.read_text(encoding="utf-8"))
        assert launched["state"] == "PAPER_LAUNCHED"


def test_fee_pda_is_stable() -> None:
    assert pump_amm_fee_config_pda()[0]
