"""Read a person's Gmail directly (IMAP, Google app password kept in the macOS Keychain) and store the application
emails through gmail.record: confirmations, rejections and next steps show on that person's dashboard.

Set up once per person (the password is typed hidden, never shown or saved in the project):
    security add-generic-password -U -s kairos-gmail -a <their gmail address> -w
"""
import email
import imaplib
import re
import subprocess
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime

from engine.track import gmail

QUERY = "application OR applied OR applying OR interview OR shortlisted OR unfortunately OR assessment OR interest"


def app_password(address: str) -> str | None:
    r = subprocess.run(["security", "find-generic-password", "-s", "kairos-gmail", "-a", address, "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() or None


def _text(msg) -> str:
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_type() == "text/plain" and not part.get_filename():
            try:
                return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
            except Exception:
                continue
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_type() == "text/html":
            try:
                html = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
                return re.sub(r"<[^>]+>", " ", html)
            except Exception:
                continue
    return ""


def sync(con, address: str, days: int = 14) -> dict:
    password = app_password(address)
    if not password:
        return {"skipped": f"no Gmail app password in Keychain for {address}"}
    box = imaplib.IMAP4_SSL("imap.gmail.com")
    box.login(address, password.replace(" ", ""))
    box.select('"[Gmail]/All Mail"', readonly=True)
    _, data = box.search(None, "X-GM-RAW", f'"newer_than:{days}d ({QUERY})"')
    items = []
    for num in (data[0].split() if data and data[0] else [])[-300:]:
        _, parts = box.fetch(num, "(X-GM-THRID BODY.PEEK[])")
        meta = parts[0][0].decode() if parts and parts[0] else ""
        raw = parts[0][1] if parts and parts[0] else b""
        thrid = re.search(r"X-GM-THRID (\d+)", meta)
        msg = email.message_from_bytes(raw)
        try:
            when = parsedate_to_datetime(msg["Date"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        tid = int(thrid.group(1)) if thrid else 0
        items.append({
            "thread_id": format(tid, "x") if tid else msg.get("Message-ID", num.decode()),
            "date": when,
            "sender": str(make_header(decode_header(msg.get("From", "")))),
            "subject": str(make_header(decode_header(msg.get("Subject", "")))),
            "snippet": re.sub(r"\s+", " ", _text(msg))[:400],
            "url": f"https://mail.google.com/mail/?authuser={address}#all/thread-f:{tid}" if tid else None,
        })
    box.logout()
    return {"read": len(items), **gmail.record(con, items)}
