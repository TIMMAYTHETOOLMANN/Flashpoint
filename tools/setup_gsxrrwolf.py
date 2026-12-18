import sys, os, imaplib, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools.account_engine import DPAPIVault

email_addr = "gsxrrwolf@gmail.com"
app_pw = "lbtaubueuhnnaowg"
workday_pw = "Codeinput84!"

print("[*] Testing IMAP SSL connection to imap.gmail.com for", email_addr)
try:
    m = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=10)
    res, auth_data = m.login(email_addr, app_pw)
    print("[+] IMAP Auth OK:", res)
    status, count = m.select("INBOX", readonly=True)
    print(f"[+] INBOX Selected: {status}, Total messages: {count[0].decode()}")
    m.logout()
except Exception as e:
    print("[-] IMAP Auth Failed:", e)
    sys.exit(1)

# 2. Update email.json
email_json_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "jobagent", "state", "email.json")
try:
    with open(email_json_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
except Exception:
    cfg = {}

sec = cfg.setdefault("secondary_accounts", [])
# Remove existing gsxrrwolf if any
sec = [x for x in sec if x.get("user") != email_addr]
sec.append({
    "user": email_addr,
    "pass": app_pw,
    "host": "imap.gmail.com",
    "port": 993,
    "smtp_host": "smtp.gmail.com",
    "smtp_port": 465,
    "type": "nike_dedicated"
})
cfg["secondary_accounts"] = sec
with open(email_json_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2)
print("[+] Updated jobagent/state/email.json")

# 3. Update vault.enc
v = DPAPIVault()
data = v.load()
tenants = data.setdefault("tenants", {})

for key in ["nike.wd1.myworkdayjobs.com", "nike.wd1.myworkdayjobs.com/nke"]:
    tenants[key] = {
        "tenant_key": key,
        "domain": "nike.wd1.myworkdayjobs.com",
        "site_slug": "nke",
        "email": email_addr,
        "password": workday_pw,
        "created_at": "2026-11-24T18:40:00Z",
        "rotated_at": "2026-11-24T18:40:00Z",
        "ats": "workday"
    }

email_dict = data.setdefault("email", {})
email_dict[email_addr] = {
    "app_password": app_pw,
    "imap_host": "imap.gmail.com",
    "imap_port": 993
}

v.save(data)
print("[+] Updated DPAPIVault tenants and email config for", email_addr)
