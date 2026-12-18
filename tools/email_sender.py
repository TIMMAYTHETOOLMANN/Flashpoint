#!/usr/bin/env python3
"""
email_sender.py — Enterprise SMTP Delivery Engine for FLASHPOINT v4.0.

Dispatches RFC 5322 multipart emails (plain text + HTML + attachments) over SMTP SSL or STARTTLS.
Supports:
  - DPAPI encrypted vault credential lookup (vault_dpapi.py)
  - RFC Message-ID generation and In-Reply-To / References header threading
  - Fail-loud requireAttachments enforcement
  - Automatic plain-text fallback derivation from HTML
  - Transient SMTP 4xx exponential backoff
  - Loud rejection of malformed JSON payloads

Protocol:
  Input: JSON payload via --payload <file> or stdin:
    {
      "to": "recipient@domain.com",
      "subject": "Email Subject",
      "text": "Plain text message",
      "html": "<p>HTML message</p>",
      "attachments": ["/path/to/file1.pdf"],
      "requireAttachments": true,
      "inReplyTo": "<parent-message-id>",
      "references": "<root-message-id> <parent-message-id>",
      "from": "Optional Sender Name <sender@domain.com>"
    }
  Output: Single line with @@SENT@@{"ok": true, "messageId": "...", ...}
"""
import argparse
import email.utils
import json
import mimetypes
import os
import re
import smtplib
import ssl
import sys
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional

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


def html_to_plain_text(html: str) -> str:
    """Derive clean plain-text fallback from HTML body."""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</div>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def get_smtp_credentials() -> Dict[str, Any]:
    """Retrieve SMTP credentials preferentially from DPAPIVault, falling back to email.json."""
    creds: Dict[str, Any] = {}
    if DPAPIVault:
        try:
            vault = DPAPIVault()
            vault_data = vault.load()
            email_vault = vault_data.get("email", {})
            if email_vault.get("smtp", {}).get("pass") and email_vault["smtp"]["pass"] != "[REDACTED_DPAPI_VAULT]":
                creds = {
                    "host": email_vault["smtp"].get("host", "smtp.gmail.com"),
                    "port": int(email_vault["smtp"].get("port", 465)),
                    "secure": bool(email_vault["smtp"].get("secure", True)),
                    "user": email_vault["smtp"].get("user", ""),
                    "pass": email_vault["smtp"].get("pass", ""),
                    "from": email_vault.get("from", ""),
                    "to": email_vault.get("to", ""),
                }
                return creds
        except Exception:
            pass

    if EMAIL_CONFIG_PATH.exists():
        try:
            cfg = json.loads(EMAIL_CONFIG_PATH.read_text(encoding="utf-8"))
            smtp_cfg = cfg.get("smtp", {})
            creds = {
                "host": smtp_cfg.get("host", "smtp.gmail.com"),
                "port": int(smtp_cfg.get("port", 465)),
                "secure": bool(smtp_cfg.get("secure", True)),
                "user": smtp_cfg.get("user", ""),
                "pass": smtp_cfg.get("pass", ""),
                "from": cfg.get("from", ""),
                "to": cfg.get("to", ""),
            }
        except Exception:
            pass

    return creds


# ─────────────────────────────────────────────────────────────────────────────
# OUTBOUND FREEZE — operator kill switch (set 2026-12-11).
#
# An unrequested/duplicate follow-up reached a recruiter inbox. Until the operator
# explicitly lifts this freeze, NO automated or agent-driven email may leave the
# system. This is checked FIRST and fails closed: if the freeze file exists, the
# send is refused regardless of approval, queue state, or caller.
#
# Lift ONLY on explicit operator instruction: delete the freeze file or run
#   python tools/outbound_freeze.py --lift
# ─────────────────────────────────────────────────────────────────────────────
FREEZE_FILE = ROOT / "jobagent" / "state" / "OUTBOUND_FREEZE.json"


def outbound_frozen() -> Dict[str, Any]:
    """Return the freeze record if outbound mail is frozen, else {}. Fail-closed on read error."""
    try:
        if FREEZE_FILE.exists():
            try:
                return json.loads(FREEZE_FILE.read_text(encoding="utf-8"))
            except Exception:
                return {"active": True, "reason": "freeze file present but unreadable"}
        return {}
    except Exception:
        # If freeze state cannot be determined, treat outbound as frozen.
        return {"active": True, "reason": "freeze state undeterminable"}


def send_email_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    frozen = outbound_frozen()
    if frozen:
        return {
            "ok": False,
            "frozen": True,
            "error": "OUTBOUND FREEZE ACTIVE — email sending is disabled by operator kill switch. "
                     "Lift with `python tools/outbound_freeze.py --lift` only on explicit approval.",
            "freeze": frozen,
        }

    smtp_creds = get_smtp_credentials()
    host = smtp_creds.get("host", "smtp.gmail.com")
    port = int(smtp_creds.get("port", 465))
    user = smtp_creds.get("user")
    password = smtp_creds.get("pass")
    use_ssl = bool(smtp_creds.get("secure", port == 465))

    if not user or not password or password == "[REDACTED_DPAPI_VAULT]":
        return {
            "ok": False,
            "error": "SMTP credentials (user, pass) missing or unconfigured in DPAPI vault/email.json",
        }

    to_addr = payload.get("to") or smtp_creds.get("to")
    if not to_addr:
        return {"ok": False, "error": "Recipient 'to' address is missing"}

    to_addr_str = ", ".join(to_addr) if isinstance(to_addr, list) else str(to_addr)
    from_addr = payload.get("from") or smtp_creds.get("from") or f"FLASHPOINT <{user}>"
    subject = payload.get("subject", "FLASHPOINT Notification")
    text_content = payload.get("text", "")
    html_content = payload.get("html")
    require_attachments = payload.get("requireAttachments", False)
    attachments = payload.get("attachments") or []

    # Derive plain text fallback if HTML is present but text is missing
    if not text_content and html_content:
        text_content = html_to_plain_text(html_content)
    if not text_content:
        text_content = "No text content."

    # Build Email Message
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr_str
    msg["Date"] = email.utils.formatdate(localtime=True)

    # Generate canonical RFC 5322 Message-ID
    msg_id = email.utils.make_msgid(domain="flashpoint.local")
    msg["Message-ID"] = msg_id

    # Handle threading headers
    in_reply_to = payload.get("inReplyTo") or payload.get("in_reply_to")
    if in_reply_to:
        msg["In-Reply-To"] = str(in_reply_to).strip()
    references = payload.get("references")
    if references:
        msg["References"] = str(references).strip()
    elif in_reply_to:
        msg["References"] = str(in_reply_to).strip()

    msg.set_content(text_content)
    if html_content:
        msg.add_alternative(html_content, subtype="html")

    # Handle Attachments with fail-loud validation
    attached_count = 0
    for att_path in attachments:
        p = Path(att_path)
        if not p.is_file():
            err = f"Attachment file not found: {p}"
            if require_attachments:
                return {"ok": False, "error": err}
            print(f"[email_sender] WARNING: {err}", file=sys.stderr)
            continue
        try:
            ctype, encoding = mimetypes.guess_type(str(p))
            if ctype is None or encoding is not None:
                ctype = "application/octet-stream"
            maintype, subtype = ctype.split("/", 1)
            file_data = p.read_bytes()
            msg.add_attachment(
                file_data,
                maintype=maintype,
                subtype=subtype,
                filename=p.name,
            )
            attached_count += 1
        except Exception as e:
            err = f"Failed to attach file {p}: {e}"
            if require_attachments:
                return {"ok": False, "error": err}
            print(f"[email_sender] WARNING: {err}", file=sys.stderr)

    # Dispatch with exponential backoff on transient SMTP 4xx errors
    max_retries = 3
    last_error = ""
    for attempt in range(max_retries):
        try:
            if use_ssl or port == 465:
                context = ssl.create_default_context()
                with smtplib.SMTP_SSL(host, port, context=context, timeout=45) as server:
                    server.login(user, password)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=45) as server:
                    server.ehlo()
                    context = ssl.create_default_context()
                    server.starttls(context=context)
                    server.ehlo()
                    server.login(user, password)
                    server.send_message(msg)

            return {
                "ok": True,
                "messageId": msg_id,
                "to": to_addr_str,
                "subject": subject,
                "attachmentsCount": attached_count,
            }
        except smtplib.SMTPResponseException as exc:
            code = exc.smtp_code
            last_error = f"SMTP error ({code}): {exc.smtp_error.decode('utf-8', errors='replace') if isinstance(exc.smtp_error, bytes) else exc.smtp_error}"
            # 4xx are transient errors (e.g. rate limit, temporary server load)
            if 400 <= code < 500 and attempt < max_retries - 1:
                sleep_sec = 2 ** (attempt + 1)
                time.sleep(sleep_sec)
                continue
            break
        except Exception as exc:
            last_error = f"SMTP delivery failure: {str(exc)}"
            if attempt < max_retries - 1 and ("timeout" in str(exc).lower() or "connection" in str(exc).lower()):
                sleep_sec = 2 ** (attempt + 1)
                time.sleep(sleep_sec)
                continue
            break

    return {"ok": False, "error": last_error}


def main():
    parser = argparse.ArgumentParser(description="Send email using FLASHPOINT configuration")
    parser.add_argument("--payload", help="Path to JSON payload file")
    args = parser.parse_args()

    payload = None
    if args.payload:
        p_path = Path(args.payload)
        if not p_path.exists():
            res = {"ok": False, "error": f"Payload file does not exist: {p_path}"}
            print(f"@@SENT@@{json.dumps(res)}", flush=True)
            sys.exit(1)
        try:
            payload = json.loads(p_path.read_text(encoding="utf-8"))
        except Exception as e:
            res = {"ok": False, "error": f"Failed to parse payload JSON from file: {e}"}
            print(f"@@SENT@@{json.dumps(res)}", flush=True)
            sys.exit(1)
    else:
        try:
            stdin_data = sys.stdin.read().strip()
            if stdin_data:
                payload = json.loads(stdin_data)
        except Exception as e:
            res = {"ok": False, "error": f"Failed to parse payload JSON from stdin: {e}"}
            print(f"@@SENT@@{json.dumps(res)}", flush=True)
            sys.exit(1)

    if not payload:
        res = {"ok": False, "error": "No JSON payload provided via --payload or stdin"}
        print(f"@@SENT@@{json.dumps(res)}", flush=True)
        sys.exit(1)

    result = send_email_payload(payload)
    print(f"@@SENT@@{json.dumps(result)}", flush=True)


if __name__ == "__main__":
    main()
