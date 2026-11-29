import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { displayValue, shortMint } from "../lib/format";
import { Badge, Card, PageHeader, QueryState, StatCard, Table } from "../components/ui";

type TradersStatus = {
  engine_kind?: string;
  rule_version?: string;
  genuine_wallets?: number;
  mock_wallets?: number;
  research_readiness?: string;
  provider_status?: string;
  collection_triggered?: boolean;
  copy_trading?: boolean;
  live_http?: boolean;
  rpc?: boolean;
};

type TraderRow = {
  wallet: string;
  evidence_kind?: string;
  cohort?: string;
  sample_size?: number | string;
  realized_after_cost?: number | string;
  win_rate?: number | string;
  flags?: string[];
  completeness?: number | string;
  mocked?: boolean;
};

type PatternRow = {
  wallet: string;
  evidence_kind?: string;
  partial_exits?: number;
  entries_with_verified_pool_clock?: number;
  inferred_skill?: string;
};

function cohortTone(cohort: string | undefined) {
  if (cohort === "CONSISTENT_PROFITABLE") return "emerald" as const;
  if (cohort === "CONSISTENT_UNPROFITABLE") return "rose" as const;
  if (cohort === "SUSPICIOUS_ACTIVITY") return "rose" as const;
  if (cohort === "HIGH_VARIANCE") return "amber" as const;
  return "zinc" as const;
}

export function SmartTraderPage() {
  const status = useQuery({
    queryKey: ["research-traders-status"],
    queryFn: () => api.researchTradersStatus() as Promise<TradersStatus>,
    staleTime: 120_000,
  });
  const traders = useQuery({
    queryKey: ["research-traders"],
    queryFn: () => api.researchTraders() as Promise<{ items?: TraderRow[]; genuine_wallets?: number }>,
    staleTime: 120_000,
  });
  const dashboard = useQuery({
    queryKey: ["research-dashboard"],
    queryFn: () =>
      api.researchDashboard() as Promise<{
        stage45?: { genuine_wallets?: number; genuine_transactions?: number; verified_swaps?: number; profitability?: string };
      }>,
    staleTime: 120_000,
  });
  const patterns = useQuery({
    queryKey: ["research-trader-patterns"],
    queryFn: () => api.researchTraderPatterns() as Promise<{ items?: PatternRow[] }>,
    staleTime: 120_000,
  });

  const items = traders.data?.items ?? [];
  const genuine = items.filter((row) => row.evidence_kind === "GENUINE_PROVIDER");
  const mocks = items.filter((row) => row.mocked || row.evidence_kind === "MOCK");
  const st = status.data;
  const genuineCount = st?.genuine_wallets ?? 0;

  return (
    <div className="space-y-4">
      <PageHeader
        kicker="Stage 44 research desk"
        title="Smart Trader Intelligence"
        subtitle="Read-only research of public-wallet fixtures. Historical profitability is not a future guarantee. Copy-trading is disabled. GET endpoints never collect wallet history."
      />
      <div className="flex flex-wrap gap-2">
        <Badge>PAPER_ONLY</Badge>
        <Badge tone="zinc">{st?.engine_kind || "rule-based research intelligence"}</Badge>
        <Badge tone="amber">MOCK fixtures separated</Badge>
        <Badge>No copy-trading</Badge>
      </div>
      <Card title="Stage 45 genuine wallet history" eyebrow="Stored public-wallet research. Not a profitable-trader ranking.">
        <QueryState isLoading={status.isLoading} error={status.error}>
          <div className="grid grid-cols-1 gap-3 min-[390px]:grid-cols-2 xl:grid-cols-4">
            <StatCard label="Genuine wallets studied" value={displayValue(dashboard.data?.stage45?.genuine_wallets)} hint="One public wallet from the completed Stage 45 ledger" />
            <StatCard label="Genuine transactions" value={displayValue(dashboard.data?.stage45?.genuine_transactions)} />
            <StatCard label="Verified swaps" value={displayValue(dashboard.data?.stage45?.verified_swaps)} />
            <StatCard label="Profitability" value={displayValue(dashboard.data?.stage45?.profitability)} hint="This wallet is not a verified profitable trader" />
          </div>
          <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-zinc-200">
            <li>A balance change is not a verified swap unless a known AMM program explains it.</li>
            <li>The fee payer was not treated as the token owner.</li>
            <li>USD fees and quote valuation stayed UNKNOWN.</li>
          </ul>
        </QueryState>
      </Card>
      <div className="grid gap-3 md:grid-cols-4">
        <StatCard label="Stage 44 genuine wallets" value={displayValue(genuineCount)} hint="Stage 44 itself stored no genuine wallets" />
        <StatCard label="Mock fixtures" value={displayValue(st?.mock_wallets)} />
        <StatCard label="Research readiness" value={displayValue(st?.research_readiness)} />
        <StatCard label="Provider status" value={displayValue(st?.provider_status)} />
      </div>
      <Card title="Tracked public wallets" eyebrow="Stage 44 list. This request does not collect wallets.">
        <QueryState
          isLoading={traders.isLoading || status.isLoading}
          error={traders.error || status.error}
          empty={genuine.length === 0}
          emptyMessage="No genuine public wallets are tracked. Stage 44 used MOCK fixtures only. They are listed below and are not live profitable traders."
        >
          <Table
            headers={["Wallet", "Cohort", "Sample", "After-cost PnL", "Win rate", "Flags"]}
          >
            {genuine.map((row) => (
              <tr key={row.wallet} className="border-b border-white/5">
                <td className="px-3 py-2 font-mono">{shortMint(row.wallet)}</td>
                <td className="px-3 py-2">
                  <Badge tone={cohortTone(row.cohort)}>{row.cohort || "UNKNOWN"}</Badge>
                </td>
                <td className="px-3 py-2">{displayValue(row.sample_size)}</td>
                <td className="px-3 py-2">{displayValue(row.realized_after_cost)}</td>
                <td className="px-3 py-2">{displayValue(row.win_rate)}</td>
                <td className="px-3 py-2">{row.flags?.length ? row.flags.join(", ") : "none"}</td>
              </tr>
            ))}
          </Table>
        </QueryState>
      </Card>
      <details className="rounded-xl border border-white/10 p-4">
        <summary className="cursor-pointer text-sm text-zinc-100">Stage 44 MOCK fixtures</summary>
        <div className="mt-3">
      <Card title="MOCK research fixtures" eyebrow="Not genuine profitable traders">
        <p className="mb-3 text-sm text-amber-200">
          These rows are labeled MOCK. They exist to exercise cost basis, losses, airdrops, missing fees, and suspicious flags. They are not ranked live traders.
        </p>
        {mocks.length === 0 ? (
          <p className="text-sm text-zinc-400">No mock fixtures in the isolated report.</p>
        ) : (
          <Table headers={["Wallet", "Cohort", "Sample", "After-cost", "Completeness", "Flags"]}>
            {mocks.map((row) => (
              <tr key={row.wallet} className="border-b border-white/5">
                <td className="px-3 py-2 font-mono">{shortMint(row.wallet)}</td>
                <td className="px-3 py-2">
                  <Badge tone={cohortTone(row.cohort)}>{row.cohort || "UNKNOWN"}</Badge>
                </td>
                <td className="px-3 py-2">{displayValue(row.sample_size)}</td>
                <td className="px-3 py-2">{displayValue(row.realized_after_cost)}</td>
                <td className="px-3 py-2">{displayValue(row.completeness)}</td>
                <td className="px-3 py-2">{row.flags?.length ? row.flags.join(", ") : "none"}</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
        </div>
      </details>
      <Card title="Behavioral patterns" eyebrow="GET /api/v1/research/traders/patterns — observed, not inferred skill">
        <QueryState
          isLoading={patterns.isLoading}
          error={patterns.error}
          empty={(patterns.data?.items ?? []).length === 0}
          emptyMessage="No pattern observations. UNKNOWN rather than reconstructed from present-day market cap or liquidity."
        >
          <Table headers={["Wallet", "Kind", "Pool-clock entries", "Partial exits", "Inferred skill"]}>
            {(patterns.data?.items ?? []).map((row) => (
              <tr key={row.wallet} className="border-b border-white/5">
                <td className="px-3 py-2 font-mono">{shortMint(row.wallet)}</td>
                <td className="px-3 py-2">{row.evidence_kind || "UNKNOWN"}</td>
                <td className="px-3 py-2">{displayValue(row.entries_with_verified_pool_clock)}</td>
                <td className="px-3 py-2">{displayValue(row.partial_exits)}</td>
                <td className="px-3 py-2">{displayValue(row.inferred_skill)}</td>
              </tr>
            ))}
          </Table>
        </QueryState>
      </Card>
      <Card title="Safety">
        <ul className="space-y-1 text-sm text-zinc-400">
          <li>Collection triggered: {String(st?.collection_triggered ?? false)}</li>
          <li>Live HTTP: {String(st?.live_http ?? false)} · RPC: {String(st?.rpc ?? false)}</li>
          <li>Copy-trading: {String(st?.copy_trading ?? false)}</li>
          <li>STI cannot override missing liquidity, security blockers, unverified identity, stale data, or missing evidence.</li>
        </ul>
      </Card>
    </div>
  );
}
