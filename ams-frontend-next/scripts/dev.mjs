#!/usr/bin/env node
/**
 * `npm run dev`: starts `next dev`, then compiles every section in the
 * background once the server is up.
 *
 * In development Next compiles a route the first time it is requested, so
 * the first click on each sidebar section (and the first click after a code
 * change) waited seconds while it compiled. Requesting each route once, right
 * after start-up, moves that wait off the user's clicks. Turbopack's disk
 * cache keeps the result across restarts.
 *
 * `npm run dev:plain` runs bare `next dev` if this ever gets in the way.
 * Extra arguments are passed through: `npm run dev -- --port 3001`.
 */
import { spawn } from "node:child_process";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const nextBin = require.resolve("next/dist/bin/next");
const args = process.argv.slice(2);

const portFlag = args.findIndex(arg => arg === "--port" || arg === "-p");
const port = Number(portFlag >= 0 ? args[portFlag + 1] : process.env.PORT) || 3000;
const base = `http://localhost:${port}`;

// Every section in the sidebar, plus the other pages people land on.
const ROUTES = [
  "/login", "/dashboard", "/notifications",
  "/locations", "/categories", "/items", "/vendors", "/stores",
  "/stock-entries", "/inspections", "/maintenance", "/stock-registers",
  "/reports", "/depreciation",
  "/users", "/employees", "/roles", "/audit",
];

const child = spawn(process.execPath, [nextBin, "dev", ...args], { stdio: "inherit" });
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => child.kill(signal));
}
child.on("exit", (code, signal) => {
  if (signal) process.kill(process.pid, signal);
  else process.exit(code ?? 0);
});

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function waitForServer() {
  for (let attempt = 0; attempt < 120; attempt += 1) {
    if (child.exitCode !== null) return false;
    try {
      await fetch(`${base}/login`, { redirect: "manual" });
      return true;
    } catch {
      await sleep(1000);
    }
  }
  return false;
}

// A refresh-cookie placeholder gets past the auth proxy's cookie check so the
// page itself is compiled; the page still requires a real login to show data.
const WARM_HEADERS = { cookie: "ams_refresh=warmup" };

/** Script and stylesheet URLs the page HTML references. */
function assetUrls(html) {
  const urls = new Set();
  for (const match of html.matchAll(/(?:src|href)="(\/_next\/static\/[^"]+)"/g)) {
    urls.add(match[1].replace(/&amp;/g, "&"));
  }
  return [...urls];
}

async function warmRoute(route, fetchedAssets) {
  // 1. Full page: compiles the server side and lists the client chunks.
  const page = await fetch(`${base}${route}`, { redirect: "manual", headers: WARM_HEADERS });
  const html = page.headers.get("content-type")?.includes("text/html") ? await page.text() : "";
  // 2. The browser's JS/CSS for the route: Turbopack builds client chunks on
  //    first request, which is what made the first click slow after the
  //    server side was already warm.
  const assets = assetUrls(html).filter(url => !fetchedAssets.has(url));
  assets.forEach(url => fetchedAssets.add(url));
  await Promise.all(assets.map(url => fetch(`${base}${url}`).then(r => r.arrayBuffer()).catch(() => undefined)));
  // 3. The RSC payload a client-side (sidebar) navigation asks for.
  await fetch(`${base}${route}`, { redirect: "manual", headers: { ...WARM_HEADERS, RSC: "1" } })
    .then(r => r.arrayBuffer())
    .catch(() => undefined);
}

async function warm() {
  if (!(await waitForServer())) return;
  const started = Date.now();
  const fetchedAssets = new Set();
  let done = 0;
  for (const route of ROUTES) {
    if (child.exitCode !== null) return;
    try {
      await warmRoute(route, fetchedAssets);
      done += 1;
    } catch {
      // Server restarting or route failing: the user's own visit compiles it.
    }
  }
  const seconds = ((Date.now() - started) / 1000).toFixed(1);
  console.log(`\n  [warm-up] ${done}/${ROUTES.length} sections compiled in ${seconds}s, navigation is ready.\n`);
}

void warm();
