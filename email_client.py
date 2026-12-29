#!/usr/bin/env python3
"""
Settings and login: reads .env, signs in to the mail server, and decodes text such as names and subjects.
"""

import os
import imaplib
from email.header import decode_header
from pathlib import Path
from typing import Dict, Optional


def load_env_file(filepath: Path) -> Dict[str, str]:
    env_vars = {}
    if not filepath.exists():
        return env_vars
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("'\"")
            env_vars[key] = val
    return env_vars


class Config:
    def __init__(self, base_dir: Path):
        self.base_dir = base_dir
        self.env_path = base_dir / ".env"
        self.load()

    def load(self):
        loaded = load_env_file(self.env_path)
        self.email_address = os.environ.get("EMAIL_ADDRESS", loaded.get("EMAIL_ADDRESS", "")).strip()
        self.app_password = os.environ.get("EMAIL_APP_PASSWORD", loaded.get("EMAIL_APP_PASSWORD", "")).strip()
        self.imap_host = os.environ.get("IMAP_HOST", loaded.get("IMAP_HOST", "imap.gmail.com")).strip()
        self.imap_port = int(os.environ.get("IMAP_PORT", loaded.get("IMAP_PORT", 993)))


def decode_mime_words(raw_header: Optional[str]) -> str:
    if not raw_header:
        return ""
    decoded_fragments = []
    try:
        parts = decode_header(raw_header)
        for fragment, encoding in parts:
            if isinstance(fragment, bytes):
                enc = encoding or "utf-8"
                try:
                    decoded_fragments.append(fragment.decode(enc, errors="replace"))
                except Exception:
                    decoded_fragments.append(fragment.decode("latin1", errors="replace"))
            else:
                decoded_fragments.append(str(fragment))
        return "".join(decoded_fragments).strip()
    except Exception:
        return str(raw_header)


def connect(config: Config) -> imaplib.IMAP4_SSL:
    if not config.email_address or not config.app_password:
        raise ValueError("Email address or App Password is not set. Please update .env or use configuration.")
    host = config.imap_host.lower()
    if host.startswith("smtp") or config.imap_port in (25, 465, 587):
        raise ValueError(
            f"{config.imap_host}:{config.imap_port} looks like an SMTP server. "
            "Reading mail needs IMAP, e.g. imap.gmail.com:993 (fix IMAP_HOST and IMAP_PORT in .env)."
        )
    mail = imaplib.IMAP4_SSL(config.imap_host, config.imap_port, timeout=30)
    mail.login(config.email_address, config.app_password)
    return mail
