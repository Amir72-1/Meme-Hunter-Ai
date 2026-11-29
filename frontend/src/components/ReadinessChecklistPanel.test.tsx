import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { apiMethods } from "../lib/api";
import { ReadinessChecklistPanel } from "./ReadinessChecklistPanel";

function jsonOk(body: unknown) {
  return { ok: true, headers: { get: () => null }, json: async () => body };
}

describe("readiness checklist panel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders blocked checklist without buy/sell", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonOk({
          overall: "BLOCKED",
          trading_authorized: false,
          executable_quote: false,
          explanation: "Checklist is BLOCKED by FAIL items. Trading is not authorized.",
          passed: ["manual_approval_absent"],
          failed: ["price_age_within_ttl", "expected_cost_not_understated"],
          unknown: ["network_fee_estimated"],
          blockers: ["price_age_within_ttl", "network_fee_estimated"],
          timestamps: { identity_verified_at: "2026-11-22T18:51:50+00:00", fee_slot_observed_at: "2026-11-22T18:51:50+00:00" },
          network_fee_evidence: {
            base_fee: { status: "UNKNOWN", lamports: "UNKNOWN", observation_source: "DOCUMENTED_ESTIMATE" },
            priority_fee: { status: "UNKNOWN", lamports: "UNKNOWN" },
            historical_versus_current: "UNKNOWN",
            missing_transaction_inputs: ["signature_count", "compute_unit_limit"],
            applicability: { status: "UNKNOWN", current_applicability: false },
          },
        }),
      ),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ReadinessChecklistPanel mint="HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump" />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Paper-order readiness checklist")).toBeInTheDocument();
    expect(await screen.findByText("BLOCKED")).toBeInTheDocument();
    expect(screen.getByText(/not authorization/i)).toBeInTheDocument();
    expect(await screen.findByText("Base network fee")).toBeInTheDocument();
    expect(screen.getByText("Priority fee")).toBeInTheDocument();
    expect(screen.getByText("Evidence provenance")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /buy/i })).not.toBeInTheDocument();
    expect(apiMethods.paperReadinessChecklist).toBe("GET");
  });
});
