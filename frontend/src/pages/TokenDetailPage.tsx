import { lazy, Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { CopyButton } from "../components/CopyButton";
import { EvidenceHistory } from "../components/EvidenceHistory";
import { EvidenceTimeline } from "../components/EvidenceTimeline";
import { DecisionEvidencePanel } from "../components/DecisionEvidencePanel";
import { ReadinessChecklistPanel } from "../components/ReadinessChecklistPanel";
import { OrderPreflightPanel } from "../components/OrderPreflightPanel";
import { HistoricalSimulationPanel } from "../components/HistoricalSimulationPanel";
import { PaperOrderAssumptions } from "../components/PaperOrderAssumptions";
import { Hint } from "../components/Tooltip";
import { Badge, Card, PageHeader, QueryState, StatCard, Table } from "../components/ui";
import { api } from "../lib/api";
import {
  evidenceExecutableDisplay,
  evidenceFreshnessLabel,
  identityView,
  opportunityView,
  securityView,
} from "../lib/enrichment";
import { displayPrice, displayUsd, displayValue, formatTime, identityStatusLabel, shortMint } from "../lib/format";
import type { TokenOpportunity, TokenResearch, TokenSecurity } from "../lib/types";

const SnapshotCharts = lazy(() => import("../components/SnapshotCharts"));

const WARNING_COPY: Record<string, string> = {
  STALE_DATA: "Stored observations or assessments are stale. Not a current market or security signal.",
  INSUFFICIENT_SECURITY_CONFIDENCE: "Security confidence is insufficient. Missing evidence is not safe.",
  MISSING_MARKET_OBSERVATIONS: "No stored market snapshot. Price and liquidity stay UNKNOWN.",
  UNSUPPORTED_QUOTE_PROVENANCE: "Quote provenance is missing or unsupported. Not executable.",
  UNVERIFIED_POOL_IDENTITY: "Pool identity is not currently verified. Historical VERIFIED is not a live guarantee.",
  UNSUPPORTED_ENTRY_PAIR_PROVENANCE: "A historical paper order used a quote pool that is not the tracked pool.",
};

export function TokenDetailPage() {
  const { mint = "" } = useParams();
  const research = useQuery({
    queryKey: ["token-research", mint],
    queryFn: () => api.tokenResearch(mint) as Promise<TokenResearch>,
    enabled: Boolean(mint),
  });
  const data = research.data;
  const summary = data?.summary;
  const snapshots = [...(data?.snapshots ?? [])].reverse().slice(0, 30);
  const opp = opportunityView(
    summary
      ? ({
          token_address: summary.token_address,
          symbol: summary.symbol,
          name: summary.name,
          liquidity_usd: summary.liquidity_usd,
          assessment: data?.opportunity.latest
            ? {
                status: data.opportunity.latest.status || "UNSCORED",
                ranking_label: data.opportunity.latest.ranking_label || "UNKNOWN",
                opportunity_score: data.opportunity.latest.opportunity_score ?? null,
                confidence: data.opportunity.latest.confidence ?? 0,
                data_completeness: 0,
                missing_components: [],
                warnings: [],
                explanation: data.opportunity.latest.explanation || summary.opportunity_stale_reason || "",
                narrative_match_count: null,
                security_coverage: null,
                assessed_at: data.opportunity.latest.assessed_at || "",
              }
            : null,
          freshness: { is_stale: summary.opportunity_stale, stale_reason: summary.opportunity_stale_reason },
          safety_note: "",
        } as TokenOpportunity)
      : null,
  );
  const sec = securityView(
    summary
      ? ({
          token_address: summary.token_address,
          symbol: summary.symbol,
          name: summary.name,
          assessment: data?.security.latest
            ? {
                status: data.security.latest.status || "UNASSESSED",
                observed_risk: null,
                risk_score: data.security.latest.risk_score ?? null,
                risk_band: data.security.latest.risk_band ?? null,
                confidence: data.security.latest.confidence ?? 0,
                completeness: data.security.latest.completeness ?? 0,
                unknown_categories: data.security.latest.unknown_categories ?? [],
                explanation: data.security.latest.explanation || "",
                warnings: data.security.latest.warnings ?? [],
                scanned_at: data.security.latest.scanned_at || "",
              }
            : null,
          lock_status: null,
          control_findings: [],
          safety_note: "",
        } as TokenSecurity)
      : null,
  );
  const ident = identityView(data?.identity);
  const latestEvidence = data?.evidence?.latest ?? null;
  const quoteUnsupported = Boolean(data?.warnings.includes("UNSUPPORTED_QUOTE_PROVENANCE"));

  return (
    <div>
      <PageHeader
        kicker="Token research"
        title={displayValue(summary?.name ?? summary?.symbol ?? mint)}
        subtitle="Single stored research payload. Not a live trading terminal. Catalog charts use ingest time unless a provider timestamp exists."
      />
      <p className="mb-4 text-sm">
        <Link to="/tokens" className="text-zinc-400 hover:text-zinc-200">
          ← Token Explorer
        </Link>
      </p>
      <QueryState isLoading={research.isLoading} error={research.error}>
        {data?.warnings.length ? (
          <div className="mb-4 space-y-2">
            {data.warnings.map((code) => (
              <p key={code} className="rounded-lg border border-amber-500/40 bg-amber-950/40 p-3 text-sm text-amber-100">
                <span className="font-mono font-semibold">{code}</span>
                <span className="mt-1 block">{WARNING_COPY[code] || "Stored evidence is incomplete or stale."}</span>
              </p>
            ))}
          </div>
        ) : null}

        <DecisionEvidencePanel mint={mint} />
        <ReadinessChecklistPanel mint={mint} />
        <OrderPreflightPanel mint={mint} />

        <section className="space-y-3">
          <h2 className="text-sm font-semibold">1. Market Overview</h2>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard label="Symbol" value={displayValue(summary?.symbol)} />
            <Card>
              <p className="text-xs uppercase tracking-wide text-zinc-500">Mint</p>
              <p className="mt-2 flex items-center gap-2 font-mono text-sm text-zinc-50">
                {shortMint(summary?.token_address, 6)}
                {summary?.token_address ? <CopyButton value={summary.token_address} label="Copy mint" /> : null}
              </p>
            </Card>
            <StatCard label="Tracked pool" value={shortMint(summary?.tracked_pool, 6)} />
            <StatCard
              label="Market price"
              value={displayPrice(summary?.price_usd)}
              hint={formatTime(summary?.latest_snapshot_at)}
            />
          </div>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard label="Liquidity" value={displayUsd(summary?.liquidity_usd)} />
            <StatCard label="Snapshot freshness" value={displayValue(summary?.snapshot_freshness)} />
            <StatCard
              label="Quote provenance"
              value={displayValue(data?.quote?.source)}
              hint={displayValue(data?.quote?.freshness_basis)}
            />
            <StatCard label="Last discovered" value={formatTime(summary?.last_discovered_at)} />
          </div>
        </section>

        <Card className="mt-4">
          <h2 className="mb-3 text-sm font-semibold">2. Price / Liquidity / Market Cap Charts</h2>
          {(data?.snapshots.length ?? 0) === 0 ? (
            <p className="text-sm text-zinc-400">No stored DexScreener snapshots for this mint.</p>
          ) : (
            <>
              <p className="mb-2 text-xs text-zinc-500">
                Newest stored observations (bounded). Point-in-time, not candles. Gaps are collection holes, not filled
                prices.
              </p>
              <Suspense fallback={<p className="text-sm text-zinc-500">Loading charts…</p>}>
                <SnapshotCharts snapshots={[...(data?.snapshots ?? [])]} />
              </Suspense>
              <Table headers={["Recorded", "Price", "Liquidity", "Volume 24h", "Pool"]}>
                {snapshots.map((item) => (
                  <tr key={item.id}>
                    <td className="px-3 py-2 text-xs">{formatTime(item.recorded_at)}</td>
                    <td className="px-3 py-2 font-mono">{displayPrice(item.price_usd)}</td>
                    <td className="px-3 py-2 font-mono">{displayUsd(item.liquidity_usd)}</td>
                    <td className="px-3 py-2 font-mono">{displayUsd(item.volume_24h)}</td>
                    <td className="px-3 py-2 font-mono text-xs">{shortMint(item.pair_address)}</td>
                  </tr>
                ))}
              </Table>
            </>
          )}
        </Card>

        <div className="mt-4 grid gap-4 xl:grid-cols-2">
          <Card>
            <h2 className="mb-2 text-sm font-semibold">3. Security Analysis</h2>
            <div className="space-y-2 text-sm">
              <p>
                <Badge tone={sec.assessed ? "amber" : "zinc"}>{sec.assessed ? sec.band : "UNASSESSED"}</Badge> score{" "}
                {sec.score} ·{" "}
                <Hint text="Share of required security evidence observed. Low confidence is not a safety certification.">
                  confidence {sec.confidence}
                </Hint>
              </p>
              <p className="text-zinc-400">{sec.note}</p>
              {data?.security.latest?.unknown_categories?.length ? (
                <p className="text-amber-200">Missing evidence: {data.security.latest.unknown_categories.join(", ")}</p>
              ) : null}
              {data?.security.latest?.warnings?.map((warning) => (
                <p key={warning} className="text-amber-200">
                  {warning}
                </p>
              ))}
            </div>
          </Card>
          <Card>
            <h2 className="mb-2 text-sm font-semibold">4. AI Opportunity Evaluation</h2>
            <div className="space-y-2 text-sm">
              <p>
                <Badge tone={opp.confirmed ? "emerald" : "zinc"}>{opp.label}</Badge> score {opp.score}
                {opp.stale ? (
                  <span className="ml-2">
                    <Badge tone="amber">STALE</Badge>
                  </span>
                ) : null}
              </p>
              <p className="text-zinc-400">{opp.reason}</p>
              <p className="text-xs text-zinc-500">
                Stored evaluation only. Stale or insufficient scores are not confirmed trading opportunities.
              </p>
            </div>
          </Card>
        </div>

        <Card className="mt-4">
          <h2 className="mb-2 text-sm font-semibold">5. Pool Identity and Quote Evidence</h2>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard label="Identity status" value={ident.label} hint={ident.note} />
            <StatCard label="Inspect status" value={identityStatusLabel(data?.identity)} />
            <StatCard label="Matches tracked pool" value={displayValue(ident.matchesTracked)} />
            <StatCard label="Live guarantee" value="false" hint="Historical VERIFIED is not a live guarantee." />
          </div>
          {data?.identity?.configured === false ? (
            <p className="mt-3 rounded-lg border border-amber-500/30 bg-amber-950/40 p-3 text-sm text-amber-100">
              IDENTITY_NOT_CONFIGURED — the identity evidence table is not configured. Verification is not treated as
              successful.
            </p>
          ) : null}
          {data?.identity?.latest ? (
            <div className="mt-3 text-xs text-zinc-400">
              stored {displayValue(data.identity.latest.stored_status)} · verified_at{" "}
              {formatTime(data.identity.latest.verified_at)} · superseded {String(data.identity.latest.superseded)} ·
              inspect live_guarantee {String(data.identity.latest.live_guarantee)}
            </div>
          ) : (
            <p className="mt-3 text-sm text-zinc-400">Missing identity evidence.</p>
          )}
          {latestEvidence ? (
            <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard label="Latest freshness" value={evidenceFreshnessLabel(latestEvidence)} />
              <StatCard label="Validation" value={displayValue(latestEvidence.stored_status)} />
              <StatCard label="Reject reason" value={displayValue(latestEvidence.reject_reason)} />
              <StatCard label="Executable (history)" value={String(evidenceExecutableDisplay(latestEvidence))} />
            </div>
          ) : (
            <p className="mt-4 text-sm text-zinc-400">Missing combined evidence for this mint.</p>
          )}
          {quoteUnsupported ? (
            <p className="mt-3 text-sm text-amber-200">Stored paper quote is missing or unsupported. executable=false.</p>
          ) : null}
          {data?.quote ? (
            <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard label="Quote status" value={displayValue(data.quote.status)} />
              <StatCard label="Quote source" value={displayValue(data.quote.source)} />
              <StatCard label="Quote age (s)" value={displayValue(data.quote.quote_age_seconds)} />
              <StatCard label="Quote reject" value={displayValue(data.quote.reject_reason)} />
            </div>
          ) : (
            <p className="mt-3 text-sm text-zinc-400">No stored paper quote. Price/mark remains UNKNOWN.</p>
          )}
          <details className="mt-4">
            <summary className="cursor-pointer text-sm text-emerald-300">
              Evidence history ({data?.evidence?.history.length ?? 0})
            </summary>
            <div className="mt-3">
              <EvidenceHistory rows={data?.evidence?.history ?? []} />
            </div>
          </details>
        </Card>

        <Card className="mt-4">
          <h2 className="mb-2 text-sm font-semibold">6. Evidence Timeline</h2>
          <EvidenceTimeline
            snapshots={data?.snapshots}
            securityHistory={data?.security.history}
            opportunityHistory={data?.opportunity.history}
            evidence={data?.evidence}
            identity={data?.identity}
          />
        </Card>

        <HistoricalSimulationPanel mint={mint} />

        <Card className="mt-4">
          <h2 className="mb-2 text-sm font-semibold">Paper order assumptions</h2>
          {(data?.paper_orders.length ?? 0) === 0 ? (
            <p className="text-sm text-zinc-400">No stored paper orders for this mint.</p>
          ) : (
            <div className="space-y-4">
              {data?.paper_orders.map((order) => (
                <PaperOrderAssumptions key={order.id} order={order} />
              ))}
            </div>
          )}
        </Card>
      </QueryState>
    </div>
  );
}
