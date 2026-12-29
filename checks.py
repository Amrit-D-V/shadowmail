"""
Two reports on a single email, worked out on this computer:

header_check: is the sender who they claim to be, from the email's technical headers.
footprint: what opening it in an ordinary email app would have told the sender.
"""

import re

from insights import base_domain, fake_name, lookalike, provider_result, split_address
from trackers import outside_hosts


# e.g. "dkim=pass header.i=@x.com; dkim=fail ..." -> [("pass", " header.i=@x.com"), ("fail", ...)]
def _method(results: str, method: str) -> list:
    return re.findall(rf"(?:^|;)\s*{method}=(\w+)([^;]*)", results, re.I)


def _domain(details: str, *keys) -> str:
    for key in keys:
        if m := re.search(rf"\b{re.escape(key)}=\"?([^\s;\"]+)", details, re.I):
            return m[1].rpartition("@")[2].lower().strip("<>.")
    return ""


# Only results added by your own mail provider count, because a sender can write any others
def header_check(msg, provider: str) -> dict:
    name, address = split_address(msg.get("From"))
    domain = base_domain(address.rpartition("@")[2]) or "an unknown sender"
    results = re.sub(r"\([^()]*\)", " ", provider_result(msg, provider))  # comments can hold anything
    checks = []

    def add(title, result, text):
        checks.append({"name": title, "result": result, "text": text})

    dmarc = next((r.lower() for r, _ in _method(results, "dmarc")), "")
    add("Sender", {"pass": "pass", "fail": "fail"}.get(dmarc, "none"),
        {"pass": f"It really came from {domain}.",
         "fail": f"It may not be from {domain}. It could be fake, or {domain} may have set up its email wrongly."}.get(
            dmarc, f"We can't tell if it really came from {domain}."))

    signatures = [(r.lower(), base_domain(_domain(d, "header.d", "header.i"))) for r, d in _method(results, "dkim")]
    signed = [d for r, d in signatures if r == "pass"]
    own_signature = domain in signed
    if own_signature:
        add("Not changed", "pass", "Nobody changed it on the way to you.")
    elif signed:
        add("Not changed", "info", f"{signed[0] or 'Another company'} vouches for it, not {domain}. Many companies send email this way.")
    elif any(r in ("fail", "permerror") for r, _ in signatures):
        add("Not changed", "fail", "It may have been changed on the way to you.")
    else:
        add("Not changed", "none", "We can't tell if it was changed on the way.")

    spf, details = next(iter(_method(results, "spf")), ("", ""))
    server_for = base_domain(_domain(details, "smtp.mailfrom", "smtp.helo"))
    if spf.lower() == "pass":
        same = server_for == domain
        add("Sent from", "pass" if same else "info", f"A mail server that {domain} allows." if same else
            f"{server_for or 'Another company'}'s mail server. Many companies use a service to send email.")
    elif spf.lower() in ("fail", "softfail"):
        add("Sent from", "fail", f"A mail server that {server_for or domain} does not list as its own.")
    else:
        add("Sent from", "none", "We can't tell if this mail server is allowed to send for them.")

    reply_to = split_address(msg.get("Reply-To"))[1]
    if "@" not in reply_to or base_domain(reply_to.rpartition("@")[2]) == domain:
        add("Your reply", "pass", "Would go back to the same sender.")
    else:
        add("Your reply", "warn", f"Would go to a different place: {reply_to}")

    # The topmost one is written by your provider when the email arrives
    received = next((str(v) for v in msg.get_all("Received", []) if str(v).lstrip().lower().startswith("from")), "")
    if m := re.search(r"\bwith\s+(?:UTF8)?(E?SMTP(S?)A?)\b", received, re.I):
        add("Locked", "pass" if m[2] else "warn", "It was encrypted on its way to your mailbox." if m[2]
            else "It was not encrypted on its way to your mailbox, so others could have read it.")

    if shown := fake_name(name, domain, dmarc == "pass"):
        add("Name", "fail", f"The name shows {shown}, but the real address is {address}.")
    if copied := lookalike(domain):
        add("Name", "fail", f"{domain} looks like an imitation of {copied}.")

    tricked = any(c["name"] == "Name" for c in checks)
    if tricked or dmarc == "fail":
        verdict, summary = "failed", "This may not be who it says. Don't click links, pay or share codes until you have checked another way."
    elif dmarc == "pass" or own_signature:
        verdict, summary = "genuine", f"This email really is from {domain}. That doesn't mean everything in it is true."
    else:
        verdict, summary = "unconfirmed", f"We can't prove this is from {domain}. Be careful if it asks for money, codes or passwords."
    return {"verdict": verdict, "summary": summary, "checks": checks}


def _names(hosts: list) -> str:
    return ", ".join(hosts[:4]) + (f" and {len(hosts) - 4} more" if len(hosts) > 4 else "")


def footprint(msg, html: str, cleaned: str, trackers: list, images_shown: bool) -> dict:
    everyone, ordinary = outside_hosts(html), outside_hosts(cleaned)
    items = []

    def add(left, title, text):
        items.append({"left": left, "title": title, "text": text})

    if trackers:
        owners = list(dict.fromkeys(trackers))
        add(False, f"{len(trackers)} hidden tracker{'' if len(trackers) == 1 else 's'} blocked",
            f"From {_names(owners)}. Trackers tell the sender when you open an email.")
    if images_shown and ordinary:
        add(True, "You turned images on", f"So {_names(ordinary)} may know that you opened this, roughly where you are and what device you use.")
    elif everyone:
        add(False, "Your location and device stayed hidden", f"Nothing was loaded from {_names(everyone)}.")
    if msg.get("Disposition-Notification-To") or msg.get("Return-Receipt-To"):
        add(False, "Read receipt not sent", "The sender asked to be told when you read this. They weren't.")
    add(False, "Not marked as read", "It looks the same as before on your phone and in Gmail.")
    left = sum(i["left"] for i in items)
    return {"avoided": len(items) - left, "left": left, "items": items}
