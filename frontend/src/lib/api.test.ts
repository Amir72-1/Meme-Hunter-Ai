import { afterEach, describe, expect, it, vi } from "vitest";
import { api, apiMethods, getJson } from "./api";

describe("API client", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("exposes GET-only methods", () => {
    expect(Object.values(apiMethods).every((method) => method === "GET")).toBe(true);
    expect(Object.keys(api).length).toBeGreaterThan(10);
  });

  it("sends GET and never mutates", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      headers: { get: () => null },
      json: async () => ({ ok: true }),
    });
    vi.stubGlobal("fetch", fetchMock);
    await getJson("/health");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1]).toEqual({ method: "GET" });
  });

  it("retries GET after HTTP 429", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: false,
        status: 429,
        headers: { get: () => "0" },
        json: async () => ({ detail: "slow down" }),
      })
      .mockResolvedValueOnce({
        ok: true,
        headers: { get: () => null },
        json: async () => ({ ok: true }),
      });
    vi.stubGlobal("fetch", fetchMock);
    await getJson("/health");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls.every((call) => call[1]?.method === "GET")).toBe(true);
  });
});
