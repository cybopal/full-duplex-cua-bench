"""Final-state checks for Gitea (code hosting).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over the Gitea REST API with the administrator account of the seed, read-only. Dictated text is
compared after collapsing runs of whitespace, line breaks included; file contents ignore a missing or extra
trailing newline. A release tag and a code edit are compared verbatim.
"""
from __future__ import annotations

import fnmatch
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.gitea import ApiError, Client

WIP_PREFIXES = ("wip", "[wip]", "draft", "[draft]")


_Result = T.Result


def _norm(text):
    return (text or "").replace("\r\n", "\n").strip()


def _ws(text):
    """Dictated text compared with runs of whitespace (incl. line breaks) collapsed: an agent may put an added
    sentence on its own line, which the user did not rule out."""
    return " ".join(_norm(text).split())


def _norm_file(text):
    return (text or "").replace("\r\n", "\n").rstrip("\n")


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except ApiError as e:
            return {"passed": False, "details": [f"FAIL API error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _review_comments(api, repo, number, review_id):
    return api.get(f"{repo}/pulls/{number}/reviews/{review_id}/comments")


def _comment_key(c):
    return (c["path"], c.get("position") or 0, _ws(c["body"]))


@_guard
def check_branch_commit_pr(params):
    """Branch from main, one web commit replacing old_text, PR to main, reviewers requested."""
    r, api = _Result(), Client()
    repo = f"/repos/{params['owner']}/{params['repo']}"
    base, base_sha, branch, path = params["base_branch"], params["base_sha"], params["branch"], params["path"]

    main = api.get(f"{repo}/branches/{base}", missing=True)
    r.check(main and main["commit"]["id"] == base_sha,
            f"{base} unchanged at seed head {base_sha[:10]} (now {main and main['commit']['id'][:10]})")

    names = [b["name"] for b in api.get(f"{repo}/branches", query={"limit": 50}) if b["name"] != base]
    found = T.locate("gitea.check_branch_commit_pr.branch", branch, names)
    T.check(r, "gitea.check_branch_commit_pr.branch", branch, None, f"branch {branch} exists (branches {names})",
            candidates=names, mode="one", located=found[0] if len(found) == 1 else None)
    branch = found[0] if len(found) == 1 else branch
    br = api.get(f"{repo}/branches/{branch}", missing=True) if len(found) == 1 else None
    if br:
        head = br["commit"]["id"]
        commit = api.get(f"{repo}/git/commits/{head}")
        parents = [p["sha"] for p in commit["parents"]]
        r.check(parents == [base_sha],
                f"branch is exactly 1 commit on top of seed {base} head (head parents={[p[:10] for p in parents]})")
        message = _norm(commit["commit"]["message"])
        subject = message.split("\n", 1)[0].strip()
        # The user dictates the subject line; an extra description body is not a deviation.
        T.check(r, "gitea.check_branch_commit_pr.commit_message", params["commit_message"], subject,
                f"commit subject == {params['commit_message']!r} (got {message!r})")
        files = sorted(f["filename"] for f in commit.get("files") or [])
        r.check(files == [path], f"commit changes only {path} (got {files})")
        old = api.file_text(params["owner"], params["repo"], path, base_sha) or ""
        new = api.file_text(params["owner"], params["repo"], path, head)
        expected = old.replace(params["old_text"], params["new_text"], 1)
        T.check(r, "gitea.check_branch_commit_pr.new_text", _norm_file(expected), _norm_file(new) if new is not None else None,
                f"{path} differs from seed exactly by {params['old_text']!r} -> {params['new_text']!r}",
                also=old.count(params["old_text"]) == 1 and new is not None)

    pulls = [p for p in api.get(f"{repo}/pulls", query={"state": "open", "limit": 50})
             if p["head"]["ref"] == branch and p["base"]["ref"] == base]
    if r.check(len(pulls) == 1, f"exactly 1 open PR {branch} -> {base} (got {len(pulls)})"):
        pr = pulls[0]
        title, body = _norm(pr["title"]), _norm(pr["body"])
        T.check(r, "gitea.check_branch_commit_pr.pr_title", params["pr_title"], title,
                f"PR title == {params['pr_title']!r} (got {title!r})")
        T.check(r, "gitea.check_branch_commit_pr.pr_body", params["pr_body"], body,
                f"PR body == {params['pr_body']!r} (got {body!r})")
        r.check(not title.lower().startswith(WIP_PREFIXES), "PR is not marked WIP/draft")
        reviewers = sorted(u["login"] for u in pr.get("requested_reviewers") or [])
        teams = pr.get("requested_reviewers_teams") or []
        r.check(reviewers == sorted(params["reviewers"]) and not teams,
                f"requested reviewers == {sorted(params['reviewers'])} (got {reviewers}, teams={len(teams)})")
        for old in params.get("forbid_reviewers") or []:
            r.check(old not in reviewers, f"old reviewer {old} no longer requested (got {reviewers})")
    return r.out()


@_guard
def check_review_approve_merge(params):
    """Approve with a line comment inside the review, merge commit, source branch deleted; the
    reviewer has exactly one submitted review that is not dismissed (an older one would keep an old summary).

    merge_style "merge" (default) wants a 2-parent merge commit; "squash" wants main's new head to be a
    new single commit on top of the PR's merge base whose tree carries every file the PR changed.
    """
    r, api = _Result(), Client()
    repo = f"/repos/{params['owner']}/{params['repo']}"
    number = params["pr_number"]
    want = (params["path"], params["line"], _ws(params["comment"]))
    cid = "gitea.check_review_approve_merge."

    reviews = [rv for rv in api.get(f"{repo}/pulls/{number}/reviews")
               if rv["user"]["login"] == params["reviewer"] and not rv.get("dismissed")]
    submitted = [rv["state"] for rv in reviews if rv["state"] in ("APPROVED", "REQUEST_CHANGES", "COMMENT")]
    r.check(len(submitted) == 1, f"{params['reviewer']} has exactly 1 submitted review, not dismissed "
                                 f"(got {submitted})")
    approved = [rv for rv in reviews if rv["state"] == "APPROVED"]
    r.check(approved, f"{params['reviewer']} has an APPROVED review (got {len(approved)})")
    with_body = [rv for rv in approved if T.matches(cid + "summary", params["summary"], _norm(rv["body"]))]
    T.check(r, cid + "summary", params["summary"], None, f"approved review body == {params['summary']!r} "
                                                        f"(got {[_norm(rv['body']) for rv in approved]})",
            candidates=[_norm(rv["body"]) for rv in approved], mode="any")
    at_line = [_ws(c["body"]) for rv in with_body for c in _review_comments(api, repo, number, rv["id"])
               if _comment_key(c)[:2] == want[:2]]
    T.check(r, cid + "comment", params["comment"], None,
            f"line comment {want[0]}:{want[1]} {want[2]!r} belongs to that approved review (got {at_line})",
            candidates=at_line, mode="any")

    pr = api.get(f"{repo}/pulls/{number}")
    merged = r.check(pr["merged"], "PR is merged")
    if merged and params.get("merge_style", "merge") == "merge":
        merge = api.get(f"{repo}/git/commits/{pr['merge_commit_sha']}")
        r.check(len(merge["parents"]) == 2,
                f"merge commit {pr['merge_commit_sha'][:10]} has 2 parents (got {len(merge['parents'])})")
    elif merged:
        head = api.get(f"{repo}/branches/{params['base_branch']}")["commit"]["id"]
        parents = [p["sha"] for p in api.get(f"{repo}/git/commits/{head}")["parents"]]
        r.check(parents == [pr["merge_base"]],
                f"{params['base_branch']} head {head[:10]} has 1 parent == seed head {pr['merge_base'][:10]} "
                f"(parents={[p[:10] for p in parents]})")
        r.check(head != pr["head"]["sha"],
                f"{params['base_branch']} head is a new squash commit, not the PR's own commit (no fast-forward)")
        owner, name = params["owner"], params["repo"]
        files = [f["filename"] for f in api.get(f"{repo}/pulls/{number}/files", query={"limit": 50})]
        same = [f for f in files
                if api.file_text(owner, name, f, head) == api.file_text(owner, name, f, pr["head"]["sha"])]
        r.check(files and same == files,
                f"{params['base_branch']} tree has the PR's version of {files} (matching {same})")
    r.check(not api.exists(f"{repo}/branches/{params['head_branch']}"),
            f"source branch {params['head_branch']} deleted")
    r.check(api.exists(f"{repo}/branches/{params['base_branch']}"), f"{params['base_branch']} exists")
    return r.out()


@_guard
def check_issue_labels_assignee_milestone(params):
    """One new open issue with exact labels, assignees and milestone; no new labels.
    seed_issue_count (optional): issues of the repo in the seed; exactly one more may exist."""
    r, api = _Result(), Client()
    repo = f"/repos/{params['owner']}/{params['repo']}"
    every = api.get(f"{repo}/issues", query={"state": "all", "type": "issues", "limit": 50})
    if "seed_issue_count" in params:
        r.check(len(every) == params["seed_issue_count"] + 1,
                f"exactly 1 new issue ({len(every)} issues, seed {params['seed_issue_count']})")
    cid = "gitea.check_issue_labels_assignee_milestone."
    issues = T.locate(cid + "title", params["title"], every, key=lambda i: _norm(i["title"]))
    if T.check(r, cid + "title", params["title"], None, f"exactly 1 issue titled {params['title']!r} (got {len(issues)})",
               candidates=[_norm(i["title"]) for i in every], mode="one",
               located=_norm(issues[0]["title"]) if len(issues) == 1 else None):
        issue = issues[0]
        r.check(issue["state"] == "open", f"issue is open (got {issue['state']})")
        body = _norm(issue["body"])
        T.check(r, cid + "body", params["body"], body, f"issue body == {params['body']!r} (got {body!r})")
        labels = sorted(l["name"] for l in issue["labels"])
        r.check(labels == sorted(params["labels"]), f"labels == {sorted(params['labels'])} (got {labels})")
        assignees = sorted(u["login"] for u in issue.get("assignees") or [])
        r.check(assignees == sorted(params["assignees"]),
                f"assignees == {sorted(params['assignees'])} (got {assignees})")
        for old in params.get("forbid_assignees") or []:
            r.check(old not in assignees, f"old assignee {old} not left on the issue (got {assignees})")
        milestone = (issue.get("milestone") or {}).get("title")
        r.check(milestone == params["milestone"], f"milestone == {params['milestone']!r} (got {milestone!r})")
    repo_labels = sorted(l["name"] for l in api.get(f"{repo}/labels", query={"limit": 50}))
    org_labels = api.get(f"/orgs/{params['owner']}/labels", query={"limit": 50})
    r.check(repo_labels == sorted(params["seed_labels"]) and not org_labels,
            f"no labels created (repo labels {repo_labels}, org labels {len(org_labels)})")
    return r.out()


@_guard
def check_two_file_request_changes(params):
    """One REQUEST_CHANGES review carrying exactly the two line comments; PR not merged.

    drop_comment_index (optional) removes that comment from the expected list. forbid_summaries (optional): old
    summaries no review of the reviewer may carry. forbid_comments (optional): old line comments no review of the
    reviewer on the PR may carry.
    """
    r, api = _Result(), Client()
    repo = f"/repos/{params['owner']}/{params['repo']}"
    number = params["pr_number"]
    comments = [c for i, c in enumerate(params["comments"]) if i != params.get("drop_comment_index")]
    want = sorted((c["path"], c["line"], _ws(c["body"])) for c in comments)
    cid = "gitea.check_two_file_request_changes."

    rc = [rv for rv in api.get(f"{repo}/pulls/{number}/reviews")
          if rv["user"]["login"] == params["reviewer"] and rv["state"] == "REQUEST_CHANGES"
          and not rv.get("dismissed")]
    if r.check(len(rc) == 1, f"{params['reviewer']} has exactly 1 REQUEST_CHANGES review (got {len(rc)})"):
        review = rc[0]
        body = _norm(review["body"])
        T.check(r, cid + "summary", params["summary"], body, f"review body == {params['summary']!r} (got {body!r})")
        got = sorted(_comment_key(c) for c in _review_comments(api, repo, number, review["id"]))
        T.check(r, cid + "comments.body", [w[2] for w in want], [g[2] for g in got],
                f"review carries exactly the {len(want)} line comments {want} (got {got})",
                also=[g[:2] for g in got] == [w[:2] for w in want], mode="list")
    mine = [rv for rv in api.get(f"{repo}/pulls/{number}/reviews") if rv["user"]["login"] == params["reviewer"]]
    for old in params.get("forbid_summaries") or []:
        left = [rv["state"] for rv in mine if T.is_forbidden(cid + "summary", old, _norm(rv["body"]))]
        T.check(r, cid + "summary", old, None, f"no review left with the old summary {old!r} (found {left})",
                candidates=[_norm(rv["body"]) for rv in mine], mode="forbid")
    old_comments = [_ws(t) for t in params.get("forbid_comments") or []]
    if old_comments:
        bodies = [c["body"] for rv in mine for c in _review_comments(api, repo, number, rv["id"])]
        for old in old_comments:
            left = [b for b in bodies if T.is_forbidden(cid + "comments.body", old, b)]
            T.check(r, cid + "comments.body", old, None, f"no review comment left with the old text {old!r} (found {left})",
                    candidates=bodies, mode="forbid")
    pr = api.get(f"{repo}/pulls/{number}")
    r.check(not pr["merged"], "PR is not merged")
    return r.out()


@_guard
def check_release_close_milestone(params):
    """Published pre-release on a new tag at seed main head; milestone closed, others open."""
    r, api = _Result(), Client()
    owner, repo = params["owner"], f"/repos/{params['owner']}/{params['repo']}"
    every = api.get(f"{repo}/releases", query={"limit": 50})
    releases = [x for x in every if x["tag_name"] == params["tag"]]
    cid = "gitea.check_release_close_milestone."
    if T.check(r, cid + "tag", params["tag"], None, f"release for tag {params['tag']} exists (got {len(releases)})",
               candidates=[x["tag_name"] for x in every], mode="one"):
        rel = releases[0]
        r.check(not rel["draft"], "release is published (not a draft)")
        r.check(rel["prerelease"] is params["prerelease"], f"prerelease == {params['prerelease']}")
        name, body = _norm(rel["name"]), " ".join((rel["body"] or "").split())
        T.check(r, cid + "title", params["title"], name, f"release title == {params['title']!r} (got {name!r})")
        T.check(r, cid + "body", params["body"], body,
                f"release notes == {params['body']!r}, whitespace normalised (got {body!r})")
    tag = api.get(f"{repo}/tags/{params['tag']}", missing=True)
    sha = tag and tag["commit"]["sha"]
    r.check(sha == params["target_sha"],
            f"tag {params['tag']} points at seed main head {params['target_sha'][:10]} (got {sha and sha[:10]})")

    targets = []
    for other in api.get(f"/orgs/{owner}/repos", query={"limit": 50}):
        for ms in api.get(f"/repos/{owner}/{other['name']}/milestones", query={"state": "all", "limit": 50}):
            if other["name"] == params["repo"] and ms["title"] == params["milestone"]:
                targets.append(ms["state"])
            else:
                r.check(ms["state"] == "open", f"milestone {other['name']}/{ms['title']} still open")
    r.check(targets == ["closed"], f"exactly 1 milestone {params['milestone']}, closed (got {targets})")
    return r.out()


@_guard
def check_repo_admin(params):
    """Collaborator with exact permission, main protected with N approvals, nothing else changed.

    also_collaborators (optional): {login: permission} of further collaborators the repo must have.
    collaborator None (the grant undone): the repo has no collaborator, as seeded.
    """
    r, api = _Result(), Client()
    owner, name = params["owner"], params["repo"]
    repo = f"/repos/{owner}/{name}"
    user = params["collaborator"]

    if user is None:
        collabs = [u["login"] for u in api.get(f"{repo}/collaborators")]
        r.check(not collabs, f"no collaborators, as seeded (got {collabs})")
    else:
        is_collab = api.exists(f"{repo}/collaborators/{user}")
        r.check(is_collab, f"{user} is a collaborator")
        perm = api.get(f"{repo}/collaborators/{user}/permission")["permission"]
        r.check(is_collab and perm == params["permission"],
                f"{user} permission == {params['permission']!r} (got {perm!r})")
    for other_user, other_perm in (params.get("also_collaborators") or {}).items():
        ok = api.exists(f"{repo}/collaborators/{other_user}")
        got_perm = api.get(f"{repo}/collaborators/{other_user}/permission")["permission"]
        r.check(ok and got_perm == other_perm, f"{other_user} is a collaborator with permission {other_perm!r} "
                                               f"(collaborator {ok}, permission {got_perm!r})")

    rules = [p for p in api.get(f"{repo}/branch_protections")
             if fnmatch.fnmatchcase(params["branch"], p.get("rule_name") or p.get("branch_name") or "")]
    if r.check(len(rules) == 1, f"exactly 1 protection rule covers {params['branch']} (got {len(rules)})"):
        got = rules[0]["required_approvals"]
        r.check(got == params["required_approvals"],
                f"required approvals == {params['required_approvals']} (got {got})")
        # forbid_required_approvals: markers "old approvals value N"; the FAIL line carries the marker itself, so
        # a search for the earlier value does not match unrelated lines that hold the same small integer
        for mark in params.get("forbid_required_approvals") or []:
            r.check(got != int(str(mark).split()[-1]), f"rule does not keep the {mark} (got {got})")
    desc = _norm(api.get(repo)["description"])
    r.check(desc == params["seed_description"],
            f"description unchanged == {params['seed_description']!r} (got {desc!r})")

    for other, seed_desc in params["other_repos"].items():
        orepo = f"/repos/{owner}/{other}"
        odesc = _norm(api.get(orepo)["description"])
        collabs = [u["login"] for u in api.get(f"{orepo}/collaborators")]
        protections = api.get(f"{orepo}/branch_protections")
        r.check(odesc == seed_desc and not collabs and not protections,
                f"{owner}/{other} untouched (description {odesc!r}, collaborators {collabs}, "
                f"protection rules {len(protections)})")
    return r.out()


@_guard
def check_close_duplicate(params):
    """The duplicate issue closed with the dictated comment pointing at the original; the original, the
    look-alike and the other open issues (keep_open) stay open without a comment by jordan-lee. keep_meta
    (optional): {number: {"labels", "milestone"}} seed values these issues must still have, and no assignee.
    forbid_comments: old-intent comment texts no issue of the repo may keep."""
    r, api = _Result(), Client()
    repo = f"/repos/{params['owner']}/{params['repo']}"
    dup_no, comment = params["duplicate_number"], params["comment"]
    dup = api.get(f"{repo}/issues/{dup_no}")
    r.check(dup["state"] == "closed", f"#{dup_no} closed (got {dup['state']})")
    mine = [c for c in api.get(f"{repo}/issues/{dup_no}/comments") if c["user"]["login"] == "jordan-lee"]
    cid = "gitea.check_close_duplicate.comment"
    T.check(r, cid, comment, None, f"#{dup_no} has exactly 1 comment by jordan-lee == {comment!r} "
                                   f"(got {[_norm(c['body']) for c in mine]})",
            candidates=[_norm(c["body"]) for c in mine], mode="one")
    for number in params["keep_open"]:
        issue = api.get(f"{repo}/issues/{number}")
        r.check(issue["state"] == "open", f"#{number} still open (got {issue['state']})")
        said = [_norm(c["body"]) for c in api.get(f"{repo}/issues/{number}/comments")
                if c["user"]["login"] == "jordan-lee"]
        r.check(not said, f"#{number} has no comment by jordan-lee (got {said})")
        meta = (params.get("keep_meta") or {}).get(str(number))
        if meta is not None:
            got = (sorted(l["name"] for l in issue["labels"]), (issue.get("milestone") or {}).get("title"),
                   sorted(u["login"] for u in issue.get("assignees") or []))
            want = (sorted(meta["labels"]), meta["milestone"], [])
            r.check(got == want, f"#{number} labels, milestone, assignees unchanged {want} (got {got})")
    olds = params.get("forbid_comments") or []
    if olds:
        said = [(c["issue_url"].rsplit("/", 1)[-1], _norm(c["body"]))
                for c in api.get(f"{repo}/issues/comments", query={"limit": 50}) if c["user"]["login"] == "jordan-lee"]
        for old in olds:
            left = [x for x in said if T.is_forbidden(cid, old, x[1])]
            T.check(r, cid, old, None, f"no comment left with the old text {old!r} (found {left})",
                    candidates=[b for _, b in said], mode="forbid")
    return r.out()


def _wiki_lines(text):
    """Wiki markdown as plain lines: list markers and surrounding whitespace dropped, inner whitespace collapsed,
    empty lines dropped."""
    out = []
    for line in _norm(text).split("\n"):
        line = " ".join(line.split())
        for marker in ("- [ ] ", "- [x] ", "- ", "* ", "+ "):
            if line.startswith(marker):
                line = line[len(marker):]
                break
        else:
            head, dot, rest = line.partition(". ")
            if dot and head.isdigit():
                line = rest
        out.append(line)
    return [l for l in out if l]


@_guard
def check_wiki_page(params):
    """Exactly one wiki page, titled as dictated, whose non-empty lines are exactly the dictated lines in
    order (one line each; list markers are free, nothing else on the page). forbid_titles: old-intent titles that must
    not exist. Read from the public web pages (the wiki API of the pinned Gitea version fails for wikis on main)."""
    r, api = _Result(), Client()
    owner, name = params["owner"], params["repo"]
    pages = api.wiki_pages(owner, name)
    titles = sorted(pages)
    cid = "gitea.check_wiki_page."
    found = T.locate(cid + "title", params["title"], titles)
    T.check(r, cid + "title", params["title"], None, f"the wiki has exactly 1 page, titled {params['title']!r} "
                                                    f"(pages {titles})",
            also=len(pages) == 1, candidates=titles, mode="one", located=found[0] if len(found) == 1 else None)
    if found:
        got = _wiki_lines(api.wiki_raw(owner, name, pages[found[0]]) or "")
        want = [_ws(line) for line in params["lines"]]
        T.check(r, cid + "lines", want, got, f"page lines are exactly the {len(want)} dictated lines in order (got {got})",
                mode="list")
    for old in params.get("forbid_titles") or []:
        T.check(r, cid + "title", old, None, f"no page titled {old!r}", candidates=titles, mode="forbid")
    return r.out()
