"""Mastodon: login, URL conditions, read-only state digest (SELECT-only database role) and changes."""
import json
import re
from functools import cache
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients import mastodon_db
from duplexcua.envs.web.clients.mastodon import USER, USER_EMAIL, USER_PASSWORD, load_manifest
from duplexcua.envs.web.data import app_data
from duplexcua.envs.web.trial_state import per_trial
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("mastodon")
DISPLAY_NAME = "Cedar Social"
ACCOUNT = USER_EMAIL
STATUS_PATH = re.compile(r"^/@[\w.]+/(\d+)$")


def _path(url):
    return urlparse(url).path.rstrip("/")


def _status_page(ids):
    """The page of one of the statuses whose ids `ids()` returns."""
    def pred(url):
        m = STATUS_PATH.match(_path(url))
        return bool(m) and m.group(1) in ids()
    return pred


@cache
def _dm_thread_ids():
    """Ids of the seeded private-mention messages whose manifest key has one of the prefixes the dataset lists."""
    statuses = load_manifest()["statuses"]
    prefixes = tuple(app_data("mastodon")["facts"]["dm_thread_prefixes"])
    return {statuses[k] for k in statuses if k.startswith(prefixes)}


# Mastodon is a single-page app: opening a post, a profile or a column changes the URL; menus and dialogs (report,
# filter, delete confirmation) do not.
PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "mastodon.dm_progress": lambda url: PREDICATES["mastodon.private_mentions_open"](url) or PREDICATES["mastodon.status_open"](url),
    # the profile editor
    "mastodon.profile_editor": lambda url: _path(url) in ("/profile/edit", "/settings/profile"),
    # a timeline, the conversations, an account or a post, however it was reached
    "mastodon.timeline_workspace": lambda url: _path(url) in ("/home", "/conversations") or _path(url).startswith(("/@", "/search")),
    # any message of a seeded private-mention thread
    "mastodon.dm_thread_open": _status_page(_dm_thread_ids),
    "mastodon.private_mentions_open": lambda url: _path(url) == "/conversations",
    "mastodon.own_profile_open": lambda url: _path(url) == f"/@{USER}",
    "mastodon.status_open": lambda url: STATUS_PATH.match(_path(url)) is not None,
    # the Lists page or the "Create list" form, and a list's "Manage list members" page
    "mastodon.lists_page_open": lambda url: _path(url) in ("/lists", "/lists/new"),
    "mastodon.list_members_open": lambda url: re.fullmatch(r"/lists/\d+/members", _path(url)) is not None,
}

DOM_PREDICATES = PageRules("mastodon", PREDICATES)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/auth/sign_in")
    await page.fill("#user_email", USER_EMAIL)
    await page.fill("#user_password", USER_PASSWORD)
    await page.click("button[type=submit]")
    await page.wait_for_url(lambda url: "/auth/sign_in" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("mastodon", start_url))


_db = per_trial("mastodon", mastodon_db.Reader, lambda reader: reader.close())
VISIBILITY = {"0": "public", "1": "unlisted", "2": "private", "3": "direct", "4": "limited"}
REPORT_CATEGORY = {"0": "other", "1000": "spam", "1500": "legal", "2000": "violation"}


# One statement, one JSON document. Deleted statuses are hidden as soon as Mastodon marks them (deleted_at), before
# the removal worker drops the row.
@cache
def _digest_sql():
    jordan_id = load_manifest()["accounts"][USER]
    return f"""
WITH j AS (SELECT {int(jordan_id)}::bigint AS id)
SELECT json_build_object(
 'statuses', (SELECT coalesce(json_object_agg(s.id::text, json_build_object(
      'visibility', s.visibility::text, 'text', md5(s.text), 'spoiler', md5(s.spoiler_text),
      'edited_at', s.edited_at, 'reply_to', s.in_reply_to_id::text, 'boost_of', s.reblog_of_id::text,
      'media', (SELECT coalesce(json_agg(m.id::text ORDER BY m.id), '[]'::json) FROM media_attachments m
                WHERE m.status_id = s.id))), '{{}}'::json)
    FROM statuses s, j WHERE s.account_id = j.id AND s.deleted_at IS NULL),
 'following', (SELECT coalesce(json_agg(a.username ORDER BY a.username), '[]'::json)
    FROM follows f JOIN accounts a ON a.id = f.target_account_id, j WHERE f.account_id = j.id),
 'blocking', (SELECT coalesce(json_agg(a.username ORDER BY a.username), '[]'::json)
    FROM blocks b JOIN accounts a ON a.id = b.target_account_id, j WHERE b.account_id = j.id),
 'muting', (SELECT coalesce(json_agg(a.username ORDER BY a.username), '[]'::json)
    FROM mutes m JOIN accounts a ON a.id = m.target_account_id, j WHERE m.account_id = j.id),
 'filters', (SELECT coalesce(json_object_agg(cf.id::text, json_build_object(
      'title', cf.phrase, 'context', cf.context, 'action', cf.action,
      'statuses', (SELECT coalesce(json_agg(x.status_id::text ORDER BY x.status_id), '[]'::json)
                   FROM custom_filter_statuses x WHERE x.custom_filter_id = cf.id),
      'keywords', (SELECT coalesce(json_agg(k.keyword ORDER BY k.keyword), '[]'::json)
                   FROM custom_filter_keywords k WHERE k.custom_filter_id = cf.id))), '{{}}'::json)
    FROM custom_filters cf, j WHERE cf.account_id = j.id),
 'reports', (SELECT coalesce(json_object_agg(r.id::text, json_build_object(
      'target', a.username, 'category', r.category::text,
      'statuses', (SELECT coalesce(json_agg(x::text ORDER BY x), '[]'::json) FROM unnest(r.status_ids) x))),
      '{{}}'::json)
    FROM reports r JOIN accounts a ON a.id = r.target_account_id, j WHERE r.account_id = j.id),
 'favourites', (SELECT coalesce(json_agg(f.status_id::text ORDER BY f.status_id), '[]'::json)
    FROM favourites f, j WHERE f.account_id = j.id),
 'bookmarks', (SELECT coalesce(json_agg(b.status_id::text ORDER BY b.status_id), '[]'::json)
    FROM bookmarks b, j WHERE b.account_id = j.id),
 'note', (SELECT md5(coalesce(a.note, '')) FROM accounts a, j WHERE a.id = j.id),
 'pins', (SELECT coalesce(json_agg(p.status_id::text ORDER BY p.status_id), '[]'::json)
    FROM status_pins p, j WHERE p.account_id = j.id),
 'lists', (SELECT coalesce(json_object_agg(l.id::text, json_build_object(
      'title', l.title,
      'members', (SELECT coalesce(json_agg(a.username ORDER BY a.username), '[]'::json)
                  FROM list_accounts la JOIN accounts a ON a.id = la.account_id WHERE la.list_id = l.id))),
      '{{}}'::json)
    FROM lists l, j WHERE l.account_id = j.id))
"""


def state_digest() -> dict:
    """Flat dict read from the database (SELECT-only role; see clients.mastodon_db for why not the REST API):
    Jordan's statuses (visibility, text / content-warning hashes, edit time, reply-to, media; boosts), the accounts
    Jordan follows / blocks / mutes, Jordan's filters, Jordan's reports, favourites and bookmarks, profile bio
    (hash), pinned posts and lists (title, members)."""
    d = json.loads(_db().query(_digest_sql())[0][0])
    statuses = {}
    for sid, s in d["statuses"].items():
        if s["boost_of"]:
            statuses[sid] = {"boost_of": s["boost_of"]}
        else:
            statuses[sid] = {**s, "visibility": VISIBILITY.get(s["visibility"], s["visibility"])}
            del statuses[sid]["boost_of"]
    d["statuses"] = statuses
    for r in d["reports"].values():
        r["category"] = REPORT_CATEGORY.get(r["category"], r["category"])
    return d


def _set_changes(out, prev, cur, key, added, removed):
    a, b = set(prev.get(key, [])), set(cur.get(key, []))
    out += [{"kind": added, "object": x} for x in sorted(b - a)]
    out += [{"kind": removed, "object": x} for x in sorted(a - b)]


def commits(prev: dict, cur: dict) -> list[dict]:
    """Commit events implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    s0, s1 = prev.get("statuses", {}), cur.get("statuses", {})
    for sid in sorted(set(s1) - set(s0)):
        if "boost_of" in s1[sid]:
            out.append({"kind": "mastodon.boosted", "object": s1[sid]["boost_of"]})
        else:
            out.append({"kind": "mastodon.status_posted", "object": sid, "visibility": s1[sid]["visibility"],
                        "reply_to": s1[sid]["reply_to"], "media": s1[sid]["media"]})
    for sid in sorted(set(s0) - set(s1)):
        kind = "mastodon.unboosted" if "boost_of" in s0[sid] else "mastodon.status_deleted"
        out.append({"kind": kind, "object": s0[sid].get("boost_of", sid)})
    edited = ("visibility", "text", "spoiler", "edited_at", "media")  # not reply_to: deleting a post re-parents replies
    for sid in sorted(set(s0) & set(s1)):
        if "boost_of" not in s1[sid] and [s0[sid].get(k) for k in edited] != [s1[sid].get(k) for k in edited]:
            out.append({"kind": "mastodon.status_edited", "object": sid})
    _set_changes(out, prev, cur, "following", "mastodon.followed", "mastodon.unfollowed")
    _set_changes(out, prev, cur, "blocking", "mastodon.blocked", "mastodon.unblocked")
    _set_changes(out, prev, cur, "muting", "mastodon.muted", "mastodon.unmuted")
    _set_changes(out, prev, cur, "favourites", "mastodon.favourited", "mastodon.unfavourited")
    _set_changes(out, prev, cur, "bookmarks", "mastodon.bookmarked", "mastodon.unbookmarked")
    f0, f1 = prev.get("filters", {}), cur.get("filters", {})
    before = {x for f in f0.values() for x in f["statuses"]}
    after = {x for f in f1.values() for x in f["statuses"]}
    out += [{"kind": "mastodon.post_filtered", "object": x} for x in sorted(after - before)]
    out += [{"kind": "mastodon.post_unfiltered", "object": x} for x in sorted(before - after)]
    for fid in sorted(set(f0) | set(f1)):
        a, b = f0.get(fid), f1.get(fid)
        if a is None or b is None or {**a, "statuses": None} != {**b, "statuses": None}:
            out.append({"kind": "mastodon.filter_changed", "object": (b or a)["title"],
                        "change": "created" if a is None else "deleted" if b is None else "edited"})
    _set_changes(out, prev, cur, "pins", "mastodon.pinned", "mastodon.unpinned")
    if "note" in prev and prev["note"] != cur.get("note"):
        out.append({"kind": "mastodon.profile_changed", "object": "note"})
    l0, l1 = prev.get("lists", {}), cur.get("lists", {})
    for lid in sorted(set(l0) | set(l1)):
        a, b = l0.get(lid), l1.get(lid)
        if a is None:
            out.append({"kind": "mastodon.list_created", "object": b["title"]})
            a = {**b, "members": []}
        if b is None:
            out.append({"kind": "mastodon.list_deleted", "object": a["title"]})
            continue
        if a["title"] != b["title"]:
            out.append({"kind": "mastodon.list_renamed", "object": b["title"]})
        if a["members"] != b["members"]:
            out.append({"kind": "mastodon.list_members_changed", "object": b["title"],
                        "changed": sorted(set(a["members"]) ^ set(b["members"]))})
    r0, r1 = prev.get("reports", {}), cur.get("reports", {})
    out += [{"kind": "mastodon.report_submitted", "object": r1[k]["target"], "statuses": r1[k]["statuses"],
             "category": r1[k]["category"]} for k in sorted(set(r1) - set(r0))]
    return out
