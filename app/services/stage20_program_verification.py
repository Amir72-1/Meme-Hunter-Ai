"""Stage 20 authoritative PumpSwap program verification. PAPER_ONLY. Offline.

Searches this repository for official IDL, source, revisions, and test vectors.
Does not fetch HTTP/RPC, guess GlobalConfig tail offsets, or promote quotes.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.pumpswap_fee_config import (
    GLOBAL_CONFIG_DISCRIMINATOR,
    MIN_GLOBAL_CONFIG_BYTES,
)
from app.services.pumpswap_liquidity import PUMPSWAP_PROGRAM, POOL_DISCRIMINATOR
from app.services.pumpswap_pool_layout import pool_account_bytes
from app.services.pumpswap_official_layout import (
    OFFICIAL_GLOBAL_CONFIG_BYTES,
    decode_official_global_config,
    reject_unrelated_program,
)
from app.services.stage15_live_rpc import _gato_readonly
from app.services.stage19_fee_audit import (
    STAGE18_GLOBAL_CONFIG,
    STAGE18_SLOT,
    load_stage18_files,
    verify_stage18_evidence,
)

STATUS_VERIFIED = "VERIFIED"
STATUS_DOCUMENTED_NOT_LIVE = "DOCUMENTED_BUT_NOT_LIVE_VERIFIED"
STATUS_UNVERIFIED = "UNVERIFIED"
STATUS_UNSUPPORTED = "UNSUPPORTED"
UNKNOWN = "UNKNOWN"

SKIP_DIR_NAMES = {".venv", "venv", "node_modules", ".git", "__pycache__", ".pytest_cache"}
SOURCE_GLOBS = (
    "*.idl.json",
    "*idl.json",
    "*pumpswap*.json",
    "*pump-swap*.json",
    "*pumpswap*.rs",
    "*pump-swap*.rs",
    "*GlobalConfig*",
)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def isolated_stage20_dir() -> Path:
    return repo_root() / "data" / "stage20_offline"


def official_provenance_path(root: Path | None = None) -> Path:
    return (root or repo_root()) / "vendor" / "pump-fun-pump-public-docs" / "PROVENANCE.json"


def load_official_provenance(root: Path | None = None) -> dict[str, Any] | None:
    path = official_provenance_path(root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rule(status: str, *, source: str | None, version: str | None, provenance: str, notes: str) -> dict[str, Any]:
    return {
        "status": status,
        "source": source,
        "version": version,
        "provenance": provenance,
        "notes": notes,
        "executable_quote": False,
    }


def _walk_repo_files(base: Path) -> list[Path]:
    files: list[Path] = []
    for current, dirnames, filenames in os.walk(base):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIR_NAMES]
        root = Path(current)
        for name in filenames:
            files.append(root / name)
    return files


def inventory_local_authoritative_sources(root: Path | None = None) -> dict[str, Any]:
    """Walk the repo for official PumpSwap artifacts. Skips venv and node_modules."""

    base = root or repo_root()
    hits: list[dict[str, Any]] = []
    rust: list[str] = []
    skip_parents = {"stage15_live", "stage18_live", "stage19_offline", "stage20_offline"}
    for path in _walk_repo_files(base):
        try:
            rel = str(path.relative_to(base))
        except ValueError:
            rel = str(path)
        name = path.name
        if path.suffix == ".rs":
            rust.append(rel)
        matched = any(fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(rel.replace("\\", "/"), pattern) for pattern in SOURCE_GLOBS)
        if not matched:
            continue
        if path.suffix == ".json" and path.parent.name in skip_parents:
            continue
        hits.append({"path": rel, "suffix": path.suffix, "bytes": path.stat().st_size})
    idl_named = [row for row in hits if "idl" in row["path"].lower() and row["path"].endswith(".json")]
    provenance = load_official_provenance(base)
    pinned_amm = None
    if provenance:
        for item in provenance.get("files") or []:
            if isinstance(item, dict) and item.get("path") == "idl/pump_amm.json":
                pinned_amm = item
                break
    idl_program_ok = bool(
        pinned_amm
        and pinned_amm.get("program_id") == PUMPSWAP_PROGRAM
        and reject_unrelated_program(str(pinned_amm.get("program_id"))) is None
    )
    return {
        "root": str(base),
        "patterns": list(SOURCE_GLOBS),
        "official_idl_files": idl_named,
        "candidate_hits": hits,
        "rust_source_files": rust,
        "official_program_source_present": False,
        "official_idl_copied_into_repo": bool(idl_named),
        "official_idl_present": idl_program_ok,
        "official_idl_pin": pinned_amm,
        "license": (provenance or {}).get("license"),
        "copied_upstream_source": bool((provenance or {}).get("copied_upstream_source")),
        "pinned_commit": (provenance or {}).get("pinned_commit"),
        "published_revisions_present": idl_program_ok,
        "official_swap_instruction_idl_present": idl_program_ok,
        "official_test_vectors_present": False,
        "third_party_reverse_engineering_accepted": False,
        "fabricated_idl": False,
        "live_rpc": False,
        "live_http": False,
        "provenance_path": str(official_provenance_path(base)) if provenance else None,
    }


def classify_global_config_layout(
    evidence: dict[str, Any],
    inventory: dict[str, Any],
    *,
    raw_global_config: bytes | None = None,
) -> dict[str, Any]:
    missing_docs = not inventory["official_idl_present"] and not inventory["official_program_source_present"]
    pin = inventory.get("official_idl_pin") if isinstance(inventory.get("official_idl_pin"), dict) else {}
    source = pin.get("url")
    version = inventory.get("pinned_commit")
    decoded = decode_official_global_config(raw_global_config) if raw_global_config else None
    live_len = evidence.get("global_config_data_len")
    extra = decoded.get("unknown_trailing_bytes") if decoded else None
    if missing_docs:
        gap = (
            "No official PumpSwap IDL pin is present. Stage 18 live bytes are not a substitute "
            "for documented field revisions."
        )
        disc_status, size_status, field_status = STATUS_UNVERIFIED, STATUS_UNVERIFIED, STATUS_UNVERIFIED
        fee_status, recip_status, add_status, compat = (
            STATUS_UNVERIFIED,
            STATUS_UNVERIFIED,
            STATUS_UNVERIFIED,
            STATUS_UNVERIFIED,
        )
        tail_status = UNKNOWN
    else:
        gap = None
        size_ok = live_len == OFFICIAL_GLOBAL_CONFIG_BYTES and (decoded is None or decoded.get("extra_bytes") == 0)
        inspect_ok = bool(decoded and decoded.get("status") == "INSPECTED" and decoded.get("reject_reason") is None)
        disc_status = STATUS_VERIFIED if evidence.get("global_config_discriminator_ok") else STATUS_UNVERIFIED
        size_status = STATUS_VERIFIED if size_ok else STATUS_UNVERIFIED
        field_status = STATUS_VERIFIED if inspect_ok else STATUS_UNVERIFIED
        fee_status = STATUS_VERIFIED if inspect_ok else STATUS_UNVERIFIED
        recip_status = STATUS_VERIFIED if inspect_ok else STATUS_UNVERIFIED
        add_status = STATUS_VERIFIED if inspect_ok and extra == 0 else STATUS_UNVERIFIED
        compat = STATUS_VERIFIED if disc_status == STATUS_VERIFIED and size_ok and inspect_ok else STATUS_UNVERIFIED
        tail_status = "DOCUMENTED" if extra == 0 else UNKNOWN
    return {
        "program_id": PUMPSWAP_PROGRAM,
        "address": STAGE18_GLOBAL_CONFIG,
        "stage18_slot": evidence.get("snapshot_slot"),
        "live_size_bytes": live_len,
        "official_layout_bytes": OFFICIAL_GLOBAL_CONFIG_BYTES,
        "candidate_prefix_bytes": MIN_GLOBAL_CONFIG_BYTES,
        "decoded": None if decoded is None else {k: v for k, v in decoded.items() if k != "fields"} | {
            "lp_fee_basis_points": (decoded.get("fields") or {}).get("lp_fee_basis_points"),
            "protocol_fee_basis_points": (decoded.get("fields") or {}).get("protocol_fee_basis_points"),
            "coin_creator_fee_basis_points": (decoded.get("fields") or {}).get("coin_creator_fee_basis_points"),
            "buyback_basis_points": (decoded.get("fields") or {}).get("buyback_basis_points"),
            "mayhem_mode_enabled": (decoded.get("fields") or {}).get("mayhem_mode_enabled"),
            "boost_enabled": (decoded.get("fields") or {}).get("boost_enabled"),
            "is_cashback_enabled": (decoded.get("fields") or {}).get("is_cashback_enabled"),
        },
        "tail_bytes": extra if extra is not None else (
            int(live_len) - MIN_GLOBAL_CONFIG_BYTES if live_len is not None else None
        ),
        "tail_status": tail_status,
        "discriminator_hex_local": GLOBAL_CONFIG_DISCRIMINATOR.hex(),
        "pool_discriminator_hex_local": POOL_DISCRIMINATOR.hex(),
        "live_discriminator_ok": evidence.get("global_config_discriminator_ok"),
        "missing_authoritative_docs": missing_docs,
        "gap": gap,
        "rules": {
            "account_discriminator": _rule(
                disc_status,
                source=source,
                version=version,
                provenance="IDL account discriminator [149,8,156,202,160,252,176,217] matches sha256(b'account:GlobalConfig')[:8] and Stage 18.",
                notes="Official pump_amm.json + live prefix.",
            ),
            "account_size": _rule(
                size_status,
                source=source,
                version=version,
                provenance=f"Official sequential layout is {OFFICIAL_GLOBAL_CONFIG_BYTES} bytes; Stage 18 account is {live_len}.",
                notes="Live size matches the current IDL type, including boost and creator-fee-config fields.",
            ),
            "field_offsets_and_types": _rule(
                field_status,
                source=source,
                version=version,
                provenance="Field order taken from idl/pump_amm.json type globalConfig. IDL file not copied (license UNDECLARED).",
                notes="Decode of Stage 18 bytes against that order.",
            ),
            "fee_parameters": _rule(
                fee_status,
                source=source,
                version=version,
                provenance="lp/protocol/creator u64 fields at official offsets; slot-bound admin-updatable values.",
                notes="Not immortal constants.",
            ),
            "fee_recipients": _rule(
                recip_status,
                source=source,
                version=version,
                provenance="protocol_fee_recipients pubkey[8] in official type; Stage 18 decode populated eight keys.",
                notes="README also lists an example set; rotation docs exist separately.",
            ),
            "dynamic_fee_configuration": _rule(
                STATUS_DOCUMENTED_NOT_LIVE if not missing_docs else STATUS_UNVERIFIED,
                source=source,
                version=version,
                provenance="FEE_PROGRAM_README.md documents market-cap tiers for canonical pools when FeeConfig is present.",
                notes="Not confirmed that GATO used FeeConfig at slot 472553429.",
            ),
            "additional_swap_fields": _rule(
                add_status,
                source=source,
                version=version,
                provenance="Post-321-byte fields are named in the official type, not guessed from unexplained bytes.",
                notes="buyback, mayhem, cashback, boost, creator-fee-config.",
            ),
            "deployed_program_compatibility": _rule(
                compat,
                source=source,
                version=version,
                provenance="Program ID, discriminator, and 949-byte size match the pinned IDL type.",
                notes="Swap integer math is a separate rule.",
            ),
            "tail_unused_assumption": _rule(
                STATUS_UNSUPPORTED,
                source=source,
                version=version,
                provenance="Official type occupies the full 949 bytes. Claiming unused tail is false.",
                notes="Those bytes are documented fields, not padding.",
            ),
        },
        "rewrote_stage18": False,
    }


def classify_fee_application(*, official: bool = False) -> dict[str, Any]:
    docs = "pump-fun/pump-public-docs PUMP_SWAP_README.md / PUMP_SWAP_CREATOR_FEE_README.md / FEE_PROGRAM_README.md"
    missing = "No official swap instruction or fee helper is in this repository."
    src = docs if official else None
    calc = STATUS_UNVERIFIED
    charged = STATUS_DOCUMENTED_NOT_LIVE if official else STATUS_UNVERIFIED
    return {
        "authoritative_source": src,
        "gap": None if official else missing,
        "rules": {
            "lp_fees": _rule(charged, source=src, version=None, provenance="README: lp_fee_basis_points charged on buy and sell.", notes="Calculation/rounding still UNVERIFIED."),
            "protocol_fees": _rule(charged, source=src, version=None, provenance="README: protocol_fee_basis_points charged on buy and sell.", notes="v2 may keep protocol fee in the vault pending sweep."),
            "creator_fees": _rule(charged, source=src, version=None, provenance="Creator-fee readme: extra bps besides LP and protocol.", notes="Eligibility depends on pool.coin_creator / canonical pool."),
            "buy_side_fees": _rule(charged, source=src, version=None, provenance="README: fees on buy and sell, not deposit/withdraw.", notes="buy is exact-base-out; MHA helper is quote-in."),
            "sell_side_fees": _rule(charged, source=src, version=None, provenance="README: fees on sell.", notes="sell is exact-base-in / minQuoteOut."),
            "fee_rounding": _rule(calc, source=src, version=None, provenance="No official integer ceil/floor helper in the pinned markdown/IDL types.", notes="MHA ceil is not labeled official."),
            "fee_ordering": _rule(calc, source=src, version=None, provenance="Independent vs combined vs sequential ceils are not specified in the pinned docs.", notes=UNKNOWN),
            "creator_fee_eligibility": _rule(
                STATUS_DOCUMENTED_NOT_LIVE if official else STATUS_UNVERIFIED,
                source=src,
                version=None,
                provenance="coin_creator default pubkey on pre-fee pools; canonical migrate pools accrue creator fees.",
                notes="GATO canonical-pool check not completed from program PDA in this classifier.",
            ),
            "fee_recipient_accounting": _rule(
                STATUS_DOCUMENTED_NOT_LIVE if official else STATUS_UNVERIFIED,
                source=src,
                version=None,
                provenance="README: one of eight protocol recipients per swap; v2 keeps some fees for later sweep.",
                notes="Not instruction-traced on GATO.",
            ),
            "lp_fee_retention_in_reserves": _rule(
                calc,
                source=src,
                version=None,
                provenance="V2 docs say protocol and creator fees can remain in the quote vault; LP retention is not spelled out as a formula.",
                notes="MHA buy-vs-sell LP vault split stays UNVERIFIED.",
            ),
            "independent_fee_ceilings": _rule(calc, source=src, version=None, provenance="MHA convention only.", notes="Not labeled official."),
            "combined_fee_ceiling": _rule(calc, source=src, version=None, provenance=missing if not official else "Not specified in pinned docs.", notes="Not selected as verified."),
            "sequential_fee_deductions": _rule(calc, source=src, version=None, provenance=missing if not official else "Not specified in pinned docs.", notes="Not selected as verified."),
        },
    }


def classify_swap_math(*, official: bool = False) -> dict[str, Any]:
    docs = "pump-fun/pump-public-docs PUMP_SWAP_README.md"
    missing = "No official PumpSwap swap vectors or instruction math in this repository."
    src = docs if official else None
    documented = STATUS_DOCUMENTED_NOT_LIVE if official else STATUS_UNVERIFIED
    return {
        "gap": None if official else missing,
        "local_replica_is_not_onchain_proof": True,
        "rules": {
            "constant_product": _rule(documented, source=src, version=None, provenance="README: PumpSwap is a constant-product AMM. No integer x*y=k vector is published in the pin.", notes="MHA floor division is not official."),
            "integer_arithmetic": _rule(STATUS_UNVERIFIED, source=src, version=None, provenance="Pinned docs do not give ceil/floor swap helpers.", notes="MHA replica is not on-chain proof."),
            "reserve_updates": _rule(
                documented,
                source=src,
                version=None,
                provenance="effective_quote_reserves = vault + virtual_quote_reserves (signed). V2 keeps some fees in-vault.",
                notes="Stage 18 GATO pool is 301 bytes; current Pool IDL type is longer; trailing pool bytes remain partially unknown.",
            ),
            "token_decimals": _rule(STATUS_UNVERIFIED, source=src, version=None, provenance="Not specified in pinned markdown.", notes="MHA ROUND_DOWN to atoms."),
            "rounding_direction": _rule(STATUS_UNVERIFIED, source=src, version=None, provenance="Not specified.", notes=UNKNOWN),
            "minimum_output_rules": _rule(documented, source=src, version=None, provenance="buy(baseOut, maxQuoteIn); sell(baseIn, minQuoteOut).", notes="MHA simulates quote-in, which maps to a different instruction helper."),
            "buy_sell_asymmetry": _rule(documented, source=src, version=None, provenance="Documented instruction shapes differ: exact base out vs exact base in.", notes="MHA buy path is not those instructions."),
            "token_2022_transfer_fees": _rule(STATUS_UNVERIFIED, source=src, version=None, provenance="Not specified in pinned PumpSwap docs.", notes=UNKNOWN),
            "unsupported_pool_versions": _rule(
                STATUS_UNVERIFIED,
                source=src,
                version=None,
                provenance="README: shorter pools omit appended fields (read as 0/false). MHA discriminator reject is local policy.",
                notes="Not an official version table.",
            ),
        },
    }


def mha_generated_fixtures() -> list[dict[str, Any]]:
    """Self-generated cases for fail-closed tests. Not official program vectors."""

    return [
        {"id": "tiny_one_lamport", "kind": "mha_generated", "quote_in_raw": 1, "expect": "INSUFFICIENT_LIQUIDITY"},
        {"id": "ordinary_0_01_wsol", "kind": "mha_generated", "quote_in_ui": "0.01", "expect": "MHA_ESTIMATED"},
        {"id": "large_exceeds_vault", "kind": "mha_generated", "quote_in_ui": "2", "expect": "INSUFFICIENT_LIQUIDITY"},
        {"id": "high_price_impact", "kind": "mha_generated", "thin_pool": True, "expect": "HIGH_PRICE_IMPACT"},
        {"id": "rounding_one_lamport_ceils", "kind": "mha_generated", "amount": 1, "expect": "independent_ceils_total_3"},
        {"id": "creator_fee_missing", "kind": "mha_generated", "creator_bps": None, "expect": "MISSING_FEE_DATA"},
        {"id": "creator_fee_zero_explicit", "kind": "mha_generated", "creator_bps": 0, "expect": "MHA_ESTIMATED"},
        {"id": "buy_and_sell_round_trip", "kind": "mha_generated", "expect": "MHA_ESTIMATED"},
        {"id": "insufficient_liquidity", "kind": "mha_generated", "quote_in_raw": 10**18, "expect": "INSUFFICIENT_LIQUIDITY"},
        {"id": "unsupported_lp_bps", "kind": "mha_generated", "lp_bps": 25, "expect": "UNSUPPORTED_POOL_MECHANICS"},
    ]


def stage18_global_config_bytes(record: dict[str, Any]) -> bytes | None:
    payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
    calls = payload.get("calls") if isinstance(payload.get("calls"), list) else []
    snap = next((item for item in calls if item.get("kind") == "snapshot"), None)
    if not isinstance(snap, dict) or not isinstance(snap.get("rpc_result"), dict):
        return None
    values = snap["rpc_result"].get("value") if isinstance(snap["rpc_result"].get("value"), list) else []
    if len(values) < 6 or not isinstance(values[5], dict):
        return None
    return pool_account_bytes(values[5])


def compatibility_summary(layout: dict[str, Any], fees: dict[str, Any], math: dict[str, Any], *, official: bool = False) -> dict[str, Any]:
    rules = {}
    rules.update({f"global_config.{key}": value for key, value in layout["rules"].items()})
    rules.update({f"fees.{key}": value for key, value in fees["rules"].items()})
    rules.update({f"swap.{key}": value for key, value in math["rules"].items()})
    counts = {STATUS_VERIFIED: 0, STATUS_DOCUMENTED_NOT_LIVE: 0, STATUS_UNVERIFIED: 0, STATUS_UNSUPPORTED: 0}
    for item in rules.values():
        counts[str(item["status"])] = counts.get(str(item["status"]), 0) + 1
    verified = counts[STATUS_VERIFIED]
    return {
        "counts": counts,
        "any_verified_program_rule": verified > 0,
        "allows_executable_quote": False,
        "executable_quote": False,
        "reason": (
            "Official IDL pin documents GlobalConfig layout. Unverified fee rounding and "
            "swap integer math still block executable quotes."
            if official
            else "Zero official IDL/source/test-vector hits in-repo. Unverified fee and layout "
            "rules cannot become executable quote eligibility."
        ),
        "rules": rules,
    }


def run_stage20_program_verification(
    *,
    settings: Settings | None = None,
    evidence_root: Path | str | None = None,
    workdir: Path | str | None = None,
    search_root: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    out = Path(workdir) if workdir is not None else isolated_stage20_dir()
    out.mkdir(parents=True, exist_ok=True)
    inventory = inventory_local_authoritative_sources(Path(search_root) if search_root else repo_root())
    evidence_dir = Path(evidence_root) if evidence_root is not None else repo_root() / "data" / "stage18_live"
    ledger_path = evidence_dir / "rpc_ledger.json"
    report_path = evidence_dir / "report.json"
    before_ledger = _sha256_file(ledger_path)
    before_report = _sha256_file(report_path)
    record, report, _, _ = load_stage18_files(root=evidence_dir)
    evidence = verify_stage18_evidence(record, report)
    official = bool(inventory.get("official_idl_present"))
    layout = classify_global_config_layout(
        evidence, inventory, raw_global_config=stage18_global_config_bytes(record)
    )
    fees = classify_fee_application(official=official)
    math = classify_swap_math(official=official)
    summary = compatibility_summary(layout, fees, math, official=official)
    try:
        gato = _gato_readonly()
    except Exception as exc:
        gato = {"error": str(exc), "production_writes": False}
    envelope: dict[str, Any] = {
        "stage": 20,
        "offline_only": True,
        "live_rpc": False,
        "live_http": False,
        "production_writes": False,
        "buy_sell": False,
        "scheduler": False,
        "fastapi_lifespan_started": False,
        "executable_quote": False,
        "paper_fee_bps_unchanged": settings.paper_fee_bps,
        "paper_slippage_bps_unchanged": settings.paper_slippage_bps,
        "paper_max_quote_age_seconds_unchanged": settings.paper_max_quote_age_seconds,
        "inventory": inventory,
        "stage18_evidence": {
            "slot": evidence.get("snapshot_slot"),
            "expected_slot": STAGE18_SLOT,
            "consumed_two_attempts": evidence.get("consumed_two_attempts"),
            "global_config_data_len": evidence.get("global_config_data_len"),
            "lp_fee_basis_points": evidence.get("lp_fee_basis_points"),
            "protocol_fee_basis_points": evidence.get("protocol_fee_basis_points"),
            "coin_creator_fee_basis_points": evidence.get("coin_creator_fee_basis_points"),
        },
        "stage18_ledger_sha256_before": before_ledger,
        "stage18_report_sha256_before": before_report,
        "stage18_ledger_sha256_after": _sha256_file(ledger_path),
        "stage18_report_sha256_after": _sha256_file(report_path),
        "stage18_unchanged": before_ledger == _sha256_file(ledger_path) and before_report == _sha256_file(report_path),
        "global_config_layout": layout,
        "fee_application": fees,
        "swap_math": math,
        "authoritative_test_vectors": [],
        "mha_generated_fixtures": mha_generated_fixtures(),
        "compatibility": summary,
        "gato_readonly": gato,
        "catalog_fingerprint": database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}"),
        "stopped_without_guessing_tail_offsets": True,
    }
    if not inventory["official_idl_present"] and not inventory["official_program_source_present"]:
        envelope["research_stopped"] = "NO_AUTHORITATIVE_LOCAL_SOURCE"
    (out / "report.json").write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_written"] = True
    return envelope
