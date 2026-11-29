import { displayValue, identityStatusLabel, UNKNOWN } from "./format";
import type { CombinedEvidenceRecord, PairIdentityInspect, TokenOpportunity, TokenSecurity } from "./types";

export type OpportunityView = {
  label: string;
  score: string;
  confirmed: boolean;
  stale: boolean;
  reason: string;
};

export type SecurityView = {
  band: string;
  score: string;
  confidence: string;
  assessed: boolean;
  safeImplication: false;
  note: string;
};

export type IdentityView = {
  label: string;
  liveGuarantee: false;
  matchesTracked: boolean | null;
  note: string;
};

export type SnapshotFreshness = {
  label: "FRESH" | "STALE" | "MISSING";
  ageMinutes: number | null;
};

const SNAPSHOT_STALE_MINUTES = 60;

export function opportunityView(item: TokenOpportunity | null | undefined): OpportunityView {
  const assessment = item?.assessment;
  if (!assessment) {
    return {
      label: "UNSCORED",
      score: UNKNOWN,
      confirmed: false,
      stale: false,
      reason: "No stored assessment. This is not a confirmed trading opportunity.",
    };
  }
  const stale = Boolean(item?.freshness?.is_stale);
  if (assessment.status !== "SCORED") {
    return {
      label: assessment.status,
      score: UNKNOWN,
      confirmed: false,
      stale,
      reason: `Rejection / low-confidence: ${assessment.status}. Not HIGH_OPPORTUNITY.`,
    };
  }
  return {
    label: assessment.ranking_label,
    score: displayValue(assessment.opportunity_score),
    confirmed: assessment.ranking_label === "HIGH_OPPORTUNITY",
    stale,
    reason: assessment.explanation,
  };
}

export function securityView(item: TokenSecurity | null | undefined): SecurityView {
  const assessment = item?.assessment;
  if (!assessment) {
    return {
      band: UNKNOWN,
      score: UNKNOWN,
      confidence: UNKNOWN,
      assessed: false,
      safeImplication: false,
      note: "Unassessed. Missing risk data is not safe.",
    };
  }
  return {
    band: displayValue(assessment.risk_band ?? assessment.status),
    score: displayValue(assessment.risk_score ?? assessment.observed_risk),
    confidence: displayValue(assessment.confidence),
    assessed: true,
    safeImplication: false,
    note:
      assessment.status === "INSUFFICIENT_DATA" || assessment.status === "LOW_CONFIDENCE"
        ? `${assessment.status} is not a safety certification.`
        : assessment.explanation,
  };
}

export function identityView(payload: PairIdentityInspect | null | undefined): IdentityView {
  if (!payload) {
    return {
      label: "MISSING",
      liveGuarantee: false,
      matchesTracked: null,
      note: "No identity inspect payload. Verification did not succeed.",
    };
  }
  if (!payload.configured) {
    return {
      label: "IDENTITY_NOT_CONFIGURED",
      liveGuarantee: false,
      matchesTracked: null,
      note: "Identity table is not configured. Not treated as verified.",
    };
  }
  const stored = payload.latest?.stored_status;
  if (!payload.latest || !stored) {
    return {
      label: "MISSING",
      liveGuarantee: false,
      matchesTracked: payload.latest?.matches_tracked_pool ?? null,
      note: identityStatusLabel(payload),
    };
  }
  if (stored === "VERIFIED") {
    return {
      label: "HISTORICAL_VERIFIED",
      liveGuarantee: false,
      matchesTracked: payload.latest.matches_tracked_pool,
      note: "Historical VERIFIED is not a live guarantee. Inspect live_guarantee is always false.",
    };
  }
  return {
    label: "UNVERIFIED",
    liveGuarantee: false,
    matchesTracked: payload.latest.matches_tracked_pool,
    note: payload.latest.reject_reason || payload.identity_gate_reason || stored,
  };
}

export function snapshotFreshness(recordedAt: string | null | undefined, nowMs = Date.now()): SnapshotFreshness {
  if (!recordedAt) return { label: "MISSING", ageMinutes: null };
  const stamp = new Date(recordedAt).getTime();
  if (Number.isNaN(stamp)) return { label: "MISSING", ageMinutes: null };
  const ageMinutes = (nowMs - stamp) / 60_000;
  if (ageMinutes > SNAPSHOT_STALE_MINUTES) return { label: "STALE", ageMinutes };
  return { label: "FRESH", ageMinutes };
}

export function evidenceFreshnessLabel(row: CombinedEvidenceRecord | null | undefined): string {
  if (!row) return "MISSING";
  if (row.currently_fresh) return "CURRENTLY_FRESH";
  if (row.price_current_status === "MISSING" && row.reserve_current_status === "MISSING") return "MISSING";
  return "CURRENTLY_STALE";
}

/** Historical combined evidence is never executable in this dashboard. */
export function evidenceExecutableDisplay(_row: CombinedEvidenceRecord | null | undefined): false {
  return false;
}
