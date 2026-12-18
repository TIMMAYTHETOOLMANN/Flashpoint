#!/usr/bin/env node
/**
 * completed_registry.mjs — Node native binding for Completed Selection Section & Anti-Duplicate Shield.
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const COMPLETED_PATH = path.join(STATE_DIR, "completed_applications.json");
const AUDIT_COMPLETED_PATH = path.join(ROOT, "09_AUDIT", "completed_selection.json");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");

export function normalizeUrl(url) {
  if (!url) return "";
  try {
    const u = new URL(url.trim());
    const cleanPath = u.pathname.replace(/\/+$/, "");
    return `${u.protocol}//${u.host}${cleanPath}`.toLowerCase();
  } catch {
    return url.trim().toLowerCase();
  }
}

export function hashUrl(url) {
  const norm = normalizeUrl(url);
  return norm ? crypto.createHash("sha256").update(norm).digest("hex") : "";
}

export function normalizeRoleKey(company, title) {
  const c = String(company || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const stopwords = new Set(["a", "an", "the", "and", "or", "for", "at", "in", "of"]);
  const tokens = (String(title || "").toLowerCase().match(/[a-z0-9]+/g) || [])
    .filter((t) => !stopwords.has(t))
    .sort();
  return `${c}::${tokens.join("|")}`;
}

export function loadCompletedRegistry() {
  if (!fs.existsSync(COMPLETED_PATH)) {
    return { version: "1.0", totalCompleted: 0, records: {}, blockedIndex: { urlHashes: {}, roleKeys: {}, urls: {} } };
  }
  try {
    return JSON.parse(fs.readFileSync(COMPLETED_PATH, "utf8"));
  } catch {
    return { version: "1.0", totalCompleted: 0, records: {}, blockedIndex: {} };
  }
}

export function saveCompletedRegistry(data) {
  data.updatedAt = new Date().toISOString();
  data.totalCompleted = Object.keys(data.records || {}).length;
  fs.writeFileSync(COMPLETED_PATH, JSON.stringify(data, null, 2), "utf8");
  try {
    fs.mkdirSync(path.dirname(AUDIT_COMPLETED_PATH), { recursive: true });
    fs.writeFileSync(AUDIT_COMPLETED_PATH, JSON.stringify(data, null, 2), "utf8");
  } catch { /* ignore mirror error */ }
}

export function isAlreadyApplied({ url = "", company = "", title = "", jobId = "" } = {}) {
  const reg = loadCompletedRegistry();
  const records = reg.records || {};
  const blocked = reg.blockedIndex || {};

  if (jobId && records[jobId]) {
    return { applied: true, reason: `Role ID '${jobId}' already applied on ${records[jobId].appliedAt || 'earlier session'}` };
  }

  if (url) {
    const uhash = hashUrl(url);
    if (blocked.urlHashes && blocked.urlHashes[uhash]) {
      return { applied: true, reason: `URL hash already applied under record '${blocked.urlHashes[uhash]}'` };
    }
    const norm = normalizeUrl(url);
    if (blocked.urls && blocked.urls[norm]) {
      return { applied: true, reason: `URL '${norm}' already applied under record '${blocked.urls[norm]}'` };
    }
  }

  if (company && title) {
    const rkey = normalizeRoleKey(company, title);
    if (blocked.roleKeys && blocked.roleKeys[rkey]) {
      return { applied: true, reason: `Company '${company}' with title '${title}' already applied under record '${blocked.roleKeys[rkey]}'` };
    }
  }

  return { applied: false, reason: "" };
}

export function recordCompleted(job, confirmationInfo = {}) {
  const reg = loadCompletedRegistry();
  const records = reg.records || (reg.records = {});
  const blocked = reg.blockedIndex || (reg.blockedIndex = {});
  const urlHashes = blocked.urlHashes || (blocked.urlHashes = {});
  const roleKeys = blocked.roleKeys || (blocked.roleKeys = {});
  const urlsMap = blocked.urls || (blocked.urls = {});

  const jobId = job.id || `app_${Date.now()}`;
  const url = job.url || "";
  const company = job.company || "";
  const title = job.title || "";
  const uhash = hashUrl(url);
  const normUrl = normalizeUrl(url);
  const rkey = normalizeRoleKey(company, title);

  const nowIso = new Date().toISOString();
  const nowDate = nowIso.slice(0, 10);

  const entry = {
    id: jobId,
    company,
    title,
    url,
    canonicalUrl: normUrl,
    canonicalUrlHash: uhash,
    roleKey: rkey,
    ats_provider: job.ats_provider || "generic",
    score: job.score || 90,
    appliedAt: job.submittedAt || nowIso,
    status: "applied",
    confirmation: {
      url: job.confirmationUrl || confirmationInfo.pageUrl || null,
      email: confirmationInfo.confirmationEmail || null,
      proof: confirmationInfo.proof || "email_or_url",
    },
    resumePath: job.resumePath || `submitted/${jobId}__Resume.pdf`,
    coverLetterPath: job.coverLetterPath || `submitted/${jobId}__Cover_Letter.pdf`,
    contactEmails: job.contactEmails || [],
    followUpSchedule: {
      cadence: "3.0-4touch",
      touch1_immediate: { day: 0, status: "completed", completedAt: nowDate },
      touch2_day5: { dayOffset: 5, status: "scheduled", purpose: "Hiring manager outreach / confirmation check" },
      touch3_day12: { dayOffset: 12, status: "scheduled", purpose: "Value-add engineering artifact submission" },
      touch4_day20: { dayOffset: 20, status: "scheduled", purpose: "Final closing inquiry" },
    },
    humanResponse: null,
  };

  records[jobId] = entry;
  if (uhash) urlHashes[uhash] = jobId;
  if (normUrl) urlsMap[normUrl] = jobId;
  if (rkey) roleKeys[rkey] = jobId;

  saveCompletedRegistry(reg);
  console.log(`[COMPLETED-REGISTRY] ✓ Registered ${jobId} (${company} - ${title}) in Completed Selection Section.`);
  return entry;
}

export function evictFromActiveQueue(jobId) {
  if (!fs.existsSync(QUEUE_PATH)) return;
  try {
    const q = JSON.parse(fs.readFileSync(QUEUE_PATH, "utf8"));
    if (q.jobs && q.jobs[jobId]) {
      delete q.jobs[jobId];
      q.updatedAt = new Date().toISOString();
      fs.writeFileSync(QUEUE_PATH, JSON.stringify(q, null, 2), "utf8");
      console.log(`[ACTIVE-QUEUE] ✓ Evicted completed role '${jobId}' from active queue.`);
    }
  } catch (e) {
    console.warn(`[ACTIVE-QUEUE] Eviction warning:`, e);
  }
}
