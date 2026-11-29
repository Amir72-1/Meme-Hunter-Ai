import { mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(path.join(root, "frontend", "package.json"));
const { chromium } = require("playwright");

const base = process.argv[2] || "https://card-enterprises-tear-specs.trycloudflare.com";
const outDir = path.join(root, "data", "readonly_audit", "screenshots");
const pages = [
  ["overview", "/"],
  ["tokens", "/tokens"],
  ["opportunities", "/opportunities"],
  ["security", "/security"],
  ["portfolio", "/portfolio"],
  ["intelligence", "/intelligence"],
  ["smart-trader", "/smart-trader"],
  ["system", "/system"],
];

const report = {
  base,
  browser: null,
  pages: [],
  security: {},
  console_errors: [],
  failed_requests: [],
  google_font_requests: [],
};

function record(kind, entry) {
  report[kind].push(entry);
}

async function launch() {
  for (const channel of ["chrome", "msedge"]) {
    try {
      const browser = await chromium.launch({ channel, headless: true });
      report.browser = channel;
      return browser;
    } catch (error) {
      report[`launch_${channel}`] = String(error).split("\n")[0];
    }
  }
  throw new Error("Neither installed Chrome nor Edge could be launched");
}

async function settle(page) {
  await page.waitForLoadState("networkidle", { timeout: 20000 }).catch(() => {});
  await page.getByText("Loading workspace…").waitFor({ state: "hidden", timeout: 20000 }).catch(() => {});
  await page.getByText("Loading stored backend data…").waitFor({ state: "hidden", timeout: 20000 }).catch(() => {});
  await page.waitForTimeout(300);
}

const browser = await launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
page.on("console", (message) => {
  if (message.type() === "error") {
    record("console_errors", { url: page.url(), text: message.text() });
  }
});
page.on("pageerror", (error) => {
  record("console_errors", { url: page.url(), text: String(error) });
});
page.on("request", (request) => {
  const url = request.url();
  if (url.includes("fonts.googleapis.com") || url.includes("fonts.gstatic.com")) {
    record("google_font_requests", { url, page: page.url() });
  }
});
page.on("response", (response) => {
  const url = response.url();
  if (!url.startsWith(base)) return;
  if (response.status() >= 400) {
    record("failed_requests", { url, status: response.status(), page: page.url() });
  }
});
page.on("requestfailed", (request) => {
  const url = request.url();
  if (!url.startsWith(base) && !url.includes("fonts.google")) return;
  record("failed_requests", { url, status: "failed", error: request.failure()?.errorText || "", page: page.url() });
});

await mkdir(outDir, { recursive: true });
await page.goto(base + "/", { waitUntil: "domcontentloaded", timeout: 30000 });
await settle(page);

for (const [name, route] of pages) {
  const link = page.getByRole("link", { name: pages.find((item) => item[0] === name) ? undefined : name });
  const label = {
    overview: "Overview",
    tokens: "Token Explorer",
    opportunities: "AI Opportunity Hunter",
    security: "Security Scanner",
    portfolio: "Paper Portfolio",
    intelligence: "Market Intelligence",
    "smart-trader": "Smart Trader Intelligence",
    system: "System Status",
  }[name];
  if (route !== "/") {
    await page.getByRole("link", { name: label, exact: true }).click();
    await page.waitForURL(`**${route}`, { timeout: 10000 });
  }
  await settle(page);
  const heading = await page.locator("h1").first().textContent().catch(() => "");
  const body = (await page.locator("body").innerText()).slice(0, 1800);
  const shot = path.join(outDir, `${name}.png`);
  await page.screenshot({ path: shot, fullPage: true });
  report.pages.push({
    route,
    heading: (heading || "").trim(),
    url: page.url(),
    request_failed_visible: /Request failed/i.test(body),
    coming_soon: /Coming soon/i.test(body),
    paper_only: body.includes("PAPER_ONLY"),
    trading_authorized_false: body.includes("trading_authorized=false"),
    live_trading_off: /live trading off|live_trading=false|Live trading OFF/i.test(body),
    excerpt: body.replace(/\s+/g, " ").slice(0, 700),
    screenshot: shot,
  });
}

await page.getByRole("link", { name: "Token Explorer", exact: true }).click();
await settle(page);
const search = page.getByLabel("Search name, symbol, or mint");
await search.fill("gato");
await page.getByRole("button", { name: "Filter" }).click();
await settle(page);
const tokenText = await page.locator("body").innerText();
report.search = {
  query: "gato",
  empty: /No tokens match these filters/i.test(tokenText),
  request_failed: /Request failed/i.test(tokenText),
  excerpt: tokenText.replace(/\s+/g, " ").slice(0, 400),
};
await page.screenshot({ path: path.join(outDir, "tokens-search.png"), fullPage: false });

await page.reload({ waitUntil: "domcontentloaded" });
await settle(page);
report.refresh = { url: page.url(), heading: ((await page.locator("h1").first().textContent()) || "").trim() };

const tokenLink = page.locator('a[href^="/tokens/"]').first();
if (await tokenLink.count()) {
  const href = await tokenLink.getAttribute("href");
  await tokenLink.click();
  await settle(page);
  report.token_detail = {
    href,
    url: page.url(),
    heading: ((await page.locator("h1").first().textContent()) || "").trim(),
    request_failed: /Request failed/i.test(await page.locator("body").innerText()),
  };
  await page.screenshot({ path: path.join(outDir, "token-detail.png"), fullPage: false });
} else {
  report.token_detail = { href: null, reason: "no token link after search" };
}

await page.setViewportSize({ width: 390, height: 844 });
await page.goto(base + "/", { waitUntil: "domcontentloaded" });
await settle(page);
await page.getByRole("button", { name: "Toggle navigation" }).click();
const mobileNav = await page.getByRole("link", { name: "System Status" }).isVisible();
await page.screenshot({ path: path.join(outDir, "overview-mobile.png"), fullPage: false });
report.mobile = { navigation_visible: mobileNav, width: 390 };

report.security = await page.evaluate(async (origin) => {
  async function probe(path, method) {
    const response = await fetch(origin + path, { method });
    return { path, method, status: response.status, body: (await response.text()).slice(0, 180) };
  }
  return {
    post_scan: await probe("/api/v1/discovery/scan", "POST"),
    env: await probe("/.env", "GET"),
    database: await probe("/meme_hunter.db", "GET"),
    source: await probe("/src/main.tsx", "GET"),
    vite_client: await probe("/@vite/client", "GET"),
    openapi: await probe("/openapi.json", "GET"),
    traders: await probe("/api/v1/research/traders/status", "GET"),
  };
}, base);

await browser.close();
const reportPath = path.join(root, "data", "readonly_audit", "page_audit.json");
await writeFile(reportPath, JSON.stringify(report, null, 2));
console.log(reportPath);
console.log(JSON.stringify({
  browser: report.browser,
  pages: report.pages.map((item) => ({ route: item.route, heading: item.heading, request_failed_visible: item.request_failed_visible, coming_soon: item.coming_soon })),
  console_errors: report.console_errors.length,
  failed_requests: report.failed_requests,
  google_font_requests: report.google_font_requests.length,
  security: report.security,
  search: report.search,
  refresh: report.refresh,
  token_detail: report.token_detail,
  mobile: report.mobile,
}, null, 2));
