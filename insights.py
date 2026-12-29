"""
What your inbox says about who has your email address.

Keeps a small private index on this computer (senders, subjects and dates, never the text of
emails) and answers four questions from it: who has my address, who shared it, what did my
inbox look like back then, and is this sender who they say they are.
"""

import email
import imaplib
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from email.utils import getaddresses, parseaddr
from pathlib import Path

from email_client import decode_mime_words

BATCH = 400
RESCAN_SECONDS = 600
HEADERS = ("BODY.PEEK[HEADER.FIELDS (FROM REPLY-TO TO CC DELIVERED-TO SUBJECT LIST-UNSUBSCRIBE "
           "AUTHENTICATION-RESULTS)]")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS mail(id INTEGER PRIMARY KEY, validity TEXT, uid INTEGER, msgid TEXT, sender TEXT, name TEXT,
  org TEXT, subject TEXT, received INTEGER, tag TEXT, auth TEXT, bulk INTEGER, gone INTEGER, UNIQUE(validity, uid));
CREATE INDEX IF NOT EXISTS mail_sender ON mail(sender, received);
CREATE INDEX IF NOT EXISTS mail_org ON mail(org, received);
CREATE INDEX IF NOT EXISTS mail_received ON mail(received);
CREATE TABLE IF NOT EXISTS contacted(address TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS sent(validity TEXT, uid INTEGER, PRIMARY KEY(validity, uid));
CREATE TABLE IF NOT EXISTS aliases(tag TEXT PRIMARY KEY, site TEXT, created INTEGER);
"""
FREEMAIL = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.in", "yahoo.co.uk", "ymail.com", "outlook.com",
            "outlook.in", "hotmail.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com",
            "rediffmail.com", "zoho.com", "zohomail.in", "gmx.com", "gmx.de", "mail.com", "yandex.com"}
KINDS = [(kind, re.compile(pattern, re.I)) for kind, pattern in (
    ("Jobs and recruiters", r"naukri|indeed|linkedin|monster|foundit|glassdoor|instahyre|hirist|wellfound|internshala|recruit|"
                            r"talent|\bhiring\b|\bhr\b|career|\bjobs?\b|cutshort|greenhouse|lever\.co|workday|ashbyhq|hirect|upwork"),
    ("Money", r"bank|hdfc|icici|\bsbi\b|\baxis|kotak|paytm|phonepe|razorpay|paypal|stripe|zerodha|groww|insurance|"
              r"mutual ?fund|\bnsdl|\bcdsl|cred\.club|\bwise\b|visa\b|mastercard|\btax\b"),
    ("Shopping and travel", r"amazon|flipkart|myntra|ajio|meesho|shop|store|ebay|etsy|swiggy|zomato|uber|\bola|irctc|makemytrip|"
                            r"airbnb|booking|goibibo|indigo|airline|hotel|nykaa|bigbasket|blinkit|zepto|\bikea"),
    ("Social and entertainment", r"facebook|instagram|twitter|\bx\.com|reddit|quora|pinterest|discord|telegram|youtube|netflix|"
                                 r"spotify|hotstar|medium\.com|tiktok|snapchat|twitch|steam|epicgames|playstation"),
    ("Tech and work tools", r"github|gitlab|google|microsoft|\baws|amazonaws|atlassian|jira|slack|notion|figma|vercel|netlify|"
                            r"docker|openai|anthropic|cloud|digitalocean|heroku|mongodb|redhat|adobe|zoom|\bdev\b|\bapi\b|npm|"
                            r"hugging|asana|canva|grammarly|wetransfer|envato|sentry|codepen|dribbble|fireflies|stackoverflow|supabase|firebase|hosting|domain"),
)]
BRANDS = ("paypal", "google", "microsoft", "apple", "amazon", "netflix", "facebook", "instagram", "linkedin", "whatsapp", "hdfc",
          "icici", "kotak", "paytm", "phonepe", "flipkart", "razorpay", "github", "dropbox", "adobe")


# mail.shop.co.in -> shop.co.in
def base_domain(domain: str) -> str:
    parts = domain.lower().strip(". ").split(".")
    shared = len(parts) > 2 and len(parts[-1]) == 2 and re.fullmatch(r"com?|net|org|gov|ac|edu|nic|res|gen|firm", parts[-2])
    return ".".join(parts[-3 if shared else -2:])


def split_address(header) -> tuple:
    raw = " ".join(str(header or "").split())
    # The real address is the last one in <>. A sender can put a fake one in the name before it
    m = re.fullmatch(r"(.*)<([^<>]*)>[^<>]*", raw)
    name, address = (m[1].strip().strip('"'), m[2]) if m else parseaddr(raw)
    return " ".join(decode_mime_words(name).split()), address.lower().strip()


# The company's domain, or the full address for free mail services such as gmail.com
def org_of(address: str) -> str:
    domain = base_domain(address.rpartition("@")[2])
    return address if domain in FREEMAIL else domain


def kind_of(org: str, names: str, bulk: bool) -> str:
    if "@" in org:
        return "People"
    text = f"{org} {names}"
    return next((kind for kind, pattern in KINDS if pattern.search(text)), "Other companies" if bulk else "Direct contacts")


# you+naukri@gmail.com -> naukri
def plus_tag(header_values: list, me: str) -> str:
    user, _, domain = me.lower().partition("@")
    plain = (lambda s: s.replace(".", "")) if domain in ("gmail.com", "googlemail.com") else (lambda s: s)
    for _, address in getaddresses([str(v) for v in header_values]):
        local, _, host = address.lower().partition("@")
        base, plus, tag = local.partition("+")
        if plus and tag and host == domain and plain(base) == plain(user):
            return tag
    return ""


def provider_of(imap_host: str) -> str:
    domain = base_domain(imap_host)
    return "google.com" if domain in ("gmail.com", "googlemail.com") else domain


def provider_result(msg, provider: str) -> str:
    # Only the topmost can be the provider's. A sender can write others, so they prove nothing
    top = " ".join(str((msg.get_all("Authentication-Results") or [""])[0]).split())
    return top if base_domain(re.split(r"[;\s]", top)[0]) == provider else ""


def auth_result(msg, provider: str = "google.com") -> str:
    top = re.sub(r"\([^()]*\)", " ", provider_result(msg, provider)).lower()
    if m := re.search(r"\bdmarc=(\w+)", top):
        if m[1] in ("pass", "fail"):
            return m[1]
    return ""


# paypa1.com -> paypal
def lookalike(domain: str, trusted=()) -> str:
    label = base_domain(domain).split(".")[0]
    def flat(s):
        return s.replace("rn", "m").replace("vv", "w").translate(str.maketrans("01358", "olesb")).replace("-", "")
    for known in (*BRANDS, *trusted):
        if len(known) >= 5 and label != known and flat(label) == flat(known):
            return known
    return ""


def fake_name(name: str, domain: str, verified: bool) -> str:
    m = re.search(r"[\w.+-]+@([\w-]+\.[\w.-]+)", name)
    if not m or base_domain(m[1]) == domain:
        return ""
    # Services such as Google Docs really do write "someone@example.com (via Google Docs)"
    return "" if verified and domain in {f"{brand}.com" for brand in BRANDS} else m[0]


# Judges whether the sender is who they claim to be, not whether you want the email
def trust_score(msg, history: dict, provider: str = "google.com") -> dict:
    name, address = split_address(msg.get("From"))
    domain = base_domain(address.rpartition("@")[2])
    label = domain.split(".")[0]
    score, reasons, danger = 50, [], False

    def add(points, text, checked=False):
        nonlocal score
        score += points
        # checked: the header check on an open email already says this
        reasons.append({"good": points > 0, "text": text, "checked": checked})

    auth = auth_result(msg, provider)
    if auth == "pass":
        add(20, f"Your mail provider confirmed it really came from {domain}", True)
    elif auth == "fail":
        add(-40, f"It failed your mail provider's check that it came from {domain}", True)
        danger = True
    else:
        add(-5, "Your mail provider could not confirm where it came from", True)

    if history.get("replied"):
        add(30, "You have written to them before.")
    before = history.get("before", 0)
    if before >= 5 and history.get("since_days", 0) >= 30:
        add(20, f"{before:,} earlier emails from them")
    elif before:
        add(5, f"{before:,} earlier email{'' if before == 1 else 's'} from them")
    elif history.get("ready") and not history.get("replied"):
        add(-5, "This is their first email to you.")
    familiar = history.get("replied") or before >= 5

    if shown := fake_name(name, domain, auth == "pass"):
        add(-40, f"The name shows a different address ({shown}) from the real one", True)
        danger = True
    if copied := lookalike(domain):
        add(-45, f"{domain} looks like an imitation of {copied}", True)
        danger = True
    elif domain.startswith("xn--") or ".xn--" in domain:
        add(-20, "The address uses look-alike or non-English letters")
    brand = next((b for b in BRANDS if re.search(rf"\b{b}\b", name, re.I)), None)
    if brand and brand not in label and not familiar:
        add(-25, f"The name mentions {brand.capitalize()}, but the address is at {domain}")
    reply_to = split_address(msg.get("Reply-To"))[1]
    if "@" in reply_to and base_domain(reply_to.rpartition("@")[2]) != domain and not familiar:
        add(-10, f"Replies would go somewhere else: {reply_to}", True)

    score = max(0, min(100, score))
    if danger and not (history.get("replied") and auth == "pass"):
        score = min(score, 30)
    level = "careful" if score < 40 else "trusted" if score >= 75 else "unknown"
    return {"score": score, "level": level, "reasons": reasons}


def day(timestamp) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%d %b %Y") if timestamp else ""


class Insights:
    def __init__(self, path: Path, webmail, address: str, provider: str = "google.com"):
        self.path, self.webmail, self.address = Path(path), webmail, address.lower()
        self.provider = provider
        self.lock = threading.RLock()
        self.scan_lock = threading.Lock()
        self.progress = {"running": False, "done": 0, "total": 0, "error": ""}
        self.epoch = 0  # goes up when the data is deleted, so a scan in progress stops
        self.db = None
        if self.path.exists():
            self._open()

    # --- storage

    def _open(self):
        with self.lock:
            if self.db is None:
                os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))  # only you can read it
                os.chmod(self.path, 0o600)
                self.db = sqlite3.connect(self.path, check_same_thread=False)
                self.db.row_factory = sqlite3.Row
                self.db.executescript(SCHEMA)

    def rows(self, sql, *args) -> list:
        with self.lock:
            return self.db.execute(sql, args).fetchall() if self.db else []

    def _write(self, epoch, sql, rows):
        with self.lock:
            if self.db is None or epoch != self.epoch:
                raise InterruptedError
            with self.db:
                self.db.executemany(sql, rows)

    def _meta(self, key):
        found = self.rows("SELECT value FROM meta WHERE key=?", key)
        return found[0][0] if found else None

    def delete(self):
        with self.lock:
            self.epoch += 1
            if self.db:
                self.db.close()
                self.db = None
            for suffix in ("", "-journal"):
                Path(f"{self.path}{suffix}").unlink(missing_ok=True)

    def status(self) -> dict:
        scanned = self._meta("scanned")
        return {**self.progress, "enabled": self.db is not None, "scanned": int(scanned) if scanned else None,
                "emails": self.rows("SELECT count(*) FROM mail")[0][0] if self.db else 0, "address": self.address}

    # --- scanning

    def start(self):
        self._open()
        if not self.scan_lock.locked():
            threading.Thread(target=self.scan, daemon=True).start()

    def keep_updated(self):
        def loop():
            while True:
                if self.db is not None:
                    self.scan()
                time.sleep(RESCAN_SECONDS)
        threading.Thread(target=loop, daemon=True).start()

    def scan(self):
        if not self.scan_lock.acquire(blocking=False):
            return
        try:
            epoch = self.epoch
            self.progress = {"running": True, "done": 0, "total": 0, "error": ""}
            self._scan_inbox(epoch)
            self._scan_sent(epoch)
            self._write(epoch, "INSERT OR REPLACE INTO meta VALUES('scanned', ?)", [(str(int(time.time())),)])
        except InterruptedError:
            pass
        except (imaplib.IMAP4.error, OSError, ValueError, sqlite3.Error) as e:
            self.progress["error"] = f"The scan stopped: {e}"
        finally:
            self.progress["running"] = False
            self.scan_lock.release()

    def _scan_inbox(self, epoch):
        validity, uids = self.webmail.folder_uids("INBOX")
        # A new validity means the server renumbered everything; keep only what is already gone
        self._write(epoch, "DELETE FROM mail WHERE validity<>? AND gone IS NULL", [(validity,)])
        known = {r[0] for r in self.rows("SELECT uid FROM mail WHERE validity=? AND gone IS NULL", validity)}
        now = int(time.time())
        self._write(epoch, "UPDATE mail SET gone=? WHERE validity=? AND uid=?",
                    [(now, validity, uid) for uid in known - set(uids)])
        todo = sorted(set(uids) - known, reverse=True)
        self.progress["total"] = len(todo)
        for i in range(0, len(todo), BATCH):
            rows = [self._mail_row(validity, *item) for item in self.webmail.fetch_headers("INBOX", todo[i:i + BATCH], HEADERS)]
            self._write(epoch, "INSERT OR REPLACE INTO mail(validity,uid,msgid,sender,name,org,subject,received,tag,auth,bulk,gone) "
                               "VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)", rows)
            self.progress["done"] += len(todo[i:i + BATCH])

    def _mail_row(self, validity, uid, msgid, received, raw):
        msg = email.message_from_bytes(raw)
        name, sender = split_address(msg.get("From"))
        recipients = [v for key in ("Delivered-To", "To", "Cc") for v in msg.get_all(key, [])]
        subject = " ".join(decode_mime_words(msg.get("Subject")).split())
        return (validity, uid, msgid, sender, name, org_of(sender) if "@" in sender else "(unknown)", subject, received,
                plus_tag(recipients, self.address), auth_result(msg, self.provider), int(bool(msg.get("List-Unsubscribe"))))

    def _scan_sent(self, epoch):
        folder = self.webmail.special_folder("Sent")
        if not folder:
            return
        validity, uids = self.webmail.folder_uids(folder)
        known = {r[0] for r in self.rows("SELECT uid FROM sent WHERE validity=?", validity)}
        todo = sorted(set(uids) - known, reverse=True)
        self.progress["total"] += len(todo)
        for i in range(0, len(todo), BATCH):
            chunk, found = todo[i:i + BATCH], set()
            for _, _, _, raw in self.webmail.fetch_headers(folder, chunk, "BODY.PEEK[HEADER.FIELDS (TO CC)]"):
                msg = email.message_from_bytes(raw)
                values = [str(v) for key in ("To", "Cc") for v in msg.get_all(key, [])]
                found |= {(a.lower(),) for _, a in getaddresses(values) if "@" in a}
            self._write(epoch, "INSERT OR IGNORE INTO contacted VALUES(?)", found)
            self._write(epoch, "INSERT OR IGNORE INTO sent VALUES(?,?)", [(validity, uid) for uid in chunk])
            self.progress["done"] += len(chunk)

    # --- trust

    def trust(self, msg, received: int):
        address = split_address(msg.get("From"))[1]
        if address == self.address and auth_result(msg, self.provider) != "fail":
            return None  # your own sent mail
        history = {"ready": bool(self._meta("scanned"))}
        if self.db and address:
            count, first = self.rows("SELECT count(*), min(received) FROM mail WHERE sender=? AND received<?", address, received)[0]
            history.update(before=count, since_days=(received - first) // 86400 if first else 0,
                           replied=bool(self.rows("SELECT 1 FROM contacted WHERE address=?", address)))
        return trust_score(msg, history, self.provider)

    # --- who has my address

    def senders(self) -> list:
        leaks = {o for a in self.aliases() for o in a["leaks"]}
        names = {}
        for org, name, count in self.rows("SELECT org, name, count(*) FROM mail WHERE name<>'' GROUP BY org, name ORDER BY count(*)"):
            names.setdefault(org, []).append(name)  # most used last
        out = []
        for r in self.rows("SELECT org, count(*) n, min(received) first, max(received) last, max(bulk) bulk, "
                           "sum(auth='fail') failed FROM mail GROUP BY org ORDER BY n DESC"):
            known = names.get(r["org"], [])
            out.append({"org": r["org"], "name": known[-1] if "@" in r["org"] and known else r["org"], "count": r["n"],
                        "first": r["first"], "last": r["last"], "kind": kind_of(r["org"], " ".join(known[-5:]), bool(r["bulk"])),
                        "leak": r["org"] in leaks, "failed": r["failed"]})
        return out

    def company(self, org: str) -> dict:
        addresses = self.rows("SELECT sender, count(*) n FROM mail WHERE org=? GROUP BY sender ORDER BY n DESC", org)
        if not addresses:
            raise ValueError("No emails from them are in the index.")
        total, first, last = self.rows("SELECT count(*), min(received), max(received) FROM mail WHERE org=?", org)[0]
        used = [r[0] for r in self.rows("SELECT DISTINCT tag FROM mail WHERE org=? AND tag<>''", org)]
        return {"org": org, "count": total, "first": first, "last": last, "you_wrote": bool(self.rows(
                    "SELECT 1 FROM contacted JOIN mail ON address=sender WHERE org=? LIMIT 1", org)),
                "addresses": [{"address": r[0], "count": r[1]} for r in addresses[:50]],
                "sent_to": [self._alias_address(t) for t in used],
                "recent": [self._entry(r) for r in self.rows("SELECT * FROM mail WHERE org=? ORDER BY received DESC LIMIT 25", org)]}

    def report(self, org: str) -> str:
        c = self.company(org)
        used = self.address if not c["sent_to"] else ", ".join(c["sent_to"])
        leaks = [a for a in self.aliases() if org in a["leaks"]]
        lines = [f"EMAIL EVIDENCE REPORT: {org}", f"Made by ShadowMail on {day(time.time())} from the mailbox {self.address}", "",
                 "SUMMARY", f"Emails received: {c['count']:,}", f"First: {day(c['first'])}", f"Latest: {day(c['last'])}",
                 f"You have written to them: {'yes' if c['you_wrote'] else 'no record of it'}", ""]
        for a in leaks:
            lines += ["POSSIBLE SHARING", f"{a['address']} was made for {a['site']}, but {org} has written to it.",
                      "This suggests the address was passed on. It does not prove who did it.", ""]
        lines += ["ADDRESSES THEY SEND FROM", *(f"  {a['address']}  ({a['count']:,})" for a in c["addresses"]), "",
                  "EMAILS (date received | sent by | sender check | subject)"]
        for r in self.rows("SELECT * FROM mail WHERE org=? ORDER BY received DESC LIMIT 1000", org):
            stamp = datetime.fromtimestamp(r["received"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            lines.append(f"  {stamp} | {r['sender']} | {r['auth'] or 'not checked'} | {r['subject']}")
        if c["count"] > 1000:
            lines.append(f"  ... and {c['count'] - 1000:,} older emails")
        lines += ["", "LETTER YOU CAN SEND (check it first; this is not legal advice)", "",
                  f"To the privacy or data protection contact at {org},", "",
                  f"You have sent {c['count']:,} email{'' if c['count'] == 1 else 's'} to {used} since {day(c['first'])}.",
                  "Under the data protection law that applies to me, please:",
                  "  1. Tell me what personal data you hold about me and where you got my email address.",
                  "  2. Tell me who you have shared it with.",
                  "  3. Stop using it for marketing.",
                  "  4. Delete it, unless you must keep it by law, and tell me if so.", "",
                  "Please confirm in writing once this is done.", ""]
        return "\n".join(lines)

    # --- burner addresses

    def _alias_address(self, tag: str) -> str:
        user, _, domain = self.address.partition("@")
        return f"{user}+{tag}@{domain}"

    def add_alias(self, site: str) -> dict:
        site = re.sub(r"^(?:https?://)?(?:www\.)?", "", site.strip().lower()).split("/")[0]
        if not re.fullmatch(r"[a-z0-9][a-z0-9 .-]{0,60}", site):
            raise ValueError("Enter a website or company name, such as naukri.com.")
        self._open()
        label = base_domain(site).split(".")[0] if "." in site else site
        # The random end stops anyone from guessing the address, so mail to it means it was passed on
        tag = f"{re.sub(r'[^a-z0-9]', '', label)[:20]}-{''.join(secrets.choice('abcdefghjkmnpqrstuvwxyz23456789') for _ in range(4))}"
        with self.lock, self.db:
            self.db.execute("INSERT INTO aliases VALUES(?,?,?)", (tag, site, int(time.time())))
        return {"address": self._alias_address(tag), "tag": tag, "site": site}

    def remove_alias(self, tag: str):
        with self.lock:
            if self.db:
                with self.db:
                    self.db.execute("DELETE FROM aliases WHERE tag=?", (tag,))

    def aliases(self) -> list:
        made = {r["tag"]: r for r in self.rows("SELECT * FROM aliases")}
        writers = {}
        for tag, org, count in self.rows("SELECT tag, org, count(*) FROM mail WHERE tag<>'' GROUP BY tag, org ORDER BY count(*) DESC"):
            writers.setdefault(tag, []).append({"org": org, "count": count})
        out = []
        for tag in {**made, **writers}:
            site = made[tag]["site"] if tag in made else tag
            label = re.sub(r"[^a-z0-9]", "", base_domain(site).split(".")[0] if "." in site else site.lower())
            def same(org):
                other = re.sub(r"[^a-z0-9]", "", org.rpartition("@")[2].split(".")[0])
                return bool(label and other) and (label in other or (len(other) >= 4 and other in label))
            senders = writers.get(tag, [])
            out.append({"tag": tag, "address": self._alias_address(tag), "site": site, "made_here": tag in made,
                        "created": made[tag]["created"] if tag in made else None, "senders": senders,
                        # Without a site we can't say who was meant to have it
                        "leaks": [s["org"] for s in senders if not same(s["org"])] if tag in made else []})
        return sorted(out, key=lambda a: (not a["leaks"], -(a["created"] or 0), a["tag"]))

    # --- timeline

    @staticmethod
    def _entry(r) -> dict:
        return {"id": r["id"], "from": r["name"] or r["sender"], "address": r["sender"], "subject": r["subject"] or "(No subject)",
                "received": r["received"], "gone": r["gone"]}

    def timeline(self, at: int, offset: int = 0) -> dict:
        where = "received<=? AND (gone IS NULL OR gone>?)"
        total, gone = self.rows(f"SELECT count(*), count(gone) FROM mail WHERE {where}", at, at)[0] if self.db else (0, 0)
        first = self.rows("SELECT min(received) FROM mail")
        started = self.rows("SELECT min(gone) FROM mail")
        return {"at": at, "total": total, "gone": gone, "first": first[0][0] if first else None,
                "earliest_removal": started[0][0] if started else None,
                "emails": [self._entry(r) for r in self.rows(
                    f"SELECT * FROM mail WHERE {where} ORDER BY received DESC, uid DESC LIMIT 100 OFFSET ?", at, at, offset)]}

    def locate(self, row_id: int) -> dict:
        found = self.rows("SELECT * FROM mail WHERE id=?", row_id)
        if not found:
            raise ValueError("That email is not in the index.")
        r = found[0]
        if r["gone"] is None:
            return {"folder": "INBOX", "uid": r["uid"]}
        archive = self.webmail.special_folder("All mail")
        uid = self.webmail.find_message(archive, r["msgid"]) if archive and r["msgid"] else None
        if uid:
            return {"folder": archive, "uid": uid}
        raise ValueError("This email was deleted from your mailbox. ShadowMail kept only its sender, subject and date.")
