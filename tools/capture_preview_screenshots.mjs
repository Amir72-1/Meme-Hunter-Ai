import { chromium } from "playwright";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

const base = (process.env.PUBLIC_PREVIEW_URL || "").replace(/\/$/, "");
if (!base.startsWith("https://")) {
  console.error("PUBLIC_PREVIEW_URL must be the https tunnel origin");
  process.exit(1);
}
const outDir = process.env.SCREENSHOT_DIR;
if (!outDir) {
  console.error("SCREENSHOT_DIR is required");
  process.exit(1);
}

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
const layouts = [
  ["desktop", { width: 1440, height: 900 }],
  ["mobile", { width: 390, height: 844 }],
];

await mkdir(outDir, { recursive: true });
const browser = await chromium.launch({
  headless: true,
  channel: process.env.PLAYWRIGHT_CHANNEL || "msedge",
});
const results = [];
try {
  for (const [layout, viewport] of layouts) {
    const context = await browser.newContext({
      viewport,
      ignoreHTTPSErrors: false,
      userAgent:
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    });
    for (const [name, route] of pages) {
      const page = await context.newPage();
      const response = await page.goto(`${base}${route}`, { waitUntil: "networkidle", timeout: 45000 });
      const status = response ? response.status() : 0;
      await page.waitForFunction(() => !document.body.innerText.includes("Loading workspace"), { timeout: 20000 }).catch(() => {});
      await page.waitForTimeout(800);
      const file = path.join(outDir, `${name}-${layout}.png`);
      await page.screenshot({ path: file, fullPage: true });
      results.push({ name, layout, route, status, file });
      await page.close();
    }
    await context.close();
  }
} finally {
  await browser.close();
}
await writeFile(path.join(outDir, "..", "capture-results.json"), JSON.stringify(results, null, 2));
const failed = results.filter((item) => item.status !== 200);
console.log(JSON.stringify({ captured: results.length, failed }, null, 2));
if (failed.length) process.exit(1);
