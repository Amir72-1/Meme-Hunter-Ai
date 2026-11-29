import { fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TokensPage, TOKEN_PAGE_SIZE } from "./TokensPage";

function jsonOk(body: unknown) {
  return {
    ok: true,
    headers: { get: () => null },
    json: async () => body,
  };
}

function renderTokens() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TokensPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Token Explorer", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("searches and paginates with GET-only token list calls", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      const href = String(url);
      if (href.includes("/api/v1/tokens/intelligence")) {
        const parsed = new URL(href, "http://localhost");
        const offset = Number(parsed.searchParams.get("offset") || "0");
        const q = parsed.searchParams.get("q") || "";
        return jsonOk({
          items: [
            {
              token_address: q ? "mint-gato" : `mint-${offset}`,
              name: q || `Token ${offset}`,
              symbol: q ? "GATO" : "TOK",
              tracked_pool: "pool",
              price_usd: 0.00001234,
              liquidity_usd: 8000,
              latest_snapshot_at: "2026-11-21T17:00:00Z",
              snapshot_freshness: "FRESH",
              security_status: null,
              security_score: null,
              security_confidence: null,
              opportunity_status: null,
              opportunity_score: null,
              opportunity_classification: null,
              opportunity_stale: false,
              identity_configured: false,
              identity_status: "IDENTITY_NOT_CONFIGURED",
              identity_live_guarantee: false,
              missing: ["security", "opportunity"],
            },
          ],
          total: 45,
          limit: TOKEN_PAGE_SIZE,
          offset,
          sort: "snapshot_at",
          order: "desc",
        });
      }
      return {
        ok: false,
        status: 404,
        statusText: "Not Found",
        headers: { get: () => null },
        json: async () => ({ detail: "missing" }),
      };
    });
    vi.stubGlobal("fetch", fetchMock);
    renderTokens();
    expect(await screen.findByText(/Token 0/)).toBeInTheDocument();
    expect(screen.getByText(/UNASSESSED/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText(/Token 20/)).toBeInTheDocument();
    const search = screen.getByLabelText("Search name, symbol, or mint");
    fireEvent.change(search, { target: { value: "gato" } });
    fireEvent.click(screen.getByRole("button", { name: "Filter" }));
    expect(await screen.findByText("mint-gato")).toBeInTheDocument();
    const tokenCalls = fetchMock.mock.calls
      .map((call) => String(call[0]))
      .filter((url) => url.includes("/api/v1/tokens/intelligence"));
    expect(tokenCalls.some((url) => url.includes("offset=20"))).toBe(true);
    expect(tokenCalls.some((url) => url.includes("q=gato"))).toBe(true);
    expect(fetchMock.mock.calls.every((call) => call[1]?.method === "GET")).toBe(true);
  });

  it("shows API unavailable without inventing rows", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    renderTokens();
    expect(await screen.findByText("API unavailable")).toBeInTheDocument();
    expect(screen.queryByText("HIGH_OPPORTUNITY")).not.toBeInTheDocument();
  });
});
