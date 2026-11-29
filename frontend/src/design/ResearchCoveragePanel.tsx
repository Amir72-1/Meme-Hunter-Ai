import { Card, ProvenanceBadge, StatCard } from "../components/ui";

/** Isolated research coverage. Not bound to production catalog writes. */
export const RESEARCH_COVERAGE_DESIGN_ONLY = true;

export type ResearchCoverageDesignProps = {
  designOnly?: boolean;
  tokensSelected?: number | "UNKNOWN";
  tokensRequested?: number | "UNKNOWN";
  tokensObserved?: number | "UNKNOWN";
  tokensAbsent?: number | "UNKNOWN";
  requestBudgetUsage?: string;
  providerTimestampCoverage?: number | "UNKNOWN";
  providerTimestamps?: number | "UNKNOWN";
  liquidityAvailability?: string;
  knownLiquidity?: number | "UNKNOWN";
  researchCandidates?: number | "UNKNOWN";
  missingEvidence?: string;
  genuineProviderObservations?: number | "UNKNOWN";
  evidenceKind?: "genuine" | "mock" | "unknown";
  engineKind?: string;
  authorizationStatus?: string;
  genuineFreshDiscoveries?: number | "UNKNOWN";
};

export function ResearchCoveragePanel({
  designOnly = true,
  tokensSelected = "UNKNOWN",
  tokensRequested = "UNKNOWN",
  tokensObserved = "UNKNOWN",
  tokensAbsent = "UNKNOWN",
  requestBudgetUsage = "UNKNOWN",
  providerTimestampCoverage = "UNKNOWN",
  providerTimestamps = "UNKNOWN",
  liquidityAvailability = "UNKNOWN",
  knownLiquidity = "UNKNOWN",
  researchCandidates = "UNKNOWN",
  missingEvidence = "UNKNOWN",
  genuineProviderObservations = "UNKNOWN",
  evidenceKind = "unknown",
  engineKind = "rule-based research intelligence",
  authorizationStatus = "UNKNOWN",
  genuineFreshDiscoveries = "UNKNOWN",
}: ResearchCoverageDesignProps) {
  if (!designOnly) {
    return (
      <Card title="Research Coverage" eyebrow="Blocked">
        <p className="text-sm text-rose-300">
          Isolated research must not be shown as live market data. Keep this panel on design-only provenance.
        </p>
      </Card>
    );
  }
  const mockWarning =
    evidenceKind === "mock"
      ? "Mock fixtures are labeled MOCK and are not live market data."
      : "Mock fixtures are not live market data.";
  return (
    <Card title="Research Coverage" eyebrow="Isolated Stage 42/43 — design-only provenance, not production">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <ProvenanceBadge kind="unavailable" />
        <p className="text-[11px] text-zinc-500">
          GET /api/v1/research/coverage reads isolated Stage 41–43 files only. Does not trigger collection. {mockWarning}{" "}
          Engine: {engineKind}.
        </p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Tokens requested" value={String(tokensRequested === "UNKNOWN" ? tokensSelected : tokensRequested)} />
        <StatCard label="Tokens observed" value={String(tokensObserved)} />
        <StatCard label="Tokens absent" value={String(tokensAbsent)} />
        <StatCard label="Request-budget usage" value={requestBudgetUsage} />
        <StatCard label="Provider timestamp coverage" value={String(providerTimestampCoverage)} />
        <StatCard label="Provider timestamps" value={String(providerTimestamps)} />
        <StatCard label="Liquidity availability" value={liquidityAvailability} />
        <StatCard label="Known liquidity" value={String(knownLiquidity)} />
        <StatCard label="Research candidates" value={String(researchCandidates)} />
        <StatCard label="Genuine provider observations" value={String(genuineProviderObservations)} />
        <StatCard label="Missing evidence" value={missingEvidence} />
        <StatCard label="Stage 43 authorization" value={authorizationStatus} />
        <StatCard label="Genuine fresh discoveries" value={String(genuineFreshDiscoveries)} />
      </div>
    </Card>
  );
}
