import type { MarketSnapshot } from "./types";

export const DEFAULT_GAP_MS = 2 * 60 * 60 * 1000;

export type ChartPoint = {
  t: number;
  label: string;
  price: number | null;
  liquidity: number | null;
  marketCap: number | null;
  gap: boolean;
};

export function buildChartSeries(
  items: MarketSnapshot[],
  gapMs = DEFAULT_GAP_MS,
): { points: ChartPoint[]; missingLiquidity: number; gaps: number } {
  const ordered = [...items].sort((a, b) => new Date(a.recorded_at).getTime() - new Date(b.recorded_at).getTime());
  const points: ChartPoint[] = [];
  let missingLiquidity = 0;
  let gaps = 0;
  let prevT: number | null = null;
  for (const item of ordered) {
    const t = new Date(item.recorded_at).getTime();
    if (Number.isNaN(t)) continue;
    if (prevT !== null && t - prevT > gapMs) {
      gaps += 1;
      points.push({
        t: prevT + 1,
        label: "collection gap",
        price: null,
        liquidity: null,
        marketCap: null,
        gap: true,
      });
    }
    if (item.liquidity_usd == null) missingLiquidity += 1;
    points.push({
      t,
      label: new Date(t).toISOString(),
      price: item.price_usd,
      liquidity: item.liquidity_usd,
      marketCap: item.market_cap ?? null,
      gap: false,
    });
    prevT = t;
  }
  return { points, missingLiquidity, gaps };
}
