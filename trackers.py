"""
Finds and removes email trackers: images that exist to tell the sender you opened their email.

Two signs give one away: it is too small or hidden to be seen, or its address belongs to a
known tracking service. Uses only the standard library, so blocking never depends on an
optional package being installed.
"""

import re
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlsplit

# (name, pattern for "host/path?query"). A name of None means "show the host instead".
KNOWN = [(name, re.compile(r"(?:[^/]*\.)?" + pattern, re.I)) for name, pattern in (
    ("Mailchimp", r"list-manage\.com/track/open"),
    ("Mandrill", r"mandrillapp\.com/track/open"),
    ("SendGrid", r"sendgrid\.net/(?:wf|mpss)/"),
    ("Amazon SES", r"awstrack\.me/"),
    ("HubSpot", r"(?:hubspotemail\.net|hubspotlinks\.com|hs-analytics\.net|track\.hubspot\.com)/"),
    ("Mailtrack", r"mailtrack\.io/"),
    ("Yesware", r"yesware\.com/"),
    ("Streak", r"mailfoogae\.appspot\.com/"),
    ("Superhuman", r"r\.superhuman\.com/"),
    ("Mixmax", r"(?:track|email)\.mixmax\.com/"),
    ("Google Analytics", r"google-analytics\.com/"),
    ("Google Ads", r"doubleclick\.net/"),
    ("Facebook", r"facebook\.com/(?:tr\b|email_open_log)"),
    ("LinkedIn", r"linkedin\.com/emimp/"),
    (None, r"[^/]+/(?:.*/)?(?:track/open|wf/open|open\.(?:aspx|php|gif))(?:[/?]|$)"),
)]
# Never needed to show an email, and some can contact a server by themselves
DROPPED = {"meta", "base", "link"}
# Containers whose hidden style also hides the images inside them
CONTAINERS = {"div", "span", "table", "tr", "td"}
CSS_URL = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*?))\s*\)""", re.I)


def is_remote(url: str) -> bool:
    # Browsers ignore line breaks in an address and accept \ for /
    return bool(re.match(r"\s*(?:https?:|[\\/]{2})", re.sub(r"[\t\r\n]", "", url), re.I))


def host_and_rest(url: str):
    url = re.sub(r"[\t\r\n]", "", url).strip().replace("\\", "/")
    try:
        parts = urlsplit("https://" + re.sub(r"^(?:https?:)?/*", "", url, flags=re.I))
        return parts.hostname or "", f"{parts.path or '/'}?{parts.query}"
    except ValueError:
        return "", ""


def known_tracker(url: str):
    if not is_remote(url):
        return None
    host, rest = host_and_rest(url)
    for name, pattern in KNOWN:
        if host and pattern.match(host + rest):
            return name or host
    return None


def css_value(style: str, prop: str) -> str:
    found = re.findall(rf"(?:^|;)\s*{prop}\s*:\s*([^;]*)", style, re.I)
    return re.sub(r"\s*!important\s*$", "", found[-1], flags=re.I).strip().lower() if found else ""


def pixels(value: str):
    m = re.fullmatch(r"\s*(\d*\.?\d+)\s*(?:px)?\s*", value or "", re.I)
    return float(m[1]) if m else None


def is_hidden(style: str) -> bool:
    return (css_value(style, "display") == "none" or css_value(style, "visibility") == "hidden"
            or any(pixels(css_value(style, p)) == 0 for p in ("opacity", "max-height", "max-width")))


def is_invisible(attrs: dict, inside_hidden: bool) -> bool:
    style = attrs.get("style", "")
    sizes = [pixels(css_value(style, side) or attrs.get(side, "")) for side in ("width", "height")]
    known = [s for s in sizes if s is not None]
    if 0 in known or (known and max(known) <= 2):
        return True
    # A hidden image with a real size is usually the phone or desktop version of a visible one
    return not known and (inside_hidden or is_hidden(style))


# Notes which pieces of the HTML to replace and leaves the rest exactly as it was
class _Cleaner(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", html)]
        self.edits = []  # (start, end, replacement)
        self.found = {}  # address: name, so each address counts once
        self.hosts = set()  # every outside server the HTML would load something from
        self.open = []  # containers we are inside: (tag, hidden)
        self.script_start = None
        self.in_style = False
        self.feed(html)
        self.close()
        if self.script_start is not None:
            self.edits.append((self.script_start, len(html), ""))

    def tag_start(self) -> int:
        line, column = self.getpos()
        return self.line_starts[line - 1] + column

    def note_host(self, url: str):
        if is_remote(url) and (host := host_and_rest(url)[0]):
            self.hosts.add(host)

    def clean_css(self, css: str) -> str:
        def replace(m):
            url = m[1] or m[2] or m[3] or ""
            self.note_host(url)
            name = known_tracker(url)
            if not name:
                return m[0]
            self.found[url] = name
            return "none"
        return CSS_URL.sub(replace, css)

    def clean_attr(self, tag: str, key: str, value: str):
        if key == "style":
            return self.clean_css(value)
        if key == "srcset":
            urls = [part.split()[0] for part in value.split(",") if part.strip()]
        elif key in ("src", "background", "poster") or (tag == "image" and key in ("href", "xlink:href")):
            urls = [value]
        else:
            return value
        for url in urls:
            self.note_host(url)
        hits = {url: name for url in urls if (name := known_tracker(url))}
        self.found.update(hits)
        return None if hits else value

    def handle_starttag(self, tag, attrs):
        start = self.tag_start()
        raw = self.get_starttag_text()
        end = start + len(raw)
        values = {}
        for key, value in attrs:
            values.setdefault(key, value or "")  # like browsers, the first of a repeated attribute counts
        if tag in CONTAINERS and not raw.endswith("/>"):
            self.open.append((tag, is_hidden(values.get("style", ""))))
        if tag == "script":
            self.script_start = start
        elif tag == "style":
            self.in_style = True
        if tag == "link" and re.search(r"stylesheet|icon|preload|preconnect|prefetch", values.get("rel", ""), re.I):
            self.note_host(values.get("href", ""))
        if tag in DROPPED:
            self.edits.append((start, end, ""))
            return
        if tag in ("img", "input"):
            src = values.get("src", "")
            self.note_host(src)
            if is_remote(src) and is_invisible(values, any(hidden for _, hidden in self.open)):
                self.found[src] = known_tracker(src) or host_and_rest(src)[0] or "unknown sender"
                self.edits.append((start, end, ""))
                return
        kept = {key: self.clean_attr(tag, key, value) for key, value in values.items()}
        if kept != values:
            text = "".join(f' {key}="{escape(value)}"' for key, value in kept.items() if value is not None)
            self.edits.append((start, end, f"<{tag}{text}{'/' if raw.endswith('/>') else ''}>"))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "script" and self.script_start is not None:
            end = self.html.find(">", self.tag_start())
            self.edits.append((self.script_start, end + 1 if end >= 0 else len(self.html), ""))
            self.script_start = None
        elif tag == "style":
            self.in_style = False
        elif tag in CONTAINERS:
            for i in range(len(self.open) - 1, -1, -1):
                if self.open[i][0] == tag:
                    del self.open[i:]
                    break

    def handle_data(self, data):
        if self.in_style and (cleaned := self.clean_css(data)) != data:
            start = self.tag_start()
            self.edits.append((start, start + len(data), cleaned))


def clean_email(html: str):
    cleaner = _Cleaner(html)
    out, position = [], 0
    for start, end, replacement in sorted(cleaner.edits):
        if start < position:
            continue
        out += [html[position:start], replacement]
        position = end
    return "".join(out) + html[position:], list(cleaner.found.values())


# The servers that showing this HTML would contact. Links don't count until clicked
def outside_hosts(html: str) -> list:
    return sorted(_Cleaner(html).hosts)
