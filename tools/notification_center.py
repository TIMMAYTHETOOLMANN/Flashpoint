#!/usr/bin/env python3
"""
notification_center.py — Centralized Notification Management for FLASHPOINT v3.0.

Provides Python-level access to read, append, query unread notifications,
and mark notifications as read in `jobagent/state/notifications.json`.
"""
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTIFICATIONS_PATH = ROOT / "jobagent" / "state" / "notifications.json"


def load_notifications():
    if not NOTIFICATIONS_PATH.exists():
        return {"version": 1, "notifications": []}
    try:
        return json.loads(NOTIFICATIONS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "notifications": []}


def save_notifications(data):
    NOTIFICATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(NOTIFICATIONS_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, str(NOTIFICATIONS_PATH))


def get_unread_count():
    data = load_notifications()
    return sum(1 for n in data.get("notifications", []) if not n.get("read", False))


def add_notification(notif):
    data = load_notifications()
    notifications = data.get("notifications", [])
    if "id" not in notif:
        notif["id"] = f"notif_{int(time.time() * 1000)}"
    if "createdAt" not in notif:
        notif["createdAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if "read" not in notif:
        notif["read"] = False
    notifications.insert(0, notif)
    data["notifications"] = notifications
    save_notifications(data)
    return notif["id"]


def mark_as_read(notif_id):
    data = load_notifications()
    notifications = data.get("notifications", [])
    found = False
    for n in notifications:
        if n.get("id") == notif_id or notif_id == "all":
            n["read"] = True
            found = True
    if found:
        save_notifications(data)
    return found
