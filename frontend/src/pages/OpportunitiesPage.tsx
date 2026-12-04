import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { displayUsd, displayValue, shortMint } from "../lib/format";
import type { TokenIntelligenceList } from "../lib/types";
import { Badge, Card, PageHeader, QueryState, Table } from "../components/ui";
import { CampaignSummary, type StageCampaign } from "../components/CampaignReview";
import { ResearchCoveragePanel } from "../design/ResearchCoveragePanel";

function rankingTone(label: string | null | undefined) {
  if (label === "HIGH_OPPORTUNITY") return "emerald" as const;
  if (label === "WATCHLIST") return "sky" as const;
  if (label === "LOW_OPPORTUNITY") return "zinc" as const;
  return "amber" as const;
}

function classTone(label: string | null | undefined) {
  if (label === "SECURITY_BLOCKED") return "rose" as const;
  if (label === "EMERGING_NARRATIVE" || label === "EARLY_MARKET_ACTIVITY" || label === "RESEARCH_CANDIDATE")
    return "emerald" as const;
  if (label === "WATCHLIST") return "sky" as const;
  if (label === "ALREADY_EXTENDED" || label === "STALE_DATA") return "amber" as const;
  return "zinc" as const;
}

type ResearchCoverage = {
  tokens_requested?: number;
  tokens_observed?: number;
  tokens_absent?: number;
  known_liquidity?: number;
  provider_timestamps?: number;
  provider_timestamp_coverage_pct?: number;
  request_budget_usage?: string;
  research_candidates?: number;
  missing_evidence?: string;
  genuine_provider_observations?: number;
  evidence_kind?: "genuine" | "mock" | "unknown";
  liquidity_coverage_pct?: number;
  stage43_authorization_status?: string;
  genuine_fresh_discoveries?: number;
};

type ResearchCandidate = {
  mint: string;
  pool?: string;
  evidence_kind: string;
  classification: string;
  classification_reasons?: { supporting?: string[]; contradicting?: string[] };
  missing_evidence?: string[];
  explain?: Record<string, unknown>;
  data_freshness?: string;
  mocked?: boolean;
  discovery_source?: string;
  pool_age_hours?: number | string;
  market_cap_usd?: number | string;
  price_usd?: number | string;
  liquidity_usd?: number | string;
  promotional_status?: string;
  narrative_relevance?: string;
  security_completeness?: number | string;
};

type ResearchCandidatesResponse = { items?: ResearchCandidate[] };

type Stage47Research = {
  agent_state?: string;
  worker_state?: string;
  stored_worker_state?: string;
  worker_health?: string;
  heartbeat_age_seconds?: number | null;
  crash_reason?: string | null;
  restart_count?: number;
  failed_provider_jobs?: number;
  campaign_coverage?: { completed?: number; missed?: number; failed?: number; unfinished?: number };
  authorization_state?: string;
  campaign_started_at?: string | null;
  campaign_expires_at?: string | null;
  remaining_seconds?: number | null;
  last_completed_job?: string | null;
  next_scheduled_job?: string | null;
  last_heartbeat?: string | null;
  active_candidates?: number;
  waiting_queue?: number;
  discovery_interval_seconds?: number;
  provider_health?: string;
  budgets_remaining?: { gecko?: number; solana_rpc?: number; news_rss?: number; social?: number };
  rate_limit_cooldowns?: { method?: string; cooldown_until?: string }[];
  worker_error?: string | null;
  recent_decisions?: string[];
  latest_decision?: string;
  security_blockers?: string;
  narrative?: string;
  data_completeness?: string;
  emergency_stop?: boolean;
  scheduling_enabled?: boolean;
  known_cost?: string;
};

type Stage48Research = {
  mode?: string;
  default_profile?: string;
  current_decision?: string;
  waiting_reason?: string;
  freg_last_decision?: string | null;
  execution_eligible?: number;
  orders_enabled?: boolean;
  execution_ready?: boolean;
  security_note?: string;
};

type Stage49A4Research = {
  mode?: string;
  prospective_status?: string;
  result_class?: string;
  freg_decision?: string;
  agent_state?: string;
  strategy?: string;
  expires_at?: string | null;
  virtual_cash?: string;
  open_positions?: number;
  realized_pnl?: string;
  unrealized_pnl?: string;
  reserved_cash?: string;
  execution_costs?: string;
  equity?: string;
  drawdown?: string | null;
  emergency_stop?: boolean;
  heartbeat?: string | null;
  orders_enabled?: boolean;
  orders?: number;
  unresolved_positions?: string[];
  execution_ready?: boolean;
  budgets?: Record<string, { maximum?: number; consumed?: number; reserved?: number }>;
  candidates?: { symbol?: string; state?: string; security_decision?: string; rationale?: string }[];
};

type Stage49Research = {
  mode?: string;
  strategy?: string;
  starting_capital?: string;
  virtual_cash?: string;
  open_positions?: number;
  minimum_viable_position?: string;
  permanent_trading_expenses?: string;
  recoverable_account_rent?: string;
  entry_attractiveness?: number | string;
  execution_readiness?: number;
  execution_ready?: boolean;
  missing_evidence?: string[];
  ownership_requests_sent?: number;
  provider_requests_sent?: number;
  current_security_decision?: string;
  holder_concentration?: string;
  provider_budgets?: { gecko?: number; solana_rpc?: number; news_rss?: number; social?: number; combined?: number };
  strategy_decision?: string;
  emergency_exit_status?: string;
  execution_cost_requests_sent?: number;
  realized_pnl?: string;
  unrealized_pnl?: string;
  drawdown?: string;
  waiting_reason?: string;
  estimated_costs?: string;
  orders_enabled?: boolean;
  historical_result_class?: string;
  prospective_result_class?: string;
  synthetic_example?: { scenario?: string; entries?: number; realized_pnl?: string; label?: string; result_class?: string };
  holder_intelligence?: {
    result_class?: string;
    largest_verified_holder?: string;
    unknown_ownership_account?: string;
    security_gate?: string;
    rejection_or_waiting_reason?: string;
    developer_holdings?: string;
    verified_cluster_holdings?: string;
    suspected_cluster_exposure?: string;
    verified_liquidity_vault_holdings?: string;
    security_confidence?: number;
    security_completeness?: string;
    whale_activity?: string;
    liquidity_risk?: string;
    developer_activity?: string;
    emergency_exit_status?: string;
    evidence_freshness?: string;
  };
};

type Stage46Research = {
  verified_reconstructed_swaps?: number;
  profitability?: string;
  default_decision?: string;
  genuine_new_launches?: number;
  authorization_status?: string;
  campaign_executed?: boolean;
  campaign_requests?: number;
  known_cost?: string;
  scheduling_enabled?: boolean;
  providers?: Record<string, { coverage?: string }>;
  gecko_campaign_version?: string;
  gecko_campaign_executed?: boolean;
  gecko_campaign_requests?: number;
  genuine_new_pools?: number;
  pool_age?: string;
  token_age?: string;
  liquidity?: string;
  activity_change?: string;
  security_completeness?: string;
  narrative_relevance?: string;
  agent_decision?: string;
  rejection_reasons?: string[];
  provider_health?: string;
};

type ResearchStatus = {
  engine_kind?: string;
  llm_configured?: boolean;
  forward_evaluation?: string;
  qualified_exceptional_genuine?: number;
  collection_triggered?: boolean;
  live_http?: boolean;
};

export function OpportunitiesPage() {
  const [status, setStatus] = useState("");
  const [label, setLabel] = useState("");
  const coverage = useQuery({
    queryKey: ["research-coverage"],
    queryFn: () => api.researchCoverage() as Promise<ResearchCoverage>,
    staleTime: 120_000,
  });
  const research = useQuery({
    queryKey: ["research-candidates"],
    queryFn: () => api.researchCandidates() as Promise<ResearchCandidatesResponse>,
    staleTime: 120_000,
  });
  const researchStatus = useQuery({
    queryKey: ["research-status"],
    queryFn: () => api.researchStatus() as Promise<ResearchStatus & { forward?: { records?: number; outcomes_calculated?: boolean } }>,
    staleTime: 120_000,
  });
  const stage46 = useQuery({
    queryKey: ["research-stage46"],
    queryFn: () => api.researchStage46() as Promise<Stage46Research>,
    staleTime: 120_000,
  });
  const dashboard = useQuery({
    queryKey: ["research-dashboard"],
    queryFn: () => api.researchDashboard() as Promise<{ stage46?: StageCampaign }>,
    staleTime: 120_000,
  });
  const stage47 = useQuery({
    queryKey: ["research-stage47"],
    queryFn: () => api.researchStage47() as Promise<Stage47Research>,
    staleTime: 120_000,
  });
  const stage48 = useQuery({
    queryKey: ["research-stage48"],
    queryFn: () => api.researchStage48() as Promise<Stage48Research>,
    staleTime: 120_000,
  });
  const stage49 = useQuery({
    queryKey: ["research-stage49"],
    queryFn: () => api.researchStage49() as Promise<Stage49Research>,
    staleTime: 120_000,
  });
  const stage49a4 = useQuery({
    queryKey: ["research-stage49a4"],
    queryFn: () => api.researchStage49a4() as Promise<Stage49A4Research>,
    staleTime: 120_000,
  });
  const list = useQuery({
    queryKey: ["opportunities-intel", status, label],
    queryFn: () =>
      api.tokenIntelligence({
        limit: 50,
        opportunity_status: status || undefined,
        ranking_label: label || undefined,
      }) as Promise<TokenIntelligenceList>,
    staleTime: 120_000,
  });
  const items = (list.data?.items ?? []).filter((item) => item.opportunity_status);
  const candidates = research.data?.items ?? [];
  const genuine = candidates.filter((row) => row.evidence_kind === "GENUINE_PROVIDER");
  const mocked = candidates.filter((row) => row.evidence_kind === "MOCK" || row.mocked);
  const emerging = mocked.filter((row) => row.classification === "EMERGING_NARRATIVE");
  const blocked = candidates.filter((row) => row.classification === "SECURITY_BLOCKED");
  const cov = coverage.data;
  const engineKind =
    researchStatus.data?.engine_kind ||
    (researchStatus.data?.llm_configured ? "configured model" : "rule-based research intelligence");

  return (
    <div>
      <PageHeader
        kicker="Research desk"
        title="AI Opportunity Hunter"
        subtitle="Isolated Stage 42/43 research and the Stage 46 preflight are read-only. They are not live trading signals. Genuine, mock, and unavailable evidence stay labeled."
      />

      <div className="mb-6">
        <CampaignSummary campaign={dashboard.data?.stage46} />
      </div>

      <div className="mb-6">
        <QueryState isLoading={coverage.isLoading} error={coverage.error} empty={false}>
          <ResearchCoveragePanel
            designOnly
            tokensRequested={cov?.tokens_requested ?? 10}
            tokensSelected={cov?.tokens_requested ?? 10}
            tokensObserved={cov?.tokens_observed ?? 4}
            tokensAbsent={cov?.tokens_absent ?? 6}
            knownLiquidity={cov?.known_liquidity ?? 0}
            providerTimestamps={cov?.provider_timestamps ?? 0}
            providerTimestampCoverage={cov?.provider_timestamp_coverage_pct ?? 0}
            requestBudgetUsage={cov?.request_budget_usage ?? "1/1 Stage 41 exhausted; Stage 42 used 0"}
            liquidityAvailability={`${cov?.known_liquidity ?? 0} known (${cov?.liquidity_coverage_pct ?? 0}% coverage)`}
            researchCandidates={cov?.research_candidates ?? 0}
            missingEvidence={cov?.missing_evidence ?? "liquidity, provider timestamps, security"}
            genuineProviderObservations={cov?.genuine_provider_observations ?? 4}
            evidenceKind={cov?.evidence_kind ?? "genuine"}
            engineKind={engineKind}
            authorizationStatus={cov?.stage43_authorization_status ?? "AWAITING_LIVE_AUTHORIZATION"}
            genuineFreshDiscoveries={cov?.genuine_fresh_discoveries ?? 0}
          />
        </QueryState>
      </div>

      <Card title="Stage 46 early discovery" eyebrow="GET /api/v1/research/stage46 — not collection">
        <QueryState isLoading={stage46.isLoading} error={stage46.error} empty={false}>
          <p className="mb-3 text-xs text-zinc-500">
            Offline preflight only. Genuine collection is not authorized. A research decision is not an order, and a
            research score is not a probability of profit. MOCK lifecycle samples stay labeled MOCK.
          </p>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <p className="text-xs text-zinc-300">Genuine new launches</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.genuine_new_launches ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Verified reconstructed swaps</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.verified_reconstructed_swaps ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Default decision</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.default_decision ?? "WAIT")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Original Dex campaign</p>
              <p className="text-sm">Awaiting, not executed</p>
            </div>
          </div>
          <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <p className="text-xs text-zinc-300">Genuine new pools</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.genuine_new_pools ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Pool age</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.pool_age)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Token age</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.token_age)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Liquidity</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.liquidity)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Activity change</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.activity_change)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Security completeness</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.security_completeness)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Narrative relevance</p>
              <p className="font-mono text-sm">{displayValue(stage46.data?.narrative_relevance)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Provider health</p>
              <p className="text-sm">{displayValue(stage46.data?.provider_health)}</p>
            </div>
          </div>
          <p className="mt-3 text-xs text-zinc-400">
            Agent decision: {displayValue(stage46.data?.agent_decision ?? "WAIT")}. Rejection reasons:{" "}
            {(stage46.data?.rejection_reasons ?? []).length
              ? stage46.data?.rejection_reasons?.join(", ")
              : "none"}.{" "}
            Gecko campaign {displayValue(stage46.data?.gecko_campaign_version)} executed:{" "}
            {stage46.data?.gecko_campaign_executed ? "yes" : "no"}. Requests:{" "}
            {displayValue(stage46.data?.gecko_campaign_requests)}. Gecko new-pool label:{" "}
            {displayValue(stage46.data?.providers?.geckoterminal_new_pools?.coverage)}. The frozen discovery
            contract file is unchanged.
          </p>
          <p className="mt-3 text-xs text-zinc-400">
            Campaign executed: {stage46.data?.campaign_executed ? "yes" : "no"}. Proposed requests:{" "}
            {displayValue(stage46.data?.campaign_requests)}. Known cost: {displayValue(stage46.data?.known_cost)}.
            Scheduling: {stage46.data?.scheduling_enabled ? "enabled" : "disabled"}. Profitability:{" "}
            {displayValue(stage46.data?.profitability)}.
          </p>
        </QueryState>
      </Card>

      <Card title="Continuous Agent Monitoring" eyebrow="GET /api/v1/research/stage47 — not collection">
        <QueryState isLoading={stage47.isLoading} error={stage47.error} empty={false}>
          <p className="mb-3 text-xs text-zinc-500">
            Stage 47 is an offline preflight. The agent starts stopped, scheduling is disabled, and this page cannot
            start collection. A research decision is not an order.
          </p>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <p className="text-xs text-zinc-300">Worker health</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.worker_health ?? "not reported")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Stored campaign state</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.stored_worker_state ?? stage47.data?.worker_state ?? stage47.data?.agent_state ?? "STOPPED")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Authorization</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.authorization_state ?? "NOT_AUTHORIZED")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Last heartbeat</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.last_heartbeat ?? "none")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Heartbeat age</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.heartbeat_age_seconds ?? "unknown")}s</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Crash reason</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.crash_reason ?? "none")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Restart count</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.restart_count ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Failed provider jobs</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.failed_provider_jobs ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Active candidates</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.active_candidates ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Waiting queue</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.waiting_queue ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Discovery interval</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.discovery_interval_seconds ?? 900)}s</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Provider health</p>
              <p className="text-sm">{displayValue(stage47.data?.provider_health)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Gecko budget left</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.budgets_remaining?.gecko ?? 150)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">RPC budget left</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.budgets_remaining?.solana_rpc ?? 40)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">RSS budget left</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.budgets_remaining?.news_rss ?? 240)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Latest decision</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.latest_decision ?? "WAIT")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Emergency stop</p>
              <p className="font-mono text-sm">{stage47.data?.emergency_stop ? "latched" : "clear"}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Scheduling</p>
              <p className="font-mono text-sm">{stage47.data?.scheduling_enabled ? "enabled" : "disabled"}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Known cost</p>
              <p className="font-mono text-sm">{displayValue(stage47.data?.known_cost ?? "UNKNOWN")}</p>
            </div>
          </div>
          <p className="mt-3 text-xs text-zinc-300">
            Campaign {displayValue(stage47.data?.campaign_started_at)} to {displayValue(stage47.data?.campaign_expires_at)}. Remaining seconds{" "}
            {displayValue(stage47.data?.remaining_seconds)}. Last successful job {displayValue(stage47.data?.last_completed_job)}. Next job{" "}
            {displayValue(stage47.data?.next_scheduled_job)}. Coverage completed {displayValue(stage47.data?.campaign_coverage?.completed ?? 0)}, missed{" "}
            {displayValue(stage47.data?.campaign_coverage?.missed ?? 0)}, failed {displayValue(stage47.data?.campaign_coverage?.failed ?? 0)}, unfinished{" "}
            {displayValue(stage47.data?.campaign_coverage?.unfinished ?? 0)}. Original expiration {displayValue(stage47.data?.campaign_expires_at)}.
          </p>
          <p className="mt-1 text-xs text-zinc-300">
            Cooldowns{" "}
            {stage47.data?.rate_limit_cooldowns?.length
              ? stage47.data.rate_limit_cooldowns.map((item) => item.method).join(", ")
              : "none"}
            . Worker error {displayValue(stage47.data?.worker_error ?? "none")}. Recent decisions{" "}
            {stage47.data?.recent_decisions?.length ? stage47.data.recent_decisions.join(", ") : displayValue(stage47.data?.latest_decision ?? "WAIT")}.
          </p>
          <p className="mt-3 text-xs text-zinc-400">Security: {displayValue(stage47.data?.security_blockers)}</p>
          <p className="mt-1 text-xs text-zinc-400">Narrative: {displayValue(stage47.data?.narrative)}</p>
          <p className="mt-1 text-xs text-zinc-400">Completeness: {displayValue(stage47.data?.data_completeness)}</p>
        </QueryState>
      </Card>

      <Card title="Autonomous research decisions" eyebrow="GET /api/v1/research/stage48 — not trading">
        <QueryState isLoading={stage48.isLoading} error={stage48.error} empty={false}>
          <p className="mb-3 text-xs text-zinc-500">
            Stage 48 is an offline decision engine. It cannot place a paper or live order, connect a wallet, or restart Stage 47D.
          </p>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <p className="text-xs text-zinc-300">Current decision</p>
              <p className="font-mono text-sm">{displayValue(stage48.data?.current_decision ?? "WAIT")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Strategy profile</p>
              <p className="font-mono text-sm">{displayValue(stage48.data?.default_profile ?? "balanced")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Execution eligible</p>
              <p className="font-mono text-sm">{displayValue(stage48.data?.execution_eligible ?? 0)}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Orders</p>
              <p className="font-mono text-sm">{stage48.data?.orders_enabled ? "enabled" : "disabled"}</p>
            </div>
          </div>
          <p className="mt-3 text-xs text-zinc-300">Waiting: {displayValue(stage48.data?.waiting_reason ?? "no qualifying opportunity")}</p>
          <p className="mt-1 text-xs text-zinc-400">
            Latest stored freg research decision {displayValue(stage48.data?.freg_last_decision ?? "not compiled")}.{" "}
            {displayValue(stage48.data?.security_note ?? "Critical security evidence blocks execution.")} Mode{" "}
            {displayValue(stage48.data?.mode ?? "PAPER_ONLY")}. Execution ready {stage48.data?.execution_ready ? "yes" : "no"}.
          </p>
        </QueryState>
      </Card>

      <Card title="Paper simulation readiness" eyebrow="GET /api/v1/research/stage49 — synthetic, not a live book">
        <QueryState isLoading={stage49.isLoading} error={stage49.error} empty={false}>
          <p className="mb-3 text-xs text-zinc-500">
            Mode {displayValue(stage49.data?.mode ?? "PAPER_ONLY")}. Strategy decision {displayValue(stage49.data?.strategy_decision ?? "WAIT")}. Execution ready{" "}
            {stage49.data?.execution_ready ? "yes" : "no"}. This card does not place an order.
          </p>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <p className="text-xs text-zinc-300">Strategy</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.strategy ?? "balanced")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Starting capital</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.starting_capital ?? "100")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Available cash</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.virtual_cash ?? "100")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Open positions</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.open_positions ?? 0)}</p>
            </div>
          </div>
          <p className="mt-3 text-xs text-zinc-300">
            Prospective realized {displayValue(stage49.data?.realized_pnl ?? "0")}. Prospective unrealized {displayValue(stage49.data?.unrealized_pnl ?? "0")}. Drawdown{" "}
            {displayValue(stage49.data?.drawdown ?? "not started")}.
          </p>
          <p className="mt-1 text-xs text-zinc-300">
            Minimum viable size {displayValue(stage49.data?.minimum_viable_position ?? "WAIT")}. Permanent expenses {displayValue(stage49.data?.permanent_trading_expenses ?? "UNKNOWN")} Recoverable rent{" "}
            {displayValue(stage49.data?.recoverable_account_rent ?? "UNVERIFIED_ASSUMPTION")}.
          </p>
          <p className="mt-1 text-xs text-zinc-300">
            Historical entry attractiveness {displayValue(stage49.data?.entry_attractiveness ?? "not compiled")}. Execution readiness {displayValue(stage49.data?.execution_readiness ?? 0)}. Holder concentration{" "}
            {displayValue(stage49.data?.holder_concentration ?? "UNRESOLVED")}. Current security gate {displayValue(stage49.data?.current_security_decision ?? "REQUEST_MORE_EVIDENCE")}. Emergency exit{" "}
            {displayValue(stage49.data?.emergency_exit_status ?? "NO_OPEN_PAPER_POSITION")}.
          </p>
          <p className="mt-1 text-xs text-zinc-300">
            Missing {stage49.data?.missing_evidence?.length ? stage49.data.missing_evidence.join("; ") : "compiled report lists the gaps"}.
          </p>
          <p className="mt-1 text-xs text-zinc-300">
            Provider budget gecko {displayValue(stage49.data?.provider_budgets?.gecko ?? 26)}, solana_rpc {displayValue(stage49.data?.provider_budgets?.solana_rpc ?? 20)}, news_rss{" "}
            {displayValue(stage49.data?.provider_budgets?.news_rss ?? 4)}, combined {displayValue(stage49.data?.provider_budgets?.combined ?? 50)}. Ownership requests consumed{" "}
            {displayValue(stage49.data?.ownership_requests_sent ?? 0)}. Prospective requests {displayValue(stage49.data?.provider_requests_sent ?? 0)}. Execution-cost requests{" "}
            {displayValue(stage49.data?.execution_cost_requests_sent ?? 0)}.
          </p>
          <p className="mt-1 text-xs text-zinc-400">
            Waiting: {displayValue(stage49.data?.waiting_reason ?? "no prospective campaign")}. Synthetic {displayValue(stage49.data?.synthetic_example?.result_class ?? "synthetic")} example{" "}
            {displayValue(stage49.data?.synthetic_example?.scenario ?? "none")} ({displayValue(stage49.data?.synthetic_example?.label ?? "SYNTHETIC")}). Historical class{" "}
            {displayValue(stage49.data?.historical_result_class ?? "historical")}. Prospective class {displayValue(stage49.data?.prospective_result_class ?? "prospective")}. Orders{" "}
            {stage49.data?.orders_enabled ? "enabled" : "disabled"}.
          </p>
        </QueryState>
      </Card>

      <Card title="Holder intelligence and anti-rug-pull" eyebrow="Stored and synthetic evidence — not a live order">
        <QueryState isLoading={stage49.isLoading} error={stage49.error} empty={false}>
          <p className="mb-3 text-xs text-zinc-500">
            Verified, suspected, unknown, and synthetic holder results stay separate. An unknown large account is not labeled a developer or a pool.
          </p>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <p className="text-xs text-zinc-300">Security gate</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.holder_intelligence?.security_gate ?? "REQUEST_MORE_EVIDENCE")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Largest verified holder</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.holder_intelligence?.largest_verified_holder ?? "UNKNOWN")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Unknown ownership</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.holder_intelligence?.unknown_ownership_account ?? "UNKNOWN")}</p>
            </div>
            <div>
              <p className="text-xs text-zinc-300">Emergency exit</p>
              <p className="font-mono text-sm">{displayValue(stage49.data?.holder_intelligence?.emergency_exit_status ?? "NO_OPEN_PAPER_POSITION")}</p>
            </div>
          </div>
          <p className="mt-3 text-xs text-zinc-300">
            Developer holdings {displayValue(stage49.data?.holder_intelligence?.developer_holdings ?? "UNKNOWN")}. Verified cluster{" "}
            {displayValue(stage49.data?.holder_intelligence?.verified_cluster_holdings ?? "UNKNOWN")}. Suspected cluster{" "}
            {displayValue(stage49.data?.holder_intelligence?.suspected_cluster_exposure ?? "UNKNOWN")}. Vault holdings{" "}
            {displayValue(stage49.data?.holder_intelligence?.verified_liquidity_vault_holdings ?? "UNKNOWN")}.
          </p>
          <p className="mt-1 text-xs text-zinc-300">
            Confidence {displayValue(stage49.data?.holder_intelligence?.security_confidence ?? 0)}. Completeness{" "}
            {displayValue(stage49.data?.holder_intelligence?.security_completeness ?? "INCOMPLETE")}. Whale activity{" "}
            {displayValue(stage49.data?.holder_intelligence?.whale_activity ?? "UNKNOWN")}. Liquidity risk{" "}
            {displayValue(stage49.data?.holder_intelligence?.liquidity_risk ?? "UNKNOWN")}. Developer activity{" "}
            {displayValue(stage49.data?.holder_intelligence?.developer_activity ?? "UNKNOWN")}.
          </p>
          <p className="mt-1 text-xs text-zinc-400">
            Reason {displayValue(stage49.data?.holder_intelligence?.rejection_or_waiting_reason ?? "holder evidence is incomplete")}. Freshness{" "}
            {displayValue(stage49.data?.holder_intelligence?.evidence_freshness ?? "UNKNOWN")}. Class {displayValue(stage49.data?.holder_intelligence?.result_class ?? "historical")}.
          </p>
        </QueryState>
      </Card>

      <Card title="Prospective paper runner" eyebrow="GET /api/v1/research/stage49a4 — not a live order">
        <QueryState isLoading={stage49a4.isLoading} error={stage49a4.error} empty={false}>
          <p className="mb-3 text-xs text-zinc-500">
            Prospective status {displayValue(stage49a4.data?.prospective_status ?? "NOT_STARTED")}. Result{" "}
            {displayValue(stage49a4.data?.result_class ?? "prospective")}. Synthetic fixture results stay labeled SYNTHETIC and are separate from this book.
            Mode {displayValue(stage49a4.data?.mode ?? "PAPER_ONLY")}. Agent {displayValue(stage49a4.data?.agent_state ?? "STOPPED")}. Strategy{" "}
            {displayValue(stage49a4.data?.strategy ?? "balanced")}. Cash starts at 100 with no positions until a campaign exists. Execution ready{" "}
            {stage49a4.data?.execution_ready ? "yes" : "no"}. freg {displayValue(stage49a4.data?.freg_decision ?? "BLOCK_ENTRY")}. Controls stay off and cannot authorize requests.
          </p>
          <p className="text-xs text-zinc-300">
            Cash {displayValue(stage49a4.data?.virtual_cash ?? "100")}. Reserved {displayValue(stage49a4.data?.reserved_cash ?? "0")}. Open positions{" "}
            {displayValue(stage49a4.data?.open_positions ?? 0)}. Realized {displayValue(stage49a4.data?.realized_pnl ?? "0")}. Unrealized{" "}
            {displayValue(stage49a4.data?.unrealized_pnl ?? "UNKNOWN")}. Equity {displayValue(stage49a4.data?.equity ?? "UNKNOWN")}. Drawdown{" "}
            {displayValue(stage49a4.data?.drawdown ?? "UNKNOWN")}. Execution costs {displayValue(stage49a4.data?.execution_costs ?? "0")}.
          </p>
          <p className="mt-1 text-xs text-zinc-400">
            Provider budget{" "}
            {stage49a4.data?.budgets && Object.keys(stage49a4.data.budgets).length
              ? Object.entries(stage49a4.data.budgets)
                  .map(([name, row]) => `${name} ${row.consumed ?? 0}/${row.maximum ?? 0} reserved ${row.reserved ?? 0}`)
                  .join("; ")
              : "not started"}
            .
          </p>
          <p className="mt-1 text-xs text-zinc-300">
            Emergency stop {stage49a4.data?.emergency_stop ? "on" : "off"}. Stopping the runner does not liquidate positions. Heartbeat{" "}
            {displayValue(stage49a4.data?.heartbeat ?? "none")}. Campaign deadline {displayValue(stage49a4.data?.expires_at ?? "not started")}. Orders{" "}
            {displayValue(stage49a4.data?.orders ?? 0)}. Unresolved positions{" "}
            {(stage49a4.data?.unresolved_positions ?? []).length
              ? (stage49a4.data?.unresolved_positions ?? []).join(", ")
              : "none"}
            . Realized PnL {displayValue(stage49a4.data?.realized_pnl ?? "0")}. This card cannot enable a wallet, a signature, or a live order.
          </p>
          <p className="mt-1 text-xs text-zinc-400">
            {(stage49a4.data?.candidates ?? []).length
              ? (stage49a4.data?.candidates ?? [])
                  .map((row) => `${row.symbol ?? "token"} ${row.state ?? "UNKNOWN"} ${row.security_decision ?? ""} ${row.rationale ?? ""}`.trim())
                  .join("; ")
              : "No prospective candidates. Zero trades is a valid result."}
          </p>
        </QueryState>
      </Card>

      <Card title="Isolated research candidates" eyebrow="GET /api/v1/research/candidates — not collection">
        <p className="mb-3 text-xs text-zinc-500">
          Research labels are not buy/sell recommendations. Genuine Stage 41 rows stay labeled GENUINE_PROVIDER.
          Mock fixtures stay labeled MOCK and are never shown as live opportunities.
        </p>
        <QueryState
          isLoading={research.isLoading}
          error={research.error}
          empty={genuine.length === 0}
          emptyMessage="No genuine isolated research candidates. Zero qualified opportunities is a valid result."
        >
          <Table
            headers={[
              "Token",
              "Kind",
              "Source",
              "Pool age",
              "Mcap",
              "Price",
              "Liquidity",
              "Promo",
              "Classification",
              "Narrative",
              "Security",
              "Freshness",
              "Missing",
            ]}
          >
            {genuine.map((row) => (
              <tr key={row.mint}>
                <td className="px-3 py-2 font-mono text-[11px]">{shortMint(row.mint)}</td>
                <td className="px-3 py-2">
                  <Badge tone="sky">{row.discovery_source ? "genuine Stage 43" : "genuine historical"}</Badge>
                </td>
                <td className="px-3 py-2 text-[11px]">{displayValue(row.discovery_source)}</td>
                <td className="px-3 py-2 text-[11px]">{displayValue(row.pool_age_hours)}</td>
                <td className="px-3 py-2 font-mono text-[11px]">{displayUsd(typeof row.market_cap_usd === "number" ? row.market_cap_usd : null)}</td>
                <td className="px-3 py-2 font-mono text-[11px]">{displayUsd(typeof row.price_usd === "number" ? row.price_usd : null)}</td>
                <td className="px-3 py-2 font-mono text-[11px]">{displayUsd(typeof row.liquidity_usd === "number" ? row.liquidity_usd : null)}</td>
                <td className="px-3 py-2 text-[11px]">{displayValue(row.promotional_status)}</td>
                <td className="px-3 py-2">
                  <Badge tone={classTone(row.classification)}>{row.classification}</Badge>
                </td>
                <td className="px-3 py-2 text-[11px]">{displayValue(row.narrative_relevance)}</td>
                <td className="px-3 py-2 text-[11px]">{displayValue(row.security_completeness)}</td>
                <td className="px-3 py-2 text-[11px]">{displayValue(row.data_freshness)}</td>
                <td className="px-3 py-2 text-[11px] text-zinc-500">
                  {(row.missing_evidence ?? []).length ? (row.missing_evidence ?? []).join(", ") : "none listed"}
                </td>
              </tr>
            ))}
          </Table>
        </QueryState>
      </Card>

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card title="Emerging narratives" eyebrow="Mocked fixtures only unless stored evidence exists">
          <QueryState
            isLoading={research.isLoading}
            error={research.error}
            empty={emerging.length === 0}
            emptyMessage="No emerging-narrative research labels. Stage 42 used mocked narrative fixtures only."
          >
            <ul className="space-y-2 text-sm text-zinc-300">
              {emerging.map((row) => (
                <li key={row.mint}>
                  <Badge tone="emerald">MOCK</Badge> {shortMint(row.mint)} — {row.classification}. Affiliation is not
                  proven.
                </li>
              ))}
            </ul>
          </QueryState>
        </Card>
        <Card title="Security-blocked research rows" eyebrow="Requires security evidence; missing security is not blocked">
          <QueryState
            isLoading={research.isLoading}
            error={research.error}
            empty={blocked.length === 0}
            emptyMessage="No security-blocked research rows in isolated evidence."
          >
            <ul className="space-y-2 text-sm text-zinc-300">
              {blocked.map((row) => (
                <li key={row.mint}>
                  <Badge tone="rose">{row.mocked ? "MOCK" : row.evidence_kind}</Badge> {shortMint(row.mint)} —{" "}
                  {String((row.explain?.security_concerns as string[] | undefined)?.join("; ") || "blocked")}
                </li>
              ))}
            </ul>
          </QueryState>
        </Card>
      </div>

      <Card title="Forward evaluation status" eyebrow="Decision-time records only">
        <p className="text-sm text-zinc-400">
          Engine: {engineKind}. Horizons 15m / 1h / 6h / 24h / 7d are proposed, not scored. Outcomes:{" "}
          {researchStatus.data?.forward_evaluation || "NOT_EVALUATED"}. Collection triggered:{" "}
          {String(researchStatus.data?.collection_triggered ?? false)}. Live HTTP:{" "}
          {String(researchStatus.data?.live_http ?? false)}. Exceptional genuine setups:{" "}
          {displayValue(researchStatus.data?.qualified_exceptional_genuine ?? 0)}.
        </p>
      </Card>

      {mocked.length ? (
        <Card title="Mocked fixtures (not live)" eyebrow="Separated from genuine Stage 41 evidence">
          <p className="mb-3 text-xs text-amber-200">These rows are MOCK research fixtures and are not live opportunities.</p>
          <Table headers={["Fixture", "Classification", "Missing"]}>
            {mocked.map((row) => (
              <tr key={row.mint}>
                <td className="px-3 py-2 font-mono text-[11px]">{shortMint(row.mint)}</td>
                <td className="px-3 py-2">
                  <Badge tone={classTone(row.classification)}>{row.classification}</Badge>
                </td>
                <td className="px-3 py-2 text-[11px] text-zinc-500">{(row.missing_evidence ?? []).join(", ") || "none listed"}</td>
              </tr>
            ))}
          </Table>
        </Card>
      ) : null}

      <div className="mt-8">
        <PageHeader
          kicker="Historical production assessments"
          title="Stored catalog evaluations"
          subtitle="GET /api/v1/tokens/intelligence. These are current catalog scores, not isolated Stage 42 discovery, and not live execution."
        />
      </div>
      <div className="mb-4 flex flex-wrap gap-2">
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value)}
          className="rounded-lg border border-white/10 bg-ink-800 px-3 py-2 text-sm"
        >
          <option value="">All statuses</option>
          <option value="SCORED">SCORED</option>
          <option value="LOW_CONFIDENCE">LOW_CONFIDENCE</option>
          <option value="INSUFFICIENT_DATA">INSUFFICIENT_DATA</option>
        </select>
        <select
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          className="rounded-lg border border-white/10 bg-ink-800 px-3 py-2 text-sm"
        >
          <option value="">All labels</option>
          <option value="HIGH_OPPORTUNITY">HIGH_OPPORTUNITY</option>
          <option value="WATCHLIST">WATCHLIST</option>
          <option value="LOW_OPPORTUNITY">LOW_OPPORTUNITY</option>
        </select>
      </div>
      <Card>
        <QueryState
          isLoading={list.isLoading}
          error={list.error}
          empty={items.length === 0}
          emptyMessage="No stored opportunity assessments match these filters."
        >
          <p className="mb-3 text-xs text-zinc-500">
            GET /api/v1/tokens/intelligence. Stale scores are labeled and are not current signals.
          </p>
          <Table headers={["Token", "Score", "Confidence", "Completeness", "Liquidity", "Security", "Missing data", "Evidence"]}>
            {items.map((item) => (
              <tr key={item.token_address}>
                <td className="px-3 py-2">
                  <Link className="text-emerald-300 hover:underline" to={`/tokens/${item.token_address}`}>
                    {displayValue(item.symbol)}
                  </Link>
                  <div className="font-mono text-[11px] text-zinc-500">{shortMint(item.token_address)}</div>
                </td>
                <td className="px-3 py-2 font-mono">{displayValue(item.opportunity_score)}</td>
                <td className="px-3 py-2 font-mono">{displayValue(item.opportunity_confidence)}</td>
                <td className="px-3 py-2 font-mono">{displayValue(item.security_completeness)}</td>
                <td className="px-3 py-2 font-mono">{displayUsd(item.liquidity_usd)}</td>
                <td className="px-3 py-2">
                  <Badge tone={item.security_status ? "amber" : "zinc"}>
                    {item.security_status ? displayValue(item.security_band || item.security_status) : "UNASSESSED"}
                  </Badge>
                </td>
                <td className="px-3 py-2 text-[11px] text-zinc-500">
                  {(item.missing ?? []).length ? (item.missing ?? []).join(", ") : "none listed"}
                </td>
                <td className="px-3 py-2 text-xs text-zinc-400">
                  <Badge tone={rankingTone(item.opportunity_classification)}>{item.opportunity_status}</Badge>{" "}
                  <Badge tone={item.opportunity_stale ? "amber" : rankingTone(item.opportunity_classification)}>
                    {item.opportunity_stale
                      ? `${item.opportunity_classification || "SCORED"} (STALE)`
                      : item.opportunity_classification || "UNKNOWN"}
                  </Badge>
                  {item.opportunity_stale_reason ? <div className="mt-1">{item.opportunity_stale_reason}</div> : null}
                  {item.opportunity_status !== "SCORED" ? (
                    <div className="mt-1 text-amber-200">Not a confirmed trading opportunity.</div>
                  ) : null}
                </td>
              </tr>
            ))}
          </Table>
        </QueryState>
      </Card>
    </div>
  );
}
