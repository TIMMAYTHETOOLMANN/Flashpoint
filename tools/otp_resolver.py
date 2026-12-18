#!/usr/bin/env python3
"""
otp_resolver.py — Autonomous Inbound 2FA & Verification Code Resolver for Job Portals (FLASHPOINT v4.0).

Connects to candidate email (Gmail IMAP SSL) using DPAPI encrypted vault credentials
(tools/vault_dpapi.py) or legacy email.json to autonomously intercept verification codes,
segmented OTP tokens, and email activation hyperlinks generated during candidate account
registration (Workday, Tesla, Taleo, Greenhouse, iCIMS, etc.).

Features:
  - DPAPI encrypted vault credential resolution (never plaintext on disk)
  - Intercepts 4 to 8 digit OTP codes (including 8-box Greenhouse tokens)
  - Dedicated fetch_verification_link() resolving Workday/Taleo activation URLs
  - HTML anchor extraction (<a href="...">) and plain-text URL decoding
  - Domain and sender matching with configurable lookback
"""
import email
import imaplib
import json
import os
import re
import sys
import time
from email.header import decode_header
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
EMAIL_CONFIG_PATH = ROOT / "jobagent" / "state" / "email.json"

sys.path.insert(0, str(ROOT / "tools"))
try:
    from vault_dpapi import DPAPIVault
except ImportError:
    DPAPIVault = None


def decode_str(s: Any) -> str:
    if not s:
        return ""
    decoded_list = decode_header(str(s))
    parts = []
    for text, encoding in decoded_list:
        if isinstance(text, bytes):
            try:
                parts.append(text.decode(encoding or "utf-8", errors="replace"))
            except Exception:
                parts.append(text.decode("latin-1", errors="replace"))
        else:
            parts.append(str(text))
    return "".join(parts)


def extract_otp_and_link(subject: str, body: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Extract verification code or activation URL from email subject and body.
    Returns (code, url).
    """
    text = f"{subject}\n{body}"
    code: Optional[str] = None
    url: Optional[str] = None

    # Common patterns for OTP codes (Greenhouse 8-box codes can be numeric OR 8-char alphanumeric):
    patterns = [
        r"(?:verification|security|confirmation|one-time|login|auth|passcode|code)\s*(?:is|code|token)?\s*[:#\-]?\s*([0-9]{4,8})\b",
        r"\b([0-9]{6,8})\b",
        r"(?:security|verification)\s*code[^\n]{0,80}?[:\s]\s*([A-Za-z0-9]{8})\b",
        r"<(?:h1|h2|h3|strong|b|code|p)[^>]*>\s*([A-Za-z0-9]{8})\s*</(?:h1|h2|h3|strong|b|code|p)>",
        r"\b([0-9]{4,5})\b",
    ]

    alnum_stop = {
        "password", "security", "complete", "continue", "position", "applying",
        "required", "messages", "question", "overview", "anduril1", "response",
    }
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            candidate = m.group(1)
            # Avoid matching common 4-digit years (2024, 2025, 2026) unless explicitly labeled as code
            if len(candidate) == 4 and candidate.startswith("20"):
                continue
            if not candidate.isdigit():
                if candidate.lower() in alnum_stop:
                    continue
                # Must contain at least one digit OR uppercase+lowercase mix to distinguish from plain English words
                if not (any(c.isdigit() for c in candidate) or (any(c.isupper() for c in candidate) and any(c.islower() for c in candidate))):
                    continue
            code = candidate
            break

    # Look for activation or confirmation links in HTML href or raw URLs
    link_candidates = []
    # 1. HTML href="..."
    for href in re.findall(r'href=["\'](https?://[^"\']+)["\']', text, re.IGNORECASE):
        link_candidates.append(href)

    # 2. Raw URLs
    for raw_url in re.findall(r'https?://[^\s<>"\']+', text):
        link_candidates.append(raw_url)

    # Filter and score activation links
    for cand in link_candidates:
        clean = cand.rstrip(".,)>\"'")
        low = clean.lower()
        if any(term in low for term in ("verify", "verification", "activate", "activation", "confirm", "confirmation", "validate")):
            # Exclude unsubscription / preferences links
            if any(banned in low for banned in ("unsubscribe", "preference", "opt-out")):
                continue
            url = clean
            break

    return code, url


class OTPResolver:
    def __init__(self, config_path: Path = EMAIL_CONFIG_PATH):
        self.config_path = Path(config_path)
        self.creds = self._load_credentials()

    def _load_credentials(self, account_hint: Optional[str] = None) -> Dict[str, Any]:
        """Load credentials preferentially from DPAPIVault, falling back to email.json, supporting secondary accounts."""
        target_account = (account_hint or "").strip().lower()
        if target_account and "nike" in target_account:
            target_account = "roesseltimothy@gmail.com"

        if DPAPIVault:
            try:
                vault = DPAPIVault()
                vault_data = vault.load()
                email_sec = vault_data.get("email", {})

                # If targeting a secondary account
                if target_account:
                    for sec in email_sec.get("secondary_accounts", []):
                        sec_user = str(sec.get("user", "")).lower()
                        if target_account in sec_user or sec_user in target_account:
                            pw = sec.get("pass")
                            if pw and pw != "[REDACTED_DPAPI_VAULT]":
                                return {
                                    "user": sec.get("user", ""),
                                    "pass": pw,
                                    "host": sec.get("host", "imap.gmail.com"),
                                    "port": int(sec.get("port", 993)),
                                }

                smtp_sec = email_sec.get("smtp", {})
                pw = smtp_sec.get("pass")
                if pw and pw != "[REDACTED_DPAPI_VAULT]":
                    return {
                        "user": smtp_sec.get("user", ""),
                        "pass": pw,
                        "host": smtp_sec.get("host", "smtp.gmail.com").replace("smtp.", "imap."),
                        "port": 993,
                    }
            except Exception:
                pass

        if self.config_path.exists():
            try:
                cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
                if target_account:
                    for sec in cfg.get("secondary_accounts", []):
                        sec_user = str(sec.get("user", "")).lower()
                        if target_account in sec_user or sec_user in target_account:
                            pw = sec.get("pass")
                            if pw and pw != "[REDACTED_DPAPI_VAULT]":
                                return {
                                    "user": sec.get("user", ""),
                                    "pass": pw,
                                    "host": sec.get("host", "imap.gmail.com"),
                                    "port": int(sec.get("port", 993)),
                                }

                smtp = cfg.get("smtp", {})
                pw = smtp.get("pass")
                if pw and pw != "[REDACTED_DPAPI_VAULT]":
                    return {
                        "user": smtp.get("user", ""),
                        "pass": pw,
                        "host": smtp.get("host", "smtp.gmail.com").replace("smtp.", "imap."),
                        "port": 993,
                    }
            except Exception:
                pass

        return {}

    def is_configured(self, account_hint: Optional[str] = None) -> bool:
        creds = self._load_credentials(account_hint)
        return bool(creds.get("user") and creds.get("pass"))

    def connect_imap(self, account_hint: Optional[str] = None, timeout: int = 15) -> imaplib.IMAP4_SSL:
        creds = self._load_credentials(account_hint)
        if not (creds.get("user") and creds.get("pass")):
            raise ValueError(f"Email credentials for {account_hint or 'primary'} not configured in DPAPI vault or email.json")
        user = creds["user"]
        password = creds["pass"]
        host = creds.get("host", "imap.gmail.com")
        port = int(creds.get("port", 993))

        client = imaplib.IMAP4_SSL(host, port, timeout=max(timeout, 25))
        client.login(user, password)
        self._last_msg_count = 0
        for folder in ("INBOX", '"[Gmail]/All Mail"'):
            try:
                st, sdata = client.select(folder, readonly=True)
                if st == "OK" and sdata and sdata[0]:
                    self._last_msg_count = int(sdata[0])
                    break
            except Exception:
                continue
        return client

    def fetch_recent_code(
        self,
        sender_hint: Optional[str] = None,
        lookback_seconds: int = 180,
        timeout_seconds: int = 45,
        poll_interval: float = 2.5,
        min_epoch: Optional[float] = None,
        company_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Poll inbox for verification OTP code."""
        target_account = "gsxrrwolf@gmail.com" if (sender_hint and ("nike" in str(sender_hint).lower() or "nke" in str(sender_hint).lower())) else None
        if not self.is_configured(target_account):
            return {"found": False, "reason": "No email credentials configured"}

        floor_ts = float(min_epoch) if min_epoch is not None else (time.time() - lookback_seconds)
        co_clean = str(company_hint or "").strip().lower()
        stop_words = {"inc", "llc", "corp", "the", "technologies", "industries", "space", "labs", "ai", "robotics", "systems", "group", "solutions"}
        co_words = [w for w in re.split(r"\W+", co_clean) if len(w) >= 3 and w not in stop_words]
        if not co_words and co_clean:
            co_words = [w for w in re.split(r"\W+", co_clean) if len(w) >= 2]
        if co_clean in ("xai", "x.ai"):
            co_words.extend(["xai", "x.ai", "spacexsi"])

        deadline = time.time() + timeout_seconds

        while time.time() < deadline:
            try:
                client = self.connect_imap(account_hint=target_account, timeout=25)
                try:
                    n_msgs = getattr(self, "_last_msg_count", 0) or 0
                    if n_msgs > 0:
                        start_seq = max(1, n_msgs - 19)
                        res_f, fetched = client.fetch(f"{start_seq}:{n_msgs}", "(RFC822)")
                        raw_items = [
                            item[1] for item in (fetched or [])
                            if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray))
                        ] if res_f == "OK" else []
                        for raw in reversed(raw_items):
                            msg = email.message_from_bytes(raw)
                            subj = decode_str(msg.get("Subject", ""))
                            sender = decode_str(msg.get("From", ""))
                            subj_low = subj.lower()
                            sender_low = sender.lower()
                            if "flashpoint" in subj_low:
                                continue
                            date_hdr = msg.get("Date", "")
                            try:
                                import email.utils as _eu
                                dt = _eu.parsedate_to_datetime(date_hdr) if date_hdr else None
                                if dt is not None and dt.timestamp() < floor_ts:
                                    continue
                            except Exception:
                                pass

                            hdr_blob = f"{sender_low} {subj_low}"
                            if co_words:
                                if not any(w in hdr_blob for w in co_words):
                                    continue

                            body = ""
                            if msg.is_multipart():
                                for part in msg.walk():
                                    ct = part.get_content_type()
                                    if ct in ("text/plain", "text/html"):
                                        p = part.get_payload(decode=True)
                                        if p:
                                            body += p.decode("utf-8", errors="replace") + "\n"
                            else:
                                p = msg.get_payload(decode=True)
                                if p:
                                    body = p.decode("utf-8", errors="replace")

                            combined = f"{hdr_blob} {body}".lower()
                            has_otp_kw = any(w in combined for w in ["security code", "verification code", "one-time", "passcode", "verify your"])
                            if not has_otp_kw:
                                continue
                            if sender_hint:
                                hint_clean = re.sub(r"^https?://", "", str(sender_hint)).split("/")[0].split(".")[0].lower()
                                if hint_clean and hint_clean not in combined:
                                    continue

                            code, link = extract_otp_and_link(subj, body)
                            if code:
                                return {
                                    "found": True,
                                    "code": code,
                                    "link": link,
                                    "sender": sender,
                                    "subject": subj,
                                }
                finally:
                    try:
                        client.close()
                        client.logout()
                    except Exception:
                        pass
            except Exception as exc:
                pass

            time.sleep(poll_interval)

        return {"found": False, "reason": f"Timed out after {timeout_seconds}s waiting for verification code"}

    def fetch_verification_link(
        self,
        sender_hint: Optional[str] = None,
        since_timestamp: float = 0,
        timeout_seconds: int = 60,
        poll_interval: float = 3.0,
    ) -> Dict[str, Any]:
        """Poll inbox for email verification / activation URL (Workday, Taleo, etc.)."""
        target_account = "gsxrrwolf@gmail.com" if (sender_hint and ("nike" in str(sender_hint).lower() or "nke" in str(sender_hint).lower())) else None
        if not self.is_configured(target_account):
            return {"found": False, "reason": "No email credentials configured"}

        deadline = time.time() + timeout_seconds

        while time.time() < deadline:
            try:
                client = self.connect_imap(account_hint=target_account, timeout=10)
                try:
                    n_msgs = getattr(self, "_last_msg_count", 0) or 0
                    if n_msgs > 0:
                        start_seq = max(1, n_msgs - 14)
                        res_f, fetched = client.fetch(f"{start_seq}:{n_msgs}", "(RFC822)")
                        raw_items = [
                            item[1] for item in (fetched or [])
                            if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray))
                        ] if res_f == "OK" else []
                        for raw in reversed(raw_items):
                            msg = email.message_from_bytes(raw)
                            subj = decode_str(msg.get("Subject", ""))
                            sender = decode_str(msg.get("From", ""))
                            date_hdr = msg.get("Date", "")
                            try:
                                import email.utils as _eu
                                dt = _eu.parsedate_to_datetime(date_hdr) if date_hdr else None
                                floor_ts = since_timestamp if since_timestamp and since_timestamp > 0 else (time.time() - 300)
                                if dt is not None and dt.timestamp() < floor_ts:
                                    continue
                            except Exception:
                                pass

                            body = ""
                            if msg.is_multipart():
                                for part in msg.walk():
                                    ct = part.get_content_type()
                                    if ct in ("text/plain", "text/html"):
                                        p = part.get_payload(decode=True)
                                        if p:
                                            body += p.decode("utf-8", errors="replace") + "\n"
                            else:
                                p = msg.get_payload(decode=True)
                                if p:
                                    body = p.decode("utf-8", errors="replace")

                            code, link = extract_otp_and_link(subj, body)
                            if link:
                                return {
                                    "found": True,
                                    "url": link,
                                    "sender": sender,
                                    "subject": subj,
                                }
                finally:
                    try:
                        client.close()
                        client.logout()
                    except Exception:
                        pass
            except Exception:
                pass

            time.sleep(poll_interval)

        return {"found": False, "reason": f"Timed out after {timeout_seconds}s waiting for activation link"}


if __name__ == "__main__":
    resolver = OTPResolver()
    print("[otp_resolver] FLASHPOINT OTP Resolver v4.0 initialized.")
    print(f"[otp_resolver] IMAP Configured: {resolver.is_configured()}")
    s_subj = "Complete your account registration with Workday"
    s_body = 'Please <a href="https://intel.wd1.myworkdayjobs.com/External/login/verify?token=abc123xyz">click here to verify your account</a>.'
    code, link = extract_otp_and_link(s_subj, s_body)
    print(f"[otp_resolver] Sample test: code={code}, url={link}")
    assert link == "https://intel.wd1.myworkdayjobs.com/External/login/verify?token=abc123xyz", "Link extraction failed"
    print("[otp_resolver] Self-test PASS")
