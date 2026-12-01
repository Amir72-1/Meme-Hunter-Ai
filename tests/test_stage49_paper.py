from decimal import Decimal
from pathlib import Path

from app.services.stage49_paper import (
    FREG_ACCOUNT,
    PaperBook,
    campaign_proposal,
    compile_stage49_report,
    cost_coverage,
    dispatch_stage49,
    freg_score_split,
    investigate_freg_account,
    ownership_manifest,
    research_stage49_payload,
    run_simulations,
    viable_sizes,
)


def test_extended_freg_is_not_an_exceptional_new_entry() -> None:
    rows = {row["checkpoint"]: row for row in freg_score_split()}
    assert rows["+5"]["quality"] == rows["+60"]["quality"]
    assert rows["+60"]["quality"] == 100
    assert rows["+60"]["entry_attractiveness"] < rows["+5"]["entry_attractiveness"]
    assert rows["+60"]["entry_attractiveness"] < 40
    assert rows["+60"]["execution_readiness"] == 0
    assert rows["+60"]["score_is_not_probability"] is True


def test_verified_costs_stay_unknown_and_slippage_is_not_added_twice() -> None:
    from decimal import Decimal

    from app.services.stage49_paper import minimum_viable_positions, quote_trade, MEDIUM_COST

    coverage = cost_coverage()
    assert coverage["verified_executable_round_trip_usd"] == "UNKNOWN"
    assert coverage["pumpswap"]["coverage"] == "PARTIAL"
    assert coverage["pump_fun"]["coverage"] == "UNKNOWN"
    assert coverage["recoverable_rent"]["counted_as_permanent_cost"] is False
    one_dollar = viable_sizes()[0]
    assert one_dollar["position_usd"] == "1"
    assert one_dollar["verified"]["status"] == "UNKNOWN"
    existing = one_dollar["scenarios"]["medium"]["existing_account"]
    created = one_dollar["scenarios"]["medium"]["new_account"]
    assert existing["slippage_counted_as_cost"] is False
    assert existing["economically_inefficient"] is True
    assert created["rent_counted_as_permanent_cost"] is False
    assert Decimal(created["round_trip_pct"]) == Decimal(existing["round_trip_pct"])
    assert Decimal(created["recoverable_rent_usd"]) > 0
    quote = quote_trade(Decimal("5"), Decimal("20000"), MEDIUM_COST, opening_account=False)
    permanent = sum(Decimal(quote[name]) for name in ("dex_fee_usd", "protocol_fee_usd", "creator_fee_usd", "base_fee_usd_at_assumed_sol_price", "priority_fee_usd", "modeled_price_impact_usd"))
    assert Decimal(quote["permanent_cost_usd"]) == permanent
    assert one_dollar["raise_size_to_overcome_fees"] is False
    viability = minimum_viable_positions()
    assert viability["balanced"]["cap_was_increased"] is False
    assert viability["aggressive"]["cap_usd"] == "1.00"
    assert viability["balanced"]["smallest_viable_or_wait"]["medium_existing_account"] != "10"


def test_freg_account_is_not_excluded_without_an_owner() -> None:
    finding = investigate_freg_account()
    assert finding["address"] == FREG_ACCOUNT
    assert finding["owner"] == "UNKNOWN"
    assert finding["excluded_from_concentration"] is False
    assert finding["assumed_developer"] is False
    assert finding["assumed_pool_vault"] is False
    manifest = ownership_manifest()
    assert manifest["activated"] is False
    assert manifest["max_requests"] == 2
    assert manifest["provider_requests_sent"] == 0


def test_synthetic_agent_enters_and_exits_without_bypassing_risk_limits() -> None:
    report = run_simulations()
    assert report["label"] == "SYNTHETIC"
    assert report["entered_without_human"] is True
    assert report["exited_without_human"] is True
    assert report["unknown_security_entries"] == 0
    assert report["concentration_entries"] == 0
    assert report["quiet_entries"] == 0
    assert report["multiple_positions_opened"] is True
    assert report["collapse_failed_or_exited"] is True
    assert report["restart_recovered"] is True
    assert report["stop_loss_guarantees_exit"] is False
    assert report["orders_created"] is False
    assert report["production_portfolio_modified"] is False
    growth = [item for item in report["results"] if item["scenario"] == "sustained_growth"]
    assert {item["profile"] for item in growth} == {"conservative", "balanced", "aggressive"}


def test_failed_exit_and_emergency_stop_do_not_invent_a_fill(tmp_path: Path) -> None:
    book = PaperBook("balanced")
    position = {"symbol": "asset", "quantity": "2", "entry": "1", "cost": "2", "bars": 0, "exit_failed": False}
    book.positions.append(position)
    from app.services.stage49_paper import _manage_open

    _manage_open(book, position, {"price_usd": "0.2", "reserve_usd": "0"}, 1, None, {"max_hold_seconds": 7200})
    assert book.positions[0]["exit_failed"] is True
    assert book.events[-1]["stop_guaranteed"] is False
    book.day_loss = Decimal("5")
    book.emergency = True
    assert book.snapshot()["emergency"] is True
    restored = PaperBook("balanced")
    restored.restore(book.snapshot())
    assert restored.positions[0]["exit_failed"] is True
    report = compile_stage49_report(tmp_path)
    assert report["campaign_proposal"]["activated"] is False
    assert report["campaign_proposal"]["zero_trades_is_success"] is True
    assert research_stage49_payload(tmp_path)["orders_enabled"] is False
    try:
        dispatch_stage49(allow_network=True)
    except RuntimeError as exc:
        assert str(exc) == "PILOT_NOT_ACTIVATED"
    else:
        raise AssertionError("dispatch must stay inactive")
    proposal = campaign_proposal()
    assert proposal["starting_virtual_usd"] == "100"
    assert proposal["ledger"]["status"] == "UNUSED"
    assert proposal["activated"] is False
    assert proposal["discovery_interval_seconds"] == 300
    assert proposal["budgets"]["combined"] == 50
    assert proposal["budgets"]["solana_rpc"] == 20
    from app.services.stage49_paper import budget_assessment, stored_freg_early_detection, validate_ownership_manifest

    assessment = budget_assessment()
    assert assessment["previous_budget_can_finish_one_eligible_entry"] is False
    assert assessment["activated"] is False
    ownership = validate_ownership_manifest()
    assert ownership["executed"] is False
    assert ownership["unknown_account_stays_in_concentration"] is True
    assert ownership["one_pool_account_decodes_both_vaults"] is True
    detection = stored_freg_early_detection()
    assert detection["look_ahead"] is False
    assert detection["strategy_refit_to_this_token"] is False
    assert detection["earliest_execution_ready_checkpoint"] is None
    assert all(row["execution_readiness"] == 0 for row in detection["checkpoints"])
