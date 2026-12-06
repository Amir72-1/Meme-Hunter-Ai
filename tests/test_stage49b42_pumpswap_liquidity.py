"""PumpSwap verified-vault entry gate. PAPER_ONLY. No provider calls."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, encode_pumpswap_pool
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49_paper import classify_liquidity
from app.services.stage49a4_runner import (
    GenuineCampaignProvider,
    ProspectiveRunner,
    assess_observation,
    campaign_request_permitted,
    reconcile_portfolio,
    verified_entry_liquidity,
)
from app.services.stage49b1_qualification import rpc_configuration_capacity
from app.services.stage49b_launcher import (
    STAGE49B4_PHRASE,
    authorize_stage49b,
    final_stage49b4_manifest,
    launch_operator_campaign,
    preflight_stage49b,
)
from tests.test_stage49b1_qualification import (
    BASE_VAULT,
    GOOD_MINT,
    GOOD_POOL,
    HOLDER,
    QUOTE_VAULT,
    WALLET,
    _account,
    _fee_bytes,
    _included,
    _mint,
    _parsed_holder,
    _pool_row,
    _rpc_value,
    _token_account,
    _trade,
)
from app.services.pumpswap_feeconfig_layout import PUMP_FEE_PROGRAM_ID
from app.services.stage49b1_reliability import TOKEN_PROGRAM

START = datetime(2026, 12, 5, tzinfo=timezone.utc)
FULL_QUOTE = 200_000_000_000
BELOW_QUOTE = 4_500_000_000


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
        "provider_reserve_usd": "550",
        "vault_reserve_usd": "450",
    }
    snapshot.update(overrides)
    return snapshot


def _observation(price: str, **overrides):
    payload = {
        "mint": GOOD_MINT,
        "pool": GOOD_POOL,
        "symbol": "GOOD",
        "price_usd": price,
        "reserve_usd": "550",
        "transactions": {"m5": {"buys": 8, "sells": 3, "buyers": 6, "sellers": 2}},
        "security_available": True,
        "identity_verified": True,
        "owners_verified": True,
        "costs_known": True,
        "mint_authority": "VERIFIED_REVOKED",
        "freeze_authority": "VERIFIED_REVOKED",
        "liquidity_withdraw_authority": "VERIFIED_REVOKED",
        "supply": "100",
        "accounts": [
            {"token_account": f"acct-{index}", "owner": f"wallet-{index}", "owner_verified": True, "share": "0.02", "amount": "2"}
            for index in range(5)
        ],
        "liquidity": _flags(),
        "evidence_records": {"protocol": "pumpswap", "pool": GOOD_POOL},
    }
    payload.update(overrides)
    return payload


def _decide(**liquidity):
    current = _observation("1.25", liquidity=_flags(**liquidity), reserve_usd=liquidity.get("provider_reserve_usd", "550"))
    history = [_observation("1.00", liquidity=current["liquidity"], reserve_usd=current["reserve_usd"]), current]
    gate = verified_entry_liquidity(current, "balanced")
    mock = assess_observation(history, current, "balanced", "mock")
    genuine = assess_observation(history, {**current, "costs_known": False}, "balanced", "genuine")
    return gate, mock, genuine


def test_published_reserve_cannot_authorize_a_short_verified_vault() -> None:
    short, mock, genuine = _decide(provider_reserve_usd="550", vault_reserve_usd="450")
    almost, almost_mock, _almost_genuine = _decide(provider_reserve_usd="550", vault_reserve_usd="499.999999")
    exact, exact_mock, _exact_genuine = _decide(provider_reserve_usd="550", vault_reserve_usd="500")
    clear, clear_mock, _clear_genuine = _decide(provider_reserve_usd="600", vault_reserve_usd="550")
    published_short, _, _ = _decide(provider_reserve_usd="450", vault_reserve_usd="550")
    discrepancy = classify_liquidity(_flags(provider_reserve_usd="550", vault_reserve_usd="400"))
    assert short["passes"] is False
    assert short["reason"] == "verified liquidity is below the strategy threshold"
    assert short["source"] == "verified_vault"
    assert mock["entry_allowed"] is False
    assert mock["rationale"] == "verified liquidity is below the strategy threshold"
    assert genuine["entry_allowed"] is False
    assert genuine["rationale"] == "verified liquidity is below the strategy threshold"
    assert almost["passes"] is False
    assert almost_mock["rationale"] == "verified liquidity is below the strategy threshold"
    assert Decimal(exact["amount"]) == Decimal("500")
    assert exact["passes"] is True
    assert exact_mock["rationale"] != "verified liquidity is below the strategy threshold"
    assert clear["passes"] is True
    assert clear_mock["rationale"] != "verified liquidity is below the strategy threshold"
    assert published_short["passes"] is False
    assert published_short["reason"] == "published reserve is below the strategy threshold"
    assert discrepancy["classification"] == "LIQUIDITY_DISCREPANCY"
    assert discrepancy["disagreement"] is True
    wide, wide_mock, _wide_genuine = _decide(provider_reserve_usd="550", vault_reserve_usd="400")
    assert wide["reason"] == "LIQUIDITY_DISCREPANCY"
    assert wide_mock["rationale"] == "LIQUIDITY_DISCREPANCY"


def test_missing_stale_and_zero_verified_liquidity_block_without_using_the_published_reserve() -> None:
    missing, missing_mock, _ = _decide(vault_reserve_usd=None, reserve_valuation_supported=False)
    stale, stale_mock, _ = _decide(timestamps_compatible=False, provider_reserve_usd="20000", vault_reserve_usd="20000")
    zero, zero_mock, _ = _decide(provider_reserve_usd="550", vault_reserve_usd="0")
    absent = verified_entry_liquidity({"evidence_records": {"protocol": "pumpswap"}, "reserve_usd": "20000"}, "balanced")
    assert missing["passes"] is False
    assert missing["reason"] == "verified liquidity is missing"
    assert missing_mock["entry_allowed"] is False
    assert missing_mock["rationale"] == "verified liquidity is missing"
    assert stale["reason"] == "stale verified liquidity"
    assert stale_mock["rationale"] == "stale verified liquidity"
    assert zero["reason"] == "verified liquidity is zero"
    assert zero_mock["rationale"] == "verified liquidity is zero"
    assert absent["passes"] is False
    assert absent["reason"] == "verified liquidity is missing"


def test_profile_thresholds_use_the_verified_vault() -> None:
    payload = {"evidence_records": {"protocol": "pumpswap"}, "reserve_usd": "500", "liquidity": _flags(provider_reserve_usd="500", vault_reserve_usd="500")}
    assert verified_entry_liquidity(payload, "conservative")["passes"] is False
    assert verified_entry_liquidity({**payload, "reserve_usd": "100", "liquidity": _flags(provider_reserve_usd="100", vault_reserve_usd="100")}, "aggressive")["passes"] is True
    assert verified_entry_liquidity({**payload, "reserve_usd": "5000", "liquidity": _flags(provider_reserve_usd="5000", vault_reserve_usd="5000")}, "conservative")["passes"] is True


class VaultGate:
    """Synthetic PumpSwap responses. GeckoTerminal reserve stays at the discovery figure."""

    def __init__(self, mode: str, published: str = "20000") -> None:
        self.mode = mode
        self.published = published
        self.now = START
        self.discoveries = 0
        self.vault_reads = 0

    def _amount(self) -> int:
        elapsed = (self.now - START).total_seconds()
        if self.mode == "drop_before_entry":
            self.vault_reads += 1
            return FULL_QUOTE if self.vault_reads == 1 else BELOW_QUOTE
        if self.mode == "drop_after_entry" and elapsed >= 900:
            return BELOW_QUOTE
        if self.mode == "collapse_after_entry" and elapsed >= 900:
            return 1
        if self.mode == "short":
            return BELOW_QUOTE
        return FULL_QUOTE

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        assert spec.get("rpc_method") not in {"sendTransaction", "simulateTransaction", "signTransaction"}
        if spec.get("provider") == "news_rss":
            return {"status": 200, "headers": {}, "body": {"text": "<rss><channel></channel></rss>"}}
        endpoint = str(spec.get("endpoint") or "")
        if "token_price" in endpoint:
            return {"status": 200, "headers": {}, "body": {"data": {"attributes": {"token_prices": {"So11111111111111111111111111111111111111112": "100"}}}}}
        if "new_pools" in endpoint:
            self.discoveries += 1
            if self.discoveries == 1:
                return {
                    "status": 200,
                    "headers": {},
                    "body": {
                        "data": [_pool_row(GOOD_MINT, GOOD_POOL, "GOOD", 1.25, float(self.published), activity=True, when=self.now)],
                        "included": _included(),
                    },
                }
            return {"status": 200, "headers": {}, "body": {"data": []}}
        if endpoint.endswith("/trades"):
            elapsed = (self.now - START).total_seconds()
            price = 1.25 if elapsed < 1020 else 0.9
            return {"status": 200, "headers": {}, "body": {"data": [_trade(GOOD_MINT, price, self.now, f"vault-{self.mode}-{int(elapsed)}")]}}
        method = spec.get("rpc_method")
        params = spec.get("params") if isinstance(spec.get("params"), list) else []
        if method == "getAccountInfo":
            target = params[0] if params else ""
            if target == GOOD_POOL:
                encoded = encode_pumpswap_pool(base_mint=GOOD_MINT, quote_mint="So11111111111111111111111111111111111111112", base_vault=BASE_VAULT, quote_vault=QUOTE_VAULT, creator=WALLET)
                return _rpc_value(_account(PUMPSWAP_PROGRAM, encoded))
            return _rpc_value(_account(TOKEN_PROGRAM, _mint()))
        if method == "getTokenLargestAccounts":
            return _rpc_value([{"address": HOLDER, "amount": "20000", "decimals": 6}])
        if method == "getMultipleAccounts":
            addresses = params[0] if params and isinstance(params[0], list) else []
            if self.mode == "missing" and BASE_VAULT in addresses:
                return _rpc_value([None, None])
            if BASE_VAULT in addresses:
                return _rpc_value([
                    _account(TOKEN_PROGRAM, _token_account(GOOD_MINT, GOOD_POOL, 1)),
                    _account(TOKEN_PROGRAM, _token_account("So11111111111111111111111111111111111111112", GOOD_POOL, self._amount())),
                ])
            if HOLDER in addresses:
                return _rpc_value([_parsed_holder()])
            if addresses and addresses[0] != WALLET:
                fee = _account(PUMP_FEE_PROGRAM_ID, _fee_bytes())
                return _rpc_value([fee for _ in addresses])
            system = {"executable": False, "owner": "11111111111111111111111111111111", "lamports": 1, "data": ["", "base64"]}
            return _rpc_value([system for _ in addresses])
        if method == "getBlockTime":
            age = 120 if self.mode == "stale" else 5
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": int(self.now.timestamp()) - age}}
        if method == "getRecentPrioritizationFees":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 1}, "value": [{"slot": 1, "prioritizationFee": 0}, {"slot": 2, "prioritizationFee": 0}]}}}
        if method == "getMinimumBalanceForRentExemption":
            return {"status": 200, "headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "result": 1488440}}
        return {"status": 500, "headers": {}, "body": {"error": "unhandled fixture"}}


def _run(tmp_path: Path, name: str, mode: str, ticks: int, published: str = "20000") -> dict:
    database = tmp_path / name
    manifest = final_stage49b4_manifest()
    authorize_stage49b(STAGE49B4_PHRASE, tmp_path / f"{name}.json", manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = VaultGate(mode, published)
    launch_operator_campaign(
        phrase=STAGE49B4_PHRASE,
        manifest_hash=manifest["manifest_sha256"],
        confirm_launch=True,
        database=database,
        ledger_path=tmp_path / f"{name}.json",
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
    candidate = connection.execute("SELECT state, evidence_json FROM candidates").fetchone()
    orders = [row["side"] for row in connection.execute("SELECT side FROM orders ORDER BY id")]
    position = connection.execute("SELECT status FROM positions ORDER BY id DESC").fetchone()
    connection.close()
    evidence = json.loads(candidate["evidence_json"]) if candidate else {}
    vaults = evidence.get("vaults") if isinstance(evidence.get("vaults"), list) else []
    quote = next((row.get("amount") for row in vaults if isinstance(row, dict) and row.get("role") == "quote"), None)
    return {
        "database": database,
        "state": None if candidate is None else candidate["state"],
        "rationales": rationales,
        "orders": orders,
        "position": None if position is None else position["status"],
        "quote_amount": quote,
        "protocol": evidence.get("protocol"),
    }


def test_launcher_rejects_a_short_vault_and_a_pre_entry_drop(tmp_path: Path) -> None:
    short = _run(tmp_path, "short.db", "short", 100, "550")
    dropped = _run(tmp_path, "dropped.db", "drop_before_entry", 120)
    assert short["orders"] == []
    assert "verified liquidity is below the strategy threshold" in short["rationales"]
    assert dropped["orders"] == []
    assert str(dropped["quote_amount"]) == str(BELOW_QUOTE)
    assert "LIQUIDITY_DISCREPANCY" in dropped["rationales"] or "verified liquidity is below the strategy threshold" in dropped["rationales"]


def test_launcher_sells_below_the_entry_threshold_and_holds_an_unfunded_exit(tmp_path: Path) -> None:
    protected = _run(tmp_path, "protected.db", "drop_after_entry", 160)
    unresolved = _run(tmp_path, "unresolved.db", "collapse_after_entry", 160)
    assert protected["orders"] == ["BUY", "SELL"]
    assert protected["state"] == "POSITION_CLOSED"
    assert unresolved["orders"] == ["BUY"]
    assert unresolved["state"] == "EXIT_PENDING"
    assert unresolved["position"] == "EXIT_PENDING"


def test_launcher_round_trip_reconciles(tmp_path: Path) -> None:
    completed = _run(tmp_path, "round.db", "static", 160)
    assert completed["orders"] == ["BUY", "SELL"]
    assert completed["protocol"] == "pumpswap"
    book = reconcile_portfolio(completed["database"])
    assert book["closed_book_reconciles"] is True
    assert book["difference_explained_by_entry_cost"] is True
    assert Decimal(book["ending_cash"]) == Decimal(book["starting_cash"]) + Decimal(book["net_realized_pnl"]) - Decimal(book["entry_costs"]) + Decimal(book["recoverable_rent"]) - Decimal(book["failed_attempt_costs"])
    assert Decimal(book["unexplained_difference"]) == Decimal(book["entry_costs"])


def test_capacity_and_inactive_preflight_keep_the_approved_ceilings() -> None:
    capacity = rpc_configuration_capacity(60)
    manifest = final_stage49b4_manifest()
    preflight = preflight_stage49b(campaign="stage49b4")
    assert capacity["complete_qualifications"] == 3
    assert capacity["exit_reserve_spent_on_new_candidates"] is False
    assert manifest["budgets"] == {"gecko": 258, "solana_rpc": 60, "news_rss": 4, "social": 0, "combined": 322}
    assert manifest["pumpswap_liquidity"]["published_reserve_authorizes_entry_alone"] is False
    assert manifest["activated"] is False
    assert preflight["campaign_id"] == "stage49b4-prospective-paper"
    assert preflight["manifest_sha256"] == manifest["manifest_sha256"]
    assert preflight["genuine_launch"] is False
    assert preflight["provider_requests_sent"] == 0
