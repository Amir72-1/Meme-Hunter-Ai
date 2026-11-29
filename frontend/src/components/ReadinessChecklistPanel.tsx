import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { displayValue, formatTime } from "../lib/format";
import { Badge, Card, QueryState, StatCard } from "./ui";

export type ChecklistItem = {
  id: string;
  group: string;
  result: "PASS" | "FAIL" | "UNKNOWN" | "NOT_APPLICABLE";
  explanation: string;
};

export type FeeComponent = {
  status?: string;
  lamports?: string | number | null;
  missing_inputs?: string[];
  observation_source?: string;
};

export type NetworkFeeEvidence = {
  base_fee?: FeeComponent;
  priority_fee?: FeeComponent;
  historical_versus_current?: string;
  missing_transaction_inputs?: string[];
  applicability?: { status?: string; reason?: string; current_applicability?: boolean };
  documented_fee_per_signature?: { status?: string; lamports?: number; is_measured_transaction_fee?: boolean };
};

export type ReadinessChecklist = {
  overall: string;
  trading_authorized: boolean;
  executable_quote: boolean;
  explanation: string;
  passed?: string[];
  failed?: string[];
  unknown?: string[];
  blockers?: string[];
  timestamps?: Record<string, string | number | null | undefined>;
  items?: ChecklistItem[];
  network_fee_evidence?: NetworkFeeEvidence;
};

function tone(overall: string): "amber" | "rose" | "sky" {
  if (overall === "BLOCKED") return "rose";
  if (overall === "RESEARCH_READY") return "sky";
  return "amber";
}

export function ReadinessChecklistPanel({ mint }: { mint: string }) {
  const query = useQuery({
    queryKey: ["paper-readiness-checklist", mint],
    queryFn: () => api.paperReadinessChecklist(mint) as Promise<ReadinessChecklist>,
    enabled: Boolean(mint),
    refetchOnWindowFocus: false,
    refetchInterval: false,
    staleTime: Infinity,
  });
  const data = query.data;

  return (
    <Card className="mt-4">
      <h2 className="mb-2 text-sm font-semibold">Paper-order readiness checklist</h2>
      <p className="mb-3 text-xs text-amber-200">
        Operator research checklist only. RESEARCH_READY is not authorization. No BUY/SELL.
        executable_quote=false.
      </p>
      <QueryState isLoading={query.isLoading} error={query.error}>
        {data ? (
          <>
            <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
              <Badge tone={tone(data.overall)}>{data.overall}</Badge>
              <span className="text-zinc-400">trading authorized {String(data.trading_authorized)}</span>
              <span className="text-zinc-400">executable {String(data.executable_quote)}</span>
            </div>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard label="Passed" value={String(data.passed?.length ?? 0)} hint={(data.passed || []).slice(0, 4).join(", ") || "none"} />
              <StatCard label="Failed" value={String(data.failed?.length ?? 0)} hint={(data.failed || []).slice(0, 4).join(", ") || "none"} />
              <StatCard label="Unknown" value={String(data.unknown?.length ?? 0)} hint={(data.unknown || []).slice(0, 4).join(", ") || "none"} />
              <StatCard label="Remaining blockers" value={String(data.blockers?.length ?? 0)} hint={(data.blockers || []).slice(0, 4).join(", ") || "none"} />
            </div>
            <p className="mt-3 text-xs text-zinc-500">
              Identity {formatTime(String(data.timestamps?.identity_verified_at ?? ""))} · Fee snapshot{" "}
              {displayValue(data.timestamps?.fee_slot_observed_at)} · Quote{" "}
              {formatTime(String(data.timestamps?.quote_market_observed_at ?? ""))}
            </p>
            {data.network_fee_evidence ? (
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <StatCard
                  label="Base network fee"
                  value={displayValue(data.network_fee_evidence.base_fee?.status)}
                  hint={`lamports ${displayValue(data.network_fee_evidence.base_fee?.lamports)} · ${displayValue(data.network_fee_evidence.base_fee?.observation_source)}`}
                />
                <StatCard
                  label="Priority fee"
                  value={displayValue(data.network_fee_evidence.priority_fee?.status)}
                  hint={`lamports ${displayValue(data.network_fee_evidence.priority_fee?.lamports)} · not treated as zero`}
                />
                <StatCard
                  label="Evidence provenance"
                  value={displayValue(data.network_fee_evidence.historical_versus_current)}
                  hint={`applicability ${displayValue(data.network_fee_evidence.applicability?.status)}`}
                />
                <StatCard
                  label="Missing transaction inputs"
                  value={String(data.network_fee_evidence.missing_transaction_inputs?.length ?? 0)}
                  hint={(data.network_fee_evidence.missing_transaction_inputs || []).join(", ") || "none disclosed"}
                />
              </div>
            ) : null}
            <p className="mt-3 text-sm text-zinc-300">{data.explanation}</p>
          </>
        ) : null}
      </QueryState>
    </Card>
  );
}
