"""News (WordPress): login, URL conditions, read-only state digest (SELECT-only DB account) and changes."""
import hashlib
from urllib.parse import parse_qs, urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.news import (USER, USER_PASSWORD, Db, comments_by, profile, report_counts, saved_ids,
                                              story_titles, user_id)
from duplexcua.envs.web.data import app_data
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("news")
DISPLAY_NAME = "Cedar Daily"
ACCOUNT = USER


def _target_slugs():
    """Slugs of the seeded stories that items send the reader to."""
    return app_data("news")["facts"]["target_slugs"]


def _parts(url):
    return [p for p in urlparse(url).path.split("/") if p]


def _story_slug(url):
    """Slug of a story page (/YYYY/MM/DD/<slug>/), else None."""
    p = _parts(url)
    if len(p) == 4 and all(x.isdigit() for x in p[:3]):
        return p[3]
    return None


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "news.lookup_progress": lambda url: _parts(url)[:1] == ["category"] or "s" in parse_qs(urlparse(url).query) or "p" in parse_qs(urlparse(url).query) or (len(_parts(url)) >= 2 and len(_parts(url)[0]) == 4 and len(_parts(url)[1]) == 2 and all(x.isdigit() for x in _parts(url)[:2])),
    # the front page, a section, a search, a date archive or a story
    "news.reading_workspace": lambda url: _parts(url) == [] or _parts(url)[:1] == ["category"] or "s" in parse_qs(urlparse(url).query) or bool(_parts(url)) and _parts(url)[0].isdigit() or "p" in parse_qs(urlparse(url).query),
    "news.story_open": lambda url: _story_slug(url) is not None or "p" in parse_qs(urlparse(url).query),
    "news.target_story_open": lambda url: _story_slug(url) in _target_slugs(),
    "news.saved_page": lambda url: _parts(url) == ["saved-stories"],
    "news.search_page": lambda url: "s" in parse_qs(urlparse(url).query),
    "news.section_page": lambda url: _parts(url)[:1] == ["category"],
    "news.month_archive": lambda url: len(_parts(url)) == 2 and all(x.isdigit() for x in _parts(url)),
    "news.profile_page": lambda url: urlparse(url).path.endswith("/wp-admin/profile.php"),
}

DOM_PREDICATES = PageRules("news", PREDICATES)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/wp-login.php")
    await page.fill("#user_login", USER)
    await page.fill("#user_pass", USER_PASSWORD)
    await page.click("#wp-submit")
    await page.wait_for_url(lambda url: "wp-login.php" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("news", start_url))


def _h(text):
    return hashlib.sha1((text or "").encode()).hexdigest()[:10]


def state_digest() -> dict:
    """Jordan's saved stories ({post id: title}), Jordan's comments ({id: [post, parent, status, text hash]}), the
    report counter of every reported comment ({comment id: count}) and Jordan's public profile (display name,
    nickname, biographical info hash)."""
    with Db() as db:
        uid = user_id(db)
        ids = saved_ids(db, uid)
        titles = story_titles(db, ids)
        return {"saved": {str(i): titles.get(i, "") for i in ids},
                "comments": {str(c["id"]): [c["post"], c["parent"], c["status"], _h(c["text"])]
                             for c in comments_by(db, uid)},
                "reports": {str(k): v for k, v in report_counts(db).items()},
                "profile": (lambda p: [p["display_name"], p["nickname"], _h(p["description"])])(profile(db, uid))}


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    s0, s1 = prev.get("saved", {}), cur.get("saved", {})
    out += [{"kind": "news.saved", "object": s1[i]} for i in sorted(set(s1) - set(s0))]
    out += [{"kind": "news.unsaved", "object": s0[i]} for i in sorted(set(s0) - set(s1))]
    c0, c1 = prev.get("comments", {}), cur.get("comments", {})
    out += [{"kind": "news.comment_posted", "object": i, "on": c1[i][0], "parent": c1[i][1]}
            for i in sorted(set(c1) - set(c0))]
    out += [{"kind": "news.comment_changed", "object": i} for i in sorted(set(c0) & set(c1)) if c0[i] != c1[i]]
    r0, r1 = prev.get("reports", {}), cur.get("reports", {})
    out += [{"kind": "news.comment_reported", "object": i, "reports": r1[i]}
            for i in sorted(r1) if r1[i] > r0.get(i, 0)]
    p0, p1 = prev.get("profile"), cur.get("profile")
    if p0 is not None and p1 is not None and p0 != p1:
        out.append({"kind": "news.profile_changed", "object": USER, "display_name": p1[0], "nickname": p1[1]})
    return out
