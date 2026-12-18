import fs from "node:fs";
import path from "node:path";
import { preflight } from "./submit.mjs";

const ROOT = process.cwd();
let pass = 0, fail = 0;
const check = (n, ok, d = "") => { if (ok) { pass++; console.log(`  PASS  ${n}${d ? `  (${d})` : ""}`); } else { fail++; console.log(`  FAIL  ${n}${d ? `  (${d})` : ""}`); } };

const GOOD_APPLICANT = {
  name: "Timothy Roessel",
  email: "timothyroessel@gmail.com",
  phone: "(503) 484-0864",
};

console.log("\n=== 1. REAL documents + REAL applicant must PASS ===");
const real = preflight({
  resumePath: path.join(ROOT, "Timothy_Roessel_Resume.pdf"),
  coverLetterPath: path.join(ROOT, "Timothy_Roessel_Cover_Letter.pdf"),
  applicant: GOOD_APPLICANT,
});
console.log(`    violations: ${real.violations.length}`);
real.violations.forEach((v) => console.log(`      - ${v}`));
check("real submission passes preflight", real.ok, real.violations.slice(0, 3).join(" | ") || "clean");

console.log("\n=== 2. A poisoned resume MUST be blocked ===");
const tmp = path.join(ROOT, "_guardtest");
fs.mkdirSync(tmp, { recursive: true });
const badHtml = path.join(tmp, "bad.html");
fs.writeFileSync(badHtml, `<html><body><h1>Timothy Roessel</h1><p>email@example.com</p></body></html>`);
const badPdf = path.join(tmp, "bad.pdf");
fs.writeFileSync(badPdf, "%PDF-1.4 fake email@example.com");
const poisoned = preflight({
  resumePath: badPdf,
  coverLetterPath: null,
  applicant: GOOD_APPLICANT,
});
console.log(`    violations: ${poisoned.violations.length}`);
poisoned.violations.forEach((v) => console.log(`      - ${v}`));
check("poisoned resume blocked", !poisoned.ok);
check("names the offending value", poisoned.violations.some((v) => /example\.com/i.test(v)));

console.log("\n=== 3. Placeholder applicant payload MUST be blocked ===");
for (const [label, applicant] of [
  ["example.com email", { name: "Timothy Roessel", email: "email@example.com", phone: "(503) 484-0864" }],
  ["empty email", { name: "Timothy Roessel", email: "", phone: "(503) 484-0864" }],
  ["placeholder name", { name: "John Doe", email: "timothyroessel@gmail.com", phone: "(503) 484-0864" }],
  ["fake 555 number", { name: "Timothy Roessel", email: "timothyroessel@gmail.com", phone: "555-123-4567" }],
  ["your_email token", { name: "Timothy Roessel", email: "your_email@gmail.com", phone: "(503) 484-0864" }],
]) {
  const r = preflight({ resumePath: null, coverLetterPath: null, applicant });
  check(`blocked: ${label}`, !r.ok, r.violations[0]?.slice(0, 70) || "NOT BLOCKED");
}

fs.rmSync(tmp, { recursive: true, force: true });
console.log(`\n${pass} passed, ${fail} failed\n`);
process.exit(fail === 0 ? 0 : 1);
