import { render, screen } from "@testing-library/react";
import { readFileSync } from "fs";
import { dirname, join } from "path";
import { fileURLToPath } from "url";
import { expect, test } from "vitest";
import { RESEARCH_COVERAGE_DESIGN_ONLY, ResearchCoveragePanel } from "./ResearchCoveragePanel";

const root = dirname(fileURLToPath(import.meta.url));

test("isolated panel stays design-only provenance and is not mixed into App routes file", () => {
  expect(RESEARCH_COVERAGE_DESIGN_ONLY).toBe(true);
  const app = readFileSync(join(root, "../App.tsx"), "utf8");
  expect(app).not.toContain("ResearchCoveragePanel");
  expect(app).not.toContain("./design/");
  const page = readFileSync(join(root, "../pages/OpportunitiesPage.tsx"), "utf8");
  expect(page).toContain("ResearchCoveragePanel");
  expect(page).toContain("MOCK");
  expect(page).not.toContain("post(");
  render(
    <ResearchCoveragePanel
      tokensRequested={10}
      tokensObserved={4}
      tokensAbsent={6}
      knownLiquidity={0}
      providerTimestamps={0}
      requestBudgetUsage="1/1"
      researchCandidates={0}
      evidenceKind="genuine"
    />,
  );
  expect(screen.getByText(/design-only provenance/i)).toBeTruthy();
  expect(screen.getByText(/not live market data/i)).toBeTruthy();
  expect(screen.getByText("Tokens requested")).toBeTruthy();
  expect(screen.getByText("Tokens absent")).toBeTruthy();
  expect(screen.getByText("Known liquidity")).toBeTruthy();
  expect(screen.getByText("Stage 43 authorization")).toBeTruthy();
});
