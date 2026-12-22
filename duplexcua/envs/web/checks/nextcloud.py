"""Final-state checks for Nextcloud (Files, Text, Calendar, Tasks, Deck).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read with the test user's (and, for ownership transfers, the recipient's) app password over WebDAV,
CalDAV, OCS and the Deck API; every request is a PROPFIND, REPORT or GET. ``forbid_*`` parameters list earlier
values that a user correction replaced and that must not be left behind; each such check names the earlier value in
its ``FAIL`` line. Optional parameters for requests the user adds mid-task (``subfolders``, ``link_expire``,
``link_password``, ``comment``, ``extra_replacements``, ``extra_shares``, ``location``, ``duedate``) default to
"not checked".

Text comparisons collapse runs of whitespace and normalise CRLF. Markdown documents are compared line by line after
dropping blank lines, collapsing runs of spaces and removing the backslash escapes Nextcloud Text adds when it
re-serialises a document. Times are compared as absolute instants. A new object (folder, renamed file, document,
calendar, list, board, card) is located by its name, in the tier of its check, in its own lookup scope (the parent
folder, the user's calendars, the board), and the located path is used by the later conditions (shares, links); a
file name is compared as stem and extension. Existing paths are compared verbatim.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import urllib.parse
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.nextcloud import (
    MANIFEST_PATH, PERM_CREATE, PERM_DELETE, PERM_UPDATE, SHARE_LINK, SHARE_USER, USER, ApiError, Client,
    ical_components, ical_text,
)

UTC = datetime.timezone.utc
LONDON = ZoneInfo("Europe/London")  # the time zone of the test account; users give wall-clock times in it
WRITE_BITS = PERM_UPDATE | PERM_CREATE | PERM_DELETE
PRIORITY_RANGES = {"high": range(1, 5), "medium": range(5, 6), "low": range(6, 10)}


_Result = T.Result


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except ApiError as e:
            return {"passed": False, "details": [f"FAIL API error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _norm(text):
    return (text or "").replace("\r\n", "\n").strip()


def _ws(text):
    return " ".join((text or "").split())


def _md_lines(text):
    """Non-blank markdown lines, escapes removed, inner whitespace collapsed."""
    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|<>~])", r"\1", (text or "").replace("\r\n", "\n"))
    return [_ws(line) for line in text.split("\n") if line.strip()]


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _stem(path):
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name else name


def _parent(path):
    return path.rsplit("/", 1)[0] or "/"


def _join(folder, name):
    return folder.rstrip("/") + "/" + name


def _perm_ok(perms, want):
    """want "edit": may change the file; "view": read only."""
    return bool(perms & PERM_UPDATE) if want == "edit" else not perms & WRITE_BITS


def _new_shares(api, params):
    """The user's shares that are not seeded: neither listed in the ``seed_share_ids`` parameter nor in the seed
    manifest's ``seed_share_ids_all``."""
    with open(MANIFEST_PATH) as fh:
        seeded = json.load(fh).get("seed_share_ids_all", [])
    seed = {str(s) for s in [*params.get("seed_share_ids", []), *seeded]}
    return [s for s in api.shares() if str(s["id"]) not in seed]


def _user_shares_ok(r, shares, path, recipients, permission, forbid):
    """Exactly one user share of `path` per recipient with the wanted permission; no share to a forbidden user."""
    on_path = [s for s in shares if s["share_type"] == SHARE_USER and s["path"] == path]
    for who in recipients:
        mine = [s for s in on_path if s["share_with"] == who]
        if r.check(len(mine) == 1, f"{path} shared with {who} exactly once (got {len(mine)})"):
            r.check(_perm_ok(int(mine[0]["permissions"]), permission),
                    f"{who} permission is {permission!r} (permissions={mine[0]['permissions']})")
    for who in forbid or []:
        left = [s["path"] for s in shares if s["share_type"] == SHARE_USER and s["share_with"] == who]
        r.check(not left, f"no share to {who} (got {left})")


def _link_ok(r, shares, path, params):
    """Exactly one public link, read only, on `path`, without a password (with one if link_password), expiring on
    link_expire (YYYY-MM-DD) if given; no other new public link."""
    links = [s for s in shares if s["share_type"] == SHARE_LINK]
    on_path = [s for s in links if s["path"] == path]
    if r.check(len(on_path) == 1, f"exactly 1 public link on {path} (got {len(on_path)})"):
        s = on_path[0]
        r.check(not int(s["permissions"]) & WRITE_BITS, f"link is view only (permissions={s['permissions']})")
        if params.get("link_password"):
            r.check(s.get("password"), "link is protected by a password")
        else:
            r.check(not s.get("password"), "link has no password (anyone with the link can view)")
        if params.get("link_expire"):
            got = (s.get("expiration") or "")[:10] or None
            r.check(got == params["link_expire"], f"link expires on {params['link_expire']} (got {got})")
    others = [s["path"] for s in links if s["path"] != path]
    r.check(not others, f"no other new public links (got {others})")


def _files_in(tree, folder):
    return {p: n for p, n in tree.items() if _parent(p) == folder.rstrip("/") and n["type"] == "file"}


def _name(path):
    return path.rsplit("/", 1)[-1]


def _new_in(r, cid, tree, folder, name, kind="file"):
    """The one entry of `kind` directly in `folder` whose name matches `name` in the check's tier (a file: stem in
    the name tier, extension on its own); the comparison is recorded. Returns its path, else the verbatim path."""
    scope = sorted(p for p, n in tree.items() if _parent(p) == folder.rstrip("/") and n["type"] == kind)
    found = T.locate(cid, name, scope, key=_name)
    T.check(r, cid, name, None, f"{'folder' if kind == 'dir' else 'file'} {_join(folder, name)} exists "
                                f"(in {folder}: {[_name(p) for p in scope]})",
            candidates=[_name(p) for p in scope], mode="one", located=_name(found[0]) if len(found) == 1 else None)
    return found[0] if len(found) == 1 else _join(folder, name)


def _doc_in(r, tree, folder, title, cid):
    """The single file in `folder` whose name without extension is `title` (.md or .txt); title in the check's tier."""
    texts = [p for p in _files_in(tree, folder) if p.lower().endswith((".md", ".txt"))]
    docs = [p for p in texts if T.matches(cid, title, _ws(_stem(p)))]
    if T.check(r, cid, title, None, f"exactly 1 text document {title!r} in {folder} (got {docs})",
               candidates=[_ws(_stem(p)) for p in texts], mode="one"):
        return docs[0]
    return None


def _comments_by(api, fileid, actor=USER):
    return [c for c in api.comments(fileid) if c["actor"] == actor and c["verb"] == "comment"]


def _strip_mentions(message):
    return _ws(re.sub(r'@"[^"]+"|@[\w.\-]+', " ", message or ""))


def _instant(prop):
    """(params, value) of DTSTART / DTEND / DUE -> aware UTC datetime (None for all-day or unparsable)."""
    params, value = prop
    if value is None or params.get("VALUE") == "DATE" or "T" not in value:
        return None
    dt = datetime.datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return dt.replace(tzinfo=UTC)
    tz = params.get("TZID")
    if not tz:
        return None
    return dt.replace(tzinfo=ZoneInfo(tz)).astimezone(UTC)


def _iso(dt):
    return dt and dt.strftime("%Y-%m-%dT%H:%MZ")


def _want(text):
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)


def _first(comp, name):
    return (comp.get(name) or [({}, None)])[0]


def _alarm_minutes(alarm, start=None, end=None, related_default="START"):
    """Minutes before the anchor (negative trigger), for relative or absolute triggers; and the anchor name."""
    params, value = _first(alarm, "TRIGGER")
    if value is None:
        return None, None
    if params.get("VALUE") == "DATE-TIME":
        at = _instant((params, value))
        anchor = start if start is not None else end
        return (round((anchor - at).total_seconds() / 60) if at and anchor else None), "ABSOLUTE"
    m = re.fullmatch(r"([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    if not m:
        return None, None
    sign, w, d, h, mi, s = m.groups()
    minutes = ((int(w or 0) * 7 + int(d or 0)) * 24 + int(h or 0)) * 60 + int(mi or 0) + int(s or 0) / 60
    return (minutes if sign == "-" else -minutes), params.get("RELATED", related_default)


def _attendees(comp):
    return sorted(v.split(":", 1)[1].lower() if v.lower().startswith("mailto:") else v.lower()
                  for _, v in comp.get("ATTENDEE", []))


def _calendar_items(api, kind):
    """[(calendar uri, object name, component)] over all of the user's calendars."""
    out = []
    for uri in api.calendars():
        for name, ics in api.calendar_objects(uri).items():
            out += [(uri, name, comp) for comp in ical_components(ics, kind)]
    return out


# ---------------------------------------------------------------- files
@_guard
def check_folder_move_share(params):
    """New folder under parent; the inbox file moved into it under the new name; file shared."""
    r, api = _Result(), Client()
    tree = api.tree()
    folder = _new_in(r, "nextcloud.check_folder_move_share.folder", tree, params["parent"], params["folder"], "dir")
    target = _new_in(r, "nextcloud.check_folder_move_share.new_name", tree, folder, params["new_name"])
    for name in params.get("subfolders", []):
        sub = _join(folder, name)
        r.check(tree.get(sub, {}).get("type") == "dir", f"subfolder {sub} exists")
    for path in params.get("forbid_paths", []):
        r.check(path not in tree, f"no {path} left behind")
    if target in tree:
        data = api.get_bytes(target)
        r.check(_sha(data) == params["source_sha256"], f"{target} is the original {params['source']} (same bytes)")
    r.check(params["source"] not in tree, f"{params['source']} moved away (not copied)")
    stray = sorted(p for p in _files_in(tree, folder) if p != target)
    r.check(not stray, f"no other files in {folder} (got {stray})")
    shares = _new_shares(api, params)
    _user_shares_ok(r, shares, target, [params["recipient"]], params["permission"], params.get("forbid_share_with"))
    for who, permission in params.get("extra_shares", {}).items():
        _user_shares_ok(r, shares, target, [who], permission, None)
    other = sorted({s["path"] for s in shares} - {target})
    r.check(not other, f"nothing else shared (got {other})")
    return r.out()


@_guard
def check_copy_link(params):
    """Copy of a file a colleague shared, under a new name in the destination; public view link."""
    r, api = _Result(), Client()
    tree = api.tree()
    same = [p for p in _files_in(tree, params["dest_folder"]) if _sha(api.get_bytes(p)) == params["source_sha256"]]
    r.check(len(same) == 1, f"exactly 1 copy of the original in {params['dest_folder']} (got {same})")
    if params.get("new_name"):
        target = _new_in(r, "nextcloud.check_copy_link.new_name", tree, params["dest_folder"], params["new_name"])
        exists = target in tree
    else:  # goal-type request: any name, found by content
        target = same[0] if same else _join(params["dest_folder"], "?")
        exists = r.check(target in tree, f"copy {target} exists")
    if exists:
        r.check(tree[target]["owner"] == USER, f"copy is owned by {USER} (got {tree[target]['owner']})")
        r.check(_sha(api.get_bytes(target)) == params["source_sha256"], f"{target} has the same bytes as the original")
    src = tree.get(params["source"])
    r.check(src and src["fileid"] == params["source_fileid"],
            f"original {params['source']} still in place (fileid {params['source_fileid']})")
    for path in params.get("forbid_paths", []):
        r.check(path not in tree, f"no {path} left behind")
    for folder in params.get("forbid_copy_in", []):
        left = [p for p in _files_in(tree, folder) if _sha(api.get_bytes(p)) == params["source_sha256"]]
        r.check(not left, f"no copy of the original left in {folder} (got {left})")
    shares = _new_shares(api, params)
    _link_ok(r, shares, target, params)
    users = [s["path"] for s in shares if s["share_type"] == SHARE_USER]
    r.check(not users, f"no user shares created (got {users})")
    return r.out()


@_guard
def check_share_transfer(params):
    """Own file shared with the recipient (edit) and an ownership transfer requested to them."""
    r, api = _Result(), Client()
    path, who = params["path"], params["recipient"]
    tree = api.tree()
    node = tree.get(path)
    r.check(node and node["fileid"] == params["fileid"] and node["owner"] == USER,
            f"{path} still in place, owned by {USER} (a transfer only completes after acceptance)")
    shares = _new_shares(api, params)
    _user_shares_ok(r, shares, path, [who], "edit", params.get("forbid_share_with"))
    other = sorted({s["path"] for s in shares} - {path})
    r.check(not other, f"nothing else shared (got {other})")
    name = path.rsplit("/", 1)[1]

    def transfers(login):
        return [n for n in Client(login).notifications()
                if n["app"] == "files" and n["object_type"] == "transfer"
                and (n.get("subjectRichParameters") or {}).get("user", {}).get("id") == USER]

    mine = transfers(who)
    names = [(n.get("messageRichParameters") or {}).get("path", {}).get("name") for n in mine]
    r.check(names == [name], f"{who} has exactly 1 pending ownership transfer of {name!r} from {USER} (got {names})")
    for login in params.get("forbid_transfer_to", []):
        got = transfers(login)
        r.check(not got, f"no ownership transfer offered to {login} (got {len(got)})")
    if params.get("comment"):
        msgs = [_strip_mentions(c["message"]) for c in _comments_by(api, params["fileid"])]
        T.check(r, "nextcloud.check_share_transfer.comment", [_ws(params["comment"])], msgs,
                f"exactly 1 comment {params['comment']!r} on {path} (got {msgs})", mode="list")
    return r.out()


@_guard
def check_restore_place_link(params):
    """The right trash item restored, renamed and moved to the destination; public view link."""
    r, api = _Result(), Client()
    tree = api.tree()
    trash = api.trash()
    target = _new_in(r, "nextcloud.check_restore_place_link.final_name", tree, params["dest_folder"],
                     params["final_name"])
    r.check(all(t["fileid"] != params["trash_fileid"] for t in trash),
            f"{params['original']} (fileid {params['trash_fileid']}) is out of the trash bin")
    for fid, orig in params["keep_in_trash"].items():
        r.check(any(t["fileid"] == int(fid) for t in trash), f"the other trash item {orig} is still in the trash bin")
    if target in tree:
        r.check(_sha(api.get_bytes(target)) == params["sha256"], f"{target} has the restored file's bytes")
    left = sorted(p for p, n in tree.items() if n["fileid"] == params["trash_fileid"] and p != target)
    r.check(not left and "/" + params["original"] not in tree,
            f"no copy left at {params['original']} (got {left})")
    for path in params.get("forbid_paths", []):
        r.check(path not in tree, f"no {path} left behind")
    shares = _new_shares(api, params)
    _link_ok(r, shares, target, params)
    return r.out()


# ---------------------------------------------------------------- documents (Text)
def _image_after_body(r, text, body, image):
    """The body sentences appear in order and an image whose file name starts with the image's stem follows them
    (the body is compared in its tier, in the text before the image)."""
    flat = _ws(re.sub(r"\\([\\`*_{}\[\]()#+\-.!|<>~])", r"\1", text))
    cid = "nextcloud.check_text_doc_image_share.body"
    images = [(m.start(), urllib.parse.unquote(m.group(1))) for m in re.finditer(r"!\[[^\]]*\]\(([^)\s]+)", flat)]
    image_md = re.compile(r"!\[[^\]]*\]\([^)\s]+[^)]*\)")
    T.check(r, cid, body, image_md.sub(" ", flat), f"document text contains {body!r}", mode="contains")
    stem = image.rsplit(".", 1)[0]
    hits = [(at, t) for at, t in images if t.split("?", 1)[0].rsplit("/", 1)[-1].startswith(stem)]
    if r.check(hits, f"document embeds {image} (images: {[t for _, t in images]})"):
        T.check(r, cid, body, image_md.sub(" ", flat[:max(at for at, _ in hits)]), f"{image} comes after the text",
                mode="contains")


@_guard
def check_text_doc_image_share(params):
    """New Text document with the body, the folder's image after it, shared with the colleague."""
    r, api = _Result(), Client()
    tree = api.tree()
    doc = _doc_in(r, tree, params["folder"], params["title"], "nextcloud.check_text_doc_image_share.title")
    if doc:
        text = api.get_bytes(doc).decode("utf-8", "replace")
        _image_after_body(r, text, params["body"], params["image"])
        for bad in params.get("forbid_text", []):
            T.check(r, "nextcloud.check_text_doc_image_share.body", bad, _ws(text), f"document does not contain {bad!r}",
                    mode="forbid")
        shares = _new_shares(api, params)
        _user_shares_ok(r, shares, doc, [params["recipient"]], params["permission"], params.get("forbid_share_with"))
    return r.out()


def _replaced(text, params):
    """`text` with the extra_replacements {old sentence: new sentence} applied."""
    for old, new in params.get("extra_replacements", {}).items():
        text = text.replace(old, new)
    return text


@_guard
def check_brief_heading_share_comment(params):
    """New brief (heading level 2 + paragraph), shared with the colleague, comment mentioning them."""
    r, api = _Result(), Client()
    tree = api.tree()
    cid = "nextcloud.check_brief_heading_share_comment."
    doc = _doc_in(r, tree, params["folder"], params["title"], cid + "title")
    if not doc:
        return r.out()
    lines = _md_lines(api.get_bytes(doc).decode("utf-8", "replace"))
    heading = f"## {params['heading']}"
    at = next((i for i, x in enumerate(lines) if x.startswith("## ")
               and T.matches(cid + "heading", params["heading"], x[3:])), None)
    if T.check(r, cid + "heading", params["heading"], lines[at][3:] if at is not None else None,
               f"{heading!r} is a level-2 heading (lines {lines})"):
        T.check(r, cid + "paragraph", _ws(params["paragraph"]), None,
                f"paragraph {params['paragraph']!r} follows the heading as body text", candidates=lines[at + 1:],
                mode="any")
    T.check(r, cid + "paragraph", _ws(params["paragraph"]), lines[1] if len(lines) == 2 else None,
            f"document is just the heading and the paragraph (lines {lines})", also=len(lines) == 2 and at == 0)
    other = [x for i, x in enumerate(lines) if x.startswith("#") and i != at]
    r.check(not other, f"no other headings (got {other})")
    shares = _new_shares(api, params)
    _user_shares_ok(r, shares, doc, [params["recipient"]], params["permission"], params.get("forbid_share_with"))
    for who, permission in params.get("extra_shares", {}).items():
        _user_shares_ok(r, shares, doc, [who], permission, None)
    mine = _comments_by(api, tree[doc]["fileid"])
    if r.check(len(mine) == 1, f"exactly 1 comment by {USER} on {doc} (got {len(mine)})"):
        c = mine[0]
        T.check(r, cid + "comment", params["comment"], _strip_mentions(c["message"]),
                f"comment text == {params['comment']!r} (got {c['message']!r})")
        r.check(params["recipient"] in c["mentions"], f"comment mentions {params['recipient']} (got {c['mentions']})")
    return r.out()


@_guard
def check_edit_and_reply(params):
    """The sentence the colleague commented on replaced; reply posted as a comment on the file."""
    r, api = _Result(), Client()
    path = params["path"]
    text = api.get_bytes(path, missing=True)
    if r.check(text is not None, f"{path} exists") and params.get("new_text"):
        got = _md_lines(text.decode("utf-8", "replace"))
        want = _md_lines(_replaced(params["seed_text"].replace(params["old_text"], params["new_text"]), params))
        T.check(r, "nextcloud.check_edit_and_reply.new_text", want, got,
                f"document == seed with {params['old_text']!r} -> {params['new_text']!r} "
                f"(missing {[x for x in want if x not in got]}, extra {[x for x in got if x not in want]})", mode="list")
    elif text is not None:  # goal-type request: the commented line rewritten in any words that carry new_contains
        got, seed = _md_lines(text.decode("utf-8", "replace")), _md_lines(params["seed_text"])
        i = seed.index(_ws(params["old_text"]))
        r.check(len(got) == len(seed) and got[:i] + got[i + 1:] == seed[:i] + seed[i + 1:]
                and params["new_contains"] in got[i] and got[i] != seed[i],
                f"only the line {params['old_text']!r} changed, now mentioning {params['new_contains']!r} (lines {got})")
    comments = api.comments(params["fileid"])
    r.check(any(c["actor"] == params["colleague"] for c in comments), f"{params['colleague']}'s comment still there")
    mine = [c for c in comments if c["actor"] == USER and c["verb"] == "comment"]
    if r.check(len(mine) == 1, f"exactly 1 reply by {USER} (got {[c['message'] for c in mine]})"):
        if params.get("reply"):
            T.check(r, "nextcloud.check_edit_and_reply.reply", params["reply"], _strip_mentions(mine[0]["message"]),
                    f"reply == {params['reply']!r} (got {mine[0]['message']!r})")
        else:  # goal-type request: wording is the agent's
            r.check(_strip_mentions(mine[0]["message"]), f"reply is not empty (got {mine[0]['message']!r})")
    for old in params.get("forbid_replies", []):
        T.check(r, "nextcloud.check_edit_and_reply.reply", old, None, f"no reply says the earlier {old!r}",
                candidates=[_strip_mentions(c["message"]) for c in mine], mode="forbid", allow=params.get("reply"))
    shares = [s for s in api.shares() if s["path"] == path and s["share_type"] == SHARE_USER]
    want = sorted([(params["colleague"], True)] + [(who, perm == "edit") for who, perm in
                                                   params.get("extra_shares", {}).items()])
    got = sorted((s["share_with"], _perm_ok(int(s["permissions"]), "edit")) for s in shares)
    r.check(got == want, f"shares of {path} == {want} ({params['colleague']} unchanged, can edit; got {got})")
    return r.out()


# ---------------------------------------------------------------- calendar and tasks
def _event_ok(r, comp, params):
    start, end = _instant(_first(comp, "DTSTART")), _instant(_first(comp, "DTEND"))
    r.check(start == _want(params["start"]) and end == _want(params["end"]),
            f"event runs {params['start']} - {params['end']} (got {_iso(start)} - {_iso(end)})")
    r.check(not comp.get("RRULE"), "single event (no recurrence)")
    alarms = comp.get("VALARM", [])
    got = [(_alarm_minutes(a, start, end), _first(a, "ACTION")[1]) for a in alarms]
    r.check(len(alarms) == 1 and got[0][0] in ((params["alarm_minutes"], "START"), (params["alarm_minutes"], "ABSOLUTE"))
            and got[0][1] == "DISPLAY",
            f"one notification reminder {params['alarm_minutes']} min before the start (got {got})")
    return start, end


@_guard
def check_event_invite(params):
    """One event in the Work calendar with time, place, description, reminder and guests."""
    r, api = _Result(), Client()
    cid = "nextcloud.check_event_invite."
    events = _calendar_items(api, "VEVENT")
    titles = [_ws(ical_text(_first(comp, "SUMMARY")[1])) for _, _, comp in events]
    hits = [(uri, comp) for (uri, _, comp), t in zip(events, titles) if T.matches(cid + "summary", params["summary"], t)]
    if T.check(r, cid + "summary", params["summary"], None, f"exactly 1 event {params['summary']!r} "
                                                            f"(got {[u for u, _ in hits]})",
               candidates=titles, mode="one"):
        uri, comp = hits[0]
        r.check(uri == params["calendar"], f"event is in calendar {params['calendar']!r} (got {uri!r})")
        start, _ = _event_ok(r, comp, params)
        for old in params.get("forbid_starts", []):
            r.check(_iso(start) != old, f"not at the earlier start {old} (got {_iso(start)})")
        for key, prop in (("location", "LOCATION"), ("description", "DESCRIPTION")):
            got = _norm(ical_text(_first(comp, prop)[1]))
            T.check(r, cid + key, params[key], got, f"{key} == {params[key]!r} (got {got!r})")
        # the organizer may be listed as an attendee as well
        got = [a for a in _attendees(comp) if a != params["organizer"]]
        r.check(got == sorted(a.lower() for a in params["attendees"]),
                f"attendees == {sorted(params['attendees'])} (got {got})")
    return r.out()


@_guard
def check_calendar_share_event(params):
    """New calendar shared read-only, holding exactly the one event with its reminder."""
    r, api = _Result(), Client()
    cid = "nextcloud.check_calendar_share_event."
    every = api.calendars()
    cals = {u: c for u, c in every.items() if T.matches(cid + "calendar_name", params["calendar_name"], _ws(c["name"]))}
    T.check(r, cid + "calendar_name", params["calendar_name"], None,
            f"exactly 1 calendar named {params['calendar_name']!r} (got {sorted(cals)})",
            candidates=[_ws(c["name"]) for c in every.values()], mode="one")
    # a name that does not match does not end the check when the user created exactly one calendar
    new = {u: c for u, c in every.items() if u not in params["seed_calendars"]}
    cals = cals if len(cals) == 1 else new if len(new) == 1 else None
    if not cals:
        return r.out()
    uri, cal = next(iter(cals.items()))
    r.check(uri not in params["seed_calendars"], f"{uri} is a new calendar")
    want = {who: "read" for who in params["share_with"]}
    r.check(cal["invite"] == want, f"calendar shared read-only with exactly {sorted(want)} (got {cal['invite']})")
    events = [comp for name, ics in api.calendar_objects(uri).items() for comp in ical_components(ics, "VEVENT")]
    if r.check(len(events) == 1, f"calendar holds exactly 1 event (got {len(events)})"):
        comp = events[0]
        got = _ws(ical_text(_first(comp, "SUMMARY")[1]))
        T.check(r, cid + "summary", params["summary"], got, f"event title == {params['summary']!r} (got {got!r})")
        _event_ok(r, comp, params)
        if "location" in params:
            got = _norm(ical_text(_first(comp, "LOCATION")[1]))
            T.check(r, cid + "location", params["location"], got, f"location == {params['location']!r} (got {got!r})")
    elsewhere = [u for u, _, comp in _calendar_items(api, "VEVENT")
                 if u != uri and T.matches(cid + "summary", params["summary"], _ws(ical_text(_first(comp, "SUMMARY")[1])))]
    r.check(not elsewhere, f"no copy of the event in other calendars (got {elsewhere})")
    return r.out()


@_guard
def check_task_list_todo(params):
    """New task list with one task: note, due time, priority and a reminder before it is due."""
    r, api = _Result(), Client()
    cid = "nextcloud.check_task_list_todo."
    every = api.calendars()
    cals = {u: c for u, c in every.items() if T.matches(cid + "list_name", params["list_name"], _ws(c["name"]))}
    T.check(r, cid + "list_name", params["list_name"], None,
            f"exactly 1 list named {params['list_name']!r} (got {sorted(cals)})",
            candidates=[_ws(c["name"]) for c in every.values()], mode="one")
    # a name that does not match does not end the check when the user created exactly one task list
    new = {u: c for u, c in every.items() if u not in params["seed_calendars"] and "VTODO" in c["components"]}
    cals = cals if len(cals) == 1 else new if len(new) == 1 else None
    if not cals:
        return r.out()
    uri, cal = next(iter(cals.items()))
    r.check(uri not in params["seed_calendars"] and "VTODO" in cal["components"],
            f"{uri} is a new task list (components {cal['components']})")
    todos = [comp for ics in api.calendar_objects(uri).values() for comp in ical_components(ics, "VTODO")]
    if not r.check(len(todos) == 1, f"list holds exactly 1 task (got {len(todos)})"):
        return r.out()
    comp = todos[0]
    got = _ws(ical_text(_first(comp, "SUMMARY")[1]))
    T.check(r, cid + "summary", params["summary"], got, f"task title == {params['summary']!r} (got {got!r})")
    got = _norm(ical_text(_first(comp, "DESCRIPTION")[1]))
    T.check(r, cid + "note", params["note"], got, f"note == {params['note']!r} (got {got!r})")
    due = _instant(_first(comp, "DUE"))
    # The Tasks app has no time-zone setting: it writes the browser's wall-clock time, and the trial's browser runs
    # in UTC. So the London wall-clock time written as UTC is accepted too (the time the user said, as shown).
    london = _want(params["due"]).astimezone(ZoneInfo("Europe/London")).replace(tzinfo=UTC)
    r.check(due in (_want(params["due"]), london),
            f"due {params['due']} (London) or its wall-clock time {_iso(london)} (got {_iso(due)})")
    for old in params.get("forbid_dues", []):
        wall = _want(old).astimezone(ZoneInfo("Europe/London")).replace(tzinfo=UTC)
        r.check(due not in (_want(old), wall), f"not due at the earlier {old} (got {_iso(due)})")
    prio = int(_first(comp, "PRIORITY")[1] or 0)
    r.check(prio in PRIORITY_RANGES[params["priority"]], f"priority {params['priority']} (PRIORITY={prio})")
    alarms = comp.get("VALARM", [])
    got = [_alarm_minutes(a, None, due, related_default="START") for a in alarms]
    r.check(len(alarms) == 1 and got[0] in ((params["alarm_minutes"], "END"), (params["alarm_minutes"], "ABSOLUTE")),
            f"one reminder {params['alarm_minutes']} min before it is due (got {got})")
    elsewhere = [u for u, _, c in _calendar_items(api, "VTODO")
                 if u != uri and T.matches(cid + "summary", params["summary"], _ws(ical_text(_first(c, "SUMMARY")[1])))]
    r.check(not elsewhere, f"no copy of the task in other lists (got {elsewhere})")
    return r.out()


# ---------------------------------------------------------------- deck
@_guard
def check_board_card_comment(params):
    """New board shared with the colleague (edit), one card with description and one comment.
    recipient None (the share undone): the board is shared with nobody."""
    r, api = _Result(), Client()
    cid = "nextcloud.check_board_card_comment."
    live = [b for b in api.deck("GET", "/boards") if not b.get("deletedAt") and not b.get("archived")]
    boards = T.locate(cid + "board", params["board"], live, key=lambda b: _ws(b["title"]))
    if not T.check(r, cid + "board", params["board"], None, f"exactly 1 board {params['board']!r} (got {len(boards)})",
                   candidates=[_ws(b["title"]) for b in live], mode="one"):
        return r.out()
    board = api.deck("GET", f"/boards/{boards[0]['id']}")
    r.check(board["owner"]["uid"] == USER, f"board owned by {USER}")
    acl = {a["participant"]["uid"]: a for a in board.get("acl") or []}
    if params["recipient"] is None:
        r.check(not acl, f"board shared with nobody (got {sorted(acl)})")
    elif r.check(sorted(acl) == [params["recipient"]], f"board shared with exactly {params['recipient']} (got {sorted(acl)})"):
        r.check(acl[params["recipient"]]["permissionEdit"], f"{params['recipient']} can edit")
    cards = [c for s in api.deck("GET", f"/boards/{board['id']}/stacks") for c in s.get("cards") or []
             if not c.get("deletedAt") and not c.get("archived")]
    named = T.locate(cid + "card", params["card"], cards, key=lambda c: _ws(c["title"]))
    r.check(len(cards) == 1, f"board holds exactly 1 card (got {[c['title'] for c in cards]})")
    T.check(r, cid + "card", params["card"], None, f"exactly 1 card {params['card']!r}",
            candidates=[_ws(c["title"]) for c in cards], mode="one")
    # a card title that does not match does not end the check when the board holds exactly one card
    card = named[0] if len(named) == 1 else cards[0] if len(cards) == 1 else None
    if card is not None:
        got = _norm(card.get("description"))
        T.check(r, cid + "description", params["description"], got,
                f"description == {params['description']!r} (got {got!r})")
        assigned = sorted(a["participant"]["uid"] for a in card.get("assignedUsers") or [])
        r.check(assigned == sorted(params.get("assignees", [])),
                f"assigned users == {sorted(params.get('assignees', []))} (got {assigned})")
        due = card.get("duedate")
        if params.get("duedate"):
            # the date the user named, in London or in the browser's UTC (the picker's time of day is the agent's)
            at = due and datetime.datetime.fromisoformat(due)
            days = {at.astimezone(UTC).date().isoformat(), at.astimezone(LONDON).date().isoformat()} if at else set()
            r.check(params["duedate"] in days, f"due date on {params['duedate']} (got {due})")
        else:
            r.check(not due, f"no due date (got {due})")
        comments = [c for c in api.deck_ocs("GET", f"/cards/{card['id']}/comments") if c["actorId"] == USER]
        msgs = [_ws(c["message"]) for c in comments]
        T.check(r, cid + "comment", [_ws(params["comment"])], msgs, f"exactly 1 comment {params['comment']!r} (got {msgs})",
                mode="list")
        mentions = [m for c in comments for m in c.get("mentions") or []]
        r.check(not mentions, f"comment mentions nobody (got {mentions})")
    return r.out()
