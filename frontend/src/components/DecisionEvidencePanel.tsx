import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { displayUsd, displayValue } from "../lib/format";
import { Badge, Card, QueryState, StatCard } from "./ui";

export type DecisionSummary = {
  status: string;
  trading_authorized: boolean;
  executable_quote: boolean;
  explanation: string;
  missing?: string[];
  blockers?: string[];
  security?: { status?: string | null; blockers?: string[]; confidence?: number | null };
  price_freshness?: { class?: string | null; blockers?: string[] };
  pair_identity?: { status?: string | null; live_guarantee?: boolean };
  cost?: {
    status?: string;
    fee_tier?: { lp_fee_bps?: number; protocol_fee_bps?: number; creator_fee_bps?: number; index?: number };
    estimated_round_trip_loss?: string | null;
    break_even_gross_return?: string | null;
    snapshot_age_seconds?: number | null;
    network_fee?: string;
    priority_fee?: string;
    future_slippage?: string;
  };
  liquidity?: { usd?: number | null; available?: boolean };
};

function pct(value: string | null | undefined): string {
  if (value == null || value === "") return "UNKNOWN";
  const n = Number(value);
  if (!Number.isFinite(n)) return "UNKNOWN";
  return `${(n * 100).toFixed(4)}%`;
}

function tone(status: string): "amber" | "rose" | "zinc" | "sky" {
  if (status === "SECURITY_BLOCKED") return "rose";
  if (status === "READY_FOR_FURTHER_RESEARCH") return "sky";
  if (status === "HISTORICAL_ONLY") return "amber";
  return "amber";
}

export function DecisionEvidencePanel({ mint }: { mint: string }) {
  const query = useQuery({
    queryKey: ["paper-decision-summary", mint],
    queryFn: () => api.paperDecisionSummary(mint) as Promise<DecisionSummary>,
    enabled: Boolean(mint),
    refetchOnWindowFocus: false,
    refetchInterval: false,
    staleTime: Infinity,
  });
  const data = query.data;
  const cost = data?.cost;
  const tier = cost?.fee_tier;

  return (
    <Card className="mt-4">
      <h2 className="mb-2 text-sm font-semibold">Paper decision evidence</h2>
      <p className="mb-3 text-xs text-amber-200">
        Research classification only. Not a trade signal. No BUY/SELL. executable_quote=false.
      </p>
      <QueryState isLoading={query.isLoading} error={query.error}>
        {data ? (
          <>
            <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
              <Badge tone={tone(data.status)}>{data.status}</Badge>
              <span className="text-zinc-400">trading authorized {String(data.trading_authorized)}</span>
              <span className="text-zinc-400">executable {String(data.executable_quote)}</span>
            </div>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard
                label="Security blockers"
                value={data.security?.blockers?.length ? data.security.blockers.join(", ") : "none"}
                hint={displayValue(data.security?.status)}
              />
              <StatCard
                label="Freshness blockers"
                value={data.price_freshness?.blockers?.length ? data.price_freshness.blockers.join(", ") : "none"}
                hint={displayValue(data.price_freshness?.class)}
              />
              <StatCard
                label="Pair verification"
                value={displayValue(data.pair_identity?.status)}
                hint="Historical VERIFIED is not a live guarantee."
              />
              <StatCard
                label="Cost evidence"
                value={displayValue(cost?.status)}
                hint={
                  tier
                    ? `tier ${tier.index ?? "?"} · ${tier.lp_fee_bps}/${tier.protocol_fee_bps}/${tier.creator_fee_bps} bps`
                    : "GATO fees are not copied to other mints."
                }
              />
            </div>
            <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard label="Liquidity" value={data.liquidity?.available ? displayUsd(data.liquidity.usd) : "UNKNOWN"} />
              <StatCard label="Round-trip cost" value={pct(cost?.estimated_round_trip_loss ?? null)} />
              <StatCard label="Break-even" value={pct(cost?.break_even_gross_return ?? null)} />
              <StatCard
                label="Unknown costs"
                value={`${cost?.network_fee ?? "UNKNOWN"} / ${cost?.priority_fee ?? "UNKNOWN"}`}
                hint={`future slippage ${cost?.future_slippage ?? "UNKNOWN"}`}
              />
            </div>
            {data.missing?.length ? (
              <p className="mt-3 text-sm text-amber-200">Missing data: {data.missing.join(", ")}</p>
            ) : null}
            {data.blockers?.length ? (
              <p className="mt-2 text-xs text-zinc-500">Blockers: {data.blockers.join(", ")}</p>
            ) : null}
            <p className="mt-3 text-sm text-zinc-300">{data.explanation}</p>
          </>
        ) : null}
      </QueryState>
    </Card>
  );
}
