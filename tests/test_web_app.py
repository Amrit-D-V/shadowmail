import http.client
import threading
import unittest
from email.message import EmailMessage
from unittest import mock

import mailbox_reader
import message
import web_app


class QueryTests(unittest.TestCase):
    def test_combines_filters(self):
        self.assertEqual(mailbox_reader.build_query({"q": '"api key"', "from": "amit", "after": "2026-12-01",
                                        "before": "2026-12-24", "unread": "1", "attachment": "1"}),
                         '"api key" from:(amit) after:2026/12/01 before:2026/12/25 is:unread has:attachment')
        self.assertEqual(mailbox_reader.build_query({}), "")

    def test_bad_dates(self):
        for p in ({"after": "nope"}, {"after": "2026-12-05", "before": "2026-12-01"}):
            with self.assertRaises(ValueError):
                mailbox_reader.build_query(p)


class ParseTests(unittest.TestCase):
    def test_list(self):
        rows = mailbox_reader.parse_list([
            (b'1 (UID 7 FLAGS (\\Seen) INTERNALDATE "24-Dec-2026 10:00:00 +0000" BODY[] {9}', b"From: A <a@x.com>\r\nSubject: Hi\r\n\r\n"), b")",
            (b"2 (UID 9 BODY[] {9}", b"From: B <b@x.com>\r\n\r\n"), b" FLAGS ())"])
        self.assertEqual([(r["uid"], r["unread"], r["subject"]) for r in rows], [(9, True, "(No subject)"), (7, False, "Hi")])

    def test_list_previews(self):
        rows = mailbox_reader.parse_list([
            (b"1 (UID 3 FLAGS () BODY[HEADER.FIELDS (FROM)] {9}", b"From: A <a@x.com>\r\nContent-Type: text/html\r\n\r\n"),
            (b" BODY[TEXT]<0> {9}", b"<style>p{}</style><p>Your &amp; order</p> https://t.co/x <a href='cut"), b")",
            (b"2 (UID 4 BODY[TEXT]<0> {9}", b"Hello\r\n  there"),
            (b" BODY[HEADER.FIELDS (FROM)] {9}", b"From: B <b@x.com>\r\n\r\n"), b" FLAGS (\\Seen))"])
        self.assertEqual([(r["uid"], r["unread"], r["preview"]) for r in rows],
                         [(4, False, "Hello there"), (3, True, "Your & order")])

    def test_preview_of_cut_off_multipart(self):
        raw = self.make()
        self.assertEqual(mailbox_reader.make_preview(raw[:raw.index(b"version") + 7]), "plain version")
        self.assertEqual(mailbox_reader.make_preview(b"Content-Type: text/html\r\n\r\n<style>p { color: red"), "")

    def test_folders(self):
        folders = mailbox_reader.parse_folders([
            b'(\\HasNoChildren) "/" "Work \\"A\\""', b'(\\HasChildren \\Noselect) "/" "[Gmail]"',
            b'(\\Junk) "/" "[Gmail]/Spam"', b'(\\Sent) "/" "[Gmail]/Sent Mail"', b'(\\HasNoChildren) "/" "INBOX"',
            (b'(\\HasNoChildren) "/" {8}', b"Caf&AOk-"), b""])
        self.assertEqual([(f["name"], f["id"], f["label"]) for f in folders], [
            ("Inbox", "INBOX", False), ("Sent", "[Gmail]/Sent Mail", False), ("Spam", "[Gmail]/Spam", False),
            ("Caf\u00e9", "Caf&AOk-", True), ('Work "A"', 'Work "A"', True)])

    def make(self):
        m = EmailMessage()
        m["Subject"] = "Hello"
        m.set_content("plain version")
        m.add_alternative("<meta http-equiv=refresh content=0><script>alert(1)</script><p>Hi <a href='https://x.com'>go</a>"
                          "<img src='cid:logo'><img src='https://t.com/p.gif'></p>", subtype="html")
        m.get_payload()[1].add_related(b"PNG", "image", "png", cid="<logo>", filename="logo.png")
        m.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="b\u00eflling.pdf")
        return m.as_bytes()

    def test_details(self):
        d = message.email_details(self.make())
        self.assertTrue(d["html"] and d["remote_images"])
        self.assertEqual(d["attachments"], [{"name": "b\u00eflling.pdf", "size": 4}])  # not the inline logo

    def test_email_page(self):
        page = message.email_page(self.make()).decode()
        self.assertIn("data:image/png;base64,UE5H", page)
        self.assertIn('target="_blank"', page)
        self.assertNotIn("<script", page)
        self.assertNotIn("http-equiv", page)

    def test_malformed_email_still_shows_its_text(self):
        for kind, expected in (("plain", (False, "Hello")), ("html", (True, ""))):
            raw = f"Subject: x\r\nContent-Type: text/{kind}\r\n\r\nHello".encode()
            with mock.patch("email.message.EmailMessage.get_body", side_effect=ValueError):
                d = message.email_details(raw)
            self.assertEqual((d["html"], d["text"]), expected)

    def test_plain_email(self):
        d = message.email_details(b"Subject: x\r\nContent-Type: text/plain; charset=nope\r\n\r\na\r\n\r\n\r\n\r\nb")
        self.assertEqual((d["html"], d["text"]), (False, "a\n\nb"))


class FakeImap:
    literal = None

    def __init__(self):
        self.selected, self.searches = [], []

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All) "/" "[Gmail]/All Mail"', b'(\\Sent) "/" "[Gmail]/Sent Mail"']

    def select(self, name, readonly=False):
        assert readonly
        self.selected.append(name)
        return "OK", [b"120"]

    def fetch(self, numbers, parts):
        first, last = map(int, numbers.split(":"))
        return self.uid("FETCH", ",".join(map(str, range(first, last + 1))), parts)

    def uid(self, cmd, *args):
        assert cmd in ("SEARCH", "FETCH")
        if cmd == "SEARCH":
            self.searches.append(args)
            if "UID" in args:  # like a real server, n:* always includes the newest
                first = int(args[args.index("UID") + 1].split(":")[0])
                return "OK", [b" ".join(b"%d" % i for i in range(min(first, 120), 121))]
            return "OK", [b" ".join(b"%d" % i for i in range(1, 121))]
        assert "BODY.PEEK" in args[1] and "BODY[" not in args[1]
        return "OK", [(b"1 (UID %s FLAGS ()" % u.encode(), b"\r\n") for u in args[0].split(",")]


class MailboxTests(unittest.TestCase):
    def setUp(self):
        class Cfg: imap_host = "imap.gmail.com"
        self.wm = mailbox_reader.WebMail(Cfg())
        self.wm.mail = self.imap = FakeImap()
        self.wm.list_folders()

    def test_pages_cover_everything_once(self):
        seen, cursor = [], 0
        while cursor is not None:
            page = self.wm.list("", "INBOX", cursor)
            seen += [e["uid"] for e in page["emails"]]
            cursor = page["next"]
        self.assertEqual(seen, list(range(120, 0, -1)))

    def test_first_page_needs_no_search(self):
        page = self.wm.list("")
        self.assertEqual((page["total"], page["newest"], page["next"]), (120, 120, 71))
        self.assertEqual(self.imap.searches, [])

    def test_reading_reuses_the_open_folder(self):
        for uid in (1, 2, 3):
            self.wm.read("INBOX", uid)
        self.wm.previews("INBOX", [4, 5])
        self.assertEqual(self.imap.selected, ['"INBOX"'])

    def test_reading_an_email_newer_than_the_open_folder(self):
        self.wm.read("INBOX", 1)
        fetch, self.imap.uid = self.imap.uid, lambda *a: fetch(*a) if len(self.imap.selected) > 1 else ("OK", [None])
        self.assertTrue(self.wm.read("INBOX", 121))

    def test_folder_choice(self):
        self.assertEqual(self.wm.list("")["folder_name"], "Inbox")
        self.assertEqual(self.wm.list("invoice")["folder_name"], "All mail")
        self.assertEqual(self.wm.list("invoice", "[Gmail]/Sent Mail")["folder_name"], "Sent")
        self.assertEqual(self.imap.selected, ['"INBOX"', '"[Gmail]/All Mail"', '"[Gmail]/Sent Mail"'])

    def test_unknown_folder_never_reaches_the_server(self):
        for name in ("Nope", 'INBOX"\r\nA1 DELETE x'):
            with self.assertRaises(ValueError):
                self.wm.list("", name)
        self.assertEqual(self.imap.selected, [])

    def test_people_only(self):
        page = self.wm.list("", "INBOX", people=True)
        self.assertEqual((page["people"], page["folder_name"], page["next"]), (True, "Inbox", 71))
        self.assertIn(b"-category:promotions", self.imap.literal)
        # Searching still covers all mail, and other folders are never filtered
        self.assertEqual(self.wm.list("invoice", "INBOX", people=True)["folder_name"], "All mail")
        self.assertTrue(self.imap.literal.startswith(b"invoice -category:"))
        self.assertFalse(self.wm.list("", "[Gmail]/Sent Mail", people=True)["people"])
        self.assertEqual(self.wm.count_new("", "INBOX", 119, people=True), 1)
        self.assertIn("X-GM-RAW", self.imap.searches[-1])

    def test_people_only_needs_gmail(self):
        self.wm.config.imap_host = "imap.example.com"
        page = self.wm.list("", "INBOX", people=True)
        self.assertEqual((page["people"], page["total"], self.imap.searches), (False, 120, []))

    def test_count_new(self):
        self.assertEqual(self.wm.count_new("", "INBOX", 117), 3)
        self.assertEqual(self.wm.count_new("", "INBOX", 120), 0)
        self.assertEqual(self.wm.count_new("invoice", "INBOX", 119), 1)
        self.assertEqual(self.imap.searches[-1], ("CHARSET", "UTF-8", "UID", "120:*", "X-GM-RAW"))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.calls = calls = []

        class Insights:
            def start(self): calls.append("scan")
            def delete(self): calls.append("delete")
            def add_alias(self, site): raise ValueError("bad site")

        self.server = web_app.ThreadingHTTPServer(("127.0.0.1", 0), None)
        self.port = self.server.server_address[1]
        self.server.RequestHandlerClass = web_app.make_handler(None, None, self.port, Insights())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, body="{}", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(c.close)
        c.request("POST", path, body, headers)
        return c.getresponse().status

    def test_only_this_page_can_change_the_index(self):
        path, own = "/api/insights/delete", f"http://127.0.0.1:{self.port}"
        self.assertEqual(self.post(path), 403)
        for origin in ("http://evil.example", "null", f"http://localhost:{self.port}"):
            self.assertEqual(self.post(path, Origin=origin), 403)
        self.assertEqual(self.post(path, Origin=own, Host="evil.example"), 403)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.post(path, Origin=own), 200)
        self.assertEqual(self.calls, ["delete"])
        for body in ("[]", "nope", "x" * 5000):
            self.assertEqual(self.post(path, body, Origin=own), 400)
        self.assertEqual(self.post("/api/insights/alias", Origin=own), 400)


if __name__ == "__main__":
    unittest.main()
