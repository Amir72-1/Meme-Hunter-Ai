import { describe, expect, it } from "vitest";
import { buildChartSeries, DEFAULT_GAP_MS } from "./chartSeries";

describe("historical chart gaps", () => {
  it("does not plot missing liquidity as zero and breaks long collection gaps", () => {
    const { points, missingLiquidity, gaps } = buildChartSeries(
      [
        {
          id: 1,
          price_usd: 1,
          liquidity_usd: 100,
          volume_24h: 1,
          recorded_at: "2026-11-21T10:00:00Z",
          pair_address: "p",
          dex_name: "x",
        },
        {
          id: 2,
          price_usd: 2,
          liquidity_usd: null,
          volume_24h: 1,
          recorded_at: "2026-11-21T10:05:00Z",
          pair_address: "p",
          dex_name: "x",
        },
        {
          id: 3,
          price_usd: 3,
          liquidity_usd: 90,
          volume_24h: 1,
          recorded_at: "2026-11-21T16:00:00Z",
          pair_address: "p",
          dex_name: "x",
        },
      ],
      DEFAULT_GAP_MS,
    );
    expect(missingLiquidity).toBe(1);
    expect(gaps).toBe(1);
    expect(points.some((point) => point.gap)).toBe(true);
    expect(points.find((point) => point.liquidity === 0)).toBeUndefined();
    expect(points.filter((point) => !point.gap).map((point) => point.liquidity)).toEqual([100, null, 90]);
  });
});
