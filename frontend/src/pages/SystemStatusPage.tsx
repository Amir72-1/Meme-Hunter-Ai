import { useQuery } from "@tanstack/react-query";
import { DataCoveragePanel, type CatalogCoverage } from "../components/DataCoveragePanel";
import { api } from "../lib/api";
import { displayValue, formatDurationMinutes, formatTime } from "../lib/format";
import { Badge, Card, PageHeader, QueryState, StatCard } from "../components/ui";

type Health = {
  status: string;
  environment: string;
  database_connected: boolean;
  paper_trading_enabled: boolean;
  paper_auto_trading: boolean;
  paper_starting_balance: number;
};
type SystemStatus = {
  application: { name: string; version: string; environment: string; status: string };
  database: { connected: boolean; backend: string };
  paper_trading: { enabled: boolean; auto_trading: boolean; live_trading: boolean; mode: string };
  message: string;
};
type Scheduler = {
  enabled: boolean;
  running: boolean;
  scan_in_progress: boolean;
  last_status: string;
  last_finished_at: string | null;
  consecutive_scan_failures: number;
  note: string;
};
type AutoStatus = { enabled?: boolean; running?: boolean; last_cycle?: { status?: string } | null };
type CollectionHealth = {
  collection_healthy: boolean;
  unhealthy_reasons: string[];
  minutes_since_latest_snapshot: number | null;
  latest_snapshot_at: string | null;
  scheduler_running: boolean;
};

export function SystemStatusPage() {
  const health = useQuery({ queryKey: ["health"], queryFn: () => api.health() as Promise<Health> });
  const system = useQuery({ queryKey: ["system-status"], queryFn: () => api.systemStatus() as Promise<SystemStatus> });
  const scheduler = useQuery({ queryKey: ["scheduler"], queryFn: () => api.schedulerStatus() as Promise<Scheduler> });
  const paper = useQuery({ queryKey: ["paper-status"], queryFn: () => api.paperStatus() });
  const entry = useQuery({ queryKey: ["auto-entry"], queryFn: () => api.autoEntryStatus() as Promise<AutoStatus> });
  const exit = useQuery({ queryKey: ["auto-exit"], queryFn: () => api.autoExitStatus() as Promise<AutoStatus> });
  const collection = useQuery({
    queryKey: ["collection-health"],
    queryFn: () => api.collectionHealth() as Promise<CollectionHealth>,
    staleTime: 120_000,
  });
  const coverage = useQuery({
    queryKey: ["catalog-coverage"],
    queryFn: () => api.catalogCoverage() as Promise<CatalogCoverage>,
    staleTime: 120_000,
  });
  const discovery = useQuery({
    queryKey: ["discovery-status"],
    queryFn: () => api.discoveryStatus() as Promise<{ last_scan_status?: string; last_scan_at?: string | null }>,
    staleTime: 120_000,
  });

  return (
    <div>
      <PageHeader
        kicker="Operations"
        title="System Status"
        subtitle="Read-only health. This page does not start the scheduler or any scan."
      />
      <QueryState isLoading={health.isLoading || system.isLoading} error={health.error || system.error}>
        <div className="mb-3 flex flex-wrap gap-2">
          <Badge tone="amber">PAPER_ONLY</Badge>
          <Badge tone="emerald">Automatic trading OFF</Badge>
          <Badge>Wallet disconnected</Badge>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="API health" value={displayValue(health.data?.status)} />
          <StatCard label="Database" value={health.data?.database_connected ? "connected" : "disconnected"} />
          <StatCard label="App version" value={displayValue(system.data?.application.version)} />
          <StatCard label="Environment" value={displayValue(system.data?.application.environment)} />
        </div>
        <p className="mt-2 text-xs text-zinc-500">{system.data?.message}</p>
      </QueryState>

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Card title="Research agent" eyebrow="Current Stage 47 health, separate from historical collection">
          <div className="grid grid-cols-1 gap-3 min-[390px]:grid-cols-2">
            <StatCard label="Agent" value="STOPPED" hint="Scheduling is not armed" />
            <StatCard label="Historical collection" value={collection.data ? String(collection.data.collection_healthy) : "UNKNOWN"} hint="Catalog snapshot health, not the research agent" />
          </div>
        </Card>
        <Card title="Paper controls">
          <QueryState isLoading={paper.isLoading} error={paper.error}>
            <div className="grid grid-cols-1 gap-3 min-[390px]:grid-cols-2">
              <StatCard label="Mode" value={displayValue((paper.data as { mode?: string } | undefined)?.mode)} />
              <StatCard label="Live trading" value={displayValue((paper.data as { live_trading?: boolean } | undefined)?.live_trading)} />
              <StatCard label="Wallet connected" value={displayValue((paper.data as { wallet_connected?: boolean } | undefined)?.wallet_connected)} />
              <StatCard label="Automatic orders" value={displayValue((paper.data as { automatic_orders?: boolean } | undefined)?.automatic_orders)} />
            </div>
            <details className="mt-3 max-w-full">
              <summary className="cursor-pointer text-sm text-zinc-200">Developer configuration</summary>
              <pre className="mt-2 max-w-full overflow-x-auto whitespace-pre-wrap break-all rounded-lg bg-black/30 p-3 font-mono text-xs text-zinc-300">
                {JSON.stringify(paper.data, null, 2)}
              </pre>
            </details>
          </QueryState>
        </Card>
        <Card>
          <h2 className="mb-3 text-sm font-semibold">Discovery scheduler</h2>
          <QueryState isLoading={scheduler.isLoading} error={scheduler.error}>
            <div className="grid gap-3 sm:grid-cols-2">
              <StatCard label="Enabled" value={displayValue(scheduler.data?.enabled)} />
              <StatCard label="Running" value={displayValue(scheduler.data?.running)} />
              <StatCard label="Last status" value={displayValue(scheduler.data?.last_status)} />
              <StatCard label="Last finished" value={formatTime(scheduler.data?.last_finished_at)} />
            </div>
            <p className="mt-2 text-xs text-zinc-500">{scheduler.data?.note}</p>
          </QueryState>
        </Card>
      </div>

      <div className="mt-4 grid gap-4 sm:grid-cols-2">
        <Card>
          <h2 className="mb-2 text-sm font-semibold">Auto-entry</h2>
          <QueryState isLoading={entry.isLoading} error={entry.error}>
            <p className="text-sm">enabled={displayValue(entry.data?.enabled)} running={displayValue(entry.data?.running)}</p>
            <p className="text-xs text-zinc-500">Last cycle {displayValue(entry.data?.last_cycle?.status)}</p>
          </QueryState>
        </Card>
        <Card>
          <h2 className="mb-2 text-sm font-semibold">Auto-exit</h2>
          <QueryState isLoading={exit.isLoading} error={exit.error}>
            <p className="text-sm">enabled={displayValue(exit.data?.enabled)} running={displayValue(exit.data?.running)}</p>
            <p className="text-xs text-zinc-500">Last cycle {displayValue(exit.data?.last_cycle?.status)}</p>
          </QueryState>
        </Card>
      </div>

      <Card className="mt-4">
        <h2 className="mb-2 text-sm font-semibold">Collector and source freshness</h2>
        <QueryState isLoading={collection.isLoading || discovery.isLoading} error={collection.error || discovery.error}>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              label="Collection healthy"
              value={collection.data ? String(collection.data.collection_healthy) : "UNKNOWN"}
            />
            <StatCard label="Scheduler running" value={displayValue(collection.data?.scheduler_running)} />
            <StatCard label="Discovery last scan" value={displayValue(discovery.data?.last_scan_status)} />
            <StatCard label="Latest snapshot" value={formatTime(collection.data?.latest_snapshot_at)} />
            <StatCard
              label="Snapshot age"
              value={formatDurationMinutes(collection.data?.minutes_since_latest_snapshot)}
              hint="Exact timestamp stays in the latest snapshot card"
            />
          </div>
          {collection.data?.unhealthy_reasons?.length ? (
            <ul className="mt-3 list-disc pl-5 text-sm text-amber-200">
              {collection.data.unhealthy_reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          ) : (
            <p className="mt-3 text-sm text-zinc-400">No stored unhealthy-reason list. Absence of errors is not live market proof.</p>
          )}
        </QueryState>
      </Card>

      <div className="mt-4">
        <DataCoveragePanel data={coverage.data} isLoading={coverage.isLoading} error={coverage.error} />
      </div>

      <Card className="mt-4">
        <h2 className="mb-2 text-sm font-semibold">Readiness</h2>
        <QueryState isLoading={collection.isLoading} error={collection.error}>
          <StatCard
            label="Collection health"
            value={collection.data ? String(collection.data.collection_healthy) : "UNKNOWN"}
            hint="Lightweight /readiness/health. Full interval histograms remain on GET /api/v1/readiness."
          />
          <details className="mt-2">
            <summary className="cursor-pointer text-sm text-zinc-200">Developer endpoints</summary>
            <p className="mt-2 break-all text-xs text-zinc-300">
              Dashboard health does not load snapshot-interval histograms. Request GET /api/v1/readiness or
              ?detail=intervals for those buckets. Collection health is not a trading signal.
            </p>
          </details>
        </QueryState>
      </Card>
    </div>
  );
}
