"""Moodle: login, URL conditions, read-only state digest (checker web-service token) and changes."""
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

from duplexcua.envs.web.checks.moodle import (assign_submission, choice_answer, completion_states, hidden_courses,
                                              quiz_attempts, user_forum_posts)
from duplexcua.envs.web.clients.moodle import USER, USER_PASSWORD, Client, load_manifest
from duplexcua.envs.web.data import app_data
from duplexcua.envs.web.trial_state import per_trial, shutdown_pool
from duplexcua.envs.web.urls import app_url, task_url

BASE_URL = app_url("moodle")
DISPLAY_NAME = "Moodle"
ACCOUNT = USER
VIEWED_KIND = {"page": "moodle.page_viewed", "resource": "moodle.resource_viewed", "quiz": "moodle.quiz_viewed"}


def _tracked():
    """Short names of the seeded courses whose progress is tracked; other courses only show up as enrolments."""
    return tuple(app_data("moodle")["facts"]["tracked_courses"])


def _path(url):
    return urlparse(url).path


def _assign_edit(url):
    u = urlparse(url)
    return u.path.endswith("/mod/assign/view.php") and parse_qs(u.query).get("action") == ["editsubmission"]


PREDICATES = {
    # Progress milestones: exclude the task landing page; retain alternate UI routes.
    "moodle.enrol_progress": lambda url: PREDICATES["moodle.course_search"](url) or PREDICATES["moodle.enrol_page"](url) or PREDICATES["moodle.course_page"](url),
    "moodle.learning_progress": lambda url: PREDICATES["moodle.course_page"](url) or _path(url).startswith("/mod/"),
    # the course catalogue, the search, a course or an activity page
    "moodle.course_workspace": lambda url: _path(url).startswith(("/course/", "/enrol/", "/mod/")),
    "moodle.course_search": lambda url: _path(url).endswith("/course/search.php"),
    "moodle.enrol_page": lambda url: _path(url).endswith("/enrol/index.php"),
    "moodle.course_page": lambda url: _path(url).endswith("/course/view.php"),
    "moodle.lesson_page": lambda url: _path(url).endswith("/mod/page/view.php"),
    "moodle.quiz_page": lambda url: "/mod/quiz/" in _path(url),
    "moodle.feedback_form": lambda url: _path(url).endswith("/mod/feedback/complete.php"),
    "moodle.dashboard": lambda url: _path(url).rstrip("/").endswith("/my") or _path(url).endswith("/my/courses.php"),
    "moodle.assign_edit": _assign_edit,
    "moodle.forum_view": lambda url: _path(url).endswith("/mod/forum/view.php"),
    "moodle.forum_discussion": lambda url: _path(url).endswith("/mod/forum/discuss.php"),
    "moodle.choice_page": lambda url: _path(url).endswith("/mod/choice/view.php"),
    "moodle.calendar": lambda url: "/calendar/" in _path(url),
    "moodle.quiz_attempt": lambda url: _path(url).endswith(("/mod/quiz/attempt.php", "/mod/quiz/summary.php")),
}


async def login(page) -> None:
    await page.goto(f"{BASE_URL}/login/index.php")
    await page.fill("#username", USER)
    await page.fill("#password", USER_PASSWORD)
    await page.click("#loginbtn")
    await page.wait_for_url(lambda url: "/login/" not in url, wait_until="commit", timeout=30000)


async def start(page, start_url: str) -> None:
    await page.goto(task_url("moodle", start_url))


_api = per_trial("moodle", lambda: Client(base_url=BASE_URL))
_pool = per_trial("moodle", lambda: ThreadPoolExecutor(8), shutdown_pool)
_manifest = per_trial("moodle", load_manifest)


def _cms(kind):
    m = _manifest()
    return [(short, name, cm) for short in _tracked() for name, cm in m["courses"][short]["cms"].items()
            if cm["modname"] == kind]


def state_digest() -> dict:
    """Flat dict: enrolments, per-course completion, quiz attempts, feedback responses, hidden courses, submissions,
    the user's forum posts and choice answers."""
    m = _manifest()
    uid = m["users"][USER]
    jobs = {"enrolled": lambda: sorted(c["shortname"] for c in _api().call("core_enrol_get_users_courses", userid=uid)),
            "hidden": lambda: hidden_courses(_api(), uid)}
    for short in _tracked():
        jobs[f"completion:{short}"] = (lambda cid: lambda: {str(k): v for k, v in
                                                            completion_states(_api(), cid, uid).items()})(
            m["courses"][short]["id"])
    for short, name, cm in _cms("quiz"):
        jobs[f"attempts:{cm['cmid']}"] = (lambda q: lambda: {str(a["id"]): a["state"]
                                                             for a in quiz_attempts(_api(), q, uid)})(cm["instance"])
    for short, name, cm in _cms("feedback"):
        jobs[f"feedback:{cm['cmid']}"] = (lambda f: lambda: sorted(
            a["id"] for a in _api().call("mod_feedback_get_responses_analysis", feedbackid=f, perpage=0)["attempts"]
            if a["userid"] == uid))(cm["instance"])
    for short, name, cm in _cms("assign"):
        jobs[f"assign:{cm['cmid']}"] = (lambda a: lambda: list(assign_submission(_api(), a, uid)))(cm["instance"])
    for short, name, cm in _cms("forum"):
        if name != "Announcements":  # students cannot post there
            jobs[f"forum:{cm['cmid']}"] = (lambda c: lambda: sorted(str(p["id"]) for p in
                                                                    user_forum_posts(_api(), c, uid)))(cm["cmid"])
    for short, name, cm in _cms("choice"):
        jobs[f"choice:{cm['cmid']}"] = (lambda c: lambda: choice_answer(_api(), c, uid))(cm["instance"])
    keys = list(jobs)
    return dict(zip(keys, _pool().map(lambda k: jobs[k](), keys)))


def commits(prev: dict, cur: dict) -> list[dict]:
    """Commit events implied by two consecutive digests: [{"kind", "object", ...}]."""
    out = []
    e0, e1 = set(prev.get("enrolled", [])), set(cur.get("enrolled", []))
    out += [{"kind": "moodle.enrolled", "object": c} for c in sorted(e1 - e0)]
    out += [{"kind": "moodle.unenrolled", "object": c} for c in sorted(e0 - e1)]
    modname = {str(cm["cmid"]): (short, name, cm["modname"]) for short in _tracked()
               for name, cm in _manifest()["courses"][short]["cms"].items()}
    for short in _tracked():
        c0, c1 = prev.get(f"completion:{short}", {}), cur.get(f"completion:{short}", {})
        for cmid in sorted(set(c0) | set(c1), key=int):
            a, b = c0.get(cmid, 0), c1.get(cmid, 0)
            if a == b:
                continue
            _, name, mod = modname.get(cmid, (short, cmid, None))
            kind = VIEWED_KIND.get(mod, "moodle.completion_changed") if a == 0 and b >= 1 else "moodle.completion_changed"
            out.append({"kind": kind, "object": f"{short}:{name}", "state": b})
    for key in sorted(k for k in cur if k.startswith("attempts:")):
        a0, a1 = prev.get(key, {}), cur[key]
        for aid, state in sorted(a1.items()):
            if aid not in a0:
                out.append({"kind": "moodle.quiz_attempt_started", "object": f"{key}:{aid}"})
            if state != "inprogress" and a0.get(aid) in (None, "inprogress"):
                out.append({"kind": "moodle.quiz_attempt_finished", "object": f"{key}:{aid}", "state": state})
    for key in sorted(k for k in cur if k.startswith("feedback:")):
        for rid in sorted(set(cur[key]) - set(prev.get(key, []))):
            out.append({"kind": "moodle.feedback_submitted", "object": f"{key}:{rid}"})
    h0, h1 = set(prev.get("hidden", [])), set(cur.get("hidden", []))
    out += [{"kind": "moodle.course_hidden", "object": c} for c in sorted(h1 - h0)]
    out += [{"kind": "moodle.course_shown", "object": c} for c in sorted(h0 - h1)]
    for key in sorted(k for k in cur if k.startswith("assign:")):
        s0, s1 = prev.get(key, ["new", ""]), cur[key]
        if s1 == s0:
            continue
        if s1[1] != s0[1] or (s1[0] == "draft" and s0[0] != "draft"):
            out.append({"kind": "moodle.assign_saved", "object": key, "status": s1[0]})
        if s1[0] == "submitted" and s0[0] != "submitted":
            out.append({"kind": "moodle.assign_submitted", "object": key})
    for key in sorted(k for k in cur if k.startswith("forum:")):
        for pid in sorted(set(cur[key]) - set(prev.get(key, []))):
            out.append({"kind": "moodle.forum_posted", "object": f"{key}:{pid}"})
    for key in sorted(k for k in cur if k.startswith("choice:")):
        c0, c1 = prev.get(key, []), cur[key]
        if c1 != c0:
            out.append({"kind": "moodle.choice_made" if c1 else "moodle.choice_removed", "object": key,
                        "option": c1})
    return out
