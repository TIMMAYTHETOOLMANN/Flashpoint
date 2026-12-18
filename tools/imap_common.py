#!/usr/bin/env python3
"""
imap_common.py — Shared IMAP, MIME, and Monitored Account Helpers for FLASHPOINT v4.2.

Centralizes:
  - Credential loading across Primary (DPAPIVault) and Secondary (email.json) accounts
  - Transient-error IMAP SSL connection with exponential backoff vs loud Auth failure
  - Immutable IMAP UID search/fetch helpers (eliminates sequence-number drift across folders)
  - RFC 2047 header decoding, Message-ID normalization, and safe body text extraction
"""
import email
import email.message
import email.utils
import imaplib
import json
import re
import socket
import time
from email.header import decode_header
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"
EMAIL_CONFIG_PATH = STATE_DIR / "email.json"

DEFAULT_RETRY_BACKOFF = (1.0, 3.0, 7.0)
IMAP_TRANSIENT_ERRORS = (imaplib.IMAP4.abort, socket.timeout, TimeoutError, ConnectionError, OSError, EOFError)


class IMAPAuthError(RuntimeError):
    """Raised when Gmail rejects IMAP credentials (permanent failure — do not retry)."""


def load_monitored_accounts() -> List[Dict[str, Any]]:
    """Return all configured email accounts (Primary DPAPI + Secondary email.json), deduplicated."""
    accounts: List[Dict[str, Any]] = []
    seen_users: Set[str] = set()

    # 1. Primary from Windows DPAPI Vault
    try:
        from vault_dpapi import DPAPIVault
        vault = DPAPIVault()
        vdata = vault.load()
        ev = vdata.get("email", {})
        user = (ev.get("smtp", {}).get("user") or "").strip()
        passwd = ev.get("smtp", {}).get("pass") or ""
        if user and passwd and passwd != "[REDACTED_DPAPI_VAULT]":
            accounts.append({
                "user": user,
                "pass": passwd,
                "host": ev.get("imap", {}).get("host", "imap.gmail.com"),
                "port": int(ev.get("imap", {}).get("port", 993)),
                "label": "Primary",
                "is_primary": True,
            })
            seen_users.add(user.lower())
    except Exception:
        pass

    # 2. Fallback primary + secondary_accounts from email.json
    if EMAIL_CONFIG_PATH.exists():
        try:
            cfg = json.loads(EMAIL_CONFIG_PATH.read_text(encoding="utf-8"))
            p_user = (cfg.get("smtp", {}).get("user") or "").strip()
            p_pass = cfg.get("smtp", {}).get("pass") or ""
            if p_user and p_pass and p_pass != "[REDACTED_DPAPI_VAULT]" and p_user.lower() not in seen_users:
                accounts.append({
                    "user": p_user,
                    "pass": p_pass,
                    "host": cfg.get("imap", {}).get("host", "imap.gmail.com"),
                    "port": int(cfg.get("imap", {}).get("port", 993)),
                    "label": "Primary" if not accounts else "secondary",
                    "is_primary": not accounts,
                })
                seen_users.add(p_user.lower())

            for sec in cfg.get("secondary_accounts", []):
                s_user = (sec.get("user") or "").strip()
                s_pass = sec.get("pass") or ""
                if s_user and s_pass and s_user.lower() not in seen_users:
                    accounts.append({
                        "user": s_user,
                        "pass": s_pass,
                        "host": sec.get("host", "imap.gmail.com"),
                        "port": int(sec.get("port", 993)),
                        "label": sec.get("type", "secondary"),
                        "is_primary": False,
                    })
                    seen_users.add(s_user.lower())
        except Exception:
            pass

    return accounts


def get_self_email_addresses() -> Set[str]:
    """Normalized set of our own monitored email addresses (to avoid self-triggered alerts)."""
    return {a["user"].strip().lower() for a in load_monitored_accounts() if a.get("user")}


def imap_connect_with_retry(
    user: str,
    password: str,
    host: str = "imap.gmail.com",
    port: int = 993,
    attempts: int = 3,
    timeout: int = 30,
) -> imaplib.IMAP4_SSL:
    """Connect and login to IMAP SSL with backoff on transient network failures."""
    last_exc: Optional[Exception] = None
    for i in range(max(1, attempts)):
        try:
            M = imaplib.IMAP4_SSL(host, port, timeout=timeout)
            M.login(user, password)
            return M
        except imaplib.IMAP4.error as exc:
            raise IMAPAuthError(f"IMAP auth rejected for {user}: {exc}") from exc
        except IMAP_TRANSIENT_ERRORS as exc:
            last_exc = exc
            if i < attempts - 1:
                delay = DEFAULT_RETRY_BACKOFF[min(i, len(DEFAULT_RETRY_BACKOFF) - 1)]
                time.sleep(delay)
    raise ConnectionError(f"IMAP connection failed for {user} after {attempts} attempt(s): {last_exc}")


def decode_mime(val: Optional[str]) -> str:
    """Decode RFC 2047 encoded email headers cleanly into UTF-8 text."""
    if not val:
        return ""
    parts: List[str] = []
    try:
        for chunk, enc in decode_header(val):
            if isinstance(chunk, bytes):
                try:
                    parts.append(chunk.decode(enc or "utf-8", errors="replace"))
                except Exception:
                    parts.append(chunk.decode("latin1", errors="replace"))
            else:
                parts.append(str(chunk))
    except Exception:
        return str(val).strip()
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def extract_email_addr(raw: Optional[str]) -> str:
    """Extract normalized lowercase email address from a header value."""
    if not raw:
        return ""
    _, addr = parseaddr(raw)
    return addr.strip().lower()


def normalize_message_id(msg_id: Optional[str]) -> str:
    """Canonical lowercase `<id>` form for stable Message-ID deduplication."""
    if not msg_id:
        return ""
    s = decode_mime(msg_id).strip().lower()
    if s and not s.startswith("<"):
        s = f"<{s}>"
    return s


def extract_body_text(msg: email.message.Message, max_chars: int = 4000) -> str:
    """Extract readable text from plain or HTML MIME message."""
    body = ""
    html_fallback = ""
    try:
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                cdispo = str(part.get("Content-Disposition") or "")
                if "attachment" in cdispo.lower():
                    continue
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                charset = part.get_content_charset() or "utf-8"
                decoded = payload.decode(charset, errors="replace")
                if ctype == "text/plain":
                    body += decoded + "\n"
                elif ctype == "text/html" and not html_fallback:
                    html_fallback = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", decoded, flags=re.S | re.I)
                    html_fallback = re.sub(r"<[^>]+>", " ", html_fallback)
        else:
            payload = msg.get_payload(decode=True)
            if payload:
                charset = msg.get_content_charset() or "utf-8"
                decoded = payload.decode(charset, errors="replace")
                if msg.get_content_type() == "text/html":
                    decoded = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", decoded, flags=re.S | re.I)
                    decoded = re.sub(r"<[^>]+>", " ", decoded)
                body = decoded
    except Exception:
        pass
    out = body or html_fallback
    return re.sub(r"\s+", " ", out).strip()[:max_chars]


def uid_search(M: imaplib.IMAP4_SSL, criteria: str) -> List[bytes]:
    """Run IMAP UID SEARCH so returned identifiers never shift on deletion/move."""
    st, data = M.uid("SEARCH", None, criteria)
    if st != "OK" or not data or not data[0]:
        return []
    return data[0].split()


def uid_fetch(
    M: imaplib.IMAP4_SSL,
    uids: List[bytes],
    fetch_spec: str,
    batch_size: int = 50,
) -> List[Tuple[str, bytes]]:
    """Fetch messages by IMAP UID in batches, returning [(uid_str, raw_bytes), ...]."""
    results: List[Tuple[str, bytes]] = []
    for i in range(0, len(uids), batch_size):
        chunk = uids[i : i + batch_size]
        chunk_str = b",".join(chunk).decode("ascii", errors="ignore")
        if not chunk_str:
            continue
        st, fetch_data = M.uid("FETCH", chunk_str, fetch_spec)
        if st != "OK" or not fetch_data:
            continue
        for item in fetch_data:
            if not isinstance(item, tuple) or len(item) < 2 or not isinstance(item[1], bytes):
                continue
            meta = item[0] if isinstance(item[0], bytes) else b""
            m = re.search(rb"\bUID\s+(\d+)", meta)
            uid_str = m.group(1).decode("ascii") if m else ""
            results.append((uid_str, item[1]))
    return results
