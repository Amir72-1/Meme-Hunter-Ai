import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { buildChartSeries } from "../lib/chartSeries";
import { ENTRY_PAIR_WARNING, GATO_MINT } from "../lib/format";
import { apiMethods } from "../lib/api";
import { TokenDetailPage } from "./TokenDetailPage";
import type { MarketSnapshot } from "../lib/types";

vi.mock("../components/SnapshotCharts", () => {
  function Charts({ snapshots }: { snapshots: MarketSnapshot[] }) {
    const { gaps, missingLiquidity } = buildChartSeries(snapshots);
    return (
      <p>
        {gaps} collection gap{gaps === 1 ? "" : "s"}. {missingLiquidity} snapshots missing liquidity.
      </p>
    );
  }
  return { SnapshotCharts: Charts, default: Charts };
});

const TRACKED = "5E3dXLXGwmTDCokA51WYYaKttjFZBwqCoyUHBUi5gt2m";

function jsonOk(body: unknown) {
  return {
    ok: true,
    headers: { get: () => null },
    json: async () => body,
  };
}

function researchPayload(overrides: Record<string, unknown> = {}) {
  return {
    summary: {
      token_address: GATO_MINT,
      name: "GATO",
      symbol: "GATO",
      tracked_pool: TRACKED,
      dex_name: "pumpswap",
      last_discovered_at: "2026-11-21T10:00:00Z",
      latest_snapshot_at: "2026-11-21T10:00:00Z",
      price_usd: 0.01,
      liquidity_usd: 1000,
      market_cap: 5000,
      snapshot_freshness: "STALE",
      snapshot_age_seconds: 9000,
      security_status: "INSUFFICIENT_DATA",
      security_score: null,
      security_band: null,
      security_confidence: 0.1,
      security_completeness: 0.1,
      security_stale: true,
      security_unknown_categories: ["lock"],
      opportunity_status: "INSUFFICIENT_DATA",
      opportunity_score: null,
      opportunity_classification: null,
      opportunity_confidence: 0.1,
      opportunity_stale: true,
      opportunity_stale_reason: "No recent snapshots.",
      identity_configured: true,
      identity_status: "MISSING",
      identity_matches_tracked_pool: null,
      identity_live_guarantee: false,
      missing: ["identity"],
    },
    snapshots: [
      {
        id: 1,
        price_usd: 0.01,
        liquidity_usd: null,
        volume_24h: 1,
        recorded_at: "2026-11-21T08:00:00Z",
        pair_address: TRACKED,
        dex_name: "pumpswap",
      },
      {
        id: 2,
        price_usd: 0.02,
        liquidity_usd: 100,
        volume_24h: 2,
        recorded_at: "2026-11-21T11:00:00Z",
        pair_address: TRACKED,
        dex_name: "pumpswap",
      },
    ],
    snapshot_limit: 50,
    snapshot_truncated: false,
    snapshot_count: 2,
    security: {
      latest: {
        scanned_at: "2026-11-20T00:00:00Z",
        status: "INSUFFICIENT_DATA",
        risk_band: null,
        risk_score: null,
        confidence: 0.1,
        completeness: 0.1,
        unknown_categories: ["lock"],
        warnings: [],
        explanation: "incomplete",
      },
      history: [{ scanned_at: "2026-11-20T00:00:00Z", status: "INSUFFICIENT_DATA" }],
    },
    opportunity: {
      latest: {
        assessed_at: "2026-11-20T00:00:00Z",
        status: "INSUFFICIENT_DATA",
        ranking_label: null,
        opportunity_score: null,
        explanation: "incomplete",
      },
      history: [{ assessed_at: "2026-11-20T00:00:00Z", status: "INSUFFICIENT_DATA", ranking_label: "UNKNOWN" }],
    },
    identity: {
      mint_address: GATO_MINT,
      configured: true,
      status: "MISSING",
      tracked_pool_address: TRACKED,
      identity_gate_accepts: false,
      identity_gate_reason: "stored only",
      executable: false,
      live_guarantee: false,
      latest: null,
      history: [],
      note: "missing",
    },
    evidence: {
      mint_address: GATO_MINT,
      latest: null,
      history: [],
      count: 0,
      executable: false,
      max_quote_age_seconds: 60,
      note: "missing",
    },
    quote: null,
    paper_orders: [
      {
        id: 9,
        client_order_id: "gato-1",
        mint_address: GATO_MINT,
        side: "BUY",
        status: "FILLED",
        recorded_entry_price: "1.01",
        simulated_price_usd: "1.015",
        source_quote: "dexscreener_on_demand",
        pool_address: "other-pool",
        tracked_pool: TRACKED,
        slippage_bps: "50",
        fee_bps: "30",
        fee_usd: "0.01",
        slippage_usd: "0.02",
        quantity: "4.9",
        cost_basis: "4.98",
        paper_quote_id: 1,
        entry_pair_warning: ENTRY_PAIR_WARNING,
        assumptions: { quote_pair_address: "other-pool" },
        notes: ["GATO historical entry quote came from a different pool than the verified tracked PumpSwap pool."],
        created_at: "2026-11-21T00:00:00Z",
        filled_at: "2026-11-21T00:00:00Z",
        rewritten: false,
      },
    ],
    warnings: [
      "STALE_DATA",
      "INSUFFICIENT_SECURITY_CONFIDENCE",
      "UNSUPPORTED_QUOTE_PROVENANCE",
      "UNVERIFIED_POOL_IDENTITY",
      "UNSUPPORTED_ENTRY_PAIR_PROVENANCE",
    ],
    missing: ["identity"],
    executable: false,
    wrote_database: false,
    external_request: false,
    scan: false,
    note: "stored only",
    ...overrides,
  };
}

function renderDetail() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/tokens/${GATO_MINT}`]}>
        <Routes>
          <Route path="/tokens/:mint" element={<TokenDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("token research page", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders research sections, warnings, chart gaps, GATO provenance, and paper assumptions from one GET", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      expect(init?.method ?? "GET").toBe("GET");
      const href = String(url);
      if (href.includes(`/api/v1/tokens/${GATO_MINT}/research`)) {
        return jsonOk(researchPayload());
      }
      if (href.includes("/api/v1/paper/order-preflight/")) {
        return jsonOk({
          overall: "BLOCKED",
          direction: "BUY",
          hypothetical_order_size: "0.01",
          human_authorization_status: "NOT_GRANTED",
          trading_authorized: false,
          executable_quote: false,
          order_created: false,
          banner: "RESEARCH ONLY — NO ORDER WILL BE CREATED",
          fee_completeness: "INCOMPLETE",
          instruction_variant_uncertainty: true,
          missing_evidence: [],
          risk_limit_blockers: [],
        });
      }
      if (href.includes("/api/v1/paper/readiness-checklist/")) {
        return jsonOk({
          overall: "BLOCKED",
          trading_authorized: false,
          executable_quote: false,
          explanation: "Checklist is BLOCKED. Trading is not authorized.",
          passed: [],
          failed: ["price_age_within_ttl"],
          unknown: ["network_fee_estimated"],
          blockers: ["price_age_within_ttl"],
        });
      }
      if (href.includes("/api/v1/paper/decision-summary/")) {
        return jsonOk({
          status: "HISTORICAL_ONLY",
          trading_authorized: false,
          executable_quote: false,
          explanation: "Trading is not authorized.",
          blockers: ["HISTORICAL_COST_ONLY"],
          cost: { status: "HISTORICAL_ONLY", network_fee: "UNKNOWN", priority_fee: "UNKNOWN" },
        });
      }
      if (href.includes("/api/v1/paper/pumpswap-historical-preview")) {
        return jsonOk({
          status: "HISTORICAL_ESTIMATE",
          executable_quote: false,
          estimated_base_out_ui: "322.055822",
          estimated_round_trip_loss: "0.0149",
          applicable_fee_tier: { index: 10, lp_fee_bps: 20, protocol_fee_bps: 5, creator_fee_bps: 50 },
          slot_observed_at: "2026-11-22T18:51:50+00:00",
          freshness_warning: "Historical Stage 23 snapshot. Not a current executable market quote.",
          unknown_costs: { network_fee: "UNKNOWN", priority_fee: "UNKNOWN" },
        });
      }
      throw new Error(`unexpected ${href}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderDetail();
    expect(await screen.findByText("1. Market Overview")).toBeInTheDocument();
    expect(screen.getByText("2. Price / Liquidity / Market Cap Charts")).toBeInTheDocument();
    expect(screen.getByText("3. Security Analysis")).toBeInTheDocument();
    expect(screen.getByText("4. AI Opportunity Evaluation")).toBeInTheDocument();
    expect(screen.getByText("5. Pool Identity and Quote Evidence")).toBeInTheDocument();
    expect(screen.getByText("6. Evidence Timeline")).toBeInTheDocument();
    expect(screen.getByText("STALE_DATA")).toBeInTheDocument();
    expect(screen.getByText("INSUFFICIENT_SECURITY_CONFIDENCE")).toBeInTheDocument();
    expect(screen.getByText("UNSUPPORTED_QUOTE_PROVENANCE")).toBeInTheDocument();
    expect(screen.getByText("UNVERIFIED_POOL_IDENTITY")).toBeInTheDocument();
    expect(screen.getAllByText(ENTRY_PAIR_WARNING).length).toBeGreaterThan(0);
    expect(screen.getByText(/GATO historical entry quote came from a different pool/i)).toBeInTheDocument();
    expect(await screen.findByText(/collection gap/i)).toBeInTheDocument();
    expect(screen.getByText(/Recorded entry price/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /buy/i })).not.toBeInTheDocument();
    expect(await screen.findByText("Historical PumpSwap fee preview")).toBeInTheDocument();
    const researchCalls = fetchMock.mock.calls.filter((call) => String(call[0]).includes("/research"));
    expect(researchCalls).toHaveLength(1);
    expect(fetchMock.mock.calls.every((call) => (call[1]?.method ?? "GET") === "GET")).toBe(true);
  });

  it("shows API unavailable and does not POST", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    renderDetail();
    expect((await screen.findAllByText(/API unavailable/i)).length).toBeGreaterThan(0);
  });

  it("exposes GET-only api helpers", () => {
    expect(apiMethods.tokenResearch).toBe("GET");
    expect(Object.values(apiMethods).every((method) => method === "GET")).toBe(true);
  });
});
