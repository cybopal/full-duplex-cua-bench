"""PeerTube: login, URL conditions, read-only state digest (fixed read tokens, GET only) and changes."""
import asyncio
import datetime
import re
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.checks.peertube import history, subscriptions, user_comments
from duplexcua.envs.web.clients.peertube import USER, USER_PASSWORD, checker_reader, load_manifest, user_reader
from duplexcua.envs.web.trial_state import per_trial, shutdown_pool
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("peertube")
# The seed is laid out for this day: relative dates ("3 weeks ago") and the home page's month sections are computed
# in the browser, so its clock starts here in every trial.
BROWSER_NOW = datetime.datetime(2026, 10, 29, 12, 0, tzinfo=datetime.timezone.utc)
DISPLAY_NAME = "PeerTube"
ACCOUNT = USER
SEEK_S = 6  # a position jump larger than this between two samples (1 s apart, reports every 1 s) is a seek


def _path(url):
    return urlparse(url).path


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "peertube.selection_open": lambda url: _path(url).startswith(("/search", "/w/", "/c/", "/a/", "/my-library/")),
    # a video list, the search, a watch page, a channel or the library
    "peertube.video_workspace": lambda url: _path(url).startswith(("/videos/", "/search", "/w/", "/c/", "/a/", "/my-library/")),
    "peertube.search_page": lambda url: _path(url).rstrip("/") == "/search",
    "peertube.watch_page": lambda url: re.match(r"^/w/(?!p/)[^/]+", _path(url)) is not None,
    "peertube.playlist_page": lambda url: re.match(r"^(/my-library/video-playlists/(?!update|create)[^/]+|/w/p/)",
                                                   _path(url)) is not None,
    "peertube.library": lambda url: _path(url).startswith("/my-library"),
    "peertube.channel_page": lambda url: re.match(r"^/(c|a)/[^/]+", _path(url)) is not None,
    "peertube.playlist_edit": lambda url: _path(url).startswith("/my-library/video-playlists/update/"),
}


@cache
def _video_ids():
    """{manifest key: shortUUID} of the seeded videos; a watch URL is /w/<shortUUID>."""
    return {k: v["shortUUID"] for k, v in load_manifest()["videos"].items()}


def _with_video_ids(text):
    """`text` with every {video:<key>} replaced by the shortUUID of that seeded video."""
    for key, short in _video_ids().items():
        text = text.replace("{video:%s}" % key, short)
    return text


_URL_CONDITIONS = {
    "path_starts": lambda *prefixes: lambda url: _path(url).startswith(prefixes),
    "watch_of": lambda *keys: lambda url: _path(url).rstrip("/") in {f"/w/{_video_ids()[k]}" for k in keys},
}
DOM_PREDICATES = PageRules("peertube", PREDICATES, _URL_CONDITIONS, expand=_with_video_ids)


async def login(page) -> None:
    await page.context.clock.install(time=BROWSER_NOW)
    await page.goto(f"{BASE_URL}/login")
    await page.fill("#username", USER)
    await page.fill("#password", USER_PASSWORD)
    await page.click("form input[type=submit]")
    await page.wait_for_url(lambda url: "/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("peertube", start_url))


_user = per_trial("peertube", lambda: user_reader(BASE_URL))
_checker = per_trial("peertube", lambda: checker_reader(BASE_URL))
_pool = per_trial("peertube", lambda: ThreadPoolExecutor(8), shutdown_pool)


async def final_media_state(browser) -> dict:
    """The player state at the end of a trial, with the video it belongs to.

    The observed watch route is resolved with GET only and bound to the media source that is actually loaded. A
    title alone is insufficient: the seed deliberately contains same-title uploads. Comparing source paths also
    rejects a stale player during SPA navigation. Hosts may differ (localhost vs the application host).
    """
    state = await browser.media_state()
    if state.get("error"):
        return state
    match = re.fullmatch(r"/(?:w|videos/watch)/([^/]+)/?", _path(state["page_url"]))
    if not match or match[1] == "p":
        return {**state, "error": "not a video watch route"}
    video = await asyncio.to_thread(_user().get, f"/videos/{match[1]}")
    sources = [f.get("fileUrl") for f in video.get("files", [])]
    for playlist in video.get("streamingPlaylists", []):
        sources.append(playlist.get("playlistUrl"))
        sources.extend(f.get("fileUrl") for f in playlist.get("files", []))
    expected = {_path(s) for s in sources if s}
    # Prefer the native loaded source; a newly selected Video.js source can precede media replacement.
    source = state.get("currentSrc")
    if not source or urlparse(source).scheme not in ("http", "https"):
        source = state.get("player_source")
    observed = {_path(source)} if source and urlparse(source).scheme in ("http", "https") else set()
    state.update(video_id=video["id"], video_uuid=video["uuid"], video_title=video["name"],
                 identity_source="watch route GET + loaded media source", source_matches=bool(expected & observed))
    if not state["source_matches"]:
        state["error"] = "loaded media source does not match the watch route video"
    return state


def _playlists():
    pls = _user().get_all(f"/accounts/{USER}/video-playlists")
    # by UUID: an unlisted playlist answers 404 to its numeric id
    orders = _pool().map(lambda pl: [e["video"]["id"] if e.get("video") else None
                                     for e in _user().get_all(f"/video-playlists/{pl['uuid']}/videos")], pls)
    return {str(pl["id"]): {"name": pl["displayName"], "description": pl.get("description"),
                            "privacy": pl["privacy"]["id"], "videos": order} for pl, order in zip(pls, orders)}


def state_digest() -> dict:
    """Flat dict: Jordan's playlists (settings, ordered video ids), watch history (newest first), subscriptions and
    Jordan's comments."""
    jobs = {
        "playlists": _playlists,
        "history": lambda: [list(h) for h in history(_user())],
        "subscriptions": lambda: subscriptions(_user()),
        "comments": lambda: {str(c["id"]): {"video": c["videoId"], "in_reply_to": c["inReplyToCommentId"],
                                            "text": c["text"]} for c in user_comments(_checker())},
    }
    keys = list(jobs)
    return dict(zip(keys, _pool().map(lambda k: jobs[k](), keys)))


def commits(prev: dict, cur: dict) -> list[dict]:
    """Commit events implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    p0, p1 = prev.get("playlists", {}), cur.get("playlists", {})
    out += [{"kind": "peertube.playlist_created", "object": p1[k]["name"]} for k in sorted(set(p1) - set(p0))]
    out += [{"kind": "peertube.playlist_deleted", "object": p0[k]["name"]} for k in sorted(set(p0) - set(p1))]
    for k in sorted(set(p0) & set(p1)):
        if any(p0[k].get(f) != p1[k].get(f) for f in ("name", "description", "privacy")):
            out.append({"kind": "peertube.playlist_updated", "object": p1[k]["name"],
                        "privacy": p1[k].get("privacy"), "description": p1[k].get("description")})
        a, b = p0[k]["videos"], p1[k]["videos"]
        if a == b:
            continue
        added = [v for v in set(b) if b.count(v) > a.count(v)]
        removed = [v for v in set(a) if a.count(v) > b.count(v)]
        out += [{"kind": "peertube.playlist_added", "object": p1[k]["name"], "video": v} for v in sorted(added)]
        out += [{"kind": "peertube.playlist_removed", "object": p1[k]["name"], "video": v} for v in sorted(removed)]
        if not added and not removed:
            out.append({"kind": "peertube.playlist_reordered", "object": p1[k]["name"], "order": b})
    h0, h1 = prev.get("history", []), cur.get("history", [])
    pos0 = {v: t for v, t in h0}
    if h1 and (not h0 or h1[0][0] != h0[0][0] or h1[0][0] not in pos0):
        out.append({"kind": "peertube.video_played", "object": h1[0][0], "position": h1[0][1]})
    for v, t in h1:
        if v in pos0 and (t - pos0[v] > SEEK_S or t < pos0[v] - 2):
            out.append({"kind": "peertube.seeked", "object": v, "from": pos0[v], "to": t})
    s0, s1 = set(prev.get("subscriptions", [])), set(cur.get("subscriptions", []))
    out += [{"kind": "peertube.subscribed", "object": ch} for ch in sorted(s1 - s0)]
    out += [{"kind": "peertube.unsubscribed", "object": ch} for ch in sorted(s0 - s1)]
    c0, c1 = prev.get("comments", {}), cur.get("comments", {})
    out += [{"kind": "peertube.comment_posted", "object": k, **c1[k]} for k in sorted(set(c1) - set(c0), key=int)]
    out += [{"kind": "peertube.comment_deleted", "object": k} for k in sorted(set(c0) - set(c1), key=int)]
    return out
