"""Qualification slot release. Temporary databases only. No provider calls."""

import json
from pathlib import Path

import pytest

from app.services.solana_pda import b58encode
from app.services.stage47_continuous_agent import MIN_FREE_DISK_BYTES
from app.services.stage47c_reliability import HELIUS_RPC_ORIGIN
from app.services.stage49a4_runner import (
    ProspectiveRunner,
    initialize_campaign,
    qualification_occupies_slot,
)
from app.services.stage49b1_qualification import (
    HELIUS_QUALIFICATION_PACKAGES,
    SYSTEM_PROGRAM,
    classify_holder_owners,
    classify_pool_owner,
)
from tests.test_stage49b1_qualification import START

RELEASE_REASONS = [
    "OWNER_IS_NOT_A_SYSTEM_WALLET",
    "WRONG_PROGRAM",
    "TOKEN2022_EXTENSION_SEMANTICS_NOT_VERIFIED",
    "POOL_LAYOUT_UNSUPPORTED",
    "TRUNCATED_ACCOUNT",
    "UNSUPPORTED_POOL_VERSION",
    "MISSING_DOCUMENTED_TAIL",
    "UNSUPPORTED_BONDING_CURVE_LAYOUT",
    "BONDING_CURVE_COMPLETE",
    "BONDING_CURVE_MIGRATED",
    "UNSUPPORTED_QUOTE_MINT",
    "UNSUPPORTED_QUOTE_VALUATION",
    "BONDING_CURVE_IDENTITY_MISMATCH",
    "BONDING_CURVE_RESERVES_UNUSABLE",
    "UNSUPPORTED_POOL_PROGRAM",
    "BONDING_CURVE_VAULT_MISMATCH",
    "UNSUPPORTED_CONFIG_LAYOUT",
    "FEE_ACCOUNT_ABSENT",
]

OCCUPYING_REASONS = [
    "OWNER_ACCOUNT_MISSING",
    "HOLDER_SAMPLE_MISSING",
    "TOKEN_ACCOUNT_SAMPLE_INCOMPLETE",
    "TOKEN_ACCOUNT_NOT_DECODED",
    "MINT_ACCOUNT_NOT_DECODED",
    "VAULT_BALANCE_UNAVAILABLE",
    "qualification recovery exhausted: TIMEOUT",
    "campaign deadline",
    "INVALID_ACCOUNT_DATA",
    "INSUFFICIENT_REAL_LIQUIDITY",
    "PRIORITY_FEE_UNAVAILABLE",
]


def _runner(tmp_path: Path, name: str) -> ProspectiveRunner:
    database = tmp_path / f"{name}.db"
    initialize_campaign(
        database,
        now=START,
        provider_mode="genuine",
        budgets={"gecko": 258, "solana_rpc": 60, "news_rss": 4},
        solana_rpc_endpoint=HELIUS_RPC_ORIGIN,
    )
    return ProspectiveRunner(database, provider=None, disk_free=MIN_FREE_DISK_BYTES)


def _rank(net_buys: int = 1) -> dict:
    return {
        "score": 45,
        "qualifies_for_rpc": True,
        "tie_break": {
            "reserve_usd": "1000",
            "net_buys": net_buys,
            "buyers": 2,
            "pool_created_at": "2026-12-13T13:26:00Z",
        },
    }


def _insert(runner: ProspectiveRunner, index: int, evidence: dict, *, symbol: str) -> str:
    mint = b58encode(bytes([index]) * 32)
    pool = b58encode(bytes([128 + index]) * 32)
    runner.connection.execute(
        """
        INSERT INTO candidates (
            mint, pool, symbol, state, priority, discovered_at, updated_at, next_deadline,
            history_json, evidence_json, rationale, security_decision, cost_assessment, strategy_version
        ) VALUES (?, ?, ?, 'DISCOVERED', 45, ?, ?, ?, '[]', ?, 'ranked', 'UNKNOWN', 'UNKNOWN', 'stage48-research-v1')
        """,
        (mint, pool, symbol, START.isoformat(), START.isoformat(), START.isoformat(), json.dumps(evidence)),
    )
    return mint


def _qualification(status: str, reason: str | None) -> dict:
    qualification = {"status": status, "step": "owners"}
    if reason is not None:
        qualification["reason"] = reason
    return qualification


def _package_cap(runner: ProspectiveRunner, status: str, reason: str | None) -> str:
    for index in range(3):
        _insert(
            runner,
            10 + index,
            {"rank": _rank(1), "qualification": _qualification(status, reason)},
            symbol=f"HELD{index}",
        )
    return _insert(runner, 40, {"rank": _rank(1)}, symbol="NEXT")


@pytest.mark.parametrize("reason", RELEASE_REASONS)
def test_deterministic_terminal_reasons_release_the_slot_and_stay_blocked(tmp_path: Path, reason: str) -> None:
    runner = _runner(tmp_path, reason[:24])
    try:
        blocked = _insert(
            runner,
            7,
            {"rank": _rank(50), "qualification": _qualification("INCOMPLETE", reason)},
            symbol="BLOCKED",
        )
        for index in range(2):
            _insert(
                runner,
                8 + index,
                {"rank": _rank(1), "qualification": _qualification("INCOMPLETE", reason)},
                symbol=f"HELD{index}",
            )
        nxt = _insert(runner, 40, {"rank": _rank(1)}, symbol="NEXT")
        assert runner._full_packages_begun() == 0
        runner._rank_and_qualify(START)
        routes = runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'").fetchall()
        stored = json.loads(
            runner.connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (blocked,)).fetchone()[0]
        )
        screens = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'mint_screen'").fetchone()[0]
    finally:
        runner.close()
    assert [row["mint"] for row in routes] == [nxt]
    assert stored["qualification"]["status"] == "INCOMPLETE"
    assert stored["qualification"]["reason"] == reason
    assert screens == 0


@pytest.mark.parametrize("reason", ["MINT_AUTHORITY_PRESENT", "DANGEROUS_EXTENSION"])
def test_rejected_security_results_release_the_slot_and_stay_blocked(tmp_path: Path, reason: str) -> None:
    runner = _runner(tmp_path, reason[:24])
    try:
        blocked = _insert(
            runner,
            7,
            {"rank": _rank(50), "qualification": _qualification("REJECTED", reason)},
            symbol="BLOCKED",
        )
        for index in range(2):
            _insert(
                runner,
                8 + index,
                {"rank": _rank(1), "qualification": _qualification("REJECTED", reason)},
                symbol=f"HELD{index}",
            )
        nxt = _insert(runner, 40, {"rank": _rank(1)}, symbol="NEXT")
        assert runner._full_packages_begun() == 0
        runner._rank_and_qualify(START)
        routes = [row["mint"] for row in runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'")]
        stored = json.loads(
            runner.connection.execute("SELECT evidence_json FROM candidates WHERE mint = ?", (blocked,)).fetchone()[0]
        )
    finally:
        runner.close()
    assert routes == [nxt]
    assert stored["qualification"]["status"] == "REJECTED"
    assert stored["qualification"]["reason"] == reason


def test_unapproved_rejected_reasons_keep_all_three_slots(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "rejected-occupy")
    try:
        _package_cap(runner, "REJECTED", "OWNER_ACCOUNT_MISSING")
        assert runner._full_packages_begun() == 3
        runner._rank_and_qualify(START)
        routes = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'pool_route'").fetchone()[0]
        stored = [
            json.loads(row["evidence_json"])["qualification"]
            for row in runner.connection.execute(
                "SELECT evidence_json FROM candidates WHERE symbol LIKE 'HELD%'"
            )
        ]
    finally:
        runner.close()
    assert routes == 0
    assert stored == [{"status": "REJECTED", "step": "owners", "reason": "OWNER_ACCOUNT_MISSING"}] * 3


def test_rejected_slot_release_is_limited_to_two_exact_reasons() -> None:
    assert qualification_occupies_slot({"status": "REJECTED", "reason": "MINT_AUTHORITY_PRESENT"}) is False
    assert qualification_occupies_slot({"status": "REJECTED", "reason": "DANGEROUS_EXTENSION"}) is False
    assert qualification_occupies_slot({"status": "REJECTED", "reason": "OWNER_ACCOUNT_MISSING"}) is True
    assert qualification_occupies_slot({"status": "REJECTED"}) is True
    assert qualification_occupies_slot({"status": "REJECTED", "reason": "MINT_AUTHORITY_PRESENT_NOTE"}) is True


@pytest.mark.parametrize("reason", OCCUPYING_REASONS)
def test_missing_unavailable_and_deadline_reasons_keep_the_slot(tmp_path: Path, reason: str) -> None:
    runner = _runner(tmp_path, "occupy")
    try:
        _package_cap(runner, "INCOMPLETE", reason)
        assert runner._full_packages_begun() == 3
        runner._rank_and_qualify(START)
        routes = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'pool_route'").fetchone()[0]
        screens = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'mint_screen'").fetchone()[0]
        detail = runner.connection.execute(
            "SELECT detail FROM events WHERE kind = 'qualification_deferred'"
        ).fetchone()[0]
    finally:
        runner.close()
    assert routes == 0
    assert screens == 0
    assert detail == "three qualification packages are already reserved"


@pytest.mark.parametrize("status", ["ACTIVE", "COMPLETE"])
def test_active_and_complete_packages_keep_the_slot(tmp_path: Path, status: str) -> None:
    runner = _runner(tmp_path, status.lower())
    try:
        qualification = {"status": status, "step": "security", "recovery_attempts": 1}
        _package_cap(runner, status, None)
        runner.connection.execute("UPDATE candidates SET evidence_json = evidence_json")
        for row in runner.connection.execute("SELECT id, evidence_json FROM candidates WHERE symbol LIKE 'HELD%'"):
            evidence = json.loads(row["evidence_json"])
            evidence["qualification"] = qualification
            runner.connection.execute(
                "UPDATE candidates SET evidence_json = ? WHERE id = ?",
                (json.dumps(evidence), row["id"]),
            )
        assert runner._full_packages_begun() == 3
        runner._rank_and_qualify(START)
        routes = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'pool_route'").fetchone()[0]
        screens = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'mint_screen'").fetchone()[0]
    finally:
        runner.close()
    assert routes == 0
    assert screens == 0


def test_unsupported_packages_do_not_occupy_a_slot(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "unsupported")
    try:
        nxt = _package_cap(runner, "UNSUPPORTED", "UNSUPPORTED_POOL_PROGRAM")
        assert runner._full_packages_begun() == 0
        runner._rank_and_qualify(START)
        routes = [row["mint"] for row in runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'")]
    finally:
        runner.close()
    assert routes == [nxt]


def test_a_full_package_cap_does_not_schedule_a_mint_screen(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "cap")
    try:
        _package_cap(runner, "COMPLETE", None)
        runner._rank_and_qualify(START)
        screens = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'mint_screen'").fetchone()[0]
        detail = runner.connection.execute(
            "SELECT detail FROM events WHERE kind = 'qualification_deferred'"
        ).fetchone()[0]
        maximum = runner.connection.execute("SELECT maximum FROM budgets WHERE provider = 'solana_rpc'").fetchone()[0]
    finally:
        runner.close()
    assert screens == 0
    assert detail == "three qualification packages are already reserved"
    assert maximum == 60
    assert HELIUS_QUALIFICATION_PACKAGES == 3


def test_a_reserve_fit_deferral_can_still_schedule_one_mint_screen(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "screen")
    try:
        runner.connection.execute("UPDATE budgets SET consumed = 45 WHERE provider = 'solana_rpc'")
        _insert(
            runner,
            21,
            {"rank": _rank(3), "pool_route": {"supported": True}, "pool_supported": True},
            symbol="WAIT",
        )
        assert runner._rpc_free_for_new_candidate() == 5
        runner._rank_and_qualify(START)
        screens = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'mint_screen'").fetchone()[0]
        active = runner.connection.execute(
            "SELECT evidence_json FROM candidates WHERE symbol = 'WAIT'"
        ).fetchone()[0]
        consumed = runner.connection.execute("SELECT consumed FROM budgets WHERE provider = 'solana_rpc'").fetchone()[0]
        detail = runner.connection.execute(
            "SELECT detail FROM events WHERE kind = 'qualification_deferred'"
        ).fetchone()[0]
    finally:
        runner.close()
    assert screens == 1
    assert "ACTIVE" not in active
    assert consumed == 45
    assert detail == "the strongest candidate waits because one complete assessment and the post-entry reserve do not both fit"


def test_pool_route_requires_one_free_read_and_does_not_spend_the_protected_reserve(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "route-budget")
    try:
        mint = _insert(runner, 22, {"rank": _rank(2)}, symbol="ROUTE")
        runner.connection.execute("UPDATE budgets SET consumed = 50 WHERE provider = 'solana_rpc'")
        assert runner._rpc_free_for_new_candidate() == 0
        runner._rank_and_qualify(START)
        blocked = runner.connection.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'pool_route'").fetchone()[0]
        runner.connection.execute("DELETE FROM events WHERE kind = 'qualification_deferred'")
        runner.connection.execute("UPDATE budgets SET consumed = 49 WHERE provider = 'solana_rpc'")
        assert runner._rpc_free_for_new_candidate() == 1
        runner._rank_and_qualify(START)
        routes = [row["mint"] for row in runner.connection.execute("SELECT mint FROM jobs WHERE kind = 'pool_route'")]
        consumed = runner.connection.execute("SELECT consumed, maximum FROM budgets WHERE provider = 'solana_rpc'").fetchone()
    finally:
        runner.close()
    assert blocked == 0
    assert routes == [mint]
    assert consumed["consumed"] == 49
    assert consumed["maximum"] == 60


def test_activation_requires_sixteen_reads_above_the_protected_reserve(tmp_path: Path) -> None:
    runner = _runner(tmp_path, "activate")
    try:
        evidence = {"rank": _rank(4), "pool_route": {"supported": True}, "pool_supported": True}
        _insert(runner, 23, evidence, symbol="PACK")
        runner.connection.execute("UPDATE budgets SET consumed = 40 WHERE provider = 'solana_rpc'")
        assert runner._rpc_free_for_new_candidate() == 10
        runner._rank_and_qualify(START)
        refused = json.loads(
            runner.connection.execute("SELECT evidence_json FROM candidates WHERE symbol = 'PACK'").fetchone()[0]
        )
        refused_budget = runner.connection.execute(
            "SELECT consumed, qualification_reserved, maximum FROM budgets WHERE provider = 'solana_rpc'"
        ).fetchone()
        runner.connection.execute("DELETE FROM events")
        runner.connection.execute("DELETE FROM jobs WHERE kind = 'mint_screen'")
        runner.connection.execute("UPDATE budgets SET consumed = 34 WHERE provider = 'solana_rpc'")
        assert runner._rpc_free_for_new_candidate() == 16
        runner._rank_and_qualify(START)
        started = json.loads(
            runner.connection.execute("SELECT evidence_json FROM candidates WHERE symbol = 'PACK'").fetchone()[0]
        )
        started_budget = runner.connection.execute(
            "SELECT consumed, qualification_reserved, maximum FROM budgets WHERE provider = 'solana_rpc'"
        ).fetchone()
    finally:
        runner.close()
    assert refused.get("qualification") is None
    assert refused_budget["consumed"] == 40
    assert refused_budget["qualification_reserved"] == 0
    assert refused_budget["maximum"] == 60
    assert started["qualification"]["status"] == "ACTIVE"
    assert started_budget["consumed"] == 34
    assert started_budget["qualification_reserved"] == 16
    assert started_budget["maximum"] == 60


def test_slot_release_uses_exact_reasons() -> None:
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": "OWNER_IS_NOT_A_SYSTEM_WALLET"}) is False
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": "OWNER_IS_NOT_A_SYSTEM_WALLET_NOTE"}) is True
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": "campaign deadline"}) is True
    assert qualification_occupies_slot({"status": "UNSUPPORTED", "reason": "UNSUPPORTED_POOL_PROGRAM"}) is False
    assert qualification_occupies_slot({"status": "ACTIVE", "recovery_attempts": 1}) is True


def test_owner_classification_and_unsupported_pools_are_unchanged() -> None:
    program_account = {"executable": False, "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "lamports": 1}
    wallet = {"executable": False, "owner": SYSTEM_PROGRAM, "lamports": 1}
    owner = classify_holder_owners([program_account], [b58encode(bytes([3]) * 32)])
    system = classify_holder_owners([wallet], [b58encode(bytes([4]) * 32)])
    pool = classify_pool_owner({"executable": False, "owner": "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG", "lamports": 1})
    assert owner["verified"] is False
    assert owner["reason"] == "OWNER_IS_NOT_A_SYSTEM_WALLET"
    assert system["verified"] is True
    assert pool["supported"] is False
    assert pool["reason"] == "UNSUPPORTED_POOL_PROGRAM"
    assert qualification_occupies_slot({"status": "INCOMPLETE", "reason": owner["reason"]}) is False
    assert qualification_occupies_slot({"status": "UNSUPPORTED", "reason": pool["reason"]}) is False
