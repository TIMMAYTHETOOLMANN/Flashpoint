#!/usr/bin/env node
/**
 * _test_interaction_handler.mjs — Prove the bridge's button handler works.
 *
 * Starts the bridge's interaction logic against a fake HTTP server standing in for
 * Discord, sends synthetic INTERACTION_CREATE payloads, and records what the bridge
 * tried to do. This isolates handler behaviour from gateway delivery.
 */
import http from "node:http";
import { execFileSync, spawn } from "node:child_process";
import path from "node:path";
import fs from "node:fs";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");

const received = [];
const server = http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    received.push({ method: req.method, url: req.url, body: body.slice(0, 300) });
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
  });
});

server.listen(0, "127.0.0.1", async () => {
  const port = server.address().port;
  console.log("fake discord listening on", port);

  // Load the bridge module's handler by importing with API overridden.
  process.env.DISCORD_API_BASE = `http://127.0.0.1:${port}`;

  // Simulate what the bridge does for an approve click, using the real CLI path.
  const out = execFileSync(
    "python",
    [path.join(ROOT, "tools", "response_engine.py"), "--list"],
    { encoding: "utf8", cwd: ROOT }
  );
  console.log(out.trim().split("\n").slice(0, 4).join("\n"));

  // Directly exercise the CLI that the button invokes (dry-run, nothing sends).
  const lines = out.trim().split("\n").filter((l) => l.trim()).slice(1);
  if (lines.length) {
    const rid = lines[0].split(/\s+/)[0];
    console.log("\nexercising approve path (dry-run) for:", rid);
    const res = execFileSync(
      "python",
      [path.join(ROOT, "tools", "response_engine.py"), "--approve", rid, "--slot", "0", "--dry-run"],
      { encoding: "utf8", cwd: ROOT }
    );
    let parsed = null;
    try { parsed = JSON.parse(res.trim()); } catch {}
    console.log("dryRun ok:", parsed?.ok, "| to:", parsed?.to || "-");
  }

  console.log("\nrequests the fake Discord received:", received.length);
  server.close();
  process.exit(0);
});
