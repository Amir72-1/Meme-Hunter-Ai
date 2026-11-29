"""Stage 28 offline PumpSwap transaction-shape research. PAPER_ONLY.

Documents BUY/SELL instruction structure from the vendored SDK 2.1.0 tarball IDL
and TypeScript helpers. Does not construct, sign, simulate, or submit transactions.
The official pump-public-docs IDL remains uncopied (license UNDECLARED).
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.pumpswap_liquidity import GATO_MINT
from app.services.pumpswap_sdk_reference import SDK_PACKAGE, SDK_VERSION
from app.services.stage14_rpc_snapshot import safety_preflight
from app.services.stage21_source_acquisition import provenance_integrity
from app.services.stage22_sdk_verification import repo_root, sdk_provenance_integrity
from app.services.stage25_paper_decision import HISTORICAL_ONLY, historical_cost_evidence
from app.services.stage27_network_fee_evidence import (
    FAIL,
    UNKNOWN,
    compose_network_fee_evidence,
)

TRADE_INSTRUCTIONS = (
    "buy",
    "buy_exact_quote_in",
    "buy_v2",
    "buy_exact_quote_in_v2",
    "sell",
    "sell_v2",
)

IDL_TARBALL_MEMBER = "package/src/idl/pump_amm.json"
VERIFIED_PINNED_SOURCE = "verified_from_pinned_source"
DOCUMENTED_CONDITIONAL = "documented_but_conditional"
NOT_ESTABLISHED = "not_established"
UNSUPPORTED = "unsupported"

# Anchor 0.31 IDL omits false flags.
def _flag(account: dict[str, Any], key: str) -> bool:
    return bool(account.get(key))


def isolated_stage28_dir() -> Path:
    return repo_root() / "data" / "stage28_offline"


def sdk_tarball_path(root: Path | None = None) -> Path:
    return (root or repo_root()) / "vendor" / "pump-fun-pump-swap-sdk" / "pump-swap-sdk-2.1.0.tgz"


def load_sdk_bundled_idl(root: Path | None = None) -> dict[str, Any]:
    """Read the MIT SDK tarball IDL in memory. Does not write the full IDL to disk."""

    path = sdk_tarball_path(root)
    if not path.exists():
        return {"ok": False, "reason": "MISSING_SDK_TARBALL", "instructions": []}
    with tarfile.open(path, "r:gz") as archive:
        member = archive.extractfile(IDL_TARBALL_MEMBER)
        if member is None:
            return {"ok": False, "reason": "MISSING_IDL_MEMBER", "instructions": []}
        raw = member.read()
    payload = json.loads(raw.decode("utf-8"))
    return {
        "ok": True,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "member": IDL_TARBALL_MEMBER,
        "address": payload.get("address"),
        "metadata": payload.get("metadata") or {},
        "instruction_count": len(payload.get("instructions") or []),
        "instructions": payload.get("instructions") or [],
        "copied_to_repository_tree": False,
        "public_docs_idl_copied": False,
    }


def _account_row(account: dict[str, Any], *, required: bool = True, source: str = "idl") -> dict[str, Any]:
    return {
        "name": account.get("name"),
        "signer": _flag(account, "signer"),
        "writable": _flag(account, "writable"),
        "optional": _flag(account, "optional"),
        "pda": bool(account.get("pda")),
        "required": required and not _flag(account, "optional"),
        "source": source,
        "status": VERIFIED_PINNED_SOURCE if source == "idl" else DOCUMENTED_CONDITIONAL,
    }


def instruction_matrix(idl: dict[str, Any], name: str) -> dict[str, Any]:
    match = next((item for item in idl.get("instructions") or [] if item.get("name") == name), None)
    if match is None:
        return {"ok": False, "name": name, "reason": "INSTRUCTION_NOT_IN_SDK_IDL"}
    accounts = [_account_row(account) for account in match.get("accounts") or []]
    return {
        "ok": True,
        "name": name,
        "discriminator": list(match.get("discriminator") or []),
        "args": [{"name": arg.get("name"), "type": arg.get("type")} for arg in match.get("args") or []],
        "accounts": accounts,
        "account_count": len(accounts),
        "signers": [row["name"] for row in accounts if row["signer"]],
        "writable": [row["name"] for row in accounts if row["writable"]],
        "required": [row["name"] for row in accounts if row["required"]],
        "optional_idl": [row["name"] for row in accounts if row["optional"]],
        "constructed": False,
        "signed": False,
        "submitted": False,
    }


def v1_sdk_remaining_accounts() -> list[dict[str, Any]]:
    """SDK TypeScript remainingAccounts for v1 buy/sell. Not IDL-named accounts."""

    return [
        {
            "name": "cashback_user_volume_ata",
            "condition": "pool.isCashbackCoin",
            "signer": False,
            "writable": True,
            "status": DOCUMENTED_CONDITIONAL,
            "source": "offlinePumpAmm.ts remainingAccounts",
        },
        {
            "name": "user_volume_accumulator",
            "condition": "pool.isCashbackCoin",
            "signer": False,
            "writable": True,
            "status": DOCUMENTED_CONDITIONAL,
            "source": "offlinePumpAmm.ts remainingAccounts",
        },
        {
            "name": "pool_v2_pda",
            "condition": "pool.coinCreator != default",
            "signer": False,
            "writable": False,
            "status": DOCUMENTED_CONDITIONAL,
            "source": "offlinePumpAmm.ts remainingAccounts",
        },
        {
            "name": "buyback_fee_recipient_wallet",
            "condition": "always appended by SDK v1 builder",
            "signer": False,
            "writable": False,
            "status": DOCUMENTED_CONDITIONAL,
            "source": "offlinePumpAmm.ts remainingAccounts",
        },
        {
            "name": "buyback_fee_recipient_token_account",
            "condition": "always appended by SDK v1 builder",
            "signer": False,
            "writable": True,
            "status": DOCUMENTED_CONDITIONAL,
            "source": "offlinePumpAmm.ts remainingAccounts",
        },
    ]


def extra_user_side_instructions() -> list[dict[str, Any]]:
    return [
        {
            "name": "extend_account",
            "condition": "pool account missing or shorter than POOL_ACCOUNT_NEW_SIZE (v1 path)",
            "status": DOCUMENTED_CONDITIONAL,
            "note": "v2 comments say the program grows a pre-upgrade pool itself; no extend prepended.",
        },
        {
            "name": "create_associated_token_account_idempotent",
            "condition": "user output ATA missing and the account is the canonical ATA",
            "status": DOCUMENTED_CONDITIONAL,
        },
        {
            "name": "wsol_wrap_transfer_and_sync",
            "condition": "input mint is legacy WSOL",
            "status": DOCUMENTED_CONDITIONAL,
        },
        {
            "name": "close_wsol_account",
            "condition": "input or output mint is legacy WSOL",
            "status": DOCUMENTED_CONDITIONAL,
        },
        {
            "name": "init_user_volume_accumulator",
            "condition": "SDK exposes the instruction; buy/sell builders do not auto-prepend it",
            "status": NOT_ESTABLISHED,
        },
        {
            "name": "ComputeBudgetProgram.setComputeUnitLimit",
            "condition": "multi-hop README suggests ~50k CU per hop; not added to v1/v2 swap builders",
            "status": DOCUMENTED_CONDITIONAL,
        },
        {
            "name": "ComputeBudgetProgram.setComputeUnitPrice",
            "condition": "not present in the pinned swap builders",
            "status": NOT_ESTABLISHED,
        },
    ]


def transaction_level_requirements() -> dict[str, Any]:
    return {
        "signer_requirements": {
            "swap_user": {
                "status": VERIFIED_PINNED_SOURCE,
                "note": "IDL marks `user` as signer and writable on buy, buy_exact_quote_in, buy_v2, buy_exact_quote_in_v2, sell, sell_v2.",
            },
            "fee_payer": {
                "status": NOT_ESTABLISHED,
                "note": "Solana fee payer is typically the first signature; the SDK does not pin a distinct fee payer from `user`.",
            },
            "additional_signers": {
                "status": NOT_ESTABLISHED,
                "note": "No extra signers appear on the researched swap IDL accounts.",
            },
        },
        "transaction_versions": {
            "legacy": {
                "status": DOCUMENTED_CONDITIONAL,
                "note": "README: three multi-hop hops fit a legacy transaction. Single-pool v1/v2 shape is not stated as version-locked.",
            },
            "v0_with_lookup_table": {
                "status": DOCUMENTED_CONDITIONAL,
                "note": "README: longer multi-hop routes need a v0 transaction with a lookup table. Not documented as required for a single-pool swap.",
            },
            "universal_version": {
                "status": UNSUPPORTED,
                "note": "Do not assume one version for every PumpSwap path.",
            },
        },
        "address_lookup_tables": {
            "status": DOCUMENTED_CONDITIONAL,
            "required_for_single_pool_swap": NOT_ESTABLISHED,
            "required_for_long_multi_hop": DOCUMENTED_CONDITIONAL,
        },
        "compute_budget": {
            "v1_v2_builder_adds_compute_budget": False,
            "multi_hop_suggested_limit": "about 50k CU per hop",
            "default_200k_covers_four_hops": False,
            "compute_unit_limit_for_single_pool": NOT_ESTABLISHED,
            "compute_unit_price": NOT_ESTABLISHED,
            "status": NOT_ESTABLISHED,
            "note": "A README CU hint is not a measured PumpSwap buy/sell observation.",
        },
        "ata_creation": {
            "status": DOCUMENTED_CONDITIONAL,
            "creates_user_output_ata_when_missing": True,
            "never_creates_custom_non_ata": True,
            "v2_never_creates_buyback_ata": True,
        },
        "token_2022": {
            "status": VERIFIED_PINNED_SOURCE,
            "note": "base_token_program and quote_token_program are distinct IDL accounts; Token-2022 is supported when those programs match the mints.",
        },
        "conditional_paths": [
            "v1 vs v2 (cashback coins cannot use v2)",
            "buy vs buy_exact_quote_in vs buy_v2 vs buy_exact_quote_in_v2",
            "sell vs sell_v2",
            "WSOL wrap/unwrap",
            "missing user ATA",
            "v1 remainingAccounts for cashback / coin creator / buyback",
            "multi_hop_swap (out of single-pool paper scope)",
        ],
        "universal_transaction_shape": False,
        "constructed": False,
    }


def fee_estimation_inputs() -> list[dict[str, Any]]:
    return [
        {"id": "documented_fee_per_signature_lamports", "status": DOCUMENTED_CONDITIONAL, "note": "Solana 5000 lamports/signature rate; not a measured PumpSwap fee."},
        {"id": "transaction_signature_count", "status": NOT_ESTABLISHED, "note": "IDL shows one swap signer (`user`); extra signatures for fee payer vs user, or extra ix, are not established."},
        {"id": "base_network_fee", "status": NOT_ESTABLISHED, "note": "Requires signature count. Formula exists; observation does not."},
        {"id": "compute_unit_limit", "status": NOT_ESTABLISHED, "note": "Multi-hop README ~50k/hop is not a single-pool buy/sell measurement."},
        {"id": "compute_unit_price", "status": NOT_ESTABLISHED, "note": "Not in v1/v2 builders."},
        {"id": "priority_fee", "status": NOT_ESTABLISHED, "note": "Missing CU inputs stay UNKNOWN, never zero."},
        {"id": "extra_instructions", "status": DOCUMENTED_CONDITIONAL, "note": "ATA, WSOL wrap/unwrap, optional extend_account change CU and possibly account count."},
        {"id": "buy_side_transaction_costs", "status": NOT_ESTABLISHED, "note": "Depends on chosen buy instruction and wrap/ATA extras."},
        {"id": "sell_side_transaction_costs", "status": NOT_ESTABLISHED, "note": "Sell extras wrap base (token) not WSOL unless quote unwrap."},
        {"id": "verified_transaction_observation", "status": UNSUPPORTED, "note": "Documentation is not a verified fee observation."},
    ]


def stage27_compatibility(mint: str = GATO_MINT) -> dict[str, Any]:
    cost = historical_cost_evidence(mint) if mint == GATO_MINT else {"status": "COST_UNKNOWN"}
    evidence = compose_network_fee_evidence(mint, observation=None, cost=cost)
    checklist = evidence.get("checklist") or {}
    return {
        "model_can_represent_documented_shapes": True,
        "documented_instruction_names": list(TRADE_INSTRUCTIONS),
        "pumpswap_structure_token": "pumpswap_swap",
        "documentation_is_not_verified_observation": True,
        "network_fee_estimated": (checklist.get("network_fee_estimated") or {}).get("result") or UNKNOWN,
        "priority_fee_estimated": (checklist.get("priority_fee_estimated") or {}).get("result") or UNKNOWN,
        "expected_cost_not_understated": (checklist.get("expected_cost_not_understated") or {}).get("result") or FAIL,
        "gato_cost_status": cost.get("status"),
        "executable_quote": False,
        "trading_authorized": False,
        "note": "Pinned documentation does not promote Stage 27 items to PASS.",
    }


def compare_buy_sell(buy: dict[str, Any], sell: dict[str, Any]) -> dict[str, Any]:
    buy_set = set(buy.get("required") or [])
    sell_set = set(sell.get("required") or [])
    return {
        "buy_only_required": sorted(buy_set - sell_set),
        "sell_only_required": sorted(sell_set - buy_set),
        "shared_required": sorted(buy_set & sell_set),
        "buy_args": buy.get("args"),
        "sell_args": sell.get("args"),
        "fee_handling": {
            "v1": "Protocol fee recipient ATA and coin-creator vault ATA are writable; fee_program CPI.",
            "v2": "Protocol and creator fees accrue in pool buckets; buyback ATA is paid in-trade and must already exist.",
        },
        "token_transfers": {
            "buy": "User quote (and optional WSOL wrap) in; user base ATA out.",
            "sell": "User base in; user quote (optional WSOL unwrap) out.",
        },
        "builder_implemented": False,
    }


def run_stage28_transaction_shape(
    *,
    settings: Settings | None = None,
    workdir: Path | str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    safety = safety_preflight(settings)
    base = root or repo_root()
    out = Path(workdir) if workdir is not None else isolated_stage28_dir()
    out.mkdir(parents=True, exist_ok=True)
    before = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    sdk_pin = sdk_provenance_integrity(base)
    docs_pin = provenance_integrity(base)
    idl = load_sdk_bundled_idl(base)
    matrices = {name: instruction_matrix(idl, name) for name in TRADE_INSTRUCTIONS}
    buy = matrices["buy"]
    sell = matrices["sell"]
    compatibility = stage27_compatibility(GATO_MINT)
    envelope = {
        "stage": 28,
        "mode": "PAPER_ONLY",
        "safety_preflight": safety,
        "sdk": {
            "package": SDK_PACKAGE,
            "version": SDK_VERSION,
            "provenance": sdk_pin,
            "bundled_idl_member": IDL_TARBALL_MEMBER,
            "bundled_idl_sha256": idl.get("sha256"),
            "bundled_idl_bytes": idl.get("bytes"),
            "bundled_idl_address": idl.get("address"),
            "full_idl_written_to_repo": False,
        },
        "official_public_docs": {
            "provenance_ok": docs_pin.get("ok"),
            "pinned_commit": docs_pin.get("pinned_commit"),
            "license": docs_pin.get("license"),
            "copied_upstream_source": docs_pin.get("copied_upstream_source"),
            "amm_sha256": docs_pin.get("amm_sha256"),
            "note": "pump_amm.json from pump-public-docs is hashed but not vendored (license UNDECLARED). Instruction matrices use the MIT SDK tarball IDL.",
        },
        "buy": {
            "v1_buy": matrices["buy"],
            "v1_buy_exact_quote_in": matrices["buy_exact_quote_in"],
            "v2_buy": matrices["buy_v2"],
            "v2_buy_exact_quote_in": matrices["buy_exact_quote_in_v2"],
            "sdk_remaining_accounts": v1_sdk_remaining_accounts(),
            "slippage_args": {
                "buy": "max_quote_amount_in is the slippage ceiling for exact-base-out.",
                "buy_exact_quote_in": "min_base_amount_out is the slippage floor for spendable quote in.",
                "buy_v2": "max_quote_amount_in",
                "buy_exact_quote_in_v2": "min_base_amount_out must be nonzero per SDK.",
            },
        },
        "sell": {
            "v1_sell": matrices["sell"],
            "v2_sell": matrices["sell_v2"],
            "sdk_remaining_accounts": v1_sdk_remaining_accounts(),
            "no_sell_exact_quote_out_instruction": True,
            "slippage_args": {
                "sell": "min_quote_amount_out",
                "sell_v2": "min_quote_amount_out",
            },
        },
        "buy_vs_sell": compare_buy_sell(buy, sell),
        "transaction_level": transaction_level_requirements(),
        "extra_instructions": extra_user_side_instructions(),
        "fee_estimation_inputs": fee_estimation_inputs(),
        "missing_execution_cost_inputs": [
            item["id"] for item in fee_estimation_inputs() if item["status"] in {NOT_ESTABLISHED, UNSUPPORTED}
        ],
        "stage27_compatibility": compatibility,
        "uncertainties": [
            "SDK-bundled IDL hash is not compared to the uncopied public-docs IDL.",
            "Signature count for a future paper tx is not established.",
            "Single-pool compute-unit limit and price are not established.",
            "Whether user volume accumulator must exist before v2 is not established from the swap builders.",
            "GATO cashback vs v2 eligibility is pool-state dependent and not re-fetched.",
        ],
        "private_keys_stored": False,
        "transaction_constructed": False,
        "transaction_signed": False,
        "transaction_simulated": False,
        "transaction_submitted": False,
        "buy_sell": False,
        "trading_authorized": False,
        "executable_quote": False,
        "live_solana_rpc": False,
        "external_request": False,
        "catalog_before": before,
    }
    envelope["catalog_after"] = database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}")
    envelope["catalog_unchanged"] = (
        envelope["catalog_before"].get("size_bytes") == envelope["catalog_after"].get("size_bytes")
        and envelope["catalog_before"].get("mtime_epoch") == envelope["catalog_after"].get("mtime_epoch")
    )
    path = out / "report.json"
    path.write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_path"] = str(path)
    return envelope
