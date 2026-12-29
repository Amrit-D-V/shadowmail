"""
Turns one raw email into what the page shows: its details, its attachments and a safe copy of its HTML.
"""

import base64
import email
import email.policy
import re
import time
from email.utils import mktime_tz, parsedate_tz

from checks import footprint, header_check
from email_client import decode_mime_words
from insights import split_address
from trackers import clean_email

EMAIL_HEAD = """<!DOCTYPE html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<base target="_blank"><style>
:root { color-scheme: light; background: #fff; }
body { margin: 20px 24px; color: #1b1e23; font: 15px/1.55 system-ui, sans-serif; overflow-wrap: break-word; }
img { max-width: 100% !important; height: auto; }
@media (max-width: 640px) { body { margin: 14px 16px; } table, td, div { max-width: 100% !important; } }
pre { white-space: pre-wrap; }
blockquote { margin: 12px 0; padding-left: 12px; border-left: 3px solid #dfe2e7; }
</style>
"""


def part_text(part) -> str:
    payload = part.get_payload(decode=True) or b""
    try:
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    except LookupError:  # unknown charset name
        return payload.decode("utf-8", errors="replace")


# text is only filled when there is no HTML
def split_email(raw: bytes):
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    legacy = email.message_from_bytes(raw)  # its header access never raises on malformed mail
    html = text = ""
    try:
        if part := msg.get_body(preferencelist=("html",)):
            html = part_text(part)
        if not html.strip() and (part := msg.get_body(preferencelist=("plain",))):
            text = part_text(part)
    except Exception:  # malformed mail: take whatever text it has
        text = "\n".join(part_text(p) for p in legacy.walk() if p.get_content_type() == "text/plain" and not p.get_filename())
        if not text.strip():
            html = next((part_text(p) for p in legacy.walk() if p.get_content_type() == "text/html"), "")

    attachments = []
    for part in legacy.walk():
        if part.is_multipart() or not part.get_filename():
            continue
        cid = (part.get("Content-ID") or "").strip("<> ")
        if cid and f"cid:{cid}" in html:
            continue  # a picture already shown inside the email
        attachments.append((" ".join(decode_mime_words(part.get_filename()).split()), part))
    return legacy, html, text, attachments


def email_details(raw: bytes, judge=None, provider="google.com", me="", images_shown=False) -> dict:
    msg, html, text, attachments = split_email(raw)
    original = html
    html, trackers = clean_email(html)
    own = me and split_address(msg.get("From"))[1] == me and not msg.get("Authentication-Results")
    sent = parsedate_tz(str(msg.get("Date") or ""))
    return {
        "trust": judge(msg, mktime_tz(sent) if sent else int(time.time())) if judge else None,
        "from": decode_mime_words(msg.get("From")) or "(Unknown sender)",
        "to": decode_mime_words(msg.get("To")),
        "cc": decode_mime_words(msg.get("Cc")),
        "subject": " ".join(decode_mime_words(msg.get("Subject")).split()) or "(No subject)",
        "date": decode_mime_words(msg.get("Date")),
        "html": bool(html.strip()),
        "trackers": trackers,
        "headers": None if own else header_check(msg, provider),  # your own sent mail was never checked
        "footprint": footprint(msg, original, html, trackers, images_shown),
        "remote_images": bool(re.search(r"""(?:src|background)\s*=\s*["']?\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//""",
                                        html, re.I)),
        "text": re.sub(r"\n\s*\n\s*\n+", "\n\n", text.replace("\r\n", "\n")).strip(),
        "attachments": [{"name": name, "size": len(part.get_payload(decode=True) or b"")}
                        for name, part in attachments],
    }


# Shown in a sandboxed frame. EMAIL_CSP in web_app.py is what makes it safe
def email_page(raw: bytes) -> bytes:
    msg, html, _, _ = split_email(raw)
    html, _ = clean_email(html)  # trackers stay out even when images are shown
    for part in msg.walk():
        cid = (part.get("Content-ID") or "").strip("<> ")
        if cid and part.get_content_maintype() == "image" and f"cid:{cid}" in html:
            data = base64.b64encode(part.get_payload(decode=True) or b"").decode()
            html = html.replace(f"cid:{cid}", f"data:{part.get_content_type()};base64,{data}")
    return (EMAIL_HEAD + html).encode("utf-8", errors="replace")
