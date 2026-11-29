"""Stage 22 official SDK fee and quote verification. PAPER_ONLY.

Public npm HTTP was used once to pin 2.1.0. Runtime is offline.
Does not modify the production quote simulator, Stage 18 files, .env, or thresholds.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.data_protection import database_identity, project_live_catalog_path
from app.services.pumpswap_amm_reference import raw_from_ui, ui_from_raw
from app.services.pumpswap_official_layout import decode_official_global_config
from app.services.pumpswap_official_pool_layout import (
    DEFAULT_PUBKEY,
    POOL_ACCOUNT_NEW_SIZE,
    POOL_SIZE,
    decode_stage18_pool,
)
from app.services.pumpswap_sdk_reference import (
    EVIDENCE_DOCS,
    EVIDENCE_MHA,
    EVIDENCE_SDK,
    SDK_PACKAGE,
    SDK_VERSION,
    SdkFeeTier,
    SdkFees,
    buy_base_input,
    buy_quote_input,
    calculate_fee_tier,
    compute_fees_bps,
    exact_quote_in_fees,
    sdk_fee,
    sell_base_input,
    sell_quote_input,
)
from app.services.pumpswap_virtual_reserves import UNKNOWN, effective_quote_reserves
from app.services.stage15_live_rpc import _gato_readonly
from app.services.stage19_fee_audit import WSOL_TRADE_SIZES, load_stage18_files, verify_stage18_evidence
from app.services.stage20_program_verification import (
    STATUS_DOCUMENTED_NOT_LIVE,
    STATUS_UNSUPPORTED,
    STATUS_UNVERIFIED,
    STATUS_VERIFIED,
    _rule,
    run_stage20_program_verification,
    stage18_global_config_bytes,
)

PRODUCTION_SIMULATOR = "app/services/pumpswap_quote_simulation.py"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def isolated_stage22_dir() -> Path:
    return repo_root() / "data" / "stage22_offline"


def sdk_provenance_path(root: Path | None = None) -> Path:
    return (root or repo_root()) / "vendor" / "pump-fun-pump-swap-sdk" / "PROVENANCE.json"


def _sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sdk_provenance_integrity(root: Path | None = None) -> dict[str, Any]:
    base = root or repo_root()
    path = sdk_provenance_path(base)
    if not path.exists():
        return {"ok": False, "reason": "MISSING_PROVENANCE", "executable_quote": False}
    data = json.loads(path.read_text(encoding="utf-8"))
    vendor = path.parent
    mismatches: list[str] = []
    for item in data.get("files") or []:
        rel = str(item.get("path") or "").replace("\\", "/")
        file_path = vendor / rel
        if not file_path.exists():
            mismatches.append(f"missing:{rel}")
            continue
        digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
        if digest != item.get("sha256"):
            mismatches.append(f"hash:{rel}")
        if item.get("bytes") is not None and file_path.stat().st_size != item["bytes"]:
            mismatches.append(f"size:{rel}")
    tarball = vendor / "pump-swap-sdk-2.1.0.tgz"
    tarball_ok = tarball.exists() and hashlib.sha256(tarball.read_bytes()).hexdigest() == data.get("tarball_sha256")
    return {
        "ok": not mismatches and tarball_ok and data.get("license") == "MIT" and data.get("pinned_version") == SDK_VERSION,
        "path": str(path),
        "package": data.get("package"),
        "publisher": data.get("publisher"),
        "pinned_version": data.get("pinned_version"),
        "license": data.get("license"),
        "dist_integrity": data.get("dist_integrity"),
        "dist_shasum": data.get("dist_shasum"),
        "tarball_sha256": data.get("tarball_sha256"),
        "gitHead": data.get("gitHead"),
        "github_public_clone": data.get("github_public_clone"),
        "npm_install_run": data.get("npm_install_run"),
        "install_scripts_executed": data.get("install_scripts_executed"),
        "copied_upstream_source": data.get("copied_upstream_source"),
        "idl_copied": data.get("idl_copied"),
        "mismatches": mismatches,
        "tarball_ok": tarball_ok,
        "executable_quote": False,
        "on_chain_proof": False,
    }


def overlay_compatibility(stage20: dict[str, Any]) -> dict[str, Any]:
    summary = dict(stage20.get("compatibility") or {})
    rules = dict(summary.get("rules") or {})
    src = f"{SDK_PACKAGE}@{SDK_VERSION}"
    documented = STATUS_DOCUMENTED_NOT_LIVE
    rules["fees.fee_rounding"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="util.ts fee() = ceilDiv(amount * bps, 10000); independent per LP/protocol/creator.",
        notes="SDK reference, not live instruction trace. buy.ts comment saying floor is wrong vs util.ts.",
    )
    rules["fees.fee_ordering"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="Independent ceils on the same net/gross quote, then optional shave so net+fees fit the budget.",
        notes="Not sequential remaining. Combined bps only estimates net via floor(quote*10000/(10000+total)).",
    )
    rules["fees.independent_fee_ceilings"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="Each of lp/protocol/creator uses fee() separately on the same amount.",
        notes="Sums can exceed combined-bps ceil; exact-quote-in shaves the net.",
    )
    rules["fees.combined_fee_ceiling"] = _rule(
        STATUS_UNSUPPORTED,
        source=src,
        version=SDK_VERSION,
        provenance="SDK does not charge a single combined ceil as the three fee amounts.",
        notes="Do not assume 20+5+5 independent ceils equal one 30 bps ceil in all sizes.",
    )
    rules["fees.sequential_fee_deductions"] = _rule(
        STATUS_UNSUPPORTED,
        source=src,
        version=SDK_VERSION,
        provenance="SDK does not apply fees sequentially on remaining quote.",
        notes="",
    )
    rules["fees.lp_fees"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="LP fee ceil on quote-in (buy) or quote-out (sell). Sell LP stays in reserves.",
        notes="Not live-traced on GATO.",
    )
    rules["fees.protocol_fees"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="Protocol fee independent ceil. v2 accrues in Pool.protocolFees; buyback is a slice paid in-trade.",
        notes="buyback_basis_points is not a fourth swap bps in computeFeesBps.",
    )
    rules["fees.creator_fees"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="Zero when coinCreator is the default pubkey; else independent ceil.",
        notes="Canonical + FeeConfig tiers can replace GlobalConfig creator bps.",
    )
    rules["fees.creator_fee_eligibility"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="isPumpPool = pool.creator == pump pool-authority PDA(baseMint).",
        notes="FeeConfig account was not in the Stage 18 snapshot.",
    )
    rules["fees.lp_fee_retention_in_reserves"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="sellAmounts: LP remains; protocol+creator leave user proceeds. v2 keeps those in vault buckets.",
        notes="",
    )
    rules["fees.fee_recipient_accounting"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="v2: protocolFees+creatorFees in pool; sweeps later. Buyback paid during trade from protocol slice.",
        notes="Recipient selection uses Math.random in SDK helpers; not used here.",
    )
    rules["swap.integer_arithmetic"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="Constant product with BN.div floor; buy exact-base-out uses ceilDiv; buyQuoteInput subtracts 1 lamport before AMM.",
        notes="Not on-chain proof.",
    )
    rules["swap.rounding_direction"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="Fees ceil; AMM quotients floor except buyBaseInput quote_in and sellQuoteInput inverses which ceilDiv.",
        notes="",
    )
    rules["swap.reserve_updates"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="Pricing uses vault + signed virtual_quote_reserves. Liquidity = vault - protocolFees - creatorFees.",
        notes="Stage 18 GATO pool is 301 bytes; IDL/SDK POOL_SIZE is 287.",
    )
    rules["swap.buy_sell_asymmetry"] = _rule(
        documented,
        source=src,
        version=SDK_VERSION,
        provenance="buyBaseInput exact-base-out; buyQuoteInput exact-quote-in with net-1; sellBaseInput exact-base-in.",
        notes="MHA production path is quote-in round-trip without the SDK net-1 term.",
    )
    rules["swap.token_2022_transfer_fees"] = _rule(
        STATUS_UNVERIFIED,
        source=src,
        version=SDK_VERSION,
        provenance="Pricing helpers operate on raw amounts. Transfer-fee withholding is not in fee()/buy/sell helpers.",
        notes=UNKNOWN,
    )
    counts = {STATUS_VERIFIED: 0, STATUS_DOCUMENTED_NOT_LIVE: 0, STATUS_UNVERIFIED: 0, STATUS_UNSUPPORTED: 0}
    for item in rules.values():
        counts[str(item["status"])] = counts.get(str(item["status"]), 0) + 1
    summary["rules"] = rules
    summary["counts"] = counts
    summary["allows_executable_quote"] = False
    summary["executable_quote"] = False
    summary["sdk_parity_is_not_onchain_proof"] = True
    summary["reason"] = (
        "SDK 2.1.0 documents fee rounding and signed virtual reserves. Stage 18 still lacks "
        "FeeConfig and mint supply. Executable quotes stay disabled."
    )
    return summary


def _pct_diff(previous: Decimal | None, current: Decimal | None) -> str | None:
    if previous is None or current is None:
        return None
    if previous == 0:
        return None if current == 0 else UNKNOWN
    return str((current - previous) / previous * Decimal(100))


def reference_cases() -> list[dict[str, Any]]:
    fees = SdkFees(20, 5, 5)
    base, quote = 1_000_000_000, 1_000_000_000
    tiny = 1
    ordinary = 10_000_000
    large = 250_000_000
    cases: list[dict[str, Any]] = []

    buy_tiny = buy_quote_input(
        quote=tiny, base_reserve=base, quote_reserve=quote, virtual_quote_reserves=0, fees=fees, coin_creator=DEFAULT_PUBKEY
    )
    cases.append({"id": "tiny_buy_quote_in", "evidence": EVIDENCE_SDK, "result": buy_tiny})

    independent = sdk_fee(ordinary, 20) + sdk_fee(ordinary, 5) + sdk_fee(ordinary, 5)
    combined = sdk_fee(ordinary, 30)
    cases.append(
        {
            "id": "independent_vs_combined_ceil",
            "evidence": EVIDENCE_SDK,
            "independent_sum": independent,
            "combined_one_ceil": combined,
            "equal": independent == combined,
        }
    )

    creator = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
    buy_ord = buy_quote_input(
        quote=ordinary, base_reserve=base, quote_reserve=quote, virtual_quote_reserves=0, fees=fees, coin_creator=creator
    )
    sell_ord = sell_base_input(
        base=buy_ord["base"],
        base_reserve=base - buy_ord["base"],
        quote_reserve=quote + buy_ord["internal_quote_without_fees"],
        virtual_quote_reserves=0,
        fees=fees,
        coin_creator=creator,
        fee_buckets_total=0,
    )
    cases.append({"id": "ordinary_buy_then_sell", "evidence": EVIDENCE_SDK, "buy": buy_ord, "sell": sell_ord})

    buy_large = buy_quote_input(
        quote=large, base_reserve=base, quote_reserve=quote, virtual_quote_reserves=0, fees=fees, coin_creator=DEFAULT_PUBKEY
    )
    cases.append({"id": "large_buy_quote_in", "evidence": EVIDENCE_SDK, "result": buy_large})

    pos = buy_quote_input(
        quote=ordinary, base_reserve=base, quote_reserve=quote, virtual_quote_reserves=50_000, fees=fees, coin_creator=DEFAULT_PUBKEY
    )
    neg = buy_quote_input(
        quote=ordinary, base_reserve=base, quote_reserve=quote, virtual_quote_reserves=-50_000, fees=fees, coin_creator=DEFAULT_PUBKEY
    )
    cases.append({"id": "positive_virtual_reserves", "evidence": EVIDENCE_SDK, "result": pos})
    cases.append({"id": "negative_virtual_reserves", "evidence": EVIDENCE_SDK, "result": neg})

    exact_out = buy_base_input(
        base=1_000, base_reserve=base, quote_reserve=quote, virtual_quote_reserves=0, fees=fees, coin_creator=DEFAULT_PUBKEY
    )
    exact_in_fees = exact_quote_in_fees(ordinary, fees)
    sell_exact_out = sell_quote_input(
        quote=ordinary // 2, base_reserve=base, quote_reserve=quote, virtual_quote_reserves=0, fees=fees, coin_creator=DEFAULT_PUBKEY
    )
    cases.append({"id": "exact_base_out_buy", "evidence": EVIDENCE_SDK, "result": exact_out})
    cases.append({"id": "exact_quote_in_fee_split", "evidence": EVIDENCE_SDK, "result": exact_in_fees})
    cases.append({"id": "exact_quote_out_sell", "evidence": EVIDENCE_SDK, "result": sell_exact_out})

    tiers = [
        SdkFeeTier(100_000_000_000_000, SdkFees(15, 5, 5)),
        SdkFeeTier(500_000_000_000_000, SdkFees(20, 5, 5)),
        SdkFeeTier(2_500_000_000_000_000, SdkFees(15, 2, 3)),
    ]
    cases.append(
        {
            "id": "dynamic_fee_tiers",
            "evidence": EVIDENCE_SDK,
            "below_first": calculate_fee_tier(tiers, 1),
            "mid": calculate_fee_tier(tiers, 500_000_000_000_000),
            "last": calculate_fee_tier(tiers, 2_500_000_000_000_001),
        }
    )
    cases.append(
        {
            "id": "fee_retention_and_sweeps",
            "evidence": EVIDENCE_DOCS,
            "protocol_and_creator_stay_in_vault_until_sweep": True,
            "lp_stays_in_reserves_on_sell": True,
            "buyback_is_protocol_slice_not_fourth_bps": True,
        }
    )
    cases.append(
        {
            "id": "token_2022_transfer_fees",
            "evidence": EVIDENCE_SDK,
            "supported_in_fee_helpers": False,
            "status": STATUS_UNVERIFIED,
            "note": "SDK pricing uses raw amounts; transfer-fee extension is not applied in fee()/buy/sell.",
        }
    )
    cases.append(
        {
            "id": "unknown_virtual_not_zero",
            "evidence": EVIDENCE_MHA,
            "result": effective_quote_reserves(
                quote_vault_balance=quote, virtual_quote_reserves=UNKNOWN, protocol_fees=0, creator_fees=0
            ).reject_reason,
        }
    )
    return cases


def historical_comparisons(report: dict[str, Any], pool: dict[str, Any], gc: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any]:
    fields = pool.get("fields") or {}
    virtual = fields.get("virtual_quote_reserves")
    protocol_fees = fields.get("protocol_fees")
    creator_fees = fields.get("creator_fees")
    coin_creator = fields.get("coin_creator")
    blocked_dynamic = {
        "status": "BLOCKED",
        "reason": "Stage 18 snapshot has no FeeConfig account and no base mint supply; dynamic tiers cannot be priced.",
        "missing_inputs": ["FeeConfig", "base_mint_supply"],
        "network_fee": UNKNOWN,
        "priority_fee": UNKNOWN,
        "executable_quote": False,
        "evidence": EVIDENCE_SDK,
    }
    if virtual is UNKNOWN or protocol_fees is UNKNOWN or creator_fees is UNKNOWN:
        return {
            "status": "BLOCKED",
            "reason": "Pool field required for SDK pricing is UNKNOWN on this snapshot.",
            "virtual_quote_reserves": virtual,
            "protocol_fees": protocol_fees,
            "creator_fees": creator_fees,
            "dynamic_fee_schedule": blocked_dynamic,
            "executable_quote": False,
        }
    quote_raw = int(observation.get("quote_reserve_raw") or 0)
    base_raw = int(observation.get("base_reserve_raw") or 0)
    lp = int((gc.get("fields") or {}).get("lp_fee_basis_points") or 0)
    protocol = int((gc.get("fields") or {}).get("protocol_fee_basis_points") or 0)
    creator = int((gc.get("fields") or {}).get("coin_creator_fee_basis_points") or 0)
    fees = SdkFees(lp, protocol, creator)
    if isinstance(coin_creator, str) and coin_creator == DEFAULT_PUBKEY:
        charged = SdkFees(lp, protocol, 0)
    else:
        charged = fees
    buckets = int(protocol_fees) + int(creator_fees)
    quote_decimals = int(observation.get("quote_decimals") or 9)
    base_decimals = int(observation.get("base_decimals") or 6)
    sims = ((report.get("snapshot") or {}).get("wsol_simulations")) or []
    rows = []
    for size in WSOL_TRADE_SIZES:
        quote_in = raw_from_ui(size, quote_decimals)
        prev = next((item for item in sims if item.get("quote_in_wsol") == str(size)), None)
        try:
            buy = buy_quote_input(
                quote=quote_in,
                base_reserve=base_raw,
                quote_reserve=quote_raw,
                virtual_quote_reserves=int(virtual),
                fees=charged,
                coin_creator=str(coin_creator),
            )
            sell = sell_base_input(
                base=buy["base"],
                base_reserve=base_raw - buy["base"],
                quote_reserve=quote_raw + buy["internal_quote_without_fees"],
                virtual_quote_reserves=int(virtual),
                fees=charged,
                coin_creator=str(coin_creator),
                fee_buckets_total=buckets,
            )
            sdk_buy_ui = ui_from_raw(buy["base"], base_decimals)
            sdk_sell_ui = ui_from_raw(sell["ui_quote"], quote_decimals)
            mha_buy = Decimal(str(prev["buy_base_ui"])) if prev and prev.get("buy_base_ui") is not None else None
            mha_sell = Decimal(str(prev["sell_quote_ui"])) if prev and prev.get("sell_quote_ui") is not None else None
            rows.append(
                {
                    "quote_in_wsol": str(size),
                    "status": "COMPARED",
                    "previous_mha_buy_base_ui": None if mha_buy is None else str(mha_buy),
                    "sdk_buy_base_ui": str(sdk_buy_ui),
                    "buy_abs_diff": None if mha_buy is None else str(sdk_buy_ui - mha_buy),
                    "buy_pct_diff": _pct_diff(mha_buy, sdk_buy_ui),
                    "previous_mha_sell_quote_ui": None if mha_sell is None else str(mha_sell),
                    "sdk_sell_quote_ui": str(sdk_sell_ui),
                    "sell_abs_diff": None if mha_sell is None else str(sdk_sell_ui - mha_sell),
                    "sell_pct_diff": _pct_diff(mha_sell, sdk_sell_ui),
                    "explanation": (
                        "MHA charges independent ceils on gross quote-in then floors the AMM. "
                        "SDK buyQuoteInput floors net = quote*10000/(10000+totalFeeBps), independent-ceils on net, "
                        "shaves to budget, then AMM-inputs net-1 against vault+virtual. "
                        "FeeConfig/mint-supply missing so this uses GlobalConfig 20/5/5 fallback only."
                    ),
                    "network_fee": UNKNOWN,
                    "priority_fee": UNKNOWN,
                    "executable_quote": False,
                    "evidence": EVIDENCE_SDK,
                    "fee_config": "null_globalconfig_fallback",
                    "virtual_quote_reserves": int(virtual),
                    "fee_buckets_total": buckets,
                }
            )
        except Exception as exc:
            rows.append(
                {
                    "quote_in_wsol": str(size),
                    "status": "BLOCKED",
                    "reason": str(exc),
                    "network_fee": UNKNOWN,
                    "priority_fee": UNKNOWN,
                    "executable_quote": False,
                }
            )
    return {
        "status": "COMPARED_WITH_GLOBALCONFIG_FALLBACK",
        "on_chain_fee_schedule": blocked_dynamic,
        "rows": rows,
        "executable_quote": False,
    }


def run_stage22_sdk_verification(
    *,
    settings: Settings | None = None,
    evidence_root: Path | str | None = None,
    workdir: Path | str | None = None,
    search_root: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    out = Path(workdir) if workdir is not None else isolated_stage22_dir()
    out.mkdir(parents=True, exist_ok=True)
    pin = sdk_provenance_integrity(Path(search_root) if search_root else None)
    simulator = repo_root() / PRODUCTION_SIMULATOR
    before_sim = _sha256_file(simulator)
    evidence_dir = Path(evidence_root) if evidence_root is not None else repo_root() / "data" / "stage18_live"
    ledger_path = evidence_dir / "rpc_ledger.json"
    report_path = evidence_dir / "report.json"
    before_ledger = _sha256_file(ledger_path)
    before_report = _sha256_file(report_path)
    record, report, _, _ = load_stage18_files(root=evidence_dir)
    evidence = verify_stage18_evidence(record, report)
    pool = decode_stage18_pool(record)
    raw_gc = stage18_global_config_bytes(record)
    gc = decode_official_global_config(raw_gc or b"")
    observation = (report.get("snapshot") or {}).get("observation") or {}
    priced = effective_quote_reserves(
        quote_vault_balance=int(observation["quote_reserve_raw"]) if observation.get("quote_reserve_raw") is not None else None,
        virtual_quote_reserves=(pool.get("fields") or {}).get("virtual_quote_reserves"),
        protocol_fees=(pool.get("fields") or {}).get("protocol_fees"),
        creator_fees=(pool.get("fields") or {}).get("creator_fees"),
    )
    stage20 = run_stage20_program_verification(
        settings=settings,
        evidence_root=evidence_dir,
        workdir=out / "stage20_rerun",
        search_root=search_root,
    )
    compatibility = overlay_compatibility(stage20)
    historical = historical_comparisons(report, pool, gc, observation)
    try:
        gato = _gato_readonly()
    except Exception as exc:
        gato = {"error": str(exc), "production_writes": False}
    envelope: dict[str, Any] = {
        "stage": 22,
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
        "sdk": pin,
        "fee_findings": {
            "lp": "Independent ceil on the quote amount that prices the swap (buy net or sell gross).",
            "protocol": "Independent ceil on the same amount. v2 retains un-swept remainder in Pool.protocolFees.",
            "creator": "Independent ceil unless coinCreator is default pubkey (then 0).",
            "buyback": "Slice of protocol fee paid in-trade; not a fourth computeFeesBps field.",
            "dynamic_tiers": "Canonical SOL-like pools use FeeConfig.feeTiers by market cap; non-canonical use flatFees.",
            "rounding": "ceilDiv(amount * bps, 10000) per component; not a single combined ceil.",
            "buy_quote_in": "floor(quote * 10000 / (10000+totalFeeBps)) then shave; AMM uses net-1.",
            "three_fields_need_not_equal_effective_fee": True,
            "on_chain_proof": False,
            "evidence": EVIDENCE_SDK,
        },
        "virtual_reserves": {
            "status": priced.status,
            "reject_reason": priced.reject_reason,
            "effective_quote_reserves": priced.effective_quote_reserves,
            "real_quote_liquidity": priced.real_quote_liquidity,
            "boost_sigma": priced.boost_sigma,
            "virtual_quote_reserves": priced.virtual_quote_reserves,
            "unknown_not_coerced_to_zero": True,
            "production_quote_path_modified": False,
            "evidence": EVIDENCE_SDK,
        },
        "stage18_pool": {
            "status": pool.get("status"),
            "reject_reason": pool.get("reject_reason"),
            "data_len": pool.get("data_len"),
            "pool_size_sdk": POOL_SIZE,
            "pool_account_new_size": POOL_ACCOUNT_NEW_SIZE,
            "unknown_trailing_bytes": pool.get("unknown_trailing_bytes"),
            "canonical_pump_pool": pool.get("canonical_pump_pool"),
            "pool_authority_pda": pool.get("pool_authority_pda"),
            "fields": {
                "creator": (pool.get("fields") or {}).get("creator"),
                "base_mint": (pool.get("fields") or {}).get("base_mint"),
                "quote_mint": (pool.get("fields") or {}).get("quote_mint"),
                "coin_creator": (pool.get("fields") or {}).get("coin_creator"),
                "virtual_quote_reserves": (pool.get("fields") or {}).get("virtual_quote_reserves"),
                "creator_fee_bps": (pool.get("fields") or {}).get("creator_fee_bps"),
                "is_mayhem_mode": (pool.get("fields") or {}).get("is_mayhem_mode"),
                "is_cashback_coin": (pool.get("fields") or {}).get("is_cashback_coin"),
                "is_holder_reward": (pool.get("fields") or {}).get("is_holder_reward"),
                "protocol_fees": (pool.get("fields") or {}).get("protocol_fees"),
                "creator_fees": (pool.get("fields") or {}).get("creator_fees"),
            },
            "cannot_establish": [
                "FeeConfig account bytes (not in the six-account snapshot)",
                "base mint supply (mint account in snapshot is not decoded as supply for market cap)",
                "meaning of 14 bytes after offset 287 on the 301-byte pool",
                "whether v1 or v2 trade instructions would execute",
                "Token-2022 transfer fee on this pool (quote is WSOL)",
            ],
            "same_slot": evidence.get("slot") if isinstance(evidence, dict) else None,
        },
        "stage18_global_config": {
            "status": gc.get("status"),
            "reject_reason": gc.get("reject_reason"),
            "data_len": gc.get("data_len"),
            "lp_fee_basis_points": (gc.get("fields") or {}).get("lp_fee_basis_points"),
            "protocol_fee_basis_points": (gc.get("fields") or {}).get("protocol_fee_basis_points"),
            "coin_creator_fee_basis_points": (gc.get("fields") or {}).get("coin_creator_fee_basis_points"),
            "buyback_basis_points": (gc.get("fields") or {}).get("buyback_basis_points"),
            "creator_fee_configurable": (gc.get("fields") or {}).get("creator_fee_configurable"),
            "boost_enabled": (gc.get("fields") or {}).get("boost_enabled"),
        },
        "reference_tests": reference_cases(),
        "historical_simulation": historical,
        "compatibility": compatibility,
        "production_simulator_sha256_before": before_sim,
        "production_simulator_sha256_after": _sha256_file(simulator),
        "production_simulator_modified": False,
        "stage18_ledger_sha256": before_ledger,
        "stage18_report_sha256": before_report,
        "stage18_files_rewritten": False,
        "gato_readonly": gato,
        "catalog_fingerprint": database_identity(f"sqlite:///{project_live_catalog_path().as_posix()}"),
        "sdk_parity_is_not_onchain_proof": True,
    }
    envelope["production_simulator_modified"] = envelope["production_simulator_sha256_before"] != envelope["production_simulator_sha256_after"]
    (out / "report.json").write_text(json.dumps(envelope, indent=2, default=str), encoding="utf-8")
    assert hashlib.sha256(ledger_path.read_bytes()).hexdigest() == before_ledger
    assert hashlib.sha256(report_path.read_bytes()).hexdigest() == before_report
    return envelope
