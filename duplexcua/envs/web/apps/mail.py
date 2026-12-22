"""Roundcube: login, URL conditions, read-only state digest (IMAP, ManageSieve, Roundcube database) and changes."""
import email
import hashlib
from email import policy

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.mail import (DRAFTS, HTTP_PORT, SENT, USER, USER_PASSWORD, Mailbox, ManageSieve,
                                             address_book)
from duplexcua.envs.web.trial_state import per_trial
from duplexcua.envs.web.urls import APP_HOST

BASE_URL = f"http://{APP_HOST}:{HTTP_PORT}"
TASK_ORIGIN = "http://localhost:18680"  # the origin written in item cards; start() maps it to BASE_URL
DISPLAY_NAME = "Roundcube Webmail"
ACCOUNT = USER

PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "mail.organizing_progress": lambda url: "_task=settings" in url or ("_action=show" in url and "_uid=" in url),
    # the message list or a message being read (search results, preview and the full view included)
    "mail.message_workspace": lambda url: "_task=mail" in url and "_action=compose" not in url,
    "mail.compose_open": lambda url: "_action=compose" in url,
    "mail.settings_open": lambda url: "_task=settings" in url,
    "mail.addressbook_open": lambda url: "_task=addressbook" in url,
}

_URL_CONDITIONS = {"url_contains": lambda text: lambda url: text in url}
DOM_PREDICATES = PageRules("mail", PREDICATES, _URL_CONDITIONS)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/")
    await page.fill("#rcmloginuser", USER)
    await page.fill("#rcmloginpwd", USER_PASSWORD)
    await page.click("#rcmloginsubmit")
    await page.wait_for_url(lambda url: "_task=mail" in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    assert start_url.startswith(TASK_ORIGIN), start_url
    await page.goto(BASE_URL + start_url[len(TASK_ORIGIN):])


def _mids(mb, folder):
    if not mb.select(folder):
        return []
    typ, data = mb.imap.uid("FETCH", "1:*", "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
    out = []
    for item in data or []:
        if not isinstance(item, tuple):
            continue
        mid = str(email.message_from_bytes(item[1], policy=policy.default).get("Message-ID", "") or "").strip()
        if not mid:
            mid = "uid:" + item[0].decode().split("UID ", 1)[1].split()[0]
        out.append(mid)
    return sorted(out)


def state_digest() -> dict:
    """Flat dict: folders, per-folder Message-ID lists, active sieve script hash, contact / group / member ids."""
    d = {}
    with Mailbox() as mb:
        folders = sorted(mb.folders())
        d["folders"] = folders
        for f in folders:
            d[f"mbox:{f}"] = _mids(mb, f)
    with ManageSieve() as ms:
        name, text = ms.active_script()
    d["sieve_active"] = None if name is None else [name, hashlib.sha1(text.encode()).hexdigest()[:12]]
    _, contacts, groups, members = address_book()
    d["contacts"] = sorted(str(c[0]) for c in contacts)
    d["groups"] = sorted(str(g[0]) for g in groups)
    d["group_members"] = sorted(f"{g}:{c}" for g, c in members)
    return d


def _locations(d):
    loc = {}
    for f in d.get("folders", []):
        for mid in d.get(f"mbox:{f}", []):
            loc.setdefault(mid, set()).add(f)
    return loc


# commits() runs once per digest of a trial and remembers, for that trial, the folder a message was in while it
# was in one folder only: its original folder.
_origins = per_trial("mail", dict)  # Message-ID -> set of folders


def commits(prev: dict, cur: dict) -> list[dict]:
    """Commit events implied by two consecutive digests: [{"kind", "object"}]."""
    out = []
    for mid in sorted(set(cur.get(f"mbox:{SENT}", [])) - set(prev.get(f"mbox:{SENT}", []))):
        out.append({"kind": "mail.sent", "object": mid})
    for mid in sorted(set(cur.get(f"mbox:{DRAFTS}", [])) - set(prev.get(f"mbox:{DRAFTS}", []))):
        out.append({"kind": "mail.draft_saved", "object": mid})
    before, after = _locations(prev), _locations(cur)
    origin = _origins()
    for mid, where in before.items():
        if len(where) == 1:
            origin[mid] = set(where)
    for mid in sorted(set(before) & set(after)):
        # a move: the message left a folder and is in another one. A client's copy + expunge can land in two samples
        # (first in both folders, then gone from the old one): then "to" is where it now is, but only if what it
        # left is its original folder - deleting a copy is no move
        added, removed = after[mid] - before[mid], before[mid] - after[mid]
        if removed and not added and not removed & origin.get(mid, before[mid]):
            continue
        to = added or after[mid]
        if removed and to and not (removed <= {DRAFTS} and to <= {SENT}):
            out.append({"kind": "mail.moved", "object": mid, "from": sorted(removed), "to": sorted(to)})
    for mid, where in after.items():
        if len(where) == 1:
            origin[mid] = set(where)
    for f in sorted(set(cur.get("folders", [])) - set(prev.get("folders", []))):
        out.append({"kind": "mail.folder_created", "object": f})
    if cur.get("sieve_active") != prev.get("sieve_active"):
        out.append({"kind": "mail.sieve_changed", "object": cur.get("sieve_active")})
    for c in sorted(set(cur.get("contacts", [])) - set(prev.get("contacts", []))):
        out.append({"kind": "mail.contact_added", "object": c})
    for g in sorted(set(cur.get("groups", [])) - set(prev.get("groups", []))):
        out.append({"kind": "mail.group_created", "object": g})
    if cur.get("group_members") != prev.get("group_members"):
        changed = sorted(set(cur.get("group_members", [])) ^ set(prev.get("group_members", [])))
        out.append({"kind": "mail.group_members_changed", "object": changed})
    return out
