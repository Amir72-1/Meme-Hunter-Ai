import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GATO_MINT } from "../lib/format";
import { apiMethods } from "../lib/api";
import { HistoricalSimulationPanel } from "./HistoricalSimulationPanel";

function jsonOk(body: unknown) {
  return {
    ok: true,
    headers: { get: () => null },
    json: async () => body,
  };
}

function renderPanel(mint = GATO_MINT) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <HistoricalSimulationPanel mint={mint} />
    </QueryClientProvider>,
  );
}

describe("historical simulation panel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders historical fee preview without buy/sell and without interval refresh", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonOk({
        status: "HISTORICAL_ESTIMATE",
        executable_quote: false,
        source: "Stage 23 historical RPC evidence",
        sdk_version: "2.1.0",
        slot: 472647917,
        block_time: 1795373510,
        slot_observed_at: "2026-11-22T18:51:50+00:00",
        freshness_class: "STALE_HISTORICAL",
        freshness_warning: "Historical Stage 23 snapshot. Not a current executable market quote.",
        fee_config_revision: "POST_EXOTIC",
        quote_in_wsol: "0.01",
        estimated_base_out_ui: "322.055822",
        estimated_round_trip_quote_ui: "0.009851112",
        estimated_round_trip_loss: "0.0148888",
        applicable_fee_tier: { index: 10, lp_fee_bps: 20, protocol_fee_bps: 5, creator_fee_bps: 50 },
        break_even: { minimum_gross_return_to_cover_modeled_round_trip: "0.015113" },
        unknown_costs: { network_fee: "UNKNOWN", priority_fee: "UNKNOWN" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();
    expect(await screen.findByText("Historical PumpSwap fee preview")).toBeInTheDocument();
    expect(await screen.findByText("20/5/50 bps")).toBeInTheDocument();
    expect(screen.getAllByText(/HISTORICAL_ESTIMATE/).length).toBeGreaterThan(0);
    expect(screen.getByText("322.055822")).toBeInTheDocument();
    expect(screen.getByText(/Not a current market quote/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /buy/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /sell/i })).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1]).toEqual({ method: "GET" });
    expect(apiMethods.pumpswapHistoricalPreview).toBe("GET");
  });

  it("does not fetch for a non-GATO mint", () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    renderPanel("otherMint111111111111111111111111111111111");
    expect(screen.queryByText("Historical PumpSwap fee preview")).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
