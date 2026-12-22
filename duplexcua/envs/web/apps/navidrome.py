"""Navidrome: login, URL conditions, read-only state digest (Subsonic API, the test user's account) and changes."""
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.checks.navidrome import now_playing, playlists, songs, starred_albums
from duplexcua.envs.web.clients.navidrome import USER, USER_PASSWORD, Subsonic
from duplexcua.envs.web.trial_state import per_trial, shutdown_pool
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("navidrome")
DISPLAY_NAME = "Navidrome"
ACCOUNT = USER
# A play is counted (scrobbled) only after half the track has played; give a started track time to get there.
POST_EPISODE_WAIT_S = 5.0


def _route(url):
    """(path, query) of the UI's hash route, e.g. ("/song", {"filter": ['{"title":"tide"}']})."""
    frag = urlparse(url).fragment
    path, _, query = frag.partition("?")
    return path, parse_qs(query)


def _search_results(url):
    path, query = _route(url)
    path = path.rstrip("/")
    # any song / artist list, and any album list (the start page #/album/recentlyAdded has the same search box)
    if not (path in ("/song", "/album", "/artist") or (path.startswith("/album/") and "/show" not in path)):
        return False
    try:
        flt = json.loads(query.get("filter", ["{}"])[0])
    except ValueError:
        return False
    return any(str(flt.get(k) or "").strip() for k in ("title", "name", "q"))


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "navidrome.selection_open": lambda url: _search_results(url) or _route(url)[0].rstrip("/") in ("/song", "/playlist", "/album/starred", "/album/favourites") or re.match(r"^/(album|artist|playlist)/[^/]+/show(?:/|$)", _route(url)[0]) is not None,
    # the library, a search, an album or a playlist
    "navidrome.music_workspace": lambda url: _route(url)[0].startswith(("/album", "/song", "/artist", "/playlist")),
    "navidrome.search_results": _search_results,
    "navidrome.album_page": lambda url: re.match(r"^/album/(?!all$|random$|starred$|topRated$|recentlyAdded$|"
                                                 r"recentlyPlayed$|mostPlayed$)[^/]+/show", _route(url)[0]) is not None,
    "navidrome.artist_page": lambda url: re.match(r"^/artist/[^/]+/show", _route(url)[0]) is not None,
    "navidrome.playlist_page": lambda url: re.match(r"^/playlist/[^/]+/show", _route(url)[0]) is not None,
    "navidrome.playlist_list": lambda url: _route(url)[0].rstrip("/") == "/playlist",
}

_URL_CONDITIONS = {"route_starts": lambda *prefixes: lambda url: _route(url)[0].startswith(prefixes)}
DOM_PREDICATES = PageRules("navidrome", PREDICATES, _URL_CONDITIONS)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/app/#/login")
    await page.fill("input[name=username]", USER)
    await page.fill("input[name=password]", USER_PASSWORD)
    await page.click("button[type=submit]")
    await page.wait_for_url(lambda url: "/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("navidrome", start_url))


_api = per_trial("navidrome", lambda: Subsonic(base_url=BASE_URL))
_pool = per_trial("navidrome", lambda: ThreadPoolExecutor(4), shutdown_pool)


def _annotations():
    """Jordan's non-default song annotations: {song id: [starred, rating, play count]}."""
    return {k: [v["starred"], v["rating"], v["plays"]] for k, v in songs(_api()).items()
            if v["starred"] or v["rating"] or v["plays"]}


def state_digest() -> dict:
    """Flat dict: Jordan's playlists (name, public, comment, ordered song ids), song annotations, now playing, favourite
    albums."""
    jobs = {"playlists": lambda: playlists(_api()), "songs": _annotations, "now_playing": lambda: now_playing(_api()),
            "albums": lambda: starred_albums(_api())}
    keys = list(jobs)
    return dict(zip(keys, _pool().map(lambda k: jobs[k](), keys)))


def _common(seq, other):
    """`seq` restricted to the songs also in `other` (counting duplicates), keeping its order."""
    left, out = Counter(other), []
    for s in seq:
        if left[s] > 0:
            out.append(s)
            left[s] -= 1
    return out


def commits(prev: dict, cur: dict) -> list[dict]:
    """Commit events implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    p0, p1 = prev.get("playlists", {}), cur.get("playlists", {})
    out += [{"kind": "navidrome.playlist_created", "object": p1[k]["name"], "id": k} for k in sorted(set(p1) - set(p0))]
    out += [{"kind": "navidrome.playlist_deleted", "object": p0[k]["name"], "id": k} for k in sorted(set(p0) - set(p1))]
    for k in sorted(set(p1)):
        a = p0.get(k, {"name": p1[k]["name"], "public": False, "comment": "", "tracks": []})
        b = p1[k]
        if (a["name"], a["comment"]) != (b["name"], b["comment"]) and k in p0:
            out.append({"kind": "navidrome.playlist_renamed", "object": b["name"], "id": k, "before": a["name"]})
        if a["public"] != b["public"]:
            out.append({"kind": "navidrome.playlist_public_changed", "object": b["name"], "public": b["public"]})
        ta, tb = a["tracks"], b["tracks"]
        if ta == tb:
            continue
        added = sorted(s for s in set(tb) if tb.count(s) > ta.count(s))
        removed = sorted(s for s in set(ta) if ta.count(s) > tb.count(s))
        out += [{"kind": "navidrome.playlist_tracks_added", "object": b["name"], "song": s} for s in added]
        out += [{"kind": "navidrome.playlist_tracks_removed", "object": b["name"], "song": s} for s in removed]
        # reordered: the songs present before and after are in a different relative order (also when a removal or
        # an addition landed in the same sample)
        if _common(ta, tb) != _common(tb, ta):
            out.append({"kind": "navidrome.playlist_reordered", "object": b["name"], "order": tb})
    s0, s1 = prev.get("songs", {}), cur.get("songs", {})
    for sid in sorted(set(s0) | set(s1)):
        a, b = s0.get(sid, [False, 0, 0]), s1.get(sid, [False, 0, 0])
        if a[0] != b[0]:
            out.append({"kind": "navidrome.starred" if b[0] else "navidrome.unstarred", "object": sid})
        if a[1] != b[1]:
            out.append({"kind": "navidrome.rated", "object": sid, "rating": b[1]})
        if b[2] > a[2]:
            out.append({"kind": "navidrome.play_counted", "object": sid, "plays": b[2]})
    a0, a1 = set(prev.get("albums", [])), set(cur.get("albums", []))
    out += [{"kind": "navidrome.album_starred", "object": a} for a in sorted(a1 - a0)]
    out += [{"kind": "navidrome.album_unstarred", "object": a} for a in sorted(a0 - a1)]
    n0 = set(prev.get("now_playing", []))
    out += [{"kind": "navidrome.play_started", "object": sid} for sid in cur.get("now_playing", []) if sid not in n0]
    return out
