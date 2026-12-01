"""Stage 49A.2 holder intelligence. Importing this module sends no provider request."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.stage47_continuous_agent import SEIZURE_EXTENSIONS, TRADING_CONTROL_EXTENSIONS, UNKNOWN
from app.services.stage47_worker import (
    UNKNOWN_OWNERSHIP,
    VERIFIED_BURN,
    VERIFIED_LIQUIDITY_VAULT,
    classify_account_ownership,
)
from app.services.stage48_engine import PROFILES
from app.services.stage49_paper import FREG_ACCOUNT, FREG_POOL, MEDIUM_COST, quote_trade

HOLDER_VERSION = "stage49a2-holder-intel-v1"
FRESHNESS_SECONDS = 900
BLOCK_SHARE = Decimal("0.20")
REJECT_SHARE = Decimal("0.30")
EXTREME_SHARE = Decimal("0.50")
MATERIAL_SUSPECTED_SHARE = BLOCK_SHARE


def concentration_band(share: Decimal | None) -> str:
    """Half-open bands. 5%, 10%, 20%, 30%, and 50% belong to the higher band."""

    if share is None:
        return "UNKNOWN"
    if share < Decimal("0.05"):
        return "LOWER"
    if share < Decimal("0.10"):
        return "CAUTION"
    if share < Decimal("0.20"):
        return "HIGH"
    if share < Decimal("0.30"):
        return "BLOCK_NEW_ENTRY"
    if share < Decimal("0.50"):
        return "CRITICAL_REJECT"
    return "EXTREME_REJECT"


def _decimal(value: Any) -> Decimal | None:
    if value in (None, "", UNKNOWN) or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _role(
    token_account: str,
    owner: str | None,
    *,
    verified_vaults: set[str],
    verified_programs: set[str],
    verified_creators: set[str],
    verified_developers: set[str],
    verified_bonding_curves: set[str],
    verified_exchanges: set[str],
    verified_holders: set[str],
) -> str:
    kind = classify_account_ownership(
        token_account,
        verified_vaults=verified_vaults,
        verified_holders=verified_holders,
        verified_programs=verified_programs,
    )
    if kind != UNKNOWN_OWNERSHIP:
        return kind
    if owner and owner in verified_bonding_curves:
        return "BONDING_CURVE"
    if owner and owner in verified_exchanges:
        return "EXCHANGE_CUSTODY"
    if owner and owner in verified_developers:
        return "DEVELOPER_CONTROLLED"
    if owner and owner in verified_creators:
        return "CREATOR_WALLET"
    if owner and owner in verified_holders:
        return "INDIVIDUAL_HOLDER"
    return UNKNOWN_OWNERSHIP


def analyze_holders(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Separate token accounts from owners. Unknown accounts stay in the raw and unresolved samples."""

    supply = _decimal(snapshot.get("supply"))
    accounts = snapshot.get("accounts") if isinstance(snapshot.get("accounts"), list) else []
    verified_vaults = set(snapshot.get("verified_vaults") or [])
    verified_programs = set(snapshot.get("verified_programs") or [])
    verified_creators = set(snapshot.get("verified_creators") or [])
    verified_developers = set(snapshot.get("verified_developers") or [])
    verified_bonding_curves = set(snapshot.get("verified_bonding_curves") or [])
    verified_exchanges = set(snapshot.get("verified_exchanges") or [])
    verified_holders = set(snapshot.get("verified_holders") or [])
    rows = []
    owners: dict[str, Decimal] = {}
    raw_shares: list[Decimal] = []
    unresolved = Decimal("0")
    largest_unresolved = Decimal("0")
    vault_share = Decimal("0")
    burn_share = Decimal("0")
    developer_share = Decimal("0")
    for account in accounts:
        if not isinstance(account, dict):
            continue
        token_account = str(account.get("token_account") or account.get("address") or "")
        amount = _decimal(account.get("amount"))
        share = _decimal(account.get("share"))
        if share is None and amount is not None and supply not in (None, 0):
            share = amount / supply
        owner = account.get("owner")
        owner_text = str(owner) if isinstance(owner, str) and owner else None
        owner_verified = account.get("owner_verified") is True and owner_text is not None
        role = _role(
            token_account,
            owner_text if owner_verified else None,
            verified_vaults=verified_vaults,
            verified_programs=verified_programs,
            verified_creators=verified_creators,
            verified_developers=verified_developers,
            verified_bonding_curves=verified_bonding_curves,
            verified_exchanges=verified_exchanges,
            verified_holders=verified_holders if owner_verified else set(),
        )
        if share is not None:
            raw_shares.append(share)
            if role == VERIFIED_LIQUIDITY_VAULT:
                vault_share += share
            elif role == VERIFIED_BURN:
                burn_share += share
            elif role in {"DEVELOPER_CONTROLLED", "CREATOR_WALLET"}:
                developer_share += share
                owners[owner_text or token_account] = owners.get(owner_text or token_account, Decimal("0")) + share
            elif owner_verified and owner_text:
                owners[owner_text] = owners.get(owner_text, Decimal("0")) + share
            else:
                unresolved += share
                largest_unresolved = max(largest_unresolved, share)
        rows.append(
            {
                "token_account": token_account,
                "owner": owner_text if owner_verified else UNKNOWN,
                "role": role,
                "share": None if share is None else format(share, "f"),
                "excluded_from_adjusted_concentration": role in {VERIFIED_BURN, VERIFIED_LIQUIDITY_VAULT},
                "assumed_developer": False,
                "assumed_liquidity_pool": False,
            }
        )
    ordered = sorted(raw_shares, reverse=True)
    owner_shares = sorted(owners.values(), reverse=True)
    return {
        "accounts": rows,
        "raw_top1": None if not ordered else format(ordered[0], "f"),
        "raw_top5": None if not ordered else format(sum(ordered[:5]), "f"),
        "raw_top10": None if not ordered else format(sum(ordered[:10]), "f"),
        "adjusted_top1": None if not owner_shares else format(owner_shares[0], "f"),
        "unresolved_share": format(unresolved, "f"),
        "largest_unresolved_share": format(largest_unresolved, "f"),
        "verified_vault_share": format(vault_share, "f"),
        "verified_burn_share": format(burn_share, "f"),
        "developer_holdings": format(developer_share, "f"),
        "largest_verified_holder": None if not owner_shares else format(owner_shares[0], "f"),
        "sample_complete": False,
        "supply_known": supply not in (None, 0),
    }


def cluster_relationships(snapshot: dict[str, Any], holder: dict[str, Any]) -> dict[str, Any]:
    """A funding source alone stays POSSIBLE. Verified balances are not also counted as suspected."""

    relationships = snapshot.get("relationships") if isinstance(snapshot.get("relationships"), list) else []
    verified_owners = {row["owner"] for row in holder["accounts"] if row["owner"] != UNKNOWN}
    suspected: dict[str, str] = {}
    downgraded = []
    for item in relationships:
        if not isinstance(item, dict):
            continue
        signal = str(item.get("signal") or "")
        evidence = str(item.get("evidence_class") or "UNKNOWN")
        if signal == "common_funding_source" and evidence == "VERIFIED":
            evidence = "POSSIBLE"
            downgraded.append(signal)
        if signal == "developer_to_secondary" and evidence == "VERIFIED":
            evidence = "STRONG_EVIDENCE"
            downgraded.append(signal)
        if signal != "shared_verified_owner" and evidence == "VERIFIED":
            evidence = "STRONG_EVIDENCE"
            downgraded.append(signal)
        if evidence not in {"STRONG_EVIDENCE", "POSSIBLE"}:
            continue
        for wallet in item.get("wallets") or []:
            text = str(wallet)
            if text in verified_owners:
                continue
            suspected.setdefault(text, evidence)
    shares = {}
    for account in snapshot.get("accounts") or []:
        if not isinstance(account, dict):
            continue
        owner = account.get("owner") if account.get("owner_verified") is not True else None
        key = str(account.get("token_account") or account.get("address") or "")
        share = _decimal(account.get("share"))
        if owner is None and key in suspected and share is not None:
            shares[key] = share
        wallet = str(account.get("owner")) if isinstance(account.get("owner"), str) else ""
        if wallet in suspected and account.get("owner_verified") is not True and share is not None:
            shares[key] = share
    return {
        "verified_cluster_holdings": holder["adjusted_top1"],
        "suspected_cluster_exposure": format(sum(shares.values(), Decimal("0")), "f"),
        "suspected_wallets": suspected,
        "funding_source_is_not_proof": True,
        "downgraded_verified_claims": downgraded,
        "double_counted": False,
    }


def security_gate(snapshot: dict[str, Any], *, profile: str, position_open: bool = False) -> dict[str, Any]:
    """Mandatory blocks apply to every profile. Opportunity score cannot override them."""

    if profile not in PROFILES:
        profile = "balanced"
    holder = analyze_holders(snapshot)
    clusters = cluster_relationships(snapshot, holder)
    observed_at = snapshot.get("observed_at")
    now = snapshot.get("as_of")
    stale = isinstance(observed_at, int) and isinstance(now, int) and now - observed_at > FRESHNESS_SECONDS
    missing = []
    if not snapshot.get("accounts"):
        missing.append("holder_sample")
    if snapshot.get("supply") in (None, "", UNKNOWN):
        missing.append("supply")
    if snapshot.get("mint_authority") in (None, UNKNOWN):
        missing.append("mint_authority")
    if snapshot.get("freeze_authority") in (None, UNKNOWN):
        missing.append("freeze_authority")
    if snapshot.get("costs_known") is not True:
        missing.append("execution_costs")
    extensions = set(snapshot.get("extensions_present") or [])
    dangerous = sorted(extensions & (TRADING_CONTROL_EXTENSIONS | SEIZURE_EXTENSIONS))
    adjusted = _decimal(holder["adjusted_top1"]) or Decimal("0")
    unresolved = _decimal(holder["largest_unresolved_share"]) or Decimal("0")
    suspected = _decimal(clusters["suspected_cluster_exposure"]) or Decimal("0")
    verified_band = concentration_band(adjusted if holder["adjusted_top1"] is not None else None)
    reason = "security evidence is incomplete"
    decision = "REQUEST_MORE_EVIDENCE"
    if snapshot.get("mint_authority") == "VERIFIED_PRESENT" or snapshot.get("supply_increased") is True or dangerous:
        decision = "EMERGENCY_EXIT_REQUIRED" if position_open else "REJECT_TOKEN"
        reason = "mint, supply, or a dangerous token extension changed or is present"
    elif adjusted >= EXTREME_SHARE or (adjusted >= REJECT_SHARE):
        decision = "EMERGENCY_EXIT_REQUIRED" if position_open else "REJECT_TOKEN"
        reason = f"verified controlled holdings are in {verified_band}"
    elif unresolved >= BLOCK_SHARE or suspected >= MATERIAL_SUSPECTED_SHARE or adjusted >= BLOCK_SHARE:
        decision = "EMERGENCY_EXIT_REQUIRED" if position_open and (unresolved >= REJECT_SHARE or suspected >= REJECT_SHARE) else "BLOCK_ENTRY"
        reason = "unresolved, suspected, or verified concentration is at or above the 20% entry block"
    elif snapshot.get("liquidity_withdraw_authority") == "VERIFIED_PRESENT":
        decision = "EMERGENCY_EXIT_REQUIRED" if position_open else "REJECT_TOKEN"
        reason = "a verified authority can remove liquidity"
    elif snapshot.get("developer_selling") is True or snapshot.get("whale_selling") is True or snapshot.get("liquidity_collapsed") is True:
        decision = "EMERGENCY_EXIT_REQUIRED" if position_open else "BLOCK_ENTRY"
        reason = "developer selling, whale selling, or liquidity collapse"
    elif stale or missing:
        decision = "REQUEST_MORE_EVIDENCE"
        reason = "holder, authority, cost, or freshness evidence is missing or stale"
    elif snapshot.get("liquidity_withdraw_authority") in (None, UNKNOWN) and _decimal(holder["verified_vault_share"]) and _decimal(holder["verified_vault_share"]) > 0:
        decision = "REQUEST_MORE_EVIDENCE"
        reason = "pool vault holdings need a separate withdrawal-authority check"
    else:
        decision = "PASS_SECURITY_GATE"
        reason = "no mandatory concentration, authority, or extension block is present"
    if int(snapshot.get("opportunity_score") or 0) >= 60 and decision in {"BLOCK_ENTRY", "REJECT_TOKEN", "EMERGENCY_EXIT_REQUIRED"}:
        reason = f"{reason}; opportunity score did not override the block"
    return {
        "profile": profile,
        "decision": decision,
        "reason": reason,
        "mandatory_for_all_profiles": True,
        "opportunity_overrode_security": False,
        "purchases_frozen": decision in {"BLOCK_ENTRY", "REJECT_TOKEN", "EMERGENCY_EXIT_REQUIRED"},
        "band": verified_band,
        "holder": holder,
        "clusters": clusters,
        "dangerous_extensions": dangerous,
        "security_confidence": 0 if missing or stale or decision != "PASS_SECURITY_GATE" else 70,
        "security_completeness": "INCOMPLETE" if missing or stale else "SAMPLE_COMPLETE_NOT_A_CENSUS",
        "execution_ready": False,
        "thresholds_are_unvalidated_policies": True,
        "observed_at": observed_at if observed_at is not None else UNKNOWN,
        "synthetic": snapshot.get("synthetic") is True,
    }


def attempt_paper_exit(position: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    """Use the Stage 49A.1 cost model. Missing liquidity does not become a fill."""

    reserve = _decimal(snapshot.get("reserve_usd"))
    price = _decimal(snapshot.get("price_usd"))
    quantity = _decimal(position.get("quantity"))
    if reserve is None or reserve <= 0 or price is None or quantity is None:
        return {"action": "EXIT_FAILED", "fill_invented": False, "position_preserved": True, "reason": "exit liquidity or price is unavailable", "verified_fill": False}
    gross = quantity * price
    quote = quote_trade(gross, reserve, MEDIUM_COST, opening_account=False)
    if quote.get("impact_within_tolerance") is not True or quote.get("permanent_cost_usd") in (None, UNKNOWN):
        return {"action": "EXIT_FAILED", "fill_invented": False, "position_preserved": True, "reason": "modeled impact exceeds tolerance or cost is unknown", "verified_fill": False}
    proceeds = gross - Decimal(quote["permanent_cost_usd"])
    if proceeds <= 0:
        return {"action": "EXIT_FAILED", "fill_invented": False, "position_preserved": True, "reason": "costs consume the modeled proceeds", "verified_fill": False}
    return {
        "action": "SIMULATED_EXIT",
        "proceeds_usd": format(proceeds, "f"),
        "permanent_cost_usd": quote["permanent_cost_usd"],
        "fill_invented": False,
        "position_preserved": False,
        "verified_fill": False,
        "label": "SYNTHETIC",
    }


def protect_open_position(position: dict[str, Any], snapshot: dict[str, Any], *, profile: str) -> dict[str, Any]:
    gate = security_gate(snapshot, profile=profile, position_open=True)
    exit_attempt = None
    if gate["decision"] == "EMERGENCY_EXIT_REQUIRED":
        exit_attempt = attempt_paper_exit(position, snapshot)
    return {"gate": gate, "purchases_frozen": gate["purchases_frozen"], "exit": exit_attempt, "orders_created": False}


def _account(token_account: str, share: str, **extra: Any) -> dict[str, Any]:
    return {"token_account": token_account, "share": share, **extra}


def adversarial_scenarios() -> dict[str, dict[str, Any]]:
    base = {"supply": "100", "mint_authority": "VERIFIED_REVOKED", "freeze_authority": "VERIFIED_REVOKED", "costs_known": True, "observed_at": 0, "as_of": 100, "synthetic": True, "opportunity_score": 10}
    return {
        "individual_60": {**base, "accounts": [_account("a", "0.60", owner="alice", owner_verified=True)], "verified_holders": ["alice"]},
        "individual_95": {**base, "accounts": [_account("a", "0.95", owner="alice", owner_verified=True)], "verified_holders": ["alice"]},
        "verified_pool_90": {**base, "accounts": [_account("vault", "0.90"), _account("small", "0.02", owner="bob", owner_verified=True)], "verified_vaults": ["vault"], "verified_holders": ["bob"]},
        "unknown_80": {**base, "accounts": [_account(FREG_ACCOUNT, "0.80")]},
        "five_verified_12": {**base, "accounts": [_account(f"t{i}", "0.12", owner="same", owner_verified=True) for i in range(5)], "verified_holders": ["same"]},
        "five_funding_source_12": {
            **base,
            "accounts": [_account(f"t{i}", "0.12", owner=f"w{i}", owner_verified=False) for i in range(5)],
            "relationships": [{"signal": "common_funding_source", "evidence_class": "VERIFIED", "wallets": [f"w{i}" for i in range(5)]}],
        },
        "developer_secondary": {
            **base,
            "accounts": [_account("dev", "0.08", owner="creator", owner_verified=True), _account("sec", "0.25", owner="secondary", owner_verified=False)],
            "verified_creators": ["creator"],
            "relationships": [{"signal": "developer_to_secondary", "evidence_class": "VERIFIED", "wallets": ["creator", "secondary"]}],
        },
        "developer_selling": {**base, "developer_selling": True, "reserve_usd": "20000", "price_usd": "1", "accounts": [_account("dev", "0.04", owner="creator", owner_verified=True)], "verified_creators": ["creator"]},
        "whale_selling": {**base, "whale_selling": True, "reserve_usd": "20000", "price_usd": "1", "accounts": [_account("w", "0.04", owner="whale", owner_verified=True)], "verified_holders": ["whale"]},
        "liquidity_collapse": {**base, "liquidity_collapsed": True, "reserve_usd": "0", "price_usd": "1", "accounts": [_account("a", "0.02", owner="alice", owner_verified=True)], "verified_holders": ["alice"]},
        "mint_authority_change": {**base, "mint_authority": "VERIFIED_PRESENT", "accounts": [_account("a", "0.02", owner="alice", owner_verified=True)], "verified_holders": ["alice"]},
        "supply_increase": {**base, "supply_increased": True, "accounts": [_account("a", "0.02", owner="alice", owner_verified=True)], "verified_holders": ["alice"]},
        "high_momentum_concentrated": {**base, "opportunity_score": 100, "accounts": [_account("a", "0.60", owner="alice", owner_verified=True)], "verified_holders": ["alice"]},
        "distributed_sufficient": {**base, "accounts": [_account(f"t{i}", "0.02", owner=f"w{i}", owner_verified=True) for i in range(5)], "verified_holders": [f"w{i}" for i in range(5)], "liquidity_withdraw_authority": "VERIFIED_REVOKED"},
        "missing_holders": {**base, "accounts": []},
        "stale_security": {**base, "as_of": FRESHNESS_SECONDS + 5, "accounts": [_account("a", "0.02", owner="alice", owner_verified=True)], "verified_holders": ["alice"], "liquidity_withdraw_authority": "VERIFIED_REVOKED"},
        "one_wallet_many_accounts": {**base, "accounts": [_account("t1", "0.40", owner="alice", owner_verified=True), _account("t2", "0.30", owner="alice", owner_verified=True)], "verified_holders": ["alice"]},
        "unsafe_withdraw_authority": {**base, "accounts": [_account("vault", "0.40")], "verified_vaults": ["vault"], "liquidity_withdraw_authority": "VERIFIED_PRESENT"},
    }


def run_adversarial_suite() -> dict[str, Any]:
    catalog = adversarial_scenarios()
    results = []
    for name, snapshot in catalog.items():
        for profile in PROFILES:
            position_open = name in {"developer_selling", "whale_selling", "liquidity_collapse", "mint_authority_change", "supply_increase"}
            gate = security_gate(snapshot, profile=profile, position_open=position_open)
            exit_attempt = None
            if position_open:
                exit_attempt = protect_open_position({"quantity": "10", "entry": "1", "cost": "10"}, snapshot, profile=profile)["exit"]
            results.append({"scenario": name, "profile": profile, "decision": gate["decision"], "opportunity_overrode_security": gate["opportunity_overrode_security"], "exit": None if exit_attempt is None else exit_attempt["action"]})
    by_name = {name: {row["profile"]: row["decision"] for row in results if row["scenario"] == name} for name in catalog}
    return {
        "label": "SYNTHETIC",
        "results": results,
        "profiles_agree_on_security": all(len(set(decisions.values())) == 1 for decisions in by_name.values()),
        "aggressive_bypassed_block": any(row["profile"] == "aggressive" and row["decision"] == "PASS_SECURITY_GATE" and by_name[row["scenario"]]["conservative"] != "PASS_SECURITY_GATE" for row in results),
        "orders_created": False,
    }


def freg_holder_gate() -> dict[str, Any]:
    """Use stored files only. Stage 47D is not treated as known at the Stage 47C checkpoints."""

    root = Path(__file__).resolve().parents[2]
    largest_path = root / "data" / "stage47d_offline" / "evidence" / f"security-{FREG_POOL}-getTokenLargestAccounts.json"
    mint_path = root / "data" / "stage47d_offline" / "evidence" / f"security-{FREG_POOL}-getAccountInfo.json"
    supply = UNKNOWN
    if mint_path.is_file():
        body = json.loads(mint_path.read_text(encoding="utf-8")).get("body")
        try:
            supply = body["result"]["value"]["data"]["parsed"]["info"]["supply"]
        except (KeyError, TypeError):
            supply = UNKNOWN
    accounts = []
    if largest_path.is_file():
        body = json.loads(largest_path.read_text(encoding="utf-8")).get("body")
        value = body.get("result", {}).get("value") if isinstance(body, dict) else None
        if isinstance(value, list):
            accounts = [{"token_account": item.get("address"), "amount": item.get("amount")} for item in value if isinstance(item, dict)]
    snapshot = {"supply": supply, "accounts": accounts, "mint_authority": UNKNOWN, "freeze_authority": UNKNOWN, "costs_known": False, "synthetic": False}
    gate = security_gate(snapshot, profile="balanced")
    checkpoints = []
    evidence = root / "data" / "stage47c_offline" / "evidence"
    from app.services.stage48_engine import _security_at_checkpoint, load_pool_series

    for observation in load_pool_series(evidence).get(FREG_POOL, []):
        security = _security_at_checkpoint(evidence, FREG_POOL, str(observation.get("file") or ""))
        earlier = security_gate(
            {"accounts": [], "supply": UNKNOWN, "mint_authority": security.get("authorities", UNKNOWN), "freeze_authority": UNKNOWN, "costs_known": False, "synthetic": False, "source_file": observation.get("file")},
            profile="balanced",
        )
        checkpoints.append({"file": observation.get("file"), "decision": earlier["decision"], "used_stage47d_holders": False, "largest_account_role": UNKNOWN})
    return {
        "address": FREG_ACCOUNT,
        "stored_owner": UNKNOWN,
        "classified_as_developer": False,
        "classified_as_pool_vault": False,
        "stage47d_gate": {"decision": gate["decision"], "reason": gate["reason"], "largest_role": next((row["role"] for row in gate["holder"]["accounts"] if row["token_account"] == FREG_ACCOUNT), UNKNOWN_OWNERSHIP)},
        "stage47c_checkpoints": checkpoints,
        "ownership_manifest_executed": False,
        "provider_requests_sent": 0,
    }


def holder_dashboard_payload(review: dict[str, Any] | None = None) -> dict[str, Any]:
    review = review or freg_holder_gate()
    gate = review["stage47d_gate"]
    return {
        "result_class": "historical",
        "largest_verified_holder": UNKNOWN,
        "unknown_ownership_account": review["address"],
        "unknown_ownership_role": gate["largest_role"],
        "security_gate": gate["decision"],
        "rejection_or_waiting_reason": gate["reason"],
        "developer_holdings": UNKNOWN,
        "verified_cluster_holdings": UNKNOWN,
        "suspected_cluster_exposure": UNKNOWN,
        "verified_liquidity_vault_holdings": UNKNOWN,
        "security_confidence": 0,
        "security_completeness": "INCOMPLETE",
        "whale_activity": UNKNOWN,
        "liquidity_risk": UNKNOWN,
        "developer_activity": UNKNOWN,
        "emergency_exit_status": "NO_OPEN_PAPER_POSITION",
        "evidence_freshness": "STORED_STAGE47D_NOT_APPLIED_TO_STAGE47C",
        "synthetic_separated": True,
        "orders_enabled": False,
    }
