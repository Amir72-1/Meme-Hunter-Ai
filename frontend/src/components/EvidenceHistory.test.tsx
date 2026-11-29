import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EvidenceHistory } from "./EvidenceHistory";
import type { CombinedEvidenceRecord } from "../lib/types";

describe("EvidenceHistory", () => {
  it("shows MISSING when there is no evidence", () => {
    render(<EvidenceHistory rows={[]} />);
    expect(screen.getByText(/MISSING/)).toBeInTheDocument();
  });

  it("renders stale history with executable false even if the payload claims true", () => {
    const row: CombinedEvidenceRecord = {
      id: 9,
      mint_address: "mint",
      pool_address: "pooladdr",
      evidence_source: "pumpswap_trade",
      stored_status: "ACCEPTED",
      reject_reason: null,
      currently_fresh: false,
      executable: true,
      price_source: "trade",
      price_usd: "0.01",
      price_observed_at: "2026-01-01T00:00:00Z",
      ingested_at: "2026-01-01T00:00:02Z",
      tx_signature: "signaturevalue",
      reserve_snapshot_slot: 42,
      price_current_status: "STALE",
      reserve_current_status: "STALE",
      notes: null,
    };
    render(<EvidenceHistory rows={[row]} />);
    expect(screen.getByText("CURRENTLY_STALE")).toBeInTheDocument();
    expect(screen.getByText("false")).toBeInTheDocument();
    expect(screen.queryByText("true")).not.toBeInTheDocument();
    expect(screen.getByText("pumpswap_trade")).toBeInTheDocument();
  });
});
