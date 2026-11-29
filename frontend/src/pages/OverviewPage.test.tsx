import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OverviewPage } from "./OverviewPage";

function jsonOk(body: unknown) {
  return { ok: true, headers: { get: () => null }, json: async () => body };
}

describe("Overview data coverage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders coverage metrics from GET coverage and does not POST", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      const href = String(url);
      if (init && init.method && init.method !== "GET") {
        throw new Error(`unexpected method ${init.method}`);
      }
      if (href.includes("/paper/portfolio")) {
        return jsonOk({
          starting_cash_usd: "100",
          cash_available_usd: "90",
          cash_reserved_usd: "0",
          realized_pnl_usd: "0",
          unrealized_pnl_usd: null,
          valuation_status: "UNKNOWN",
          positions: [],
          mode: "PAPER_ONLY",
          note: "paper",
        });
      }
      if (href.includes("/readiness/coverage")) {
        return jsonOk({
          tokens_total: 12,
          security: {
            assessed: 4,
            unassessed: 8,
            insufficient_or_low_confidence: 2,
            observed_lower_band: 1,
            scored_other_bands: 1,
            note: "n",
          },
          opportunity: {
            evaluated: 3,
            unassessed: 9,
            insufficient_or_unscored: 1,
            scored: 2,
            high_opportunity_scored: 0,
            note: "n",
          },
          market: {
            latest_snapshot_fresh: 1,
            latest_snapshot_stale: 4,
            latest_snapshot_missing: 7,
            latest_missing_liquidity: 2,
            latest_missing_liquidity_pct: 0.25,
            note: "n",
          },
          note: "stored",
        });
      }
      if (href.includes("/tokens/intelligence")) {
        return jsonOk({ items: [], total: 0, limit: 8, offset: 0, sort: "x", order: "desc" });
      }
      if (href.includes("/security/high-risk")) {
        return jsonOk({ items: [], provisional: [], total: 0, note: "n" });
      }
      if (href.includes("/discovery/status") || href.includes("/readiness/health")) {
        return jsonOk({
          last_scan_status: "never",
          last_scan_at: null,
          collection_healthy: false,
          unhealthy_reasons: ["snapshots are stale"],
          minutes_since_latest_snapshot: 999,
          latest_snapshot_at: null,
          scheduler_running: false,
          consecutive_scan_failures: 0,
        });
      }
      return { ok: false, status: 404, statusText: "Not Found", headers: { get: () => null }, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <OverviewPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Unassessed tokens: 8/)).toBeInTheDocument();
    expect(screen.getByText("Market observation coverage")).toBeInTheDocument();
    expect(fetchMock.mock.calls.every((call) => (call[1]?.method ?? "GET") === "GET")).toBe(true);
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("/readiness/coverage"))).toBe(true);
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("/opportunities?"))).toBe(false);
  });
});
