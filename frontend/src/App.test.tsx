import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import { ENTRY_PAIR_WARNING, GATO_MINT } from "./lib/format";
import { PortfolioPage } from "./pages/PortfolioPage";

function renderApp(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("routes", () => {
  it("renders navigation and PAPER_ONLY banner", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new TypeError("Failed to fetch")),
    );
    renderApp("/");
    expect(screen.getAllByText("PAPER_ONLY").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Overview").length).toBeGreaterThan(0);
    expect(screen.getByText("Token Explorer")).toBeInTheDocument();
    expect(screen.getByText("AI Opportunity Hunter")).toBeInTheDocument();
    expect(screen.getByText("Smart Trader Intelligence")).toBeInTheDocument();
    expect(screen.getByText("Security Scanner")).toBeInTheDocument();
    expect(screen.getByText("Paper Portfolio")).toBeInTheDocument();
    expect(screen.getByText("Market Intelligence")).toBeInTheDocument();
    expect(screen.getByText("System Status")).toBeInTheDocument();
    expect(screen.getByText(/Automatic trading OFF/)).toBeInTheDocument();
  });

  it("renders each primary route without crashing", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    for (const path of ["/", "/tokens", "/opportunities", "/security", "/portfolio", "/intelligence", "/smart-trader", "/system"]) {
      const { unmount } = renderApp(path);
      expect(screen.getAllByText("PAPER_ONLY").length).toBeGreaterThan(0);
      await waitFor(() => {
        expect(screen.getAllByText(/Loading workspace|PAPER_ONLY/).length).toBeGreaterThan(0);
      });
      unmount();
    }
  });

  it("lazy-loads token research route", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    renderApp("/tokens/abc");
    expect(screen.getAllByText("PAPER_ONLY").length).toBeGreaterThan(0);
    expect(
      (await screen.findAllByText(/Loading workspace|Failed to fetch|unavailable|Token not found|Request failed|API unavailable/i))
        .length,
    ).toBeGreaterThan(0);
  });
});

describe("paper portfolio GATO warning", () => {
  it("shows UNSUPPORTED_ENTRY_PAIR_PROVENANCE for GATO", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (String(url).includes("/paper/portfolio")) {
          return {
            ok: true,
            json: async () => ({
              starting_cash_usd: "10000",
              cash_available_usd: "9000",
              cash_reserved_usd: "0",
              realized_pnl_usd: "0",
              unrealized_pnl_usd: null,
              valuation_status: "UNKNOWN",
              positions: [
                {
                  id: 1,
                  mint_address: GATO_MINT,
                  quantity: "100",
                  average_cost_usd: "0.01",
                  cost_basis_usd: "1",
                  realized_pnl_usd: "0",
                  mark_price_usd: null,
                  market_value_usd: null,
                  unrealized_pnl_usd: null,
                  valuation_status: "UNKNOWN",
                  updated_at: null,
                  entry_pair_address: "old-pool",
                  tracked_pair_address: "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m",
                  entry_pair_warning: ENTRY_PAIR_WARNING,
                },
              ],
              mode: "PAPER_ONLY",
              note: "paper",
            }),
          };
        }
        if (String(url).includes("/paper/orders")) {
          return { ok: true, json: async () => ({ items: [] }) };
        }
        return { ok: false, status: 404, statusText: "Not Found", json: async () => ({}) };
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <PortfolioPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(ENTRY_PAIR_WARNING)).toBeInTheDocument();
    expect(screen.getByText(/different pool from the verified tracked PumpSwap pool/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /buy/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /sell/i })).not.toBeInTheDocument();
  });
});
