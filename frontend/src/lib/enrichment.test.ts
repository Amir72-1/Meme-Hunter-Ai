import { describe, expect, it } from "vitest";
import {
  evidenceExecutableDisplay,
  evidenceFreshnessLabel,
  identityView,
  opportunityView,
  securityView,
  snapshotFreshness,
} from "./enrichment";
import { UNKNOWN } from "./format";
import type { CombinedEvidenceRecord, PairIdentityInspect, TokenOpportunity, TokenSecurity } from "./types";

describe("opportunity classification", () => {
  it("does not treat unscored tokens as HIGH_OPPORTUNITY", () => {
    const missing = opportunityView(null);
    expect(missing.label).toBe("UNSCORED");
    expect(missing.confirmed).toBe(false);
    expect(missing.score).toBe(UNKNOWN);

    const insufficient = opportunityView({
      token_address: "x",
      symbol: "X",
      name: "X",
      liquidity_usd: null,
      safety_note: "",
      freshness: null,
      assessment: {
        status: "INSUFFICIENT_DATA",
        ranking_label: "HIGH_OPPORTUNITY",
        opportunity_score: 90,
        confidence: 0.1,
        data_completeness: 0.1,
        missing_components: ["snapshots"],
        warnings: [],
        explanation: "not enough data",
        narrative_match_count: null,
        security_coverage: null,
        assessed_at: "",
      },
    } as unknown as TokenOpportunity);
    expect(insufficient.label).toBe("INSUFFICIENT_DATA");
    expect(insufficient.confirmed).toBe(false);
    expect(insufficient.score).toBe(UNKNOWN);
  });

  it("confirms HIGH_OPPORTUNITY only when SCORED", () => {
    const scored = opportunityView({
      token_address: "x",
      assessment: {
        status: "SCORED",
        ranking_label: "HIGH_OPPORTUNITY",
        opportunity_score: 80,
        confidence: 0.8,
        data_completeness: 0.8,
        missing_components: [],
        warnings: [],
        explanation: "scored",
        narrative_match_count: 1,
        security_coverage: "ok",
        assessed_at: "",
      },
    } as unknown as TokenOpportunity);
    expect(scored.confirmed).toBe(true);
    expect(scored.label).toBe("HIGH_OPPORTUNITY");
  });
});

describe("security status", () => {
  it("does not present missing risk data as safe", () => {
    const view = securityView(null);
    expect(view.assessed).toBe(false);
    expect(view.safeImplication).toBe(false);
    expect(view.note.toLowerCase()).toContain("not safe");
  });

  it("keeps insufficient assessments from implying safety", () => {
    const view = securityView({
      token_address: "x",
      assessment: {
        status: "INSUFFICIENT_DATA",
        observed_risk: null,
        risk_score: null,
        risk_band: null,
        confidence: 0.2,
        completeness: 0.2,
        unknown_categories: ["lock"],
        explanation: "incomplete",
        warnings: [],
        scanned_at: "",
      },
      lock_status: null,
      control_findings: [],
      safety_note: "",
    } as unknown as TokenSecurity);
    expect(view.safeImplication).toBe(false);
    expect(view.note).toContain("INSUFFICIENT_DATA");
  });
});

describe("stale and missing evidence", () => {
  it("labels old snapshots as STALE", () => {
    const now = Date.parse("2026-11-21T18:00:00Z");
    expect(snapshotFreshness("2026-11-21T17:30:00Z", now).label).toBe("FRESH");
    expect(snapshotFreshness("2026-11-21T12:00:00Z", now).label).toBe("STALE");
    expect(snapshotFreshness(null, now).label).toBe("MISSING");
  });

  it("labels combined evidence freshness and forces executable false", () => {
    const stale: CombinedEvidenceRecord = {
      id: 1,
      mint_address: "x",
      pool_address: "p",
      evidence_source: "pump",
      stored_status: "ACCEPTED",
      reject_reason: null,
      currently_fresh: false,
      executable: true,
      price_source: "trade",
      price_usd: "1",
      price_observed_at: "2026-01-01T00:00:00Z",
      ingested_at: "2026-01-01T00:00:01Z",
      tx_signature: "sig",
      reserve_snapshot_slot: 10,
      price_current_status: "STALE",
      reserve_current_status: "STALE",
      notes: null,
    };
    expect(evidenceFreshnessLabel(stale)).toBe("CURRENTLY_STALE");
    expect(evidenceFreshnessLabel(null)).toBe("MISSING");
    expect(evidenceExecutableDisplay(stale)).toBe(false);
    expect(evidenceFreshnessLabel({ ...stale, currently_fresh: true })).toBe("CURRENTLY_FRESH");
  });
});

describe("identity inspect", () => {
  it("does not treat historical VERIFIED as a live guarantee", () => {
    const payload: PairIdentityInspect = {
      mint_address: "x",
      configured: true,
      status: "VERIFIED",
      tracked_pool_address: "pool",
      identity_gate_accepts: true,
      identity_gate_reason: null,
      executable: false,
      live_guarantee: false,
      latest: {
        pool_address: "pool",
        program_id: null,
        verified_base_mint: "x",
        verified_quote_mint: "sol",
        stored_status: "VERIFIED",
        reject_reason: null,
        matches_tracked_pool: true,
        superseded: false,
        context_slot: 1,
        verified_at: "2026-01-01T00:00:00Z",
        live_guarantee: false,
      },
      note: "",
    };
    const view = identityView(payload);
    expect(view.label).toBe("HISTORICAL_VERIFIED");
    expect(view.liveGuarantee).toBe(false);
  });
});
