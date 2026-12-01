const configuredBase = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");

export function apiBaseUrl(): string {
  return configuredBase;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function queryString(params?: Record<string, string | number | boolean | undefined>): string {
  if (!params) return "";
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function getJson<T>(
  path: string,
  params?: Record<string, string | number | boolean | undefined>,
): Promise<T> {
  const url = `${configuredBase}${path}${queryString(params)}`;
  let lastError: Error | null = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const response = await fetch(url, { method: "GET" });
    if (response.status === 429 && attempt < 2) {
      const retryAfter = Number(response.headers.get("Retry-After"));
      await delay(Number.isFinite(retryAfter) && retryAfter > 0 ? retryAfter * 1000 : 400 * (attempt + 1));
      continue;
    }
    if (!response.ok) {
      let detail = response.statusText;
      try {
        const body = (await response.json()) as { detail?: string };
        if (body.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      } catch {
        /* keep status text */
      }
      lastError = new ApiError(response.status, detail || `Request failed (${response.status})`);
      throw lastError;
    }
    return (await response.json()) as T;
  }
  throw lastError ?? new ApiError(429, "Rate limited");
}

export async function getJsonOrNull<T>(
  path: string,
  params?: Record<string, string | number | boolean | undefined>,
): Promise<T | null> {
  try {
    return await getJson<T>(path, params);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 400)) return null;
    throw error;
  }
}

export const api = {
  health: () => getJson<{ status: string; paper_auto_trading: boolean; paper_trading_enabled: boolean }>("/health"),
  systemStatus: () => getJson("/api/v1/status"),
  paperStatus: () => getJson("/api/v1/paper/status"),
  paperPortfolio: () => getJson("/api/v1/paper/portfolio"),
  paperOrders: () => getJson<{ items: unknown[] }>("/api/v1/paper/orders"),
  paperIdentity: (mint: string) => getJson(`/api/v1/paper/identity/${mint}`),
  paperEvidence: (mint: string) => getJson(`/api/v1/paper/evidence/${mint}`),
  paperQuote: (mint: string) => getJson(`/api/v1/paper/quotes/${mint}`),
  pumpswapHistoricalPreview: (mint: string, quote_in_wsol = "0.01") =>
    getJson("/api/v1/paper/pumpswap-historical-preview", { mint, quote_in_wsol }),
  paperDecisionSummary: (mint: string) => getJson(`/api/v1/paper/decision-summary/${mint}`),
  paperReadinessChecklist: (mint: string) => getJson(`/api/v1/paper/readiness-checklist/${mint}`),
  paperOrderPreflight: (mint: string, params?: Record<string, string | number | boolean | undefined>) =>
    getJson(`/api/v1/paper/order-preflight/${mint}`, params),
  tokens: (params?: Record<string, string | number | boolean | undefined>) =>
    getJson("/api/v1/tokens", params),
  tokenIntelligence: (params?: Record<string, string | number | boolean | undefined>) =>
    getJson("/api/v1/tokens/intelligence", params),
  token: (mint: string) => getJson(`/api/v1/tokens/${mint}`),
  tokenResearch: (mint: string) => getJson(`/api/v1/tokens/${mint}/research`),
  tokenHistory: (mint: string) => getJson(`/api/v1/tokens/${mint}/history`),
  securityHistory: (mint: string) => getJson(`/api/v1/security/tokens/${mint}/history`),
  opportunityHistory: (mint: string) => getJson(`/api/v1/opportunities/${mint}/history`),
  opportunities: (params?: Record<string, string | number | undefined>) =>
    getJson("/api/v1/opportunities", params),
  opportunity: (mint: string) => getJson(`/api/v1/opportunities/${mint}`),
  securitySummary: () => getJson("/api/v1/security/summary"),
  securityHighRisk: () => getJson("/api/v1/security/high-risk"),
  securityToken: (mint: string) => getJson(`/api/v1/security/tokens/${mint}`),
  securityStatus: () => getJson("/api/v1/security/status"),
  discoveryStatus: () => getJson("/api/v1/discovery/status"),
  schedulerStatus: () => getJson("/api/v1/scheduler/status"),
  readiness: (params?: Record<string, string | number | boolean | undefined>) =>
    getJson("/api/v1/readiness", params),
  collectionHealth: () => getJson("/api/v1/readiness/health"),
  catalogCoverage: () => getJson("/api/v1/readiness/coverage"),
  intelligenceStatus: () => getJson("/api/v1/intelligence/status"),
  news: () => getJson("/api/v1/intelligence/news"),
  narratives: () => getJson("/api/v1/intelligence/narratives"),
  autoEntryStatus: () => getJson("/api/v1/paper/auto-entry/status"),
  autoExitStatus: () => getJson("/api/v1/paper/auto-exit/status"),
  marketMonitorStatus: () => getJson("/api/v1/market-monitor/status"),
  researchCoverage: () => getJson("/api/v1/research/coverage"),
  researchCandidates: (params?: Record<string, string | number | boolean | undefined>) =>
    getJson("/api/v1/research/candidates", params),
  researchStatus: () => getJson("/api/v1/research/status"),
  researchStage46: () => getJson("/api/v1/research/stage46"),
  researchStage47: () => getJson("/api/v1/research/stage47"),
  researchStage48: () => getJson("/api/v1/research/stage48"),
  researchStage49: () => getJson("/api/v1/research/stage49"),
  researchStage49a4: () => getJson("/api/v1/research/stage49a4"),
  researchDashboard: () => getJson("/api/v1/research/dashboard"),
  researchTradersStatus: () => getJson("/api/v1/research/traders/status"),
  researchTraders: () => getJson("/api/v1/research/traders"),
  researchTraderPatterns: () => getJson("/api/v1/research/traders/patterns"),
  researchTrader: (wallet: string) => getJson(`/api/v1/research/traders/${wallet}`),
};

export const apiMethods: Record<string, "GET"> = Object.fromEntries(
  Object.keys(api).map((key) => [key, "GET" as const]),
);
