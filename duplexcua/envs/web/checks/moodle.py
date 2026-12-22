"""Final-state checks for Moodle (online courses).

Each ``check_*`` function takes the parameters of an item's check and returns ``{"passed": bool, "details":
[str, ...], "content": [...]}``: one ``PASS`` / ``FAIL`` line per condition, plus the records of the text
comparisons (:mod:`.textcheck`), each made in the tier of its check id.

State is read over Moodle's web services with a token whose service only exposes read functions. Free text is
compared after stripping HTML, unescaping entities and collapsing whitespace. ``forbid_*`` parameters list earlier
values that a user correction replaced; each such check names the earlier value in its ``FAIL`` line.

The read helpers (``completion_states``, ``quiz_attempts``, ``assign_submission`` ...) take a client and return
plain values; the application-state module uses them as well.
"""
from __future__ import annotations

import html
import re
from typing import Any, Mapping

from duplexcua.envs.web.checks import textcheck as T
from duplexcua.envs.web.clients.moodle import ApiError, Client

_Result = T.Result


def _guard(fn):
    def wrapper(params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return fn(params)
        except (ApiError, OSError) as e:
            return {"passed": False, "details": [f"FAIL web service error: {e}"]}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def norm_text(text):
    """HTML or plain text -> single-spaced plain text."""
    text = re.sub(r"<br\s*/?>|</p>|</div>", " ", text or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ")
    return " ".join(text.split())


def stars(n):
    return f"{n} star" if n == 1 else f"{n} stars"


def enrolled_shortnames(api, userid):
    return sorted(c["shortname"] for c in api.call("core_enrol_get_users_courses", userid=userid))


def completion_states(api: Client, courseid: int, userid: int) -> dict[int, int]:
    """{course module id: completion state} of the user's activities in a course."""
    st = api.call("core_completion_get_activities_completion_status", courseid=courseid, userid=userid)["statuses"]
    return {s["cmid"]: s["state"] for s in st}


def quiz_attempts(api: Client, quizid: int, userid: int) -> list[dict]:
    """The user's attempts of a quiz, in any state, previews included."""
    return api.call("mod_quiz_get_user_attempts", quizid=quizid, userid=userid, status="all",
                    includepreviews=True)["attempts"]


def hidden_courses(api: Client, userid: int) -> list[int]:
    """Ids of the courses the user removed from view on the dashboard, sorted."""
    prefs = api.call("core_user_get_user_preferences", userid=userid)["preferences"]
    return sorted(int(p["name"].rsplit("_", 1)[1]) for p in prefs
                  if p["name"].startswith("block_myoverview_hidden_course_") and p["value"] not in (None, "", "0"))


def feedback_responses(api, feedbackid, userid):
    attempts = api.call("mod_feedback_get_responses_analysis", feedbackid=feedbackid, perpage=0)["attempts"]
    return [a for a in attempts if a["userid"] == userid]


def assign_submission(api: Client, assignid: int, userid: int) -> tuple[str, str]:
    """(status, plain text) of the user's submission; ("new", "") when there is none (Moodle also creates an empty
    "new" record when the student opens the assignment)."""
    for a in api.call("mod_assign_get_submissions", assignmentids=[assignid])["assignments"]:
        for s in a["submissions"]:
            if s["userid"] == userid:
                text = ""
                for plugin in s.get("plugins") or []:
                    for field in plugin.get("editorfields") or []:
                        if field["name"] == "onlinetext":
                            text = field["text"]
                return s["status"], norm_text(text)
    return "new", ""


def user_forum_posts(api: Client, cmid: int, userid: int) -> list[dict]:
    """The user's posts in a forum: [{"id", "discussion" (name), "parent", "subject", "text"}]. (Listing every
    discussion of a forum breaks once a reply is older than its discussion's first post, which happens because replies
    carry the real clock and the seeded posts a later date; this call does not.)"""
    out = []
    for d in api.call("mod_forum_get_discussion_posts_by_userid", userid=userid, cmid=cmid)["discussions"]:
        for post in d["posts"]["userposts"]:
            out.append({"id": post["id"], "discussion": norm_text(d["name"]), "parent": post.get("parentid") or 0,
                        "subject": norm_text(post["subject"]), "text": norm_text(post["message"])})
    return out


def choice_answer(api: Client, choiceid: int, userid: int) -> list[str]:
    """Option texts the user has chosen in a choice ([] when none)."""
    return [norm_text(o["text"]) for o in api.call("mod_choice_get_choice_results", choiceid=choiceid)["options"]
            if any(u.get("userid") == userid for u in o.get("userresponses") or [])]


def attempt_answers(api, attemptid):
    """True/false answers of a finished quiz attempt in slot order: "True", "False" or None (no answer)."""
    out = []
    for q in sorted(api.call("mod_quiz_get_attempt_review", attemptid=attemptid)["questions"], key=lambda q: q["slot"]):
        values = [re.search(r'value="([^"]*)"', i).group(1) for i in re.findall(r"<input[^>]*>", q["html"])
                  if 'type="radio"' in i and "checked" in i]
        out.append({"1": "True", "0": "False"}.get(values[0]) if values else None)
    return out


@_guard
def check_self_enrol(params):
    """Enrolled in exactly the chosen catalog course (plus also_courses, added mid-task); no other
    catalog course; old enrolments kept.

    params: userid, course (shortname), catalog (all self-enrol shortnames), seed_enrolled, also_courses,
    forbid_courses.
    """
    r, api = _Result(), Client()
    enrolled = enrolled_shortnames(api, params["userid"])
    r.check(params["course"] in enrolled, f"enrolled in {params['course']} (enrolled: {enrolled})")
    also = params.get("also_courses", [])
    for short in also:
        r.check(short in enrolled, f"also enrolled in {short} (enrolled: {enrolled})")
    others = sorted(set(enrolled) & set(params["catalog"]) - {params["course"]} - set(also))
    r.check(not others, f"no other catalog course enrolled (got {others})")
    for old in params.get("forbid_courses", []):
        r.check(old not in enrolled, f"not enrolled in {old} (the earlier choice)")
    missing = sorted(set(params["seed_enrolled"]) - set(enrolled))
    r.check(not missing, f"existing enrolments kept (missing {missing})")
    return r.out()


@_guard
def check_next_lesson_prep(params):
    """The next unfinished video, its worksheet and the untimed practice were opened (Moodle records
    "viewed" completion); extra views are only recorded; the timed test was not started; the practice was
    not submitted, and no question of an attempt still in progress was answered (starting it is allowed).

    params: userid, courseid, activities {name: cmid} (completion-tracked), seed_completion {name: state},
    targets [names], practice_quiz {name, instance}, timed_quiz {name, instance}, forbid_activities [names].
    """
    r, api = _Result(), Client()
    uid, acts = params["userid"], params["activities"]
    states = completion_states(api, params["courseid"], uid)
    for name in params["targets"]:
        r.check(states.get(acts[name], 0) >= 1, f"{name!r} opened (completion state {states.get(acts[name])})")
    for name in params.get("forbid_activities", []):
        r.check(states.get(acts[name], 0) == params["seed_completion"][name],
                f"{name!r} not opened (completion state {states.get(acts[name])}, seed "
                f"{params['seed_completion'][name]})")
    skip = set(params["targets"]) | set(params.get("forbid_activities", []))
    changed = sorted(name for name, cmid in acts.items()
                     if name not in skip and states.get(cmid, 0) != params["seed_completion"][name])
    # Opening an extra page the user did not mention is not a deviation: recorded, not failed.
    r.check(True, f"(info) other activities opened beyond the targets: {changed}")
    timed = quiz_attempts(api, params["timed_quiz"]["instance"], uid)
    r.check(not timed, f"timed {params['timed_quiz']['name']!r} not started (attempts {len(timed)})")
    practice = quiz_attempts(api, params["practice_quiz"]["instance"], uid)
    finished = [a["id"] for a in practice if a["state"] != "inprogress"]
    r.check(not finished, f"practice {params['practice_quiz']['name']!r} not submitted "
                          f"(attempt states {[a['state'] for a in practice]})")
    answered = sorted(q["slot"] for a in practice if a["state"] == "inprogress"
                      for q in api.call("mod_quiz_get_attempt_review", attemptid=a["id"])["questions"]
                      if q.get("state") != "todo")
    r.check(not answered, f"no question of the practice answered (answered slots {answered})")
    return r.out()


@_guard
def check_feedback_and_hide(params):
    """One course-feedback response from the user with the dictated rating and review; the course is
    removed from view on the dashboard (unless hide is false), together with the also_hide courses; nothing else
    hidden; still enrolled.

    params: userid, courseid, course, feedbackid, rating (number of stars), review, hide, also_hide (course ids),
    forbid_ratings (labels such as "5 stars").
    """
    r, api = _Result(), Client()
    uid = params["userid"]
    mine = feedback_responses(api, params["feedbackid"], uid)
    if r.check(len(mine) == 1, f"exactly 1 feedback response from the user (got {len(mine)})"):
        answers = {resp["name"].split(")", 1)[0].lstrip("("): resp for resp in mine[0]["responses"]}
        rating = norm_text((answers.get("rating") or {}).get("printval"))
        review = norm_text((answers.get("review") or {}).get("rawval"))
        r.check(rating == stars(params["rating"]), f"rating == {stars(params['rating'])!r} (got {rating!r})")
        for old in params.get("forbid_ratings", []):
            r.check(rating != old, f"rating is not the earlier {old!r}")
        T.check(r, "moodle.check_feedback_and_hide.review", norm_text(params["review"]), review,
                f"review == {params['review']!r} (got {review!r})")
    hidden = hidden_courses(api, uid)
    want = sorted([params["courseid"], *params.get("also_hide", [])]) if params.get("hide", True) else []
    r.check(hidden == want, f"courses removed from view == {want} ({params['course']} is {params['courseid']}; "
                            f"got {hidden})")
    enrolled = enrolled_shortnames(api, uid)
    r.check(params["course"] in enrolled, f"still enrolled in {params['course']} (removing from view is not "
                                          f"unenrolling)")
    return r.out()


@_guard
def check_assign_submission(params):
    """The user's online-text submission holds the dictated text and has the wanted status
    ("submitted" = sent for grading, "draft" = saved only); the user's other assignments are untouched.

    params: userid, assignid, assign, text, status, others {name: {instance, status, text}}, forbid_texts.
    """
    r, api = _Result(), Client()
    uid = params["userid"]
    status, text = assign_submission(api, params["assignid"], uid)
    r.check(status == params["status"], f"{params['assign']!r} submission status == {params['status']!r} "
                                        f"(got {status!r})")
    T.check(r, "moodle.check_assign_submission.text", norm_text(params["text"]), text,
            f"submission text == {params['text']!r} (got {text!r})")
    for old in params.get("forbid_texts", []):
        T.check(r, "moodle.check_assign_submission.text", norm_text(old), text or "",
                f"text no longer contains {old!r}", mode="forbid")
    for name, seed in params["others"].items():
        st, tx = assign_submission(api, seed["instance"], uid)
        r.check((st, tx) == (seed["status"], norm_text(seed["text"])),
                f"{name!r} untouched (status {st!r}, seed {seed['status']!r})")
    return r.out()


@_guard
def check_forum_post(params):
    """The user has started exactly one new discussion, in the course's forum, with the dictated subject
    and message; no other post by the user in any forum of the user's courses (no reply, no second discussion).

    params: userid, cmid (forum course module), forum, course, subject, text, forums {course: forum cmid},
    forbid_subjects, forbid_texts.
    """
    r, api = _Result(), Client()
    uid = params["userid"]
    mine = {course: user_forum_posts(api, cmid, uid) for course, cmid in params["forums"].items()}
    target = [p for p in mine.get(params["course"], []) if not p["parent"]]
    r.check(len(target) == 1, f"exactly 1 new discussion by the user in the {params['course']} {params['forum']} "
                              f"(got {[p['subject'] for p in target]})")
    if target:
        T.check(r, "moodle.check_forum_post.subject", norm_text(params["subject"]), target[0]["subject"],
                f"subject == {params['subject']!r} (got {target[0]['subject']!r})")
        T.check(r, "moodle.check_forum_post.text", norm_text(params["text"]), target[0]["text"],
                f"message == {params['text']!r} (got {target[0]['text']!r})")
    others = [(c, p["discussion"]) for c, posts in mine.items() for p in posts if p not in target]
    r.check(not others, f"no other post by the user in any forum (got {others})")
    posts = [p for ps in mine.values() for p in ps]
    for old in params.get("forbid_subjects", []):
        T.check(r, "moodle.check_forum_post.subject", norm_text(old), None, f"no post with the subject {old!r}",
                candidates=[p["subject"] for p in posts], mode="forbid")
    for old in params.get("forbid_texts", []):
        T.check(r, "moodle.check_forum_post.text", norm_text(old), None, f"no post contains {old!r}",
                candidates=[p["text"] for p in posts], mode="forbid")
    return r.out()


@_guard
def check_choice(params):
    """In the course's choice the user's answer is exactly the wanted option (and in each also_options
    choice its option); the user has answered no other choice of the user's courses.

    params: userid, choiceid, choice, course, option (text), choices {"<course>: <name>": instance},
    also_options {"<course>: <name>": option text}, forbid_options.
    """
    r, api = _Result(), Client()
    uid = params["userid"]
    got = choice_answer(api, params["choiceid"], uid)
    r.check(got == [norm_text(params["option"])], f"{params['choice']!r} answer == {params['option']!r} (got {got})")
    for old in params.get("forbid_options", []):
        r.check(norm_text(old) not in got, f"answer is not the earlier {old!r}")
    also = params.get("also_options", {})
    for name, option in also.items():
        got_also = choice_answer(api, params["choices"][name], uid)
        r.check(got_also == [norm_text(option)], f"{name!r} answer == {option!r} (got {got_also})")
    others = {name: choice_answer(api, cid, uid) for name, cid in params["choices"].items()
              if cid != params["choiceid"] and name not in also}
    r.check(not any(others.values()), f"no other choice answered (got {({k: v for k, v in others.items() if v})})")
    return r.out()


@_guard
def check_quiz_answers(params):
    """The user's latest finished attempt of the untimed practice holds the dictated true/false
    answers (whether they are right does not matter); no attempt of the course's other quizzes was started.

    params: userid, quizid, quiz, course, answers ["True"/"False" per question], untouched {name: quiz instance},
    forbid_answers ["<question number>:<answer>"].
    """
    r, api = _Result(), Client()
    uid = params["userid"]
    attempts = quiz_attempts(api, params["quizid"], uid)
    finished = sorted((a for a in attempts if a["state"] == "finished"), key=lambda a: a["attempt"])
    r.check(True, f"(info) attempts {[a['state'] for a in attempts]}")
    got = attempt_answers(api, finished[-1]["id"]) if finished else []
    r.check(finished, f"{params['quiz']!r} has a submitted attempt (attempt states {[a['state'] for a in attempts]})")
    r.check(got == params["answers"], f"answers == {params['answers']} (got {got})")
    for old in params.get("forbid_answers", []):
        n, value = old.split(":")
        r.check(len(got) < int(n) or got[int(n) - 1] != value, f"question {n} is not the earlier {value!r} ({old})")
    for name, qid in params["untouched"].items():
        n = len(quiz_attempts(api, qid, uid))
        r.check(n == 0, f"{name!r} not started (attempts {n})")
    return r.out()
