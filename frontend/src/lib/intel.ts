import type { QueryClient } from "@tanstack/react-query";
import { ApiError, getJsonOrNull } from "./api";
import { VISIBLE_ROW_CONCURRENCY, mapLimit } from "./mapLimit";
import type { PairIdentityInspect, PaperQuote, TokenOpportunity, TokenSecurity } from "./types";

export type TokenIntel = {
  security: TokenSecurity | null;
  opportunity: TokenOpportunity | null;
  identity: PairIdentityInspect | null;
  quote: PaperQuote | null;
};

const INTEL_STALE_MS = 60_000;

type IntelKind = "security" | "opportunity" | "identity" | "quote";

const paths: Record<IntelKind, (mint: string) => string> = {
  security: (mint) => `/api/v1/security/tokens/${mint}`,
  opportunity: (mint) => `/api/v1/opportunities/${mint}`,
  identity: (mint) => `/api/v1/paper/identity/${mint}`,
  quote: (mint) => `/api/v1/paper/quotes/${mint}`,
};

export async function loadVisibleIntel(
  mints: string[],
  queryClient: QueryClient,
  kinds: IntelKind[] = ["security", "opportunity", "identity"],
): Promise<Record<string, TokenIntel>> {
  const unique = [...new Set(mints.filter(Boolean))];
  const jobs = unique.flatMap((mint) => kinds.map((kind) => ({ mint, kind })));
  const collected: Record<string, TokenIntel> = {};
  for (const mint of unique) {
    collected[mint] = { security: null, opportunity: null, identity: null, quote: null };
  }

  await mapLimit(jobs, VISIBLE_ROW_CONCURRENCY, async ({ mint, kind }) => {
    const data = await queryClient.fetchQuery({
      queryKey: [kind, mint],
      staleTime: INTEL_STALE_MS,
      retry: false,
      queryFn: () => getJsonOrNull(paths[kind](mint)),
    });
    if (kind === "security") collected[mint].security = data as TokenSecurity | null;
    if (kind === "opportunity") collected[mint].opportunity = data as TokenOpportunity | null;
    if (kind === "identity") collected[mint].identity = data as PairIdentityInspect | null;
    if (kind === "quote") collected[mint].quote = data as PaperQuote | null;
  });

  return collected;
}

export function isRateLimit(error: unknown): boolean {
  return error instanceof ApiError && error.status === 429;
}
