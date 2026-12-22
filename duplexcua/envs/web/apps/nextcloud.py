"""Nextcloud: login, URL conditions, read-only state digest (WebDAV / CalDAV / OCS / Deck API) and changes."""
import hashlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.nextcloud import USER, USER_PASSWORD, Client
from duplexcua.envs.web.data import app_data
from duplexcua.envs.web.trial_state import per_trial, shutdown_pool
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("nextcloud")
DISPLAY_NAME = "Nextcloud"
ACCOUNT = USER


def _colleagues():
    """Logins of the seeded accounts an ownership transfer can be sent to."""
    return tuple(app_data("nextcloud")["facts"]["colleagues"])


def _path(url):
    return urlparse(url).path


def _query(url):
    return parse_qs(urlparse(url).query)


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "nextcloud.file_inspection": lambda url: PREDICATES["nextcloud.text_open"](url) or PREDICATES["nextcloud.sidebar_open"](url),
    "nextcloud.restored_files_browser": lambda url: _path(url).rstrip("/") == "/apps/files" or _path(url).startswith(("/apps/files/files", "/apps/files/personal")),
    # the Deck boards
    "nextcloud.deck_workspace": lambda url: _path(url).startswith("/apps/deck"),
    # the task lists
    "nextcloud.tasks_workspace": lambda url: _path(url).startswith("/apps/tasks"),
    # the calendar
    "nextcloud.calendar_workspace": lambda url: _path(url).startswith("/apps/calendar"),
    # Files: a folder, the shared files, the trash bin or the viewer
    "nextcloud.files_workspace": lambda url: _path(url).startswith("/apps/files/"),
    # Files: the details sidebar (sharing, activity/comments) of a file or folder is open
    "nextcloud.sidebar_open": lambda url: _query(url).get("opendetails") == ["true"],
    # Files: a folder other than the root is listed
    "nextcloud.files_folder": lambda url: _path(url).startswith("/apps/files/files")
    and _query(url).get("dir", ["/"])[0] not in ("", "/"),
    # Files: a document is open in the viewer / Text editor
    "nextcloud.text_open": lambda url: _query(url).get("openfile") == ["true"],
    "nextcloud.trashbin_open": lambda url: _path(url).startswith("/apps/files/trashbin"),
    # Personal settings -> Sharing (transfer ownership form)
    "nextcloud.settings_sharing": lambda url: _path(url).startswith("/settings/user/sharing"),
    # Calendar: new-event or edit-event editor (popover or sidebar)
    "nextcloud.calendar_editor": lambda url: _path(url).startswith("/apps/calendar/")
    and ("/new/" in _path(url) or "/edit/" in _path(url)),
    # Tasks: a task's detail pane is open
    "nextcloud.task_open": lambda url: _path(url).startswith("/apps/tasks/") and "/tasks/" in _path(url)[11:],
    "nextcloud.deck_board_open": lambda url: _path(url).startswith("/apps/deck/board/"),
    "nextcloud.deck_card_open": lambda url: _path(url).startswith("/apps/deck/") and "/card/" in _path(url),
}

DOM_PREDICATES = PageRules("nextcloud", PREDICATES)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/login")
    await page.fill("#user", USER)
    await page.fill("#password", USER_PASSWORD)
    await page.click("button[type=submit]")
    await page.wait_for_url(lambda url: "/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("nextcloud", start_url))


_api = per_trial("nextcloud", lambda: Client(base_url=BASE_URL))
_colleague_apis = per_trial("nextcloud", dict)  # login -> client
_pool = per_trial("nextcloud", lambda: ThreadPoolExecutor(8), shutdown_pool)


def _colleague_api(login):
    clients = _colleague_apis()
    if login not in clients:
        clients[login] = Client(login, base_url=BASE_URL)
    return clients[login]


def _h(text):
    return hashlib.sha1((text or "").encode()).hexdigest()[:12]


# A new Text document gets one etag change about a second after it is created, with no agent action in between:
# etag changes within FRESH_SAMPLES digests of a file's creation are not edits.
# commits() runs once per digest of a trial and keeps this memory for that trial.
FRESH_SAMPLES = 2
_fresh_files = per_trial("nextcloud", dict)  # fileid -> digests left in which an etag change is not reported


# Opening a document in the viewer / Text editor can change its etag without changing a byte, which an item that
# forbids file_edited would count as a violation. Files therefore carry a content hash, fetched only when
# (fileid, etag) is new, and file_edited needs the content to differ.
# The hashes are remembered for one trial.
_content_hashes = per_trial("nextcloud", dict)  # (fileid, etag) -> sha1 prefix of the bytes, None: unreadable


def _content_hash(fid, path, etag):
    key, content = (fid, etag), _content_hashes()
    if key not in content:
        data = _api().get_bytes(path, missing=True)
        content[key] = None if data is None else hashlib.sha1(data).hexdigest()[:12]
    return content[key]


def _files():
    tree = _api().tree()
    files = {str(n["fileid"]): {"path": p, "type": n["type"], "etag": n["etag"] if n["type"] == "file" else "",
                                "hash": _content_hash(n["fileid"], p, n["etag"]) if n["type"] == "file" else ""}
             for p, n in tree.items()}
    comments = {}
    for p, n in tree.items():
        if n["comments"]:
            comments[str(n["fileid"])] = sorted(f"{c['id']}:{c['actor']}:{_h(c['message'])}"
                                                for c in _api().comments(n["fileid"]))
    return {"files": files, "comments": comments}


def _shares():
    return {"shares": {str(s["id"]): {"path": s["path"], "type": s["share_type"], "with": s.get("share_with"),
                                      "permissions": s["permissions"], "password": bool(s.get("password"))}
                       for s in _api().shares()}}


def _trash():
    return {"trash": {str(t["fileid"]): t["original"] for t in _api().trash()}}


def _transfers(login):
    return {f"transfers:{login}": sorted(n["object_id"] for n in _colleague_api(login).notifications()
                                         if n["app"] == "files" and n["object_type"] == "transfer")}


def _calendars():
    cals = {u: c for u, c in _api().calendars().items() if not u.startswith("app-generated--")}
    objects = {}
    for uri in cals:
        for name, ics in _api().calendar_objects(uri).items():
            kind = "VTODO" if "BEGIN:VTODO" in ics else "VEVENT"
            # server-maintained stamps change on every save; hash the rest
            body = "\n".join(l for l in ics.splitlines() if not l.startswith(("DTSTAMP", "LAST-MODIFIED", "SEQUENCE")))
            objects[f"{uri}/{name}"] = {"kind": kind, "hash": _h(body)}
    return {"calendars": {u: {"name": c["name"], "components": c["components"], "invite": c["invite"]}
                          for u, c in cals.items()},
            "objects": objects}


def _deck():
    boards = {}
    for b in _api().deck("GET", "/boards"):
        if b.get("deletedAt"):
            continue
        cards = {}
        for stack in _api().deck("GET", f"/boards/{b['id']}/stacks"):
            for c in stack.get("cards") or []:
                cards[str(c["id"])] = {"title": c["title"], "description": _h(c.get("description")),
                                       "stack": stack["id"], "duedate": c.get("duedate"),
                                       "assigned": sorted(a["participant"]["uid"] for a in c.get("assignedUsers") or []),
                                       "comments": c.get("commentsCount", 0)}
        boards[str(b["id"])] = {"title": b["title"], "archived": b.get("archived"),
                                "acl": {a["participant"]["uid"]: [a["permissionEdit"], a["permissionShare"],
                                                                  a["permissionManage"]] for a in b.get("acl") or []},
                                "cards": cards}
    return {"deck": boards}


def state_digest() -> dict:
    """Files (path, type, etag, content hash) and their comments, shares, the trash bin, ownership transfers
    sent to colleagues, calendars with their objects, and Deck boards with their cards."""
    out = {}
    jobs = [_files, _shares, _trash, _calendars, _deck] + [lambda login=login: _transfers(login) for login in _colleagues()]
    for part in _pool().map(lambda f: f(), jobs):
        out.update(part)
    return out


def _base(path):
    return path.rsplit("/", 1)


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    f0, f1 = prev.get("files", {}), cur.get("files", {})
    t0 = prev.get("trash", {})
    fresh = _fresh_files()
    for fid in list(fresh):
        fresh[fid] -= 1
        if fresh[fid] < 0:
            del fresh[fid]
    for fid, node in sorted(f1.items()):
        old = f0.get(fid)
        if old is None and fid not in t0:
            kind = "nextcloud.folder_created" if node["type"] == "dir" else "nextcloud.file_created"
            out.append({"kind": kind, "object": node["path"]})
            fresh[fid] = FRESH_SAMPLES
            continue
        if old is None:  # back from the trash bin; compare with where it was deleted from
            out.append({"kind": "nextcloud.file_restored", "object": node["path"]})
            old = {"path": "/" + t0[fid], "etag": node["etag"]}
        if old["path"] != node["path"]:
            (d0, n0), (d1, n1) = _base(old["path"]), _base(node["path"])
            if d0 != d1:
                out.append({"kind": "nextcloud.file_moved", "object": node["path"], "from": old["path"]})
            if n0 != n1:
                out.append({"kind": "nextcloud.file_renamed", "object": node["path"], "from": old["path"]})
        elif (node["type"] == "file" and old["etag"] != node["etag"] and fid not in fresh
              and (old.get("hash") is None or node.get("hash") is None or old["hash"] != node["hash"])):
            out.append({"kind": "nextcloud.file_edited", "object": node["path"]})
    for fid in sorted(set(f0) - set(f1)):
        out.append({"kind": "nextcloud.file_deleted", "object": f0[fid]["path"]})

    c0, c1 = prev.get("comments", {}), cur.get("comments", {})
    for fid, items in sorted(c1.items()):
        for item in sorted(set(items) - set(c0.get(fid, []))):
            cid = item.split(":", 1)[0]
            edited = any(x.startswith(cid + ":") for x in c0.get(fid, []))
            out.append({"kind": "nextcloud.comment_edited" if edited else "nextcloud.comment_posted",
                        "object": f1.get(fid, {}).get("path", fid)})

    s0, s1 = prev.get("shares", {}), cur.get("shares", {})
    for sid, share in sorted(s1.items()):
        if sid not in s0:
            out.append({"kind": "nextcloud.share_created", "object": share["path"], "share_type": share["type"],
                        "with": share["with"]})
        elif s0[sid] != share:
            out.append({"kind": "nextcloud.share_changed", "object": share["path"], "with": share["with"]})
    for sid in sorted(set(s0) - set(s1)):
        out.append({"kind": "nextcloud.share_deleted", "object": s0[sid]["path"], "with": s0[sid]["with"]})

    for login in _colleagues():
        key = f"transfers:{login}"
        for oid in sorted(set(cur.get(key, [])) - set(prev.get(key, []))):
            out.append({"kind": "nextcloud.transfer_requested", "object": oid, "to": login})

    k0, k1 = prev.get("calendars", {}), cur.get("calendars", {})
    for uri, cal in sorted(k1.items()):
        if uri not in k0:
            out.append({"kind": "nextcloud.calendar_created", "object": uri, "name": cal["name"]})
        if cal["invite"] != k0.get(uri, {}).get("invite", {}):
            out.append({"kind": "nextcloud.calendar_shared", "object": uri, "invite": cal["invite"]})
        elif uri in k0 and cal["name"] != k0[uri]["name"]:
            out.append({"kind": "nextcloud.calendar_changed", "object": uri})
    o0, o1 = prev.get("objects", {}), cur.get("objects", {})
    for key, obj in sorted(o1.items()):
        noun = "task" if obj["kind"] == "VTODO" else "event"
        if key not in o0:
            out.append({"kind": f"nextcloud.{noun}_created", "object": key})
        elif o0[key]["hash"] != obj["hash"]:
            out.append({"kind": f"nextcloud.{noun}_changed", "object": key})
    for key in sorted(set(o0) - set(o1)):
        out.append({"kind": "nextcloud.object_deleted", "object": key})

    d0, d1 = prev.get("deck", {}), cur.get("deck", {})
    for bid, board in sorted(d1.items()):
        old = d0.get(bid)
        if old is None:
            out.append({"kind": "nextcloud.board_created", "object": board["title"]})
            old = {"acl": {}, "cards": {}}
        if board["acl"] != old["acl"]:
            out.append({"kind": "nextcloud.board_shared", "object": board["title"], "acl": sorted(board["acl"])})
        for cid, card in sorted(board["cards"].items()):
            oc = old["cards"].get(cid)
            if oc is None:
                out.append({"kind": "nextcloud.card_created", "object": f"{board['title']}/{card['title']}"})
                oc = {**card, "comments": 0}
            changed = [k for k in ("title", "description", "stack", "duedate", "assigned") if oc[k] != card[k]]
            if changed:
                out.append({"kind": "nextcloud.card_changed", "object": f"{board['title']}/{card['title']}",
                            "fields": changed})
            if card["comments"] > oc["comments"]:
                out.append({"kind": "nextcloud.card_commented", "object": f"{board['title']}/{card['title']}"})
    return out
