/**
 * _test_business_days.mjs — unit test for the outreach clock.
 *
 * The operator directive: 4 business days say nothing; on the 5th business
 * day after the application was officially submitted, if no confirmation,
 * the follow-up fires. These cases pin that arithmetic against weekends and
 * US federal holidays.
 */
import { businessDaysElapsed } from "./outreach.mjs";

const cases = [
  // [submittedLocalEvening, checkAt, expectedBusinessDays, name]
  // Tue 2026-10-27 (today) -> Wed 1, Thu 2, Fri 3, Mon 4 (Sat/Sun skipped), Tue 5
  ["2026-10-27T14:00:00-07:00", "2026-10-28T09:00-07:00", 1, "next day after Tue submission"],
  ["2026-10-27T14:00:00-07:00", "2026-10-30T09:00-07:00", 3, "Friday after Tue submission"],
  ["2026-10-27T14:00:00-07:00", "2026-11-02T09:00-08:00", 4, "Monday after Tue (weekend skipped, DST shift)"],
  ["2026-10-27T14:00:00-07:00", "2026-11-03T09:00-08:00", 5, "5th business day = next Tuesday"],
  // Fri 2026-10-23 -> Mon 1, Tue 2, Wed 3, Thu 4, Fri 5
  ["2026-10-23T11:00:00-07:00", "2026-10-26T09:00-07:00", 1, "Monday after Friday submission"],
  ["2026-10-23T11:00:00-07:00", "2026-10-30T09:00-07:00", 5, "5th business day = following Friday"],
  // Sat 2026-10-24 (weekend submission) -> business clock starts Monday
  ["2026-10-24T11:00:00-07:00", "2026-10-26T09:00-07:00", 1, "weekend submission counts from Monday"],
  ["2026-10-24T11:00:00-07:00", "2026-10-31T09:00-07:00", 5, "weekend submission 5bd = following Monday"],
  // Thanksgiving week: Mon 2026-11-23 -> Tue 1, Wed 2, Thu 26 holiday skipped,
  // Fri 3, Mon 30 4, Tue 12-01 5
  ["2026-11-23T09:00:00-08:00", "2026-11-25T09:00-08:00", 2, "Thanksgiving week Wed"],
  ["2026-11-23T09:00:00-08:00", "2026-11-27T09:00-08:00", 3, "Thanksgiving Thu skipped, Fri = 3"],
  ["2026-11-23T09:00:00-08:00", "2026-11-30T09:00-08:00", 4, "Thanksgiving week: Mon 30 = 4"],
  ["2026-11-23T09:00:00-08:00", "2026-12-01T09:00-08:00", 5, "5th bd after Thanksgiving week = Tue 12-01"],
  // Same-day check = 0 elapsed
  ["2026-10-27T08:00:00-07:00", "2026-10-27T20:00:00-07:00", 0, "same day = zero"],
];

let bad = 0;
for (const [from, at, want, name] of cases) {
  const got = businessDaysElapsed(from, new Date(at));
  const ok = got === want;
  if (!ok) bad++;
  console.log(`${ok ? "ok  " : "FAIL"} ${got} (want ${want})  ${name}`);
}
console.log(bad ? `FAILURES: ${bad}` : "ALL PASS");
process.exit(bad ? 1 : 0);
