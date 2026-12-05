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
from app.services.stage49a4_runner import SOLANA_RPC, campaign_request_permitted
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
    )
    clock = START
    for _ in range(18):
        transport.now = clock
        run_campaign_ticks(database, transport, clock, 1, step_seconds=60, disk_free=MIN_FREE_DISK_BYTES)
        clock += timedelta(seconds=60)
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    orders = list(connection.execute("SELECT side FROM orders ORDER BY id"))
    good = connection.execute("SELECT state, evidence_json FROM candidates WHERE mint = ?", (GOOD_MINT,)).fetchone()
    weak = connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (WEAK_MINT,)).fetchone()
    bad = connection.execute("SELECT state, rationale FROM candidates WHERE mint = ?", (BAD_MINT,)).fetchone()
    budgets = {row["provider"]: dict(row) for row in connection.execute("SELECT * FROM budgets")}
    calls = list(connection.execute("SELECT provider, job_key, status FROM provider_calls ORDER BY id"))
    raw = connection.execute("SELECT COUNT(*) FROM raw_responses WHERE http_status = 200").fetchone()[0]
    position = connection.execute("SELECT status, rpc_reserve FROM positions").fetchone()
    connection.close()
    assert [row["side"] for row in orders] == ["BUY", "SELL", "SELL"]
    assert good["state"] == "POSITION_CLOSED"
    weak_evidence = json.loads(weak["evidence_json"])
    assert weak_evidence["rank"]["qualifies_for_rpc"] is False
    assert "qualification" not in weak_evidence
    assert bad["state"] == "REJECTED"
    assert bad["rationale"] == "MINT_AUTHORITY_PRESENT"
    assert budgets["solana_rpc"]["consumed"] == 12
    assert budgets["solana_rpc"]["consumed"] <= 29
    assert budgets["gecko"]["consumed"] <= 258
    assert budgets["solana_rpc"]["qualification_reserved"] == 0
    assert position["status"] == "CLOSED"
    assert position["rpc_reserve"] == 3
    assert raw >= 12
    assert len(calls) == budgets["gecko"]["consumed"] + budgets["solana_rpc"]["consumed"] + budgets["news_rss"]["consumed"]
    methods = [spec.get("rpc_method") for spec in transport.specs if spec.get("provider") == "solana_rpc"]
    assert methods.count("getMultipleAccounts") >= 4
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
        if GOOD_POOL in endpoint:
            self.monitors += 1
            elapsed = (self.now - START).total_seconds()
            price = 1.25 if elapsed < 780 else 2.0 if elapsed < 960 else 1.5
            return {"status": 200, "headers": {}, "body": {"data": [_pool_row(GOOD_MINT, GOOD_POOL, "GOOD", price, 20000, activity=True, when=self.now)], "included": _included()}}
        method = spec.get("rpc_method")
        params = spec.get("params") if isinstance(spec.get("params"), list) else []
        if method == "getAccountInfo":
            target = params[0] if params else ""
            if target == BAD_MINT:
                return _rpc(_account(TOKEN_PROGRAM, _mint(present=True)))
            if target == GOOD_POOL:
                return _rpc(_account(PUMPSWAP_PROGRAM, encode_pumpswap_pool(base_mint=GOOD_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET)))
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
        if method == "getRecentPrioritizationFees":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 1}, "value": [{"slot": 1, "prioritizationFee": 0}, {"slot": 2, "prioritizationFee": 0}]}}}
        if method == "getMinimumBalanceForRentExemption":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": 1488440}}
        assert spec.get("endpoint") == SOLANA_RPC or spec.get("provider") == "gecko"
        return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "unsupported"}}}


def _pool_row(mint: str, pool: str, symbol: str, price: float, reserve: float | None, *, activity: bool, when: datetime) -> dict:
    attributes = {"address": pool, "base_token_price_usd": price, "pool_created_at": "2026-12-05T00:00:00Z", "pool_updated_at": when.isoformat()}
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


def test_fee_pda_is_stable() -> None:
    assert pump_amm_fee_config_pda()[0]
