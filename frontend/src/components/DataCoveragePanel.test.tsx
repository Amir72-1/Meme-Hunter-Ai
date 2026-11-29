import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DataCoveragePanel, type CatalogCoverage } from "./DataCoveragePanel";

const coverage: CatalogCoverage = {
  tokens_total: 10,
  security: {
    assessed: 4,
    unassessed: 6,
    insufficient_or_low_confidence: 2,
    observed_lower_band: 1,
    scored_other_bands: 1,
    enough_stored_evidence_for_valid_assessment: 1,
    missing_holder_concentration: 9,
    missing_authority_information: 8,
    missing_developer_activity: 8,
    missing_liquidity_information: 4,
    note: "unassessed is not low-risk",
  },
  opportunity: {
    evaluated: 3,
    unassessed: 7,
    insufficient_or_unscored: 1,
    scored: 2,
    high_opportunity_scored: 0,
    note: "not confirmed",
  },
  market: {
    latest_snapshot_fresh: 2,
    latest_snapshot_stale: 5,
    latest_snapshot_missing: 3,
    latest_missing_liquidity: 4,
    latest_missing_liquidity_pct: 0.5,
    note: "missing liquidity is not zero",
  },
  note: "Stored catalog coverage only.",
};

describe("DataCoveragePanel", () => {
  it("distinguishes unassessed from observed lower-band", () => {
    render(<DataCoveragePanel data={coverage} isLoading={false} error={null} />);
    expect(screen.getByText("Market observation coverage")).toBeInTheDocument();
    expect(screen.getByText(/Unassessed tokens: 6/)).toBeInTheDocument();
    expect(screen.getByText(/Observed lower-band scores: 1/)).toBeInTheDocument();
    expect(screen.getByText(/not interchangeable/i)).toBeInTheDocument();
    expect(screen.getByText("50%")).toBeInTheDocument();
    expect(screen.getByText("Stale latest snapshots")).toBeInTheDocument();
  });
});
