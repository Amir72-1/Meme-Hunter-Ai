"""Inventory of existing PumpSwap / paper-quote infrastructure. Offline only."""

from __future__ import annotations

from typing import Any

from app.services.paper_trading import ENTRY_PAIR_WARNING


def pumpswap_infrastructure_audit() -> dict[str, Any]:
    return {
        "pool_identity_certificates": {
            "module": "app.services.pumpswap_pair_identity",
            "implemented": True,
            "tests": "tests/test_pumpswap_pair_identity.py",
            "notes": (
                "On-chain certificates for program, discriminator, base/WSOL mints, and vault mapping "
                "at one RPC slot. Catalog pair_address is not proof. Historical VERIFIED rows are not "
                "a live execution guarantee. Identity does not apply the 60s market-quote TTL."
            ),
        },
        "program_ownership_verification": {
            "module": "app.services.pumpswap_liquidity.decode_pumpswap_pool",
            "implemented": True,
            "tests": "tests/test_pumpswap_liquidity.py::test_wrong_program_owner",
            "notes": "Pool owner must be PumpSwap pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA.",
        },
        "base_quote_mint_verification": {
            "implemented": True,
            "tests": [
                "tests/test_pumpswap_liquidity.py::test_wrong_token_mint",
                "tests/test_pumpswap_pair_identity.py::test_wrong_base_or_quote_mint",
            ],
        },
        "token_vault_verification": {
            "implemented": True,
            "tests": "tests/test_pumpswap_pair_identity.py::test_wrong_vault_authority",
            "notes": "Vault token-account owner must be the pool; vault mint must match pool mints.",
        },
        "reserve_freshness": {
            "module": "app.services.pumpswap_liquidity.evaluate_slot_observation_age",
            "implemented": True,
            "observation_time": "getBlockTime(context.slot)",
            "not_observation_time": ["HTTP retrieval time", "inspect start clock", "pairCreatedAt"],
            "window_seconds": 60,
            "tests": "tests/test_pumpswap_liquidity.py::test_stale_and_future_slot_time",
        },
        "slot_consistency": {
            "implemented": True,
            "reject": "INCONSISTENT_SLOTS",
            "tests": "tests/test_pumpswap_liquidity.py::test_mixed_slots_rejected",
        },
        "pool_fee_mechanics": {
            "implemented": True,
            "documented_lp_fee_bps": 20,
            "documented_protocol_fee_bps": 5,
            "creator_fee_bps": "must be supplied explicitly; zero is explicit, missing is UNKNOWN",
            "virtual_quote_reserves": "must be supplied explicitly",
            "module": "app.services.pumpswap_sell_impact",
        },
        "buy_and_sell_quote_calculations": {
            "sell": "app.services.pumpswap_sell_impact.estimate_pumpswap_sell",
            "buy": "app.services.pumpswap_quote_simulation.simulate_pumpswap_round_trip",
            "sell_tests": "tests/test_pumpswap_sell_impact.py",
            "executable": False,
        },
        "liquidity_and_price_impact": {
            "reserves": "app.services.pumpswap_liquidity.assemble_onchain_liquidity",
            "impact": "HypotheticalSellImpact.estimated_price_impact and FeeAwareQuoteSimulation.price_impact",
            "missing_liquidity": "stays NULL / MISSING_LIQUIDITY; never coerced to zero depth",
        },
        "quote_provenance": {
            "pair_lock": "app.services.paper_quotes.enforce_pair_lock",
            "combined": "app.services.combined_quote_evidence",
            "gato_entry_warning": ENTRY_PAIR_WARNING,
            "gato_entry_unchanged": True,
        },
        "paper_execution_validation": {
            "load_executable_quote": "app.services.paper_quotes",
            "identity_gate": "require_current_pair_identity",
            "auto_entry": "disabled by default; Stage 13 does not enable it",
            "on_chain_sim_never_fills": True,
        },
            "stage17_fee_config": {
                "module": "app.services.pumpswap_fee_config",
                "global_config_in_stage15_ledger": False,
                "virtual_reserves_required_for_pumpswap_amm": False,
                "lp_protocol_on_chain_verified": False,
                "executable": False,
            },
            "stage14_rpc_snapshot": {
            "module": "app.services.stage14_rpc_snapshot",
            "reuses": [
                "decode_pumpswap_pool",
                "assemble_pair_identity",
                "assemble_onchain_liquidity",
                "evaluate_slot_observation_age",
                "compose_onchain_observation",
                "simulate_pumpswap_round_trip",
                "IsolatedRequestLedger",
            ],
            "does_not_use": "SolanaRpcClient retry loop",
            "live_rpc": False,
            "executable": False,
        },
    }
