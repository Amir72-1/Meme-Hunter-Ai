import { describe, expect, it } from "vitest";
import { PUBLIC_TUNNEL_HOST, guardPublicRequest } from "../previewGuard";

const HOST = PUBLIC_TUNNEL_HOST;

describe("public tunnel guard", () => {
  it("leaves localhost alone and blocks other public hosts only via vite allowedHosts", () => {
    expect(guardPublicRequest("POST", "/api/v1/security/scan", "localhost:5173").action).toBe("next");
    expect(guardPublicRequest("GET", "/health", "evil.trycloudflare.com").action).toBe("next");
  });

  it("blocks mutations, scans, and sensitive files on the exact tunnel host", () => {
    expect(guardPublicRequest("POST", "/api/v1/discovery/scan", HOST).status).toBe(405);
    expect(guardPublicRequest("PUT", "/api/v1/tokens", HOST).status).toBe(405);
    expect(guardPublicRequest("PATCH", "/health", HOST).status).toBe(405);
    expect(guardPublicRequest("DELETE", "/api/v1/paper/orders", HOST).status).toBe(405);
    expect(guardPublicRequest("GET", "/api/v1/security/scan", HOST).status).toBe(404);
    expect(guardPublicRequest("GET", "/.env", HOST).status).toBe(404);
    expect(guardPublicRequest("GET", "/@fs/C:/secret/.env", HOST).status).toBe(404);
    expect(guardPublicRequest("GET", "/meme_hunter.db", HOST).status).toBe(404);
  });

  it("allows the dashboard and approved read-only API paths", () => {
    expect(guardPublicRequest("GET", "/opportunities", HOST).action).toBe("next");
    expect(guardPublicRequest("GET", "/health", HOST).action).toBe("next");
    expect(
      guardPublicRequest("GET", "/api/v1/tokens/intelligence?limit=20&offset=0&sort=snapshot_at&order=desc", HOST).action,
    ).toBe("next");
    expect(guardPublicRequest("GET", "/api/v1/research/coverage", HOST).action).toBe("next");
    expect(guardPublicRequest("GET", "/api/v1/tokens/intelligence?cmd=1", HOST).status).toBe(404);
  });
});
