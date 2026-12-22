"""Gitea: login, URL conditions, read-only state digest (REST API, admin account) and changes."""
import hashlib
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from duplexcua.envs.web.apps.page_rules import PageRules
from duplexcua.envs.web.clients.gitea import USER_PASSWORD, Client
from duplexcua.envs.web.data import app_data
from duplexcua.envs.web.trial_state import per_trial, shutdown_pool
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("gitea")
USER = "jordan-lee"
DISPLAY_NAME = "Gitea"
ACCOUNT = USER


def _repos():
    """Full names ("owner/name") of the seeded repositories whose state is tracked."""
    return tuple(app_data("gitea")["facts"]["repos"])


def _path(url):
    return urlparse(url).path


PREDICATES = {
    "gitea.editor_open": lambda url: "/_edit/" in _path(url),
    "gitea.compare_page": lambda url: "/compare/" in _path(url),
    "gitea.files_changed": lambda url: re.search(r"/pulls/\d+/files", _path(url)) is not None,
    "gitea.new_issue_page": lambda url: "/issues/new" in _path(url),
    "gitea.release_new": lambda url: "/releases/new" in _path(url),
    "gitea.settings_page": lambda url: "/settings" in _path(url),
    "gitea.wiki_editor": lambda url: "/wiki" in _path(url) and ("_new" in url or "_edit" in url),
    # any page of a repository's wiki, landing page included
    "gitea.wiki_open": lambda url: re.match(r"^/[^/]+/[^/]+/wiki(/|$)", _path(url)) is not None,
}

DOM_PREDICATES = PageRules("gitea", PREDICATES)


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/user/login")
    await page.fill("#user_name", USER)
    await page.fill("#password", USER_PASSWORD)
    await page.click("form.ui.form button.ui.primary.button")
    await page.wait_for_url(lambda url: "/user/login" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("gitea", start_url))


_api = per_trial("gitea", lambda: Client(base_url=BASE_URL))
_pool = per_trial("gitea", lambda: ThreadPoolExecutor(8), shutdown_pool)


def _repo_digest(full):
    api, r = _api(), f"/repos/{full}"
    d = {}
    d["branches"] = {b["name"]: b["commit"]["id"] for b in api.get(f"{r}/branches", query={"limit": 50})}
    prs = api.get(f"{r}/pulls", query={"state": "all", "limit": 50})
    d["prs"] = {str(p["number"]): {"state": p["state"], "merged": bool(p.get("merged")), "title": p["title"],
                                   "body": p.get("body") or "",
                                   "reviewers": sorted(u["login"] for u in p.get("requested_reviewers") or [])}
                for p in prs}
    d["reviews"] = {}
    for n in d["prs"]:
        for rv in api.get(f"{r}/pulls/{n}/reviews") or []:
            d["reviews"][f"{n}/{rv['id']}"] = rv["state"]
    issues = api.get(f"{r}/issues", query={"state": "all", "type": "issues", "limit": 50})
    d["issues"] = {str(i["number"]): {"title": i["title"], "body": i.get("body") or "", "state": i["state"],
                                      "labels": sorted(l["name"] for l in i.get("labels") or []),
                                      "assignees": sorted(u["login"] for u in i.get("assignees") or []),
                                      "milestone": (i.get("milestone") or {}).get("title")}
                   for i in issues}
    d["releases"] = {str(x["id"]): {"tag": x["tag_name"], "name": x.get("name"), "draft": x["draft"],
                                    "prerelease": x["prerelease"], "body": x.get("body") or ""}
                     for x in api.get(f"{r}/releases", query={"limit": 50})}
    d["milestones"] = {m["title"]: m["state"] for m in api.get(f"{r}/milestones", query={"state": "all", "limit": 50})}
    d["collaborators"] = {u["login"]: api.get(f"{r}/collaborators/{u['login']}/permission").get("permission")
                          for u in api.get(f"{r}/collaborators")}
    d["protections"] = {p["rule_name"]: {k: v for k, v in p.items() if k not in ("created_at", "updated_at")}
                        for p in api.get(f"{r}/branch_protections")}
    d["comments"] = {str(c["id"]): c["issue_url"].rsplit("/", 1)[-1]
                     for c in api.get(f"{r}/issues/comments", query={"limit": 50})}
    owner, name = full.split("/")
    d["wiki"] = {title: hashlib.sha1((api.wiki_raw(owner, name, sub) or "").encode()).hexdigest()[:12]
                 for title, sub in api.wiki_pages(owner, name).items()}
    return {f"{full}:{k}": v for k, v in d.items()}


def state_digest() -> dict:
    """Per tracked repository ("<owner>/<name>:<part>"): branches, pull requests, reviews, issues, releases,
    milestones, collaborators, branch protections, comments and wiki page hashes."""
    out = {}
    for part in _pool().map(_repo_digest, _repos()):
        out.update(part)
    return out


def _new(prev, cur, key):
    return sorted(set(cur.get(key, {})) - set(prev.get(key, {})))


def commits(prev: dict, cur: dict) -> list[dict]:
    """Changes implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    for full in _repos():
        def get(d, k):
            return d.get(f"{full}:{k}", {})

        b0, b1 = get(prev, "branches"), get(cur, "branches")
        old_heads = set(b0.values())
        for name in sorted(set(b1) - set(b0)):
            out.append({"kind": "gitea.branch_created", "object": f"{full}:{name}"})
            if b1[name] not in old_heads:  # web editor "commit to a new branch": the branch arrives with a new commit
                out.append({"kind": "gitea.commit_pushed", "object": f"{full}:{name}", "head": b1[name]})
        for name in sorted(set(b0) & set(b1)):
            if b0[name] != b1[name]:
                out.append({"kind": "gitea.commit_pushed", "object": f"{full}:{name}", "head": b1[name]})
        for name in sorted(set(b0) - set(b1)):
            out.append({"kind": "gitea.branch_deleted", "object": f"{full}:{name}"})

        p0, p1 = get(prev, "prs"), get(cur, "prs")
        for n in sorted(set(p1) - set(p0)):
            out.append({"kind": "gitea.pr_opened", "object": f"{full}#{n}"})
        for n in sorted(set(p0) & set(p1)):
            a, b = p0[n], p1[n]
            if b["merged"] and not a["merged"]:
                out.append({"kind": "gitea.merged", "object": f"{full}#{n}"})
            changed = [k for k in ("title", "body", "reviewers", "state") if a[k] != b[k]]
            if b["merged"] and not a["merged"] and "state" in changed:
                changed.remove("state")
            if changed:
                out.append({"kind": "gitea.pr_changed", "object": f"{full}#{n}", "fields": changed})

        r0, r1 = get(prev, "reviews"), get(cur, "reviews")
        for rid, state in sorted(r1.items()):
            if state in ("PENDING", "REQUEST_REVIEW"):
                continue
            if r0.get(rid) in (None, "PENDING"):
                out.append({"kind": "gitea.review_submitted", "object": f"{full}#{rid}", "state": state})

        i0, i1 = get(prev, "issues"), get(cur, "issues")
        for n in sorted(set(i1)):
            if i0.get(n) != i1[n]:
                fields = sorted(k for k in i1[n] if n in i0 and i0[n].get(k) != i1[n][k])
                out.append({"kind": "gitea.issue_changed", "object": f"{full}#{n}",
                            "fields": fields if n in i0 else ["created"]})

        rel0, rel1 = get(prev, "releases"), get(cur, "releases")
        for rid, rel in sorted(rel1.items()):
            if not rel["draft"] and (rid not in rel0 or rel0[rid]["draft"]):
                out.append({"kind": "gitea.release_published", "object": f"{full}:{rel['tag']}"})

        m0, m1 = get(prev, "milestones"), get(cur, "milestones")
        for title, state in sorted(m1.items()):
            if state == "closed" and m0.get(title) != "closed":
                out.append({"kind": "gitea.milestone_closed", "object": f"{full}:{title}"})

        for cid in _new(prev, cur, f"{full}:comments"):
            out.append({"kind": "gitea.comment_posted", "object": f"{full}#{get(cur, 'comments')[cid]}"})

        w0, w1 = get(prev, "wiki"), get(cur, "wiki")
        for title in sorted(set(w0) | set(w1)):
            if w0.get(title) != w1.get(title):
                out.append({"kind": "gitea.wiki_changed", "object": f"{full}:{title}"})

        changed = [k for k in ("collaborators", "protections") if get(prev, k) != get(cur, k)]
        if changed:
            out.append({"kind": "gitea.repo_settings_changed", "object": full, "fields": changed})
    return out
