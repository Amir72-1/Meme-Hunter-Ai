"""Synthetic bonding-curve liquidity gate. PAPER_ONLY. No provider calls."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from app.services.pump_bonding_curve import (
    DEFAULT_PUBKEY,
    PUMP_BONDING_CURVE_PROGRAM,
    bonding_curve_pda,
    encode_bonding_curve,
)
from app.services.pumpswap_feeconfig_layout import PUMP_FEE_PROGRAM_ID, encode_fee_config
from app.services.pumpswap_sdk_reference import SdkFeeTier, SdkFees, WSOL_MINT
from app.services.solana_pda import b58decode, b58encode
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49_paper import classify_liquidity
from app.services.stage49a4_runner import (
    GenuineCampaignProvider,
    ProspectiveRunner,
    campaign_request_permitted,
    reconcile_portfolio,
    verified_entry_liquidity,
)
from app.services.stage49b1_qualification import rpc_configuration_capacity
from app.services.stage49b1_reliability import TOKEN_PROGRAM
from app.services.stage49b_launcher import (
    STAGE49B4_PHRASE,
    authorize_stage49b,
    final_stage49b4_manifest,
    launch_operator_campaign,
)

START = datetime(2026, 12, 5, tzinfo=timezone.utc)
MINT = b58encode(bytes([61]) * 32)
POOL = bonding_curve_pda(MINT)
HOLDER = b58encode(bytes([17]) * 32)
WALLET = b58encode(bytes([18]) * 32)
ADMIN = b58encode(bytes([19]) * 32)
REAL_TOKEN = 700_000_000_000_000
LAMPORTS_PER_SOL = 1_000_000_000


def _b64(raw: bytes) -> list[str]:
    import base64

    return [base64.b64encode(raw).decode("ascii"), "base64"]


def _account(owner: str, data: bytes, lamports: int = 1) -> dict:
    return {"owner": owner, "executable": False, "lamports": lamports, "data": _b64(data)}


def _mint() -> bytes:
    raw = bytearray(82)
    raw[36:44] = (1_000_000).to_bytes(8, "little")
    raw[44] = 6
    raw[45] = 1
    return bytes(raw)


def _token_account(amount: int) -> bytes:
    raw = bytearray(165)
    raw[0:32] = b58decode(MINT)
    raw[32:64] = b58decode(POOL)
    raw[64:72] = int(amount).to_bytes(8, "little")
    return bytes(raw)


def _curve(real_quote: int) -> dict:
    raw = encode_bonding_curve(
        virtual_token_reserves=1_000_000_000_000_000,
        virtual_quote_reserves=30_000_000_000,
        real_token_reserves=REAL_TOKEN,
        real_quote_reserves=real_quote,
        token_total_supply=1_000_000_000_000_000,
        creator=DEFAULT_PUBKEY,
    )
    return _account(PUMP_BONDING_CURVE_PROGRAM, raw, lamports=max(real_quote, 0) + 2_000_000)


def _fee() -> dict:
    raw = encode_fee_config(admin=ADMIN, flat_fees=SdkFees(25, 5, 0), fee_tiers=[SdkFeeTier(0, SdkFees(25, 5, 0))])
    return _account(PUMP_FEE_PROGRAM_ID, raw)


def _rpc(value) -> dict:
    return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 9}, "value": value}}}


class CurveGate:
    """Synthetic responses. GeckoTerminal reserve stays $20,000 in every case."""

    def __init__(self, mode: str, real_quote: int) -> None:
        self.mode = mode
        self.real_quote = real_quote
        self.now = START
        self.discoveries = 0
        self.pool_reads = 0

    def _quote(self, *, vault_read: bool) -> int:
        elapsed = (self.now - START).total_seconds()
        if self.mode == "drop_before_entry" and vault_read:
            self.pool_reads += 1
            return 6 * LAMPORTS_PER_SOL if self.pool_reads == 1 else LAMPORTS_PER_SOL
        if self.mode == "drop_after_entry" and elapsed >= 700:
            return LAMPORTS_PER_SOL
        if self.mode == "collapse_after_entry" and elapsed >= 700:
            return 1
        return self.real_quote

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        assert spec.get("rpc_method") not in {"sendTransaction", "simulateTransaction", "signTransaction"}
        if spec.get("provider") == "news_rss":
            return {"status": 200, "headers": {}, "body": {"text": "<rss><channel></channel></rss>"}}
        endpoint = str(spec.get("endpoint") or "")
        if "token_price" in endpoint:
            return {"status": 200, "headers": {}, "body": {"data": {"attributes": {"token_prices": {WSOL_MINT: "100"}}}}}
        if "new_pools" in endpoint:
            self.discoveries += 1
            if self.discoveries == 1:
                row = {
                    "id": f"solana_{POOL}",
                    "type": "pool",
                    "attributes": {
                        "address": POOL,
                        "base_token_price_usd": "1.25",
                        "reserve_in_usd": "20000",
                        "pool_created_at": "2026-12-05T00:00:00Z",
                        "transactions": {"m5": {"buys": 8, "sells": 3, "buyers": 6, "sellers": 2}},
                    },
                    "relationships": {
                        "base_token": {"data": {"id": f"solana_{MINT}", "type": "token"}},
                        "quote_token": {"data": {"id": f"solana_{WSOL_MINT}", "type": "token"}},
                        "dex": {"data": {"id": "dex", "type": "dex"}},
                    },
                }
                included = [
                    {"id": f"solana_{MINT}", "type": "token", "attributes": {"address": MINT, "symbol": "CURVE", "name": "CURVE"}},
                    {"id": f"solana_{WSOL_MINT}", "type": "token", "attributes": {"address": WSOL_MINT, "symbol": "SOL"}},
                    {"id": "dex", "type": "dex", "attributes": {"name": "PumpSwap"}},
                ]
                return {"status": 200, "headers": {}, "body": {"data": [row], "included": included}}
            return {"status": 200, "headers": {}, "body": {"data": []}}
        if endpoint.endswith("/trades"):
            elapsed = (self.now - START).total_seconds()
            price = "1.25" if elapsed < 780 else "0.9"
            trade_id = f"curve-{self.mode}-{int(elapsed)}"
            return {
                "status": 200,
                "headers": {},
                "body": {
                    "data": [
                        {
                            "id": trade_id,
                            "type": "trade",
                            "attributes": {
                                "block_timestamp": self.now.isoformat(),
                                "tx_hash": "sig",
                                "kind": "buy",
                                "from_token_address": WSOL_MINT,
                                "to_token_address": MINT,
                                "price_from_in_usd": "100",
                                "price_to_in_usd": price,
                                "is_anomalous": False,
                            },
                            "relationships": {"pool": {"data": {"id": f"solana_{POOL}"}}},
                        }
                    ]
                },
            }
        method = spec.get("rpc_method")
        params = spec.get("params") if isinstance(spec.get("params"), list) else []
        if method == "getAccountInfo":
            target = params[0] if params else ""
            if target == POOL:
                return _rpc(_curve(self._quote(vault_read=False)))
            if target == MINT:
                return _rpc(_account(TOKEN_PROGRAM, _mint()))
            return _rpc(None)
        if method == "getTokenLargestAccounts":
            return _rpc([{"address": HOLDER, "amount": "20000", "decimals": 6}])
        if method == "getMultipleAccounts":
            addresses = params[0] if params and isinstance(params[0], list) else []
            if self.mode == "missing" and POOL in addresses:
                return _rpc([None, None])
            if POOL in addresses:
                quote = self._quote(vault_read=True)
                return _rpc([_account(TOKEN_PROGRAM, _token_account(REAL_TOKEN)), _curve(quote)])
            fees = ["ignored"]
            from app.services.stage49b1_qualification import qualification_plan

            fees = qualification_plan()["fee_accounts"]
            if addresses and addresses[0] == fees[0]:
                fee = _fee()
                return _rpc([fee, fee])
            if HOLDER in addresses:
                parsed = {
                    "owner": TOKEN_PROGRAM,
                    "executable": False,
                    "lamports": 1,
                    "data": {"program": "spl-token", "parsed": {"type": "account", "info": {"mint": MINT, "owner": WALLET, "tokenAmount": {"amount": "20000", "decimals": 6}}}},
                }
                return _rpc([parsed for _ in addresses])
            system = {"executable": False, "owner": "11111111111111111111111111111111", "lamports": 1, "data": ["", "base64"]}
            return _rpc([system for _ in addresses])
        if method == "getBlockTime":
            age = 120 if self.mode == "stale" else 5
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": int(self.now.timestamp()) - age}}
        if method == "getRecentPrioritizationFees":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 1}, "value": [{"slot": 1, "prioritizationFee": 0}, {"slot": 2, "prioritizationFee": 0}]}}}
        if method == "getMinimumBalanceForRentExemption":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": 1488440}}
        return {"status": 500, "headers": {}, "body": {"error": "unhandled fixture"}}


def _run(tmp_path: Path, name: str, mode: str, real_quote: int, ticks: int) -> dict:
    database = tmp_path / name
    ledger = tmp_path / f"{name}.json"
    manifest = final_stage49b4_manifest()
    authorize_stage49b(STAGE49B4_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = CurveGate(mode, real_quote)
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
    rationales: list[str] = []
    try:
        for _ in range(ticks):
            transport.now = clock
            runner.tick(clock)
            row = runner.connection.execute("SELECT rationale FROM candidates").fetchone()
            if row is not None:
                rationales.append(str(row["rationale"]))
            clock += timedelta(seconds=12)
    finally:
        runner.close()
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    candidate = connection.execute("SELECT state, rationale, evidence_json FROM candidates").fetchone()
    evidence = json.loads(candidate["evidence_json"]) if candidate else {}
    orders = [row["side"] for row in connection.execute("SELECT side FROM orders ORDER BY id")]
    position = connection.execute("SELECT status FROM positions ORDER BY id DESC").fetchone()
    budgets = {row["provider"]: row["maximum"] for row in connection.execute("SELECT provider, maximum FROM budgets")}
    connection.close()
    curve = evidence.get("bonding_curve") if isinstance(evidence.get("bonding_curve"), dict) else {}
    return {
        "database": database,
        "state": None if candidate is None else candidate["state"],
        "rationale": None if candidate is None else candidate["rationale"],
        "rationales": rationales,
        "orders": orders,
        "position": None if position is None else position["status"],
        "qualification": (evidence.get("qualification") or {}).get("status"),
        "real_quote": curve.get("real_quote_reserves"),
        "budgets": budgets,
    }


def _flags(**overrides):
    snapshot = {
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
    snapshot.update(overrides)
    return snapshot


def test_gecko_reserve_does_not_authorize_a_bonding_curve_entry() -> None:
    payload = {
        "evidence_records": {"protocol": "pump_fun_bonding_curve"},
        "reserve_usd": "20000",
        "liquidity": _flags(provider_reserve_is_not_real_liquidity=True, vault_reserve_usd="100"),
    }
    balanced = verified_entry_liquidity(payload, "balanced")
    conservative = verified_entry_liquidity({**payload, "liquidity": _flags(provider_reserve_is_not_real_liquidity=True, vault_reserve_usd="500")}, "conservative")
    aggressive = verified_entry_liquidity({**payload, "liquidity": _flags(provider_reserve_is_not_real_liquidity=True, vault_reserve_usd="100")}, "aggressive")
    assert balanced["passes"] is False
    assert balanced["reason"] == "verified real liquidity is below the strategy threshold"
    assert conservative["passes"] is False
    assert aggressive["passes"] is True
    pumpswap = classify_liquidity(_flags(provider_reserve_usd="20000", vault_reserve_usd="100"))
    assert pumpswap["disagreement"] is True
    assert pumpswap["classification"] == "LIQUIDITY_DISCREPANCY"
    curve = classify_liquidity(_flags(provider_reserve_is_not_real_liquidity=True, provider_reserve_usd="20000", vault_reserve_usd="100"))
    assert curve["reserve_measures_comparable"] is False
    assert curve["external_reserve_authorizes_entry"] is False
    assert curve["disagreement"] is False


def test_launcher_rejects_real_liquidity_at_or_below_the_boundary(tmp_path: Path) -> None:
    below = _run(tmp_path, "one-sol.db", "static", LAMPORTS_PER_SOL, 100)
    almost = _run(tmp_path, "almost.db", "static", 4_999_999_990, 100)
    missing = _run(tmp_path, "missing.db", "missing", LAMPORTS_PER_SOL, 80)
    stale = _run(tmp_path, "stale.db", "stale", 6 * LAMPORTS_PER_SOL, 100)
    zero = _run(tmp_path, "zero.db", "static", 0, 100)
    dropped = _run(tmp_path, "dropped.db", "drop_before_entry", 6 * LAMPORTS_PER_SOL, 100)
    for result in (below, almost, missing, stale, zero, dropped):
        assert result["orders"] == []
        assert result["budgets"]["solana_rpc"] == 60
    assert "verified real liquidity is below the strategy threshold" in below["rationales"]
    assert "verified real liquidity is below the strategy threshold" in almost["rationales"]
    assert "stale verified real liquidity" in stale["rationales"]
    assert "verified real liquidity is zero" in zero["rationales"]
    assert "verified real liquidity is below the strategy threshold" in dropped["rationales"]
    assert below["real_quote"] == LAMPORTS_PER_SOL
    assert almost["real_quote"] == 4_999_999_990
    assert zero["real_quote"] == 0
    assert dropped["real_quote"] == LAMPORTS_PER_SOL
    assert missing["qualification"] != "COMPLETE"


def test_exact_threshold_and_above_threshold_round_trip(tmp_path: Path) -> None:
    exact = _run(tmp_path, "exact.db", "static", 5 * LAMPORTS_PER_SOL, 100)
    assert exact["orders"][:1] == ["BUY"]
    assert "verified real liquidity is below the strategy threshold" not in exact["rationales"]
    completed = _run(tmp_path, "round.db", "static", 6 * LAMPORTS_PER_SOL, 160)
    assert completed["orders"] == ["BUY", "SELL"]
    assert completed["state"] == "POSITION_CLOSED"
    book = reconcile_portfolio(completed["database"])
    assert book["closed_book_reconciles"] is True
    assert book["difference_explained_by_entry_cost"] is True
    assert Decimal(book["ending_cash"]) == Decimal(book["starting_cash"]) + Decimal(book["net_realized_pnl"]) - Decimal(book["entry_costs"]) + Decimal(book["recoverable_rent"]) - Decimal(book["failed_attempt_costs"])
    assert Decimal(book["unexplained_difference"]) == Decimal(book["entry_costs"])


def test_open_position_can_exit_below_the_entry_threshold_and_holds_when_the_exit_is_not_executable(tmp_path: Path) -> None:
    protected = _run(tmp_path, "protected.db", "drop_after_entry", 6 * LAMPORTS_PER_SOL, 160)
    unresolved = _run(tmp_path, "unresolved.db", "collapse_after_entry", 6 * LAMPORTS_PER_SOL, 160)
    assert protected["orders"] == ["BUY", "SELL"]
    assert protected["state"] == "POSITION_CLOSED"
    assert unresolved["orders"] == ["BUY"]
    assert unresolved["state"] == "EXIT_PENDING"
    assert unresolved["position"] == "EXIT_PENDING"


def test_capacity_and_preflight_keep_the_approved_ceilings() -> None:
    capacity = rpc_configuration_capacity(60)
    preflight = __import__("app.services.stage49b_launcher", fromlist=["preflight_stage49b"]).preflight_stage49b(campaign="stage49b4")
    manifest = final_stage49b4_manifest()
    assert capacity["complete_qualifications"] == 3
    assert capacity["exit_reserve_spent_on_new_candidates"] is False
    assert capacity["exit_reserve_rpc"] == 8
    assert manifest["budgets"]["combined"] == 322
    assert manifest["bonding_curve"]["gecko_reserve_authorizes_entry"] is False
    assert manifest["activated"] is False
    assert preflight["campaign_id"] == "stage49b4-prospective-paper"
    assert preflight["manifest_sha256"] == manifest["manifest_sha256"]
