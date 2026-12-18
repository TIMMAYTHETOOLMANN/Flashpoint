#!/usr/bin/env python3
"""
notify_toast.py — Native Windows Toast & Sound Notification Helper.
"""
import os
import sys
import tempfile
import subprocess
from xml.sax.saxutils import escape as xml_escape

try:
    import winsound
except ImportError:
    winsound = None

def send_toast(title: str, message: str, sound_type: str = "asterisk"):
    if winsound:
        try:
            if sound_type == "hand" and hasattr(winsound, "MB_ICONHAND"):
                winsound.MessageBeep(winsound.MB_ICONHAND)
            elif sound_type == "exclamation":
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            elif sound_type == "asterisk":
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            else:
                winsound.MessageBeep(winsound.MB_OK)
        except Exception:
            pass

    safe_title = xml_escape(str(title))
    safe_message = xml_escape(str(message))

    ps_content = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null

$xml = @"
<toast>
    <visual>
        <binding template="ToastGeneric">
            <text>{safe_title}</text>
            <text>{safe_message}</text>
        </binding>
    </visual>
</toast>
"@

$toastXml = New-Object Windows.Data.Xml.Dom.XmlDocument
$toastXml.LoadXml($xml)
$toast = [Windows.UI.Notifications.ToastNotification]::new($toastXml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("FLASHPOINT").Show($toast)
"""
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as f:
        f.write(ps_content)
        tmp_name = f.name

    try:
        subprocess.run(["powershell", "-ExecutionPolicy", "Bypass", "-File", tmp_name], capture_output=True, text=True)
    finally:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)

if __name__ == "__main__":
    t = sys.argv[1] if len(sys.argv) > 1 else "FLASHPOINT"
    m = sys.argv[2] if len(sys.argv) > 2 else "Notification"
    s = sys.argv[3] if len(sys.argv) > 3 else "asterisk"
    send_toast(t, m, s)
    print("Toast dispatched.")
