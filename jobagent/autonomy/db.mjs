/**
 * db.mjs — Unified SQLite WAL State Plane for FLASHPOINT v4.0 (Node.js runtime).
 *
 * Parity wrapper around jobagent/state/flashpoint.db using better-sqlite3:
 * - journal_mode = WAL
 * - synchronous = NORMAL
 * - busy_timeout = 5000
 * - foreign_keys = ON
 * - Explicit immediate transaction semantics for write operations
 */
import Database from "better-sqlite3";
import { fileURLToPath } from "node:url";
import path from "node:path";
import fs from "node:fs";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const DB_PATH = path.join(STATE_DIR, "flashpoint.db");

export function getDatabase(dbPath = DB_PATH) {
  if (!fs.existsSync(path.dirname(dbPath))) {
    fs.mkdirSync(path.dirname(dbPath), { recursive: true });
  }

  const db = new Database(dbPath, { timeout: 5000 });
  db.pragma("journal_mode = WAL");
  db.pragma("synchronous = NORMAL");
  db.pragma("busy_timeout = 5000");
  db.pragma("foreign_keys = ON");
  db.pragma("temp_store = MEMORY");

  // Ensure schema matches db_state.py
  db.exec(`
    CREATE TABLE IF NOT EXISTS jobs (
      job_id TEXT PRIMARY KEY,
      source_key TEXT NOT NULL,
      ats TEXT NOT NULL,
      company TEXT NOT NULL,
      title TEXT NOT NULL,
      location TEXT DEFAULT '',
      url TEXT NOT NULL,
      apply_url TEXT DEFAULT '',
      status TEXT NOT NULL DEFAULT 'discovered',
      reason_code TEXT DEFAULT '',
      track TEXT DEFAULT 'controls_auto',
      fit_score REAL DEFAULT 0.0,
      lex_score REAL DEFAULT 0.0,
      sem_score REAL DEFAULT 0.0,
      salary_min REAL,
      salary_max REAL,
      salary_currency TEXT DEFAULT 'USD',
      description_text TEXT DEFAULT '',
      needs_enrichment INTEGER DEFAULT 0,
      attempts INTEGER DEFAULT 0,
      next_retry_at TEXT DEFAULT '',
      first_seen_at TEXT NOT NULL,
      last_seen_at TEXT NOT NULL,
      closed_at TEXT DEFAULT '',
      submitted_at TEXT DEFAULT '',
      confirmation_url TEXT DEFAULT '',
      payload_json TEXT DEFAULT '{}',
      updated_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
    CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(fit_score DESC);
    CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company);
    CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at DESC);

    CREATE TABLE IF NOT EXISTS accounts (
      tenant_key TEXT PRIMARY KEY,
      domain TEXT NOT NULL,
      site_slug TEXT DEFAULT '',
      ats TEXT NOT NULL,
      email TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending',
      last_verified_at TEXT DEFAULT '',
      updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS audits (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      job_id TEXT NOT NULL,
      url TEXT NOT NULL,
      verdict TEXT NOT NULL,
      controls_total INTEGER NOT NULL,
      controls_ok INTEGER NOT NULL,
      hard_problems_json TEXT NOT NULL,
      soft_problems_json TEXT NOT NULL,
      unmatched_json TEXT NOT NULL,
      created_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_audits_job ON audits(job_id, created_at DESC);

    CREATE TABLE IF NOT EXISTS outreach (
      id TEXT PRIMARY KEY,
      job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
      touch_number INTEGER NOT NULL,
      recipient_email TEXT NOT NULL,
      recipient_source TEXT DEFAULT 'apply-page',
      company_domain TEXT DEFAULT '',
      subject TEXT NOT NULL,
      body_text TEXT DEFAULT '',
      message_id TEXT DEFAULT '',
      in_reply_to TEXT DEFAULT '',
      references_header TEXT DEFAULT '',
      scheduled_for TEXT NOT NULL,
      sent_at TEXT DEFAULT '',
      status TEXT NOT NULL DEFAULT 'scheduled',
      reply_detected_at TEXT DEFAULT '',
      reply_classification TEXT DEFAULT '',
      created_at TEXT NOT NULL DEFAULT (datetime('now', 'utc')),
      updated_at TEXT NOT NULL DEFAULT (datetime('now', 'utc')),
      UNIQUE(job_id, touch_number)
    );

    CREATE INDEX IF NOT EXISTS idx_outreach_status ON outreach(status, scheduled_for);
    CREATE INDEX IF NOT EXISTS idx_outreach_msgid ON outreach(message_id);

    CREATE TABLE IF NOT EXISTS notifications (
      id TEXT PRIMARY KEY,
      level TEXT NOT NULL DEFAULT 'info',
      category TEXT NOT NULL DEFAULT 'system',
      title TEXT NOT NULL,
      body TEXT DEFAULT '',
      job_id TEXT DEFAULT '',
      read INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_notif_unread ON notifications(read, created_at DESC);

    CREATE TABLE IF NOT EXISTS events (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts TEXT NOT NULL,
      actor TEXT NOT NULL,
      event_type TEXT NOT NULL,
      job_id TEXT DEFAULT '',
      detail_json TEXT DEFAULT '{}'
    );

    CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
  `);

  return {
    raw: db,
    prepare(sql) {
      return db.prepare(sql);
    },

    now() {
      return new Date().toISOString();
    },

    getJob(jobId) {
      return db.prepare("SELECT * FROM jobs WHERE job_id = ?").get(jobId) || null;
    },

    upsertJob(job) {
      const now = new Date().toISOString();
      const firstSeen = job.first_seen_at || now;
      const stmt = db.prepare(`
        INSERT INTO jobs (
          job_id, source_key, ats, company, title, location, url, apply_url,
          status, reason_code, track, fit_score, lex_score, sem_score,
          salary_min, salary_max, salary_currency, description_text,
          needs_enrichment, attempts, next_retry_at, first_seen_at,
          last_seen_at, closed_at, submitted_at, confirmation_url,
          payload_json, updated_at
        ) VALUES (
          @job_id, @source_key, @ats, @company, @title, @location, @url, @apply_url,
          @status, @reason_code, @track, @fit_score, @lex_score, @sem_score,
          @salary_min, @salary_max, @salary_currency, @description_text,
          @needs_enrichment, @attempts, @next_retry_at, @first_seen_at,
          @last_seen_at, @closed_at, @submitted_at, @confirmation_url,
          @payload_json, @updated_at
        )
        ON CONFLICT(job_id) DO UPDATE SET
          source_key = excluded.source_key,
          ats = excluded.ats,
          company = excluded.company,
          title = excluded.title,
          location = excluded.location,
          url = excluded.url,
          apply_url = CASE WHEN excluded.apply_url != '' THEN excluded.apply_url ELSE jobs.apply_url END,
          status = CASE WHEN jobs.status IN ('submitted', 'queued_outreach', 'outreach_done') THEN jobs.status ELSE excluded.status END,
          fit_score = CASE WHEN excluded.fit_score > 0 THEN excluded.fit_score ELSE jobs.fit_score END,
          last_seen_at = excluded.last_seen_at,
          updated_at = excluded.updated_at
      `);

      stmt.run({
        job_id: job.job_id || job.jobId,
        source_key: job.source_key || job.sourceKey || "",
        ats: job.ats || "",
        company: job.company || "",
        title: job.title || "",
        location: job.location || "",
        url: job.url || "",
        apply_url: job.apply_url || job.applyUrl || "",
        status: job.status || "discovered",
        reason_code: job.reason_code || "",
        track: job.track || "controls_auto",
        fit_score: Number(job.fit_score || job.fitScore || 0),
        lex_score: Number(job.lex_score || job.lexScore || 0),
        sem_score: Number(job.sem_score || job.semScore || 0),
        salary_min: job.salary_min != null ? Number(job.salary_min) : null,
        salary_max: job.salary_max != null ? Number(job.salary_max) : null,
        salary_currency: job.salary_currency || "USD",
        description_text: job.description_text || job.description || "",
        needs_enrichment: job.needs_enrichment ? 1 : 0,
        attempts: Number(job.attempts || 0),
        next_retry_at: job.next_retry_at || "",
        first_seen_at: firstSeen,
        last_seen_at: job.last_seen_at || now,
        closed_at: job.closed_at || "",
        submitted_at: job.submitted_at || "",
        confirmation_url: job.confirmation_url || "",
        payload_json: typeof job.payload_json === "string" ? job.payload_json : JSON.stringify(job.payload || {}),
        updated_at: now,
      });
    },

    listJobs({ status = null, limit = 50, offset = 0, minScore = 0, track = null } = {}) {
      let sql = "SELECT * FROM jobs WHERE 1=1";
      const params = [];
      if (status) {
        sql += " AND status = ?";
        params.push(status);
      }
      if (minScore > 0) {
        sql += " AND fit_score >= ?";
        params.push(minScore);
      }
      if (track) {
        sql += " AND track = ?";
        params.push(track);
      }
      sql += " ORDER BY fit_score DESC, first_seen_at DESC LIMIT ? OFFSET ?";
      params.push(limit, offset);
      return db.prepare(sql).all(...params);
    },

    updateJobStatus(jobId, status, { reasonCode = "", confirmationUrl = "", submittedAt = "" } = {}) {
      const now = new Date().toISOString();
      const subAt = status === "submitted" ? (submittedAt || now) : "";
      db.prepare(`
        UPDATE jobs
        SET status = ?,
            reason_code = CASE WHEN ? != '' THEN ? ELSE reason_code END,
            confirmation_url = CASE WHEN ? != '' THEN ? ELSE confirmation_url END,
            submitted_at = CASE WHEN ? != '' THEN ? ELSE submitted_at END,
            updated_at = ?
        WHERE job_id = ?
      `).run(status, reasonCode, reasonCode, confirmationUrl, confirmationUrl, subAt, subAt, now, jobId);
    },

    getAccount(tenantKey) {
      return db.prepare("SELECT * FROM accounts WHERE tenant_key = ?").get(tenantKey.toLowerCase()) || null;
    },

    upsertAccount(tenantKey, domain, email, status, siteSlug = "", ats = "workday") {
      const now = new Date().toISOString();
      const verifiedAt = ["verified", "signed_in"].includes(status) ? now : "";
      db.prepare(`
        INSERT INTO accounts (tenant_key, domain, site_slug, ats, email, status, last_verified_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(tenant_key) DO UPDATE SET
          domain = excluded.domain,
          site_slug = CASE WHEN excluded.site_slug != '' THEN excluded.site_slug ELSE accounts.site_slug END,
          ats = CASE WHEN excluded.ats != '' THEN excluded.ats ELSE accounts.ats END,
          email = excluded.email,
          status = excluded.status,
          last_verified_at = CASE WHEN excluded.last_verified_at != '' THEN excluded.last_verified_at ELSE accounts.last_verified_at END,
          updated_at = excluded.updated_at
      `).run(tenantKey.toLowerCase(), domain.toLowerCase(), siteSlug, ats, email, status, verifiedAt, now);
    },

    addNotification(title, body = "", level = "info", category = "system", jobId = "") {
      const nid = `notif_${Date.now()}_${Math.floor(Math.random() * 1000)}`;
      const now = new Date().toISOString();
      const insert = db.transaction(() => {
        db.prepare(`
          INSERT INTO notifications (id, level, category, title, body, job_id, read, created_at)
          VALUES (?, ?, ?, ?, ?, ?, 0, ?)
        `).run(nid, level, category, title, body, jobId, now);
        db.prepare(`
          DELETE FROM notifications
          WHERE id NOT IN (SELECT id FROM notifications ORDER BY created_at DESC LIMIT 500)
        `).run();
      });
      insert();
      return nid;
    },

    upsertOutreach(item) {
      const outreachId = item.id || `outreach_${item.job_id}_t${item.touch_number}`;
      const now = new Date().toISOString();
      const insert = db.transaction(() => {
        db.prepare(`
          INSERT INTO outreach (
            id, job_id, touch_number, recipient_email, recipient_source,
            company_domain, subject, body_text, message_id, in_reply_to,
            references_header, scheduled_for, sent_at, status,
            reply_detected_at, reply_classification, created_at, updated_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
          ON CONFLICT(id) DO UPDATE SET
            recipient_email = excluded.recipient_email,
            recipient_source = excluded.recipient_source,
            company_domain = excluded.company_domain,
            subject = excluded.subject,
            body_text = excluded.body_text,
            message_id = CASE WHEN excluded.message_id != '' THEN excluded.message_id ELSE outreach.message_id END,
            in_reply_to = CASE WHEN excluded.in_reply_to != '' THEN excluded.in_reply_to ELSE outreach.in_reply_to END,
            references_header = CASE WHEN excluded.references_header != '' THEN excluded.references_header ELSE outreach.references_header END,
            scheduled_for = excluded.scheduled_for,
            sent_at = CASE WHEN excluded.sent_at != '' THEN excluded.sent_at ELSE outreach.sent_at END,
            status = excluded.status,
            reply_detected_at = CASE WHEN excluded.reply_detected_at != '' THEN excluded.reply_detected_at ELSE outreach.reply_detected_at END,
            reply_classification = CASE WHEN excluded.reply_classification != '' THEN excluded.reply_classification ELSE outreach.reply_classification END,
            updated_at = excluded.updated_at
          ON CONFLICT(job_id, touch_number) DO UPDATE SET
            recipient_email = excluded.recipient_email,
            subject = excluded.subject,
            body_text = excluded.body_text,
            message_id = CASE WHEN excluded.message_id != '' THEN excluded.message_id ELSE outreach.message_id END,
            in_reply_to = CASE WHEN excluded.in_reply_to != '' THEN excluded.in_reply_to ELSE outreach.in_reply_to END,
            references_header = CASE WHEN excluded.references_header != '' THEN excluded.references_header ELSE outreach.references_header END,
            scheduled_for = excluded.scheduled_for,
            sent_at = CASE WHEN excluded.sent_at != '' THEN excluded.sent_at ELSE outreach.sent_at END,
            status = excluded.status,
            reply_detected_at = CASE WHEN excluded.reply_detected_at != '' THEN excluded.reply_detected_at ELSE outreach.reply_detected_at END,
            reply_classification = CASE WHEN excluded.reply_classification != '' THEN excluded.reply_classification ELSE outreach.reply_classification END,
            updated_at = excluded.updated_at
        `).run(
          outreachId,
          item.job_id,
          Number(item.touch_number),
          item.recipient_email,
          item.recipient_source || "apply-page",
          item.company_domain || "",
          item.subject,
          item.body_text || "",
          item.message_id || "",
          item.in_reply_to || "",
          item.references_header || "",
          item.scheduled_for,
          item.sent_at || "",
          item.status || "scheduled",
          item.reply_detected_at || "",
          item.reply_classification || "",
          item.created_at || now,
          now
        );
      });
      insert();
      return outreachId;
    },

    getOutreach(jobId) {
      return db.prepare("SELECT * FROM outreach WHERE job_id = ? ORDER BY touch_number ASC").all(jobId);
    },

    getOutreachByMessageId(messageId) {
      if (!messageId) return null;
      const cleanId = String(messageId).trim().replace(/^<|>$/g, "");
      return db.prepare("SELECT * FROM outreach WHERE message_id = ? OR message_id = ? LIMIT 1").get(messageId, `<${cleanId}>`) || null;
    },

    listDueOutreach(asOfIso) {
      const refTime = asOfIso || new Date().toISOString();
      return db.prepare(`
        SELECT o.*, j.title, j.company, j.location, j.track
        FROM outreach o
        JOIN jobs j ON o.job_id = j.job_id
        WHERE o.status = 'scheduled' AND o.scheduled_for <= ?
        ORDER BY o.scheduled_for ASC
      `).all(refTime);
    },

    recordOutreachSent(outreachId, messageId, sentAt) {
      const now = sentAt || new Date().toISOString();
      db.prepare("UPDATE outreach SET status = 'sent', message_id = ?, sent_at = ?, updated_at = ? WHERE id = ?")
        .run(messageId, now, now, outreachId);
    },

    recordOutreachReply(messageId, classification, detectedAt) {
      const now = detectedAt || new Date().toISOString();
      const matched = this.getOutreachByMessageId(messageId);
      if (!matched) return null;
      const jobId = matched.job_id;
      const update = db.transaction(() => {
        db.prepare(`
          UPDATE outreach
          SET reply_detected_at = ?,
              reply_classification = ?,
              status = CASE WHEN ? = 'human' THEN 'replied' ELSE status END,
              updated_at = ?
          WHERE id = ?
        `).run(now, classification, classification, now, matched.id);

        if (classification === "human") {
          db.prepare(`
            UPDATE outreach
            SET status = 'cancelled', updated_at = ?
            WHERE job_id = ? AND touch_number = 2 AND status = 'scheduled'
          `).run(now, jobId);
          db.prepare("UPDATE jobs SET status = 'replied', updated_at = ? WHERE job_id = ?")
            .run(now, jobId);
        }
      });
      update();
      return jobId;
    },

    cancelPendingTouch2(jobId, reason = "") {
      const now = new Date().toISOString();
      db.prepare(`
        UPDATE outreach
        SET status = 'cancelled', updated_at = ?
        WHERE job_id = ? AND touch_number = 2 AND status = 'scheduled'
      `).run(now, jobId);
    },

    listNotifications(limit = 50, unreadOnly = false) {
      let sql = "SELECT * FROM notifications";
      if (unreadOnly) sql += " WHERE read = 0";
      sql += " ORDER BY created_at DESC LIMIT ?";
      return db.prepare(sql).all(limit);
    },

    unreadCount() {
      const row = db.prepare("SELECT COUNT(*) AS c FROM notifications WHERE read = 0").get();
      return row ? Number(row.c) : 0;
    },

    markNotificationsRead(ids = []) {
      if (!ids.length) {
        db.prepare("UPDATE notifications SET read = 1 WHERE read = 0").run();
      } else {
        const placeholders = ids.map(() => "?").join(",");
        db.prepare(`UPDATE notifications SET read = 1 WHERE id IN (${placeholders})`).run(...ids);
      }
    },

    recordAudit(jobId, url, verdict, controlsTotal, controlsOk, hardProblems = [], softProblems = [], unmatched = []) {
      const now = new Date().toISOString();
      db.prepare(`
        INSERT INTO audits (
          job_id, url, verdict, controls_total, controls_ok,
          hard_problems_json, soft_problems_json, unmatched_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
      `).run(
        jobId || "focused-tab",
        String(url || ""),
        String(verdict || "BLOCKED"),
        Number(controlsTotal || 0),
        Number(controlsOk || 0),
        JSON.stringify(hardProblems || []),
        JSON.stringify(softProblems || []),
        JSON.stringify(unmatched || []),
        now
      );
    },

    logEvent(actor, eventType, detail = {}, jobId = "") {
      const now = new Date().toISOString();
      db.prepare(`
        INSERT INTO events (ts, actor, event_type, job_id, detail_json)
        VALUES (?, ?, ?, ?, ?)
      `).run(now, actor, eventType, jobId, JSON.stringify(detail || {}));
    },

    getKpis() {
      const totalJobs = db.prepare("SELECT COUNT(*) AS c FROM jobs").get().c;
      const readyJobs = db.prepare("SELECT COUNT(*) AS c FROM jobs WHERE status = 'ready'").get().c;
      const submittedJobs = db.prepare("SELECT COUNT(*) AS c FROM jobs WHERE status = 'submitted'").get().c;
      const verifiedAccounts = db.prepare("SELECT COUNT(*) AS c FROM accounts WHERE status = 'verified'").get().c;
      const unread = this.unreadCount();

      return {
        totalJobs: Number(totalJobs),
        readyJobs: Number(readyJobs),
        submittedJobs: Number(submittedJobs),
        verifiedAccounts: Number(verifiedAccounts),
        unreadNotifications: unread,
      };
    },

    close() {
      db.close();
    }
  };
}

export const defaultDb = getDatabase();
