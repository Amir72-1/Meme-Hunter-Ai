import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vitest/config";
import react from "@vitejs/plugin-react";
import { PUBLIC_TUNNEL_HOST, guardPublicRequest } from "./previewGuard";

const frontendRoot = path.dirname(fileURLToPath(import.meta.url));

function guardMiddleware(req: { method?: string; url?: string; headers?: { host?: string | string[] } }, res: { statusCode: number; setHeader: (name: string, value: string) => void; end: (body: string) => void }, next: () => void) {
  const host = req.headers?.host;
  const decision = guardPublicRequest(req.method, req.url, Array.isArray(host) ? host[0] : host);
  if (decision.action === "next") {
    next();
    return;
  }
  res.statusCode = decision.status;
  res.setHeader("Content-Type", "application/json");
  res.setHeader("X-MHA-Mode", "PAPER_ONLY");
  res.setHeader("X-MHA-Preview", "read-only");
  res.end(JSON.stringify({ detail: decision.detail }));
}

function readonlyTunnelGuard(): Plugin {
  return {
    name: "mha-readonly-tunnel-guard",
    configureServer(server) {
      server.middlewares.use(guardMiddleware);
    },
    configurePreviewServer(server) {
      server.middlewares.use(guardMiddleware);
    },
  };
}

const localApiProxy = {
  "/api": {
    target: "http://127.0.0.1:8000",
    configure: (proxy: { on: (event: string, handler: (...args: never[]) => void) => void }) => {
      proxy.on("proxyRes", ((proxyRes: { headers: Record<string, string> }) => {
        proxyRes.headers["x-mha-mode"] = "PAPER_ONLY";
        proxyRes.headers["x-mha-preview"] = "read-only";
      }) as never);
      proxy.on("error", ((_err: unknown, _req: unknown, res: { headersSent?: boolean; writeHead?: (code: number, headers: Record<string, string>) => void; end: (body: string) => void }) => {
        if (res.writeHead && !res.headersSent) {
          res.writeHead(503, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ detail: "Backend API is not running on 127.0.0.1:8000" }));
        }
      }) as never);
    },
  },
  "/health": {
    target: "http://127.0.0.1:8000",
    configure: (proxy: { on: (event: string, handler: (...args: never[]) => void) => void }) => {
      proxy.on("proxyRes", ((proxyRes: { headers: Record<string, string> }) => {
        proxyRes.headers["x-mha-mode"] = "PAPER_ONLY";
        proxyRes.headers["x-mha-preview"] = "read-only";
      }) as never);
      proxy.on("error", ((_err: unknown, _req: unknown, res: { headersSent?: boolean; writeHead?: (code: number, headers: Record<string, string>) => void; end: (body: string) => void }) => {
        if (res.writeHead && !res.headersSent) {
          res.writeHead(503, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ detail: "Backend API is not running on 127.0.0.1:8000" }));
        }
      }) as never);
    },
  },
};

export default defineConfig({
  plugins: [readonlyTunnelGuard(), react()],
  server: {
    port: 5173,
    allowedHosts: [PUBLIC_TUNNEL_HOST],
    fs: {
      strict: true,
      allow: [frontendRoot],
      deny: [".env", ".env.*", "*.{crt,pem,key}", "**/.git/**", "**/*.{db,sqlite,sqlite3}"],
    },
    proxy: localApiProxy,
  },
  preview: {
    allowedHosts: [PUBLIC_TUNNEL_HOST],
    proxy: localApiProxy,
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          recharts: ["recharts"],
          react: ["react", "react-dom", "react-router-dom"],
          query: ["@tanstack/react-query"],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test/setup.ts",
  },
});
