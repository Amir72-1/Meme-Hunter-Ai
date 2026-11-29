"""Read-only dashboard view. It must not collect or mark incomplete security as safe."""

from app.services.stage47_dashboard import research_dashboard_payload


def test_dashboard_reads_stored_campaigns_without_collection():
    payload = research_dashboard_payload()
    assert payload["collection_triggered"] is False
    assert payload["live_http"] is False
    assert payload["worker_health"] == "DEAD"
    assert payload["agent_state"] == "DEAD"
    assert payload["stored_worker_state"] in {"RUNNING", "FAILED"}
    assert payload["qualified_opportunities"] == 0
    campaign = payload["stage46"]
    assert campaign["gecko_status"] == "COLLECTED"
    assert campaign["gecko_executed"] is True
    assert campaign["dex_executed"] is False
    assert campaign["genuine_new_pools"] == 20
    assert len(campaign["discovered"]) == 20
    symbols = [row["symbol"] for row in campaign["monitored"]]
    assert symbols == ["beer", "SHI", "GROK", "NN", "PS5"]
    assert all(row["safe"] is False for row in campaign["monitored"])
    assert all(row["holder_concentration"] == "UNKNOWN" for row in campaign["monitored"])
    assert all(row["agent_decision"] == "REQUEST_MORE_EVIDENCE" for row in campaign["monitored"])
    assert campaign["quote_changes_are_executable_returns"] is False
    study = payload["stage45"]
    assert study["genuine_wallets"] == 1
    assert study["genuine_transactions"] == 5
    assert study["verified_swaps"] == 0
    assert study["profitability"] == "UNKNOWN"
    assert study["not_a_verified_profitable_trader"] is True
