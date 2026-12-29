import unittest
from email.message import EmailMessage

import message
from trackers import clean_email


class TrackerTests(unittest.TestCase):
    def strip(self, html):
        left, names = clean_email(html)
        return names, left

    def assertBlocked(self, html, name):
        names, left = self.strip(html)
        self.assertEqual(names, [name], html)
        self.assertNotIn("//", left, html)

    def assertKept(self, html):
        names, left = self.strip(html)
        self.assertEqual(names, [], html)
        self.assertEqual(left, html)

    def test_invisible_images(self):
        for attrs in ('width="1" height="1"', 'width=1px height=0', 'height="1"', 'style="width:1px;height:1px"',
                      'style="display: none"', 'width="600" style="width:1px;height:1px !important"',
                      'style="opacity:0"', 'style="max-height:0"', 'width="0" height="40"'):
            self.assertBlocked(f'<img src="https://a.example/x?id=9" {attrs}>', "a.example")
        self.assertBlocked('<div style="display:none"><p><img src="//a.example/x"></p></div>', "a.example")

    def test_visible_images_stay(self):
        for attrs in ("", 'width="600" height="200"', 'width="100%"', 'width="600" height="1"', 'width="16" height="16"',
                      'style="max-width:100%;height:auto"', 'width="300" style="display:none"', 'style="opacity:0.9"',
                      'style="line-height:1px;border-width:0"'):
            self.assertKept(f'<img {attrs} src="https://a.example/photo.jpg"/>')

    def test_embedded_images_stay(self):
        self.assertKept('<img height="1" src="cid:logo" width="1"/>')
        self.assertKept('<img height="1" src="data:image/gif;base64,R0" width="1"/>')

    def test_known_services_at_any_size(self):
        for url, name in (("https://x.us1.list-manage.com/track/open.php?u=1", "Mailchimp"),
                          ("https://u1.ct.sendgrid.net/wf/open?upn=1", "SendGrid"),
                          ("https://mail.brand.example/wf/open?upn=1", "mail.brand.example"),
                          ("HTTPS://MAILTRACK.IO/trace/mail/1.png", "Mailtrack"),
                          ("https://www.google-analytics.com/collect?v=1", "Google Analytics"),
                          ("https:\\\\mailtrack.io/trace", "Mailtrack")):
            self.assertBlocked(f"<img src='{url}'>", name)

    def test_similar_addresses_stay(self):
        self.assertKept('<img src="https://notmailtrack.io/a.png"/>')
        self.assertKept('<img src="https://mailtrack.io.example/a.png"/>')
        self.assertKept('<img src="https://mcusercontent.com/logo.png"/>')

    def test_other_ways_to_load_an_image(self):
        url = "https://mailtrack.io/t"
        for html in (f'<table background="{url}"></table>', f'<p style="color:red;background:url(\'{url}\')">Hi</p>',
                     f"<style>p {{ background: url({url}) }}</style>", f'<img srcset="{url} 1x, {url} 2x">',
                     f'<picture><source srcset="{url}"></picture>', f'<video poster="{url}"></video>',
                     f'<input type="image" src="{url}">', f'<svg><image href="{url}"></image></svg>'):
            self.assertBlocked(html, "Mailtrack")

    def test_links_are_untouched(self):
        self.assertKept('<a href="https://mailtrack.io/link">Read</a>')

    def test_each_address_counts_once(self):
        a, b = ('<img height="1" width="1" src="https://a.example/%d">' % n for n in (1, 2))
        self.assertEqual(self.strip(a + a + b)[0], ["a.example", "a.example"])

    def test_malformed_address(self):
        self.assertEqual(self.strip('<img width=1 height=1 src="https://[bad/x">')[0], ["unknown sender"])


class PageTests(unittest.TestCase):
    def make(self, html):
        m = EmailMessage()
        m.set_content(html, subtype="html")
        return m.as_bytes()

    PIXEL = '<img src="https://a.example/open" width="1" height="1">'
    PHOTO = '<img src="https://b.example/photo.jpg">'

    def test_blocked_and_reported(self):
        raw = self.make("<p>Hi</p>" + self.PIXEL + self.PHOTO)
        page, d = message.email_page(raw).decode(), message.email_details(raw)
        self.assertNotIn("a.example", page)
        self.assertIn("b.example/photo.jpg", page)
        self.assertEqual((d["trackers"], d["remote_images"]), (["a.example"], True))

    def test_nothing_to_show_when_only_trackers(self):
        d = message.email_details(self.make("<p>Hi</p>" + self.PIXEL))
        self.assertEqual((d["trackers"], d["remote_images"]), (["a.example"], False))

    def test_plain_text(self):
        d = message.email_details(b"Subject: x\r\n\r\nhi")
        self.assertEqual((d["trackers"], d["remote_images"]), ([], False))

    def test_scripts_and_page_tags_are_removed(self):
        html = "<link rel=preconnect href='//a.example'><p>\u00e9\n<script>\n'<img>'</script >Hi &amp; bye</p><script>x"
        self.assertEqual(clean_email(html), ("<p>\u00e9\nHi &amp; bye</p>", []))


if __name__ == "__main__":
    unittest.main()
