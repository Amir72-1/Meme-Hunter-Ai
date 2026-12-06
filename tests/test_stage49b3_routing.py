import base64
import json
import sqlite3
from datetime import timedelta
from pathlib import Path

from app.services.pumpswap_fee_config import PUMP_BONDING_CURVE_PROGRAM
from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, encode_pumpswap_pool
from app.services.pumpswap_pool_layout import inspect_pumpswap_pool_layout
from app.services.solana_pda import b58encode
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49a4_runner import GenuineCampaignProvider, ProspectiveRunner, campaign_request_permitted, initialize_campaign
from app.services.stage49b1_qualification import classify_pool_owner, pool_liquidity, rank_market_observation
from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    STAGE49B3_PHRASE,
    authorize_stage49b,
    final_stage49b2_manifest,
    final_stage49b2h_manifest,
    final_stage49b3_manifest,
    final_stage49b_manifest,
    launch_operator_campaign,
    preflight_stage49b,
)
from tests.test_stage49b1_qualification import (
    BASE_VAULT,
    QUOTE_VAULT,
    START,
    WALLET,
    WSOL_MINT,
    _account,
    _mint,
    _pool_row,
    _rpc,
)
from app.services.stage49b1_reliability import TOKEN_PROGRAM

BOND_MINT = b58encode(bytes([51]) * 32)
BOND_POOL = b58encode(bytes([52]) * 32)
SWAP_MINT = b58encode(bytes([53]) * 32)
SWAP_POOL = b58encode(bytes([54]) * 32)
OTHER_MINT = b58encode(bytes([55]) * 32)
OTHER_POOL = b58encode(bytes([56]) * 32)
OTHER_PROGRAM = b58encode(bytes([57]) * 32)
STORED = (
    ("ginu", "66FQBLwHb99LBJMYn2o22rQy6sM8ADc7eivMoutzpump", "7m5hebrkR3CRGfi2WKJkzp7S44Y1dyf22Gao6MBTdrFR"),
    ("BESF", "22S299C3Zqzgfy8DbE1f1qpkEgUtB4HQLGmjWGT99244", "D1Vo8uNgQiub1NVs2eVeLP4dxuhK4QeqAxNigNnuGbtC"),
    ("BN254", "F9WAtMRjSZQYGWufA2VDRorqwufRRqr2anH358tEsSMu", "EGXg3zMq8Eka4Z2ruQRnQWe7sG9mDamFdEtuRNe8d65r"),
)


def _bond_account() -> dict:
    return {"owner": PUMP_BONDING_CURVE_PROGRAM, "executable": False, "lamports": 1, "data": [base64.b64encode(bytes(206)).decode("ascii"), "base64"], "space": 206}


def test_bonding_curve_owner_is_unsupported_and_the_decoder_still_rejects_it() -> None:
    account = _bond_account()
    route = classify_pool_owner(account)
    parsed = pool_liquidity(account, pool=BOND_POOL, mint=BOND_MINT, provider_reserve="9000", sol_usd=None, retrieved_at=START.isoformat(), provider_time=None)
    inspection = inspect_pumpswap_pool_layout(account, BOND_POOL)
    assert route["reason"] == "UNSUPPORTED_POOL_PROGRAM"
    assert route["protocol"] == "pump_fun_bonding_curve"
    assert route["owner"] == PUMP_BONDING_CURVE_PROGRAM
    assert route["data_len"] == 206
    assert route["decoder"] is None
    assert parsed["supported"] is False
    assert parsed["reason"] == "UNSUPPORTED_BONDING_CURVE_LAYOUT"
    assert parsed["decoder"] is None
    assert "fee_bps" not in parsed
    assert inspection.reject_reason == "WRONG_PROGRAM"


def test_pumpswap_owner_selects_the_pumpswap_decoder() -> None:
    account = _account(
        PUMPSWAP_PROGRAM,
        encode_pumpswap_pool(base_mint=SWAP_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET),
    )
    route = classify_pool_owner(account)
    parsed = pool_liquidity(account, pool=SWAP_POOL, mint=SWAP_MINT, provider_reserve="600", sol_usd=None, retrieved_at=START.isoformat(), provider_time=None)
    assert route["supported"] is True
    assert route["decoder"] == "inspect_pumpswap_pool_layout"
    assert parsed["supported"] is True
    assert parsed["base_mint_matches"] is True
    assert parsed["quote_mint_is_wsol"] is True


def test_a_newer_pool_outranks_a_larger_older_reserve(tmp_path: Path) -> None:
    database = tmp_path / "rank.db"
    initialize_campaign(database, now=START, provider_mode="genuine", budgets={"gecko": 258, "solana_rpc": 60, "news_rss": 4})
    runner = ProspectiveRunner(database, provider=None, disk_free=MIN_FREE_DISK_BYTES)
    try:
        for mint, pool, symbol, reserve, created in (
            (BOND_MINT, BOND_POOL, "OLD", "50000", "2026-12-05T00:00:00Z"),
            (SWAP_MINT, SWAP_POOL, "NEW", "600", "2026-12-06T18:00:00Z"),
        ):
            payload = {"price_usd": "1", "reserve_usd": reserve, "buys": 8, "sells": 1, "buyers": 4, "pool_created_at": created}
            runner.connection.execute(
                """
                INSERT INTO candidates (
                    mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
                    history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
                ) VALUES (?, ?, ?, 'DISCOVERED', 40, ?, ?, ?, '[]', ?, 'discovered', 'UNKNOWN', 'UNKNOWN', 'stage48-research-v1')
                """,
                (mint, pool, symbol, START.isoformat(), START.isoformat(), START.isoformat(), json.dumps({"rank": rank_market_observation(payload, retrieved_at=START.isoformat())})),
            )
        runner._rank_and_qualify(START)
        routed = runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'").fetchone()
    finally:
        runner.close()
    assert routed["mint"] == SWAP_MINT


class _RouteHttp:
    def __init__(self) -> None:
        self.specs: list[dict] = []

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        self.specs.append(spec)
        endpoint = str(spec.get("endpoint") or "")
        if spec.get("provider") == "news_rss":
            return {"status": 200, "headers": {}, "body": {"text": "<rss><channel></channel></rss>"}}
        if "token_price" in endpoint:
            return {"status": 200, "headers": {}, "body": {"data": {"attributes": {"token_prices": {WSOL_MINT: "100"}}}}}
        if "new_pools" in endpoint:
            return {"status": 200, "headers": {}, "body": {"data": [
                _priced(OTHER_MINT, OTHER_POOL, "OTHER", "1000", "2026-12-06T18:00:00Z"),
                _priced(BOND_MINT, BOND_POOL, "BOND", "9000", "2026-12-06T12:00:00Z"),
                _priced(SWAP_MINT, SWAP_POOL, "SWAP", "50000", "2026-12-06T00:00:00Z"),
            ], "included": _included()}}
        if endpoint.endswith("/trades"):
            return {"status": 200, "headers": {}, "body": {"data": []}}
        method = spec.get("rpc_method")
        params = spec.get("params") if isinstance(spec.get("params"), list) else []
        target = params[0] if params else ""
        if method == "getAccountInfo" and target == BOND_POOL:
            return _rpc(_bond_account())
        if method == "getAccountInfo" and target == SWAP_POOL:
            return _rpc(_account(PUMPSWAP_PROGRAM, encode_pumpswap_pool(base_mint=SWAP_MINT, quote_mint=WSOL_MINT, base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET)))
        if method == "getAccountInfo" and target == OTHER_POOL:
            return _rpc(_account(OTHER_PROGRAM, bytes(32)))
        if method == "getAccountInfo":
            return _rpc(_account(TOKEN_PROGRAM, _mint()))
        return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 1}, "value": []}}}


def _priced(mint: str, pool: str, symbol: str, reserve: str, created: str) -> dict:
    row = _pool_row(mint, pool, symbol, 1, float(reserve), activity=True, when=START)
    row["attributes"]["pool_created_at"] = created
    row["relationships"]["dex"] = {"data": {"id": "hint", "type": "dex"}}
    return row


def _included() -> list[dict]:
    rows = []
    for mint, symbol in ((OTHER_MINT, "OTHER"), (BOND_MINT, "BOND"), (SWAP_MINT, "SWAP")):
        rows.append({"id": f"solana_{mint}", "type": "token", "attributes": {"address": mint, "symbol": symbol, "name": symbol}})
    rows.append({"id": f"solana_{WSOL_MINT}", "type": "token", "attributes": {"address": WSOL_MINT, "symbol": "SOL"}})
    rows.append({"id": "hint", "type": "dex", "attributes": {"name": "PumpSwap"}})
    return rows


def test_launcher_classifies_unsupported_pools_before_a_qualification_package(tmp_path: Path) -> None:
    database = tmp_path / "route.db"
    ledger = tmp_path / "route.json"
    manifest = final_stage49b_manifest()
    authorize_stage49b(AUTHORIZATION_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = _RouteHttp()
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
        for _ in range(40):
            runner.tick(clock)
            clock += timedelta(seconds=12)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    campaign = connection.execute("SELECT orders_enabled, wallet_connected FROM campaign").fetchone()
    bond = connection.execute("SELECT rationale, evidence_json FROM candidates WHERE mint = ?", (BOND_MINT,)).fetchone()
    other = connection.execute("SELECT rationale, evidence_json FROM candidates WHERE mint = ?", (OTHER_MINT,)).fetchone()
    swap = connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (SWAP_MINT,)).fetchone()
    bond_evidence = json.loads(bond["evidence_json"])
    other_evidence = json.loads(other["evidence_json"])
    swap_evidence = json.loads(swap["evidence_json"])
    bond_security = connection.execute("SELECT COUNT(*) FROM jobs WHERE mint = ? AND kind IN ('security', 'holders')", (BOND_MINT,)).fetchone()[0]
    other_security = connection.execute("SELECT COUNT(*) FROM jobs WHERE mint = ? AND kind IN ('security', 'holders')", (OTHER_MINT,)).fetchone()[0]
    swap_security = connection.execute("SELECT COUNT(*) FROM jobs WHERE mint = ? AND kind = 'security'", (SWAP_MINT,)).fetchone()[0]
    bond_monitors = connection.execute("SELECT COUNT(*) FROM jobs WHERE mint = ? AND kind = 'monitor' AND dispatch_state = 'DISPATCHED'", (BOND_MINT,)).fetchone()[0]
    scheduled_discovery = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'discover' AND status = 'SCHEDULED'").fetchone()[0]
    orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    connection.close()
    assert campaign["orders_enabled"] == 0
    assert campaign["wallet_connected"] == 0
    assert bond["rationale"] == "UNSUPPORTED_BONDING_CURVE_LAYOUT"
    assert bond_evidence["pool_route"]["protocol"] == "pump_fun_bonding_curve"
    assert bond_evidence["pool_route"]["owner"] == PUMP_BONDING_CURVE_PROGRAM
    assert bond_evidence["pool_route"]["data_len"] == 206
    assert bond_evidence["pool_route"]["decoder"] is None
    assert bond_evidence["pool_route"]["discovery_dex"] == "PumpSwap"
    assert bond_evidence["pool_route"]["discovery_dex_is_proof"] is False
    assert bond_evidence["qualification"]["status"] == "UNSUPPORTED"
    assert "fee_bps" not in bond_evidence
    assert other["rationale"] == "UNSUPPORTED_POOL_PROGRAM"
    assert other_evidence["pool_route"]["protocol"] == "unknown"
    assert other_evidence["pool_route"]["decoder"] is None
    assert bond_security == 0
    assert other_security == 0
    assert bond_monitors == 0
    assert swap_evidence["pool_route"]["supported"] is True
    assert swap_evidence["pool_route"]["decoder"] == "inspect_pumpswap_pool_layout"
    assert swap_evidence["qualification"]["status"] in {"ACTIVE", "COMPLETE", "INCOMPLETE"}
    assert swap_security >= 1
    assert scheduled_discovery >= 1
    assert orders == 0


def test_stored_wrong_program_accounts_classify_as_bonding_curves() -> None:
    path = Path(__file__).resolve().parents[1] / "data" / "stage49b2h_offline" / "prospective.db"
    if not path.is_file():
        return
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        for symbol, mint, pool in STORED:
            row = connection.execute(
                "SELECT body_json FROM raw_responses WHERE job_key = ?",
                (f"pool-{mint}-r0",),
            ).fetchone()
            body = json.loads(row["body_json"])
            account = body["result"]["value"]
            parsed = pool_liquidity(account, pool=pool, mint=mint, provider_reserve=None, sol_usd=None, retrieved_at=None, provider_time=None)
            assert parsed["supported"] is True
            assert parsed["reason"] is None
            assert parsed["protocol"] == "pump_fun_bonding_curve"
            assert parsed["owner"] == PUMP_BONDING_CURVE_PROGRAM
            assert parsed["data_len"] == 206
            assert parsed["decoder"] == "inspect_pump_bonding_curve"
            assert parsed["quote_currency"] == "SOL"
            assert parsed["base_mint_matches"] is True
            assert parsed["virtual_reserves_are_withdrawable"] is False
            curve = parsed["bonding_curve"]
            assert curve["account_length"] == 206
            assert curve["complete"] is False
            assert curve["quote_mint"] == "11111111111111111111111111111111"
            assert curve["real_quote_reserves"] < curve["virtual_quote_reserves"]
            assert inspect_pumpswap_pool_layout(account, pool).reject_reason == "WRONG_PROGRAM"
            candidate = connection.execute("SELECT symbol FROM candidates WHERE mint = ? AND pool = ?", (mint, pool)).fetchone()
            assert candidate["symbol"] == symbol
    finally:
        connection.close()


def test_stage49b3_manifest_stays_inactive_and_keeps_the_ceilings(tmp_path: Path) -> None:
    manifest = final_stage49b3_manifest()
    previous = final_stage49b2h_manifest()
    public = final_stage49b2_manifest()
    assert manifest["activated"] is False
    assert manifest["provider_requests_sent"] == 0
    assert manifest["increase_authorized"] is False
    assert manifest["budgets"] == {"gecko": 258, "solana_rpc": 60, "news_rss": 4, "social": 0, "combined": 322}
    assert manifest["pool_routing"]["bonding_curve_decoder"] is False
    assert manifest["pool_routing"]["full_package_reserved_before_owner_check"] is False
    assert manifest["manifest_sha256"] != previous["manifest_sha256"]
    assert public["manifest_sha256"] == final_stage49b2_manifest()["manifest_sha256"]
    stored = json.loads(Path("data/stage49_offline/stage49b3_operational_proposal.json").read_text(encoding="utf-8"))
    assert stored["manifest_sha256"] == manifest["manifest_sha256"]
    assert stored["activated"] is False
    selected = preflight_stage49b(campaign="stage49b3")
    assert selected["provider_requests_sent"] == 0
    assert selected["manifest_sha256"] == manifest["manifest_sha256"]
    assert preflight_stage49b()["campaign_id"] == "stage49b-prospective-paper"
    assert preflight_stage49b(campaign="stage49b2h")["manifest_sha256"] == previous["manifest_sha256"]
    record = authorize_stage49b(
        STAGE49B3_PHRASE,
        tmp_path / "not-created.json",
        manifest["manifest_sha256"],
        deadline="2026-12-31T00:00:00+00:00",
        database=tmp_path / "not-created.db",
        now=START,
    )
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert not (tmp_path / "not-created.db").exists()
    assert not Path("data/stage49b3_offline/prospective.db").exists()
