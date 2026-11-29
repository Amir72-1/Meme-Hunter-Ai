import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { displayUsd, displayValue, formatDurationMinutes, formatTime, signedUsd } from "../lib/format";
import type { PaperPortfolio, TokenIntelligenceList, TokenSecurity } from "../lib/types";
import { CampaignSummary, type StageCampaign } from "../components/CampaignReview";
import { DataCoveragePanel, type CatalogCoverage } from "../components/DataCoveragePanel";
import { Badge, Card, PageHeader, QueryState, StatCard, Table } from "../components/ui";

type SecurityHighRisk = { items: TokenSecurity[]; provisional: TokenSecurity[]; total: number; note?: string };
type DiscoveryStatus = { last_scan_status: string; last_scan_at: string | null; note?: string };
type Dashboard = {
  agent_state?: string;
  agent_decision?: string;
  agent_explanation?: string;
  active_candidates?: number;
  qualified_opportunities?: number;
  security_blockers?: string;
  provider_health?: string;
  budgets_remaining?: { gecko?: number; solana_rpc?: number };
  recent_activity?: string;
  stage46?: StageCampaign;
};
type CollectionHealth = {
  collection_healthy: boolean;
  unhealthy_reasons: string[];
  minutes_since_latest_snapshot: number | null;
  latest_snapshot_at: string | null;
  scheduler_running: boolean;
  consecutive_scan_failures: number;
};

export function OverviewPage() {
  const portfolio = useQuery({ queryKey: ["paper-portfolio"], queryFn: () => api.paperPortfolio() as Promise<PaperPortfolio> });
  const coverage = useQuery({
    queryKey: ["catalog-coverage"],
    queryFn: () => api.catalogCoverage() as Promise<CatalogCoverage>,
    staleTime: 120_000,
  });
  const opportunities = useQuery({
    queryKey: ["opportunities-high"],
    queryFn: () =>
      api.tokenIntelligence({ ranking_label: "HIGH_OPPORTUNITY", limit: 8 }) as Promise<TokenIntelligenceList>,
    staleTime: 120_000,
  });
  const warnings = useQuery({
    queryKey: ["security-high-risk"],
    queryFn: () => api.securityHighRisk() as Promise<SecurityHighRisk>,
  });
  const discovery = useQuery({ queryKey: ["discovery-status"], queryFn: () => api.discoveryStatus() as Promise<DiscoveryStatus> });
  const health = useQuery({ queryKey: ["collection-health"], queryFn: () => api.collectionHealth() as Promise<CollectionHealth> });
  const dashboard = useQuery({
    queryKey: ["research-dashboard"],
    queryFn: () => api.researchDashboard() as Promise<Dashboard>,
    staleTime: 120_000,
  });

  const book = portfolio.data;
  const realized = signedUsd(book?.realized_pnl_usd);
  const unrealized =
    book?.valuation_status === "UNKNOWN" || book?.unrealized_pnl_usd == null
      ? { text: "UNKNOWN", tone: "text-zinc-500" }
      : signedUsd(book.unrealized_pnl_usd);
  const highItems = (opportunities.data?.items ?? []).filter(
    (item) =>
      item.opportunity_status === "SCORED" &&
      item.opportunity_classification === "HIGH_OPPORTUNITY" &&
      !item.opportunity_stale,
  );

  return (
    <div>
      <PageHeader
        kicker="Command center"
        title="Overview"
        subtitle="Read-only paper monitor. Figures come from stored backend observations only. UNKNOWN stays UNKNOWN."
      />
      <QueryState isLoading={portfolio.isLoading || dashboard.isLoading} error={portfolio.error}>
        <div className="grid grid-cols-1 gap-3 min-[390px]:grid-cols-2 xl:grid-cols-4">
          <StatCard label="Agent state" value={displayValue(dashboard.data?.agent_state ?? "STOPPED")} hint={dashboard.data?.agent_explanation} />
          <StatCard label="Latest decision" value={displayValue(dashboard.data?.agent_decision ?? "WAIT")} hint="Preferred when nothing qualifies" />
          <StatCard label="Available paper cash" value={displayUsd(book?.cash_available_usd)} />
          <StatCard label="Realized P&L" value={realized.text} tone={realized.tone} />
          <StatCard label="Unrealized P&L" value={unrealized.text} tone={unrealized.tone} hint="UNKNOWN when a valid quote is missing" />
          <StatCard label="Genuine new pools" value={displayValue(dashboard.data?.stage46?.genuine_new_pools)} />
          <StatCard label="Active monitored candidates" value={displayValue(dashboard.data?.active_candidates ?? 0)} hint="Stage 47 queue is stopped" />
          <StatCard label="Qualified opportunities" value={displayValue(dashboard.data?.qualified_opportunities ?? 0)} />
          <StatCard label="Provider health" value={displayValue(dashboard.data?.provider_health)} />
          <StatCard
            label="Research budget left"
            value={`${displayValue(dashboard.data?.budgets_remaining?.gecko)} Gecko · ${displayValue(dashboard.data?.budgets_remaining?.solana_rpc)} RPC`}
          />
        </div>
        <p className="mt-3 text-sm text-zinc-200">{displayValue(dashboard.data?.recent_activity)}</p>
        <p className="mt-1 text-sm text-amber-100">{displayValue(dashboard.data?.security_blockers)}</p>
      </QueryState>

      <div className="mt-4">
        <CampaignSummary campaign={dashboard.data?.stage46} />
      </div>

      <div className="mt-6 grid gap-4 xl:grid-cols-2">
        <Card title="Opportunity research" eyebrow="Stored SCORED labels only">
          <QueryState
            isLoading={opportunities.isLoading}
            error={opportunities.error}
            empty={highItems.length === 0}
            emptyMessage="No SCORED HIGH_OPPORTUNITY tokens. Unscored tokens are not listed as opportunities."
          >
            <Table headers={["Token", "Score", "Confidence", "Status"]}>
              {highItems.map((item) => (
                <tr key={item.token_address}>
                  <td className="px-3 py-2">
                    <Link className="text-emerald-300 hover:underline" to={`/tokens/${item.token_address}`}>
                      {displayValue(item.symbol)}
                    </Link>
                  </td>
                  <td className="px-3 py-2 font-mono">{displayValue(item.opportunity_score)}</td>
                  <td className="px-3 py-2 font-mono">{displayValue(item.opportunity_confidence)}</td>
                  <td className="px-3 py-2">
                    <Badge tone="emerald">{item.opportunity_classification}</Badge>
                  </td>
                </tr>
              ))}
            </Table>
          </QueryState>
        </Card>

        <Card title="Security scanner" eyebrow="Confirmed vs provisional">
          <QueryState
            isLoading={warnings.isLoading}
            error={warnings.error}
            empty={(warnings.data?.items.length ?? 0) + (warnings.data?.provisional.length ?? 0) === 0}
            emptyMessage="No confirmed or provisional high-risk assessments in storage."
          >
            <Table headers={["Token", "Band", "Confidence", "Kind"]}>
              {(warnings.data?.items ?? []).map((item) => (
                <tr key={`c-${item.token_address}`}>
                  <td className="px-3 py-2">{displayValue(item.symbol)}</td>
                  <td className="px-3 py-2">{displayValue(item.assessment?.risk_band)}</td>
                  <td className="px-3 py-2 font-mono">{displayValue(item.assessment?.confidence)}</td>
                  <td className="px-3 py-2">
                    <Badge tone="rose">confirmed</Badge>
                  </td>
                </tr>
              ))}
              {(warnings.data?.provisional ?? []).map((item) => (
                <tr key={`p-${item.token_address}`}>
                  <td className="px-3 py-2">{displayValue(item.symbol)}</td>
                  <td className="px-3 py-2">{displayValue(item.assessment?.observed_risk)}</td>
                  <td className="px-3 py-2 font-mono">{displayValue(item.assessment?.confidence)}</td>
                  <td className="px-3 py-2">
                    <Badge tone="amber">provisional</Badge>
                  </td>
                </tr>
              ))}
            </Table>
            {warnings.data?.note ? <p className="mt-2 text-xs text-zinc-500">{warnings.data.note}</p> : null}
          </QueryState>
        </Card>
      </div>

      <details className="mt-4 rounded-xl border border-white/10 p-4">
        <summary className="cursor-pointer text-sm text-zinc-100">Historical catalog statistics</summary>
        <div className="mt-3">
          <DataCoveragePanel data={coverage.data} isLoading={coverage.isLoading} error={coverage.error} />
        </div>
      </details>

      <Card className="mt-4" title="System health" eyebrow="Collector status · not a trading signal">
        <QueryState isLoading={discovery.isLoading || health.isLoading} error={discovery.error || health.error}>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard label="Discovery last scan" value={displayValue(discovery.data?.last_scan_status)} hint={formatTime(discovery.data?.last_scan_at)} />
            <StatCard label="Collection healthy" value={health.data ? String(health.data.collection_healthy) : "UNKNOWN"} />
            <StatCard label="Latest snapshot" value={formatTime(health.data?.latest_snapshot_at)} />
            <StatCard
              label="Snapshot age"
              value={formatDurationMinutes(health.data?.minutes_since_latest_snapshot)}
              hint={formatTime(health.data?.latest_snapshot_at)}
            />
          </div>
          {health.data?.unhealthy_reasons?.length ? (
            <ul className="mt-3 list-disc pl-5 text-sm text-amber-200">
              {health.data.unhealthy_reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : null}
        </QueryState>
      </Card>
    </div>
  );
}
