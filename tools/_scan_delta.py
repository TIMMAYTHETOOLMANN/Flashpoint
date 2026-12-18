import glob
import json
from collections import Counter

pre = sorted(glob.glob("jobagent/state/_forensic_pre_*.json"))[-1]
a = json.load(open(pre, encoding="utf-8"))
b = json.load(open("jobagent/state/forensic_status.json", encoding="utf-8"))

da = Counter(j["status"] for j in a["jobs"])
db = Counter(j["status"] for j in b["jobs"])

print("scan:", b["scanTimestamp"][:19], "| evaluated:", b["totalMessagesEvaluated"],
      "| matched:", b["totalMatchedMessages"])
print()
print("STATUS".ljust(24) + "BEFORE".rjust(8) + "AFTER".rjust(8) + "DELTA".rjust(8))
print("-" * 48)
for k in sorted(set(da) | set(db), key=lambda x: -(db.get(x, 0))):
    d = db.get(k, 0) - da.get(k, 0)
    mark = ("%+d" % d) if d else ""
    print(k.ljust(24) + str(da.get(k, 0)).rjust(8) + str(db.get(k, 0)).rjust(8) + mark.rjust(8))

print()
print("KPI CHANGES")
changed = False
for key in ("totalSubmitted", "totalInterviews", "totalAssessments", "totalFollowedUpHuman",
            "totalBounces", "totalRejections", "staleOver14Days", "churningActive"):
    ka, kb = a["kpis"].get(key), b["kpis"].get(key)
    if ka != kb:
        changed = True
        print("  " + key.ljust(22) + str(ka) + " -> " + str(kb))
if not changed:
    print("  (none)")
