import email
import stat
import tempfile
import unittest
from pathlib import Path

import insights as i

PASS = "Authentication-Results: mx.google.com; dkim=pass; dmarc=pass (p=NONE)\r\n"
DAY = 86400


def message(sender, extra="", subject="Hi", to="me.too@gmail.com"):
    return f"{extra}From: {sender}\r\nTo: {to}\r\nSubject: {subject}\r\n\r\n".encode()


class FakeMail:
    """Folders of {uid: (received, raw)}."""

    def __init__(self):
        self.validity, self.fetched = "1", 0
        self.box = {"INBOX": {}, "Sent": {}, "All": {}}

    def special_folder(self, name):
        return {"Sent": "Sent", "All mail": "All"}.get(name)

    def folder_uids(self, folder):
        return self.validity, sorted(self.box[folder])

    def fetch_headers(self, folder, uids, headers):
        self.fetched += len(uids)
        return [(u, str(1000 + u), *self.box[folder][u]) for u in uids]

    def find_message(self, folder, msgid):
        return next((u for u in self.box[folder] if 1000 + u == int(msgid)), None)


class SmallPartsTests(unittest.TestCase):
    def test_domains(self):
        self.assertEqual([i.base_domain(d) for d in ("a.b.shop.com", "mail.shop.co.in", "shop.com", "x.shop.io")],
                         ["shop.com", "shop.co.in", "shop.com", "shop.io"])
        self.assertEqual(i.org_of("amit@gmail.com"), "amit@gmail.com")
        self.assertEqual(i.org_of("amit@mail.shop.com"), "shop.com")

    def test_plus_tag(self):
        self.assertEqual(i.plus_tag(["Me <Metoo+Naukri-x1@gmail.com>"], "me.too@gmail.com"), "naukri-x1")
        self.assertEqual(i.plus_tag(["other+x@gmail.com, metoo@gmail.com"], "me.too@gmail.com"), "")
        self.assertEqual(i.plus_tag(["metoo+x@corp.com"], "me.too@corp.com"), "")  # dots matter outside Gmail

    def test_split_address(self):
        for header, expected in (('"Bo, C" <Bo@x.com>', ("Bo, C", "bo@x.com")), ("bo@x.com", ("", "bo@x.com")),
                                 ("me@bank.com <x@evil.com>", ("me@bank.com", "x@evil.com")),
                                 ("=?utf-8?q?a=40bank=2Ecom_=3Cb=40bank=2Ecom=3E?= <x@evil.com>", ("a@bank.com <b@bank.com>", "x@evil.com")),
                                 (None, ("", ""))):
            self.assertEqual(i.split_address(header), expected)

    def test_kinds(self):
        self.assertEqual(i.kind_of("naukri.com", "", True), "Jobs and recruiters")
        self.assertEqual(i.kind_of("a@gmail.com", "HR", False), "People")
        self.assertEqual(i.kind_of("xyzzy.org", "", True), "Other companies")


class TrustTests(unittest.TestCase):
    def score(self, sender, extra=PASS, **history):
        return i.trust_score(email.message_from_bytes(message(sender, extra)), {"ready": True, **history})

    def test_known_contact(self):
        self.assertEqual(self.score("A <a@shop.com>", before=9, since_days=90, replied=True)["level"], "trusted")
        self.assertEqual(self.score("A <a@shop.com>", before=9, since_days=90)["level"], "trusted")

    def test_first_email_is_neither(self):
        self.assertEqual(self.score("A <a@shop.com>")["level"], "unknown")
        self.assertEqual(self.score("A <a@shop.com>", "")["level"], "unknown")

    def test_impostors(self):
        for sender, extra in (("PayPal <x@paypa1.com>", PASS), ("me@bank.com <x@evil.com>", PASS),
                              ("A <a@shop.com>", PASS.replace("dmarc=pass", "dmarc=fail"))):
            result = self.score(sender, extra, before=9, since_days=90)
            self.assertEqual(result["level"], "careful", sender)

    def test_brand_in_name(self):
        self.assertIn("Amazon", str(self.score("Amazon Support <x@help-desk.net>")["reasons"]))
        self.assertNotIn("mentions", str(self.score("Amazon <x@amazon.in>")["reasons"]))
        self.assertNotIn("mentions", str(self.score("Amazon <x@mail.amazonses.com>")["reasons"]))
        self.assertEqual(i.lookalike("github.com"), "")

    def test_forged_check_is_ignored(self):
        fake = "Authentication-Results: mx.google.com; dmarc=fail\r\n" + PASS
        self.assertEqual(i.auth_result(email.message_from_bytes(message("a@b.com", fake))), "fail")


class IndexTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.mail = Path(folder.name) / "x.db", FakeMail()
        self.mail.box["INBOX"] = {1: (1 * DAY, message("Naukri <a@naukri.com>")), 2: (2 * DAY, message("Bo <bo@gmail.com>")),
                                  3: (3 * DAY, message("Naukri <b@mail.naukri.com>", PASS, "Caf\u00e9 job"))}
        self.mail.box["Sent"] = {1: (DAY, b"To: Bo <BO@gmail.com>\r\n\r\n")}
        self.ins = i.Insights(self.path, self.mail, "me.too@gmail.com")
        self.addCleanup(self.ins.delete)

    def scan(self):
        self.ins._open()
        self.ins.scan()
        self.assertEqual(self.ins.progress["error"], "")

    def test_nothing_is_stored_until_asked(self):
        self.assertFalse(self.path.exists())
        self.assertFalse(self.ins.status()["enabled"])
        self.assertEqual((self.ins.senders(), self.ins.aliases(), self.ins.timeline(9)["total"]), ([], [], 0))

    def test_senders_and_privacy(self):
        self.scan()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([(s["org"], s["count"], s["kind"]) for s in self.ins.senders()],
                         [("naukri.com", 2, "Jobs and recruiters"), ("bo@gmail.com", 1, "People")])
        self.assertTrue(self.ins.company("bo@gmail.com")["you_wrote"])
        self.assertIn("Emails received: 2", self.ins.report("naukri.com"))
        self.ins.delete()
        self.assertFalse(self.path.exists())

    def test_second_scan_reads_only_what_is_new(self):
        self.scan()
        self.mail.fetched = 0
        self.mail.box["INBOX"][4] = (4 * DAY, message("C <c@c.com>"))
        self.scan()
        self.assertEqual(self.mail.fetched, 1)

    def test_timeline_remembers_deleted_mail(self):
        self.scan()
        self.assertEqual([e["received"] for e in self.ins.timeline(2 * DAY)["emails"]], [2 * DAY, DAY])
        self.mail.box["All"] = {1: self.mail.box["INBOX"].pop(1)}  # archived
        self.mail.box["INBOX"].pop(2)  # deleted
        self.scan()
        past, now = self.ins.timeline(2 * DAY), self.ins.timeline(2 ** 40)
        self.assertEqual((past["total"], past["gone"], now["total"]), (2, 2, 1))
        deleted, archived = (e["id"] for e in past["emails"])
        self.assertEqual(self.ins.locate(archived), {"folder": "All", "uid": 1})
        with self.assertRaises(ValueError):
            self.ins.locate(deleted)

    def test_renumbered_mailbox_does_not_duplicate(self):
        self.scan()
        self.mail.validity = "2"
        self.scan()
        self.assertEqual(self.ins.timeline(2 ** 40)["total"], 3)

    def test_burner_address_catches_sharing(self):
        self.ins._open()
        a = self.ins.add_alias("https://www.Naukri.com/signup")
        self.assertRegex(a["address"], r"^me\.too\+naukri-\w{4}@gmail\.com$")
        self.mail.box["INBOX"][5] = (5 * DAY, message("a@naukri.com", to=a["address"]))
        self.scan()
        self.assertEqual(self.ins.aliases()[0]["leaks"], [])
        self.mail.box["INBOX"][6] = (6 * DAY, message("Loans <x@loans.biz>", to=a["address"]))
        self.scan()
        self.assertEqual(self.ins.aliases()[0]["leaks"], ["loans.biz"])
        self.assertIn("POSSIBLE SHARING", self.ins.report("loans.biz"))
        for bad in ("", "<b>", "a@b"):
            with self.assertRaises(ValueError):
                self.ins.add_alias(bad)


if __name__ == "__main__":
    unittest.main()
