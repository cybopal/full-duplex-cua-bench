"""Apache Answer: login, URL conditions, read-only state digest and changes.

The digest is read over the REST API in a session of the test user's own, since bookmarks and votes are only
visible to their owner.
"""
import hashlib
from functools import cache
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients import seed
from duplexcua.envs.web.clients.answer import USER, USER_EMAIL, USER_PASSWORD, ApiError, jordan_client
from duplexcua.envs.web.data import app_data
from duplexcua.envs.web.trial_state import per_trial
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("answer")
DISPLAY_NAME = "Cedar Q&A"
ACCOUNT = USER_EMAIL


def is_loading(snapshot: str) -> bool:
    """Answer is a single-page app: right after a navigation only the top bar is rendered, so the snapshot's first
    top-level node is the bare "- navigation" instead of the page wrapper "- generic" that holds the bar and the
    content."""
    top = [ln for ln in snapshot.split("### Events", 1)[0].splitlines() if ln.startswith("- ")]
    return bool(top) and top[0].startswith("- navigation")


@cache
def _question_ids():
    return seed.load_manifest("answer")["ids"]


def _question_paths(*keys):
    """Question page paths (/questions/<id>) of seeded questions; ids come from the seed manifest."""
    return {f"/questions/{_question_ids()[k]}" for k in keys}


def _path(url):
    return urlparse(url).path.rstrip("/")


def _on_question(*keys):
    # /questions/<id> or /questions/<id>/<url-title> or /questions/<id>/<answer-id>
    return lambda url: "/".join(_path(url).split("/")[:3]) in _question_paths(*keys)


def _on_question_group(name):
    """A page of one of the seeded questions the dataset lists under `name`."""
    return lambda url: _on_question(*app_data("answer")["facts"]["question_groups"][name])(url)


# Answer is a single-page app; question pages, the bookmarks tab and tag pages each have their own URL, dialogs
# and the comment box do not.
PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "answer.lookup_progress": lambda url: _path(url).startswith(("/search", "/tags/", "/users/", "/posts/")) or (_path(url).startswith("/questions/") and _path(url).split("/")[2].isdigit()),
    "answer.answer_object_open": lambda url: (_path(url).startswith("/questions/") and _path(url).split("/")[2].isdigit()) or (_path(url).startswith("/posts/") and _path(url).endswith("/edit")),
    # the Q&A workspace: the question list, search, a tag, a question or a user page
    "answer.question_workspace": lambda url: _path(url) == "" or _path(url).startswith(("/questions", "/search", "/tags/", "/users/")),
    # the question the user asked for is open
    "answer.target_question_open": _on_question_group("answer.target_question_open"),
    # the test user's bookmarks tab
    "answer.bookmarks_open": lambda url: _path(url) == f"/users/{USER}/bookmarks",
    # the discussion that holds the comment to reply to
    "answer.thread_open": _on_question_group("answer.thread_open"),
    # the open question to answer
    "answer.question_to_answer_open": _on_question_group("answer.question_to_answer_open"),
}

_URL_CONDITIONS = {
    "on_question": _on_question,
    "path_starts": lambda *prefixes: lambda url: _path(url).startswith(prefixes),
}
DOM_PREDICATES = PageRules("answer", PREDICATES, _URL_CONDITIONS)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/users/login")
    await page.get_by_label("Email").fill(USER_EMAIL)
    await page.get_by_label("Password").fill(USER_PASSWORD)
    await page.get_by_role("button", name="Log in").click()
    await page.wait_for_url(lambda url: "/users/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("answer", start_url))


_api = per_trial("answer", lambda: jordan_client(BASE_URL))


def _h(text):
    return hashlib.sha1((text or "").encode()).hexdigest()[:10]


def _read():
    d = {"bookmarks": sorted(q["id"] for q in _api().my_bookmarks()),
         "votes": {v["object_id"]: v["vote_type"] for v in _api().my_votes()}}
    d["questions"] = {q["question_id"]: [_h(q["title"]), q["accepted_answer_id"], q["status"],
                                         sorted(t["slug_name"] for t in q.get("tags") or [])]
                      for q in _api().pages("/api/v1/personal/question/page", {"username": USER, "order": "newest"})}
    d["answers"] = {a["answer_id"]: [a["question_id"], a["update_time"]]
                    for a in _api().pages("/api/v1/personal/answer/page", {"username": USER, "order": "newest"})}
    d["comments"] = {c["comment_id"]: [c["object_id"], _h(c["content"])]
                     for c in _api().pages("/api/v1/personal/comment/page", {"username": USER})}
    d["followed_tags"] = sorted(t["slug_name"] for t in _api().get("/api/v1/tags/following") or [])
    return d


def state_digest() -> dict:
    """Jordan's bookmarks (question ids), votes ({object id: upvote/downvote}), own questions (title hash, accepted
    answer, status, tags), answers (question, edit time), comments (post, text hash) and followed tags."""
    try:
        return _read()
    except ApiError:
        _api().token = None  # session lost (e.g. expired): log in again once
        return _read()


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    b0, b1 = set(prev.get("bookmarks", [])), set(cur.get("bookmarks", []))
    out += [{"kind": "answer.bookmark_added", "object": q} for q in sorted(b1 - b0)]
    out += [{"kind": "answer.bookmark_removed", "object": q} for q in sorted(b0 - b1)]
    v0, v1 = prev.get("votes", {}), cur.get("votes", {})
    out += [{"kind": "answer.vote_changed", "object": o, "vote": v1.get(o, "none")}
            for o in sorted(set(v0) | set(v1)) if v0.get(o) != v1.get(o)]
    q0, q1 = prev.get("questions", {}), cur.get("questions", {})
    for qid in sorted(q1):
        if qid not in q0:
            out.append({"kind": "answer.question_posted", "object": qid})
            continue
        if q0[qid][1] != q1[qid][1]:
            out.append({"kind": "answer.accepted_changed", "object": qid, "accepted": q1[qid][1]})
        if q0[qid][0] != q1[qid][0] or q0[qid][2:] != q1[qid][2:]:
            out.append({"kind": "answer.question_changed", "object": qid})
    for kind, key in (("answer", "answers"), ("comment", "comments")):
        p, c = prev.get(key, {}), cur.get(key, {})
        out += [{"kind": f"answer.{kind}_posted", "object": i, "on": c[i][0]} for i in sorted(set(c) - set(p))]
        out += [{"kind": f"answer.{kind}_edited", "object": i} for i in sorted(set(c) & set(p)) if c[i] != p[i]]
        out += [{"kind": f"answer.{kind}_deleted", "object": i} for i in sorted(set(p) - set(c))]
    if prev.get("followed_tags") != cur.get("followed_tags"):
        out.append({"kind": "answer.tags_followed_changed", "object": cur.get("followed_tags")})
    return out
