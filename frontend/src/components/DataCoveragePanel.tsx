import { displayPct, displayValue } from "../lib/format";
import { Card, ProvenanceBadge, QueryState, StatCard } from "./ui";

export type CatalogCoverage = {
  tokens_total: number;
  security: {
    assessed: number;
    unassessed: number;
    insufficient_or_low_confidence: number;
    observed_lower_band: number;
    scored_other_bands: number;
    enough_stored_evidence_for_valid_assessment?: number;
    missing_holder_concentration?: number;
    missing_authority_information?: number;
    missing_developer_activity?: number;
    missing_liquidity_information?: number;
    failing_completeness_or_confidence_floor?: number;
    cannot_assess_reasons?: Record<string, number>;
    note: string;
  };
  opportunity: {
    evaluated: number;
    unassessed: number;
    insufficient_or_unscored: number;
    scored: number;
    high_opportunity_scored: number;
    enough_historical_information_to_score?: number;
    cannot_evaluate_reliably?: number;
    cannot_assess_reasons?: Record<string, number>;
    note: string;
  };
  market: {
    latest_snapshot_fresh: number;
    latest_snapshot_stale: number;
    latest_snapshot_missing: number;
    latest_missing_liquidity: number;
    latest_missing_liquidity_pct: number | null;
    note: string;
  };
  historical_evidence?: {
    note?: string;
  };
  signal_readiness?: {
    live_security_signal_ready?: boolean;
    live_opportunity_signal_ready?: boolean;
    latest_snapshot_fresh?: number;
    latest_snapshot_stale?: number;
    note?: string;
  };
  note: string;
};

export function DataCoveragePanel({
  data,
  isLoading,
  error,
}: {
  data: CatalogCoverage | undefined;
  isLoading: boolean;
  error: unknown;
}) {
  const missingPct =
    data?.market.latest_missing_liquidity_pct == null
      ? "UNKNOWN"
      : displayPct(data.market.latest_missing_liquidity_pct);
  return (
    <Card title="Market observation coverage" eyebrow="Production catalog">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <ProvenanceBadge kind="catalog" />
        <p className="text-[11px] text-zinc-500">
          GET /api/v1/readiness/coverage. Isolated Stage 33–35 research databases are not mixed into this panel.
        </p>
      </div>
      <QueryState isLoading={isLoading} error={error}>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="Tokens in catalog" value={displayValue(data?.tokens_total)} />
          <StatCard
            label="Security assessed"
            value={`${displayValue(data?.security.assessed)} / ${displayValue(data?.tokens_total)}`}
          />
          <StatCard
            label="Opportunity evaluated"
            value={`${displayValue(data?.opportunity.evaluated)} / ${displayValue(data?.tokens_total)}`}
          />
          <StatCard label="Missing liquidity (latest)" value={missingPct} hint="Not plotted or treated as zero." />
        </div>
        <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="Fresh latest snapshots" value={displayValue(data?.market.latest_snapshot_fresh)} />
          <StatCard label="Stale latest snapshots" value={displayValue(data?.market.latest_snapshot_stale)} />
          <StatCard label="Missing market observations" value={displayValue(data?.market.latest_snapshot_missing)} />
          <StatCard label="Unassessed security" value={displayValue(data?.security.unassessed)} />
        </div>
        <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard
            label="Enough stored security evidence"
            value={displayValue(data?.security.enough_stored_evidence_for_valid_assessment)}
            hint="Passes 0.50/0.50 floors on stored categories. Not a live RPC score."
          />
          <StatCard
            label="Missing holder concentration"
            value={displayValue(data?.security.missing_holder_concentration)}
            hint="UNKNOWN, not low risk."
          />
          <StatCard
            label="Missing authority / developer"
            value={`${displayValue(data?.security.missing_authority_information)} / ${displayValue(data?.security.missing_developer_activity)}`}
          />
          <StatCard
            label="Historical opportunity-ready"
            value={displayValue(data?.opportunity.enough_historical_information_to_score)}
            hint="Not a current BUY/SELL signal."
          />
        </div>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <p className="rounded-lg border border-white/10 p-3 text-sm text-zinc-300">
            Unassessed tokens: {displayValue(data?.security.unassessed)}. Observed lower-band scores:{" "}
            {displayValue(data?.security.observed_lower_band)}. Those are not interchangeable. Missing evidence is not
            safe, and a stored lower band is not a verified low-risk certification.
          </p>
          <p className="rounded-lg border border-white/10 p-3 text-sm text-zinc-300">
            Insufficient/low-confidence security: {displayValue(data?.security.insufficient_or_low_confidence)}. Scored
            opportunities: {displayValue(data?.opportunity.scored)} (HIGH_OPPORTUNITY{" "}
            {displayValue(data?.opportunity.high_opportunity_scored)}). Cannot evaluate opportunity reliably:{" "}
            {displayValue(data?.opportunity.cannot_evaluate_reliably)}. Live signals ready: security=
            {displayValue(data?.signal_readiness?.live_security_signal_ready)} opportunity=
            {displayValue(data?.signal_readiness?.live_opportunity_signal_ready)}.
          </p>
        </div>
        <p className="mt-2 text-xs text-zinc-500">{data?.note}</p>
        {data?.signal_readiness?.note ? (
          <p className="mt-1 text-xs text-zinc-500">{data.signal_readiness.note}</p>
        ) : null}
      </QueryState>
    </Card>
  );
}
