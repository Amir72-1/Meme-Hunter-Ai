import { FormEvent, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { displayValue, formatTime, identityStatusLabel, shortMint } from "../lib/format";
import type { PairIdentityInspect, TokenSecurity } from "../lib/types";
import { MonitoredCards, type MonitoredToken } from "../components/CampaignReview";
import { Badge, Card, PageHeader, QueryState, StatCard, Table } from "../components/ui";

type SecuritySummary = {
  tokens_assessed: number;
  insufficient_data: number;
  low_confidence: number;
  high_or_critical: number;
  last_scan_at: string | null;
  note: string;
};
type HighRisk = { items: TokenSecurity[]; provisional: TokenSecurity[]; total: number; provisional_total: number; note?: string };

export function SecurityPage() {
  const [mint, setMint] = useState("");
  const [lookup, setLookup] = useState("");
  const summary = useQuery({ queryKey: ["security-summary"], queryFn: () => api.securitySummary() as Promise<SecuritySummary> });
  const dashboard = useQuery({
    queryKey: ["research-dashboard"],
    queryFn: () => api.researchDashboard() as Promise<{ stage46?: { monitored?: MonitoredToken[] } }>,
    staleTime: 120_000,
  });
  const high = useQuery({ queryKey: ["security-high-risk"], queryFn: () => api.securityHighRisk() as Promise<HighRisk> });
  const token = useQuery({
    queryKey: ["security-token", lookup],
    queryFn: () => api.securityToken(lookup) as Promise<TokenSecurity>,
    enabled: Boolean(lookup),
  });
  const identity = useQuery({
    queryKey: ["identity", lookup],
    queryFn: () => api.paperIdentity(lookup) as Promise<PairIdentityInspect>,
    enabled: Boolean(lookup),
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    setLookup(mint.trim());
  }

  return (
    <div>
      <PageHeader
        kicker="Risk desk"
        title="Security Scanner"
        subtitle="Risk assessments, missing evidence, pool identity, and quote freshness. UNKNOWN is not safe."
      />
      <QueryState isLoading={summary.isLoading} error={summary.error}>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="Tokens assessed" value={displayValue(summary.data?.tokens_assessed)} />
          <StatCard label="Insufficient data" value={displayValue(summary.data?.insufficient_data)} />
          <StatCard label="Low confidence" value={displayValue(summary.data?.low_confidence)} />
          <StatCard label="High or critical" value={displayValue(summary.data?.high_or_critical)} hint={formatTime(summary.data?.last_scan_at)} />
        </div>
        {summary.data?.note ? <p className="mt-2 text-xs text-zinc-300">{summary.data.note}</p> : null}
        <p className="mt-2 text-xs text-zinc-300">These counts are historical production assessments, separate from the Stage 46 research reads below.</p>
      </QueryState>

      <Card className="mt-4" title="Stage 46 and 47 research security" eyebrow="Stored mint reads. Incomplete evidence is not safe.">
        <MonitoredCards rows={dashboard.data?.stage46?.monitored ?? []} />
      </Card>

      <Card className="mt-4">
        <h2 className="mb-3 text-sm font-semibold">Inspect mint (security + identity)</h2>
        <form onSubmit={onSubmit} className="mb-4 flex flex-wrap gap-2">
          <input
            value={mint}
            onChange={(e) => setMint(e.target.value)}
            placeholder="Mint address"
            className="w-full min-w-0 flex-1 rounded-lg border border-white/10 bg-ink-800 px-3 py-2 font-mono text-sm"
          />
          <button type="submit" className="rounded-lg bg-emerald-700 px-4 py-2 text-sm">
            Inspect
          </button>
        </form>
        {lookup ? (
          <QueryState isLoading={token.isLoading || identity.isLoading} error={token.error || identity.error}>
            <div className="space-y-3 text-sm">
              <p>
                {displayValue(token.data?.name)} ({displayValue(token.data?.symbol)}) · {shortMint(lookup, 6)}
              </p>
              {token.data?.assessment ? (
                <>
                  <p>
                    Risk {displayValue(token.data.assessment.status)} / {displayValue(token.data.assessment.risk_band)} ·
                    confidence {displayValue(token.data.assessment.confidence)} · completeness{" "}
                    {displayValue(token.data.assessment.completeness)}
                  </p>
                  <p className="text-zinc-400">{token.data.assessment.explanation}</p>
                  {token.data.assessment.unknown_categories.length ? (
                    <p className="text-amber-200">Missing security evidence: {token.data.assessment.unknown_categories.join(", ")}</p>
                  ) : null}
                  {token.data.assessment.warnings.map((warning) => (
                    <p key={warning} className="text-amber-200">
                      {warning}
                    </p>
                  ))}
                </>
              ) : (
                <p className="text-zinc-400">No assessment stored. Completeness UNKNOWN.</p>
              )}
              <p>
                Identity:{" "}
                <Badge tone={identity.data?.configured === false ? "amber" : "zinc"}>
                  {identityStatusLabel(identity.data)}
                </Badge>
              </p>
              {identity.data?.configured === false ? (
                <p className="rounded-lg border border-amber-500/30 bg-amber-950/40 p-3 text-amber-100">
                  IDENTITY_NOT_CONFIGURED — verification is not treated as successful.
                </p>
              ) : null}
            </div>
          </QueryState>
        ) : (
          <p className="text-sm text-zinc-500">Enter a mint to load GET /api/v1/security/tokens and GET /api/v1/paper/identity.</p>
        )}
      </Card>

      <Card className="mt-4">
        <h2 className="mb-3 text-sm font-semibold">Confirmed high-risk</h2>
        <QueryState
          isLoading={high.isLoading}
          error={high.error}
          empty={(high.data?.items.length ?? 0) === 0}
          emptyMessage="No confirmed high-risk assessments."
        >
          <Table headers={["Token", "Band", "Confidence", "Completeness", "Missing"]}>
            {(high.data?.items ?? []).map((item) => (
              <tr key={item.token_address}>
                <td className="px-3 py-2">
                  <Link className="text-emerald-300 hover:underline" to={`/tokens/${item.token_address}`}>
                    {displayValue(item.symbol)}
                  </Link>
                </td>
                <td className="px-3 py-2">{displayValue(item.assessment?.risk_band)}</td>
                <td className="px-3 py-2 font-mono">{displayValue(item.assessment?.confidence)}</td>
                <td className="px-3 py-2 font-mono">{displayValue(item.assessment?.completeness)}</td>
                <td className="px-3 py-2 text-xs">{item.assessment?.unknown_categories.join(", ") || "—"}</td>
              </tr>
            ))}
          </Table>
        </QueryState>
      </Card>
    </div>
  );
}
