"""Clients of the mail application (Roundcube webmail on a mail server; standard library only).

State is read over IMAP (:class:`Mailbox`) and ManageSieve (:class:`ManageSieve`) and from the Roundcube SQLite
database (:func:`rc_db_connect`); :func:`smtp_deliver` hands a message to the server as another server would. The
services are reached at ``$DUPLEXCUA_WEB_MAIL_HOST`` (default: the application host) on the ports
``$DUPLEXCUA_WEB_MAIL_IMAP_PORT``, ``..._SMTP_PORT``, ``..._SIEVE_PORT`` and ``..._HTTP_PORT``. The Roundcube
database is fetched from the environment service of the mail server container when
``$DUPLEXCUA_WEB_MAIL_CONTROL_URL`` is set, and else read from the data directory ``$DUPLEXCUA_WEB_MAIL_DATA``.
"""
from __future__ import annotations

import base64
import email
import imaplib
import os
import re
import smtplib
import socket
import sqlite3
import time
import urllib.request
from email import policy
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any, Mapping

from duplexcua.envs.web.data import check_data
from duplexcua.envs.web.image_names import SERVICE_TOKEN_HEADER
from duplexcua.envs.web.urls import ENV_PREFIX, data_dir, service_host

HOST = service_host("mail")
IMAP_PORT = int(os.environ.get(ENV_PREFIX + "MAIL_IMAP_PORT", "18643"))
SMTP_PORT = int(os.environ.get(ENV_PREFIX + "MAIL_SMTP_PORT", "18625"))
SIEVE_PORT = int(os.environ.get(ENV_PREFIX + "MAIL_SIEVE_PORT", "18690"))
HTTP_PORT = int(os.environ.get(ENV_PREFIX + "MAIL_HTTP_PORT", "18680"))  # the webmail, for the application module
# The host directory that holds the Roundcube database. Images that carry their data have no such directory:
# then the control service in the mail server container hands out a copy of the database.
DATA_DIR = data_dir("mail")
RC_DB = os.path.join(DATA_DIR, "roundcube-db", "sqlite.db")
CONTROL_URL = os.environ.get(ENV_PREFIX + "MAIL_CONTROL_URL") or None
CONTROL_TOKEN = os.environ.get(ENV_PREFIX + "CONTROL_TOKEN") or None

# The test account.
USER = "jordan.lee@example.com"
USER_PASSWORD = "jordan2027"

SENT, DRAFTS, ARCHIVE, INBOX = "Sent", "Drafts", "Archive", "INBOX"
DELIVERY_TIMEOUT = 30.0  # seconds to wait for a message handed to the server


def seed_facts() -> Mapping[str, Any]:
    """Seed facts of the mail server, from the dataset: ``other_accounts_password`` (the password of every seeded
    mailbox but the test user's), ``seeded_message_ids`` (Message-IDs of the mail seeded into the test user's INBOX)
    and ``unrelated_sender`` (a seeded address that no task names as the sender of a filter rule)."""
    return check_data("mail")


def password(addr: str) -> str:
    """The password of a seeded mailbox."""
    return USER_PASSWORD if addr.lower() == USER else seed_facts()["other_accounts_password"]


def imap_quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Mailbox:
    """Small IMAP helper bound to one account. strict (default False): a command that does not answer OK raises
    (the check then reports an "ERROR ..." line) instead of reading as an empty result; a SELECT answered
    NO [NONEXISTENT] (the folder does not exist) stays "missing", an empty folder stays empty."""

    def __init__(self, user: str = USER, strict: bool = False) -> None:
        self.user, self.strict = user, strict
        self.imap = imaplib.IMAP4(HOST, IMAP_PORT)
        self.imap.login(user, password(user))

    def _ok(self, typ, data, what):
        """Strict mode: raise on a command that did not answer OK."""
        if self.strict and typ != "OK":
            raise RuntimeError(f"IMAP {what} answered {typ}: {data!r}")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.imap.logout()
        except Exception:
            pass

    def folders(self):
        """Folder names; also records the hierarchy separator in ``self.sep``."""
        typ, data = self.imap.list()
        self._ok(typ, data, "LIST")
        names = []
        self.sep = "."
        for item in data or []:
            if isinstance(item, tuple):
                names.append(item[1].decode())
                continue
            if item is None:
                continue
            m = re.match(r'^\((?P<flags>[^)]*)\) (?P<sep>"[^"]*"|NIL) (?P<name>.+)$', item.decode())
            if not m:
                continue
            name = m.group("name")
            if m.group("sep") != "NIL":
                self.sep = m.group("sep")[1:-1].replace("\\\\", "\\")
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            names.append(name)
        return names

    def select(self, folder, readonly=True):
        typ, data = self.imap.select(imap_quote(folder), readonly=readonly)
        if typ != "OK":
            if not any(isinstance(d, bytes) and d.startswith(b"[NONEXISTENT]") for d in data or ()):
                self._ok(typ, data, f"SELECT {folder}")
            return None
        return int(data[0])

    def messages(self, folder):
        """List of (uid, EmailMessage, flags) in ``folder``; [] if missing."""
        count = self.select(folder)
        if not count:
            return []
        typ, data = self.imap.uid("FETCH", "1:*", "(FLAGS BODY.PEEK[])")
        self._ok(typ, data, f"FETCH {folder}")
        out = []
        for item in data or []:
            if not isinstance(item, tuple):
                continue
            head = item[0].decode()
            uid = int(re.search(r"UID (\d+)", head).group(1))
            flags = re.search(r"FLAGS \(([^)]*)\)", head)
            out.append((uid, email.message_from_bytes(item[1], policy=policy.default),
                        flags.group(1).split() if flags else []))
        return out

    def find_mid(self, folder, mid):
        """UIDs in ``folder`` whose Message-ID equals ``mid``."""
        if self.select(folder) is None:
            return []
        typ, data = self.imap.uid("SEARCH", None, "HEADER", "Message-ID", imap_quote(mid))
        self._ok(typ, data, f"SEARCH {folder}")
        uids = [int(u) for u in (data[0] or b"").split()] if typ == "OK" else []
        # HEADER search is a substring match; confirm exact equality.
        exact = []
        for uid in uids:
            typ, d = self.imap.uid("FETCH", str(uid), "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            self._ok(typ, d, f"FETCH {folder} {uid}")
            raw = d[0][1] if d and isinstance(d[0], tuple) else b""
            got = email.message_from_bytes(raw, policy=policy.default).get("Message-ID", "")
            if str(got).strip() == mid:
                exact.append(uid)
        return exact

    def locate(self, mid):
        """Folders that contain a message with Message-ID ``mid``."""
        return [f for f in self.folders() if self.find_mid(f, mid)]

    def delete_mid(self, mid):
        for folder in self.folders():
            uids = self.find_mid(folder, mid)
            if uids:
                self.select(folder, readonly=False)
                self.imap.uid("STORE", ",".join(map(str, uids)), "+FLAGS.SILENT", "(\\Deleted)")
                self.imap.expunge()


def wait_for(fn, timeout=DELIVERY_TIMEOUT, interval=1.0):
    deadline = time.time() + timeout
    while True:
        result = fn()
        if result or time.time() > deadline:
            return result
        time.sleep(interval)


def smtp_deliver(sender, rcpt, subject, body, mid):
    """Deliver a plain message to the MX (port 25) as an external client would."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = rcpt
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = mid
    msg.set_content(body)
    with smtplib.SMTP(HOST, SMTP_PORT, local_hostname="checker.example.com", timeout=60) as s:
        s.send_message(msg, from_addr=sender, to_addrs=[rcpt])


class ManageSieve:
    """A ManageSieve (RFC 5804) session of one account: list and read Sieve scripts."""

    def __init__(self, user: str = USER) -> None:
        self.sock = socket.create_connection((HOST, SIEVE_PORT), timeout=20)
        self.f = self.sock.makefile("rb")
        self.response()
        token = base64.b64encode(f"\0{user}\0{password(user)}".encode()).decode()
        self.command(f'AUTHENTICATE "PLAIN" "{token}"')

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.sock.sendall(b"LOGOUT\r\n")
            self.response()
        except Exception:
            pass
        self.sock.close()

    def response(self):
        items = []
        while True:
            line = self.f.readline()
            if not line:
                raise ConnectionError("managesieve connection closed")
            s = line.decode("utf-8").rstrip("\r\n")
            m = re.match(r"^\{(\d+)\+?\}$", s)
            if m:
                items.append(self.f.read(int(m.group(1))).decode("utf-8"))
                continue
            word = s.split(" ", 1)[0].upper()
            if word in ("OK", "NO", "BYE"):
                if word != "OK":
                    raise RuntimeError(f"managesieve error: {s}")
                return items
            if s:
                items.append(s)

    def command(self, line):
        self.sock.sendall(line.encode() + b"\r\n")
        return self.response()

    def list_scripts(self):
        out = []
        for line in self.command("LISTSCRIPTS"):
            m = re.match(r'^"((?:[^"\\]|\\.)*)"( ACTIVE)?$', line)
            if m:
                out.append((m.group(1), bool(m.group(2))))
        return out

    def get_script(self, name):
        items = self.command(f'GETSCRIPT "{name}"')
        return items[0] if items else ""

    def active_script(self):
        for name, active in self.list_scripts():
            if active:
                return name, self.get_script(name)
        return None, None


def control(path, method="GET", timeout=120):
    """Body of the answer to a request to the control service of the mail server container."""
    req = urllib.request.Request(CONTROL_URL.rstrip("/") + path, method=method,
                                 headers={SERVICE_TOKEN_HEADER: CONTROL_TOKEN} if CONTROL_TOKEN else {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def rc_db_connect():
    """Read-only connection to the Roundcube database as it is now: the file under DATA_DIR, or with a control
    service a copy of it in memory."""
    if not CONTROL_URL:
        return sqlite3.connect(f"file:{RC_DB}?mode=ro", uri=True, timeout=10)
    con = sqlite3.connect(":memory:")
    con.deserialize(control("/roundcube-db"))
    return con


def address_book() -> tuple[int | None, list, list, list]:
    """The test user's Roundcube address book: ``(user id, contacts, groups, group members)`` as database rows:
    contacts ``(contact_id, name, firstname, surname, email, vcard)``, groups ``(contactgroup_id, name)``, members
    ``(contactgroup_id, contact_id)``; deleted rows are left out. ``(None, [], [], [])`` when the user has no
    Roundcube account yet."""
    con = rc_db_connect()
    try:
        row = con.execute("SELECT user_id FROM users WHERE username = ?", (USER,)).fetchone()
        if row is None:
            return None, [], [], []
        uid = row[0]
        contacts = con.execute(
            "SELECT contact_id, name, firstname, surname, email, vcard FROM contacts "
            "WHERE user_id = ? AND del = 0", (uid,)).fetchall()
        groups = con.execute(
            "SELECT contactgroup_id, name FROM contactgroups WHERE user_id = ? AND del = 0", (uid,)).fetchall()
        members = con.execute(
            "SELECT m.contactgroup_id, m.contact_id FROM contactgroupmembers m "
            "JOIN contacts c ON c.contact_id = m.contact_id WHERE c.user_id = ? AND c.del = 0", (uid,)).fetchall()
        return uid, contacts, groups, members
    finally:
        con.close()
