import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { displayValue } from "../lib/format";
import { Badge, Card, QueryState, StatCard } from "./ui";

export type OrderPreflight = {
  overall?: string;
  direction?: string;
  hypothetical_order_size?: string;
  instruction_variant?: string | null;
  instruction_variant_uncertainty?: boolean;
  fee_completeness?: string;
  human_authorization_status?: string;
  trading_authorized?: boolean;
  executable_quote?: boolean;
  order_created?: boolean;
  banner?: string;
  missing_evidence?: string[];
  risk_limit_blockers?: string[];
  failed?: string[];
  unknown?: string[];
};

export function OrderPreflightPanel({ mint }: { mint: string }) {
  const query = useQuery({
    queryKey: ["paper-order-preflight", mint],
    queryFn: () => api.paperOrderPreflight(mint, { direction: "BUY", size: "0.01" }) as Promise<OrderPreflight>,
    enabled: Boolean(mint),
    refetchOnWindowFocus: false,
    refetchInterval: false,
    staleTime: Infinity,
  });
  const data = query.data;

  return (
    <Card className="mt-4">
      <h2 className="mb-2 text-sm font-semibold">Manual paper-order preflight</h2>
      <p className="mb-3 text-xs font-semibold text-amber-200">
        {data?.banner || "RESEARCH ONLY — NO ORDER WILL BE CREATED"}
      </p>
      <QueryState isLoading={query.isLoading} error={query.error}>
        {data ? (
          <>
            <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
              <Badge tone="rose">{data.human_authorization_status || "NOT_GRANTED"}</Badge>
              <span className="text-zinc-400">trading authorized {String(data.trading_authorized)}</span>
              <span className="text-zinc-400">order created {String(data.order_created)}</span>
            </div>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard label="Hypothetical direction" value={displayValue(data.direction)} hint="Display only. Not an execution control." />
              <StatCard label="Order size" value={displayValue(data.hypothetical_order_size)} />
              <StatCard
                label="Instruction variant"
                value={displayValue(data.instruction_variant)}
                hint={data.instruction_variant_uncertainty ? "uncertain — IDL listing is not eligibility" : "documented"}
              />
              <StatCard label="Fee completeness" value={displayValue(data.fee_completeness)} />
            </div>
            <p className="mt-3 text-xs text-zinc-500">
              Evidence {displayValue(data.overall)} · Risk blockers {(data.risk_limit_blockers || []).join(", ") || "none"} ·
              Missing {(data.missing_evidence || []).slice(0, 6).join(", ") || "none"}
            </p>
          </>
        ) : null}
      </QueryState>
    </Card>
  );
}
