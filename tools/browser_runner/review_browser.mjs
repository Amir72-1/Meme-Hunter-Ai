import { chromium } from "playwright";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";

const mode = process.argv[2];
const origin = (process.env.REVIEW_ORIGIN || "").replace(/\/$/, "");
const outDir = process.env.REVIEW_DIR;
const htmlPath = process.env.REVIEW_HTML;
const pdfPath = process.env.REVIEW_PDF;

const pages = [
  ["overview", "/", "Overview"],
  ["tokens", "/tokens", "Token Explorer"],
  ["opportunities", "/opportunities", "Opportunity Hunter"],
  ["security", "/security", "Security Scanner"],
  ["portfolio", "/portfolio", "Paper Portfolio"],
  ["intelligence", "/intelligence", "Market Intelligence"],
  ["smart-trader", "/smart-trader", "Smart Trader Intelligence"],
  ["system", "/system", "System Status"],
];
const layouts = [
  ["desktop", { width: 1440, height: 900 }],
  ["mobile", { width: 390, height: 844 }],
];

function redact(value) {
  const text = String(value ?? "");
  if (/confirm_[a-z0-9_]+|api[_-]?key=|bearer\s|private[_-]?key|secret=|mnemonic|seed phrase/i.test(text)) {
    return "REDACTED";
  }
  return text.length > 500 ? `${text.slice(0, 500)}...` : text;
}

if (mode === "capture") {
  if (!origin.startsWith("http://127.0.0.1:") || !outDir) {
    console.error("capture requires a loopback REVIEW_ORIGIN and REVIEW_DIR");
    process.exit(1);
  }
  const shotDir = path.join(outDir, "screenshots");
  await mkdir(shotDir, { recursive: true });
  const consoleErrors = [];
  const failedRequests = [];
  const brokenLinks = [];
  const shots = [];
  const seenLinks = new Set();
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || "msedge" });
  try {
    for (const [layout, viewport] of layouts) {
      const context = await browser.newContext({ viewport });
      for (const [name, route, title] of pages) {
        const page = await context.newPage();
        const pageErrors = [];
        page.on("console", (message) => {
          if (message.type() === "error") pageErrors.push(redact(message.text()));
        });
        page.on("pageerror", (error) => pageErrors.push(redact(error.message)));
        page.on("response", (response) => {
          if (response.status() < 400) return;
          failedRequests.push({
            page: route,
            layout,
            url: redact(response.url().replace(origin, "")),
            status: response.status(),
          });
        });
        const response = await page.goto(`${origin}${route}`, { waitUntil: "networkidle", timeout: 45000 });
        const status = response ? response.status() : 0;
        await page.waitForFunction(() => !document.body.innerText.includes("Loading workspace"), { timeout: 20000 }).catch(() => {});
        await page.waitForTimeout(800);
        const hrefs = await page.locator("a[href]").evaluateAll((nodes) => nodes.map((node) => node.getAttribute("href") || ""));
        for (const href of hrefs) {
          if (!href || href.startsWith("#") || href.startsWith("mailto:") || href.startsWith("javascript:")) continue;
          const target = new URL(href, origin);
          if (target.origin !== origin || seenLinks.has(target.pathname)) continue;
          seenLinks.add(target.pathname);
          const checked = await context.request.get(target.toString(), { timeout: 15000 }).catch(() => null);
          const code = checked ? checked.status() : 0;
          if (code !== 200) brokenLinks.push({ page: route, href: redact(target.pathname), status: code });
        }
        const fileName = `${name}-${layout}.png`;
        await page.screenshot({ path: path.join(shotDir, fileName), fullPage: true });
        shots.push({ name, title, layout, route, status, file: `screenshots/${fileName}` });
        if (pageErrors.length) consoleErrors.push({ page: route, layout, messages: pageErrors });
        await page.close();
      }
      await context.close();
    }
  } finally {
    await browser.close();
  }
  await writeFile(
    path.join(outDir, "capture.json"),
    JSON.stringify({ shots, consoleErrors, failedRequests, brokenLinks }, null, 2),
  );
  const badShots = shots.filter((item) => item.status !== 200);
  console.log(JSON.stringify({ captured: shots.length, badShots: badShots.length, consoleErrors: consoleErrors.length, failedRequests: failedRequests.length, brokenLinks: brokenLinks.length }));
  if (badShots.length) process.exit(1);
}

if (mode === "pdf") {
  if (!htmlPath || !pdfPath) {
    console.error("pdf requires REVIEW_HTML and REVIEW_PDF");
    process.exit(1);
  }
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || "msedge" });
  try {
    const page = await browser.newPage();
    await page.goto(pathToFileURL(htmlPath).href, { waitUntil: "networkidle", timeout: 45000 });
    await page.pdf({ path: pdfPath, format: "A4", printBackground: true });
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify({ pdf: pdfPath, htmlBytes: (await readFile(htmlPath)).length }));
}
