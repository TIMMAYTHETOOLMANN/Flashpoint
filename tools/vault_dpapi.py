#!/usr/bin/env python3
"""
vault_dpapi.py — Encrypted Local Credential Vault & Domain Policy Engine (FLASHPOINT v4.0).

Security Design:
  - Stores ONLY a 32-byte AES-256 master key in Windows Credential Manager via `keyring`
    (User-scope DPAPI; 88 UTF-16 bytes << 2,560-byte CRED_MAX_CREDENTIAL_BLOB_SIZE limit).
  - Encrypts `jobagent/state/vault.enc` with AES-256-GCM + fresh 96-bit nonce per write.
  - Generates unique 20-char enterprise-compliant passwords per ATS tenant excluding all
    substrings of applicant name, initials, email local-part, or employer host.
  - Enforces a hard domain denylist blocking automated account creation on social platforms.

Dependencies:
  pip install keyring cryptography
"""
import base64
import json
import os
import re
import secrets
import string
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import keyring
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"
VAULT_PATH = STATE_DIR / "vault.enc"

KEYRING_SERVICE = "FLASHPOINT_V4_MASTER_KEY"
KEYRING_USER = "aes256_gcm_vault_key"
VAULT_AAD = b"flashpoint-v4-vault-aead"

HARD_DENY_DOMAINS = (
    "linkedin.com",
    "indeed.com",
    "glassdoor.com",
    "ziprecruiter.com",
    "monster.com",
    "dice.com",
)

ALLOWED_ACCOUNT_HOST_SUFFIXES = (
    ".myworkdayjobs.com",
    ".myworkdaysite.com",
    ".tal.net",
    ".taleo.net",
    ".icims.com",
    ".applicantpro.com",
    ".successfactors.com",
    ".successfactors.eu",
    "auth.tesla.com",
    "tesla.com",
)

def normalize_tenant_key(url_or_domain: str) -> Tuple[str, str, str]:
    """Return (tenant_key, host, site_slug) scoped per Workday career site."""
    raw = url_or_domain.strip()
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]

    site_slug = ""
    if "myworkdayjobs.com" in host or "myworkdaysite.com" in host:
        idx = 1 if (parts and re.match(r"^[a-z]{2}-[A-Z]{2}$", parts[0])) else 0
        if idx < len(parts) and parts[idx].lower() not in ("wday", "job", "login"):
            site_slug = parts[idx]
    tenant_key = f"{host}/{site_slug}" if site_slug else host
    return tenant_key.lower(), host, site_slug

def is_account_creation_allowed(url_or_domain: str) -> Tuple[bool, str]:
    """Enforce hard domain policy before any automated signup or login."""
    _, host, _ = normalize_tenant_key(url_or_domain)
    if not host:
        return False, "INVALID_DOMAIN"
    for denied in HARD_DENY_DOMAINS:
        if host == denied or host.endswith("." + denied):
            return False, f"HARD_POLICY_DENY:{denied}"
    for allowed in ALLOWED_ACCOUNT_HOST_SUFFIXES:
        if host == allowed.lstrip(".") or host.endswith(allowed):
            return True, "ALLOWED_ATS_TENANT"
    return False, f"UNVERIFIED_ACCOUNT_DOMAIN:{host}"

def generate_enterprise_password(
    length: int = 20,
    forbidden_tokens: Optional[Tuple[str, ...]] = None,
) -> str:
    """
    Generate a cryptographically random password meeting strict enterprise rules:
    >=3 uppercase, >=3 lowercase, >=3 digits, >=3 safe special chars, and zero overlap
    with candidate name, initials, email local-part, or tenant host.
    """
    specials = "!@#$%^&*"
    alphabet = string.ascii_letters + string.digits + specials
    banned = [t.lower() for t in (forbidden_tokens or ()) if t and len(t) >= 2]

    for _ in range(100):
        chars = (
            [secrets.choice(string.ascii_uppercase) for _ in range(3)]
            + [secrets.choice(string.ascii_lowercase) for _ in range(3)]
            + [secrets.choice(string.digits) for _ in range(3)]
            + [secrets.choice(specials) for _ in range(3)]
            + [secrets.choice(alphabet) for _ in range(max(0, length - 12))]
        )
        secrets.SystemRandom().shuffle(chars)
        pw = "".join(chars)
        low = pw.lower()
        if any(b in low for b in banned):
            continue
        return pw
    raise RuntimeError("Failed to generate policy-compliant password")

SESSION_PATH = STATE_DIR / "session_state.enc"
SESSION_AAD = b"flashpoint-v4-session-aead"

class DPAPIVault:
    def __init__(self, vault_path: Path = VAULT_PATH):
        self.vault_path = Path(vault_path)
        self._key = self._load_or_create_master_key()

    def _load_or_create_master_key(self) -> bytes:
        encoded = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        if encoded:
            raw = base64.b64decode(encoded.encode("ascii"))
            if len(raw) == 32:
                return raw
        key = os.urandom(32)
        keyring.set_password(KEYRING_SERVICE, KEYRING_USER, base64.b64encode(key).decode("ascii"))
        return key

    def load(self) -> Dict[str, Any]:
        if not self.vault_path.exists():
            return {"version": 4, "tenants": {}, "email": {}, "sessions": {}}
        blob = self.vault_path.read_bytes()
        if len(blob) < 28:
            raise ValueError("Corrupted vault.enc: file too short")
        nonce, ciphertext = blob[:12], blob[12:]
        plaintext = AESGCM(self._key).decrypt(nonce, ciphertext, VAULT_AAD)
        return json.loads(plaintext.decode("utf-8"))

    def save(self, data: Dict[str, Any]) -> None:
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        nonce = os.urandom(12)
        plaintext = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        ciphertext = AESGCM(self._key).encrypt(nonce, plaintext, VAULT_AAD)
        tmp = self.vault_path.with_suffix(".enc.tmp")
        with open(tmp, "wb") as f:
            f.write(nonce + ciphertext)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.vault_path)

    def save_session_state(self, session_data: Dict[str, Any]) -> None:
        SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
        nonce = os.urandom(12)
        plaintext = json.dumps(session_data, indent=2, ensure_ascii=False).encode("utf-8")
        ciphertext = AESGCM(self._key).encrypt(nonce, plaintext, SESSION_AAD)
        tmp = SESSION_PATH.with_suffix(".enc.tmp")
        with open(tmp, "wb") as f:
            f.write(nonce + ciphertext)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, SESSION_PATH)

    def load_session_state(self) -> Dict[str, Any]:
        if not SESSION_PATH.exists():
            return {}
        blob = SESSION_PATH.read_bytes()
        if len(blob) < 28:
            return {}
        nonce, ciphertext = blob[:12], blob[12:]
        try:
            plaintext = AESGCM(self._key).decrypt(nonce, ciphertext, SESSION_AAD)
            return json.loads(plaintext.decode("utf-8"))
        except Exception:
            return {}

    def get_or_provision_tenant_creds(
        self, url_or_domain: str, applicant: Dict[str, str]
    ) -> Dict[str, Any]:
        """
        Retrieve isolated tenant credentials or provision a unique password and
        persist it BEFORE form submission so crashes never orphan an account.
        """
        tenant_key, host, site_slug = normalize_tenant_key(url_or_domain)
        email = applicant.get("email", "")
        first = applicant.get("first", "")
        last = applicant.get("last", "")
        if not email:
            raise ValueError("Applicant email missing; load from ajaas/data/profile.json")

        vault = self.load()
        tenants = vault.setdefault("tenants", {})
        rec = tenants.get(tenant_key) or tenants.get(host)

        if not rec or not rec.get("password"):
            initials = (first[:1] + last[:1]).lower()
            local_part = email.split("@")[0]
            pw = generate_enterprise_password(
                length=20,
                forbidden_tokens=(first, last, initials, local_part, host.split(".")[0]),
            )
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            rec = {
                "tenant_key": tenant_key,
                "domain": host,
                "site_slug": site_slug,
                "email": email,
                "password": pw,
                "created_at": now,
                "rotated_at": now,
            }
            tenants[tenant_key] = rec
            self.save(vault)

        return {
            "tenant_key": tenant_key,
            "domain": host,
            "site_slug": site_slug,
            "email": rec["email"],
            "password": rec["password"],
            "first_name": first,
            "last_name": last,
        }

    def list_public_status(self) -> list:
        """Safe projection for GUI: NEVER returns plaintext passwords or hints."""
        vault = self.load()
        return [
            {
                "tenant_key": k,
                "domain": v.get("domain", ""),
                "email": v.get("email", ""),
                "rotated_at": v.get("rotated_at", ""),
                "has_secret": bool(v.get("password")),
            }
            for k, v in vault.get("tenants", {}).items()
        ]

if __name__ == "__main__":
    if "--self-test" in sys.argv:
        ok, reason = is_account_creation_allowed("https://www.linkedin.com/jobs/view/123")
        assert not ok and "HARD_POLICY_DENY" in reason
        ok2, _ = is_account_creation_allowed("https://blueorigin.wd5.myworkdayjobs.com/BlueOrigin")
        assert ok2
        test_vault_path = STATE_DIR / "_selftest_vault.enc"
        if test_vault_path.exists():
            test_vault_path.unlink()
        v = DPAPIVault(test_vault_path)
        creds = v.get_or_provision_tenant_creds(
            "https://intel.wd1.myworkdayjobs.com/en-US/External/job/123",
            {"email": "candidate@example.com", "first": "Alex", "last": "Morgan"},
        )
        assert len(creds["password"]) == 20
        assert "am" not in creds["password"].lower()
        assert "alex" not in creds["password"].lower()
        public = v.list_public_status()
        assert "password" not in json.dumps(public)
        test_vault_path.unlink()
        print("[vault_dpapi] SELF-TEST PASSED (DPAPI + AES-256-GCM + Policy Matrix)")
