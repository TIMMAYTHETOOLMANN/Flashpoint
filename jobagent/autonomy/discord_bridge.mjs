#!/usr/bin/env node
/**
 * discord_bridge.mjs — Two-way Discord control channel for FLASHPOINT.
 *
 * Why Discord over SMS: no Twilio account, no phone number, no per-message cost,
 * and native interactive components (buttons/selects) which SMS cannot express.
 * SMS can be added later through the same outbound interface if wanted.
 *
 * What this does:
 *   1. LIVE TELEMETRY   — a status panel in your channel, refreshed on demand and
 *                         after every scan/queue change.
 *   2. DECISION CARDS   — each staged reply becomes a message with A/B/C/D buttons
 *                         for its slots, plus "No thanks" and "Show draft".
 *   3. DYNAMIC Q&A      — you can type free text in the channel; the bridge answers
 *                         from live SQLite state (status, queue, backlog, next steps).
 *   4. GUARDED SEND     — pressing a slot button calls the SAME approve path as the
 *                         dashboard, including relay blocking and confirmation rules.
 *
 * Requires: DISCORD_BOT_TOKEN and DISCORD_CHANNEL_ID (env or state/discord.json).
 * Run: node jobagent/autonomy/discord_bridge.mjs
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawn } from "node:child_process";
import WebSocket from "ws";
import { getDatabase } from "./db.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const CFG_PATH = path.join(STATE_DIR, "discord.json");
const SEEN_PATH = path.join(STATE_DIR, "discord_seen.json");
const DB_PATH = path.join(STATE_DIR, "flashpoint.db");
const TOOLS = path.join(ROOT, "tools");
const PYTHON = process.env.FLASHPOINT_PYTHON || "python";

const API = "https://discord.com/api/v10";
const LETTERS = ["A", "B", "C", "D"];

// ── Config ──────────────────────────────────────────────────────────────────
function loadConfig() {
  let cfg = {};
  try { cfg = JSON.parse(fs.readFileSync(CFG_PATH, "utf8")); } catch {}
  const token = process.env.DISCORD_BOT_TOKEN || cfg.token || "";
  const channelId = process.env.DISCORD_CHANNEL_ID || cfg.channelId || "";
  return {
    token,
    channelId,
    guildId: cfg.guildId || "",
    operatorUserId: cfg.operatorUserId || "",
    autoNotional: cfg.autoNotify !== false,
    ...cfg,
    _token: token,
    _channelId: channelId,
  };
}

const CFG = loadConfig();

// ── Small helpers ───────────────────────────────────────────────────────────
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function log(...a) {
  console.log(new Date().toISOString().slice(11, 19), ...a);
}

function loadSeen() {
  try {
    const raw = JSON.parse(fs.readFileSync(SEEN_PATH, "utf8"));
    return { posted: raw?.posted && typeof raw.posted === "object" ? raw.posted : {} };
  } catch {
    return { posted: {} };
  }
}

function saveSeen(seen) {
  try {
    fs.writeFileSync(SEEN_PATH, JSON.stringify(seen, null, 2));
  } catch (e) {
    log("saveSeen failed:", e.message);
  }
}

function requestFingerprint(p) {
  const slotsKey = Array.isArray(p.slots)
    ? p.slots.map((s) => s.display || s.start_local || "").join("|")
    : "";
  return [p.id, p.replyType || "", p.inboundDate || "", p.schedulingLink || "", p.sendBlocked ? "1" : "0", slotsKey].join("::");
}

async function api(method, endpoint, body) {
  const res = await fetch(`${API}${endpoint}`, {
    method,
    headers: {
      authorization: `Bot ${CFG._token}`,
      "content-type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let json = null;
  try { json = text ? JSON.parse(text) : null; } catch {}
  if (!res.ok) {
    const msg = json?.message || text.slice(0, 200);
    throw new Error(`${method} ${endpoint} -> ${res.status} ${msg}`);
  }
  return json;
}

function runPy(args, timeoutMs = 120000) {
  return new Promise((resolve) => {
    const child = spawn(PYTHON, args, {
      cwd: ROOT,
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      windowsHide: true,
    });
    let out = "", err = "";
    child.stdout.on("data", (d) => (out += d));
    child.stderr.on("data", (d) => (err += d));
    const timer = setTimeout(() => { try { child.kill(); } catch {} }, timeoutMs);
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code, stdout: out, stderr: err });
    });
  });
}

// ── State reads ─────────────────────────────────────────────────────────────
function readPending() {
  try {
    const db = getDatabase(DB_PATH);
    const rows = db.prepare(
      "SELECT * FROM scheduling_requests WHERE status = 'PENDING_APPROVAL' ORDER BY created_at DESC"
    ).all();
    return rows.map((r) => {
      let slots = [];
      try { slots = JSON.parse(r.proposed_slots || "[]"); } catch {}
      return {
        id: r.id, company: r.company, title: r.title,
        contactEmail: r.contact_email, contactName: r.contact_name,
        intent: r.intent, replyType: r.reply_type || "",
        requiresApology: !!r.requires_apology,
        route: r.route || "", sendBlocked: !!r.send_blocked,
        blockReason: r.block_reason || "",
        draftSubject: r.draft_subject || "", draftBody: r.draft_body || "",
        schedulingLink: r.scheduling_link || "",
        inboundDate: r.inbound_date || "", slots,
      };
    });
  } catch (e) {
    log("readPending failed:", e.message);
    return [];
  }
}

function readForensic() {
  try {
    return JSON.parse(fs.readFileSync(path.join(STATE_DIR, "forensic_status.json"), "utf8"));
  } catch { return null; }
}

function summarize() {
  const f = readForensic();
  const pending = readPending();
  const dist = f?.statusDistribution || {};
  if (!dist.REJECTED && Array.isArray(f?.jobs)) {
    for (const j of f.jobs) dist[j.status] = (dist[j.status] || 0) + 1;
  }
  let appointments = [];
  try {
    const db = getDatabase(DB_PATH);
    const has = db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name='appointments'").get();
    if (has) {
      appointments = db.prepare(
        "SELECT company, role_title, starts_utc, duration_min, interviewers, status " +
        "FROM appointments WHERE status='SCHEDULED' AND starts_utc >= ? ORDER BY starts_utc ASC LIMIT 5"
      ).all(new Date(Date.now() - 1800000).toISOString());
    }
  } catch {}
  return {
    scan: f?.scanTimestamp || null,
    evaluated: f?.totalMessagesEvaluated || 0,
    submitted: f?.kpis?.totalSubmitted || 0,
    bounces: f?.kpis?.totalBounces || 0,
    dist,
    pending,
    appointments,
    sendable: pending.filter((p) => !p.sendBlocked),
    blocked: pending.filter((p) => p.sendBlocked),
  };
}

// ── Rendering ───────────────────────────────────────────────────────────────
function typeTag(t) {
  return {
    MISSED_APPOINTMENT: "🟠 MISSED APPOINTMENT",
    RESCHEDULE_REQUEST: "🔵 RESCHEDULE REQUEST",
    NEW_INVITE: "🟢 NEW INVITE",
    CONFIRMATION: "⚪ CONFIRMATION",
    UNCLASSIFIED: "🔴 REVIEW",
  }[t] || `• ${t || "UNKNOWN"}`;
}

function buildStatusEmbed() {
  const s = summarize();
  const d = s.dist;
  const ago = s.scan
    ? `${Math.max(0, Math.round((Date.now() - new Date(s.scan).getTime()) / 60000))}m ago`
    : "never";

  const fields = [
    { name: "🎯 Interviews", value: String(d.INTERVIEW_INVITE || 0), inline: true },
    { name: "📅 Scheduled", value: String(s.appointments.length), inline: true },
    { name: "📝 Assessments", value: String(d.ASSESSMENT_PENDING || 0), inline: true },
    { name: "👤 Human", value: String(d.RECRUITER_CONTACT || 0), inline: true },
    { name: "⚠️ Bounces", value: String(s.bounces), inline: true },
    { name: "✅ Confirmed", value: String(d.APPLICATION_CONFIRMED || 0), inline: true },
    { name: "🗄️ Rejected", value: String(d.REJECTED || 0), inline: true },
  ];

  if (s.appointments.length) {
    const fmt = (iso) => {
      try {
        return new Date(iso).toLocaleString("en-US", {
          timeZone: "America/Los_Angeles", weekday: "short", month: "short",
          day: "2-digit", hour: "numeric", minute: "2-digit",
        });
      } catch { return iso; }
    };
    const lines = s.appointments.map((a) => {
      const mins = Math.round((new Date(a.starts_utc).getTime() - Date.now()) / 60000);
      const h = Math.floor(mins / 60), m = mins % 60;
      return `**${fmt(a.starts_utc)}** — ${a.company} · ${a.role_title.slice(0, 34)} (in ${h}h ${m}m)`;
    });
    fields.unshift({ name: "📅 Confirmed Appointments", value: lines.join("\n"), inline: false });
  }

  return {
    title: "⚡ FLASHPOINT — Live Telemetry",
    color: 0xd4a847,
    description:
      `**Scan:** ${ago} · **Evaluated:** ${s.evaluated.toLocaleString()}\n` +
      `**Queue:** ${s.sendable.length} ready · ${s.blocked.length} blocked`,
    fields,
    footer: { text: "!status · !queue · !appointments · !followups · !scan" },
    timestamp: new Date().toISOString(),
  };
}

function buildDecisionMessage(p) {
  const lines = [];
  lines.push(`**Role:** ${p.title}`);
  lines.push(`**Reply type:** ${typeTag(p.replyType)}`);
  lines.push(`**Contact:** ${p.contactEmail || "⚠️ no route"}  (${p.route || "none"})`);
  if (p.inboundDate) lines.push(`**Received:** ${p.inboundDate.slice(0, 31)}`);
  if (p.schedulingLink) lines.push(`**Their link:** ${p.schedulingLink.slice(0, 180)}`);
  if (p.sendBlocked) {
    lines.push(`\n🚫 **SEND BLOCKED:** ${p.blockReason}`);
  } else if (p.slots.length) {
    lines.push("\n**Pick a slot** (or reply with a letter):");
    p.slots.slice(0, 4).forEach((sl, i) => {
      lines.push(`\`${LETTERS[i]}\` ${sl.display || sl.start_local}`);
    });
  } else {
    lines.push("\n_No candidate times — reply would reference their link._");
  }

  const buttons = [];
  if (!p.sendBlocked) {
    p.slots.slice(0, 4).forEach((sl, i) => {
      buttons.push({
        type: 2,
        style: p.requiresApology ? 1 : 3,
        label: `${LETTERS[i]} · ${(sl.display || "").split(",").slice(-1)[0]?.trim().slice(0, 24) || "slot"}`,
        custom_id: `approve:${p.id}:${i}`,
      });
    });
  }

  // A draft only makes sense when a reply is actually the next step. Async steps
  // (on-demand video, assessments, portal reference checks) have nothing to draft,
  // so no draft button is rendered at all rather than a button that does nothing.
  const draftsMeaningful = !p.sendBlocked && p.replyType !== "CONFIRMATION" && p.intent !== "ON_DEMAND" && (p.draftBody || "").trim().length > 0;
  if (draftsMeaningful) {
    buttons.push({ type: 2, style: 2, label: "Show draft", custom_id: `draft:${p.id}` });
  }
  buttons.push({ type: 2, style: 4, label: "Dismiss", custom_id: `dismiss:${p.id}` });

  // Slot buttons run the approve path; a card with only Dismiss gets one row.
  const rows = [];
  for (let i = 0; i < buttons.length; i += 5) rows.push({ type: 1, components: buttons.slice(i, i + 5) });

  return {
    content: `**${p.company}** — needs a decision`,
    embeds: [{
      color: p.sendBlocked ? 0xf43f5e : (p.requiresApology ? 0xe0a95e : 0x6fbf9a),
      description: lines.join("\n").slice(0, 3900),
    }],
    components: rows,
  };
}

// ── Actions ─────────────────────────────────────────────────────────────────
async function sendChannel(payload) {
  return api("POST", `/channels/${CFG._channelId}/messages`, payload);
}

async function editMessage(messageId, payload) {
  return api("PATCH", `/channels/${CFG._channelId}/messages/${messageId}`, payload);
}

async function respondInteraction(interactionId, token, payload) {
  return api("POST", `/interactions/${interactionId}/${token}/callback`, payload);
}

async function approveAndReply(interaction) {
  const [, reqId, slotStr] = interaction.data.custom_id.split(":");
  const slot = Number(slotStr || 0);
  await respondInteraction(interaction.id, interaction.token, {
    type: 4,
    data: { content: `⏳ Sending reply for \`${reqId}\` (slot ${LETTERS[slot] || slot})…`, flags: 64 },
  });
  const r = await runPy(["tools/response_engine.py", "--approve", reqId, "--slot", String(slot)], 120000);
  let parsed = null;
  try { parsed = JSON.parse((r.stdout || "").trim()); } catch {}
  const ok = !!(parsed && parsed.ok);
  const msg = ok
    ? `✅ **Sent** to ${parsed.to}\nSlot: ${parsed.slot?.display || "-"}`
    : `❌ **Not sent** — ${parsed?.error || parsed?.reason || (r.stderr || r.stdout || "unknown").slice(-200)}`;
  try {
    await api("POST", `/channels/${CFG._channelId}/messages`, { content: msg });
  } catch {}
  return ok;
}

// ── Dynamic Q&A: answer from live state ─────────────────────────────────────
async function answerQuestion(text) {
  const q = (text || "").toLowerCase().trim();
  const s = summarize();
  const d = s.dist;

  if (/^(!status|status|\?)$/.test(q)) {
    return { embeds: [buildStatusEmbed()] };
  }
  if (/^!queue/.test(q)) {
    if (!s.pending.length) return { content: "Queue is empty." };
    const lines = s.pending.map((p) => {
      const st = p.sendBlocked ? "🚫 blocked" : "✅ ready";
      const when = p.slots[0]?.display || "no slot";
      return `• **${p.company}** — ${typeTag(p.replyType)} — ${st} — ${when}`;
    });
    return { content: lines.join("\n").slice(0, 1900) };
  }
  if (/^!followups?\b|^!(stale|archive)\b|stale|went quiet|rejected.*follow|follow.*reject/.test(q)) {
    try {
      const out = await runPy(["tools/followup_queue.py", "--json"], 120000);
      const data = JSON.parse((out.stdout || "").trim() || "{}");
      if (!data.ok) return { content: "Could not read the follow-up workspace." };
      const c = data.counts || {};
      const cx = data.contactable || {};
      const lines = [
        "**Follow-up workspace** — stale & closed pursuits",
        "_Drafts live here, not beside live next-steps._",
        "",
        `**Stale** ${c.STALE || 0} (✉ ${cx.STALE || 0} contactable)`,
        `**Rejected** ${c.REJECTED || 0} (✉ ${cx.REJECTED || 0} contactable)`,
        `**Bounced** ${c.BOUNCED || 0} (re-route, never re-send blind)`,
        `**Archived** ${c.DORMANT || 0}`,
      ];
      const stale = (data.buckets?.STALE || []).filter((x) => x.followupPossible).slice(0, 6);
      if (stale.length) {
        lines.push("", "**Contactable stale pursuits:**");
        for (const s of stale) lines.push(`• ${s.company} — ${s.role_title.slice(0, 40)} · ${s.outreachEmail}`);
      }
      return { content: lines.join("\n").slice(0, 1900) };
    } catch (e) {
      return { content: "Follow-up workspace unavailable: " + e.message };
    }
  }

  if (/^!(scan|refresh)/.test(q)) {
    return { content: "🔄 Triggering a radar scan… run `!status` in a moment." , _then: "scan" };
  }
  if (/^!appointments|^(!appt|!schedule|!calendar)\b|appointment|scheduled interview|what.*booked/.test(q)) {
    const rows = (() => {
      try {
        const db = getDatabase(DB_PATH);
        const has = db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name='appointments'").get();
        if (!has) return [];
        return db.prepare(
          "SELECT company, role_title, starts_utc, duration_min, interviewers, status " +
          "FROM appointments ORDER BY starts_utc ASC LIMIT 25"
        ).all();
      } catch { return []; }
    })();
    if (!rows.length) return { content: "No appointments in the ledger yet." };
    const fmt = (iso) => {
      try {
        return new Date(iso).toLocaleString("en-US", {
          timeZone: "America/Los_Angeles", weekday: "short", month: "short",
          day: "2-digit", hour: "numeric", minute: "2-digit",
        });
      } catch { return iso; }
    };
    const lines = rows.map((r) => {
      const t = new Date(r.starts_utc).getTime();
      const mins = Math.round((t - Date.now()) / 60000);
      const h = Math.floor(Math.abs(mins) / 60), m = Math.abs(mins) % 60;
      const rel = mins >= 0 ? `in ${h}h ${m}m` : `${h}h ${m}m ago`;
      const tag = r.status === "SCHEDULED" ? (mins >= 0 ? "📅" : "⏳") : "❌";
      const who = r.interviewers ? ` · ${r.interviewers}` : "";
      return `${tag} **${fmt(r.starts_utc)}** — ${r.company} · ${r.role_title.slice(0, 38)} (${r.duration_min}m${who}) · ${rel}`;
    });
    const nxt = rows.find((r) => new Date(r.starts_utc).getTime() >= Date.now() - 1800000);
    const head = nxt
      ? `**Next appointment:** ${fmt(nxt.starts_utc)} — ${nxt.company}`
      : "**No upcoming appointments.**";
    return { content: `${head}\n\n${lines.join("\n")}`.slice(0, 1900) };
  }
  if (/interview|invite/.test(q)) {
    const n = d.INTERVIEW_INVITE || 0;
    const list = s.pending.filter((p) => p.intent && /SLOT|RESCHEDULE/.test(p.intent));
    return {
      content: n
        ? `**${n} interview invite(s)** tracked.\n` +
          list.slice(0, 6).map((p) => `• ${p.company} — ${typeTag(p.replyType)}`).join("\n")
        : "No interview invites in the current scan window.",
    };
  }
  if (/bounce|undelivered/.test(q)) {
    const b = s.bounces;
    return { content: b ? `⚠️ **${b} delivery failure(s)** recorded. Check the dashboard for addresses.` : "No bounces recorded." };
  }
  if (/reject|rejection/.test(q)) {
    return { content: `🗄️ **${d.REJECTED || 0} rejection(s)** recorded this window.` };
  }
  if (/pending|waiting|to do|action|next/.test(q)) {
    const ready = s.pending.filter((p) => !p.sendBlocked);
    if (!ready.length) return { content: "Nothing is waiting on you right now." };
    return {
      content:
        `**${ready.length} action(s) waiting:**\n` +
        ready.slice(0, 6).map((p) => `• ${p.company} — ${typeTag(p.replyType)} — ${p.slots[0]?.display || "link only"}`).join("\n"),
    };
  }
  if (/slot|time|schedule/.test(q)) {
    const withSlots = s.pending.filter((p) => p.slots.length);
    return {
      content: withSlots.length
        ? withSlots.slice(0, 5).map((p) => `• ${p.company}: ${p.slots.map((x) => x.display).join(" | ")}`).join("\n")
        : "No proposed slots currently staged.",
    };
  }
  if (/help|\?/.test(q)) {
    return {
      content:
        "**Commands**\n" +
        "`!status` — live telemetry\n" +
        "`!queue` — staged decisions\n" +
        "`!scan` — run a radar scan\n\n" +
        "**Questions** — ask in plain English, e.g.\n" +
        "• any interviews?\n• what's pending?\n• how many bounces?",
    };
  }
  return {
    content:
      "I answer from live state. Try `!status`, `!queue`, or ask " +
      "\"what's pending?\", \"any interviews?\", \"how many bounces?\".",
  };
}

// ── Gateway ─────────────────────────────────────────────────────────────────
let heartbeatTimer = null;
let seq = null;
let hasAnnouncedOnline = false;

async function connect() {
  const gw = await api("GET", "/gateway/bot");
  const ws = new WebSocket(`${gw.url}/?v=10&encoding=json`);
  // GUILDS | GUILD_MESSAGES | MESSAGE_CONTENT(privileged, bit 18).
  // Note: 1<<15 is GUILD_SCHEDULED_EVENTS, NOT message content. Requesting 15 meant
  // Discord connected but delivered empty message bodies and dropped button
  // interactions, which is why the card buttons appeared to do nothing.
  const intents = (1 << 0) | (1 << 9) | (1 << 18);

  ws.onopen = () => log("gateway socket open");

  ws.onmessage = async (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.s === null || msg.s === undefined) {} else { seq = msg.s; }

    if (msg.op === 10) {
      const every = msg.d.heartbeat_interval;
      clearInterval(heartbeatTimer);
      heartbeatTimer = setInterval(() => {
        try { ws.send(JSON.stringify({ op: 1, d: seq })); } catch {}
      }, every);
      ws.send(JSON.stringify({
        op: 2,
        d: {
          token: `Bot ${CFG._token}`,
          intents,
          properties: { os: "windows", browser: "flashpoint", device: "flashpoint" },
        },
      }));
      return;
    }

    if (msg.op === 7 || msg.op === 9) { log("gateway wants reconnect"); try { ws.close(); } catch {} return; }

    if (msg.t === "READY") {
      const botTag = msg.d.user?.username;
      log(`connected as ${botTag} (guild: ${CFG.guildId || "n/a"})`);
      try {
        if (!hasAnnouncedOnline) {
          hasAnnouncedOnline = true;
          await sendChannel({
            embeds: [{
              title: "⚡ FLASHPOINT online",
              color: 0x10b981,
              description:
                "Live control channel connected.\n\n" +
                "I will post a decision card whenever an employer needs an answer. " +
                "Press a slot button to send, or ask me anything in plain English.\n\n" +
                "`!status` · `!queue` · `!scan` · `!help`",
            }],
          });
        }
        await pushQueue();
      } catch (e) { log("welcome failed:", e.message); }
      return;
    }

    if (msg.t === "INTERACTION_CREATE") {
      await handleInteraction(msg.d);
      return;
    }

    if (msg.t === "MESSAGE_CREATE") {
      const m = msg.d;
      if (m.author?.bot) return;
      if (CFG._channelId && m.channel_id !== CFG._channelId) return;
      await handleMessage(m);
    }
  };

  ws.onclose = () => {
    clearInterval(heartbeatTimer);
    log("gateway closed; reconnecting in 5s");
    setTimeout(connect, 5000);
  };
  ws.onerror = (e) => log("gateway error:", e.message || e);
}

async function handleInteraction(interaction) {
  const cid = interaction.data?.custom_id || "";
  try {
    if (cid.startsWith("approve:")) {
      await approveAndReply(interaction);
      return;
    }
    if (cid.startsWith("draft:")) {
      const reqId = cid.split(":")[1];
      const p = readPending().find((x) => x.id === reqId);
      const body = p?.draftBody || "(draft unavailable)";
      await respondInteraction(interaction.id, interaction.token, {
        type: 4,
        data: { content: `\`\`\`\n${body.slice(0, 1800)}\n\`\`\``, flags: 64 },
      });
      return;
    }
    if (cid.startsWith("relay_ping:")) {
      const target = cid.slice("relay_ping:".length);
      await respondInteraction(interaction.id, interaction.token, {
        type: 4,
        data: { content: `⏳ FLASHPOINT Jarvis is pinging \`${target}\`...`, flags: 64 },
      });
      const r = await runPy(["tools/relay_ping.py", "--ping", target], 60000);
      let parsed = null;
      try { parsed = JSON.parse((r.stdout || "").trim()); } catch {}
      const sentList = (parsed?.results || []).filter((x) => x.ok).map((x) => `\`${x.email}\``);
      const msg = parsed?.ok
        ? `✅ **Operational Integrity Ping Sent:** ${sentList.join(", ")}`
        : `❌ **Ping failed** for \`${target}\`: ${parsed?.error || (r.stderr || "").slice(0, 200)}`;
      await api("POST", `/channels/${interaction.channel_id}/messages`, { content: msg });
      return;
    }
    if (cid.startsWith("dismiss:")) {
      const reqId = cid.split(":")[1];
      await runPy(["tools/response_engine.py", "--dismiss", reqId], 60000);
      await respondInteraction(interaction.id, interaction.token, {
        type: 4,
        data: { content: "Dismissed.", flags: 64 },
      });
      return;
    }
    await respondInteraction(interaction.id, interaction.token, {
      type: 4, data: { content: "Unknown action.", flags: 64 },
    });
  } catch (e) {
    log("interaction failed:", e.message);
    try {
      await respondInteraction(interaction.id, interaction.token, {
        type: 4, data: { content: `Error: ${e.message}`.slice(0, 1800), flags: 64 },
      });
    } catch {}
  }
}

async function handleMessage(m) {
  const content = (m.content || "").trim();
  if (!content) return;
  const ans = await answerQuestion(content);
  try {
    if (ans._then === "scan") {
      await api("POST", `/channels/${m.channel_id}/messages`,
        { content: "🔄 Radar scan started.", message_reference: { message_id: m.id } });
      runPy(["tools/forensic_email_scanner.py", "--days", "35"], 300000).then(async (r) => {
        // Refresh the appointments ledger from the new scan before staging replies.
        await runPy(["tools/appointments.py", "--sync"], 120000);
        runPy(["tools/response_engine.py", "--queue"], 120000).then(async () => {
          await api("POST", `/channels/${m.channel_id}/messages`,
            { content: r.code === 0 ? "✅ Scan complete." : "⚠️ Scan finished with errors.",
              message_reference: { message_id: m.id } });
          await pushQueue();
        });
      });
      return;
    }
    // Simple letter reply (A/B/C/D) applies to the most recent sendable card
    if (/^[abcd]$/i.test(content)) {
      const ready = readPending().filter((p) => !p.sendBlocked && p.slots.length);
      const idx = LETTERS.indexOf(content.toUpperCase());
      const p = ready[0];
      if (p && p.slots[idx]) {
        const r = await runPy(["tools/response_engine.py", "--approve", p.id, "--slot", String(idx)], 120000);
        let parsed = null;
        try { parsed = JSON.parse((r.stdout || "").trim()); } catch {}
        await api("POST", `/channels/${m.channel_id}/messages`, {
          content: parsed?.ok
            ? `✅ Sent **${LETTERS[idx]}** (${p.slots[idx].display}) to ${p.company}.`
            : `❌ Not sent: ${parsed?.error || "unknown"}`,
          message_reference: { message_id: m.id },
        });
        return;
      }
    }
    const payload = { ...ans, message_reference: { message_id: m.id }, allowed_mentions: { replied_user: true } };
    delete payload._then;
    await api("POST", `/channels/${m.channel_id}/messages`, payload);
  } catch (e) {
    log("message reply failed:", e.message);
  }
}

async function pushQueue(force = false) {
  const s = summarize();
  if (!s.pending.length) return;
  const seen = loadSeen();
  let changed = false;
  for (const p of s.pending) {
    const fp = requestFingerprint(p);
    if (!force && seen.posted[p.id]?.fingerprint === fp) {
      continue;
    }
    try {
      const sent = await sendChannel(buildDecisionMessage(p));
      seen.posted[p.id] = {
        messageId: sent?.id || null,
        fingerprint: fp,
        postedAt: new Date().toISOString(),
      };
      changed = true;
    } catch (e) {
      log("decision post failed:", e.message);
      break;
    }
    await sleep(400);
  }
  if (changed) saveSeen(seen);
}

// ── Entry ───────────────────────────────────────────────────────────────────
async function main() {
  if (!CFG._token) {
    console.error("[discord] No bot token. Set DISCORD_BOT_TOKEN or state/discord.json {token}.");
    process.exit(2);
  }
  // Catch the common mistake locally: an App ID / client secret is not a bot token.
  const segs = String(CFG._token).split(".");
  const isHex = /^[0-9a-fA-F]+$/.test(CFG._token);
  if (isHex || segs.length !== 3) {
    console.error(
      "[discord] Token shape invalid: expected three dot-separated segments from the Bot tab.\n" +
      "          A 32/64-char hex value is an Application ID or Client Secret, not a bot token.\n" +
      "          Fix: Discord Developer Portal -> your app -> Bot -> Reset Token -> Copy."
    );
    process.exit(2);
  }
  if (!CFG._channelId) {
    console.error("[discord] No channel id. Set DISCORD_CHANNEL_ID or state/discord.json {channelId}.");
    process.exit(2);
  }
  // Fail loudly if the privileged MESSAGE_CONTENT intent is not enabled. Without it
  // the gateway connects but interactions/message text never arrive, and every card
  // button silently does nothing.
  try {
    const app = await api("GET", "/applications/@me");
    const flags = Number(app.flags || 0);
    const mc = (flags & (1 << 18)) !== 0;
    if (!mc) {
      console.error(
        "[discord] WARNING: MESSAGE_CONTENT intent is DISABLED for this app.\n" +
        "          Buttons and plain-text questions will NOT work.\n" +
        "          Fix: Developer Portal -> your app -> Bot -> Privileged Gateway Intents\n" +
        "               -> enable MESSAGE CONTENT INTENT -> Save."
      );
    } else {
      log("message content intent: enabled");
    }
  } catch (e) {
    log("could not verify app intents:", e.message);
  }
  log("starting FLASHPOINT Discord bridge");
  await connect();
}

if (process.argv.includes("--status")) {
  console.log(JSON.stringify({ token: !!CFG._token, channelId: !!CFG._channelId, guildId: CFG.guildId || "" }, null, 2));
  process.exit(0);
}

if (process.argv.includes("--push")) {
  pushQueue(process.argv.includes("--force")).then(() => { log("queue pushed"); process.exit(0); });
} else {
  main();
}
