"""Stage 21 official source pin. No Solana RPC. No production writes."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.config import get_settings
from app.services.pumpswap_fee_config import GLOBAL_CONFIG_DISCRIMINATOR, encode_pumpswap_global_config
from app.services.pumpswap_liquidity import GATO_MINT, PUMPSWAP_PROGRAM
from app.services.pumpswap_official_layout import (
    BONDING_CURVE_PROGRAM_ID,
    OFFICIAL_GLOBAL_CONFIG_BYTES,
    decode_official_global_config,
    official_layout_size,
    reject_unrelated_program,
)
from app.services.stage20_program_verification import STATUS_UNSUPPORTED, STATUS_UNVERIFIED, STATUS_VERIFIED
from app.services.stage21_source_acquisition import provenance_integrity, run_stage21_source_acquisition


def test_manifest_commit_and_hash_pin() -> None:
    pin = provenance_integrity()
    assert pin["ok"] is True
    assert pin["publisher"] == "pump-fun"
    assert pin["repository"] == "https://github.com/pump-fun/pump-public-docs"
    assert pin["pinned_commit"] == "bc35796152027d2744ca02066d305438e34b67e7"
    assert pin["license"] == "UNDECLARED"
    assert pin["copied_upstream_source"] is False
    assert pin["amm_program_id"] == PUMPSWAP_PROGRAM
    assert pin["amm_sha256"] == "b7d8c57a4d9c4dd0109a9ab893052352333252d4eedced10ac091d4d66cab89b"
    assert pin["bonding_curve_rejected"] is True
    assert pin["executable_quote"] is False
    path = Path(pin["path"])
    assert pin["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_missing_official_sources(tmp_path: Path) -> None:
    pin = provenance_integrity(tmp_path)
    assert pin["ok"] is False
    assert pin["reason"] == "MISSING_PROVENANCE"
    envelope = run_stage21_source_acquisition(settings=get_settings(), workdir=tmp_path / "out", search_root=tmp_path)
    assert envelope["classifier"]["research_stopped"] == "NO_AUTHORITATIVE_LOCAL_SOURCE"
    assert envelope["executable_quote"] is False


def test_incorrect_program_id_and_bonding_curve() -> None:
    assert reject_unrelated_program(BONDING_CURVE_PROGRAM_ID) == "UNRELATED_BONDING_CURVE_PROGRAM"
    assert reject_unrelated_program("11111111111111111111111111111111") == "INCORRECT_PROGRAM_ID"
    assert reject_unrelated_program(PUMPSWAP_PROGRAM) is None


def test_partial_and_unsupported_and_unknown_fields() -> None:
    prefix = encode_pumpswap_global_config(
        admin=GATO_MINT, lp_fee_basis_points=20, protocol_fee_basis_points=5, coin_creator_fee_basis_points=5
    )
    partial = decode_official_global_config(prefix)
    assert partial["reject_reason"] == "PARTIAL_LAYOUT"
    assert official_layout_size() == OFFICIAL_GLOBAL_CONFIG_BYTES == 949
    wrong = bytearray(b"\x00" * 949)
    unsupported = decode_official_global_config(bytes(wrong))
    assert unsupported["reject_reason"] == "UNSUPPORTED_REVISION"
    extra = GLOBAL_CONFIG_DISCRIMINATOR + b"\x00" * (OFFICIAL_GLOBAL_CONFIG_BYTES - 8) + b"\xff" * 4
    unknown = decode_official_global_config(extra)
    assert unknown["reject_reason"] == "UNKNOWN_TRAILING_FIELDS"
    assert unknown["unknown_trailing_bytes"] == 4


def test_stage21_decode_and_no_executable(tmp_path: Path) -> None:
    live_ledger = Path("data/stage18_live/rpc_ledger.json")
    live_report = Path("data/stage18_live/report.json")
    before_l = hashlib.sha256(live_ledger.read_bytes()).hexdigest()
    before_r = hashlib.sha256(live_report.read_bytes()).hexdigest()
    envelope = run_stage21_source_acquisition(settings=get_settings(), workdir=tmp_path)
    assert envelope["live_rpc"] is False
    assert envelope["executable_quote"] is False
    assert envelope["production_simulator_modified"] is False
    decode = envelope["official_decode"]
    assert decode["status"] == "INSPECTED"
    assert decode["reject_reason"] is None
    assert decode["data_len"] == 949
    assert decode["unknown_trailing_bytes"] == 0
    assert decode["lp_fee_basis_points"] == 20
    assert decode["protocol_fee_basis_points"] == 5
    assert decode["coin_creator_fee_basis_points"] == 5
    counts = envelope["classifier"]["compatibility"]["counts"]
    assert counts[STATUS_VERIFIED] >= 1
    assert counts[STATUS_UNVERIFIED] >= 1
    assert envelope["classifier"]["compatibility"]["rules"]["global_config.tail_unused_assumption"]["status"] == STATUS_UNSUPPORTED
    assert hashlib.sha256(live_ledger.read_bytes()).hexdigest() == before_l
    assert hashlib.sha256(live_report.read_bytes()).hexdigest() == before_r
    gato = envelope["classifier"].get("compatibility")
    assert envelope["paper_fee_bps_unchanged"] == get_settings().paper_fee_bps
    assert gato["allows_executable_quote"] is False
