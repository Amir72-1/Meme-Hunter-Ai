"""Stage 24 historical fee-aware preview. Offline. No live Solana."""

from __future__ import annotations

import base64
import json
import shutil
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.services.pumpswap_liquidity import GATO_MINT, GATO_POOL
from app.services.pumpswap_sdk_reference import calculate_fee_tier
from app.services.pumpswap_virtual_reserves import encode_i128_le
from app.services.stage24_fee_aware_preview import (
    PRODUCTION_SIMULATOR,
    STATUS_HISTORICAL,
    default_stage23_ledger_path,
    default_stage23_report_path,
    fee_tier_index,
    load_stage23_historical_evidence,
    preview_historical_quote,
    run_stage24_fee_aware_preview,
    validate_stage23_evidence,
)
from tests.test_combined_quote_evidence import NOW

AFTER_CAPTURE = datetime(2026, 11, 22, 19, 0, tzinfo=timezone.utc)

LEDGER = default_stage23_ledger_path()
REPORT = default_stage23_report_path()
OTHER_MINT = "So11111111111111111111111111111111111111112"


def _copy(tmp_path: Path) -> tuple[Path, Path]:
    ledger = tmp_path / "rpc_ledger.json"
    report = tmp_path / "report.json"
    shutil.copy(LEDGER, ledger)
    shutil.copy(REPORT, report)
    return ledger, report


def _mutate(path: Path, mutator) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    mutator(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _accounts(data: dict):
    return data["payload"]["calls"][0]["rpc_result"]["value"]


def test_valid_stage23_evidence_preview(tmp_path: Path) -> None:
    settings = get_settings()
    assert settings.paper_auto_entry_enabled is False
    assert settings.paper_auto_exit_enabled is False
    envelope = run_stage24_fee_aware_preview(settings=settings, now=AFTER_CAPTURE, workdir=tmp_path / "out")
    assert envelope["executable_quote"] is False
    assert envelope["live_solana_rpc"] is False
    assert envelope["buy_sell"] is False
    assert envelope["catalog_unchanged"] is True
    assert envelope["used_production_simulator"] is False
    assert envelope["evidence"]["status"] == "VALID"
    assert envelope["evidence"]["fee_config_revision"] == "POST_EXOTIC"
    assert envelope["evidence"]["canonical_pump_pool"] is True
    rows = envelope["previews"]
    assert len(rows) == 4
    first = rows[0]
    assert first["status"] == STATUS_HISTORICAL
    assert first["executable_quote"] is False
    assert first["quote_in_wsol"] == "0.01"
    assert first["estimated_base_out_ui"] == "322.055822"
    assert first["applicable_fee_tier"]["lp_fee_bps"] == 20
    assert first["applicable_fee_tier"]["protocol_fee_bps"] == 5
    assert first["applicable_fee_tier"]["creator_fee_bps"] == 50
    assert first["applicable_fee_tier"]["index"] == 10
    assert first["unknown_costs"]["network_fee"] == "UNKNOWN"
    assert first["unknown_costs"]["priority_fee"] == "UNKNOWN"
    assert first["automatic_recommendation"] is False
    assert first["used_vault_only_simulator"] is False
    assert Decimal(first["break_even"]["minimum_gross_return_to_cover_modeled_round_trip"]) > 0
    assert Path(PRODUCTION_SIMULATOR).exists()


def test_corrupted_ledger(tmp_path: Path) -> None:
    path = tmp_path / "rpc_ledger.json"
    path.write_text("{not json", encoding="utf-8")
    loaded = load_stage23_historical_evidence(ledger_path=path, report_path=tmp_path / "missing.json")
    assert loaded["status"] == "BLOCKED"
    assert loaded["reject_reason"] == "BUDGET_UNRECOVERABLE"
    assert loaded["executable_quote"] is False


def test_wrong_pool(tmp_path: Path) -> None:
    ledger, report = _copy(tmp_path)
    _mutate(ledger, lambda data: data["payload"]["calls"][0].__setitem__("addresses", [OTHER_MINT] * 7))
    loaded = load_stage23_historical_evidence(ledger_path=ledger, report_path=report)
    assert loaded["reject_reason"] == "WRONG_POOL"
    preview = preview_historical_quote(quote_in_wsol=Decimal("0.01"), expected_mint=OTHER_MINT)
    assert preview["status"] == "BLOCKED"
    assert preview["reject_reason"] == "WRONG_POOL"


def test_cross_slot_data(tmp_path: Path) -> None:
    ledger, report = _copy(tmp_path)
    _mutate(report, lambda data: data["snapshot"].__setitem__("snapshot_slot", 1))
    loaded = load_stage23_historical_evidence(ledger_path=ledger, report_path=report)
    assert loaded["reject_reason"] == "CROSS_SLOT_EVIDENCE"
    assert loaded["executable_quote"] is False


def test_missing_feeconfig(tmp_path: Path) -> None:
    ledger, report = _copy(tmp_path)

    def drop_fee(data):
        _accounts(data)[6] = None

    _mutate(ledger, drop_fee)
    validated = validate_stage23_evidence(
        load_stage23_historical_evidence(ledger_path=ledger, report_path=report),
        now=NOW,
    )
    assert validated["status"] == "BLOCKED"
    assert validated["reject_reason"] == "MISSING_FEE_ACCOUNT"


def test_unsupported_feeconfig_revision(tmp_path: Path) -> None:
    ledger, report = _copy(tmp_path)

    def shrink(data):
        _accounts(data)[6]["data"] = [base64.b64encode(b"\x00" * 100).decode(), "base64"]
        _accounts(data)[6]["space"] = 100

    _mutate(ledger, shrink)
    validated = validate_stage23_evidence(
        load_stage23_historical_evidence(ledger_path=ledger, report_path=report),
        now=NOW,
    )
    assert validated["status"] == "BLOCKED"
    assert validated["reject_reason"] == "UNSUPPORTED_CONFIG_LAYOUT"


def test_missing_mint_supply(tmp_path: Path) -> None:
    ledger, report = _copy(tmp_path)

    def drop_supply(data):
        _accounts(data)[3]["data"]["parsed"]["info"]["supply"] = None

    _mutate(ledger, drop_supply)
    validated = validate_stage23_evidence(
        load_stage23_historical_evidence(ledger_path=ledger, report_path=report),
        now=NOW,
    )
    assert validated["reject_reason"] == "MISSING_MINT_SUPPLY"


def test_signed_virtual_reserve_boundaries(tmp_path: Path) -> None:
    ledger, report = _copy(tmp_path)

    def negative_virtual(data):
        pool = _accounts(data)[0]
        raw = bytearray(base64.b64decode(pool["data"][0]))
        raw[245:261] = encode_i128_le(-10**18)
        pool["data"][0] = base64.b64encode(bytes(raw)).decode()

    _mutate(ledger, negative_virtual)
    validated = validate_stage23_evidence(
        load_stage23_historical_evidence(ledger_path=ledger, report_path=report),
        now=NOW,
    )
    assert validated["status"] == "BLOCKED"
    assert validated["executable_quote"] is False


def test_stale_historical_snapshot_is_still_historical() -> None:
    preview = preview_historical_quote(
        quote_in_wsol=Decimal("0.01"),
        now=datetime(2099, 1, 1, tzinfo=timezone.utc),
    )
    assert preview["status"] == STATUS_HISTORICAL
    assert preview["freshness_class"] == "STALE_HISTORICAL"
    assert preview["executable_quote"] is False
    assert "Not a current executable market quote" in preview["freshness_warning"]


def test_incorrect_fee_tier_selection_is_not_globalconfig_fallback() -> None:
    preview = preview_historical_quote(quote_in_wsol=Decimal("0.10"), now=AFTER_CAPTURE)
    assert preview["status"] == STATUS_HISTORICAL
    tier = preview["applicable_fee_tier"]
    assert tier["creator_fee_bps"] == 50
    assert tier["creator_fee_bps"] != 5
    loaded = validate_stage23_evidence(load_stage23_historical_evidence(), now=AFTER_CAPTURE)
    chosen = calculate_fee_tier(loaded["sdk_fee_config"].fee_tiers, tier["market_cap_quote_atoms"])
    assert chosen.creator_fee_bps == 50
    assert fee_tier_index(loaded["sdk_fee_config"].fee_tiers, tier["market_cap_quote_atoms"]) == 10


def test_unknown_network_costs_and_no_executable_promotion() -> None:
    preview = preview_historical_quote(quote_in_wsol=Decimal("0.25"), now=AFTER_CAPTURE)
    assert preview["unknown_costs"]["network_fee"] == "UNKNOWN"
    assert preview["unknown_costs"]["priority_fee"] == "UNKNOWN"
    assert preview["unknown_costs"]["future_slippage"] == "UNKNOWN"
    assert preview["executable_quote"] is False
    assert preview["status"] != "EXECUTABLE"
    assert preview["break_even"]["automatic_buy_or_sell_recommendation"] is False


def test_api_get_preview_no_db_write(client: TestClient) -> None:
    catalog = Path("meme_hunter.db")
    before = catalog.stat().st_mtime if catalog.exists() else None
    response = client.get(
        "/api/v1/paper/pumpswap-historical-preview",
        params={"mint": GATO_MINT, "quote_in_wsol": "0.01"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == STATUS_HISTORICAL
    assert body["executable_quote"] is False
    assert body["wrote_database"] is False
    assert body["external_request"] is False
    after = catalog.stat().st_mtime if catalog.exists() else None
    assert after == before
    denied = client.get(
        "/api/v1/paper/pumpswap-historical-preview",
        params={"mint": OTHER_MINT, "quote_in_wsol": "0.01"},
    )
    assert denied.status_code == 200
    assert denied.json()["reject_reason"] == "WRONG_POOL"
    assert GATO_POOL.startswith("5E3")
