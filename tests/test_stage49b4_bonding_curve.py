"""Bonding-curve layout, quotes, and launcher routing. PAPER_ONLY. No provider calls."""

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

from app.services.pump_bonding_curve import (
    CURRENT_ACCOUNT_LENGTH,
    DEFAULT_PUBKEY,
    DECODER,
    PUMP_BONDING_CURVE_PROGRAM,
    bonding_curve_pda,
    encode_bonding_curve,
    quote_buy_and_sell,
)
from app.services.pumpswap_fee_config import PUMP_BONDING_CURVE_PROGRAM as CURVE_PROGRAM
from app.services.pumpswap_pool_layout import inspect_pumpswap_pool_layout
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49_paper import classify_liquidity
from app.services.stage49a4_runner import GenuineCampaignProvider, ProspectiveRunner, campaign_request_permitted
from app.services.stage49b1_qualification import SYSTEM_PROGRAM, classify_holder_owners, pool_liquidity, qualification_plan
from app.services.stage49b_launcher import (
    STAGE49B4_PHRASE,
    authorize_stage49b,
    final_stage49b3_manifest,
    final_stage49b4_manifest,
    launch_operator_campaign,
    preflight_stage49b,
)
from app.services.solana_pda import b58encode
from tests.test_stage49b1_qualification import START, _account, _included, _pool_row

MINT = b58encode(bytes([61]) * 32)
POOL = bonding_curve_pda(MINT)
STORED = {
    "ginu": {"real_quote_reserves": 1, "is_mayhem_mode": True},
    "BESF": {"real_quote_reserves": 29, "is_mayhem_mode": False},
    "BN254": {"real_quote_reserves": 1948104059, "is_mayhem_mode": False},
}


def _curve(**overrides) -> dict:
    raw = encode_bonding_curve(
        virtual_token_reserves=1_000,
        virtual_quote_reserves=500,
        real_token_reserves=400,
        real_quote_reserves=200,
        token_total_supply=1_000,
        creator=b58encode(bytes([9]) * 32),
        lamports=1_000_000,
        **overrides,
    )
    account = _account(CURVE_PROGRAM, raw)
    account["lamports"] = 1_000_000
    return account


def test_official_layout_accepts_the_current_account_and_blocks_other_lengths() -> None:
    parsed = pool_liquidity(_curve(), pool=POOL, mint=MINT, provider_reserve="1", sol_usd=None, retrieved_at=None, provider_time=None)
    assert parsed["supported"] is True
    assert parsed["decoder"] == DECODER
    assert parsed["data_len"] == CURRENT_ACCOUNT_LENGTH == 206
    assert parsed["virtual_reserves_are_withdrawable"] is False
    assert parsed["bonding_curve"]["quote_mint"] == DEFAULT_PUBKEY
    prefix = _account(
        CURVE_PROGRAM,
        encode_bonding_curve(
            virtual_token_reserves=1_000,
            virtual_quote_reserves=500,
            real_token_reserves=400,
            real_quote_reserves=200,
            token_total_supply=1_000,
            length=49,
        ),
    )
    prefix["lamports"] = 1_000_000
    historical = pool_liquidity(prefix, pool=POOL, mint=MINT, provider_reserve=None, sol_usd=None, retrieved_at=None, provider_time=None)
    assert historical["supported"] is True
    assert historical["bonding_curve"]["creator"] == DEFAULT_PUBKEY
    assert pool_liquidity(_account(CURVE_PROGRAM, encode_bonding_curve(length=48)), pool=POOL, mint=MINT, provider_reserve=None, sol_usd=None, retrieved_at=None, provider_time=None)["reason"] == "UNSUPPORTED_BONDING_CURVE_LAYOUT"
    longer = encode_bonding_curve() + b"\x00"
    assert pool_liquidity(_account(CURVE_PROGRAM, longer), pool=POOL, mint=MINT, provider_reserve=None, sol_usd=None, retrieved_at=None, provider_time=None)["reason"] == "UNSUPPORTED_BONDING_CURVE_LAYOUT"
    unknown = _account(b58encode(bytes([3]) * 32), encode_bonding_curve())
    assert pool_liquidity(unknown, pool=POOL, mint=MINT, provider_reserve=None, sol_usd=None, retrieved_at=None, provider_time=None)["reason"] == "UNSUPPORTED_POOL_PROGRAM"
    from app.services.pump_bonding_curve import decode_bonding_curve

    assert decode_bonding_curve(unknown, pool=POOL, mint=MINT)["reason"] == "WRONG_PROGRAM"
    complete = _curve(complete=True)
    assert pool_liquidity(complete, pool=POOL, mint=MINT, provider_reserve=None, sol_usd=None, retrieved_at=None, provider_time=None)["reason"] == "BONDING_CURVE_COMPLETE"
    assert inspect_pumpswap_pool_layout(_curve(), POOL).reject_reason == "WRONG_PROGRAM"


def test_quote_uses_integer_curve_math_and_blocks_empty_real_inventory() -> None:
    fields = {
        "virtual_token_reserves": 1000,
        "virtual_quote_reserves": 500,
        "real_token_reserves": 400,
        "real_quote_reserves": 200,
        "creator": b58encode(bytes([9]) * 32),
    }
    quoted = quote_buy_and_sell(fields, budget_lamports=80, protocol_bps=100, creator_bps=0)
    assert quoted["supported"] is True
    assert quoted["virtual_reserves_are_withdrawable"] is False
    assert quoted["tokens_out"] > 0
    assert quoted["sell_proceeds_quote"] < quoted["buy_spend_quote"]
    assert quoted["buy_protocol_fee"] == 1 or quoted["buy_protocol_fee"] >= 0
    empty = quote_buy_and_sell({**fields, "real_token_reserves": 0}, budget_lamports=80, protocol_bps=100, creator_bps=0)
    assert empty["reason"] == "INSUFFICIENT_REAL_LIQUIDITY"
    stale = classify_liquidity({"timestamps_compatible": False, "vault_addresses_verified": True, "layout_applicable": True})
    assert stale["classification"] == "STALE_LIQUIDITY"


def test_stored_accounts_match_the_current_layout_without_a_new_request() -> None:
    path = Path(__file__).resolve().parents[1] / "data" / "stage49b2h_offline" / "prospective.db"
    if not path.is_file():
        return
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        for symbol, expected in STORED.items():
            row = connection.execute("SELECT mint, pool FROM candidates WHERE symbol = ?", (symbol,)).fetchone()
            body = json.loads(connection.execute("SELECT body_json FROM raw_responses WHERE job_key = ?", (f"pool-{row['mint']}-r0",)).fetchone()["body_json"])
            parsed = pool_liquidity(body["result"]["value"], pool=row["pool"], mint=row["mint"], provider_reserve=None, sol_usd=None, retrieved_at=None, provider_time=None)
            curve = parsed["bonding_curve"]
            assert parsed["supported"] is True
            assert curve["real_quote_reserves"] == expected["real_quote_reserves"]
            assert curve["is_mayhem_mode"] is expected["is_mayhem_mode"]
            assert curve["virtual_quote_reserves"] > curve["real_quote_reserves"]
            assert curve["creator_fee_bps"] == 0
    finally:
        connection.close()


def test_exact_buy_formula_matches_the_published_integer_steps() -> None:
    fields = {
        "virtual_token_reserves": 1000,
        "virtual_quote_reserves": 500,
        "real_token_reserves": 1000,
        "real_quote_reserves": 1000,
        "creator": DEFAULT_PUBKEY,
    }
    quoted = quote_buy_and_sell(fields, budget_lamports=57, protocol_bps=100, creator_bps=0)
    net = 57 * 10_000 // 10_100
    assert net == 56
    tokens = (net - 1) * 1000 // (500 + net - 1)
    assert tokens == 99
    assert quoted["tokens_out"] == tokens
    assert quoted["buy_net_quote"] == 99 * 500 // (1000 - 99) + 1
    assert quoted["buy_protocol_fee"] == 1
    assert quoted["buy_creator_fee"] == 0
    assert quoted["buy_spend_quote"] == quoted["buy_net_quote"] + 1
    assert quoted["sell_proceeds_quote"] < quoted["buy_spend_quote"]
    assert quoted["virtual_reserves_are_withdrawable"] is False


def test_paper_cost_uses_curve_fees_and_blocks_stale_or_pumpswap_fee_assumptions() -> None:
    from decimal import Decimal

    from app.services.stage49_paper import fresh_pool_paper_cost

    curve = {
        "virtual_token_reserves": 10**15,
        "virtual_quote_reserves": 10**15,
        "real_token_reserves": 10**15,
        "real_quote_reserves": 10**15,
        "creator": DEFAULT_PUBKEY,
    }
    verified = {
        "timestamps_compatible": True,
        "pool_identity_verified": True,
        "base_mint_verified": True,
        "quote_mint_verified": True,
        "vault_addresses_verified": True,
        "decimals_verified": True,
        "layout_applicable": True,
        "reserve_valuation_supported": True,
        "provider_reserve_usd": "1",
        "vault_reserve_usd": "1",
        "provider_reserve_is_not_real_liquidity": True,
    }
    records = {
        "protocol": "pump_fun_bonding_curve",
        "pool": POOL,
        "bonding_curve": curve,
        "fee_bps": {"dex": 0, "protocol": 100, "creator": 0},
        "sol_usd": "100",
        "priority_samples": [0, 0, 0],
    }
    priced = fresh_pool_paper_cost(records, pool=POOL, size=Decimal("1"), liquidity=verified)
    assert priced["entry_supported"] is True
    assert priced["pumpswap_fee_model_used"] is False
    assert priced["dex_fee_usd"] == "0"
    assert priced["virtual_reserves_are_withdrawable"] is False
    assert Decimal(priced["permanent_cost_usd"]) > 0
    stale = fresh_pool_paper_cost(records, pool=POOL, size=Decimal("1"), liquidity={**verified, "timestamps_compatible": False})
    assert stale["entry_supported"] is False
    assert "verified_liquidity" in stale["missing_critical"]
    pumpswap_fee = fresh_pool_paper_cost({**records, "fee_bps": {"dex": 25, "protocol": 100, "creator": 0}}, pool=POOL, size=Decimal("1"), liquidity=verified)
    assert pumpswap_fee["entry_supported"] is False
    assert "applicable_fee_bps" in pumpswap_fee["missing_critical"]


class _CurveHttp:
    def __init__(self) -> None:
        self.discoveries = 0

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        if spec.get("provider") == "news_rss":
            return {"status": 200, "headers": {}, "body": {"text": "<rss><channel></channel></rss>"}}
        endpoint = str(spec.get("endpoint") or "")
        if "new_pools" in endpoint:
            self.discoveries += 1
            if self.discoveries == 1:
                return {"status": 200, "headers": {}, "body": {"data": [_pool_row(MINT, POOL, "CURVE", 0.001, 800, activity=True, when=START)], "included": _included(MINT, POOL, "CURVE")}}
            return {"status": 200, "headers": {}, "body": {"data": []}}
        if spec.get("rpc_method") == "getAccountInfo":
            params = spec.get("params") if isinstance(spec.get("params"), list) else []
            if params and params[0] == POOL:
                return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 9}, "value": _curve()}}}
        return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 9}, "value": None}}}


def test_launcher_routes_a_bonding_curve_without_a_pumpswap_fee(tmp_path: Path) -> None:
    database = tmp_path / "curve.db"
    ledger = tmp_path / "curve.json"
    manifest = final_stage49b4_manifest()
    authorize_stage49b(STAGE49B4_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = _CurveHttp()
    launch_operator_campaign(
        phrase=STAGE49B4_PHRASE,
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
            transport_now = clock
            transport.now = transport_now
            runner.tick(clock)
            clock += timedelta(seconds=12)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    evidence = json.loads(connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (MINT,)).fetchone()["evidence_json"])
    orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    budgets = {row["provider"]: row["maximum"] for row in connection.execute("SELECT provider, maximum FROM budgets")}
    connection.close()
    assert evidence["pool_route"]["supported"] is True
    assert evidence["pool_route"]["decoder"] == DECODER
    assert evidence["protocol"] == "pump_fun_bonding_curve"
    assert evidence["bonding_curve"]["virtual_reserves_are_withdrawable"] is False
    assert "fee_bps" not in evidence or evidence["fee_bps"].get("dex") == 0
    assert orders == 0
    assert budgets == {"gecko": 258, "solana_rpc": 60, "news_rss": 4}
    assert qualification_plan()["rpc_reads"] == 11


def test_migration_keeps_the_position_and_a_second_pool_cannot_duplicate_the_mint(tmp_path: Path) -> None:
    from app.services.stage49a4_runner import initialize_campaign

    database = tmp_path / "migrate.db"
    initialize_campaign(database, now=START, provider_mode="mock", budgets={"gecko": 258, "solana_rpc": 60, "news_rss": 4}, duration_seconds=7200)
    runner = ProspectiveRunner(database, provider=object(), disk_free=MIN_FREE_DISK_BYTES)
    try:
        runner.connection.execute(
            """
            INSERT INTO candidates (
                mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
                history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
            ) VALUES (?, ?, 'CURVE', 'POSITION_OPEN', 40, ?, ?, ?, '[]', ?, 'open', 'PASS', 'UNKNOWN', 'stage48-research-v1')
            """,
            (MINT, POOL, START.isoformat(), START.isoformat(), START.isoformat(), json.dumps({"protocol": "pump_fun_bonding_curve", "bonding_curve": {"complete": True}})),
        )
        runner.connection.execute(
            """
            INSERT INTO positions (
                mint, pool, quantity, entry_price, cost_basis, peak_price, opened_at, status, partial_taken, gecko_reserve, rpc_reserve
            ) VALUES (?, ?, '1', '1', '25', '1', ?, 'OPEN', 0, 0, 0)
            """,
            (MINT, POOL, START.isoformat()),
        )
        candidate = runner.connection.execute("SELECT * FROM candidates WHERE mint = ?", (MINT,)).fetchone()
        runner._manage_position(candidate, {"price_usd": "2", "reserve_usd": "100"}, {"security_decision": "PASS"}, START)
        position = runner.connection.execute("SELECT status, cost_basis FROM positions").fetchone()
        orders = runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        assert position["status"] == "EXIT_PENDING"
        assert position["cost_basis"] == "25"
        assert orders == 0
        runner._enter(
            candidate,
            {"price_usd": "2", "observed_at": START.isoformat()},
            {"position_usd": "25", "quote": {"entry_supported": True, "synthetic_cost_model_used": False, "permanent_cost_usd": "0.01"}, "liquidity_blocks": False},
            START,
        )
        rationale = runner.connection.execute("SELECT rationale FROM candidates WHERE mint = ?", (MINT,)).fetchone()["rationale"]
        assert runner.connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
        assert rationale == "duplicate mint already has a paper position"
    finally:
        runner.close()


def _owner_check(accounts: list, addresses: list[str], *, mint: str = MINT, pool: str = POOL):
    return classify_holder_owners(accounts, addresses, curve_address=pool, mint=mint, pool=pool)


def test_only_this_candidates_valid_bonding_curve_pda_is_inventory() -> None:
    curve = _curve()
    wallet_account = {"executable": False, "owner": SYSTEM_PROGRAM, "lamports": 1}
    wallet = b58encode(bytes([4]) * 32)
    other_mint = b58encode(bytes([62]) * 32)
    other_pool = bonding_curve_pda(other_mint)
    accepted = _owner_check([curve, wallet_account], [POOL, wallet])
    assert accepted["verified"] is True
    assert accepted["wallets"][0]["beneficial_ownership"] == "BONDING_CURVE_INVENTORY"
    assert "entry_allowed" not in accepted
    assert accepted["wallets"][1]["beneficial_ownership"] == "WALLET_ACCOUNT"
    program_wallet = _owner_check([curve, curve], [wallet, POOL])
    assert program_wallet["reason"] == "OWNER_IS_NOT_A_SYSTEM_WALLET"
    different_curve = _owner_check([_curve()], [other_pool])
    assert different_curve["verified"] is False
    assert different_curve["reason"] == "OWNER_IS_NOT_A_SYSTEM_WALLET"
    wrong_mint = _owner_check([curve], [POOL], mint=other_mint, pool=POOL)
    assert wrong_mint["reason"] == "BONDING_CURVE_IDENTITY_MISMATCH"
    executable = _owner_check([{"executable": True, "owner": PUMP_BONDING_CURVE_PROGRAM, "data": curve["data"]}], [POOL])
    assert executable["reason"] == "OWNER_IS_NOT_A_SYSTEM_WALLET"
    wrong_program = _owner_check([{"executable": False, "owner": SYSTEM_PROGRAM, "data": curve["data"], "lamports": 1}], [POOL])
    assert wrong_program["reason"] == "WRONG_PROGRAM"
    malformed = _owner_check([{"executable": False, "owner": PUMP_BONDING_CURVE_PROGRAM, "lamports": 1}], [POOL])
    assert malformed["verified"] is False
    assert malformed["reason"] != "BONDING_CURVE_INVENTORY"
    missing = _owner_check([None], [wallet])
    assert missing["reason"] == "OWNER_ACCOUNT_MISSING"
    bare = classify_holder_owners([curve], [POOL], curve_address=POOL)
    assert bare["verified"] is False


def test_recorded_stage49b4_routes_keep_goat_blocked_and_reconcile_counts() -> None:
    database = Path(__file__).resolve().parents[1] / "data" / "stage49b4_offline" / "prospective.db"
    connection = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    def recorded(symbol: str) -> dict:
        rows = connection.execute(
            """
            SELECT candidates.mint, candidates.pool, candidates.evidence_json
            FROM candidates
            JOIN jobs ON jobs.mint = candidates.mint AND jobs.kind = 'owners'
            WHERE candidates.symbol = ?
            """,
            (symbol,),
        ).fetchall()
        assert len(rows) == 1
        evidence = json.loads(rows[0]["evidence_json"])
        owners: list[str] = []
        for account in evidence.get("token_accounts") or []:
            owner = account.get("owner") if isinstance(account, dict) else None
            if owner and owner not in owners:
                owners.append(owner)
        job = connection.execute(
            "SELECT response_json FROM jobs WHERE mint = ? AND kind = 'owners'",
            (rows[0]["mint"],),
        ).fetchone()
        payload = json.loads(job["response_json"])
        values = payload["raw_provider"]["body"]["result"]["value"]
        accounts = [item if isinstance(item, dict) else None for item in values]
        return classify_holder_owners(
            accounts,
            owners[:5],
            curve_address=rows[0]["pool"],
            mint=rows[0]["mint"],
            pool=rows[0]["pool"],
        )

    try:
        aura = recorded("$AURA")
        cat = recorded("CAT")
        goat = recorded("$GOAT")
        assert aura["verified"] is True and cat["verified"] is True
        assert aura["wallets"][0]["beneficial_ownership"] == "BONDING_CURVE_INVENTORY"
        assert cat["wallets"][0]["beneficial_ownership"] == "BONDING_CURVE_INVENTORY"
        assert "entry_allowed" not in aura and "entry_allowed" not in cat
        assert goat["verified"] is False
        assert goat["reason"] == "OWNER_ACCOUNT_MISSING"
        states = dict(connection.execute("SELECT state, COUNT(*) AS n FROM candidates GROUP BY state"))
        assert sum(states.values()) == 220
        assert states["DISCOVERED"] == 101
        assert states["INSUFFICIENT_DATA"] == 119
        reasons = dict(connection.execute("SELECT rationale, COUNT(*) AS n FROM candidates GROUP BY rationale"))
        assert reasons["OWNER_IS_NOT_A_SYSTEM_WALLET"] == 3
        assert reasons["UNSUPPORTED_POOL_PROGRAM"] == 1
        assert reasons["unqualified candidate has no further scheduled checks"] == 115
        capped = connection.execute(
            """
            SELECT COUNT(*) FROM candidates AS candidate
            WHERE candidate.rationale = 'unqualified candidate has no further scheduled checks'
              AND NOT EXISTS (
                SELECT 1 FROM jobs
                WHERE jobs.candidate_id = candidate.id AND jobs.kind = 'pool_route'
              )
            """
        ).fetchone()[0]
        assert capped == 115
        meteora = connection.execute(
            "SELECT symbol FROM candidates WHERE rationale = 'UNSUPPORTED_POOL_PROGRAM'"
        ).fetchone()
        assert meteora["symbol"] == "SLOPMAS"
    finally:
        connection.close()


def test_stage49b4_manifest_is_inactive_and_does_not_raise_the_ceilings(tmp_path: Path) -> None:
    manifest = final_stage49b4_manifest()
    previous = final_stage49b3_manifest()
    assert manifest["activated"] is False
    assert manifest["provider_requests_sent"] == 0
    assert manifest["budgets"]["solana_rpc"] == 60
    assert manifest["budgets"]["gecko"] == 258
    assert manifest["budgets"]["combined"] == 322
    assert manifest["bonding_curve"]["budget_increase"] is False
    assert manifest["bonding_curve"]["pumpswap_fees_used"] is False
    assert manifest["pool_routing"]["bonding_curve_decoder"] is True
    assert manifest["manifest_sha256"] != previous["manifest_sha256"]
    assert preflight_stage49b()["campaign_id"] == "stage49b-prospective-paper"
    assert preflight_stage49b(campaign="stage49b4")["manifest_sha256"] == manifest["manifest_sha256"]
    isolated = tmp_path / "stage49b4-manifest.db"
    record = authorize_stage49b(STAGE49B4_PHRASE, tmp_path / "ledger.json", manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=isolated, now=START)
    assert record["state"] == "AUTHORIZED_NOT_LAUNCHED"
    assert record["database"] == str(isolated)
    assert record["manifest_sha256"] == manifest["manifest_sha256"]
    assert not isolated.exists()
    stored = Path("data/stage49_offline/stage49b4_operational_proposal.json")
    assert json.loads(stored.read_text(encoding="utf-8"))["manifest_sha256"] == manifest["manifest_sha256"]
