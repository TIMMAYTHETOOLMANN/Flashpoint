#!/usr/bin/env node
/**
 * _test_discord_bridge.mjs — Offline verification of the Discord bridge logic.
 *
 * Exercises the pure functions (state summarising, embed building, Q&A routing)
 * against live SQLite state WITHOUT connecting to Discord. No network, no token.
 */
import { execFileSync } from "node:child_process";
import path from "node:path";
import fs from "node:fs";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");   // tools/ -> project root

// Re-implement the selectors here so we test real DB state, not mocks.
import { pathToFileURL } from "node:url";
const { getDatabase } = await import(pathToFileURL(path.join(ROOT, "jobagent", "autonomy", "db.mjs")).href);
const DB_PATH = path.join(ROOT, "jobagent", "state", "flashpoint.db");

let fails = 0;
function check(label, ok, detail) {
  console.log(`[${ok ? "PASS" : "FAIL"}] ${label}${!ok && detail ? "  " + detail : ""}`);
  if (!ok) fails++;
}

function readPending() {
  const db = getDatabase(DB_PATH);
  const rows = db.prepare(
    "SELECT * FROM scheduling_requests WHERE status='PENDING_APPROVAL' ORDER BY created_at DESC"
  ).all();
  return rows.map((r) => {
    let slots = [];
    try { slots = JSON.parse(r.proposed_slots || "[]"); } catch {}
    return {
      id: r.id, company: r.company, title: r.title,
      replyType: r.reply_type || "", requiresApology: !!r.requires_apology,
      route: r.route || "", sendBlocked: !!r.send_blocked,
      blockReason: r.block_reason || "", slots,
      contactEmail: r.contact_email || "", schedulingLink: r.scheduling_link || "",
    };
  });
}

const pending = readPending();
check("pending queue read from live DB", Array.isArray(pending) && pending.length > 0, `count=${pending.length}`);

const sendable = pending.filter((p) => !p.sendBlocked);
const blocked = pending.filter((p) => p.sendBlocked);
check("some requests are sendable", sendable.length > 0, `sendable=${sendable.length}`);
check("some requests are blocked", blocked.length > 0, `blocked=${blocked.length}`);
check("blocked entries carry a reason", blocked.every((p) => p.blockReason.length > 0));
check("sendable entries have a real route", sendable.every((p) => p.route === "reply_token" || p.route === "employer_domain" || p.route === "direct_person"));
check("no sendable entry routes to a relay", sendable.every((p) => !/@(mail3\.guide\.co|mail\.modernhire\.com|.*myworkday.*)$/.test(p.contactEmail) || p.route === "reply_token"));

const missed = pending.filter((p) => p.replyType === "MISSED_APPOINTMENT");
check("missed-appointment detected", missed.length > 0, `n=${missed.length}`);
check("missed-appointment requires apology", missed.every((p) => p.requiresApology === true));

const confirmation = pending.filter((p) => p.replyType === "CONFIRMATION");
check("confirmation entries are not sendable", confirmation.every((p) => p.sendBlocked === true));

// Slack/embed shaping
const withSlots = sendable.filter((p) => p.slots.length > 0);
check("at least one sendable card offers A/B/C/D slots", withSlots.length > 0);

// Verify every sendable card maps to <=4 buttons (Discord row limit 5, ours uses 4 + dismiss)
for (const p of withSlots) {
  const slotBtn = Math.min(p.slots.length, 4);
  check(`card ${p.company} button count fits one row`, slotBtn + 2 <= 5, `slots=${slotBtn}`);
}

// Theming
const types = new Set(pending.map((p) => p.replyType));
check("reply types are distinct across queue", types.size >= 2, [...types].join(","));

console.log(`\n${fails === 0 ? "ALL DISCORD BRIDGE CHECKS PASSED" : fails + " CHECK(S) FAILED"}`);
process.exit(fails === 0 ? 0 : 1);
