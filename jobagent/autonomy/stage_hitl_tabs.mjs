#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import Database from "better-sqlite3";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const HITL_PATH = path.join(STATE_DIR, "batch2_hitl_prefill.json");

const captchaJobIds = [
  "skydio_e46e6320",
  "openai_782326ac",
  "openai_d6822150",
  "openai_9fa68648",
  "openai_2b2d995e",
  "openai_6a3e2cad",
  "physical_intelligence_93b1e4a1",
  "hadrian-automation_4eae0fe3",
  "hadrian-automation_b5d9f49b",
  "hadrian-automation_74f4a0f5",
  "hadrian_automation_bb3dc470",
  "ramp_db97de5e",
  "ramp_04aa1e1f",
  "temporal_64260067",
  "temporal_046f99ab",
  "langchain_a66d4461",
  "machina-labs_24f92602",
  "machina-labs_fadfc9b9",
  "machina-labs_d30312d8",
  "machina-labs_76b65870",
  "zoox_57490639"
];

const db = new Database(path.join(STATE_DIR, "flashpoint.db"), { readonly: true });

async function main() {
  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  STAGING ${captchaJobIds.length} HITL CAPTCHA / TAKEOVER TABS IN CHROME :9222`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);

  const staged = [];

  for (let i = 0; i < captchaJobIds.length; i++) {
    const id = captchaJobIds[i];
    const row = db.prepare("SELECT * FROM jobs WHERE job_id = ?").get(id);
    if (!row) {
      console.log(`Job not found: ${id}`);
      continue;
    }
    if (row.status === "submitted" || row.status === "closed") {
      console.log(`[${i + 1}/${captchaJobIds.length}] Skipping ${row.company} — ${row.title} (already ${row.status})`);
      continue;
    }

    console.log(`[${i + 1}/${captchaJobIds.length}] Pre-filling & opening dedicated tab: ${row.company} — ${row.title}...`);

    spawnSync("node", [path.join(ROOT, "jobagent", "autonomy", "pipeline.mjs"), "render", id], {
      cwd: ROOT,
      encoding: "utf8",
      timeout: 60000,
      windowsHide: true
    });

    const rApply = spawnSync(
      "node",
      [path.join(ROOT, "jobagent", "autonomy", "pipeline.mjs"), "apply", id],
      {
        cwd: ROOT,
        encoding: "utf8",
        timeout: 180000,
        windowsHide: true,
        env: { ...process.env, FLASHPOINT_NEW_TAB: "1" }
      }
    );

    const raw = `${rApply.stdout || ""}\n${rApply.stderr || ""}`;
    const ready = raw.includes("READY TO SUBMIT") || raw.includes("Form filled");
    console.log(`  -> ${ready ? "STAGED & SCROLLED TO ELEMENT" : "STAGED"}`);

    staged.push({
      id: row.job_id,
      company: row.company,
      title: row.title,
      location: row.location,
      url: row.url,
      ats: row.ats,
      status: "prepared",
      stagedAt: new Date().toISOString()
    });
    fs.writeFileSync(HITL_PATH, JSON.stringify(staged, null, 2), "utf8");
  }

  console.log(`\n✓ All ${staged.length} tabs staged in Chrome :9222 and saved to batch2_hitl_prefill.json`);
  db.close();
}

main().catch(console.error);
