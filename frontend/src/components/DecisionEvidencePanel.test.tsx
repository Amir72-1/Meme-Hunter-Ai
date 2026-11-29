import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { apiMethods } from "../lib/api";
import { DecisionEvidencePanel } from "./DecisionEvidencePanel";

function jsonOk(body: unknown) {
  return {
    ok: true,
    headers: { get: () => null },
    json: async () => body,
  };
}

function renderPanel(mint = "HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <DecisionEvidencePanel mint={mint} />
    </QueryClientProvider>,
  );
}

describe("decision evidence panel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders historical-only GATO classification without buy/sell", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonOk({
          status: "HISTORICAL_ONLY",
          trading_authorized: false,
          executable_quote: false,
          explanation: "Fee evidence is a Stage 23/24 historical estimate. Trading is not authorized.",
          missing: [],
          blockers: ["HISTORICAL_COST_ONLY"],
          security: { status: "scored", blockers: [] },
          price_freshness: { class: "FRESH", blockers: [] },
          pair_identity: { status: "VERIFIED", live_guarantee: false },
          cost: {
            status: "HISTORICAL_ONLY",
            fee_tier: { index: 10, lp_fee_bps: 20, protocol_fee_bps: 5, creator_fee_bps: 50 },
            estimated_round_trip_loss: "0.0148888",
            break_even_gross_return: "0.015113",
            network_fee: "UNKNOWN",
            priority_fee: "UNKNOWN",
            future_slippage: "UNKNOWN",
          },
          liquidity: { usd: 1000, available: true },
        }),
      ),
    );
    renderPanel();
    expect(await screen.findByText("Paper decision evidence")).toBeInTheDocument();
    expect((await screen.findAllByText("HISTORICAL_ONLY")).length).toBeGreaterThan(0);
    expect(screen.getByText(/Trading is not authorized/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /buy/i })).not.toBeInTheDocument();
    expect(apiMethods.paperDecisionSummary).toBe("GET");
  });

  it("shows COST_UNKNOWN for another mint", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonOk({
          status: "COST_UNKNOWN",
          trading_authorized: false,
          executable_quote: false,
          explanation: "Verified historical trading-cost evidence is missing.",
          blockers: ["COST_UNKNOWN"],
          cost: { status: "COST_UNKNOWN", network_fee: "UNKNOWN", priority_fee: "UNKNOWN" },
          pair_identity: { status: "MISSING" },
        }),
      ),
    );
    renderPanel("Other1111111111111111111111111111111111112");
    expect((await screen.findAllByText("COST_UNKNOWN")).length).toBeGreaterThan(0);
    expect(screen.getByText(/GATO fees are not copied/)).toBeInTheDocument();
  });
});
