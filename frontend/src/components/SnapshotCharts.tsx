import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { buildChartSeries } from "../lib/chartSeries";
import type { MarketSnapshot } from "../lib/types";

function axisTime(value: number) {
  return new Date(value).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function SnapshotCharts({ snapshots }: { snapshots: MarketSnapshot[] }) {
  const { points, missingLiquidity, gaps } = buildChartSeries(snapshots);
  if (points.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-white/10 bg-black/20 p-4">
        <p className="text-sm font-medium text-zinc-200">Chart unavailable</p>
        <p className="mt-1 text-sm text-zinc-400">
          No stored snapshots to chart. Candles, returns, and equity paths are not fabricated.
        </p>
      </div>
    );
  }
  if (points.length < 2) {
    return (
      <div className="rounded-lg border border-dashed border-white/10 bg-black/20 p-4">
        <p className="text-sm font-medium text-zinc-200">Insufficient series</p>
        <p className="mt-1 text-sm text-zinc-400">
          A single ingest-clock snapshot is not enough for a price path. Provider-timestamped history is required for
          strict historical charts.
        </p>
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <p className="text-xs text-zinc-500">
        Catalog series uses ingest/scan time, not a Dex provider observation clock. {gaps} collection gap
        {gaps === 1 ? "" : "s"} (line breaks; not treated as continuous market movement). {missingLiquidity} snapshot
        {missingLiquidity === 1 ? "" : "s"} missing liquidity (not plotted as zero).
      </p>
      {[
        { key: "price", color: "#34d399", name: "Price USD" },
        { key: "liquidity", color: "#60a5fa", name: "Liquidity USD" },
        { key: "marketCap", color: "#fbbf24", name: "Market cap USD" },
      ].map((series) => (
        <div key={series.key} className="h-48">
          <p className="mb-1 text-xs uppercase tracking-wide text-zinc-500">{series.name}</p>
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={points} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
              <CartesianGrid stroke="rgba(255,255,255,0.06)" />
              <XAxis dataKey="t" type="number" domain={["dataMin", "dataMax"]} tickFormatter={axisTime} stroke="#71717a" tick={{ fontSize: 10 }} />
              <YAxis stroke="#71717a" tick={{ fontSize: 10 }} width={64} />
              <Tooltip
                contentStyle={{ background: "#121826", border: "1px solid rgba(255,255,255,0.1)" }}
                labelFormatter={(value) => axisTime(Number(value))}
              />
              <Line
                type="monotone"
                dataKey={series.key}
                name={series.name}
                stroke={series.color}
                dot={false}
                connectNulls={false}
                strokeWidth={2}
              />
            </LineChart>
          </ResponsiveContainer>
        </div>
      ))}
    </div>
  );
}

export default SnapshotCharts;
