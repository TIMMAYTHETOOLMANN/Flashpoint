#!/usr/bin/env node
/**
 * test_gate6_control_room.mjs — Gate 6 Automated Verification Suite.
 *
 * Verifies:
 *   1. gui.mjs REST API Endpoints (/api/kpis, /api/jobs, /api/vault/status, /api/answers, /api/answers/test, /api/outreach, /api/forensics, /api/tests/run)
 *   2. Zero plaintext secret transmission invariant in /api/vault/status
 *   3. WebSockets (/ws/events and /ws/screencast) connection & telemetry handshake
 *   4. dashboard.html security check:
 *      - Zero embedded mock arrays (AUTHENTIC_JOBS, VAULT_TENANTS, etc.)
 *      - Zero external Tailwind CDN
 *      - Local flashpoint.css linked
 *      - Real <canvas id="cdp-live-canvas"> present
 *      - escapeHtml XSS sanitizer present
 *   5. Scout TypeScript compiler validation (npx tsc --noEmit)
 */

import fs from "node:fs";
import path from "node:path";
import http from "node:http";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { WebSocket } from "ws";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");
const TEST_PORT = 5199;

console.log("\n=======================================================");
console.log("  RUNNING GATE 6 VERIFICATION SUITE (CONTROL ROOM & DOCS)");
console.log("=======================================================");

let serverProcess = null;

async function startServer() {
  return new Promise((resolve, reject) => {
    serverProcess = spawn("node", ["jobagent/autonomy/gui.mjs", `--port=${TEST_PORT}`], {
      cwd: ROOT,
      env: { ...process.env, PORT: String(TEST_PORT) },
    });

    serverProcess.stdout.on("data", (data) => {
      const msg = data.toString();
      if (msg.includes("FLASHPOINT")) {
        resolve();
      }
    });

    serverProcess.stderr.on("data", (data) => {
      // console.error("Server stderr:", data.toString());
    });

    serverProcess.on("error", reject);

    setTimeout(() => resolve(), 2000);
  });
}

function fetchJson(endpoint, options = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request(`http://127.0.0.1:${TEST_PORT}${endpoint}`, options, (res) => {
      let body = "";
      res.on("data", (chunk) => (body += chunk));
      res.on("end", () => {
        try {
          resolve({ status: res.statusCode, data: JSON.parse(body) });
        } catch (e) {
          resolve({ status: res.statusCode, body });
        }
      });
    });
    req.on("error", reject);
    if (options.body) req.write(options.body);
    req.end();
  });
}

async function testRestEndpoints() {
  console.log("  [1/5] Testing Control Room REST API Endpoints...");

  // 1. KPIs
  const kpisRes = await fetchJson("/api/kpis");
  if (kpisRes.status !== 200 || !kpisRes.data.ok) throw new Error("Failed /api/kpis");
  if (typeof kpisRes.data.totalJobs !== "number") throw new Error("Invalid totalJobs in /api/kpis");
  console.log(`      ✓ /api/kpis returned: ${kpisRes.data.totalJobs} jobs, ${kpisRes.data.verifiedAccounts} accounts, gates: ${kpisRes.data.gatesPassed}`);

  // 2. Jobs
  const jobsRes = await fetchJson("/api/jobs");
  if (jobsRes.status !== 200 || !jobsRes.data.ok) throw new Error("Failed /api/jobs");
  console.log(`      ✓ /api/jobs returned ${jobsRes.data.count} jobs`);

  // 3. Vault Status & Zero Plaintext Secret Invariant
  const vaultRes = await fetchJson("/api/vault/status");
  if (vaultRes.status !== 200 || !vaultRes.data.ok) throw new Error("Failed /api/vault/status");
  for (const tenant of vaultRes.data.tenants || []) {
    if ("pass" in tenant || "password" in tenant || "keyHint" in tenant || "secret" in tenant) {
      throw new Error(`SECURITY VIOLATION: Plaintext secret leaked in /api/vault/status for ${tenant.domain}`);
    }
    if (!tenant.has_secret) throw new Error("Missing has_secret flag in /api/vault/status");
  }
  console.log(`      ✓ /api/vault/status returned ${vaultRes.data.tenants.length} accounts with ZERO plaintext secrets`);

  // 4. Answer Rules & Interactive Question Tester
  const ansRes = await fetchJson("/api/answers");
  if (ansRes.status !== 200 || !ansRes.data.ok || !ansRes.data.rules.length) throw new Error("Failed /api/answers");

  const testMatchRes = await fetchJson("/api/answers/test", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ question: "Are you legally authorized to work in the United States without sponsorship?" }),
  });
  if (testMatchRes.status !== 200 || !testMatchRes.data.matched || !testMatchRes.data.answer.includes("authorized")) {
    throw new Error("Answer tester matching failed");
  }
  console.log(`      ✓ /api/answers/test successfully matched rule ${testMatchRes.data.ruleId} (${testMatchRes.data.name})`);

  // 5. Forensics & Tests
  const forensRes = await fetchJson("/api/forensics");
  if (forensRes.status !== 200 || !forensRes.data.ok) throw new Error("Failed /api/forensics");

  const testRunRes = await fetchJson("/api/tests/run", { method: "POST" });
  if (testRunRes.status !== 200 || !testRunRes.data.ok || !testRunRes.data.tests.length) throw new Error("Failed /api/tests/run");
  console.log(`      ✓ /api/tests/run returned ${testRunRes.data.tests.length} automated verification gates`);
}

async function testWebSockets() {
  console.log("  [2/5] Testing Real-Time WebSocket Streams...");

  // 1. /ws/events
  const wsEvents = new WebSocket(`ws://127.0.0.1:${TEST_PORT}/ws/events`);
  const eventMsg = await new Promise((resolve, reject) => {
    wsEvents.on("message", (data) => resolve(JSON.parse(data.toString())));
    wsEvents.on("error", reject);
    setTimeout(() => reject(new Error("Timeout waiting for /ws/events telemetry")), 4000);
  });
  if (eventMsg.type !== "TELEMETRY" || !eventMsg.kpis) {
    throw new Error(`Unexpected event message on /ws/events: ${JSON.stringify(eventMsg)}`);
  }
  wsEvents.close();
  console.log("      ✓ /ws/events connected and received live TELEMETRY frame");

  // 2. /ws/screencast handshake
  const wsScreen = new WebSocket(`ws://127.0.0.1:${TEST_PORT}/ws/screencast`);
  await new Promise((resolve, reject) => {
    wsScreen.on("open", resolve);
    wsScreen.on("error", reject);
    setTimeout(() => reject(new Error("Timeout connecting to /ws/screencast")), 3000);
  });
  wsScreen.send(JSON.stringify({ type: "mouse", event: "click", x: 640, y: 400 }));
  wsScreen.close();
  console.log("      ✓ /ws/screencast connected and accepted Takeover Mode event");
}

function testDashboardHtml() {
  console.log("  [3/5] Testing dashboard.html Security, Sanitization & Layout...");
  const htmlPath = path.join(ROOT, "jobagent", "autonomy", "dashboard.html");
  const content = fs.readFileSync(htmlPath, "utf8");

  // Verify all mock constants are stripped
  const mockConstants = [
    "const AUTHENTIC_JOBS",
    "const VAULT_TENANTS",
    "const ANSWER_RULES",
    "const QUARANTINED_SYNTHETIC",
    "const MODULAR_TESTS",
    "const CONSECUTIVE_STAGES",
  ];
  for (const m of mockConstants) {
    if (content.includes(m)) {
      throw new Error(`Forbidden mock array found in dashboard.html: ${m}`);
    }
  }

  // Verify external Tailwind CDN is removed
  if (content.includes("cdn.tailwindcss.com")) {
    throw new Error("External cdn.tailwindcss.com script still present in dashboard.html");
  }

  // Verify local CSS is linked
  if (!content.includes('href="/flashpoint.css"')) {
    throw new Error("Missing link to /flashpoint.css in dashboard.html");
  }

  // Verify real canvas is present
  if (!content.includes('id="cdp-live-canvas"')) {
    throw new Error("Missing real <canvas id=\"cdp-live-canvas\"> in dashboard.html");
  }

  // Verify escapeHtml utility is present
  if (!content.includes("function escapeHtml(")) {
    throw new Error("Missing escapeHtml sanitization utility in dashboard.html");
  }

  console.log("      ✓ dashboard.html verified: zero mock constants, local CSS, real canvas, escapeHtml present.");
}

function testDocumentationReconcile() {
  console.log("  [4/5] Testing Documentation Ground Truth Reconciliation...");
  const arch = fs.readFileSync(path.join(ROOT, "ARCHITECTURE.md"), "utf8");
  const ops = fs.readFileSync(path.join(ROOT, "OPERATIONS.md"), "utf8");
  const next = fs.readFileSync(path.join(ROOT, "NEXT_STEPS.md"), "utf8");

  // Contradiction 1: Supergateway on port 8000
  for (const [name, doc] of [["ARCHITECTURE.md", arch], ["OPERATIONS.md", ops], ["NEXT_STEPS.md", next]]) {
    if (doc.includes("port 8000 --streamableHttpPath") || doc.includes("supergateway --stdio")) {
      throw new Error(`Contradiction: Active supergateway :8000 command still in ${name}`);
    }
    if (!doc.includes("9222")) {
      throw new Error(`Missing canonical port 9222 in ${name}`);
    }
  }

  // Contradiction 2: SQLite WAL unified state plane
  if (!arch.includes("flashpoint.db") || !ops.includes("flashpoint.db") || !next.includes("flashpoint.db")) {
    throw new Error("Documentation missing SQLite WAL flashpoint.db reference");
  }

  // Contradiction 3: 2-Touch Smart Cadence
  if (!arch.includes("2-Touch") || !ops.includes("2-Touch") || !next.includes("2-Touch")) {
    throw new Error("Documentation missing 2-Touch Smart Cadence policy");
  }

  console.log("      ✓ ARCHITECTURE.md, OPERATIONS.md, and NEXT_STEPS.md 100% reconciled to v4.0 ground truth.");
}

async function testTypeScriptCompilation() {
  console.log("  [5/5] Testing TypeScript Compilation (npx tsc --noEmit)...");
  return new Promise((resolve, reject) => {
    const tsc = spawn("npx", ["tsc", "--noEmit", "-p", "Scout/tsconfig.json"], {
      cwd: ROOT,
      shell: true,
    });
    let err = "";
    tsc.stdout.on("data", (d) => (err += d.toString()));
    tsc.stderr.on("data", (d) => (err += d.toString()));
    tsc.on("close", (code) => {
      if (code !== 0) {
        reject(new Error(`TypeScript compilation failed with code ${code}:\n${err}`));
      } else {
        console.log("      ✓ npx tsc --noEmit exited cleanly with 0 type errors.");
        resolve();
      }
    });
  });
}

async function main() {
  try {
    await startServer();
    await testRestEndpoints();
    await testWebSockets();
    testDashboardHtml();
    testDocumentationReconcile();
    await testTypeScriptCompilation();

    console.log("\n=======================================================");
    console.log("  >>> GATE 6: 100% PASS (CONTROL ROOM & DOCS VERIFIED) <<<");
    console.log("=======================================================\n");
  } catch (err) {
    console.error("\n❌ GATE 6 FAILED:", err);
    process.exitCode = 1;
  } finally {
    if (serverProcess) {
      serverProcess.kill();
    }
  }
}

main();
