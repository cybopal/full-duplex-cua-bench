"""Mattermost: login, URL conditions, read-only state digest (REST API, admin account plus the test user's session
for drafts) and changes."""
import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.mattermost import USER, USER_PASSWORD, Client, jordan_reader
from duplexcua.envs.web.data import app_data
from duplexcua.envs.web.trial_state import per_trial, shutdown_pool
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("mattermost")
DISPLAY_NAME = "Mattermost"
ACCOUNT = USER
# Right after a navigation the page is only a "paragraph: Loading" placeholder for a second or two.
LOADING_MARKERS = ("Loading",)
PERMALINK = re.compile(r"/pl/([a-z0-9]{26})")


def _facts():
    return app_data("mattermost")["facts"]


def _path(url):
    return urlparse(url).path.rstrip("/")


def _ends(*suffixes):
    return lambda url: _path(url).endswith(suffixes)


def _ends_listed(name):
    """A page whose path ends with one of the channel paths the dataset lists under `name`."""
    return lambda url: _path(url).endswith(tuple(_facts()["path_suffixes"][name]))


def _in_join_team(url):
    """Inside one of the seeded teams the test user is not a member of yet."""
    return _path(url).startswith(tuple(_facts()["join_teams"]))


# Mattermost is a single-page app: channel switches change the URL, dialogs (forward, create channel, add members)
# do not.
PREDICATES = {
    # a channel or a direct-message conversation
    "mattermost.channel_workspace": lambda url: "/channels/" in _path(url) or "/messages/" in _path(url),
    # the forward dialog lands in the destination channel
    "mattermost.destination_open": _ends_listed("mattermost.destination_open"),
    # the new private channel is open (right after "Create channel")
    "mattermost.new_channel_open": _ends_listed("mattermost.new_channel_open"),
    # inside the team being joined
    "mattermost.joined_team_open": _in_join_team,
    # the team list of "Join another team", or already inside the team
    "mattermost.joining_team": lambda url: _path(url) == "/select_team" or _in_join_team(url),
    # the direct-message conversation that holds the message to edit
    "mattermost.dm_open": _ends_listed("mattermost.dm_open"),
}

_URL_CONDITIONS = {"path_ends": _ends}
DOM_PREDICATES = PageRules("mattermost", PREDICATES, _URL_CONDITIONS)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/login")
    await page.fill("#input_loginId", USER)
    await page.fill("#input_password-input", USER_PASSWORD)
    await page.press("#input_password-input", "Enter")
    await page.wait_for_url(lambda url: "/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("mattermost", start_url))


_api = per_trial("mattermost", lambda: Client(base_url=BASE_URL))
_reader = per_trial("mattermost", lambda: jordan_reader(BASE_URL))
_pool = per_trial("mattermost", lambda: ThreadPoolExecutor(8), shutdown_pool)
_users = per_trial("mattermost", dict)  # user id -> username


def _username(uid):
    users = _users()
    if uid not in users:
        users.update({u["id"]: u["username"] for u in _api().get("/users", query={"per_page": 200})})
    return users.get(uid, uid)


def _h(text):
    return hashlib.sha1((text or "").encode()).hexdigest()[:10]


def _channel_digest(ch):
    posts = _api().posts(ch["id"])
    members = [m["user_id"] for m in _api().get(f"/channels/{ch['id']}/members", query={"per_page": 200})]
    return f"ch:{ch['id']}", {
        "name": ch["name"], "team_id": ch["team_id"], "type": ch["type"], "display_name": ch["display_name"],
        "header": _h(ch["header"]), "archived": bool(ch["delete_at"]), "creator": _username(ch["creator_id"]) if ch["creator_id"] else "",
        "members": sorted(_username(u) for u in members),
        "posts": {p["id"]: [_username(p["user_id"]), p["type"], _h(p["message"]), p["edit_at"], p["is_pinned"],
                            bool(PERMALINK.search(p["message"])),
                            sorted(set(PERMALINK.findall(p["message"])))] for p in posts}}


def state_digest() -> dict:
    """Flat dict: Jordan's teams, favourites, saved messages and drafts; per channel (every team channel plus Jordan's
    DMs and group messages) its metadata (including a header hash), members and posts (author, type, text hash, edit
    time, pinned, has permalink, forwarded source post IDs). The first six fields retain their old positions."""
    jordan = _api().user(USER)["id"]
    teams = _api().get(f"/users/{jordan}/teams")
    channels = {c["id"]: c for c in _api().get("/channels", query={"per_page": 200, "include_deleted": "true"})}
    channels.update({c["id"]: c for c in _api().get(f"/users/{jordan}/channels", query={"include_deleted": "true"})})
    d = {"teams": sorted(t["name"] for t in teams)}
    favorites, drafts = [], {}
    for t in teams:
        cats = _api().get(f"/users/{jordan}/teams/{t['id']}/channels/categories")["categories"]
        favorites += [cid for c in cats if c["type"] == "favorites" for cid in c["channel_ids"]]
        for x in _reader().get(f"/users/{jordan}/teams/{t['id']}/drafts") or []:
            if (x["message"] or "").strip():
                drafts[f"{x['channel_id']}/{x['root_id']}"] = _h(x["message"])
    d["favorites"] = sorted(set(favorites))
    d["saved"] = sorted(p["name"] for p in (_api().get(f"/users/{jordan}/preferences/flagged_post", missing=True) or [])
                        if p["value"] == "true")
    d["drafts"] = drafts
    d.update(_pool().map(_channel_digest, channels.values()))
    return d


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    t0, t1 = set(prev.get("teams", [])), set(cur.get("teams", []))
    out += [{"kind": "mattermost.team_joined", "object": t} for t in sorted(t1 - t0)]
    out += [{"kind": "mattermost.team_left", "object": t} for t in sorted(t0 - t1)]
    if prev.get("favorites") != cur.get("favorites"):
        out.append({"kind": "mattermost.favorites_changed",
                    "object": sorted(set(prev.get("favorites", [])) ^ set(cur.get("favorites", [])))})
    if prev.get("saved") != cur.get("saved"):
        out.append({"kind": "mattermost.saved_changed",
                    "object": sorted(set(prev.get("saved", [])) ^ set(cur.get("saved", [])))})
    for key in sorted(set(prev.get("drafts", {})) - set(cur.get("drafts", {}))):
        out.append({"kind": "mattermost.draft_deleted", "object": key})

    for key in sorted(k for k in cur if k.startswith("ch:")):
        c, p = cur[key], prev.get(key)
        name = c["name"] if c["type"] in "OP" else "dm:" + ",".join(m for m in c["members"] if m != USER)
        if p is None:
            out.append({"kind": "mattermost.channel_created", "object": name, "type": c["type"]})
            p = {**c, "members": [c["creator"]] if c["creator"] else [], "posts": {}}
        elif [p[k] for k in ("display_name", "type", "archived")] != [c[k] for k in ("display_name", "type", "archived")]:
            out.append({"kind": "mattermost.channel_changed", "object": name})
        if p.get("header", c["header"]) != c["header"]:
            out.append({"kind": "mattermost.header_changed", "object": name})
        m0, m1 = set(p["members"]), set(c["members"])
        if USER in m1 - m0 and key in prev:
            out.append({"kind": "mattermost.channel_joined", "object": name})
        if USER in m0 - m1:
            out.append({"kind": "mattermost.channel_left", "object": name})
        others = (m0 ^ m1) - {USER}
        if others:
            out.append({"kind": "mattermost.members_changed", "object": name, "changed": sorted(others)})
        for pid, post in c["posts"].items():
            old = p["posts"].get(pid)
            if old is None:
                if post[0] == USER and post[1] == "":
                    kind = "mattermost.post_forwarded" if post[5] else "mattermost.message_posted"
                    fields = {"source_post_ids": post[6]} if post[5] and len(post) > 6 else {}
                    out.append({"kind": kind, "object": f"{name}/{pid}", **fields})
                continue
            if old[2:4] != post[2:4]:
                out.append({"kind": "mattermost.message_edited", "object": f"{name}/{pid}"})
            if old[4] != post[4]:
                # author and text hash: post ids are random per image build, so conditions name the post by these
                out.append({"kind": "mattermost.pin_changed", "object": f"{name}/{pid}", "pinned": post[4],
                            "author": post[0], "text_hash": post[2]})
        for pid in sorted(set(p["posts"]) - set(c["posts"])):
            out.append({"kind": "mattermost.post_deleted", "object": f"{name}/{pid}"})
    return out
