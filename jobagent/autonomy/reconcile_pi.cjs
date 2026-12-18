const fs = require('fs');
const Database = require('better-sqlite3');

const db = new Database('jobagent/state/flashpoint.db', { timeout: 10000 });

// 1. Update DB for the two confirmed PI roles
const updateStmt = db.prepare(`
  UPDATE jobs 
  SET status = 'submitted', 
      submitted_at = ?, 
      confirmation_url = ?, 
      updated_at = ?
  WHERE job_id = ?
`);

updateStmt.run(
  '2026-11-27T04:33:49.000Z',
  'gmail://message/115947',
  new Date().toISOString(),
  'physical_intelligence_673104f8'
);

updateStmt.run(
  '2026-11-27T04:34:28.000Z',
  'gmail://message/115949',
  new Date().toISOString(),
  'physical_intelligence_d3c97844'
);

console.log('Updated DB rows for PI roles.');

// 2. Update batch2_ledger.json
const ledgerPath = 'jobagent/state/batch2_ledger.json';
const ledger = JSON.parse(fs.readFileSync(ledgerPath, 'utf8'));

const existingIds = new Set(ledger.confirmed.map(c => c.id));

if (!existingIds.has('physical_intelligence_673104f8')) {
  const num = ledger.confirmed.length + 1;
  ledger.confirmed.push({
    index: 1000 + num,
    id: 'physical_intelligence_673104f8',
    company: 'Physical Intelligence',
    title: 'Robotics Software Engineer',
    location: 'San Francisco, CA',
    tier: 'CA',
    ats: 'ashby',
    track: 'robotics_ml',
    fitScore: 88,
    url: 'https://jobs.ashbyhq.com/physicalintelligence/f6bee7a7-57ae-4ec1-9276-ae3bcbdc7327/application',
    outcome: 'submitted',
    reason: 'Submission externally verified via employer confirmation email (Thank you for your application!). Proof: Ashby confirmation email.',
    confirmationEmail: {
      id: '115947',
      account: 'timothyroessel@gmail.com',
      from: 'Physical Intelligence Team <no-reply@ashbyhq.com>',
      subject: 'Thank you for your application!',
      date: 'Fri, 27 Nov 2026 04:33:49 +0000',
      messageId: '115947'
    },
    elapsedSec: 120.0,
    ts: '2026-11-27T04:33:49.000Z',
    confirmedNum: num
  });
}

if (!existingIds.has('physical_intelligence_d3c97844')) {
  const num = ledger.confirmed.length + 1;
  ledger.confirmed.push({
    index: 1000 + num,
    id: 'physical_intelligence_d3c97844',
    company: 'Physical Intelligence',
    title: 'ML Engineer, Platform',
    location: 'San Francisco, CA',
    tier: 'CA',
    ats: 'ashby',
    track: 'ai_platform',
    fitScore: 84,
    url: 'https://jobs.ashbyhq.com/physicalintelligence/14586c10-d913-43c5-8f7c-c77b5c438e4c/application',
    outcome: 'submitted',
    reason: 'Submission externally verified via employer confirmation email (Thank you for your application!). Proof: Ashby confirmation email.',
    confirmationEmail: {
      id: '115949',
      account: 'timothyroessel@gmail.com',
      from: 'Physical Intelligence Team <no-reply@ashbyhq.com>',
      subject: 'Thank you for your application!',
      date: 'Fri, 27 Nov 2026 04:34:28 +0000',
      messageId: '115949'
    },
    elapsedSec: 120.0,
    ts: '2026-11-27T04:34:28.000Z',
    confirmedNum: num
  });
}

ledger.confirmedCount = ledger.confirmed.length;
ledger.updatedAt = new Date().toISOString();
fs.writeFileSync(ledgerPath, JSON.stringify(ledger, null, 2), 'utf8');

console.log('Ledger updated. New confirmedCount:', ledger.confirmedCount);

const countSubmitted = db.prepare('SELECT count(*) as count FROM jobs WHERE status = ?').get('submitted');
console.log('Total submitted in DB:', countSubmitted.count);
db.close();
