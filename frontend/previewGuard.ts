/** Public-tunnel request gate. Localhost is unchanged. allowedHosts stays a hostname list. */

export const PUBLIC_TUNNEL_HOST = "card-enterprises-tear-specs.trycloudflare.com";

const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const QUERY_KEYS = new Set([
  "limit",
  "offset",
  "sort",
  "order",
  "q",
  "min_liquidity",
  "opportunity_status",
  "ranking_label",
  "stage",
  "source",
  "evidence_kind",
  "mint",
  "quote_in_wsol",
  "direction",
  "size",
  "status",
  "label",
]);
const EXACT_API = new Set([
  "/health",
  "/api/v1/status",
  "/api/v1/paper/status",
  "/api/v1/paper/portfolio",
  "/api/v1/paper/orders",
  "/api/v1/paper/pumpswap-historical-preview",
  "/api/v1/paper/auto-entry/status",
  "/api/v1/paper/auto-exit/status",
  "/api/v1/tokens",
  "/api/v1/tokens/intelligence",
  "/api/v1/security/summary",
  "/api/v1/security/high-risk",
  "/api/v1/security/status",
  "/api/v1/discovery/status",
  "/api/v1/scheduler/status",
  "/api/v1/readiness",
  "/api/v1/readiness/health",
  "/api/v1/readiness/coverage",
  "/api/v1/intelligence/status",
  "/api/v1/intelligence/news",
  "/api/v1/intelligence/narratives",
  "/api/v1/market-monitor/status",
  "/api/v1/opportunities",
  "/api/v1/research/coverage",
  "/api/v1/research/candidates",
  "/api/v1/research/status",
  "/api/v1/research/stage46",
  "/api/v1/research/stage49a4",
  "/api/v1/research/traders/status",
  "/api/v1/research/traders",
  "/api/v1/research/traders/patterns",
]);
const MINT_API = [
  /^\/api\/v1\/paper\/(?:identity|evidence|quotes|decision-summary|readiness-checklist|order-preflight)\/[1-9A-HJ-NP-Za-km-z]{32,44}$/,
  /^\/api\/v1\/tokens\/[1-9A-HJ-NP-Za-km-z]{32,44}(?:\/(?:research|history))?$/,
  /^\/api\/v1\/security\/tokens\/[1-9A-HJ-NP-Za-km-z]{32,44}(?:\/history)?$/,
  /^\/api\/v1\/opportunities\/[1-9A-HJ-NP-Za-km-z]{32,44}(?:\/history)?$/,
  /^\/api\/v1\/research\/traders\/[1-9A-HJ-NP-Za-km-z]{32,44}$/,
];
const SENSITIVE = /(\.env|\.db|\.sqlite|\.pem|\.key|private|secret|credential|\bseed\b)/i;

export type GuardDecision =
  | { action: "next" }
  | { action: "block"; status: number; detail: string };

export function hostnameOf(hostHeader: string | undefined): string {
  const raw = (hostHeader || "").trim().toLowerCase();
  if (raw.startsWith("[")) return raw;
  return raw.split(":")[0];
}

function apiAllowed(path: string, search: string): boolean {
  const params = new URLSearchParams(search);
  if ([...params.keys()].length > 16) return false;
  for (const [key, value] of params) {
    if (!QUERY_KEYS.has(key) || value.length > 80 || value.includes("\0")) return false;
  }
  if (EXACT_API.has(path)) return true;
  return MINT_API.some((pattern) => pattern.test(path));
}

export function guardPublicRequest(method: string | undefined, url: string | undefined, hostHeader: string | undefined): GuardDecision {
  if (hostnameOf(hostHeader) !== PUBLIC_TUNNEL_HOST) return { action: "next" };
  const verb = (method || "GET").toUpperCase();
  if (MUTATING.has(verb)) return { action: "block", status: 405, detail: "preview is read-only" };
  if (verb !== "GET" && verb !== "HEAD") return { action: "block", status: 405, detail: "preview is read-only" };
  const raw = url || "/";
  if (raw.includes("\\") || raw.includes("\0") || raw.includes("..")) {
    return { action: "block", status: 404, detail: "not available on the read-only preview" };
  }
  let parsed: URL;
  try {
    parsed = new URL(raw, "http://preview.local");
  } catch {
    return { action: "block", status: 404, detail: "not available on the read-only preview" };
  }
  const path = parsed.pathname;
  if (SENSITIVE.test(path) || path.includes("/@fs/") || path.startsWith("/@fs")) {
    return { action: "block", status: 404, detail: "not available on the read-only preview" };
  }
  if (path === "/api" || path.startsWith("/api/") || path === "/health") {
    if (!apiAllowed(path, parsed.search)) {
      return { action: "block", status: 404, detail: "not available on the read-only preview" };
    }
  }
  return { action: "next" };
}
