import base64
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services.solana_pda import b58encode
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage49a4_runner import ProspectiveRunner, campaign_request_permitted
from app.services.stage49b1_reliability import (
    TOKEN_2022_PROGRAM,
    TOKEN_PROGRAM,
    classify_retrieved_observation,
    decode_base64_mint,
    mint_evidence_from_rpc,
    rpc_allows_holder_sample,
)
from app.services.stage49b_launcher import (
    AUTHORIZATION_PHRASE,
    STAGE49B1_PHRASE,
    authorize_stage49b,
    emergency_stop_stage49b,
    final_stage49b1_manifest,
    final_stage49b_manifest,
    launch_operator_campaign,
    run_campaign_ticks,
)

START = datetime(2026, 12, 4, 18, 48, 27, tzinfo=timezone.utc)
SULLY_MINT = "EobAPiG8qBnVNZ1SEaXdXhaH4DeCyb6W8V36wrRqpump"
SULLY_POOL = "8qsa6Rn3DauG45dti2g3qjiGBdKzCcczMPBXNaxh6Wd6"
SULLY_FIRST_PRICE = 1.8110669292081593e-06
SULLY_SECOND_PRICE = 9.183636457323461e-07
WSOL = "So11111111111111111111111111111111111111112"


def _pool(mint: str, pool: str, symbol: str, price: float | None, reserve: str | None) -> dict:
    attributes = {"address": pool, "pool_created_at": "2026-12-04T18:00:00Z"}
    if price is not None:
        attributes["base_token_price_usd"] = price
    if reserve is not None:
        attributes["reserve_in_usd"] = reserve
    return {
        "data": [
            {
                "id": f"solana_{pool}",
                "type": "pool",
                "attributes": attributes,
                "relationships": {
                    "base_token": {"data": {"id": f"solana_{mint}", "type": "token"}},
                    "quote_token": {"data": {"id": f"solana_{WSOL}", "type": "token"}},
                    "dex": {"data": {"id": "dex", "type": "dex"}},
                },
            }
        ],
        "included": [
            {"id": f"solana_{mint}", "type": "token", "attributes": {"address": mint, "name": symbol, "symbol": symbol}},
            {"id": f"solana_{WSOL}", "type": "token", "attributes": {"address": WSOL, "symbol": "SOL"}},
            {"id": "dex", "type": "dex", "attributes": {"name": "Test"}},
        ],
    }


def _mint_account(*, present: bool = False, owner: str = TOKEN_PROGRAM) -> bytes:
    raw = bytearray(82)
    raw[0:4] = (1 if present else 0).to_bytes(4, "little")
    if present:
        raw[4:36] = bytes([4]) * 32
    raw[36:44] = (1_000_000).to_bytes(8, "little")
    raw[44] = 6
    raw[45] = 1
    raw[46:50] = (0).to_bytes(4, "little")
    if owner == TOKEN_2022_PROGRAM:
        raw.extend((1).to_bytes(2, "little"))
        raw.extend((1).to_bytes(2, "little"))
        raw.extend(b"\x00")
    return bytes(raw)


def _rpc_account(owner: str, data: bytes | None) -> dict:
    value = None if data is None else {"owner": owner, "executable": False, "lamports": 1, "data": [base64.b64encode(data).decode("ascii"), "base64"]}
    return {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 7}, "value": value}}


class ClockHttp:
    def __init__(self) -> None:
        self.specs: list[dict] = []
        self.discoveries = 0
        self.monitors: dict[str, int] = {}

    def __call__(self, spec: dict) -> dict:
        assert campaign_request_permitted(spec)
        assert spec.get("rpc_method") not in {"sendTransaction", "simulateTransaction", "signTransaction"}
        self.specs.append(spec)
        if spec.get("provider") == "news_rss":
            xml = (
                "<rss><channel><item><title>Solana desk note</title>"
                "<link>https://www.coindesk.com/markets/sully-note</link>"
                "<pubDate>Thu, 04 Dec 2026 18:00:00 GMT</pubDate></item></channel></rss>"
            )
            return {"status": 200, "headers": {}, "body": {"text": xml}}
        if spec.get("rpc_method") == "getAccountInfo":
            return {"status": 200, "headers": {}, "body": _rpc_account(TOKEN_PROGRAM, _mint_account())}
        if spec.get("rpc_method") == "getTokenLargestAccounts":
            holder = b58encode(bytes([6]) * 32)
            body = {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 8}, "value": [{"address": holder, "amount": "1000", "decimals": 6}]}}
            return {"status": 200, "headers": {}, "body": body}
        endpoint = str(spec.get("endpoint") or "")
        if "new_pools" in endpoint:
            self.discoveries += 1
            if self.discoveries == 1:
                return {"status": 200, "headers": {}, "body": _pool(SULLY_MINT, SULLY_POOL, "SULLY", SULLY_FIRST_PRICE, None)}
            mint = b58encode(bytes([20 + self.discoveries]) * 32)
            pool = b58encode(bytes([40 + self.discoveries]) * 32)
            return {"status": 200, "headers": {}, "body": _pool(mint, pool, f"T{self.discoveries}", 0.001, "1000")}
        pool = endpoint.rstrip("/").split("/")[-1]
        seen = self.monitors.get(pool, 0) + 1
        self.monitors[pool] = seen
        if pool == SULLY_POOL:
            price = SULLY_SECOND_PRICE if seen == 1 else SULLY_SECOND_PRICE
            reserve = "737.55"
            if seen > 1:
                return {"status": 200, "headers": {}, "body": _pool(SULLY_MINT, SULLY_POOL, "SULLY", SULLY_SECOND_PRICE, reserve)}
            return {"status": 200, "headers": {}, "body": _pool(SULLY_MINT, SULLY_POOL, "SULLY", price, reserve)}
        return {"status": 200, "headers": {}, "body": _pool(b58encode(bytes([9]) * 32), pool, "ALT", 0.002, "1100")}


def test_missing_timestamps_do_not_collapse_the_stored_sully_observations() -> None:
    first = {"mint": SULLY_MINT, "pool": SULLY_POOL, "price_usd": SULLY_FIRST_PRICE, "reserve_usd": "UNKNOWN", "provider_observed_at": None, "http_status": 200}
    second = {"mint": SULLY_MINT, "pool": SULLY_POOL, "price_usd": SULLY_SECOND_PRICE, "reserve_usd": "737.55", "provider_observed_at": None, "http_status": 200}
    assert classify_retrieved_observation(None, first) == "unknown_timestamp"
    assert classify_retrieved_observation(first, second) == "changed_unknown_timestamp"
    assert classify_retrieved_observation(second, dict(second)) == "cached_identical"
    stored = Path("data/stage49a4_offline/prospective.db")
    if stored.is_file():
        connection = sqlite3.connect(f"file:{stored.resolve().as_posix()}?mode=ro", uri=True)
        rows = list(connection.execute("SELECT kind, response_json FROM jobs ORDER BY id"))
        connection.close()
        bodies = [(kind, json.loads(payload)) for kind, payload in rows]
        assert bodies[0][1]["price_usd"] == SULLY_FIRST_PRICE
        assert bodies[2][1]["price_usd"] == SULLY_SECOND_PRICE
        assert bodies[2][1]["reserve_usd"] == 737.55


def test_base64_mint_authorities_are_decoded_and_absence_is_not_assumed() -> None:
    revoked = decode_base64_mint(_mint_account(), TOKEN_PROGRAM)
    assert revoked["decoded"] is True
    assert revoked["mint_authority"] == "VERIFIED_REVOKED"
    assert revoked["freeze_authority"] == "VERIFIED_REVOKED"
    assert revoked["authorities_assumed_revoked"] is False
    present = decode_base64_mint(_mint_account(present=True, owner=TOKEN_2022_PROGRAM), TOKEN_2022_PROGRAM)
    assert present["mint_authority"] == "VERIFIED_PRESENT"
    assert present["token_standard"] == "token-2022"
    assert present["extensions_present"] == ["token2022-type-1"]
    assert present["extension_semantics_decoded"] is False
    foreign = mint_evidence_from_rpc(_rpc_account("11111111111111111111111111111111", _mint_account()))
    assert foreign["decoded"] is False
    assert foreign["reason"] == "ACCOUNT_OWNER_IS_NOT_A_TOKEN_PROGRAM"
    missing = mint_evidence_from_rpc(_rpc_account(TOKEN_PROGRAM, None))
    assert missing["reason"] == "ACCOUNT_NOT_FOUND"
    assert missing["authorities_assumed_revoked"] is False
    assert rpc_allows_holder_sample(29, 0, 0) is True
    assert rpc_allows_holder_sample(29, 20, 0) is False


def test_virtual_clock_campaign_keeps_discovery_and_news_moving(tmp_path: Path) -> None:
    database = tmp_path / "clock.db"
    ledger = tmp_path / "clock.json"
    manifest = final_stage49b_manifest()
    authorize_stage49b(AUTHORIZATION_PHRASE, ledger, manifest["manifest_sha256"], deadline="2026-12-31T00:00:00+00:00", database=database, now=START)
    transport = ClockHttp()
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
    phases = []
    reasons = []
    for _ in range(24):
        status = run_campaign_ticks(database, transport, clock, 1, disk_free=MIN_FREE_DISK_BYTES)
        phases.append(status["scheduler_phase"])
        reasons.append(status["scheduler_reason"])
        clock += timedelta(seconds=300)
    expired = run_campaign_ticks(database, transport, clock, 1, disk_free=MIN_FREE_DISK_BYTES)
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    discover = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'discover' AND status = 'COMPLETED'").fetchone()[0]
    news = connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'news' AND status = 'COMPLETED'").fetchone()[0]
    articles = connection.execute("SELECT COUNT(*) FROM news_articles").fetchone()[0]
    orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    history = json.loads(connection.execute("SELECT history_json FROM candidates WHERE mint = ?", (SULLY_MINT,)).fetchone()[0])
    sully = connection.execute("SELECT state, security_decision FROM candidates WHERE mint = ?", (SULLY_MINT,)).fetchone()
    budgets = {row["provider"]: row["consumed"] for row in connection.execute("SELECT provider, consumed, maximum FROM budgets")}
    maxima = {row["provider"]: row["maximum"] for row in connection.execute("SELECT provider, maximum FROM budgets")}
    candidates = connection.execute("SELECT COUNT(*) FROM candidates").fetchone()[0]
    connection.close()
    market = [row for row in history if row.get("source") == "market"]
    assert len(market) >= 2
    assert {row["observation_class"] for row in market} >= {"unknown_timestamp", "changed_unknown_timestamp"}
    assert all(row["provider_freshness"] == "UNKNOWN" for row in market)
    assert all(row["independent_momentum"] is False for row in market)
    assert all(row["executable_quote"] is False for row in market)
    assert sully["state"] == "INSUFFICIENT_DATA"
    assert discover == 12
    assert news == 4
    assert articles == 1
    assert orders == 0
    assert candidates >= 2
    assert maxima["gecko"] == 258 and budgets["gecko"] <= 258
    assert maxima["solana_rpc"] == 29 and budgets["solana_rpc"] <= 29
    assert budgets["news_rss"] == 4
    assert phases[0] in {"ACTIVE_DISCOVERY", "MONITORING_CANDIDATES"}
    assert "SCHEDULER_STALLED" not in phases
    exhausted = [reason for phase, reason in zip(phases, reasons) if phase == "ALLOWANCE_EXHAUSTED"]
    assert exhausted
    assert all(reason for reason in exhausted)
    assert expired["agent_state"] == "EXPIRED"
    assert expired["scheduler_phase"] == "EXPIRED"
    stopped = emergency_stop_stage49b(database, clock)
    assert stopped["stop_liquidates_positions"] is False


def test_stage49b1_proposal_is_unactivated_and_separate() -> None:
    revised = final_stage49b1_manifest()
    assert revised["activated"] is False
    assert revised["campaign_id"] == "stage49b1-prospective-paper"
    assert revised["budgets"]["combined"] == 291
    assert revised["authorization_phrase"] == STAGE49B1_PHRASE
    assert revised["preserves_sha256"] == [
        final_stage49b_manifest()["manifest_sha256"],
        "df62b18abf98a2e75ec4e949e9b07e804cd712a14acafdc245f3571b22d437ad",
        "a7f934571905bcfadfb01299b6bfc730acbefca71923c79e0671f101539af5f2",
        "e8da9d9925919868e5fcc4244c69a1283961d28f039fc6233c89d5fe8c5cd654",
    ]
    allocation = revised["request_allocation"]
    assert allocation["gecko_total"] == 258
    assert allocation["gecko_liquidity_refreshes"] == 0
    assert allocation["gecko_sol_usd_fill_refreshes"] == 3
    assert allocation["solana_rpc_pre_entry_liquidity"] == 2
    assert allocation["solana_rpc_exit_liquidity"] == 8
    assert allocation["solana_rpc_total"] == 29
    assert allocation["combined"] == 291
    assert allocation["shortfall"] is None
    assert revised["qualification"]["rpc_reads_per_complete_candidate"] == 11
    assert revised["budgets"]["solana_rpc"] == 29
    assert "second complete assessment does not fit" in revised["rpc_limitation"]
    stored = json.loads(Path("data/stage49_offline/stage49b1_operational_proposal.json").read_text(encoding="utf-8"))
    assert stored["manifest_sha256"] == revised["manifest_sha256"]
    assert stored["activated"] is False
    completed = Path("data/stage49b1_offline/prospective.db")
    if completed.exists():
        preserved = sqlite3.connect(completed.resolve().as_uri() + "?mode=ro", uri=True)
        preserved.row_factory = sqlite3.Row
        campaign = preserved.execute("SELECT campaign_id, state, stop_reason FROM campaign WHERE id = 1").fetchone()
        portfolio = preserved.execute("SELECT cash, starting_cash FROM portfolio WHERE id = 1").fetchone()
        preserved.close()
        assert campaign["campaign_id"] == "stage49b1-prospective-paper"
        assert campaign["state"] == "EXPIRED"
        assert campaign["stop_reason"] == "deadline"
        assert portfolio["cash"] == portfolio["starting_cash"]
