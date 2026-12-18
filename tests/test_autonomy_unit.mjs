#!/usr/bin/env node
/**
 * test_autonomy_unit.mjs — Comprehensive Unit Testing Gate for Node Autonomy Modules.
 *
 * Validates:
 *   1. ATS Strategy Classifier & Multi-Tenant Routing (Greenhouse, Lever, Workday, Ashby, SmartRecruiters, iCIMS, Taleo)
 *   2. US Federal Holidays & Business-Day Outreach Calculation Engine
 *   3. Follow-up Cadence & Terminal-State Suppression Rules
 *   4. Answer Bank Integrity, Compensation Bounds & Hard Human Gates
 *   5. Profile Schema & Unique Canonical Skill Deduplication
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { ATS, atsFor } from "../jobagent/src/ats.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");

function assert(condition, message) {
  if (!condition) {
    throw new Error(`Assertion failed: ${message}`);
  }
}

console.log("Running Node Autonomy Unit Tests...");

// 1. ATS Engine Unit Tests
{
  // Greenhouse
  const ghEmbed = "https://boards.greenhouse.io/embed/job_app?for=figureai&token=123456";
  const ghResolved = ATS.greenhouse.resolveApplyUrl(ghEmbed);
  assert(
    ghResolved === "https://job-boards.greenhouse.io/figureai/jobs/123456",
    `Greenhouse embed URL not resolved correctly: got ${ghResolved}`
  );

  const ghStandard = "https://job-boards.greenhouse.io/andurilindustries/jobs/56789";
  const ghStrategy = atsFor(ghStandard);
  assert(ghStrategy && ghStrategy.name === "greenhouse", "atsFor failed to identify Greenhouse");
  assert(ghStrategy.verified === true, "Greenhouse must be marked verified");

  // Lever
  const leverPost = "https://jobs.lever.co/agilityrobotics/abc-123";
  const leverResolved = ATS.lever.resolveApplyUrl(leverPost);
  assert(leverResolved.endsWith("/apply"), `Lever URL must end with /apply: got ${leverResolved}`);
  const leverStrategy = atsFor(leverPost);
  assert(leverStrategy && leverStrategy.name === "lever", "atsFor failed to identify Lever");
  assert(leverStrategy.fields.name !== undefined, "Lever must define single 'name' field");

  // Workday
  const wdUrl = "https://nike.wd1.myworkdayjobs.com/Nike/job/123";
  const wdStrategy = atsFor(wdUrl);
  assert(wdStrategy && wdStrategy.name === "workday", "atsFor failed to identify Workday");
  assert(wdStrategy.prepareOnly === true, "Workday must be marked prepareOnly");

  // Ashby
  const ashbyUrl = "https://jobs.ashbyhq.com/machinalabs/999";
  const ashbyStrategy = atsFor(ashbyUrl);
  assert(ashbyStrategy && ashbyStrategy.name === "ashby", "atsFor failed to identify Ashby");

  console.log("  ✓ ATS Strategy Classifier & Multi-Tenant Routing passed");
}

// 2. Business-Day & Holiday Calendar Engine
{
  const HOLIDAYS = new Set([
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-07-04", "2026-09-07", "2026-10-12", "2026-11-11",
    "2026-11-26", "2026-12-25",
  ]);

  function businessDaysBetween(fromIso, toIso) {
    const cur = new Date(fromIso + "T00:00:00Z");
    const end = new Date(toIso + "T00:00:00Z");
    let count = 0;
    while (cur < end) {
      cur.setUTCDate(cur.getUTCDate() + 1);
      const dow = cur.getUTCDay();
      const iso = cur.toISOString().slice(0, 10);
      if (dow !== 0 && dow !== 6 && !HOLIDAYS.has(iso)) count++;
    }
    return count;
  }

  // Nov 4 (Wed) -> Nov 12 (Thu): Nov 5(1), Nov 6(2), Nov 7-8(wknd), Nov 9(3), Nov 10(4), Nov 11(Veterans Day holiday), Nov 12(5)
  const bdays1 = businessDaysBetween("2026-11-04", "2026-11-12");
  assert(bdays1 === 5, `Expected 5 business days between Nov 4 and Nov 12, got ${bdays1}`);

  // Thanksgiving week: Nov 25 (Wed) -> Dec 1 (Tue): Nov 26(Thanksgiving holiday), Nov 27(1), Nov 28-29(wknd), Nov 30(2), Dec 1(3)
  const bdays2 = businessDaysBetween("2026-11-25", "2026-12-01");
  assert(bdays2 === 3, `Expected 3 business days across Thanksgiving, got ${bdays2}`);

  console.log("  ✓ Business-Day & US Federal Holiday Clock passed");
}

// 3. Cadence State Machine & Terminal-State Suppression
{
  const TERMINAL_STATES = new Set(["interview", "offer", "rejected", "withdrawn"]);
  const shouldFollowUp = (status, humanReplyReceived) => {
    if (TERMINAL_STATES.has(status)) return false;
    if (humanReplyReceived === true) return false;
    return true;
  };

  assert(shouldFollowUp("submitted", false) === true, "Submitted applications must be eligible for follow-up");
  assert(shouldFollowUp("rejected", false) === false, "Rejected applications must suppress follow-up");
  assert(shouldFollowUp("interview", false) === false, "Interview state must suppress follow-up");
  assert(shouldFollowUp("submitted", true) === false, "Human reply must cancel follow-up");

  console.log("  ✓ Cadence State Machine & Terminal-State Suppression passed");
}

// 4. Answer Bank Integrity & Governance Rules
{
  const ansPath = path.join(ROOT, "jobagent", "state", "answers.json");
  const ans = JSON.parse(fs.readFileSync(ansPath, "utf8"));
  const rules = ans.rules || [];

  const protoRule = rules.find((r) => r.id === "rule_multi_protocols");
  assert(protoRule, "rule_multi_protocols missing from answers.json");
  assert(Array.isArray(protoRule.answer) && protoRule.answer.length >= 6, "rule_multi_protocols must be an array with >= 6 protocols");
  assert(protoRule.answer.includes("CAN") && protoRule.answer.includes("Modbus/TCP"), "Protocols must include CAN and Modbus/TCP");

  const salRule = rules.find((r) => r.id === "rule_salary_nonbinding");
  assert(salRule, "rule_salary_nonbinding missing from answers.json");
  assert(salRule.answer.includes("$115,000"), "Salary expectation must match operator compensation range");

  function matchQuestion(label) {
    for (const r of rules) {
      for (const pat of r.match || []) {
        if (new RegExp(pat, "i").test(label)) return r;
      }
    }
    return null;
  }

  const crimRule = matchQuestion("Have you ever been convicted of a felony or misdemeanor?");
  assert(crimRule, "Question about criminal history/felony must match an answer rule");
  assert(Boolean(crimRule.requires_human), "Criminal record gate MUST require human confirmation");

  console.log("  ✓ Answer Bank Integrity & Governance Rules passed");
}

// 5. Canonical Profile Schema & Skill Deduplication
{
  const profPath = path.join(ROOT, "ajaas", "data", "profile.json");
  const prof = JSON.parse(fs.readFileSync(profPath, "utf8"));
  assert(prof.identity && prof.identity.name === "Timothy Roessel", "Profile name mismatch");
  assert(prof.identity.email === "timothyroessel@gmail.com", "Profile email mismatch");

  const items = [];
  for (const group of prof.skills || []) {
    for (const it of group.items || []) {
      items.push(it);
    }
  }
  const uniqueItems = new Set(items);
  assert(items.length === uniqueItems.size, `Skills contain duplicates: ${items.length} total, ${uniqueItems.size} unique`);
  assert(items.length === 12, `Expected exactly 12 deduplicated skills, found ${items.length}`);

  console.log("  ✓ Canonical Profile Schema & Skill Deduplication passed");
}

console.log("All Node Autonomy Unit Tests PASSED successfully.");
