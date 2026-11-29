"""Stage 21 official PumpSwap source pin. PAPER_ONLY.

GitHub/docs HTTP was used once to record hashes. Runtime is offline: it reads
PROVENANCE.json and Stage 18 bytes. The IDL is not copied (license UNDECLARED).
Does not modify the production quote simulator or Stage 18 files.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.services.pumpswap_official_layout import (
    BONDING_CURVE_PROGRAM_ID,
    EXPECTED_PROGRAM_ID,
    OFFICIAL_GLOBAL_CONFIG_BYTES,
    decode_official_global_config,
    reject_unrelated_program,
)
from app.services.stage20_program_verification import (
    load_official_provenance,
    official_provenance_path,
    run_stage20_program_verification,
    stage18_global_config_bytes,
)
from app.services.stage19_fee_audit import load_stage18_files


def isolated_stage21_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "stage21_offline"


def provenance_integrity(root: Path | None = None) -> dict[str, Any]:
    path = official_provenance_path(root)
    data = load_official_provenance(root)
    if data is None:
        return {"ok": False, "reason": "MISSING_PROVENANCE", "executable_quote": False}
    files = data.get("files") if isinstance(data.get("files"), list) else []
    amm = next((item for item in files if isinstance(item, dict) and item.get("path") == "idl/pump_amm.json"), None)
    pump = next((item for item in files if isinstance(item, dict) and item.get("path") == "idl/pump.json"), None)
    program_error = reject_unrelated_program(str((amm or {}).get("program_id") or ""))
    return {
        "ok": program_error is None and bool(amm and amm.get("sha256") and data.get("pinned_commit")),
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None,
        "publisher": data.get("publisher"),
        "repository": data.get("repository"),
        "pinned_commit": data.get("pinned_commit"),
        "license": data.get("license"),
        "copied_upstream_source": data.get("copied_upstream_source"),
        "amm_sha256": (amm or {}).get("sha256"),
        "amm_program_id": (amm or {}).get("program_id"),
        "pump_program_id": (pump or {}).get("program_id"),
        "bonding_curve_rejected": (pump or {}).get("program_id") == BONDING_CURVE_PROGRAM_ID,
        "program_error": program_error,
        "official_layout_bytes": OFFICIAL_GLOBAL_CONFIG_BYTES,
        "executable_quote": False,
    }


def run_stage21_source_acquisition(
    *,
    settings: Settings | None = None,
    evidence_root: Path | str | None = None,
    workdir: Path | str | None = None,
    search_root: Path | str | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    out = Path(workdir) if workdir is not None else isolated_stage21_dir()
    out.mkdir(parents=True, exist_ok=True)
    pin = provenance_integrity(Path(search_root) if search_root else None)
    classifier = run_stage20_program_verification(
        settings=settings,
        evidence_root=evidence_root,
        workdir=out / "stage20_rerun",
        search_root=search_root,
    )
    record, _report, ledger_path, report_path = load_stage18_files(
        root=Path(evidence_root) if evidence_root is not None else None
    )
    raw = stage18_global_config_bytes(record)
    decoded = decode_official_global_config(raw) if raw else {"reject_reason": "MISSING_ACCOUNT"}
    envelope: dict[str, Any] = {
        "stage": 21,
        "live_rpc": False,
        "live_http": False,
        "market_http": False,
        "production_writes": False,
        "buy_sell": False,
        "scheduler": False,
        "executable_quote": False,
        "paper_fee_bps_unchanged": settings.paper_fee_bps,
        "paper_slippage_bps_unchanged": settings.paper_slippage_bps,
        "expected_program_id": EXPECTED_PROGRAM_ID,
        "provenance": pin,
        "stage18_ledger_sha256": hashlib.sha256(ledger_path.read_bytes()).hexdigest(),
        "stage18_report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        "official_decode": {
            "status": decoded.get("status"),
            "reject_reason": decoded.get("reject_reason"),
            "data_len": decoded.get("data_len"),
            "expected_bytes": decoded.get("expected_bytes"),
            "unknown_trailing_bytes": decoded.get("unknown_trailing_bytes"),
            "lp_fee_basis_points": (decoded.get("fields") or {}).get("lp_fee_basis_points"),
            "protocol_fee_basis_points": (decoded.get("fields") or {}).get("protocol_fee_basis_points"),
            "coin_creator_fee_basis_points": (decoded.get("fields") or {}).get("coin_creator_fee_basis_points"),
            "buyback_basis_points": (decoded.get("fields") or {}).get("buyback_basis_points"),
            "mayhem_mode_enabled": (decoded.get("fields") or {}).get("mayhem_mode_enabled"),
            "boost_enabled": (decoded.get("fields") or {}).get("boost_enabled"),
            "creator_fee_configurable": (decoded.get("fields") or {}).get("creator_fee_configurable"),
            "max_configurable_creator_fee_bps": (decoded.get("fields") or {}).get("max_configurable_creator_fee_bps"),
        },
        "classifier": {
            "research_stopped": classifier.get("research_stopped"),
            "compatibility": classifier.get("compatibility"),
            "executable_quote": classifier.get("executable_quote"),
        },
        "production_simulator_modified": False,
        "stage18_rewritten": False,
    }
    (out / "report.json").write_text(json.dumps(envelope, default=str, indent=2), encoding="utf-8")
    envelope["isolated_report_written"] = True
    return envelope
