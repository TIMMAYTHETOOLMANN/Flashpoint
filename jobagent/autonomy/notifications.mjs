#!/usr/bin/env node
/**
 * notifications.mjs — Persistent Response & Recruiter Interaction Notification Center.
 *
 * Implements a social-media style notification inbox for FLASHPOINT.
 * Notifications represent employer confirmations, interview invitations, coding assessments,
 * recruiter inquiries, and status updates.
 *
 * RULE: Notifications NEVER expire or disappear automatically. They remain unread and visible
 * until the operator explicitly reviews and marks them as read.
 *
 * Usage:
 *   node jobagent/autonomy/notifications.mjs                    # List unread notifications
 *   node jobagent/autonomy/notifications.mjs list --all        # List all notifications (including read)
 *   node jobagent/autonomy/notifications.mjs read <notif_id>   # Mark a notification as read
 *   node jobagent/autonomy/notifications.mjs mark-all-read     # Mark all notifications as read
 *   node jobagent/autonomy/notifications.mjs count             # Print unread count
 *   node jobagent/autonomy/notifications.mjs show <notif_id>   # View full notification details
 *   node jobagent/autonomy/notifications.mjs check             # Scan inbox now and show new notifications
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const NOTIFICATIONS_PATH = path.join(STATE_DIR, "notifications.json");

export function loadNotifications() {
  if (!fs.existsSync(NOTIFICATIONS_PATH)) {
    return { version: "1.0.0", updatedAt: new Date().toISOString(), notifications: [] };
  }
  try {
    const data = JSON.parse(fs.readFileSync(NOTIFICATIONS_PATH, "utf8"));
    if (!Array.isArray(data.notifications)) data.notifications = [];
    return data;
  } catch {
    return { version: "1.0.0", updatedAt: new Date().toISOString(), notifications: [] };
  }
}

export function saveNotifications(data) {
  fs.mkdirSync(STATE_DIR, { recursive: true });
  data.updatedAt = new Date().toISOString();
  const tmp = NOTIFICATIONS_PATH + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(data, null, 2), "utf8");
  fs.renameSync(tmp, NOTIFICATIONS_PATH);
}

export function getUnreadCount() {
  const store = loadNotifications();
  return store.notifications.filter((n) => !n.read).length;
}

export function markAsRead(idOrIndex) {
  const store = loadNotifications();
  let item = null;

  // Check if numeric index provided (e.g., "1" for #1)
  if (/^\d+$/.test(String(idOrIndex).trim())) {
    const idx = parseInt(idOrIndex, 10) - 1;
    const unread = store.notifications.filter((n) => !n.read);
    if (idx >= 0 && idx < unread.length) {
      item = unread[idx];
    }
  }

  // Fallback to exact or prefix ID match
  if (!item) {
    item = store.notifications.find((n) => n.id === idOrIndex || n.id.startsWith(idOrIndex));
  }

  if (!item) return false;
  item.read = true;
  item.readAt = new Date().toISOString();
  saveNotifications(store);
  return item;
}

export function markAllRead() {
  const store = loadNotifications();
  let count = 0;
  const now = new Date().toISOString();
  for (const n of store.notifications) {
    if (!n.read) {
      n.read = true;
      n.readAt = now;
      count++;
    }
  }
  if (count > 0) saveNotifications(store);
  return count;
}

export function addNotification({
  type = "STATUS_UPDATE",
  company = "",
  jobTitle = "",
  jobId = null,
  sender = "",
  subject = "",
  snippet = "",
  actionUrl = null,
  priority = "NORMAL",
  sourceMessageId = null,
}) {
  const store = loadNotifications();
  // Dedup check
  for (const existing of store.notifications) {
    if (sourceMessageId && existing.sourceMessageId) {
      if (String(existing.sourceMessageId) === String(sourceMessageId)) {
        return existing;
      }
    } else if (
      existing.company.toLowerCase() === company.toLowerCase() &&
      existing.jobTitle.toLowerCase() === jobTitle.toLowerCase() &&
      existing.subject.trim().toLowerCase() === subject.trim().toLowerCase() &&
      existing.type === type
    ) {
      return existing;
    }
  }

  const id = `notif_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const item = {
    id,
    createdAt: new Date().toISOString(),
    read: false,
    readAt: null,
    type,
    priority,
    company: company || "Unknown Employer",
    jobTitle: jobTitle || "Position",
    jobId,
    sender: sender || "",
    subject: subject || "",
    snippet: (snippet || "").slice(0, 600),
    actionUrl,
    sourceMessageId: sourceMessageId ? String(sourceMessageId) : null,
  };

  store.notifications.unshift(item);
  saveNotifications(store);
  return item;
}

function formatRelativeTime(isoStr) {
  try {
    const diffMs = Date.now() - new Date(isoStr).getTime();
    const diffMins = Math.floor(diffMs / (60 * 1000));
    if (diffMins < 1) return "just now";
    if (diffMins < 60) return `${diffMins}m ago`;
    const diffHours = Math.floor(diffMins / 60);
    if (diffHours < 24) return `${diffHours}h ago`;
    const diffDays = Math.floor(diffHours / 24);
    return `${diffDays}d ago`;
  } catch {
    return isoStr;
  }
}

function formatTypeBadge(type) {
  switch (type) {
    case "INTERVIEW":
    case "INTERVIEW_INVITATION":
      return "📅 INTERVIEW INVITATION";
    case "ASSESSMENT":
    case "ASSESSMENT_INVITATION":
      return "💻 TECHNICAL ASSESSMENT";
    case "CONFIRMATION":
    case "APPLICATION_CONFIRMED":
      return "✅ APPLICATION CONFIRMED";
    case "INQUIRY":
    case "RECRUITER_INQUIRY":
      return "💬 RECRUITER INQUIRY";
    case "OFFER":
      return "🎉 JOB OFFER";
    case "REJECTION":
      return "📉 APPLICATION UPDATE (REJECTION)";
    default:
      return `📌 ${type}`;
  }
}

function formatPriorityBadge(priority) {
  switch (priority) {
    case "URGENT":
      return "🔥 URGENT";
    case "HIGH":
      return "🔴 HIGH PRIORITY";
    case "NORMAL":
      return "🟢 NORMAL";
    case "LOW":
      return "⚪ LOW";
    default:
      return priority;
  }
}

function printNotificationCard(n, index) {
  const unreadMarker = n.read ? "○   READ" : "● UNREAD";
  const typeBadge = formatTypeBadge(n.type);
  const prioBadge = formatPriorityBadge(n.priority);
  const timeStr = `${formatRelativeTime(n.createdAt)} (${n.createdAt.slice(0, 16).replace("T", " ")} UTC)`;

  console.log(`┌──────────────────────────────────────────────────────────────────────────────┐`);
  console.log(`│ [${unreadMarker}] #${String(index + 1).padEnd(2)}  ${typeBadge.padEnd(34)} ${prioBadge.padStart(28)} │`);
  console.log(`├──────────────────────────────────────────────────────────────────────────────┤`);
  console.log(`│ Company:   ${(n.company || "N/A").slice(0, 64).padEnd(64)} │`);
  console.log(`│ Role:      ${(n.jobTitle || "N/A").slice(0, 64).padEnd(64)} │`);
  if (n.sender) {
    console.log(`│ From:      ${n.sender.slice(0, 64).padEnd(64)} │`);
  }
  console.log(`│ Subject:   ${(n.subject || "No Subject").slice(0, 64).padEnd(64)} │`);
  console.log(`│ Time:      ${timeStr.slice(0, 64).padEnd(64)} │`);
  if (n.actionUrl) {
    console.log(`│ Action:    🔗 ${n.actionUrl.slice(0, 62).padEnd(62)} │`);
  }
  if (n.snippet) {
    const cleanSnippet = n.snippet.replace(/[\r\n]+/g, " ").trim();
    const truncated = cleanSnippet.length > 120 ? cleanSnippet.slice(0, 117) + "..." : cleanSnippet;
    console.log(`│ Snippet:   "${truncated.slice(0, 62).padEnd(62)}" │`);
  }
  console.log(`│ ID:        ${n.id.padEnd(30)} (mark read: notifications.mjs read ${n.id.slice(0, 16)}) │`);
  console.log(`└──────────────────────────────────────────────────────────────────────────────┘`);
}

function runInboxRadar() {
  console.log("📡 Scanning inbox for incoming employer responses...");
  const res = spawnSync("python", [path.join(ROOT, "tools", "inbox_radar.py")], {
    encoding: "utf8",
    timeout: 30000,
    windowsHide: true,
  });
  if (res.stdout) {
    console.log(res.stdout.trim());
  }
  if (res.error) {
    console.error(`Radar scan error: ${res.error.message}`);
  }
}

export function renderFeed(options = {}) {
  const store = loadNotifications();
  const all = !!options.all;
  const list = all ? store.notifications : store.notifications.filter((n) => !n.read);
  const unreadCount = store.notifications.filter((n) => !n.read).length;

  console.log(`\n================================================================================`);
  console.log(`🔔 FLASHPOINT NOTIFICATION CENTER  [${unreadCount} UNREAD / ${store.notifications.length} TOTAL]`);
  console.log(`   Operator: Timothy Roessel <timothyroessel@gmail.com>`);
  console.log(`================================================================================\n`);

  if (list.length === 0) {
    if (all) {
      console.log("   No notifications recorded in history.");
    } else {
      console.log("   ✨ All caught up! No unread notifications.");
      console.log("   (Pass --all to view previous read notifications, or 'check' to scan inbox)\n");
    }
    return;
  }

  list.forEach((n, idx) => {
    printNotificationCard(n, idx);
  });

  console.log(`\nActions:`);
  console.log(`  node jobagent/autonomy/notifications.mjs read <id>       # Mark notification read`);
  console.log(`  node jobagent/autonomy/notifications.mjs mark-all-read   # Mark all notifications read`);
  console.log(`  node jobagent/autonomy/notifications.mjs check           # Scan inbox for new responses`);
  console.log(`  node jobagent/autonomy/notifications.mjs list --all      # Show complete history\n`);
}

function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);
  const cmd = args.__command || "list";

  if (cmd === "count") {
    const unread = getUnreadCount();
    console.log(String(unread));
    process.exit(0);
  }

  if (cmd === "read") {
    const id = args._[0] || args.id;
    if (!id) {
      console.error("Usage: notifications.mjs read <notif_id | index>");
      process.exit(1);
    }
    const item = markAsRead(id);
    if (item) {
      console.log(`✓ Marked notification as read: [${item.type}] ${item.company} — ${item.subject} (${item.id})`);
      console.log(`  Remaining unread: ${getUnreadCount()}`);
    } else {
      console.error(`✖ Notification not found with ID or index: ${id}`);
      process.exit(1);
    }
    return;
  }

  if (cmd === "mark-all-read" || cmd === "clear" || cmd === "all-read") {
    const count = markAllRead();
    console.log(`✓ Marked all ${count} unread notification(s) as read.`);
    console.log(`  Remaining unread: 0`);
    return;
  }

  if (cmd === "check" || cmd === "scan") {
    runInboxRadar();
    renderFeed({ all: !!args.all });
    return;
  }

  if (cmd === "show") {
    const id = args._[0] || args.id;
    if (!id) {
      console.error("Usage: notifications.mjs show <notif_id | index>");
      process.exit(1);
    }
    const store = loadNotifications();
    let item = null;
    if (/^\d+$/.test(String(id).trim())) {
      const idx = parseInt(id, 10) - 1;
      const list = store.notifications.filter((n) => !n.read);
      if (idx >= 0 && idx < list.length) item = list[idx];
    }
    if (!item) {
      item = store.notifications.find((n) => n.id === id || n.id.startsWith(id));
    }
    if (!item) {
      console.error(`✖ Notification not found with ID or index: ${id}`);
      process.exit(1);
    }
    printNotificationCard(item, 0);
    console.log("\nFull Message Snippet / Details:");
    console.log(item.snippet || "(No snippet available)");
    return;
  }

  // Default: list
  renderFeed({ all: !!args.all });
}

if (process.argv[1]?.endsWith("notifications.mjs")) {
  main();
}
