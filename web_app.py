#!/usr/bin/env python3
"""
Starts ShadowMail and answers the page's requests.

Run: python3 web_app.py   then open http://127.0.0.1:8765

How a request travels: the browser asks for an address such as /api/emails, the Handler below
calls the right part of ShadowMail (see "How the code is organised" in README.md), and sends
the answer back as JSON.
"""

import argparse
import hashlib
import imaplib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from email_client import Config
from insights import Insights, provider_of
from mailbox_reader import PAGE_SIZE, WebMail, build_query
from message import email_details, email_page, split_email

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "web" / "index.html"
PAGE_FILES = {"/insights.js": "text/javascript; charset=utf-8", "/insights.css": "text/css; charset=utf-8"}
INSIGHTS_FILE = BASE_DIR / "shadowmail.db"
# What the browser may load. The page itself: only its own files
PAGE_CSP = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
            "frame-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
# Emails are untrusted: no scripts, forms or outside content; links open in a new tab
EMAIL_CSP = ("sandbox allow-popups allow-popups-to-escape-sandbox; default-src 'none'; style-src 'unsafe-inline'; "
             "img-src data:{images}; form-action 'none'; frame-ancestors 'self'")


# webmail lists emails; reader opens them on its own connection, so neither waits for the other
def make_handler(webmail, reader, port: int, insights=None):
    images_shown = set()  # emails whose images were turned on since ShadowMail started
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Stops other websites from reaching this server through a rebound domain name
            if self.headers.get("Host") not in allowed_hosts:
                return self.reply_json(403, {"error": "Forbidden"})
            url = urlsplit(self.path)
            params = {k: v[-1] for k, v in parse_qs(url.query).items()}
            folder = params.get("folder", "INBOX")
            people = params.get("people") == "1"
            try:
                if url.path == "/":
                    self.reply(200, "text/html; charset=utf-8", INDEX_FILE.read_bytes())
                elif url.path in PAGE_FILES:
                    self.reply(200, PAGE_FILES[url.path], (BASE_DIR / "web" / url.path[1:]).read_bytes())
                elif insights and url.path.startswith("/api/insights/"):
                    self.get_insights(url.path.rpartition("/")[2], params)
                elif url.path == "/api/folders":
                    self.reply_json(200, {"folders": webmail.list_folders()})
                elif url.path == "/api/emails":
                    self.reply_json(200, webmail.list(build_query(params), folder, int(params.get("before_uid", 0)), people))
                elif url.path == "/api/previews":
                    uids = [int(u) for u in params.get("uids", "").split(",")][:PAGE_SIZE]
                    self.reply_json(200, webmail.previews(folder, uids))
                elif url.path == "/api/new":
                    count = webmail.count_new(build_query(params), folder, int(params.get("after_uid", 0)), people)
                    self.reply_json(200, {"count": count})
                elif url.path in ("/api/email", "/message", "/attachment"):
                    raw = reader.read(folder, int(params.get("uid", 0)))
                    key = hashlib.sha256(raw).digest()  # the same email can be in several folders
                    if url.path == "/api/email":
                        extra = {"judge": insights.trust, "provider": insights.provider, "me": insights.address} if insights else {}
                        self.reply_json(200, email_details(raw, images_shown=key in images_shown, **extra))
                    elif url.path == "/message":
                        if params.get("images") == "1":
                            images_shown.add(key)
                        csp = EMAIL_CSP.format(images=" https: http:" if params.get("images") == "1" else "")
                        self.reply(200, "text/html; charset=utf-8", email_page(raw), csp)
                    else:
                        self.reply_attachment(split_email(raw)[3], int(params.get("n", 0)))
                else:
                    self.reply_json(404, {"error": "Not found"})
            except (BrokenPipeError, ConnectionResetError):
                pass  # the browser moved on
            except ValueError as e:
                self.reply_json(400, {"error": str(e)})
            except (imaplib.IMAP4.error, OSError) as e:
                self.reply_json(502, {"error": f"Could not reach your mailbox: {e}"})

        def get_insights(self, name, params):
            if name == "status":
                self.reply_json(200, insights.status())
            elif name == "senders":
                self.reply_json(200, {"senders": insights.senders()})
            elif name == "company":
                self.reply_json(200, insights.company(params.get("org", "")))
            elif name == "report":
                org = params.get("org", "")
                self.reply(200, "text/plain; charset=utf-8", insights.report(org).encode("utf-8", "replace"),
                           disposition=f"attachment; filename*=UTF-8''{quote(f'evidence-{org}.txt', safe='')}")
            elif name == "aliases":
                self.reply_json(200, {"aliases": insights.aliases()})
            elif name == "timeline":
                self.reply_json(200, insights.timeline(int(params.get("at", time.time())), int(params.get("offset", 0))))
            elif name == "locate":
                self.reply_json(200, insights.locate(int(params.get("id", 0))))
            else:
                self.reply_json(404, {"error": "Not found"})

        # Changes the index on this computer, never the mailbox
        def do_POST(self):
            host = self.headers.get("Host")
            # Another website can send a POST here, but not with this page's origin
            if host not in allowed_hosts or self.headers.get("Origin") != f"http://{host}":
                return self.reply_json(403, {"error": "Forbidden"})
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size) or b"{}") if 0 <= size <= 4096 else None
                if not insights or not isinstance(body, dict):
                    raise ValueError("That request isn't valid.")
                name = urlsplit(self.path).path
                if name == "/api/insights/scan":
                    insights.start()
                    self.reply_json(200, {})
                elif name == "/api/insights/delete":
                    insights.delete()
                    self.reply_json(200, {})
                elif name == "/api/insights/alias":
                    self.reply_json(200, insights.add_alias(str(body.get("site", ""))))
                elif name == "/api/insights/alias-remove":
                    insights.remove_alias(str(body.get("tag", "")))
                    self.reply_json(200, {})
                else:
                    self.reply_json(404, {"error": "Not found"})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except ValueError as e:
                self.reply_json(400, {"error": str(e)})
            except OSError as e:
                self.reply_json(500, {"error": f"Could not save on this computer: {e}"})

        def reply_json(self, status, payload):
            self.reply(status, "application/json", json.dumps(payload).encode())

        def reply_attachment(self, attachments, n):
            if not 0 <= n < len(attachments):
                raise ValueError("That attachment is no longer there.")
            name, part = attachments[n]
            self.reply(200, "application/octet-stream", part.get_payload(decode=True) or b"",
                       disposition=f"attachment; filename*=UTF-8''{quote(name, safe='')}")

        def reply(self, status, content_type, body, csp=PAGE_CSP, disposition=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            # Without this, browsers may look up the sites an email links to before you click
            self.send_header("X-DNS-Prefetch-Control", "off")
            self.send_header("Content-Security-Policy", csp)
            if disposition:
                self.send_header("Content-Disposition", disposition)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass  # request URLs contain search terms

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Browse your email in the browser (read-only).")
    parser.add_argument("--port", type=int, default=8765)
    port = parser.parse_args().port
    config = Config(BASE_DIR)
    if not config.email_address or not config.app_password:
        raise SystemExit("[!] Email credentials not set. Add them to .env first.")
    try:
        webmail, reader = WebMail(config), WebMail(config)
        # The scan has its own connection, so it never slows down reading
        insights = Insights(INSIGHTS_FILE, WebMail(config), config.email_address, provider_of(config.imap_host))
        webmail.judge = insights.trust
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(webmail, reader, port, insights))
    except OSError as e:
        raise SystemExit(f"[!] Could not start on port {port}: {e}. Try --port 8766")
    server.daemon_threads = True
    for connection in (webmail, reader):
        threading.Thread(target=connection.warm_up, daemon=True).start()
    insights.keep_updated()
    print(f"Open http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
