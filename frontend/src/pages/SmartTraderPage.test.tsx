import type { ReactElement } from "react";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SmartTraderPage } from "./SmartTraderPage";

function jsonOk(body: unknown) {
  return { ok: true, headers: { get: () => null }, json: async () => body };
}

function wrap(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("Smart Trader Intelligence Stage 44", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows empty genuine wallets and labeled MOCK fixtures without POST", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      const href = String(url);
      if (init && init.method && init.method !== "GET") {
        throw new Error(`unexpected method ${init.method}`);
      }
      if (href.includes("/api/v1/research/traders/status")) {
        return jsonOk({
          engine_kind: "rule-based research intelligence",
          genuine_wallets: 0,
          mock_wallets: 2,
          research_readiness: "MOCK_FIXTURES_ONLY",
          provider_status: "no wallet-history collection in Stage 44",
          collection_triggered: false,
          copy_trading: false,
          live_http: false,
          rpc: false,
        });
      }
      if (href.includes("/api/v1/research/traders/patterns")) {
        return jsonOk({
          items: [
            {
              wallet: "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM",
              evidence_kind: "MOCK",
              partial_exits: 1,
              entries_with_verified_pool_clock: 1,
              inferred_skill: "UNKNOWN",
            },
          ],
        });
      }
      if (href.includes("/api/v1/research/traders")) {
        return jsonOk({
          items: [
            {
              wallet: "3MTRCXmasCTTp1qrvFVE1apSfKYqnGJQ3biw7wRLfdZM",
              evidence_kind: "MOCK",
              cohort: "CONSISTENT_PROFITABLE",
              sample_size: 6,
              realized_after_cost: 12,
              completeness: 1,
              mocked: true,
              flags: [],
            },
          ],
          genuine_wallets: 0,
        });
      }
      throw new Error(`unexpected ${href}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    wrap(<SmartTraderPage />);
    expect(await screen.findByText(/No genuine public wallets are tracked/i)).toBeTruthy();
    expect(screen.getByText(/MOCK research fixtures/i)).toBeTruthy();
    expect(screen.getByText(/Not genuine profitable traders/i)).toBeTruthy();
    expect(screen.getByText("CONSISTENT_PROFITABLE")).toBeTruthy();
    expect(screen.getAllByText("UNKNOWN").length).toBeGreaterThan(0);
    expect(fetchMock.mock.calls.every((call) => !call[1] || !call[1].method || call[1].method === "GET")).toBe(true);
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/v1/research/traders/status"))).toBe(true);
  });

  it("shows empty pattern state when no items", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      const href = String(url);
      if (href.includes("/traders/status")) {
        return jsonOk({ genuine_wallets: 0, mock_wallets: 0, research_readiness: "UNKNOWN", provider_status: "UNKNOWN" });
      }
      if (href.includes("/traders/patterns")) return jsonOk({ items: [] });
      if (href.includes("/traders")) return jsonOk({ items: [], genuine_wallets: 0 });
      throw new Error(href);
    });
    vi.stubGlobal("fetch", fetchMock);
    wrap(<SmartTraderPage />);
    expect(await screen.findByText(/No pattern observations/i)).toBeTruthy();
    expect(screen.getByText(/No mock fixtures in the isolated report/i)).toBeTruthy();
  });
});
