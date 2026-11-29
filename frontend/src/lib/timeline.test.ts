import { describe, expect, it } from "vitest";
import { buildEvidenceTimeline } from "./timeline";

describe("evidence timeline", () => {
  it("orders stored events and never treats historical identity as a live guarantee", () => {
    const events = buildEvidenceTimeline({
      snapshots: [
        {
          id: 1,
          price_usd: 1,
          liquidity_usd: null,
          volume_24h: null,
          recorded_at: "2026-11-21T10:00:00Z",
          pair_address: null,
          dex_name: "dex",
        },
      ],
      securityHistory: [{ scanned_at: "2026-11-21T11:00:00Z", status: "INSUFFICIENT_DATA" }],
      opportunityHistory: [{ assessed_at: "2026-11-21T12:00:00Z", status: "SCORED", ranking_label: "WATCHLIST" }],
      identity: {
        mint_address: "x",
        configured: true,
        status: "VERIFIED",
        tracked_pool_address: "p",
        identity_gate_accepts: false,
        identity_gate_reason: null,
        executable: false,
        live_guarantee: false,
        latest: null,
        history: [
          {
            stored_status: "VERIFIED",
            reject_reason: null,
            verified_at: "2026-11-21T09:00:00Z",
            live_guarantee: false,
          },
        ],
        note: "",
      },
    });
    expect(events[0].kind).toBe("opportunity");
    const identity = events.find((event) => event.kind === "identity");
    expect(identity?.freshness).toContain("not a live guarantee");
    expect(identity?.status).toBe("VERIFIED");
  });
});
