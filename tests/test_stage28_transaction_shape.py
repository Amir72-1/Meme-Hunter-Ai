"""Stage 28 offline PumpSwap transaction-shape research. No builders, no RPC."""

from __future__ import annotations

from pathlib import Path

from app.config import get_settings
from app.data_protection import project_live_catalog_path
from app.services.stage26_readiness_checklist import FAIL, UNKNOWN
from app.services.stage27_network_fee_evidence import compose_network_fee_evidence
from app.services.stage28_transaction_shape import (
    DOCUMENTED_CONDITIONAL,
    NOT_ESTABLISHED,
    TRADE_INSTRUCTIONS,
    UNSUPPORTED,
    VERIFIED_PINNED_SOURCE,
    extra_user_side_instructions,
    fee_estimation_inputs,
    instruction_matrix,
    load_sdk_bundled_idl,
    run_stage28_transaction_shape,
    stage27_compatibility,
    transaction_level_requirements,
    v1_sdk_remaining_accounts,
)

BUY_DISC = [102, 6, 61, 18, 1, 218, 235, 234]
BUY_EXACT_QUOTE_DISC = [198, 46, 21, 82, 180, 217, 232, 112]
BUY_V2_DISC = [184, 23, 238, 97, 103, 197, 211, 61]
BUY_EXACT_QUOTE_V2_DISC = [194, 171, 28, 70, 104, 77, 91, 47]
SELL_DISC = [51, 230, 133, 164, 1, 127, 131, 173]
SELL_V2_DISC = [93, 246, 130, 60, 231, 233, 64, 178]


def test_correct_instruction_discriminators() -> None:
    idl = load_sdk_bundled_idl()
    assert idl["ok"] is True
    assert instruction_matrix(idl, "buy")["discriminator"] == BUY_DISC
    assert instruction_matrix(idl, "buy_exact_quote_in")["discriminator"] == BUY_EXACT_QUOTE_DISC
    assert instruction_matrix(idl, "buy_v2")["discriminator"] == BUY_V2_DISC
    assert instruction_matrix(idl, "buy_exact_quote_in_v2")["discriminator"] == BUY_EXACT_QUOTE_V2_DISC
    assert instruction_matrix(idl, "sell")["discriminator"] == SELL_DISC
    assert instruction_matrix(idl, "sell_v2")["discriminator"] == SELL_V2_DISC
    assert instruction_matrix(idl, "not_a_real_ix")["ok"] is False


def test_required_account_metadata() -> None:
    idl = load_sdk_bundled_idl()
    buy = instruction_matrix(idl, "buy")
    names = [row["name"] for row in buy["accounts"]]
    assert "pool" in names
    assert "user" in names
    assert "fee_config" in names
    assert "fee_program" in names
    assert "protocol_fee_recipient" in names
    assert "coin_creator_vault_ata" in names
    v2 = instruction_matrix(idl, "buy_v2")
    v2_names = [row["name"] for row in v2["accounts"]]
    assert v2["account_count"] == 17
    assert "fee_config" in v2_names
    assert "buyback_fee_recipient" in v2_names
    assert "fee_program" not in v2_names
    assert "protocol_fee_recipient" not in v2_names
    sell = instruction_matrix(idl, "sell")
    assert "track_volume" not in {arg["name"] for arg in sell["args"]}
    assert {arg["name"] for arg in sell["args"]} == {"base_amount_in", "min_quote_amount_out"}


def test_signer_and_writable_flags() -> None:
    idl = load_sdk_bundled_idl()
    for name in TRADE_INSTRUCTIONS:
        matrix = instruction_matrix(idl, name)
        user = next(row for row in matrix["accounts"] if row["name"] == "user")
        pool = next(row for row in matrix["accounts"] if row["name"] == "pool")
        assert user["signer"] is True
        assert user["writable"] is True
        assert pool["signer"] is False
        assert pool["writable"] is True
        assert matrix["signers"] == ["user"]
        assert matrix["constructed"] is False
        assert matrix["signed"] is False


def test_conditional_accounts() -> None:
    remaining = v1_sdk_remaining_accounts()
    assert any(row["name"] == "pool_v2_pda" and row["status"] == DOCUMENTED_CONDITIONAL for row in remaining)
    extras = extra_user_side_instructions()
    assert any(row["name"] == "create_associated_token_account_idempotent" for row in extras)
    assert any(row["name"] == "extend_account" for row in extras)
    v2 = instruction_matrix(load_sdk_bundled_idl(), "sell_v2")
    assert v2["optional_idl"] == []


def test_unsupported_transaction_assumptions() -> None:
    level = transaction_level_requirements()
    assert level["universal_transaction_shape"] is False
    assert level["transaction_versions"]["universal_version"]["status"] == UNSUPPORTED
    assert level["compute_budget"]["v1_v2_builder_adds_compute_budget"] is False
    assert level["constructed"] is False
    inputs = {item["id"]: item["status"] for item in fee_estimation_inputs()}
    assert inputs["verified_transaction_observation"] == UNSUPPORTED
    assert inputs["compute_unit_limit"] == NOT_ESTABLISHED
    assert inputs["transaction_signature_count"] == NOT_ESTABLISHED


def test_missing_compute_unit_inputs() -> None:
    evidence = compose_network_fee_evidence("HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump")
    assert "compute_unit_limit" in evidence["priority_fee"]["missing_inputs"]
    assert "compute_unit_price_micro_lamports" in evidence["priority_fee"]["missing_inputs"]
    assert evidence["priority_fee"]["lamports"] == UNKNOWN
    compat = stage27_compatibility()
    assert compat["priority_fee_estimated"] == UNKNOWN


def test_no_fabricated_fee_observations() -> None:
    for item in fee_estimation_inputs():
        assert item["status"] != VERIFIED_PINNED_SOURCE or item["id"] == "documented_fee_per_signature_lamports"
    assert fee_estimation_inputs()[0]["id"] == "documented_fee_per_signature_lamports"
    assert fee_estimation_inputs()[0]["status"] == DOCUMENTED_CONDITIONAL
    evidence = compose_network_fee_evidence("Other1111111111111111111111111111111111113")
    assert evidence["base_fee"]["lamports"] == UNKNOWN
    assert evidence["priority_fee"]["lamports"] == UNKNOWN


def test_no_database_writes(tmp_path: Path) -> None:
    live = project_live_catalog_path()
    before = live.stat().st_mtime if live.exists() else None
    envelope = run_stage28_transaction_shape(settings=get_settings(), workdir=tmp_path)
    after = live.stat().st_mtime if live.exists() else None
    assert after == before
    assert envelope["catalog_unchanged"] is True


def test_no_external_network_calls(tmp_path: Path) -> None:
    envelope = run_stage28_transaction_shape(settings=get_settings(), workdir=tmp_path)
    assert envelope["live_solana_rpc"] is False
    assert envelope["external_request"] is False
    assert envelope["sdk"]["provenance"]["ok"] is True


def test_no_transaction_construction(tmp_path: Path) -> None:
    envelope = run_stage28_transaction_shape(settings=get_settings(), workdir=tmp_path)
    assert envelope["transaction_constructed"] is False
    assert envelope["transaction_signed"] is False
    assert envelope["transaction_simulated"] is False
    assert envelope["transaction_submitted"] is False
    assert envelope["buy_sell"] is False
    assert envelope["private_keys_stored"] is False


def test_no_executable_quote_promotion() -> None:
    compat = stage27_compatibility()
    assert compat["network_fee_estimated"] == UNKNOWN
    assert compat["priority_fee_estimated"] == UNKNOWN
    assert compat["expected_cost_not_understated"] == FAIL
    assert compat["executable_quote"] is False
    assert compat["trading_authorized"] is False
    assert compat["documentation_is_not_verified_observation"] is True
    assert compat["gato_cost_status"] in {None, "HISTORICAL_ONLY", "COST_UNKNOWN"}


def test_stage28_report(tmp_path: Path) -> None:
    settings = get_settings()
    assert settings.paper_auto_entry_enabled is False
    assert settings.paper_auto_exit_enabled is False
    envelope = run_stage28_transaction_shape(settings=settings, workdir=tmp_path)
    assert envelope["mode"] == "PAPER_ONLY"
    assert envelope["sdk"]["version"] == "2.1.0"
    assert envelope["sdk"]["full_idl_written_to_repo"] is False
    assert envelope["official_public_docs"]["copied_upstream_source"] is False
    assert envelope["buy"]["v2_buy"]["account_count"] == 17
    assert envelope["sell"]["no_sell_exact_quote_out_instruction"] is True
    assert envelope["stage27_compatibility"]["network_fee_estimated"] == UNKNOWN
    assert envelope["executable_quote"] is False
    assert (tmp_path / "report.json").exists()
