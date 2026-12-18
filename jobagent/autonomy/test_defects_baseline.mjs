import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..", "..");

console.log("=== FLASHPOINT DEFECT REPRODUCTION SUITE ===");

// 1. Check source attribution bug in pipeline.mjs
const pipelineContent = fs.readFileSync(path.join(__dirname, "pipeline.mjs"), "utf8");
const hasCompaniesInKeyByAttr = /for\s*\(\s*const\s*\[k,\s*v\]\s*of\s*Object\.entries\(\s*COMPANIES\s*\)\s*\)/.test(pipelineContent);
console.log(`Defect 1 (Source Attribution): COMPANIES indexed in keyByAttribution? ${hasCompaniesInKeyByAttr ? "FIXED" : "REPRODUCED (Bug exists: COMPANIES omitted)"}`);

// 2. Check Scorer Divergence between pipeline.mjs and scan.ts
const scanTsContent = fs.readFileSync(path.join(ROOT, "Scout", "src", "lib", "tailor", "scan.ts"), "utf8");
const scanTsHasFloor2 = /const DOMAIN_FLOOR = 2\.0/.test(scanTsContent);
const scanTsHasExpandedRegex = /data\\s\*center/i.test(scanTsContent);
console.log(`Defect 2 (Scorer Divergence): scan.ts has DOMAIN_FLOOR = 2.0? ${scanTsHasFloor2 ? "FIXED" : "REPRODUCED (Bug exists: scan.ts uses 4.0/2.0 split)"}`);
console.log(`Defect 2b (Scorer Divergence): scan.ts has expanded review lanes? ${scanTsHasExpandedRegex ? "FIXED" : "REPRODUCED (Bug exists: scan.ts missing expanded lanes)"}`);

// 3. Check autonomous.mjs held briefed jobs bug
const autoContent = fs.readFileSync(path.join(__dirname, "autonomous.mjs"), "utf8");
const updatesQueueOnHold = /j\.status\s*=\s*["']policy_held["']|j\.status\s*=\s*["']held["']|transitionJob\([^)]*["']policy_held["']/.test(autoContent);
console.log(`Defect 3 (Scheduler Loop): autonomous.mjs transitions status on hold? ${updatesQueueOnHold ? "FIXED" : "REPRODUCED (Bug exists: job remains 'briefed' on hold)"}`);

// 4. Check Workday provider in ats.mjs
const atsContent = fs.readFileSync(path.join(__dirname, "ats.mjs"), "utf8");
const workdayHasPrepareOnly = /prepareOnly:\s*true/.test(atsContent);
console.log(`Defect 4 (Workday Strategy): ats.mjs defines prepareOnly for Workday? ${workdayHasPrepareOnly ? "FIXED" : "REPRODUCED (Workday unverified/incomplete)"}`);

console.log("============================================\n");
