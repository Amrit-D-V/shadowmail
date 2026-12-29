"""
Talks to your mail server (IMAP): lists folders and emails, searches, and fetches one email.

Everything here only reads. Folders are opened read-only and emails are fetched with
BODY.PEEK, which leaves them unread.
"""

import base64
import email
import html as html_lib
import imaplib
import re
import threading
import time
from collections import OrderedDict
from datetime import date, timedelta

from email_client import Config, connect, decode_mime_words
from message import part_text

PAGE_SIZE = 50  # emails per page of the list
CACHED_EMAILS = 10  # opened emails kept in memory, so reopening one is instant
TRUST_HEADERS = "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT REPLY-TO AUTHENTICATION-RESULTS)]"
LIST_HEADERS = ("BODY.PEEK[HEADER.FIELDS "
                "(FROM SUBJECT CONTENT-TYPE CONTENT-TRANSFER-ENCODING CONTENT-DISPOSITION)]")
# Gmail sorts newsletters, promotions, alerts and other automatic mail into these categories
PEOPLE_ONLY = "-category:promotions -category:updates -category:social -category:forums"
PREVIEW_BYTES = 8192  # how much of each email to read for its preview line
PREVIEW_CHARS = 160
# Folders the mail server marks with a special purpose, in sidebar order
SPECIAL_FOLDERS = {"\\Flagged": "Starred", "\\Important": "Important", "\\Sent": "Sent", "\\Drafts": "Drafts",
                   "\\All": "All mail", "\\Junk": "Spam", "\\Trash": "Trash"}


# --- Searching

def build_query(params: dict) -> str:
    parts = []
    if text := params.get("q", "").strip():
        parts.append(text)
    if sender := re.sub(r'[(){}"]', " ", params.get("from", "")).strip():
        parts.append(f"from:({sender})")
    try:
        after = date.fromisoformat(params["after"]) if params.get("after") else None
        before = date.fromisoformat(params["before"]) if params.get("before") else None
    except ValueError:
        raise ValueError("That date isn't valid.")
    if after and before and after > before:
        raise ValueError("The start date is after the end date.")
    if after:
        parts.append(f"after:{after:%Y/%m/%d}")
    if before:
        parts.append(f"before:{before + timedelta(days=1):%Y/%m/%d}")  # Gmail's before: is exclusive
    if params.get("unread") == "1":
        parts.append("is:unread")
    if params.get("attachment") == "1":
        parts.append("has:attachment")
    return " ".join(parts)


# --- Reading the server's replies

# IMAP has its own encoding for non-English folder names (modified UTF-7)
def decode_folder_name(name: str) -> str:
    def decode(m):
        if not m[1]:
            return "&"
        return base64.b64decode(m[1].replace(",", "/") + "=" * (-len(m[1]) % 4)).decode("utf-16-be")
    try:
        return re.sub(r"&([^-]*)-", decode, name)
    except ValueError:
        return name


def parse_folders(data: list) -> list:
    order = ["Inbox", *SPECIAL_FOLDERS.values()]
    out = []
    for item in data or []:
        literal = isinstance(item, tuple)  # unusual names arrive separately
        m = re.match(rb'\(([^)]*)\) (?:"(?:\\.|[^"\\])*"|NIL) (.+)$', item[0] if literal else item or b"", re.S)
        if not m:
            continue
        flags = m[1].decode("ascii", "replace").split()
        if any(f.lower() in ("\\noselect", "\\nonexistent") for f in flags):
            continue
        folder = (item[1] if literal else m[2]).decode("utf-8", "replace")
        if not literal and folder.startswith('"'):
            folder = re.sub(r"\\(.)", r"\1", folder[1:-1])
        special = "Inbox" if folder.upper() == "INBOX" else next((SPECIAL_FOLDERS[f] for f in flags if f in SPECIAL_FOLDERS), None)
        out.append({"id": folder, "name": special or decode_folder_name(folder), "label": not special})
    return sorted(out, key=lambda f: (f["label"], 0 if f["label"] else order.index(f["name"]), f["name"].lower()))


# raw is cut off after PREVIEW_BYTES, so its last tag or character may be incomplete
def make_preview(raw: bytes) -> str:
    plain = rich = ""
    for part in email.message_from_bytes(raw).walk():
        if part.is_multipart() or part.get_filename():
            continue
        if part.get_content_type() == "text/plain":
            plain = plain or part_text(part)
        elif part.get_content_type() == "text/html":
            rich = rich or part_text(part)
    text = plain
    if not text.strip():
        # The end may be missing, so an unclosed tag runs to the end of the text
        text = re.sub(r"<!--.*?(?:-->|$)", " ", rich, flags=re.S)
        text = re.sub(r"<(style|script|head|title)\b.*?(?:</\1\s*>|$)", " ", text, flags=re.S | re.I)
        text = html_lib.unescape(re.sub(r"<[^>]*(?:>|$)", " ", text))
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub("[\u00ad\u034f\u200b-\u200f\u2060\ufeff\ufffd]", "", text)  # invisible filler and cut characters
    return " ".join(text.split())[:PREVIEW_CHARS]


def received_time(meta: bytes) -> int:
    parsed = imaplib.Internaldate2tuple(meta)
    return int(time.mktime(parsed)) if parsed else 0


def parse_list(data: list, judge=None) -> list:
    groups = []  # one per email: [everything but the contents, headers, body start]
    for item in data:
        meta = item[0] if isinstance(item, tuple) else item
        if not isinstance(meta, bytes):
            continue
        if re.match(rb"\d+ \(", meta):
            groups.append([b"", b"", b""])
        if not groups:
            continue
        groups[-1][0] += meta
        if isinstance(item, tuple):
            groups[-1][2 if re.search(rb"BODY\[TEXT\]\S* \{\d+\}$", meta) else 1] = item[1]
    out = []
    for meta, headers, body in groups:
        uid = re.search(rb"\bUID (\d+)", meta)
        if not uid or not headers:
            continue
        flags = re.search(rb"FLAGS \(([^)]*)\)", meta)
        received = re.search(rb'INTERNALDATE "([^"]+)"', meta)
        msg = email.message_from_bytes(headers)
        out.append({
            "uid": int(uid.group(1)),
            "unread": b"\\Seen" not in (flags.group(1) if flags else b""),
            "from": decode_mime_words(msg.get("From")) or "(Unknown sender)",
            "subject": " ".join(decode_mime_words(msg.get("Subject")).split()) or "(No subject)",
            "date": received.group(1).decode().strip() if received else "",
            "preview": make_preview(headers + body) if body else "",
            "trust": judge(msg, received_time(meta)) if judge else None,
        })
    return sorted(out, key=lambda e: -e["uid"])


# --- The connection

class WebMail:
    def __init__(self, config: Config):
        self.config = config
        self.lock = threading.Lock()
        self.mail = None
        self.folders = []
        self.judge = None  # scores how much each sender in a list can be trusted
        self.opened = None  # the folder open on the connection
        self.cache = OrderedDict()  # recently opened emails, in memory only

    def _run(self, action):
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.mail is None:
                        self.mail = connect(self.config)
                        self.opened = None
                        self._load_folders(self.mail)
                    return action(self.mail)
                except (imaplib.IMAP4.abort, OSError):  # idle connections get closed by the server
                    if self.mail is not None:
                        try:
                            self.mail.shutdown()
                        except Exception:
                            pass
                    self.mail = None
                    if attempt == 2:
                        raise

    def _load_folders(self, mail):
        status, data = mail.list()
        if status != "OK":
            raise ValueError("Could not load your folders.")
        self.folders = parse_folders(data)

    # refresh=False skips the round trip if the folder is already open
    def _select(self, mail, folder: str, refresh: bool = True) -> dict:
        # Only names the server gave us are ever sent back to it
        def find():
            return next((f for f in self.folders if f["id"] == folder), None)
        if not find():
            self._load_folders(mail)  # it may be a new label
        found = find()
        if not found:
            raise ValueError("That folder is no longer there.")
        if self.opened == folder and not refresh:
            return found
        self.opened = None
        name = folder.replace("\\", "\\\\").replace('"', '\\"')
        status, data = mail.select(f'"{name}"', readonly=True)
        if status != "OK":
            raise ValueError(f"Could not open the folder {found['name']}.")
        self.opened = folder
        self.total = int(data[0] or 0)
        return found

    # Searching from the Inbox covers all mail
    def _open_view(self, mail, query: str, folder: str, refresh: bool = True) -> dict:
        if query and "gmail" not in self.config.imap_host.lower():
            raise ValueError("Search and filters need a Gmail account.")
        if query and folder == "INBOX":
            folder = next((f["id"] for f in self.folders if f["name"] == "All mail" and not f["label"]), folder)
        return self._select(mail, folder, refresh)

    def _people_only(self, query: str, folder: str, people: bool):
        applies = people and folder == "INBOX" and "gmail" in self.config.imap_host.lower()
        return (f"{query} {PEOPLE_ONLY}".strip() if applies else query), applies

    @staticmethod
    def _search(mail, query: str, after_uid: int = 0) -> list:
        criteria = ["UID", f"{after_uid + 1}:*"] if after_uid else []
        if query:
            # Sent as a literal, so quotes and non-English text need no escaping
            mail.literal = query.encode("utf-8")
            status, data = mail.uid("SEARCH", "CHARSET", "UTF-8", *criteria, "X-GM-RAW")
        else:
            status, data = mail.uid("SEARCH", *(criteria or ["ALL"]))
        if status != "OK":
            raise ValueError("Gmail could not run that search.")
        # "n:*" always includes the newest email, even when it is older than n
        return sorted(u for u in map(int, (data[0] or b"").split()) if u > after_uid)

    # Logs in early. If it fails, the first request fails too and shows the reason
    def warm_up(self):
        try:
            self._run(lambda mail: None)
        except Exception:
            pass

    def list_folders(self) -> list:
        def action(mail):
            self._load_folders(mail)
            return self.folders

        return self._run(action)

    def count_new(self, query: str, folder: str, after_uid: int, people: bool = False) -> int:
        search, _ = self._people_only(query, folder, people)

        def action(mail):
            self._open_view(mail, query, folder)
            return len(self._search(mail, search, after_uid))

        return self._run(action)

    def list(self, query: str, folder: str = "INBOX", before_uid: int = 0, people: bool = False) -> dict:
        search, people = self._people_only(query, folder, people)

        def action(mail):
            opened = self._open_view(mail, query, folder, refresh=not before_uid)
            parts = f"(UID FLAGS INTERNALDATE {TRUST_HEADERS})"
            status, data = "OK", []
            if search or before_uid:
                uids = self._search(mail, search)
                total, newest = len(uids), uids[-1] if uids else 0
                if before_uid:
                    uids = [u for u in uids if u < before_uid]
                more = len(uids) > PAGE_SIZE
                if uids:
                    status, data = mail.uid("FETCH", ",".join(map(str, uids[-PAGE_SIZE:])), parts)
            else:
                # The newest emails are simply the last ones in the folder, so no search is needed
                total, more = self.total, self.total > PAGE_SIZE
                if total:
                    status, data = mail.fetch(f"{max(1, total - PAGE_SIZE + 1)}:{total}", parts)
            if status != "OK":
                raise ValueError("Could not load the email list.")
            emails = parse_list(data, self.judge)
            if not (search or before_uid):
                newest = emails[0]["uid"] if emails else 0
            return {"folder": opened["id"], "folder_name": opened["name"], "total": total, "newest": newest,
                    "people": people, "emails": emails, "next": emails[-1]["uid"] if more and emails else None}

        return self._run(action)

    # Slower than the list itself, so the page asks for them afterwards
    def previews(self, folder: str, uids) -> dict:
        def action(mail):
            self._select(mail, folder, refresh=False)
            # PEEK leaves the emails unread in Gmail
            status, data = mail.uid("FETCH", ",".join(map(str, uids)),
                                    f"(UID {LIST_HEADERS} BODY.PEEK[TEXT]<0.{PREVIEW_BYTES}>)")
            if status != "OK":
                raise ValueError("Could not load the previews.")
            return {e["uid"]: e["preview"] for e in parse_list(data)}

        return self._run(action)

    # What the insights index needs

    def special_folder(self, name: str):
        return self._run(lambda mail: next((f["id"] for f in self.folders if f["name"] == name and not f["label"]), None))

    # UIDs only mean the same email while the validity is unchanged
    def folder_uids(self, folder: str) -> tuple:
        def action(mail):
            self._select(mail, folder)
            validity = (mail.response("UIDVALIDITY")[1] or [b""])[0] or b""
            return validity.decode(), self._search(mail, "")

        return self._run(action)

    def fetch_headers(self, folder: str, uids, headers: str) -> list:
        gmail = "gmail" in self.config.imap_host.lower()

        def action(mail):
            self._select(mail, folder, refresh=False)
            status, data = mail.uid("FETCH", ",".join(map(str, uids)),
                                    f"(UID INTERNALDATE {'X-GM-MSGID ' if gmail else ''}{headers})")
            if status != "OK":
                raise ValueError("Could not read the email headers.")
            out = []
            for item in data:
                if isinstance(item, tuple) and (uid := re.search(rb"\bUID (\d+)", item[0])):
                    msgid = re.search(rb"X-GM-MSGID (\d+)", item[0])
                    out.append((int(uid[1]), msgid[1].decode() if msgid else "", received_time(item[0]), item[1]))
            return out

        return self._run(action)

    def find_message(self, folder: str, msgid: str):
        def action(mail):
            self._select(mail, folder)
            status, data = mail.uid("SEARCH", "X-GM-MSGID", str(int(msgid)))
            found = (data[0] or b"").split() if status == "OK" else []
            return int(found[0]) if found else None

        return self._run(action)

    def read(self, folder: str, uid: int) -> bytes:
        key = (folder, uid)

        def action(mail):
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            raw = None
            for refresh in (False, True):  # an email newer than the open folder needs a refresh
                self._select(mail, folder, refresh)
                # PEEK leaves the email unread in Gmail
                _, data = mail.uid("FETCH", str(uid), "(BODY.PEEK[])")
                raw = next((d[1] for d in data or [] if isinstance(d, tuple)), None)
                if raw is not None:
                    break
            if raw is None:
                raise ValueError("That email is no longer there.")
            self.cache[key] = raw
            if len(self.cache) > CACHED_EMAILS:
                self.cache.popitem(last=False)
            return raw

        return self._run(action)
