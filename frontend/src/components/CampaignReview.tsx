import { displayUsd, displayValue, shortMint } from "../lib/format";
import { Badge, Card } from "./ui";

export type MonitoredToken = {
  name?: string;
  symbol?: string;
  pool?: string;
  dex?: string;
  pool_age_at_discovery?: string;
  pool_created_at?: string;
  discovery_retrieved_at?: string;
  latest_retrieved_at?: string;
  initial_price_usd?: number | string;
  latest_price_usd?: number | string;
  observed_price_change_pct?: number | string;
  initial_liquidity_usd?: number | string;
  latest_liquidity_usd?: number | string;
  mint_authority?: string;
  freeze_authority?: string;
  token_program?: string;
  holder_concentration?: string;
  extension_risks?: string[];
  missing_evidence?: string[];
  agent_decision?: string;
  decision_reason?: string;
  safe?: boolean;
};

export type DiscoveredPool = {
  name?: string;
  symbol?: string;
  pool?: string;
  dex?: string;
  pool_created_at?: string;
  cohort?: string;
  rejection_reasons?: string[];
};

export type StageCampaign = {
  gecko_status?: string;
  gecko_executed?: boolean;
  gecko_attempts?: number;
  gecko_max?: number;
  dex_status?: string;
  dex_executed?: boolean;
  genuine_new_pools?: number;
  monitored?: MonitoredToken[];
  discovered?: DiscoveredPool[];
  provider_health?: string;
};

function changeText(value: number | string | undefined) {
  if (typeof value !== "number" || !Number.isFinite(value)) return displayValue(value);
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}%`;
}

export function MonitoredCards({ rows }: { rows: MonitoredToken[] }) {
  if (!rows.length) return <p className="text-sm text-zinc-300">No stored monitored candidates.</p>;
  return (
    <div className="grid gap-3 md:grid-cols-2">
      {rows.map((row) => (
        <article key={row.pool} className="min-w-0 rounded-lg border border-white/10 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-zinc-100">
              {displayValue(row.name)} <span className="text-zinc-300">{displayValue(row.symbol)}</span>
            </h3>
            <Badge tone="amber">{displayValue(row.agent_decision)}</Badge>
          </div>
          <p className="mt-1 text-xs text-zinc-300">
            Pool age at discovery {displayValue(row.pool_age_at_discovery)} · {displayValue(row.dex)}
          </p>
          <dl className="mt-2 grid grid-cols-2 gap-2 text-xs text-zinc-200">
            <div>
              <dt className="text-zinc-400">Initial price</dt>
              <dd className="font-mono">{displayUsd(row.initial_price_usd)}</dd>
            </div>
            <div>
              <dt className="text-zinc-400">Latest price</dt>
              <dd className="font-mono">{displayUsd(row.latest_price_usd)}</dd>
            </div>
            <div>
              <dt className="text-zinc-400">Observed change</dt>
              <dd>{changeText(row.observed_price_change_pct)}</dd>
            </div>
            <div>
              <dt className="text-zinc-400">Liquidity</dt>
              <dd>
                {displayUsd(row.initial_liquidity_usd)} → {displayUsd(row.latest_liquidity_usd)}
              </dd>
            </div>
          </dl>
          <p className="mt-2 text-xs text-zinc-300">
            Mint {displayValue(row.mint_authority)}, freeze {displayValue(row.freeze_authority)}, program{" "}
            {displayValue(row.token_program)}. Concentration {displayValue(row.holder_concentration)}. Incomplete
            security is not safe.
          </p>
          <p className="mt-1 text-xs text-amber-100">Missing: {(row.missing_evidence ?? []).join(", ") || "UNKNOWN"}</p>
          <details className="mt-2 text-xs text-zinc-300">
            <summary className="cursor-pointer text-zinc-200">Timestamps and pool</summary>
            <p className="mt-1 break-all">Created {displayValue(row.pool_created_at)}</p>
            <p className="break-all">Discovery read {displayValue(row.discovery_retrieved_at)}</p>
            <p className="break-all">Latest read {displayValue(row.latest_retrieved_at)}</p>
            <p className="break-all">Pool {displayValue(row.pool)}</p>
            <p>Reason {displayValue(row.decision_reason)}. Quote change is not an executable return.</p>
          </details>
        </article>
      ))}
    </div>
  );
}

export function DiscoveredPools({ rows }: { rows: DiscoveredPool[] }) {
  return (
    <details className="mt-3">
      <summary className="cursor-pointer text-sm text-zinc-200">All {rows.length} discovered pools</summary>
      <div className="mt-2 max-w-full overflow-x-auto">
        <table className="min-w-full text-left text-xs text-zinc-200">
          <thead>
            <tr className="border-b border-white/10 text-zinc-300">
              <th className="px-2 py-2">Token</th>
              <th className="px-2 py-2">DEX</th>
              <th className="px-2 py-2">Created</th>
              <th className="px-2 py-2">Cohort</th>
              <th className="px-2 py-2">Reason</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.pool} className="border-b border-white/5">
                <td className="px-2 py-2">
                  {displayValue(row.symbol)}
                  <span className="mt-0.5 block text-zinc-400">{shortMint(row.pool, 4)}</span>
                </td>
                <td className="px-2 py-2">{displayValue(row.dex)}</td>
                <td className="px-2 py-2">{displayValue(row.pool_created_at)}</td>
                <td className="px-2 py-2">{displayValue(row.cohort)}</td>
                <td className="px-2 py-2">{row.rejection_reasons?.length ? row.rejection_reasons.join(", ") : "monitored"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

export function CampaignSummary({ campaign }: { campaign?: StageCampaign }) {
  return (
    <Card title="Stage 46 Gecko campaign" eyebrow="Completed stored research, shown before older Stage 41–43 rows">
      <div className="mb-3 flex flex-wrap gap-2 text-xs">
        <Badge tone="emerald">Gecko {displayValue(campaign?.gecko_status)} · {displayValue(campaign?.gecko_attempts)}/{displayValue(campaign?.gecko_max)}</Badge>
        <Badge tone="amber">Original Dex campaign {displayValue(campaign?.dex_status)} · not executed</Badge>
      </div>
      <p className="mb-3 text-sm text-zinc-300">
        {displayValue(campaign?.genuine_new_pools)} genuine pools were on the discovery page. Five were monitored.
        Observed price changes are quote changes, not trading returns. The original Dex campaign was not dispatched.
      </p>
      <MonitoredCards rows={campaign?.monitored ?? []} />
      <DiscoveredPools rows={campaign?.discovered ?? []} />
    </Card>
  );
}
