#!/usr/bin/env node
/**
 * FLASHPOINT — Autonomous Port & Process Sentinel (Node.js Binding)
 * =================================================================
 * Guarantees that any required port (Chrome CDP 9222, MCP Gateway 8000, Scout 3000)
 * is active, verified healthy, and responsive before autonomous operations commence.
 *
 * Replaces manual "Start Chrome on port 9222" failures with automatic self-healing:
 * 1. Probes the port for expected protocol health.
 * 2. If occupied by a dead or unresponsive process, safely terminates the offending PID.
 * 3. Confirms socket release.
 * 4. Automatically spawns the required background substrate.
 * 5. Polls protocol readiness until healthy before resolving.
 */

import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..", "..");
const PYTHON = process.env.JOBAGENT_PYTHON || "python";

/**
 * Check if the CDP endpoint is responsive.
 */
export async function probeCdpHealth(port = 9222, host = "127.0.0.1", timeoutMs = 1200) {
  try {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeoutMs);
    const res = await fetch(`http://${host}:${port}/json/version`, { signal: ctl.signal });
    clearTimeout(timer);
    if (res.ok) {
      const data = await res.json();
      return { ok: true, health: data };
    }
  } catch {
    /* probe next or failed */
  }
  return { ok: false, health: null };
}

/**
 * Ensure port is ready and healthy, spawning automatically if offline.
 */
export async function ensurePortReady(port = 9222, options = {}) {
  const { autoSpawn = true, headless = false, maxWaitSec = 15 } = options;

  // 1. Check if already healthy
  const initial = await probeCdpHealth(port);
  if (initial.ok) {
    return { ok: true, status: "already_healthy", port, health: initial.health };
  }

  if (!autoSpawn) {
    return { ok: false, status: "unreachable", port, health: null };
  }

  // 2. Invoke the Python Sentinel to evict stale processes and auto-spawn Chrome
  const sentinelScript = path.join(ROOT, "tools", "port_sentinel.py");
  const args = [sentinelScript, "--port", String(port), "--auto-spawn"];
  if (headless) args.push("--headless");

  const res = spawnSync(PYTHON, args, {
    cwd: ROOT,
    encoding: "utf8",
    windowsHide: true,
    timeout: (maxWaitSec + 5) * 1000,
  });

  if (res.status === 0) {
    try {
      const parsed = JSON.parse(res.stdout);
      return { ok: true, status: parsed.status, port, health: parsed.health };
    } catch {
      // Re-probe directly
    }
  }

  // 3. Final verification probe
  const finalCheck = await probeCdpHealth(port);
  if (finalCheck.ok) {
    return { ok: true, status: "spawned_and_ready", port, health: finalCheck.health };
  }

  return {
    ok: false,
    status: "failed",
    port,
    error: res.stderr || res.stdout || "Failed to bring port healthy",
  };
}

if (process.argv[1] && process.argv[1].endsWith("port_sentinel.mjs")) {
  const port = parseInt(process.argv[2] || "9222", 10);
  ensurePortReady(port).then((r) => {
    console.log(JSON.stringify(r, null, 2));
    process.exit(r.ok ? 0 : 1);
  });
}
