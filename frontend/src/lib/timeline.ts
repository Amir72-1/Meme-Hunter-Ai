import { evidenceFreshnessLabel } from "./enrichment";
import type { CombinedEvidenceInspect, MarketSnapshot, PairIdentityInspect } from "./types";

export type TimelineEvent = {
  at: number;
  kind: string;
  source: string;
  status: string;
  reject: string | null;
  freshness: string;
};

function stamp(value: string | null | undefined): number | null {
  if (!value) return null;
  const t = new Date(value).getTime();
  return Number.isNaN(t) ? null : t;
}

export function buildEvidenceTimeline(input: {
  snapshots?: MarketSnapshot[];
  securityHistory?: { scanned_at?: string; status?: string }[];
  opportunityHistory?: { assessed_at?: string; status?: string; ranking_label?: string }[];
  evidence?: CombinedEvidenceInspect | null;
  identity?: PairIdentityInspect | null;
}): TimelineEvent[] {
  const events: TimelineEvent[] = [];
  for (const snap of input.snapshots ?? []) {
    const at = stamp(snap.recorded_at);
    if (at == null) continue;
    events.push({
      at,
      kind: "market",
      source: snap.dex_name || "dexscreener_snapshot",
      status: snap.price_usd == null ? "MISSING_PRICE" : "OBSERVED",
      reject: null,
      freshness: "historical observation",
    });
  }
  for (const row of input.securityHistory ?? []) {
    const at = stamp(row.scanned_at);
    if (at == null) continue;
    events.push({
      at,
      kind: "security",
      source: "stored_risk_assessment",
      status: row.status || "UNKNOWN",
      reject: null,
      freshness: "historical assessment",
    });
  }
  for (const row of input.opportunityHistory ?? []) {
    const at = stamp(row.assessed_at);
    if (at == null) continue;
    events.push({
      at,
      kind: "opportunity",
      source: "stored_opportunity_assessment",
      status: `${row.status || "UNKNOWN"}/${row.ranking_label || "UNKNOWN"}`,
      reject: null,
      freshness: "historical evaluation",
    });
  }
  for (const row of input.evidence?.history ?? []) {
    const at = stamp(row.price_observed_at) ?? stamp(row.ingested_at);
    if (at == null) continue;
    events.push({
      at,
      kind: "combined_evidence",
      source: row.evidence_source,
      status: row.stored_status,
      reject: row.reject_reason,
      freshness: evidenceFreshnessLabel(row),
    });
  }
  for (const row of input.identity?.history ?? []) {
    const at = stamp(row.verified_at);
    if (at == null) continue;
    events.push({
      at,
      kind: "identity",
      source: "pair_identity_certificate",
      status: row.stored_status,
      reject: row.reject_reason,
      freshness: row.live_guarantee ? "CURRENTLY_FRESH" : "HISTORICAL_VERIFIED (not a live guarantee)",
    });
  }
  if (input.identity && !input.identity.configured) {
    events.push({
      at: Date.now(),
      kind: "identity",
      source: "pair_identity_inspect",
      status: "IDENTITY_NOT_CONFIGURED",
      reject: null,
      freshness: "not configured",
    });
  }
  return events.sort((a, b) => b.at - a.at);
}
