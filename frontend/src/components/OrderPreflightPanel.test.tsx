import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { apiMethods } from "../lib/api";
import { OrderPreflightPanel } from "./OrderPreflightPanel";

function jsonOk(body: unknown) {
  return { ok: true, headers: { get: () => null }, json: async () => body };
}

describe("order preflight panel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders research-only preflight without buy/sell execution", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonOk({
          overall: "BLOCKED",
          direction: "BUY",
          hypothetical_order_size: "0.01",
          instruction_variant: null,
          instruction_variant_uncertainty: true,
          fee_completeness: "INCOMPLETE",
          human_authorization_status: "NOT_GRANTED",
          trading_authorized: false,
          executable_quote: false,
          order_created: false,
          banner: "RESEARCH ONLY — NO ORDER WILL BE CREATED",
          missing_evidence: ["network_fee_evidence"],
          risk_limit_blockers: [],
        }),
      ),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <OrderPreflightPanel mint="HsprHxBRgiVaQdRf3TnKNuZZtaX9JUSPgMFdAkk6pump" />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Manual paper-order preflight")).toBeInTheDocument();
    expect(await screen.findByText(/RESEARCH ONLY/i)).toBeInTheDocument();
    expect(await screen.findByText("NOT_GRANTED")).toBeInTheDocument();
    expect(screen.getByText("Hypothetical direction")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /buy/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /sell/i })).not.toBeInTheDocument();
    expect(apiMethods.paperOrderPreflight).toBe("GET");
  });
});
