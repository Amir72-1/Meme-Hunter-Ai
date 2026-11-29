import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { GATO_MINT } from "../lib/format";
import { Badge, Card, QueryState, StatCard } from "./ui";

export type HistoricalPreview = {
  status: string;
  reject_reason?: string | null;
  executable_quote: boolean;
  source?: string;
  sdk_version?: string;
  slot?: number;
  block_time?: number;
  slot_observed_at?: string | null;
  snapshot_age_seconds?: number | null;
  freshness_class?: string;
  freshness_warning?: string;
  fee_config_revision?: string;
  quote_in_wsol?: string;
  estimated_base_out_ui?: string;
  estimated_round_trip_quote_ui?: string;
  estimated_round_trip_loss?: string;
  applicable_fee_tier?: {
    index: number;
    lp_fee_bps: number;
    protocol_fee_bps: number;
    creator_fee_bps: number;
  };
  break_even?: {
    minimum_gross_return_to_cover_modeled_round_trip?: string | null;
  };
  unknown_costs?: {
    network_fee: string;
    priority_fee: string;
  };
};

const SIZES = ["0.01", "0.05", "0.10", "0.25"];

function pct(value: string | null | undefined): string {
  if (value == null || value === "") return "UNKNOWN";
  const n = Number(value);
  if (!Number.isFinite(n)) return "UNKNOWN";
  return `${(n * 100).toFixed(4)}%`;
}

export function HistoricalSimulationPanel({ mint }: { mint: string }) {
  const [size, setSize] = useState("0.01");
  const enabled = mint === GATO_MINT;
  const preview = useQuery({
    queryKey: ["pumpswap-historical-preview", mint, size],
    queryFn: () => api.pumpswapHistoricalPreview(mint, size) as Promise<HistoricalPreview>,
    enabled,
    refetchOnWindowFocus: false,
    refetchInterval: false,
    staleTime: Infinity,
  });
  if (!enabled) return null;
  const data = preview.data;
  const tier = data?.applicable_fee_tier;

  return (
    <Card className="mt-4">
      <h2 className="mb-2 text-sm font-semibold">Historical PumpSwap fee preview</h2>
      <p className="mb-3 text-xs text-amber-200">
        Stage 23 historical RPC evidence only. HISTORICAL_ESTIMATE. Not a current market quote.
        executable_quote=false. No BUY/SELL.
      </p>
      <label className="mb-3 block text-xs text-zinc-400">
        Hypothetical WSOL input
        <select
          className="ml-2 rounded border border-white/10 bg-ink-800 px-2 py-1 font-mono text-zinc-100"
          value={size}
          onChange={(event) => setSize(event.target.value)}
        >
          {SIZES.map((item) => (
            <option key={item} value={item}>
              {item}
            </option>
          ))}
        </select>
      </label>
      <QueryState isLoading={preview.isLoading} error={preview.error}>
        {data?.status !== "HISTORICAL_ESTIMATE" ? (
          <p className="text-sm text-amber-200">
            {data?.status || "BLOCKED"} {data?.reject_reason ? `— ${data.reject_reason}` : ""}
          </p>
        ) : (
          <>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard
                label="Fee tier"
                value={
                  tier
                    ? `${tier.lp_fee_bps}/${tier.protocol_fee_bps}/${tier.creator_fee_bps} bps`
                    : "UNKNOWN"
                }
                hint={tier ? `index ${tier.index}` : undefined}
              />
              <StatCard label="Estimated GATO out" value={data.estimated_base_out_ui ?? "UNKNOWN"} />
              <StatCard
                label="Estimated round-trip cost"
                value={pct(data.estimated_round_trip_loss ?? null)}
                hint={`back ${data.estimated_round_trip_quote_ui ?? "UNKNOWN"} WSOL`}
              />
              <StatCard
                label="Snapshot"
                value={data.slot_observed_at ?? String(data.block_time ?? "UNKNOWN")}
                hint={`slot ${data.slot ?? "UNKNOWN"} · ${data.freshness_class ?? ""}`}
              />
            </div>
            <p className="mt-3 text-xs text-zinc-500">
              Break-even vs modeled pool fees + AMM impact:{" "}
              {pct(data.break_even?.minimum_gross_return_to_cover_modeled_round_trip ?? null)}. Network
              fee {data.unknown_costs?.network_fee ?? "UNKNOWN"}, priority fee{" "}
              {data.unknown_costs?.priority_fee ?? "UNKNOWN"}, future slippage UNKNOWN. Modeled
              profitability is not guaranteed.
            </p>
            <p className="mt-2 text-xs text-zinc-500">
              {data.freshness_warning} SDK {data.sdk_version} · {data.fee_config_revision} ·{" "}
              <Badge tone="amber">{data.status}</Badge> executable={String(data.executable_quote)}
            </p>
          </>
        )}
      </QueryState>
    </Card>
  );
}
