import email
import unittest

from checks import footprint, header_check
from trackers import clean_email, outside_hosts

GOOD = ("Received: by 10.0.0.1 with SMTP id x\r\nReceived: from a.shop.com by mx.google.com with ESMTPS id y\r\n"
        "Authentication-Results: mx.google.com;\r\n dkim=pass header.i=@shop.com header.s=s1;\r\n"
        " spf=pass (google.com: domain of b@mail.shop.com designates 1.2.3.4) smtp.mailfrom=b@mail.shop.com;\r\n"
        " dmarc=pass (p=REJECT sp=REJECT) header.from=shop.com\r\n")


def check(headers, sender="Shop <a@shop.com>"):
    result = header_check(email.message_from_string(f"{headers}From: {sender}\r\n\r\n"), "google.com")
    return result["verdict"], {c["name"]: c["result"] for c in result["checks"]}


class HeaderTests(unittest.TestCase):
    def test_genuine(self):
        verdict, checks = check(GOOD)
        self.assertEqual(verdict, "genuine")
        self.assertEqual(checks, dict.fromkeys(("Sender", "Not changed", "Sent from", "Your reply", "Locked"), "pass"))

    def test_failed(self):
        self.assertEqual(check(GOOD.replace("dmarc=pass", "dmarc=fail"))[0], "failed")
        self.assertEqual(check(GOOD, "me@bank.com <a@shop.com>")[0], "failed")
        self.assertEqual(check(GOOD.replace("shop.com", "paypa1.com"), "PayPal <a@paypa1.com>")[0], "failed")

    def test_services_writing_for_someone(self):
        docs, name = GOOD.replace("shop.com", "google.com"), '"amit@corp.com (via Google Docs)" <x@google.com>'
        self.assertEqual(check(docs, name)[0], "genuine")
        self.assertEqual(check("", name)[0], "failed")  # unproven, so it could be anyone

    def test_nothing_to_go_on(self):
        verdict, checks = check("")
        self.assertEqual((verdict, checks["Sender"], checks["Not changed"]), ("unconfirmed", "none", "none"))
        self.assertNotIn("Locked", checks)

    def test_results_written_by_the_sender_do_not_count(self):
        forged = GOOD.replace("Authentication-Results: mx.google.com", "Authentication-Results: mx.evil.com")
        self.assertEqual(check(forged)[0], "unconfirmed")
        self.assertEqual(check(GOOD.replace("Results: mx.google.com", "Results: mx.google.com.evil.com"))[0], "unconfirmed")
        # A result hidden in a comment, or below the provider's own
        hidden = "Authentication-Results: mx.google.com; dkim=none (x; dmarc=pass header.from=shop.com)\r\n"
        self.assertEqual(check(hidden)[0], "unconfirmed")
        self.assertEqual(check("Authentication-Results: mx.google.com; dmarc=fail\r\n" + GOOD)[0], "failed")

    def test_signed_by_someone_else(self):
        verdict, checks = check("Authentication-Results: mx.google.com; dkim=pass header.i=@mailer.net; spf=pass smtp.mailfrom=x@mailer.net\r\n"
                                "Reply-To: z@other.org\r\nReceived: from a by b with ESMTP id 1\r\n")
        self.assertEqual(verdict, "unconfirmed")
        self.assertEqual([checks[k] for k in ("Not changed", "Sent from", "Your reply", "Locked")], ["info", "info", "warn", "warn"])


class FootprintTests(unittest.TestCase):
    HTML = ('<img src="https://t.example/o" width=1 height=1><img src="https://pics.example/a.jpg"><a href="https://link.example">x</a>'
            '<link rel="stylesheet" href="//fonts.example/f.css"><img src="cid:x">')

    def report(self, html, headers="", shown=False):
        cleaned, trackers = clean_email(html)
        return footprint(email.message_from_string(headers + "\r\n"), html, cleaned, trackers, shown)

    def test_outside_hosts(self):
        self.assertEqual(outside_hosts(self.HTML), ["fonts.example", "pics.example", "t.example"])
        self.assertEqual(outside_hosts(clean_email(self.HTML)[0]), ["pics.example"])

    def test_nothing_left_behind(self):
        r = self.report(self.HTML, "Disposition-Notification-To: a@b.com\r\n")
        self.assertEqual((r["avoided"], r["left"]), (4, 0))

    def test_says_so_when_images_were_shown(self):
        r = self.report(self.HTML, shown=True)
        self.assertEqual((r["avoided"], r["left"]), (2, 1))
        text = next(i["text"] for i in r["items"] if i["left"])
        self.assertIn("pics.example", text)
        self.assertNotIn("t.example", text)

    def test_plain_email(self):
        r = self.report("")
        self.assertEqual((r["avoided"], r["left"], len(r["items"])), (1, 0, 1))


if __name__ == "__main__":
    unittest.main()
