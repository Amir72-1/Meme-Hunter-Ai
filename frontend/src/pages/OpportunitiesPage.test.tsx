import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OpportunitiesPage } from "./OpportunitiesPage";

function jsonOk(body: unknown) {
  return { ok: true, headers: { get: () => null }, json: async () => body };
}

describe("AI Opportunity Hunter Stage 42 research", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders isolated coverage, empty genuine candidates, and mock labels without POST", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      const href = String(url);
      if (init && init.method && init.method !== "GET") {
        throw new Error(`unexpected method ${init.method}`);
      }
      if (href.includes("/api/v1/research/coverage")) {
        return jsonOk({
          tokens_requested: 10,
          tokens_observed: 4,
          tokens_absent: 6,
          known_liquidity: 0,
          provider_timestamps: 0,
          provider_timestamp_coverage_pct: 0,
          liquidity_coverage_pct: 0,
          request_budget_usage: "1/1 Stage 41 exhausted; Stage 42 used 0",
          research_candidates: 0,
          missing_evidence: "liquidity, provider timestamps, security",
          genuine_provider_observations: 4,
          evidence_kind: "genuine",
          stage43_authorization_status: "AWAITING_LIVE_AUTHORIZATION",
          genuine_fresh_discoveries: 0,
        });
      }
      if (href.includes("/api/v1/research/candidates")) {
        return jsonOk({
          items: [
            {
              mint: "GgWGT8DsacNd8uBANGB8nmHn5JpcHWBXwB8rBCXipump",
              evidence_kind: "GENUINE_PROVIDER",
              classification: "STALE_DATA",
              classification_reasons: { supporting: [], contradicting: ["stale clocks plus missing critical fields"] },
              missing_evidence: ["liquidity_usd", "security"],
              data_freshness: "INGEST_CLOCK_ONLY",
              mocked: false,
            },
            {
              mint: "MockBlockedToken111111111111111111111111111",
              evidence_kind: "MOCK",
              classification: "SECURITY_BLOCKED",
              classification_reasons: { supporting: [], contradicting: [] },
              missing_evidence: [],
              mocked: true,
              explain: { security_concerns: ["mint/freeze active"] },
            },
          ],
        });
      }
      if (href.includes("/api/v1/research/stage46")) {
        return jsonOk({
          verified_reconstructed_swaps: 0,
          profitability: "UNKNOWN",
          default_decision: "WAIT",
          genuine_new_launches: 0,
          authorization_status: "AWAITING_LIVE_AUTHORIZATION",
          campaign_executed: false,
          campaign_requests: 4,
          known_cost: "UNKNOWN",
          scheduling_enabled: false,
          providers: { geckoterminal_new_pools: { coverage: "LIVE_RESPONSE_RECORDED" } },
        });
      }
      if (href.includes("/api/v1/research/stage49a4")) {
        return jsonOk({
          mode: "PAPER_ONLY",
          agent_state: "STOPPED",
          strategy: "balanced",
          virtual_cash: "100",
          open_positions: 0,
          realized_pnl: "0",
          unrealized_pnl: "UNKNOWN",
          equity: "UNKNOWN",
          emergency_stop: false,
          orders_enabled: false,
          execution_ready: false,
          candidates: [],
        });
      }
      if (href.includes("/api/v1/research/stage49")) {
        return jsonOk({
          mode: "PAPER_ONLY",
          strategy: "balanced",
          virtual_cash: "100",
          open_positions: 0,
          realized_pnl: "0",
          unrealized_pnl: "0",
          waiting_reason: "No prospective campaign is authorized.",
          estimated_costs: "UNKNOWN",
          orders_enabled: false,
          synthetic_example: { scenario: "sustained_growth", entries: 1, label: "SYNTHETIC" },
        });
      }
      if (href.includes("/api/v1/research/stage48")) {
        return jsonOk({
          mode: "PAPER_ONLY",
          default_profile: "balanced",
          current_decision: "WAIT",
          waiting_reason: "No historical checkpoint had complete security.",
          freg_last_decision: "REQUEST_MORE_EVIDENCE",
          execution_eligible: 0,
          orders_enabled: false,
          execution_ready: false,
          security_note: "Stage 47D freg security is excluded from the Stage 47C replay.",
        });
      }
      if (href.includes("/api/v1/research/stage47")) {
        return jsonOk({
          agent_state: "DEAD",
          worker_health: "DEAD",
          stored_worker_state: "FAILED",
          heartbeat_age_seconds: 71368,
          crash_reason: "ValueError",
          restart_count: 0,
          failed_provider_jobs: 6,
          last_heartbeat: null,
          active_candidates: 0,
          waiting_queue: 0,
          discovery_interval_seconds: 900,
          provider_health: "OFFLINE_PREFLIGHT",
          budgets_remaining: { gecko: 150, solana_rpc: 40 },
          latest_decision: "WAIT",
          security_blockers: "missing concentration stays UNKNOWN",
          narrative: "reddit, x, and telegram NOT_CONFIGURED",
          data_completeness: "OFFLINE_CONTRACT_ONLY",
          emergency_stop: false,
          scheduling_enabled: false,
          known_cost: "UNKNOWN",
        });
      }
      if (href.includes("/api/v1/research/status")) {
        return jsonOk({
          engine_kind: "rule-based research intelligence",
          llm_configured: false,
          forward_evaluation: "NOT_EVALUATED",
          qualified_exceptional_genuine: 0,
          collection_triggered: false,
          live_http: false,
        });
      }
      if (href.includes("/api/v1/tokens/intelligence")) {
        return jsonOk({ items: [] });
      }
      return { ok: false, status: 404, statusText: "Not Found", headers: { get: () => null }, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <OpportunitiesPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText("DEAD")).toBeInTheDocument();
    expect(screen.getByText("ValueError")).toBeInTheDocument();
    expect(await screen.findByText(/Tokens requested/i)).toBeInTheDocument();
    expect(screen.getByText("10")).toBeInTheDocument();
    expect(screen.getAllByText("4").length).toBeGreaterThan(0);
    expect(screen.getByText(/not live market data/i)).toBeInTheDocument();
    expect(await screen.findByText(/STALE_DATA/)).toBeInTheDocument();
    expect(screen.getAllByText(/MOCK/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/not live opportunities/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/rule-based research intelligence/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText("WAIT").length).toBeGreaterThan(0);
    expect(screen.getByText(/Genuine collection is not authorized/i)).toBeInTheDocument();
    expect(fetchMock.mock.calls.every((call) => (call[1]?.method ?? "GET") === "GET")).toBe(true);
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/v1/research/coverage"))).toBe(true);
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("/discovery/scan"))).toBe(false);
  });

  it("shows empty isolated research state", async () => {
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      const href = String(url);
      if (href.includes("/api/v1/research/coverage")) {
        return jsonOk({
          tokens_requested: 10,
          tokens_observed: 4,
          tokens_absent: 6,
          known_liquidity: 0,
          provider_timestamps: 0,
          evidence_kind: "genuine",
        });
      }
      if (href.includes("/api/v1/research/candidates")) return jsonOk({ items: [] });
      if (href.includes("/api/v1/research/stage46")) {
        return jsonOk({
          verified_reconstructed_swaps: 0,
          profitability: "UNKNOWN",
          default_decision: "WAIT",
          genuine_new_launches: 0,
          authorization_status: "AWAITING_LIVE_AUTHORIZATION",
          campaign_executed: false,
          campaign_requests: 4,
          known_cost: "UNKNOWN",
          scheduling_enabled: false,
          providers: { geckoterminal_new_pools: { coverage: "LIVE_RESPONSE_RECORDED" } },
        });
      }
      if (href.includes("/api/v1/research/stage49a4")) {
        return jsonOk({
          mode: "PAPER_ONLY",
          agent_state: "STOPPED",
          strategy: "balanced",
          virtual_cash: "100",
          open_positions: 0,
          realized_pnl: "0",
          unrealized_pnl: "UNKNOWN",
          equity: "UNKNOWN",
          emergency_stop: false,
          orders_enabled: false,
          execution_ready: false,
          candidates: [],
        });
      }
      if (href.includes("/api/v1/research/stage49")) {
        return jsonOk({
          mode: "PAPER_ONLY",
          strategy: "balanced",
          virtual_cash: "100",
          open_positions: 0,
          realized_pnl: "0",
          unrealized_pnl: "0",
          waiting_reason: "No prospective campaign is authorized.",
          estimated_costs: "UNKNOWN",
          orders_enabled: false,
          synthetic_example: { scenario: "sustained_growth", entries: 1, label: "SYNTHETIC" },
        });
      }
      if (href.includes("/api/v1/research/stage48")) {
        return jsonOk({
          mode: "PAPER_ONLY",
          default_profile: "balanced",
          current_decision: "WAIT",
          waiting_reason: "No historical checkpoint had complete security.",
          freg_last_decision: "REQUEST_MORE_EVIDENCE",
          execution_eligible: 0,
          orders_enabled: false,
          execution_ready: false,
          security_note: "Stage 47D freg security is excluded from the Stage 47C replay.",
        });
      }
      if (href.includes("/api/v1/research/stage47")) {
        return jsonOk({
          agent_state: "DEAD",
          worker_health: "DEAD",
          stored_worker_state: "FAILED",
          heartbeat_age_seconds: 71368,
          crash_reason: "ValueError",
          restart_count: 0,
          failed_provider_jobs: 6,
          last_heartbeat: null,
          active_candidates: 0,
          waiting_queue: 0,
          discovery_interval_seconds: 900,
          provider_health: "OFFLINE_PREFLIGHT",
          budgets_remaining: { gecko: 150, solana_rpc: 40 },
          latest_decision: "WAIT",
          security_blockers: "missing concentration stays UNKNOWN",
          narrative: "reddit, x, and telegram NOT_CONFIGURED",
          data_completeness: "OFFLINE_CONTRACT_ONLY",
          emergency_stop: false,
          scheduling_enabled: false,
          known_cost: "UNKNOWN",
        });
      }
      if (href.includes("/api/v1/research/status")) {
        return jsonOk({ engine_kind: "rule-based research intelligence", collection_triggered: false });
      }
      if (href.includes("/api/v1/tokens/intelligence")) return jsonOk({ items: [] });
      return { ok: false, status: 404, statusText: "Not Found", headers: { get: () => null }, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", fetchMock);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <OpportunitiesPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByText(/Zero qualified opportunities is a valid result/i)).toBeInTheDocument();
    expect(screen.getByText(/No stored opportunity assessments match these filters/i)).toBeInTheDocument();
  });
});
