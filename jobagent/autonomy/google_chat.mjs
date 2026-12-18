#!/usr/bin/env node
/**
 * google_chat.mjs — Node native binding for Google Chat Card v2 Notification Engine.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const PYTHON = process.env.JOBAGENT_PYTHON || "python";
const SCRIPT = path.join(ROOT, "tools", "google_chat_notifier.py");

export function notifyGoogleChat(job, confirmationInfo = {}, webhookUrl = null) {
  try {
    const tmp = path.join(ROOT, "jobagent", "state", `_gchat_${Date.now()}.json`);
    fs.writeFileSync(tmp, JSON.stringify({ job, confirmationInfo }), "utf8");
    const args = [
      "-c",
      `import json, sys; sys.path.insert(0, 'tools'); from google_chat_notifier import send_google_chat_notification; d = json.load(open(r'${tmp}', encoding='utf-8')); res = send_google_chat_notification(d['job'], d.get('confirmationInfo'), webhook_url=${webhookUrl ? `'${webhookUrl}'` : 'None'}); print(json.dumps(res))`
    ];
    const proc = spawnSync(PYTHON, args, { cwd: ROOT, encoding: "utf8" });
    try { fs.unlinkSync(tmp); } catch {}
    if (proc.status === 0 && proc.stdout) {
      const line = proc.stdout.trim().split(/\r?\n/).reverse().find(l => l.startsWith("{"));
      if (line) return JSON.parse(line);
    }
    return { ok: false, error: proc.stderr || proc.stdout };
  } catch (e) {
    return { ok: false, error: String(e.message || e) };
  }
}
